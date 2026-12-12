"""Review the full Meta status-change scope and enforce account budget limits."""

import json
import os
import re

from ads_mcp import meta_images, meta_reporting as reporting
from ads_mcp.write_policy import WriteBlocked

LIMITS_ENV = "META_MCP_BUDGET_LIMITS"
BUDGET_FIELDS = ("daily_budget", "lifetime_budget")
LIMIT_KEYS = {
    "daily_budget": "max_daily_minor",
    "lifetime_budget": "max_lifetime_minor",
}
PERCENT_KEYS = ("max_increase_percent", "max_decrease_percent")
BUDGET_DETAILS = {
    "campaign": "updated_time,spend_cap,is_adset_budget_sharing_enabled",
    "adset": "updated_time,start_time,end_time,daily_spend_cap,lifetime_spend_cap",
    "ad": "updated_time,creative",
}
STATUSES = {"ACTIVE", "PAUSED", "ARCHIVED", "DELETED"}
PAGE_SIZE = 50
MAX_CHILDREN = 250
INCOMPLETE = (
    "Meta kunde inte bekräfta alla annonsenheter i hierarkin. "
    "Skapa ett förslag för en mindre del eller granska i Ads Manager."
)
INVALID_LIMITS = f"Kontrollera den ogiltiga Meta-budgetkonfigurationen {LIMITS_ENV}."


def budget_limits(account):
    """Read operator-managed limits, in the account's Meta minor currency units."""
    try:
        limits = json.loads(os.getenv(LIMITS_ENV, "{}"))
    except ValueError:
        raise WriteBlocked(INVALID_LIMITS) from None
    if not isinstance(limits, dict):
        raise WriteBlocked(INVALID_LIMITS)
    if account["id"] not in limits:
        return {}
    configured = limits[account["id"]]
    allowed = {"currency", *LIMIT_KEYS.values(), *PERCENT_KEYS}
    if (
        not isinstance(configured, dict)
        or set(configured) - allowed
        or configured.get("currency") != account["currency"]
        or any(
            type(value) is not int
            or value < 0
            or (key == "max_decrease_percent" and value > 100)
            or (key in LIMIT_KEYS.values() and value > 10**18 - 1)
            for key, value in configured.items()
            if key != "currency"
        )
    ):
        raise WriteBlocked(INVALID_LIMITS)
    return configured


def check_budget(account, field, amount, *, previous=None, limits=None):
    if limits is None:
        limits = budget_limits(account)
    cap = limits.get(LIMIT_KEYS[field])
    if cap is not None and amount > cap:
        bound = reporting.budget_amount(cap, account["currency"])
        raise WriteBlocked(
            f"Beloppet överskrider kontots Meta-gräns på {bound['amount']} {bound['currency']}."
        )
    if previous is None:
        return
    key = "max_increase_percent" if amount > previous else "max_decrease_percent"
    percent = limits.get(key)
    if percent is not None and abs(amount - previous) * 100 > previous * percent:
        raise WriteBlocked(
            f"Budgetändringen överskrider kontots procentgräns på {percent} %."
        )


def check_created_budget(change):
    body = change["after"]
    for field in BUDGET_FIELDS:
        if field in body:
            check_budget(change["account"], field, body[field])


def identifier(value):
    if type(value) not in (str, int) or not re.fullmatch(
        meta_images.ACCOUNT_ID, str(value)
    ):
        raise WriteBlocked(INCOMPLETE)
    return str(value)


def state(level, row):
    configured = row.get("configured_status")
    name = row.get("name")
    if configured not in STATUSES or not isinstance(name, str) or not name.strip():
        raise WriteBlocked(INCOMPLETE)
    entry = {
        "id": identifier(row.get("id")),
        "name": name,
        "configured_status": configured,
        "effective_status": row.get("effective_status"),
    }
    if level in {"adset", "ad"}:
        entry["campaign_id"] = identifier(row.get("campaign_id"))
    if level == "ad":
        entry["adset_id"] = identifier(row.get("adset_id"))
        raw_creative = row.get("creative")
        entry["creative_id"] = (
            identifier(raw_creative.get("id"))
            if isinstance(raw_creative, dict)
            else None
        )
    monetary = {
        "campaign": (*BUDGET_FIELDS, "spend_cap"),
        "adset": (*BUDGET_FIELDS, "daily_spend_cap", "lifetime_spend_cap"),
        "ad": (),
    }[level]
    entry.update({key: reporting.provider_budget(row.get(key)) for key in monetary})
    extras = {
        "campaign": ("objective", "is_adset_budget_sharing_enabled"),
        "adset": ("start_time", "end_time"),
        "ad": (),
    }[level]
    entry.update({key: row.get(key) for key in ("updated_time", *extras)})
    return entry


def checked_entity(conn, level, entity_id):
    return state(
        level,
        reporting.entity(
            conn, level, entity_id, extra_fields=BUDGET_DETAILS[level]
        ),
    )


