"""Single-object Meta mutations bound to a member, snapshot and browser approval."""

import os
import re
import time
import uuid
from dataclasses import replace
from decimal import Decimal

from ads_mcp import meta_activation as activation
from ads_mcp import meta_ad_editor as editor, meta_catalog, meta_catalog_writes, meta_images, meta_reporting as reporting
from ads_mcp import meta_targeting
from ads_mcp.write_policy import WriteBlocked, WritePolicy, digest
from ads_mcp.write_store import FirestorePlanStore, check_plan

APPROVAL_PATH = "/meta/approvals"
TTL = 1800
STALE_EXECUTION = 120
DEFINITIVE_REJECTION_CODES = {10, 100, 190, 200}


class MetaPlanStore(FirestorePlanStore):
    def __init__(self, settings):
        super().__init__(settings)
        self.plans = self.client.collection("viks_meta_ads_plans")
        self.locks = self.client.collection("viks_meta_ads_locks")

    def approve_ad_plans(self, owner, members):
        from google.cloud import firestore

        @firestore.transactional
        def approve(transaction):
            refs = [self.plans.document(member["id"]) for member in members]
            plans = [ref.get(transaction=transaction).to_dict() for ref in refs]
            now = time.time()
            for plan, member in zip(plans, members, strict=True):
                check_plan(plan, owner, now)
                if (
                    plan["status"] != "pending_approval"
                    or plan["review_digest"] != member["digest"]
                    or digest(plan["change"]) != member["digest"]
                ):
                    raise WriteBlocked("Ett annonsförslag har ändrats. Ladda om sidan.")
            for ref in refs:
                transaction.update(ref, {"status": "approved", "updated_at": now})

        approve(self.client.transaction())


def policy():
    settings = replace(
        WritePolicy.load(), mode=os.getenv("META_MCP_WRITE_MODE", "approval_required")
    )
    settings.require_writes()
    return settings


def load_plan(store, owner, plan_id):
    if not re.fullmatch(meta_images.PLAN_ID, plan_id):
        raise WriteBlocked("Ogiltigt Meta-förslags-ID.")
    plan = store.get(plan_id)
    if not plan or plan["owner"] != owner or "change" not in plan:
        raise WriteBlocked("Meta-förslaget finns inte för din användare.")
    if digest(plan["change"]) != plan["review_digest"]:
        raise WriteBlocked("Meta-förslaget har ändrats.")
    return plan


def snapshot(conn, level, entity_id, field):
    row = reporting.entity(conn, level, entity_id)
    status = row.get("configured_status")
    name = row.get("name")
    if (
        status not in {"ACTIVE", "PAUSED"}
        or not isinstance(name, str)
        or not name.strip()
    ):
        raise WriteBlocked(
            "Meta bekräftade inte en befintlig aktiv eller pausad annonsenhet."
        )
    state = {
        "id": entity_id,
        "name": name,
        "configured_status": status,
        "campaign_id": row.get("campaign_id"),
        "adset_id": row.get("adset_id"),
    }
    if field != "status":
        state["daily_budget"] = reporting.provider_budget(row.get("daily_budget"))
        state["lifetime_budget"] = reporting.provider_budget(row.get("lifetime_budget"))
        if level == "adset":
            campaign_id = str(row.get("campaign_id") or "")
            campaign = reporting.entity(conn, "campaign", campaign_id)
            if any(
                reporting.provider_budget(campaign.get(key))
                for key in ("daily_budget", "lifetime_budget")
            ):
                raise WriteBlocked(
                    "Kampanjen har en egen budget. Välj kampanjbudgeten för den här ändringen."
                )
    return state


def write_value(state, field):
    return state["configured_status"] if field == "status" else state[field]


def preview(owner, account_id, level, entity_id, field, amount=None, currency=None):
    settings = policy()
    conn = reporting.personal(owner, account_id)
    account = reporting.account(conn, require_write=True)
    state = snapshot(conn, level, entity_id, field)
    before = write_value(state, field)
    if field == "status":
        after = "PAUSED"
    else:
        if (
            level not in {"campaign", "adset"}
            or field not in {"daily_budget", "lifetime_budget"}
            or not before
            or (state["daily_budget"] and state["lifetime_budget"])
        ):
            raise WriteBlocked(
                "Objektet har ingen entydig befintlig budget av vald typ."
            )
        if currency != account["currency"]:
            raise WriteBlocked("Ange samma valuta som annonskontot använder.")
        if not isinstance(amount, str) or not re.fullmatch(
            r"[0-9]{1,12}(?:\.[0-9]{1,2})?", amount
        ):
            raise WriteBlocked(
                "Ange beloppet som en decimalsträng i annonskontots valuta."
            )
        minor = Decimal(amount) * reporting.currency_offset(currency)
        if minor <= 0 or minor != minor.to_integral_value():
            raise WriteBlocked(
                "Beloppet måste vara positivt och använda steg som Meta stöder för valutan."
            )
        after = int(minor)
    if before == after:
        raise WriteBlocked(
            "Det godkända målvärdet skulle bli samma som det befintliga."
        )
    change = {
        "customer_id": account_id,
        "account": account,
        "level": level,
        "object": state,
        "connection_id": conn.connection_id,
        "field": field,
        "before": before,
        "after": after,
    }
    return save_plan(settings, owner, change)


