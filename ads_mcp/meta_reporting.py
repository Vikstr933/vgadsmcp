"""Account-scoped reads through the member's personal Meta authorization."""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal

from ads_mcp import meta_images
from ads_mcp.write_policy import WriteBlocked

Level = Literal["campaign", "adset", "ad"]
ReportLevel = Literal["account", "campaign", "adset", "ad"]
BudgetPeriod = Literal["daily", "lifetime"]

COMMON = "id,account_id,name,configured_status,effective_status"
BUDGET_FIELDS = "daily_budget,lifetime_budget"
FIELDS = {
    "campaign": f"{COMMON},{BUDGET_FIELDS},objective",
    "adset": f"{COMMON},{BUDGET_FIELDS},campaign_id",
    "ad": f"{COMMON},campaign_id,adset_id",
}
EDGES = {"campaign": "/campaigns", "adset": "/adsets", "ad": "/ads"}
INSIGHT_FIELDS = (
    "account_id,account_currency,date_start,date_stop,spend,impressions,reach,"
    "frequency,clicks,inline_link_clicks,ctr,cpc,cpm,actions,action_values,purchase_roas"
)
INSIGHT_LEVEL_FIELDS = {
    "account": "",
    "campaign": ",campaign_id,campaign_name",
    "adset": ",campaign_id,campaign_name,adset_id,adset_name",
    "ad": ",campaign_id,campaign_name,adset_id,adset_name,ad_id,ad_name",
}
# Meta's Marketing API uses whole units for these account currencies.
WHOLE_UNIT_CURRENCIES = frozenset(
    "CLP COP CRC HUF ISK IDR JPY KRW PYG TWD VND".split()
)
ACCOUNT_FIELDS = "id,account_id,name,currency,timezone_name"
AD_TASKS = frozenset({"ADVERTISE", "MANAGE"})
OPTIONAL_FIELD_ERRORS = {10, 100, 200}


class MetaWriteAccessError(WriteBlocked):
    def __init__(self, result, message):
        super().__init__(message)
        self.result = result


def personal(owner, account_id):
    if not re.fullmatch(meta_images.ACCOUNT_ID, account_id):
        raise WriteBlocked("Ogiltigt Meta-annonskonto-ID.")
    conn = meta_images.personal_connection(owner, account_id)
    if conn is None:
        raise WriteBlocked(
            "Anslut ditt eget Meta-konto under Min översikt i Viks."
        )
    return conn


def account(conn, *, require_write=False):
    if require_write:
        details, _ = account_write_access(conn)
        return details
    data = meta_images.graph(conn, "GET", params={"fields": ACCOUNT_FIELDS})
    return account_snapshot(conn, data)


def account_snapshot(conn, data):
    result = meta_images.account_details(data, conn.account_id)
    currency = data.get("currency")
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise WriteBlocked("Meta bekräftade inte annonskontots valuta.")
    return {
        **result,
        "currency": currency,
        "timezone": data.get("timezone_name"),
    }


def require_ads_management(conn):
    user = replace(conn, account_id="")
    try:
        rows = meta_images.graph(
            user, "GET", "/permissions", params={"limit": 100}
        ).get("data")
    except meta_images.MetaRejected as exc:
        if exc.code != 190:
            raise
        raise MetaWriteAccessError(
            "reconnect_required",
            "Förnya Meta-inloggningen under Min översikt i Viks.",
        ) from None
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) for row in rows
    ):
        raise MetaWriteAccessError(
            "permission_check_unavailable",
            "Meta lämnade inget giltigt svar om Viks annonsbehörighet.",
        )
    grants = [
        row.get("status")
        for row in rows
        if row.get("permission") == "ads_management"
    ]
    if grants != ["granted"]:
        raise MetaWriteAccessError(
            "scope_not_confirmed",
            "Meta bekräftade inte ads_management för Viks. Kontrollera behörigheten i Meta-inloggningen.",
        )


def account_write_access(conn):
    try:
        data = meta_images.graph(
            conn, "GET", params={"fields": ACCOUNT_FIELDS + ",user_tasks"}
        )
    except meta_images.MetaRejected as exc:
        if exc.code not in OPTIONAL_FIELD_ERRORS:
            raise
        data = None
    if data is not None:
        details = account_snapshot(conn, data)
        tasks = data.get("user_tasks")
        if isinstance(tasks, list) and any(task in tasks for task in AD_TASKS):
            return details, "user_tasks"

    # Meta documents this boolean as readable only with ADVERTISE or MANAGE
    # on the queried account. Its value is irrelevant, including False.
    require_ads_management(conn)
    try:
        proof = meta_images.graph(
            conn,
            "GET",
            params={"fields": ACCOUNT_FIELDS + ",is_prepay_account"},
        )
    except meta_images.MetaRejected as exc:
        if exc.code not in OPTIONAL_FIELD_ERRORS:
            raise
        proof = None
    if proof is not None:
        details = account_snapshot(conn, proof)
        if type(proof.get("is_prepay_account")) is bool:
            return details, "restricted_account_field"
    raise MetaWriteAccessError(
        "account_role_unconfirmed",
        "Meta bekräftade inte att du får hantera annonser på kontot. Kontrollera annonsbehörigheten för just kontot, även via eventuell partneråtkomst.",
    )


