"""Read-only delivery diagnostics and targeting lookup for a Meta ad account."""

import json
import re
from collections import Counter
from datetime import datetime, timezone

from ads_mcp import meta_images, meta_reporting as reporting
from ads_mcp.write_policy import WriteBlocked

ACCOUNT_FIELDS = (
    "id,account_id,name,account_status,disable_reason,spend_cap,amount_spent,"
    "failed_delivery_checks"
)
ACCOUNT_STATES = {
    1: "ACTIVE",
    2: "DISABLED",
    3: "UNSETTLED",
    7: "PENDING_RISK_REVIEW",
    8: "PENDING_SETTLEMENT",
    9: "IN_GRACE_PERIOD",
    100: "PENDING_CLOSURE",
    101: "CLOSED",
}
NON_ACTIVE_ACCOUNTS = {2, 3, 7, 100, 101}
LIMITED_READ = {10, 100, 200}
CONFIGURED_BLOCKERS = {"PAUSED", "ARCHIVED", "DELETED"}
EFFECTIVE_BLOCKERS = CONFIGURED_BLOCKERS | {
    "CAMPAIGN_PAUSED",
    "ADSET_PAUSED",
    "DISAPPROVED",
    "PENDING_BILLING_INFO",
}
SCHEDULE_FIELDS = {
    "campaign": ("start_time", "stop_time"),
    "adset": ("start_time", "end_time"),
    "ad": ("ad_schedule_start_time", "ad_schedule_end_time"),
}
DIAGNOSTIC_FIELDS = {
    "campaign": "issues_info",
    "adset": "issues_info,review_feedback",
    "ad": "issues_info,failed_delivery_checks,ad_review_feedback",
}
MAX_INSPECTED_CHILDREN = 25
NUMBER = re.compile(r"[0-9]{1,20}")
STATUS = re.compile(r"[A-Z][A-Z_]{0,49}")
# Provider text is data. Avoid carrying bearer credentials or provider links into the chat.
SENSITIVE_TEXT = re.compile(
    r"https?://\S+|\b(?:bearer\s+|(?:access_token|appsecret_proof)\s*[=:]\s*)[^\s&,;]+",
    re.IGNORECASE,
)


def nonnegative(value):
    if type(value) in (str, int) and NUMBER.fullmatch(str(value)):
        return int(value)
    return None


def short_text(value, limit=500):
    if not isinstance(value, str):
        return None
    cleaned = SENSITIVE_TEXT.sub("[utelämnat]", value)
    cleaned = " ".join(cleaned.split())
    return cleaned[:limit] or None


def status_code(value):
    return value if isinstance(value, str) and STATUS.fullmatch(value) else None


def notes(entries, keys):
    if not isinstance(entries, list):
        return []
    output = []
    for item in entries[:10]:
        if not isinstance(item, dict):
            continue
        note = {}
        for key in keys:
            value = (
                nonnegative(item.get(key))
                if key == "error_code"
                else short_text(item.get(key))
            )
            if value is not None:
                note[key] = value
        if note:
            output.append(note)
    return output


def delivery_checks(row):
    return notes(
        row.get("failed_delivery_checks"), ("check_name", "summary", "description")
    )


def read_account(conn):
    try:
        row = meta_images.graph(conn, "GET", params={"fields": ACCOUNT_FIELDS})
    except meta_images.MetaRejected as exc:
        if exc.code not in LIMITED_READ:
            raise
        return {**meta_images.target(conn), "provider_diagnostics_available": False}
    account = meta_images.account_details(row, conn.account_id)
    status = nonnegative(row.get("account_status"))
    spent = nonnegative(row.get("amount_spent"))
    cap = nonnegative(row.get("spend_cap"))
    return {
        **account,
        "provider_diagnostics_available": status is not None,
        "status_code": status,
        "status": ACCOUNT_STATES.get(status),
        "disable_reason_code": nonnegative(row.get("disable_reason")),
        "spend_cap_reached": (
            None
            if cap is None or (cap > 0 and spent is None)
            else bool(cap and spent >= cap)
        ),
        "meta_delivery_checks": delivery_checks(row),
    }