def preview_activation(owner, account_id, level, entity_id):
    settings = policy()
    conn = reporting.personal(owner, account_id)
    account = reporting.account(conn, require_write=True)
    scope = activation.snapshot(conn, level, entity_id)
    target = scope["target"]
    if target["configured_status"] != "PAUSED":
        raise WriteBlocked("Välj en annonsenhet som är konfigurerad som pausad.")
    return save_plan(
        settings,
        owner,
        {
            "customer_id": account_id,
            "account": account,
            "level": level,
            "object": {
                **{
                    key: target.get(key)
                    for key in ("id", "name", "campaign_id", "adset_id")
                },
                "configured_status": target["configured_status"],
            },
            "connection_id": conn.connection_id,
            "field": "status",
            "before": "PAUSED",
            "after": "ACTIVE",
            "activation": scope,
        },
    )


def check_budget_policy(change):
    if "activation" in change:
        activation.budgets(
            change["level"], change["activation"], change["account"], enforce=True
        )
    elif change.get("operation") == "create":
        activation.check_created_budget(change)
    elif change.get("field") in activation.BUDGET_FIELDS:
        activation.check_budget(
            change["account"],
            change["field"],
            change["after"],
            previous=change["before"],
        )


def save_plan(settings, owner, change):
    check_budget_policy(change)
    plan = {
        "id": uuid.uuid4().hex,
        "owner": owner,
        "status": "pending_approval",
        "expires_at": time.time() + TTL,
        "change": change,
        "review_digest": digest(change),
    }
    MetaPlanStore(settings).create(plan)
    return summary(plan, settings)


def review(change):
    if change.get("operation") == meta_catalog_writes.OPERATION:
        return meta_catalog_writes.review(change)
    if "operation" in change:
        return editor.review(change)
    currency = change["account"]["currency"]
    before, after = change["before"], change["after"]
    if change["field"] != "status":
        before, after = (
            reporting.budget_amount(value, currency) for value in (before, after)
        )
    state = change["object"]
    result = {
        "account": change["account"],
        "object": {
            **{key: state[key] for key in ("id", "name", "campaign_id", "adset_id")},
            "level": change["level"],
        },
        "field": change["field"],
        "before": before,
        "after": after,
    }
    if "activation" in change:
        result["activation"] = activation.review(change)
    return result


def summary(plan, settings):
    state = plan["status"]
    if state in {"pending_approval", "approved"} and plan["expires_at"] <= time.time():
        state = "expired"
    return {
        "plan_id": plan["id"],
        "status": state,
        "expires_at": plan["expires_at"],
        **review(plan["change"]),
        "approval_url": (
            f"{settings.base_url}{APPROVAL_PATH}/{plan['id']}"
            if state == "pending_approval"
            else None
        ),
        **{
            key: value
            for key, value in plan.get("progress", {}).items()
            if key in {"created_object_id", "created_creative_id", "last_step"}
        },
        **plan.get("result", {}),
    }


def current_value(conn, change):
    # Read the specific field and status from the same Meta object after POST.
    row = reporting.entity(conn, change["level"], change["object"]["id"])
    field = change["field"]
    value = (
        row.get("configured_status")
        if field == "status"
        else reporting.provider_budget(row.get(field))
    )
    return value, row.get("effective_status")