def currency_offset(currency):
    return 1 if currency in WHOLE_UNIT_CURRENCIES else 100


def budget_amount(amount_minor, currency):
    if amount_minor is None:
        return None
    offset = currency_offset(currency)
    whole, remainder = divmod(amount_minor, offset)
    amount = str(whole) if offset == 1 else f"{whole}.{remainder:02d}"
    return {"amount": amount, "currency": currency, "amount_minor": amount_minor}


def provider_budget(value):
    if value is None:
        return None
    if type(value) not in (str, int) or not re.fullmatch(r"[0-9]{1,18}", str(value)):
        raise WriteBlocked("Meta returnerade en budget i oväntat format.")
    return int(value) or None


def entity(conn, level, entity_id, *, extra_fields=""):
    fields = FIELDS[level] + (f",{extra_fields}" if extra_fields else "")
    data = meta_images.graph(
        conn, "GET", object_id=entity_id, params={"fields": fields}
    )
    if (
        str(data.get("id")) != entity_id
        or str(data.get("account_id")) != conn.account_id
    ):
        raise WriteBlocked(
            "Meta bekräftade inte att objektet tillhör det valda annonskontot."
        )
    identity_field = {
        "campaign": "objective",
        "adset": "campaign_id",
        "ad": "adset_id",
    }[level]
    if not data.get(identity_field):
        raise WriteBlocked("Meta bekräftade inte den valda objektnivån.")
    return {key: data[key] for key in fields.split(",") if key in data}


def website_pixel_ids(specs):
    """Extract explicit website pixels and flag incomplete tracking specs."""
    pixels = set()
    if not isinstance(specs, list):
        return pixels, False
    complete = True
    for spec in specs:
        if not isinstance(spec, dict):
            complete = False
            continue
        actions = spec.get("action.type")
        if isinstance(actions, str):
            actions = [actions]
        if not isinstance(actions, list) or not actions or not all(
            isinstance(action, str) and action for action in actions
        ):
            complete = False
            continue
        if "offsite_conversion" not in actions:
            if "fb_pixel" in spec:
                complete = False
            continue
        values = spec.get("fb_pixel")
        if not isinstance(values, list):
            values = [values]
        if not values:
            complete = False
        for value in values:
            if type(value) in (str, int) and re.fullmatch(meta_images.ACCOUNT_ID, str(value)):
                pixels.add(str(value))
            else:
                complete = False
    return pixels, complete


def ad_website_pixel(conn, ad_id, expected_pixel_id):
    try:
        row = entity(conn, "ad", ad_id, extra_fields="tracking_specs")
    except meta_images.MetaRejected as exc:
        return {
            "ad_id": ad_id, "status": "unavailable",
            "reason": "meta_rejected", "meta_code": exc.code,
        }
    except WriteBlocked:
        return {"ad_id": ad_id, "status": "unavailable", "reason": "ad_read_failed"}

    specs = row.get("tracking_specs")
    pixels, complete = website_pixel_ids(specs)
    item = {
        "ad_id": ad_id,
        "name": row.get("name"),
        "ad_set_id": str(row["adset_id"]),
        "pixel_ids_in_tracking_specs": sorted(pixels),
    }
    if expected_pixel_id in pixels:
        return {**item, "status": "match"}
    if not complete:
        return {
            **item,
            "status": "unavailable",
            "reason": "tracking_specs_unreturned" if specs is None else "tracking_specs_incomplete",
        }
    return {**item, "status": "different_pixel" if pixels else "not_listed"}


def check_website_pixels(owner, account_id, ad_ids, expected_pixel_id):
    conn = personal(owner, account_id)
    info = account(conn)
    requested = list(dict.fromkeys(ad_ids))
    with ThreadPoolExecutor(max_workers=min(5, len(requested))) as executor:
        items = list(executor.map(
            lambda ad_id: ad_website_pixel(conn, ad_id, expected_pixel_id), requested
        ))
    return {
        "account": info,
        "expected_pixel_id": expected_pixel_id,
        "source": "ad.tracking_specs",
        "items": items,
    }


def page(body, account_id, limit):
    rows = body.get("data")
    if (
        not isinstance(rows, list)
        or len(rows) > limit
        or any(
            not isinstance(row, dict) or str(row.get("account_id")) != account_id
            for row in rows
        )
    ):
        raise WriteBlocked("Meta returnerade ingen kontobunden resultatsida.")
    return rows, next_cursor(body)


