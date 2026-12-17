"""Snap Ads: one reviewed change per durable, member-bound approval."""

import http.client
import json
import os
import re
import time
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from ads_mcp import snapchat as api, snapchat_auth as auth
from ads_mcp.write_policy import WriteBlocked, WritePolicy, digest
from ads_mcp.write_store import FirestorePlanStore, check_plan

APPROVAL_PATH = "/snapchat/approvals"
PARENT = {
    "campaign": ("adaccounts", "ad_account_id"),
    "adsquad": ("campaigns", "campaign_id"),
    "ad": ("adsquads", "ad_squad_id"),
    "creative": ("adaccounts", "ad_account_id"),
}
FIELDS = (
    "id",
    "name",
    "status",
    "updated_at",
    "daily_budget_micro",
    "lifetime_budget_micro",
    "type",
    "creative_id",
    "start_time",
    "end_time",
    "objective_v2_properties",
    "buy_model",
    "regulations",
    "campaign_budget_optimization",
    "optimization_goal",
    "bid_strategy",
    "placement_v2",
    "billing_event",
    "delivery_constraint",
)


class SnapStore(FirestorePlanStore):
    def __init__(self, settings):
        super().__init__(settings)
        self.plans = self.client.collection("viks_snapchat_plans")
        self.locks = self.client.collection("viks_snapchat_locks")


def policy():
    settings = replace(
        WritePolicy.load(),
        mode=os.getenv("SNAPCHAT_MCP_WRITE_MODE", "approval_required"),
    )
    settings.require_writes()
    return settings


def identity(owner):
    grant = auth.grant(owner, with_identity=True)
    if not grant:
        raise WriteBlocked(auth.RECONNECT)
    return grant


def entity(token, kind, key, *, check_targeting=False, activation=False):
    rows = list(api.unwrap(api.get(token, f"{kind}s/{api.checked_id(key)}"), kind))
    if len(rows) != 1 or rows[0].get("id") != key:
        raise WriteBlocked(api.INVALID)
    row = rows[0]
    parent = PARENT[kind][1]
    api.checked_id(row.get(parent))
    result = {k: row[k] for k in (*FIELDS, parent) if k in row}
    if check_targeting:
        result["targeting"] = row.get("targeting")
    if activation:
        for field in (
            "pacing_level",
            "lifetime_spend_cap_micro",
            "review_status",
            "top_snap_media_id",
        ):
            if field in row:
                result[field] = row[field]
        if kind == "creative":
            # Bind content to the approval without retaining URLs, trackers or copy.
            result["content_digest"] = digest(
                {
                    key: value
                    for key, value in row.items()
                    if key
                    not in (
                        "delivery_status",
                        "review_status",
                        "preview_url",
                        "thumbnail_url",
                    )
                }
            )
        if kind == "adsquad":
            result["targeting_digest"] = digest({"targeting": row.get("targeting")})
    return result


def path_to_account(
    token, account_id, kind, key, *, check_targeting=False, activation=False
):
    chain = {}
    while kind:
        row = entity(
            token,
            kind,
            key,
            check_targeting=check_targeting and kind == "adsquad",
            activation=activation,
        )
        chain[kind] = row
        key = row[PARENT[kind][1]]
        kind = {"ad": "adsquad", "adsquad": "campaign"}.get(kind)
    if key != account_id:
        raise WriteBlocked("Objektet tillhör ett annat annonskonto.")
    return chain


def insights(token, account_id, kind, key, start, end):
    if kind not in ("campaign", "adsquad", "ad"):
        raise WriteBlocked(api.INVALID)
    account, first, after, preliminary = api.period(token, account_id, start, end)
    if not re.fullmatch("[A-Z]{3}", account.get("currency") or ""):
        raise WriteBlocked("Annonskontots valuta kunde inte verifieras.")
    obj = path_to_account(token, account_id, kind, key)[kind]
    fields = api.DELIVERY + api.PURCHASE_METRICS
    row = api.total_row(token, kind + "s", key, first, after, fields)
    metrics = None
    if row:
        metrics = api.metric_values(row, fields)
        spend = metrics["spend"]
        purchases = metrics["conversion_purchases"]
        revenue = metrics["conversion_purchases_value"]
        metrics["purchase_roas"] = (
            round(revenue / spend, 4) if spend and revenue is not None else None
        )
        metrics["cost_per_purchase"] = (
            round(spend / purchases, 4) if purchases and spend is not None else None
        )
    return {
        "account": account,
        "level": kind,
        "id": key,
        "name": obj.get("name"),
        "period": [start.isoformat(), end.isoformat()],
        "preliminary": preliminary,
        "metrics": metrics,
        "attribution": {
            field: (row or {}).get(field)
            for field in ("swipe_up_attribution_window", "view_attribution_window")
        },
    }


