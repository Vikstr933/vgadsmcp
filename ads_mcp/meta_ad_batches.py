"""Review one type of ad action at a time, keeping each original approval intact."""

import re
import time
import uuid

from ads_mcp import meta_images, meta_workflow as workflow
from ads_mcp.write_policy import WriteBlocked, digest
from ads_mcp.write_store import check_plan

BATCH_PATH = "/meta/approval-batches"
MAX_ADS = 25


def action(change):
    obj = change.get("object") or {}
    parent = change.get("baseline") or {}
    after = change.get("after")
    if change.get("level") == "ad":
        if (
            change.get("operation") == "create"
            and change.get("parent_level") == "adset"
            and isinstance(after, dict)
            and after.get("status") == "PAUSED"
            and parent.get("campaign_id")
            and parent.get("id")
            and parent["id"] == after.get("adset_id")
        ):
            return "create"
        if (
            "operation" not in change
            and change.get("field") == "status"
            and obj.get("id") and obj.get("campaign_id") and obj.get("adset_id")
            and obj.get("configured_status") == change.get("before")
        ):
            if change["before"] == "ACTIVE" and after == "PAUSED" and "activation" not in change:
                return "pause"
            if change["before"] == "PAUSED" and after == "ACTIVE" and change.get("activation"):
                return "activate"
    raise WriteBlocked("Välj förslag som skapar pausade annonser, aktiverar eller pausar annonser.")


def ad_set(change):
    if action(change) == "create":
        return change["baseline"]["id"], change["baseline"]["name"]
    set_id = change["object"]["adset_id"]
    if "activation" in change:
        return set_id, change["activation"]["ad_sets"][set_id]["name"]
    return set_id, "Annonsuppsättning"


def campaign_id(change):
    return change["baseline" if action(change) == "create" else "object"]["campaign_id"]


def validate_group(plans):
    scopes = set()
    seen = set()
    for plan in plans:
        change = plan["change"]
        kind = action(change)
        scopes.add((change["customer_id"], change["connection_id"], campaign_id(change), kind))
        if kind != "create":
            ad_id = change["object"]["id"]
            if ad_id in seen:
                raise WriteBlocked("Samma annons får bara ingå en gång.")
            seen.add(ad_id)
    if len(scopes) != 1:
        raise WriteBlocked("Samla bara samma åtgärd för samma annonskonto och kampanj.")


def create(owner, plan_ids):
    if not 2 <= len(plan_ids) <= MAX_ADS or len(set(plan_ids)) != len(plan_ids):
        raise WriteBlocked(f"Välj 2–{MAX_ADS} olika annonsförslag.")
    settings = workflow.policy()
    store = workflow.MetaPlanStore(settings)
    plans = [workflow.load_plan(store, owner, plan_id) for plan_id in plan_ids]
    for plan in plans:
        check_plan(plan, owner)
        if plan["status"] != "pending_approval":
            raise WriteBlocked("Välj väntande annonsförslag.")
    validate_group(plans)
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
    validate_group(plans)
    return batch, plans


def plan_state(plan):
    state = plan["status"]
    if state in {"pending_approval", "approved"} and plan["expires_at"] <= time.time():
        return "expired"
    return state


def summary(batch, plans, settings):
    first = plans[0]["change"]
    kind = action(first)
    items = [
        {
            "plan_id": plan["id"],
            "name": plan["change"]["object"]["name"],
            "ad_set_id": ad_set(plan["change"])[0],
            "status": plan_state(plan),
            **{
                key: value
                for key, value in {
                    "ad_id": (
                        plan.get("progress", {}).get("created_object_id")
                        if kind == "create" else plan["change"]["object"]["id"]
                    ),
                    "effective_status": plan.get("result", {}).get("effective_status"),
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
        "campaign_id": campaign_id(first),
        "action": kind,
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
            if isinstance(exc, meta_images.MetaRateLimited):
                issue.update(rate_limited=True, retry_after_seconds=exc.retry_after_seconds)
            break
        attempted.append(plan["id"])
        if result["status"] != "verified":
            issue = {
                "plan_id": plan["id"],
                "message": result.get("message") or "Kontrollera förslaget innan du fortsätter.",
            }
            if result.get("rate_limited"):
                issue.update(rate_limited=True, retry_after_seconds=result.get("retry_after_seconds"))
            break
    _, refreshed = load(store, owner, batch_id)
    result = summary(batch, refreshed, settings)
    result["processed_plan_ids"] = attempted
    if issue:
        result["execution_issue"] = issue
    return result