def execute(owner, plan_id):
    settings = policy()
    store = MetaPlanStore(settings)
    plan = load_plan(store, owner, plan_id)
    if plan["status"] in {"verified", "executing", "failed", "unknown"}:
        return summary(plan, settings)
    check_plan(plan, owner)
    if plan["status"] != "approved":
        raise WriteBlocked("Godkänn Meta-förslaget i webbläsaren först.")

    change = plan["change"]
    catalog_write = change.get("operation") == meta_catalog_writes.OPERATION
    conn = (
        meta_catalog.connection(owner) if catalog_write
        else reporting.personal(owner, change["customer_id"])
    )
    if conn.connection_id != change["connection_id"]:
        raise WriteBlocked(
            "Meta-anslutningen har ändrats. Skapa och godkänn ett nytt förslag."
        )
    meta_images.check_cooldown(conn)
    try:
        store.transition(plan_id, "approved", "executing", owner=owner)
    except WriteBlocked:
        # Never retry a write. Reconcile only an older plan owned by this member.
        locked = store.get_locked_plan_id(change["customer_id"])
        if not locked or locked == plan_id:
            raise
        prior = load_plan(store, owner, locked)
        if (prior["change"]["customer_id"] != change["customer_id"]
                or prior["change"]["connection_id"] != conn.connection_id
                or prior["status"] not in {"executing", "unknown"}):
            raise
        if prior["status"] == "executing" and prior.get("updated_at", time.time()) >= time.time() - STALE_EXECUTION:
            raise WriteBlocked("En tidigare Meta-körning pågår. Kontrollera status före nästa försök.") from None
        checked = reconcile(owner, plan_id=locked)
        if checked["status"] not in {"verified", "failed"}:
            raise WriteBlocked(f"Stäm av tidigare förslag {locked} med meta_ads_reconcile_plan. Ingen ny ändring skickades.") from None
        # The blocked proposal has not started yet. Recheck approval and acquire
        # the lock transactionally before running its normal preflight.
        check_plan(plan, owner)
        store.transition(plan_id, "approved", "executing", owner=owner)
    progress = {}
    post_returned = False

    def record(**values):
        updated = {**progress, **values}
        store.record_progress(plan_id, owner, updated)
        progress.update(updated)

    def send(step, *, edge="", object_id=None, data):
        nonlocal post_returned
        check_plan(plan, owner)
        if step == "single_field":
            # Preserve the progress shape used by pending v1 proposals.
            record(mutation_attempted=True)
        else:
            record(mutation_attempted=True, last_step=step)
        post_returned = False
        response = (
            meta_images.graph(conn, "POST", edge, data=data)
            if edge
            else meta_images.graph(conn, "POST", object_id=object_id, data=data)
        )
        post_returned = True
        return response

    try:
        if not catalog_write and reporting.account(conn, require_write=True) != change["account"]:
            raise WriteBlocked(
                "Kontot eller annonsenheten har ändrats. Skapa ett nytt förslag."
            )
        check_budget_policy(change)
        if catalog_write:
            result = meta_catalog_writes.apply(conn, change, send)
        elif "operation" in change:
            editor.recheck(conn, change, owner=owner)
            editor.apply(conn, change, send, record)
            result = editor.verify(conn, change, progress)
        else:
            state = change["object"]
            if "activation" in change:
                scope = activation.snapshot(conn, change["level"], state["id"])
                expected = change["activation"]
            else:
                scope = snapshot(conn, change["level"], state["id"], change["field"])
                expected = state
            if scope != expected:
                raise WriteBlocked("Annonsenheten har ändrats. Skapa ett nytt förslag.")
            response = send(
                "single_field",
                object_id=state["id"],
                data={change["field"]: str(change["after"])},
            )
            editor.response_success(response)
            actual, delivery = current_value(conn, change)
            result = check_current_value(change, actual, delivery)
    except WriteBlocked as exc:
        # A known creative ID with no attachment attempted cannot have changed the ad.
        unattached = (
            progress.get("created_creative_id")
            and progress.get("last_step") == "create_creative"
        )
        attempted = progress.get("mutation_attempted")
        rejected = (
            not post_returned
            and isinstance(exc, meta_images.MetaRejected)
            and exc.code in DEFINITIVE_REJECTION_CODES
        )
        final = (
            "failed"
            if not attempted
            or unattached
            or (rejected and not progress.get("created_object_id"))
            else "unknown"
        )
        result = {"message": str(exc)}
        if isinstance(exc, meta_images.MetaRateLimited):
            result.update(rate_limited=True, retry_after_seconds=exc.retry_after_seconds)
            if not post_returned and (exc.local or exc.code == 80004) and not progress.get("created_object_id"):
                final = "failed"
    except Exception:
        final = "unknown" if progress.get("mutation_attempted") else "failed"
        result = {
            "message": "Meta-körningen kunde inte bekräftas. Kontrollera förslagets status."
        }
    else:
        final = "verified" if result["matches_approved_value"] else "unknown"
        if final == "unknown":
            result["message"] = (
                "Meta visar ännu inte hela det godkända resultatet. "
                "Stäm av samma förslag utan att köra ändringen igen."
            )
    updated = store.transition(plan_id, "executing", final, owner=owner, result=result)
    return summary(updated, settings)


def status(owner, plan_id):
    settings = policy()
    return summary(load_plan(MetaPlanStore(settings), owner, plan_id), settings)