def children(token, account_id, kind, parent):
    api.authorize(token, account_id)
    resource, field = PARENT[kind]
    if kind == "creative":
        if parent != account_id:
            raise WriteBlocked(api.INVALID)
    else:
        path_to_account(
            token, account_id, {"adsquad": "campaign", "ad": "adsquad"}[kind], parent
        )
    items = []
    for row in api.pages(token, f"{resource}/{api.checked_id(parent)}/{kind}s", kind):
        api.checked_id(row.get("id"))
        if row.get(field) != parent:
            raise WriteBlocked(api.INVALID)
        item = {k: row[k] for k in FIELDS if k in row}
        profile = row.get("profile_properties")
        if (
            kind == "creative"
            and isinstance(profile, dict)
            and profile.get("profile_id")
        ):
            item["profile_properties"] = {
                "profile_id": api.checked_id(profile["profile_id"])
            }
        items.append(item)
    return {"items": items}


def snapshot(token, account_id, kind, target, creative=None):
    account = api.authorize(token, account_id)
    if not re.fullmatch("[A-Z]{3}", account.get("currency") or ""):
        raise WriteBlocked("Annonskontots valuta kunde inte verifieras.")
    if kind == "media":
        from ads_mcp.snapchat_creative import media_snapshot

        return {"account": account, "media": media_snapshot(token, account_id, target)}
    chain = path_to_account(token, account_id, kind, target) if target else {}
    if creative:
        chain.update(path_to_account(token, account_id, "creative", creative))
    return {"account": account, **chain}


def activation_budgets(before):
    values = []
    owner = (
        "campaign"
        if before["campaign"].get("pacing_level") == "CAMPAIGN"
        else "adsquad"
    )
    levels = [("campaign", before["campaign"])]
    if "adsquad" in before:
        levels.append(("adsquad", before["adsquad"]))
    else:
        levels.extend(("adsquad", squad) for squad in before["active_squads"])
    for level, row in levels:
        for field in (
            "daily_budget_micro",
            "lifetime_budget_micro",
            "lifetime_spend_cap_micro",
        ):
            amount = row.get(field)
            if amount is None:
                continue
            if type(amount) is not int or amount <= 0:
                raise WriteBlocked(
                    "Snapchat angav en ogiltig budget eller kostnadsgräns."
                )
            values.append(
                {
                    "level": level,
                    "id": row["id"],
                    "name": row.get("name"),
                    "field": field,
                    "amount": str(Decimal(amount) / 1000000),
                    "currency": before["account"]["currency"],
                }
            )
    if any(
        level == owner and not any(item["id"] == row["id"] for item in values)
        for level, row in levels
    ):
        raise WriteBlocked("Det gick inte att verifiera budgeten för aktivering.")
    return values


def active_children(token, kind, parent_id, maximum):
    resource, field = PARENT[kind]
    children = {}
    for row in api.pages(
        token, f"{resource}/{api.checked_id(parent_id)}/{kind}s", kind
    ):
        key = api.checked_id(row.get("id"))
        if row.get(field) != parent_id or row.get("status") not in (
            "ACTIVE",
            "PAUSED",
            "DELETED",
        ):
            raise WriteBlocked(api.INVALID)
        if row["status"] != "ACTIVE":
            continue
        if key in children:
            raise WriteBlocked(api.INVALID)
        if len(children) >= maximum:
            raise WriteBlocked(
                "Aktiveringen omfattar fler än 10 aktiva annonsgrupper eller 25 aktiva annonser."
            )
        item = {k: row[k] for k in (*FIELDS, field, "review_status") if k in row}
        if kind == "adsquad":
            item["targeting_digest"] = digest({"targeting": row.get("targeting")})
        children[key] = item
    return [children[key] for key in sorted(children)]


