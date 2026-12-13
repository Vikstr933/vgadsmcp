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


def entity(token, kind, key):
    rows = list(api.unwrap(api.get(token, f"{kind}s/{api.checked_id(key)}"), kind))
    if len(rows) != 1 or rows[0].get("id") != key:
        raise WriteBlocked(api.INVALID)
    row = rows[0]
    parent = PARENT[kind][1]
    api.checked_id(row.get(parent))
    return {k: row[k] for k in (*FIELDS, parent) if k in row}


def path_to_account(token, account_id, kind, key):
    chain = {}
    while kind:
        row = entity(token, kind, key)
        chain[kind] = row
        key = row[PARENT[kind][1]]
        kind = {"ad": "adsquad", "adsquad": "campaign"}.get(kind)
    if key != account_id:
        raise WriteBlocked("Objektet tillhör ett annat annonskonto.")
    return chain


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
        items.append({k: row[k] for k in FIELDS if k in row})
    return {"items": items}


def snapshot(token, account_id, kind, target, creative=None):
    account = api.authorize(token, account_id)
    if not re.fullmatch("[A-Z]{3}", account.get("currency") or ""):
        raise WriteBlocked("Annonskontots valuta kunde inte verifieras.")
    chain = path_to_account(token, account_id, kind, target) if target else {}
    if creative:
        chain.update(path_to_account(token, account_id, "creative", creative))
    return {"account": account, **chain}


def name_of(name):
    if (
        not isinstance(name, str)
        or not name.strip()
        or len(name) > 120
        or not name.isprintable()
    ):
        raise WriteBlocked("Ange ett namn med 1–120 tecken.")
    return name.strip()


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
):
    token, conn = identity(owner)
    parent_kind = "adsquad" if action == "create" and kind == "ad" else kind
    before = snapshot(token, account_id, parent_kind, target, creative)
    if action == "create" and kind == "campaign":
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
            "objective_v2_properties": {
                "objective_v2_type": "AWARENESS_AND_ENGAGEMENT"
            },
        }
    elif action == "create" and kind == "ad":
        if (
            before["creative"].get("type") != "SNAP_AD"
            or before["adsquad"].get("type") != "SNAP_ADS"
        ):
            raise WriteBlocked(
                "Välj ett befintligt SNAP_AD-kreativ och en SNAP_ADS-annonsgrupp."
            )
        fields = {
            "ad_squad_id": target,
            "creative_id": creative,
            "name": name_of(name),
            "status": "PAUSED",
            "type": "SNAP_AD",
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
    actual = path_to_account(token, c["customer_id"], c["kind"], key)[c["kind"]]
    for field, value in c["fields"].items():
        got = actual.get(field)
        if field == "start_time":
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
        current = snapshot(
            token,
            c["customer_id"],
            c["parent_kind"],
            c["target"],
            c["fields"].get("creative_id"),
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