def parent_id(row, field):
    value = str(row.get(field, ""))
    if not re.fullmatch(meta_images.ACCOUNT_ID, value):
        raise WriteBlocked("Meta bekräftade inte objektets överordnade annonsstruktur.")
    return value


def read_entity(conn, level, entity_id):
    extra = ",".join((*SCHEDULE_FIELDS[level], DIAGNOSTIC_FIELDS[level]))
    try:
        return reporting.entity(conn, level, entity_id, extra_fields=extra), True
    except meta_images.MetaRejected as exc:
        if exc.code not in LIMITED_READ:
            raise
        return reporting.entity(conn, level, entity_id), False


def hierarchy(conn, level, entity_id):
    target = read_entity(conn, level, entity_id)
    row, _ = target
    if level == "campaign":
        return {"campaign": target}
    campaign_id = parent_id(row, "campaign_id")
    campaign = read_entity(conn, "campaign", campaign_id)
    if level == "adset":
        return {"campaign": campaign, "adset": target}
    adset = read_entity(conn, "adset", parent_id(row, "adset_id"))
    if parent_id(adset[0], "campaign_id") != campaign_id:
        raise WriteBlocked(
            "Meta returnerade en annonsuppsättning från en annan kampanj."
        )
    return {"campaign": campaign, "adset": adset, "ad": target}


def parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def feedback_items(row):
    plain = short_text(row.get("review_feedback"))
    if plain:
        return [{"message": plain}]
    report = row.get("ad_review_feedback")
    if not isinstance(report, dict):
        return []
    groups = {"global": report.get("global")}
    placements = report.get("placement_specific")
    if isinstance(placements, dict):
        for placement, item in list(placements.items())[:8]:
            if isinstance(placement, str) and placement != "global":
                groups[placement] = item
    items = []
    for area, values in groups.items():
        if isinstance(values, dict):
            for reason, value in list(values.items())[:5]:
                message = short_text(value)
                if message:
                    items.append(
                        {
                            "area": short_text(area, 60),
                            "reason": short_text(reason, 60),
                            "message": message,
                        }
                    )
    return items


def entity_details(level, row, available):
    start_field, end_field = SCHEDULE_FIELDS[level]
    start, end = parse_time(row.get(start_field)), parse_time(row.get(end_field))
    return {
        "id": str(row["id"]),
        "name": short_text(row.get("name"), 160),
        "configured_status": status_code(row.get("configured_status")),
        "effective_status": status_code(row.get("effective_status")),
        "start_time": start.isoformat() if start else None,
        "end_time": end.isoformat() if end else None,
        "provider_diagnostics_available": available,
        "meta_issues": notes(
            row.get("issues_info"),
            ("error_code", "error_summary", "error_message", "error_type", "level"),
        ),
        "meta_delivery_checks": delivery_checks(row),
        "meta_review_feedback": feedback_items(row),
    }


def blockers(account, objects, now):
    findings = []
    if account.get("status_code") in NON_ACTIVE_ACCOUNTS:
        findings.append(
            {"level": "account", "reason": account["status"], "field": "account_status"}
        )
    if account.get("spend_cap_reached"):
        findings.append(
            {"level": "account", "reason": "SPEND_CAP_REACHED", "field": "spend_cap"}
        )
    for level, row in objects.items():
        configured, effective = row["configured_status"], row["effective_status"]
        if configured in CONFIGURED_BLOCKERS:
            findings.append(
                {"level": level, "reason": configured, "field": "configured_status"}
            )
        if effective in EFFECTIVE_BLOCKERS and effective != configured:
            findings.append(
                {"level": level, "reason": effective, "field": "effective_status"}
            )
        # Account/campaign start and end are not the schedule of a specific ad set.
        if level != "campaign":
            started, ends = parse_time(row["start_time"]), parse_time(row["end_time"])
            if started and started > now:
                findings.append(
                    {
                        "level": level,
                        "reason": "SCHEDULE_NOT_STARTED",
                        "field": "start_time",
                    }
                )
            if ends and ends <= now:
                findings.append(
                    {"level": level, "reason": "SCHEDULE_ENDED", "field": "end_time"}
                )
    return findings