def activation_snapshot(token, account_id, ad_id, kind="ad", *, after=False):
    if kind not in ("campaign", "adsquad", "ad"):
        raise WriteBlocked(api.INVALID)
    account = api.authorize(token, account_id)
    if account.get("id") != account_id or not re.fullmatch(
        "[A-Z]{3}", account.get("currency") or ""
    ):
        raise WriteBlocked(api.INVALID)
    chain = path_to_account(token, account_id, kind, ad_id, activation=True)
    if chain[kind].get("status") != ("ACTIVE" if after else "PAUSED"):
        raise WriteBlocked("Objektet har inte förväntad status för aktivering.")
    if kind == "campaign":
        chain["active_squads"] = active_children(token, "adsquad", ad_id, 10)
        squads = chain["active_squads"]
    else:
        squads = [chain["adsquad"]]
    for row in [chain["campaign"], *squads]:
        if row.get("status") not in ("ACTIVE", "PAUSED"):
            raise WriteBlocked(
                "Kampanjens eller annonsgruppens status kan inte verifieras."
            )
        if row.get("end_time") and not after:
            end = datetime.fromisoformat(row["end_time"].replace("Z", "+00:00"))
            if end.tzinfo is None or end.timestamp() <= time.time():
                raise WriteBlocked("Kampanjen eller annonsgruppen har avslutats.")
    creatives = {}
    if kind != "ad":
        chain["active_ads"] = []
        for squad in squads:
            chain["active_ads"].extend(
                active_children(token, "ad", squad["id"], 25 - len(chain["active_ads"]))
            )
        ads = chain["active_ads"]
    else:
        ads = [chain["ad"]]
    for ad in ads:
        cid = api.checked_id(ad.get("creative_id"))
        if cid not in creatives:
            creatives[cid] = path_to_account(
                token, account_id, "creative", cid, activation=True
            )["creative"]
        if (
            ad.get("review_status") == "REJECTED"
            or creatives[cid].get("review_status") == "REJECTED"
        ):
            raise WriteBlocked("Annonsen eller materialet är underkänt av Snapchat.")
        if kind == "ad":
            chain["creative"] = creatives[cid]
        else:
            ad["creative"] = creatives[cid]
    before = {"account": account, **chain}
    activation_budgets(before)
    return before


def preview_activation(owner, account_id, ad_id, kind="ad"):
    return preview(owner, account_id, kind, "activate", ad_id)


def name_of(name):
    if (
        not isinstance(name, str)
        or not name.strip()
        or len(name) > 120
        or not name.isprintable()
    ):
        raise WriteBlocked("Ange ett namn med 1–120 tecken.")
    return name.strip()


def traffic_squad(before, name, amount, currency, country, min_age, start, end):
    campaign = before["campaign"]
    if (
        campaign.get("buy_model") != "AUCTION"
        or campaign.get("status") not in ("ACTIVE", "PAUSED")
        or (campaign.get("objective_v2_properties") or {}).get("objective_v2_type")
        != "TRAFFIC"
        or campaign.get("daily_budget_micro")
        or campaign.get("lifetime_budget_micro")
        or campaign.get("campaign_budget_optimization")
        or (campaign.get("regulations") or {}).get("restricted_delivery_signals")
    ):
        raise WriteBlocked(
            "Välj en vanlig trafikkampanj utan kampanjbudget eller reglerat innehåll."
        )
    if (
        currency != before["account"]["currency"]
        or not re.fullmatch(r"(?:[1-9][0-9]{0,8}|0)(?:[.][0-9]{1,2})?", amount or "")
        or Decimal(amount) <= 0
    ):
        raise WriteBlocked(
            "Ange en positiv dagsbudget i kontots valuta med högst två decimaler."
        )
    if (
        not re.fullmatch("[a-zA-Z]{2}", country or "")
        or type(min_age) is not int
        or not 18 <= min_age <= 50
    ):
        raise WriteBlocked("Välj ett land och en minimiålder mellan 18 och 50 år.")
    if not start or not end or start.tzinfo is None or end.tzinfo is None:
        raise WriteBlocked("Ange start- och sluttid med tidszon.")

    def utc_stamp(value):
        return (
            value.astimezone(timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )

    start_at, end_at = utc_stamp(start), utc_stamp(end)

    def parse(value):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))

    if (
        start.timestamp() <= time.time()
        or start_at >= end_at
        or not campaign.get("start_time")
        or parse(start_at) < parse(campaign["start_time"])
        or (campaign.get("end_time") and parse(end_at) > parse(campaign["end_time"]))
    ):
        raise WriteBlocked("Välj ett framtida intervall inom kampanjens period.")
    return {
        "campaign_id": campaign["id"],
        "name": name_of(name),
        "status": "PAUSED",
        "type": "SNAP_ADS",
        "start_time": start_at,
        "end_time": end_at,
        "daily_budget_micro": int(Decimal(amount) * 1000000),
        "delivery_constraint": "DAILY_BUDGET",
        "billing_event": "IMPRESSION",
        "bid_strategy": "AUTO_BID",
        "optimization_goal": "SWIPES",
        "placement_v2": {"config": "AUTOMATIC"},
        "targeting": {
            "regulated_content": False,
            "geos": [{"country_code": country.lower()}],
            "demographics": [{"min_age": str(min_age)}],
            "auto_expansion_options": {
                "interest_expansion_option": {"enabled": False},
                "custom_audience_expansion_option": {"enabled": False},
            },
        },
    }