def children(conn, level, parent_level, parent_id):
    """Use only the original object edge and opaque cursors, never a next URL."""
    cursor = None
    rows = {}
    cursors = set()
    fields = f"{reporting.FIELDS[level]},{BUDGET_DETAILS[level]}"
    while True:
        body = meta_images.graph(
            conn,
            "GET",
            reporting.EDGES[level],
            object_id=parent_id,
            params={"fields": fields, **reporting.paging_params(PAGE_SIZE, cursor)},
        )
        page, cursor = reporting.page(body, conn.account_id, PAGE_SIZE)
        for raw in page:
            row = state(level, raw)
            if row["id"] in rows or row[f"{parent_level}_id"] != parent_id:
                raise WriteBlocked(INCOMPLETE)
            rows[row["id"]] = row
        if cursor is None:
            break
        if not page or cursor in cursors or len(rows) >= MAX_CHILDREN:
            raise WriteBlocked(INCOMPLETE)
        cursors.add(cursor)
    if len(rows) > MAX_CHILDREN:
        raise WriteBlocked(INCOMPLETE)
    return {key: rows[key] for key in sorted(rows)}


def snapshot(conn, level, entity_id):
    target = checked_entity(conn, level, entity_id)
    campaign = (
        target
        if level == "campaign"
        else checked_entity(conn, "campaign", target["campaign_id"])
    )
    if level == "campaign":
        sets = children(conn, "adset", "campaign", entity_id)
        ads = children(conn, "ad", "campaign", entity_id)
    else:
        adset = (
            target if level == "adset"
            else checked_entity(conn, "adset", target["adset_id"])
        )
        sets = {adset["id"]: adset}
        ads = (
            children(conn, "ad", "adset", entity_id)
            if level == "adset"
            else {target["id"]: target}
        )
    if any(row["campaign_id"] != campaign["id"] for row in sets.values()) or any(
        row["campaign_id"] != campaign["id"] or row["adset_id"] not in sets
        for row in ads.values()
    ):
        raise WriteBlocked(INCOMPLETE)
    ancestors = []
    if level != "campaign":
        ancestors.append(campaign)
    if level == "ad":
        ancestors.append(adset)
    if any(row["configured_status"] not in {"ACTIVE", "PAUSED"} for row in ancestors):
        raise WriteBlocked("Ett överordnat objekt är arkiverat eller borttaget.")
    return {"target": target, "campaign": campaign, "ad_sets": sets, "ads": ads}


def activation_scope(level, snapshot):
    target = snapshot["target"]
    campaign = snapshot["campaign"]
    sets = snapshot["ad_sets"]
    ancestors = []
    if level != "campaign":
        ancestors.append({"level": "campaign", **campaign})
    if level == "ad":
        ancestors.append({"level": "adset", **sets[target["adset_id"]]})

    def active_after(row):
        return row["id"] == target["id"] or row["configured_status"] == "ACTIVE"

    campaign_active = active_after(campaign)
    ad_sets = [
        {
            **row,
            "would_enable_delivery": campaign_active and active_after(row),
        }
        for row in sets.values()
    ]
    ads = [
        {
            **row,
            "would_enable_delivery": (
                campaign_active
                and active_after(sets[row["adset_id"]])
                and active_after(row)
            ),
        }
        for row in snapshot["ads"].values()
    ]
    return ancestors, ad_sets, ads


def budgets(level, activation, account, *, enforce=False):
    campaign = activation["campaign"]
    ad_sets = list(activation["ad_sets"].values())
    currency = account["currency"]
    limits = budget_limits(account) if enforce else {}
    _, scope_sets, _ = activation_scope(level, activation)
    relevant_sets = {
        row["id"]
        for row in scope_sets
        if row["would_enable_delivery"] or level != "campaign"
    }
    entries = []
    for budget_level, row in [("campaign", campaign), *(("adset", item) for item in ad_sets)]:
        for field in BUDGET_FIELDS:
            amount = row[field]
            if amount is None:
                continue
            if enforce and (
                budget_level == "campaign" or row["id"] in relevant_sets
            ):
                check_budget(account, field, amount, limits=limits)
            entries.append(
                {
                    "level": budget_level,
                    "id": row["id"],
                    "name": row["name"],
                    "period": field,
                    "shared": budget_level == "campaign",
                    **reporting.budget_amount(amount, currency),
                }
            )
    if enforce and not any(campaign[key] for key in BUDGET_FIELDS) and any(
        not any(activation["ad_sets"][set_id][field] for field in BUDGET_FIELDS)
        for set_id in relevant_sets
    ):
        raise WriteBlocked(
            "Meta bekräftade ingen budget för en berörd annonsuppsättning."
        )
    return entries


def review(change):
    activation = change["activation"]
    level = change["level"]
    ancestors, ad_sets, ads = activation_scope(level, activation)
    return {
        "target": activation["target"],
        "ancestors": ancestors,
        "ad_sets": ad_sets if level == "campaign" else [],
        "ads": ads,
        "budgets": budgets(level, activation, change["account"]),
        "note": (
            "Konfigurerad aktiv status kan starta leverans och annonskostnader. "
            "Listan utgår från objektens inställningar. Meta avgör faktisk leverans. "
            "Pausa samma objekt igen om ändringen behöver återställas."
        ),
    }