def child_statuses(conn, level, entity_id):
    if level == "ad":
        return None
    try:
        body = meta_images.graph(
            conn,
            "GET",
            "/ads",
            object_id=entity_id,
            params={"fields": reporting.FIELDS["ad"], "limit": MAX_INSPECTED_CHILDREN},
        )
        rows, after = reporting.page(body, conn.account_id, MAX_INSPECTED_CHILDREN)
    except WriteBlocked:
        return {"status": "unavailable"}
    if any(str(row.get(f"{level}_id")) != entity_id for row in rows):
        raise WriteBlocked(
            "Meta returnerade annonser från en annan överordnad annonsstruktur."
        )
    counts = Counter(
        status_code(row.get("effective_status")) or "UNKNOWN" for row in rows
    )
    return {
        "status": "reported",
        "ads_inspected": len(rows),
        "complete": after is None,
        "effective_status_counts": dict(counts),
    }


def period_delivery(conn, level, entity_id, since, until):
    if since is None:
        return None
    period = {"since": since.isoformat(), "until": until.isoformat()}
    output = {**period, "impressions": None}
    try:
        body = meta_images.graph(
            conn,
            "GET",
            "/insights",
            object_id=entity_id,
            params={
                "fields": f"account_id,{level}_id,date_start,date_stop,impressions",
                "level": level,
                "time_range": json.dumps(period),
                "limit": 1,
            },
        )
        rows, after = reporting.page(body, conn.account_id, 1)
    except WriteBlocked:
        return {**output, "status": "unavailable"}
    if not rows:
        return {**output, "status": "no_data"}
    row = rows[0]
    if str(row.get(f"{level}_id")) != entity_id:
        raise WriteBlocked("Meta returnerade leveransdata för ett annat objekt.")
    if after or (row.get("date_start"), row.get("date_stop")) != (
        period["since"],
        period["until"],
    ):
        return {**output, "status": "unavailable"}
    impressions = nonnegative(row.get("impressions"))
    if impressions is None:
        return {**output, "status": "unavailable"}
    return {
        **output,
        "impressions": impressions,
        "status": (
            "impressions_reported" if impressions else "zero_impressions_reported"
        ),
    }


def diagnose_delivery(owner, account_id, level, entity_id, since=None, until=None):
    if (since is None) != (until is None) or (since is not None and since > until):
        raise WriteBlocked("Ange både start- och slutdatum med startdatum först.")
    conn = reporting.personal(owner, account_id)
    account = read_account(conn)
    objects = {
        key: entity_details(key, *value)
        for key, value in hierarchy(conn, level, entity_id).items()
    }
    now = datetime.now(timezone.utc)
    findings = blockers(account, objects, now)
    children = child_statuses(conn, level, entity_id)
    if children and children.get("complete"):
        counts = children["effective_status_counts"]
        if not counts or counts.keys() <= EFFECTIVE_BLOCKERS:
            findings.append(
                {
                    "level": level,
                    "field": "child_ads.effective_status",
                    "reason": "ALL_CHILD_ADS_BLOCKED" if counts else "NO_CHILD_ADS",
                }
            )
    current = objects[level]["effective_status"]
    state = "unknown"
    if findings:
        state = "blocker_reported"
    elif current == "PENDING_REVIEW":
        state = "pending_review"
    elif current == "IN_PROCESS":
        state = "processing"
    elif current == "WITH_ISSUES":
        state = "issues_reported"
    elif current == "ACTIVE":
        state = "active_status"
    return {
        "account": account,
        "level": level,
        "entity_id": entity_id,
        "hierarchy": objects,
        "current": state,
        "current_blockers": findings,
        "child_ads": children,
        "period_delivery": period_delivery(conn, level, entity_id, since, until),
        "checked_at": now.isoformat(),
    }