def preview(
    owner,
    account_id,
    kind,
    action,
    target=None,
    *,
    name=None,
    amount=None,
    currency=None,
    creative=None,
    start=None,
    end=None,
    objective="AWARENESS_AND_ENGAGEMENT",
    country=None,
    min_age=18,
):
    token, conn = identity(owner)
    parent_kind = kind
    if action == "create":
        parent_kind = {"ad": "adsquad", "adsquad": "campaign", "campaign": "campaign"}[
            kind
        ]
    if action == "activate":
        before = activation_snapshot(token, account_id, target, kind)
    else:
        before = snapshot(token, account_id, parent_kind, target, creative)
    if action == "activate":
        fields = {"status": "ACTIVE"}
    elif action == "create" and kind == "campaign":
        if objective not in ("TRAFFIC", "AWARENESS_AND_ENGAGEMENT"):
            raise WriteBlocked("Ogiltigt kampanjmål.")
        if (
            target
            or not start
            or start.tzinfo is None
            or start.timestamp() <= time.time()
        ):
            raise WriteBlocked("Ange en framtida starttid med tidszon.")
        fields = {
            "ad_account_id": account_id,
            "name": name_of(name),
            "status": "PAUSED",
            "buy_model": "AUCTION",
            "start_time": start.astimezone(timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "objective_v2_properties": {"objective_v2_type": objective},
        }
    elif action == "create" and kind == "adsquad":
        fields = traffic_squad(
            before, name, amount, currency, country, min_age, start, end
        )
    elif action == "create" and kind == "ad":
        creative_type = before["creative"].get("type")
        traffic = (before["campaign"].get("objective_v2_properties") or {}).get(
            "objective_v2_type"
        ) == "TRAFFIC"
        if (
            creative_type not in ("SNAP_AD", "WEB_VIEW")
            or (traffic and creative_type != "WEB_VIEW")
            or before["adsquad"].get("type") != "SNAP_ADS"
        ):
            raise WriteBlocked(
                "Välj en SNAP_ADS-annonsgrupp och ett kompatibelt kreativ. Webbtrafik kräver WEB_VIEW."
            )
        fields = {
            "ad_squad_id": target,
            "creative_id": creative,
            "name": name_of(name),
            "status": "PAUSED",
            "type": "REMOTE_WEBPAGE" if creative_type == "WEB_VIEW" else "SNAP_AD",
        }
    else:
        row = before[kind]
        if (
            action == "pause"
            and row.get("status") == "ACTIVE"
            and amount is None
            and currency is None
        ):
            fields = {"status": "PAUSED"}
        elif (
            action == "budget"
            and kind in ("campaign", "adsquad")
            and row.get("status") in ("ACTIVE", "PAUSED")
        ):
            old = row.get("daily_budget_micro")
            if (
                type(old) != int
                or old <= 0
                or currency != before["account"]["currency"]
                or not re.fullmatch(
                    r"[1-9][0-9]{0,8}(?:[.][0-9]{1,2})?|0[.][0-9]{1,2}", amount or ""
                )
            ):
                raise WriteBlocked(
                    "Ange en befintlig dagsbudget i kontots valuta med högst två decimaler."
                )
            value = int(Decimal(amount) * 1000000)
            if value <= 0 or value == old:
                raise WriteBlocked("Ange en ny positiv dagsbudget.")
            fields = {"daily_budget_micro": value}
        else:
            raise WriteBlocked(
                "Välj en aktiv enhet för paus eller en befintlig dagsbudget."
            )
    settings = policy()
    change = {
        "customer_id": account_id,
        "connection_id": conn,
        "before": before,
        "fields": fields,
        "kind": kind,
        "action": action,
        "target": target,
        "parent_kind": parent_kind,
    }
    return save_plan(settings, owner, change)


def save_plan(settings, owner, change):
    plan = {
        "id": uuid.uuid4().hex,
        "owner": owner,
        "status": "pending_approval",
        "change": change,
        "review_digest": digest(change),
        "expires_at": time.time() + 1800,
    }
    SnapStore(settings).create(plan)
    return summary(plan, settings)


def load(store, owner, pid):
    if not re.fullmatch("[a-f0-9]{32}", pid):
        raise WriteBlocked("Ogiltigt förslag.")
    plan = store.get(pid)
    if (
        not plan
        or plan["owner"] != owner
        or plan["id"] != pid
        or digest(plan["change"]) != plan["review_digest"]
    ):
        raise WriteBlocked("Förslaget saknas eller har ändrats.")
    return plan


def review(c):
    info = {k: c[k] for k in ("kind", "action", "before", "fields")}
    if c["action"] == "activate":
        before = c["before"]
        info["budgets"] = activation_budgets(before)
        info["paused_parents"] = [
            level
            for level in ("adsquad", "campaign")
            if level in before
            and level != c["kind"]
            and before[level]["status"] == "PAUSED"
        ]
        info["delivery_warning"] = (
            "Överordnade objekt förblir pausade. Leverans kan börja när de aktiveras."
            if info["paused_parents"]
            else "Leverans och kostnader kan börja enligt befintligt schema och budget. Aktiv status bekräftar inte leverans."
        )
        if c["kind"] != "ad":
            info["affected_ads"] = [
                {
                    "id": ad["id"],
                    "name": ad.get("name"),
                    "ad_squad_id": ad["ad_squad_id"],
                }
                for ad in before["active_ads"]
            ]
            if not info["affected_ads"]:
                info["delivery_warning"] = (
                    "Inga aktiva annonser har en fri väg till leverans nu. Senare aktiveringar kan medföra kostnader."
                )
    if c["action"] == "budget":
        info["budget"] = {
            k: str(Decimal(v["daily_budget_micro"]) / 1000000)
            for k, v in (("from", c["before"][c["kind"]]), ("to", c["fields"]))
        }
        info["budget"]["currency"] = c["before"]["account"]["currency"]
    return info


def summary(plan, settings):
    state = plan["status"]
    if state in ("approved", "pending_approval") and plan["expires_at"] <= time.time():
        state = "expired"
    return {
        "plan_id": plan["id"],
        "status": state,
        "expires_at": plan["expires_at"],
        "approval_url": (
            f"{settings.base_url}{APPROVAL_PATH}/{plan['id']}"
            if state == "pending_approval"
            else None
        ),
        **review(plan["change"]),
        **plan.get("progress", {}),
        **plan.get("result", {}),
    }


def mutate(token, c):
    kind = c["kind"]
    resource, field = PARENT[kind]
    create = c["action"] == "create"
    parent = c["fields"][field] if create else c["before"][kind][field]
    path = f"/v1/{resource}/{api.checked_id(parent)}/{kind}s"
    if create:
        body = {kind + "s": [c["fields"]]}
    else:
        path += "/" + api.checked_id(c["target"])
        key, value = next(iter(c["fields"].items()))
        body = [{"op": "replace", "path": "/" + key, "value": value}]
    client = http.client.HTTPSConnection(api.HOST, timeout=15)
    try:
        client.request(
            "POST" if create else "PATCH",
            path,
            body=json.dumps(body).encode(),
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": (
                    "application/json" if create else "application/json-patch+json"
                ),
            },
        )
        response = client.getresponse()
        if response.status in (400, 401, 403, 404, 422):
            raise Rejected(
                f"Snap avvisade ändringen (HTTP {response.status}). Kontrollera behörighet och värden."
            )
        data = json.loads(response.read(4000000))
        if (
            response.status not in (200, 201)
            or str(data.get("request_status")).upper() != "SUCCESS"
        ):
            raise WriteBlocked(api.INVALID)
        (row,) = api.unwrap(data, kind)
        key = api.checked_id(row.get("id"))
        if row.get(field) != parent or (not create and key != c["target"]):
            raise WriteBlocked(api.INVALID)
        return key
    finally:
        client.close()