def next_cursor(body):
    paging = body.get("paging")
    if not isinstance(paging, dict) or not paging.get("next"):
        return None
    cursors = paging.get("cursors")
    after = cursors.get("after") if isinstance(cursors, dict) else None
    if not isinstance(after, str) or not 1 <= len(after) <= 4096:
        raise WriteBlocked("Meta angav en nästa sida utan giltig sidmarkör.")
    # Never follow Meta's paging URL, which may contain a token.
    return after


def paging_params(limit, cursor):
    return {"limit": limit, **({"after": cursor} if cursor else {})}


ACTIVITY_FIELDS = (
    "event_time", "event_type", "object_id", "object_type", "object_name",
    "application_name", "translated_event_type",
)


def list_activity(owner, account_id, since, until, limit, cursor):
    days = (until - since).days + 1
    if not 1 <= days <= 31 or until == date.max:
        raise WriteBlocked("Välj ett datumintervall på 1–31 dagar.")

    def epoch(day):
        return int(datetime.combine(day, time.min, tzinfo=timezone.utc).timestamp())

    conn = personal(owner, account_id)
    body = meta_images.graph(
        conn,
        "GET",
        "/activities",
        params={
            "fields": ",".join(ACTIVITY_FIELDS),
            "since": epoch(since),
            "until": epoch(until + timedelta(days=1)),
            **paging_params(limit, cursor),
        },
    )
    rows = body.get("data")
    if not isinstance(rows, list) or len(rows) > limit or any(
        not isinstance(row, dict)
        or not row.get("event_time")
        or not row.get("event_type")
        or ("account_id" in row and str(row["account_id"]) != account_id)
        for row in rows
    ):
        raise WriteBlocked("Meta returnerade ingen giltig aktivitetssida.")
    return {
        "account_id": account_id,
        "since": since.isoformat(),
        "until": until.isoformat(),
        "timezone": "UTC",
        "items": [
            {
                field: row[field]
                for field in ACTIVITY_FIELDS
                if isinstance(row.get(field), str)
            }
            for row in rows
        ],
        "next_cursor": next_cursor(body),
    }


def list_entities(
    owner, account_id, level, limit, cursor, *, parent_level=None, parent_id=None
):
    conn = personal(owner, account_id)
    info = account(conn)
    if parent_id:
        entity(conn, parent_level, parent_id)
    data = meta_images.graph(
        conn,
        "GET",
        EDGES[level],
        object_id=parent_id,
        params={"fields": FIELDS[level], **paging_params(limit, cursor)},
    )
    rows, after = page(data, account_id, limit)
    output = []
    for row in rows:
        if parent_id and str(row.get(f"{parent_level}_id")) != parent_id:
            raise WriteBlocked(
                "Meta returnerade ett objekt från en annan överordnad annonsgrupp."
            )
        entry = {key: row[key] for key in FIELDS[level].split(",") if key in row}
        for field in ("daily_budget", "lifetime_budget"):
            if field in entry:
                entry[field] = budget_amount(
                    provider_budget(entry[field]), info["currency"]
                )
        output.append(entry)
    return {"account": info, "level": level, "items": output, "next_cursor": after}


def insights(
    owner, account_id, level, since: date, until: date, entity_id, limit, cursor
):
    if since > until:
        raise WriteBlocked("Startdatum måste vara före eller lika med slutdatum.")
    if entity_id and level == "account":
        raise WriteBlocked("Ett objekt-ID kräver nivån campaign, adset eller ad.")
    conn = personal(owner, account_id)
    info = account(conn)
    if entity_id:
        entity(conn, level, entity_id)
    params = {
        "fields": INSIGHT_FIELDS + INSIGHT_LEVEL_FIELDS[level],
        "level": level,
        "time_range": json.dumps(
            {"since": since.isoformat(), "until": until.isoformat()}
        ),
        "action_report_time": "impression",
        "use_unified_attribution_setting": "true",
        **paging_params(limit, cursor),
    }
    try:
        data = meta_images.graph(
            conn, "GET", "/insights", object_id=entity_id, params=params
        )
    except meta_images.MetaRejected as exc:
        raise WriteBlocked(
            f"{exc} Vid behörighetsfel för Insights, kontrollera ads_read i Metas app och anslut igen."
        ) from None
    rows, after = page(data, account_id, limit)
    if entity_id and any(str(row.get(f"{level}_id")) != entity_id for row in rows):
        raise WriteBlocked("Meta returnerade resultat för ett annat objekt.")
    fields = params["fields"].split(",")
    return {
        "account": info,
        "level": level,
        "since": since.isoformat(),
        "until": until.isoformat(),
        "action_report_time": "impression",
        "uses_ad_set_attribution": True,
        "rows": [{key: row[key] for key in fields if key in row} for row in rows],
        "next_cursor": after,
    }