def search_interests(owner, account_id, query, limit=20):
    query = query.strip()
    if not 2 <= len(query) <= 100 or any(ord(char) < 32 for char in query):
        raise WriteBlocked("Skriv ett intresse med 2–100 tecken.")
    if not 1 <= limit <= 50:
        raise WriteBlocked("Ange mellan 1 och 50 intressen.")
    conn = reporting.personal(owner, account_id)
    account = meta_images.target(conn)
    response = meta_images.graph(
        conn,
        "GET",
        "/targetingsearch",
        params={
            "q": query,
            "whitelisted_types": json.dumps(["interests"]),
            "fields": "id,name,type,path",
            "limit": limit,
        },
    )
    rows = response.get("data")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise WriteBlocked("Meta returnerade ingen giltig lista över intressen.")
    interests = {}
    for row in rows[:limit]:
        interest_id, name = str(row.get("id", "")), short_text(row.get("name"), 160)
        if (
            row.get("type") not in (None, "interests", "adinterest", "interest")
            or not re.fullmatch(meta_images.ACCOUNT_ID, interest_id)
            or not name
        ):
            continue
        path = row.get("path")
        interests[interest_id] = {
            "id": interest_id,
            "name": name,
            "path": (
                [cleaned for part in path[:10] if (cleaned := short_text(part, 100))]
                if isinstance(path, list)
                else []
            ),
        }
    paging = response.get("paging")
    return {
        "account": account,
        "interests": list(interests.values()),
        "may_have_more": len(rows) > limit
        or bool(isinstance(paging, dict) and paging.get("next")),
    }


def estimate_reach(owner, account_id, ad_set_id):
    conn = reporting.personal(owner, account_id)
    account = meta_images.target(conn)
    reporting.entity(conn, "adset", ad_set_id)
    result = {
        "account": account,
        "ad_set_id": ad_set_id,
        "metric": "estimated_monthly_active_people",
        "status": "unavailable",
        "lower_bound": None,
        "upper_bound": None,
    }
    try:
        response = meta_images.graph(
            conn,
            "GET",
            "/delivery_estimate",
            object_id=ad_set_id,
            params={
                "fields": "estimate_ready,estimate_mau_lower_bound,estimate_mau_upper_bound"
            },
        )
    except meta_images.MetaRejected as exc:
        if exc.code not in LIMITED_READ:
            raise
        return result
    rows = response.get("data")
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return result
    row = rows[0]
    if row.get("estimate_ready") is False:
        return {**result, "status": "not_ready"}
    lower = nonnegative(row.get("estimate_mau_lower_bound"))
    upper = nonnegative(row.get("estimate_mau_upper_bound"))
    if (
        row.get("estimate_ready") is not True
        or lower is None
        or upper is None
        or lower > upper
    ):
        return result
    return {**result, "status": "estimated", "lower_bound": lower, "upper_bound": upper}


def search_cities(owner, account_id, query, country, limit):
    query = query.strip()
    if not 2 <= len(query) <= 100 or any(ord(char) < 32 for char in query):
        raise WriteBlocked("Ange en ort med 2–100 tecken.")
    conn = reporting.personal(owner, account_id)
    account = meta_images.target(conn)
    response = meta_images.graph(conn, "GET", "/search", params={
        "type": "adgeolocation", "q": query, "country_code": country,
        "location_types": json.dumps(["city"]), "limit": limit,
    })
    rows = response.get("data")
    if not isinstance(rows, list):
        raise WriteBlocked("Meta visade inga verifierbara ortsuppgifter.")
    cities = {}
    for row in rows[:limit]:
        if not isinstance(row, dict) or row.get("type") != "city" or row.get("country_code") != country:
            continue
        key = str(row.get("key", ""))
        name = short_text(row.get("name"), 160)
        if name and re.fullmatch(meta_images.ACCOUNT_ID, key):
            cities[key] = {"key": key, "name": name, "country": country,
                           "region": short_text(row.get("region"), 160)}
    return {"account": account, "cities": list(cities.values())}