class Rejected(WriteBlocked):
    pass


def matches(token, c, key):
    if c["kind"] == "creative":
        from ads_mcp import snapchat_creative

        return snapchat_creative.matches(token, c, key)
    if c["action"] == "activate":
        if key != c["target"]:
            return False
        current = activation_snapshot(
            token, c["customer_id"], key, c["kind"], after=True
        )

        # A status update changes the selected object's revision and may trigger re-review.
        def stable(snapshot):
            return {
                **snapshot,
                c["kind"]: {
                    k: v
                    for k, v in snapshot[c["kind"]].items()
                    if k not in ("updated_at", "status", "review_status")
                },
            }

        return digest(stable(current)) == digest(stable(c["before"]))
    actual = path_to_account(
        token,
        c["customer_id"],
        c["kind"],
        key,
        check_targeting="targeting" in c["fields"],
    )[c["kind"]]
    for field, value in c["fields"].items():
        got = actual.get(field)
        if field in ("start_time", "end_time"):
            if not got or datetime.fromisoformat(
                got.replace("Z", "+00:00")
            ) != datetime.fromisoformat(value.replace("Z", "+00:00")):
                return False
        elif field == "objective_v2_properties":
            if (got or {}).get("objective_v2_type") != value["objective_v2_type"]:
                return False
        elif got != value:
            return False
    return True