def verified_value(change, effective_status):
    result = {"matches_approved_value": True, "effective_status": effective_status}
    if "activation" in change:
        result["configured_status"] = change["after"]
    return result


def check_current_value(change, actual, delivery):
    if actual == change["after"]:
        return verified_value(change, delivery)
    field = change["field"]

    def display_value(value):
        if field == "status":
            return value
        return reporting.budget_amount(value, change["account"]["currency"])

    return {
        "matches_approved_value": False,
        "current_value": display_value(actual),
        "effective_status": delivery,
        "verification_differences": [
            {
                "field": "configured_status" if field == "status" else field,
                "expected": display_value(change["after"]),
                "actual": display_value(actual),
            }
        ],
    }


def verified_ad_set_creation(plan, result):
    """Use the original read-back for status after a later activation in Meta."""
    change = plan["change"]
    original = plan.get("result") or {}
    created_id = (plan.get("progress") or {}).get("created_object_id")
    if (
        change.get("operation") != "create"
        or change.get("level") != "adset"
        or change["after"].get("status") != "PAUSED"
        or not created_id
        or created_id != original.get("entity_id")
        or created_id != result.get("entity_id")
        or original.get("configured_status") != "PAUSED"
        or result.get("configured_status") != "ACTIVE"
        or result.get("verification_differences") != [
            {"field": "configured_status", "expected": "PAUSED", "actual": "ACTIVE"}
        ]
    ):
        return result
    expected_geo = change["after"]["targeting"].get("geo_locations")
    differences = original.get("verification_differences") or []
    if not isinstance(expected_geo, dict) or len(differences) != 1:
        return result
    difference = differences[0]
    if (
        difference.get("field") != "targeting.geo_locations"
        or difference.get("expected") != expected_geo
        or any(meta_targeting.differences(
            {"geo_locations": difference.get("actual")},
            {"geo_locations": expected_geo},
            creating=True,
        ))
    ):
        return result
    reconciled = dict(
        result, matches_approved_value=True, configured_status_at_creation="PAUSED"
    )
    reconciled.pop("verification_differences")
    return reconciled


def reconcile(owner, plan_id=None, created_object_id=None, *, account_id=None):
    settings = policy()
    store = MetaPlanStore(settings)
    if (plan_id is None) == (account_id is None):
        raise WriteBlocked("Ange antingen ett förslags-ID eller ett annonskonto-ID.")
    if account_id is not None:
        if not created_object_id:
            raise WriteBlocked("Ange även Meta-ID:t för objektet som skapades.")
        plan_id = store.get_locked_plan_id(account_id)
        if not plan_id:
            raise WriteBlocked("Meta-förslaget finns inte för din användare.")
    plan = load_plan(store, owner, plan_id)
    change = plan["change"]
    progress = dict(plan.get("progress", {}))
    if account_id is not None and (
        account_id != change["customer_id"]
        or progress.get("created_object_id") != created_object_id
    ):
        raise WriteBlocked(
            "Det angivna Meta-ID:t stämmer inte med kontots sparade körning."
        )
    if created_object_id is not None:
        if change.get("operation") != "create" or progress.get(
            "created_object_id"
        ) not in (None, created_object_id):
            raise WriteBlocked(
                "Det angivna ID:t stämmer inte med den sparade Meta-körningen."
            )
        progress["created_object_id"] = created_object_id
    if plan["status"] == "executing":
        stale_before = time.time() - STALE_EXECUTION
        attempted = progress.get("mutation_attempted", False)
        plan = store.transition(
            plan_id,
            "executing",
            "unknown" if attempted else "failed",
            owner=owner,
            stale_before=stale_before,
            result={"message": "Den tidigare Meta-körningen avbröts."},
        )
    if plan["status"] != "unknown":
        return summary(plan, settings)
    if change.get("operation") == meta_catalog_writes.OPERATION:
        conn = meta_catalog.connection(owner)
        result = meta_catalog_writes.verify(conn, change)
    else:
        conn = reporting.personal(owner, change["customer_id"])
        if reporting.account(conn)["currency"] != change["account"]["currency"]:
            raise WriteBlocked("Kontots valuta stämmer inte med det godkända förslaget.")
        if "operation" in change:
            result = editor.verify(conn, change, progress)
        else:
            actual, delivery = current_value(conn, change)
            result = check_current_value(change, actual, delivery)
    if not result["matches_approved_value"]:
        result = verified_ad_set_creation(plan, result)
    if not result["matches_approved_value"]:
        return {**summary(plan, settings), **result}
    verified = store.transition(
        plan_id,
        "unknown",
        "verified",
        owner=owner,
        result={**result, "reconciled": True},
    )
    return summary(verified, settings)
