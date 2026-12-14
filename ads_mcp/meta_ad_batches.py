"""Review several existing paused-ad proposals together."""

import re
import time
import uuid

from ads_mcp import meta_images, meta_workflow as workflow
from ads_mcp.write_policy import WriteBlocked, digest
from ads_mcp.write_store import check_plan

BATCH_PATH = "/meta/approval-batches"
MAX_ADS = 25


def create(owner, plan_ids):
    if not 2 <= len(plan_ids) <= MAX_ADS or len(set(plan_ids)) != len(plan_ids):
        raise WriteBlocked(f"Välj 2–{MAX_ADS} olika annonsförslag.")
    settings = workflow.policy()
    store = workflow.MetaPlanStore(settings)
    plans = [workflow.load_plan(store, owner, plan_id) for plan_id in plan_ids]
    scopes = set()
    for plan in plans:
        check_plan(plan, owner)
        change = plan["change"]
        parent = change.get("baseline") or {}
        after = change.get("after")
        if (
            plan["status"] != "pending_approval"
            or change.get("operation") != "create"
            or change.get("level") != "ad"
            or change.get("parent_level") != "adset"
            or not isinstance(after, dict)
            or after.get("status") != "PAUSED"
            or not parent.get("campaign_id")
            or not parent.get("id")
            or parent["id"] != after.get("adset_id")
        ):
            raise WriteBlocked("Välj väntande förslag som skapar pausade annonser.")
        scopes.add(
            (change["customer_id"], change["connection_id"], parent["campaign_id"])
        )
    if len(scopes) != 1:
        raise WriteBlocked("Samla bara annonser för samma annonskonto och kampanj.")
    manifest = {
        "members": [
            {"id": plan["id"], "digest": plan["review_digest"]} for plan in plans
        ]
    }
    batch = {
        "id": uuid.uuid4().hex,
        "owner": owner,
        "manifest": manifest,
        "review_digest": digest(manifest),
        "expires_at": max(plan["expires_at"] for plan in plans),
    }
    store.create(batch)
    return summary(batch, plans, settings)


def load(store, owner, batch_id):
    if not re.fullmatch(meta_images.PLAN_ID, batch_id):
        raise WriteBlocked("Ogiltigt ID för samlad Meta-granskning.")
    batch = store.get(batch_id)
    if not batch or batch["owner"] != owner or "manifest" not in batch:
        raise WriteBlocked("Den samlade granskningen finns inte för din användare.")
    if digest(batch["manifest"]) != batch["review_digest"]:
        raise WriteBlocked("Den samlade granskningen har ändrats.")
    plans = []
    for member in batch["manifest"]["members"]:
        plan = workflow.load_plan(store, owner, member["id"])
        if plan["review_digest"] != member["digest"]:
            raise WriteBlocked("Ett annonsförslag har ändrats. Skapa en ny granskning.")
        plans.append(plan)
    return batch, plans


def plan_state(plan):
    state = plan["status"]
    if state in {"pending_approval", "approved"} and plan["expires_at"] <= time.time():
        return "expired"
    return state


def summary(batch, plans, settings):
    first = plans[0]["change"]
    items = [
        {
            "plan_id": plan["id"],
            "name": plan["change"]["object"]["name"],
            "ad_set_id": plan["change"]["baseline"]["id"],
            "status": plan_state(plan),
            **{
                key: value
                for key, value in {
                    "ad_id": plan.get("progress", {}).get("created_object_id"),
                    "message": plan.get("result", {}).get("message"),
                }.items()
                if value
            },
        }
        for plan in plans
    ]
    return {
        "batch_id": batch["id"],
        "approval_url": f"{settings.base_url}{BATCH_PATH}/{batch['id']}",
        "account": first["account"],
        "campaign_id": first["baseline"]["campaign_id"],
        "expires_at": batch["expires_at"],
        "items": items,
    }


def execute(owner, batch_id, limit):
    settings = workflow.policy()
    store = workflow.MetaPlanStore(settings)
    batch, plans = load(store, owner, batch_id)
    ready = [plan for plan in plans if plan_state(plan) == "approved"]
    attempted = []
    issue = None
    unresolved = next(
        (plan for plan in plans if plan_state(plan) in {"executing", "unknown"}), None
    )
    if unresolved:
        return {**summary(batch, plans, settings), "processed_plan_ids": attempted}
    for plan in ready[:limit]:
        try:
            result = workflow.execute(owner, plan["id"])
        except WriteBlocked as exc:
            issue = {"plan_id": plan["id"], "message": str(exc)}
            break
        attempted.append(plan["id"])
        if result["status"] in {"executing", "unknown"}:
            break
    _, refreshed = load(store, owner, batch_id)
    result = summary(batch, refreshed, settings)
    result["processed_plan_ids"] = attempted
    if issue:
        result["execution_issue"] = issue
    return result