def process(owner, pid, mode):
    settings = policy()
    store = SnapStore(settings)
    plan = load(store, owner, pid)
    state = plan["status"]
    if mode == "status" or state in ("verified", "failed"):
        return summary(plan, settings)
    c = plan["change"]
    token, conn = identity(owner)
    if conn != c["connection_id"]:
        raise WriteBlocked("Snapchat-anslutningen har ändrats.")
    if mode == "reconcile":
        if state == "executing":
            plan = store.transition(
                pid, state, "unknown", owner=owner, stale_before=time.time() - 120
            )
            state = "unknown"
        if state != "unknown":
            return summary(plan, settings)
        api.authorize(token, c["customer_id"])
        key = (
            plan.get("progress", {}).get("object_id")
            if c["action"] == "create"
            else c["target"]
        )
        if not key or not matches(token, c, key):
            raise WriteBlocked(
                "Ändringen är osäker. Kontrollera i Snap Ads Manager. Upprepa inte skrivningen."
            )
        return summary(
            store.transition(
                pid, state, "verified", owner=owner, result={"object_id": key}
            ),
            settings,
        )
    if state in ("unknown", "executing"):
        return summary(plan, settings)
    check_plan(plan, owner)
    if mode != "execute" or state != "approved":
        raise WriteBlocked("Godkänn Snapchat-förslaget i Viks först.")
    store.transition(pid, state, "executing", owner=owner)
    sent = False
    result = {}
    try:
        current = (
            activation_snapshot(token, c["customer_id"], c["target"], c["kind"])
            if c["action"] == "activate"
            else snapshot(
                token,
                c["customer_id"],
                c["parent_kind"],
                c["target"],
                c["fields"].get("creative_id"),
            )
        )
        if digest(current) != digest(c["before"]):
            raise Rejected("Underlaget har ändrats. Gör en ny förhandsgranskning.")
        if (
            "start_time" in c["fields"]
            and datetime.fromisoformat(
                c["fields"]["start_time"].replace("Z", "+00:00")
            ).timestamp()
            <= time.time()
        ):
            raise Rejected("Starttiden har passerat.")
        check_plan(plan, owner)
        sent = True
        key = mutate(token, c)
        result = {"object_id": key}
        store.record_progress(pid, owner, result)
        outcome = "verified" if matches(token, c, key) else "unknown"
    except Rejected as exc:
        outcome = "failed"
        result = {"message": str(exc)}
    except Exception:
        outcome = "unknown" if sent else "failed"
    if outcome == "unknown":
        result["message"] = (
            "Osäkert resultat. Använd snapchat_reconcile_plan. Upprepa inte ändringen."
        )
    elif outcome == "failed" and not result:
        result["message"] = "Förkontrollen misslyckades. Ingen ändring skickades."
    return summary(
        store.transition(pid, "executing", outcome, owner=owner, result=result),
        settings,
    )
