"""Member-owned, browser-approved Merchant Center repairs."""

import os
import re
import time
import uuid
from dataclasses import replace

from ads_mcp import (
    google_grant,
    merchant,
    merchant_sheets,
    merchant_shipping,
    merchant_sources,
)
from ads_mcp.write_policy import WriteBlocked, WritePolicy, digest
from ads_mcp.write_store import FirestorePlanStore, check_plan


class MerchantStore(FirestorePlanStore):
    def __init__(self, settings):
        super().__init__(settings)
        self.plans = self.client.collection("viks_merchant_plans")
        self.locks = self.client.collection("viks_merchant_plan_locks")


def policy():
    settings = replace(
        WritePolicy.load(),
        mode=os.getenv("MERCHANT_MCP_WRITE_MODE", "approval_required"),
    )
    settings.require_writes()
    return settings


def checked_plan(store, owner, plan_id):
    if not re.fullmatch(r"[a-f0-9]{32}", plan_id):
        raise WriteBlocked("Ogiltigt förslags-ID.")
    plan = store.get(plan_id)
    if not plan or plan["owner"] != owner:
        raise WriteBlocked("Förslaget finns inte för din användare.")
    if digest(plan["change"]) != plan["review_digest"]:
        raise WriteBlocked("Förslaget har ändrats.")
    return plan


def save_plan(settings, owner, change, *, plan_id=None):
    plan_id = plan_id or uuid.uuid4().hex
    plan = {
        "id": plan_id,
        "owner": owner,
        "status": "pending_approval",
        "expires_at": time.time() + 3600,
        "change": change,
        "review_digest": digest(change),
    }
    MerchantStore(settings).create(plan)
    proposal = {
        "plan_id": plan_id,
        "status": plan["status"],
        "approval_url": f"{settings.base_url}/merchant/approvals/{plan_id}",
        "target": change["account"],
        "repairs": change.get("repairs"),
        "feed": change.get("feed"),
    }
    if change["action"] == "shipping":
        proposal["shipping"] = merchant_shipping.review(change["shipping"])
    if change["action"] == "sheet_repair":
        proposal["sheet_repair"] = merchant_sheets.review(
            change["sheet_repair"]
        )
    return proposal


def repair_snapshot(client, account_id, product_key, attributes, sources):
    name = merchant.product_path(account_id, product_key)
    product = merchant.get_product(client, name)
    source_name = product.get("dataSource", "")
    if product.get("base64EncodedName") != name or product.get("archived"):
        raise WriteBlocked(
            "Google bekräftade inte en aktiv produkt med valt produkt-ID."
        )
    if not re.fullmatch(
        rf"accounts/{account_id}/dataSources/{merchant.ID}", source_name
    ):
        raise WriteBlocked(
            "Produktens primära datakälla kunde inte identifieras."
        )
    if source_name not in sources:
        sources[source_name] = merchant.get_source(client, source_name)
    source = sources[source_name]
    if source.get("name") != source_name or source.get("input") != "API":
        raise WriteBlocked(
            "Produkten tillhör en annan typ av datakälla än API. Rätta felet i webbshopen "
            "eller originalflödet och kontrollera sedan produktstatus igen."
        )
    current = product.get("productAttributes") or {}
    before = {key: current.get(key) for key in attributes}
    return product, source, before


def preview_repairs(owner, account_id, repairs):
    settings = policy()
    keys = [repair.product_key for repair in repairs]
    if len(set(keys)) != len(keys):
        raise WriteBlocked("Samla alla ändringar för en produkt på en rad.")
    reviewed = []
    sources = {}
    with merchant.session(owner) as client:
        account = merchant.get_account(client, account_id)
        for repair in repairs:
            attrs = repair.attributes()
            product, source, before = repair_snapshot(
                client, account_id, repair.product_key, attrs, sources
            )
            after = {
                key: value
                for key, value in attrs.items()
                if before[key] != value
            }
            if after:
                reviewed.append(
                    {
                        "product_key": repair.product_key,
                        "offer_id": product.get("offerId"),
                        "source": source,
                        "before": {key: before[key] for key in after},
                        "after": after,
                        "previous_update": (
                            product.get("productStatus") or {}
                        ).get("lastUpdateDate"),
                    }
                )
    if not reviewed:
        raise WriteBlocked("Förslaget innehåller inga ändrade värden.")
    return save_plan(
        settings,
        owner,
        {
            "customer_id": account_id,
            "account": account,
            "repairs": reviewed,
            "action": "repair",
        },
    )


def fetchable_source(client, name):
    source = merchant.get_source(client, name)
    if (
        source.get("name") != name
        or source.get("input") != "FILE"
        or (source.get("fileInput") or {}).get("fileInputType")
        not in {"FETCH", "GOOGLE_SHEETS"}
    ):
        raise WriteBlocked(
            "Datakällan saknar en fil eller ett kalkylblad som Google kan hämta."
        )
    return source


def latest_upload(client, name):
    try:
        return merchant.upload_status(client, name)
    except merchant.MerchantError as exc:
        if exc.code != 404:
            raise
        return {}


def preview_fetch(owner, account_id, source_id):
    settings = policy()
    name = merchant.source_path(account_id, source_id)
    with merchant.session(owner) as client:
        account = merchant.get_account(client, account_id)
        feed = fetchable_source(client, name)
        upload = latest_upload(client, name)
    return save_plan(
        settings,
        owner,
        {
            "customer_id": account_id,
            "account": account,
            "feed": feed,
            "previous_upload": upload.get("uploadTime"),
            "action": "fetch",
        },
    )


def preview_shipping(owner, account_id, target, flat_rate, free_shipping_over):
    return shipping_preview(
        owner,
        account_id,
        merchant_shipping.prepare,
        target,
        flat_rate,
        free_shipping_over,
    )


def preview_create_shipping_service(owner, account_id, service):
    return shipping_preview(
        owner, account_id, merchant_shipping.prepare_new_service, service
    )


def shipping_preview(owner, account_id, prepare, *args):
    settings = policy()
    with merchant.session(owner, read_only=True) as client:
        account = merchant.get_account(client, account_id)
        proposal = prepare(client, account_id, *args)
    return save_plan(
        settings,
        owner,
        {
            "customer_id": account_id,
            "account": account,
            "shipping": proposal,
            "action": "shipping",
        },
    )


def preview_sheet_repair(
    owner,
    account_id,
    product_key,
    attribute,
    value,
    *,
    plan_id=None,
    source_digest=None,
):
    settings = policy()
    value = merchant_sheets.new_text(attribute, value)
    with merchant.session(owner, read_only=True) as client:
        account = merchant.get_account(client, account_id)
        target = merchant_sources.bound_sheet(client, account_id, product_key)
    if source_digest is not None and digest(target) != source_digest:
        raise WriteBlocked(
            "Produktens datakälla har ändrats. Be Claude öppna ett nytt förslag."
        )
    try:
        with merchant_sheets.session(owner) as client:
            before = merchant_sheets.snapshot(client, target, attribute)
    except merchant_sheets.ConsentRequired:
        if plan_id:
            raise
        return sheet_consent(
            settings, owner, account_id, product_key, attribute, value, target
        )
    if before["value"] == value:
        raise WriteBlocked("Förslaget innehåller inga ändrade värden.")
    return save_plan(
        settings,
        owner,
        {
            "customer_id": account_id,
            "account": account,
            "sheet_repair": {
                "target": target,
                "attribute": attribute,
                "before": before,
                "after": value,
            },
            "action": "sheet_repair",
        },
        plan_id=plan_id,
    )


def sheet_consent(
    settings, owner, account_id, product_key, attribute, value, target
):
    import json

    from ads_mcp.connections import crypto
    from ads_mcp.linkedin_auth import connection_store

    plan_id = uuid.uuid4().hex
    draft = (
        crypto()
        .encrypt(
            json.dumps(
                {
                    "account_id": account_id,
                    "product_key": product_key,
                    "attribute": attribute,
                    "value": value,
                    "plan_id": plan_id,
                    "source_digest": digest(target),
                }
            ).encode()
        )
        .decode()
    )
    ticket = connection_store().issue(
        merchant_sheets.CONSENT_TICKET, {"owner": owner, "draft": draft}
    )
    return {
        "status": "google_consent_required",
        "plan_id": plan_id,
        "consent_url": f"{settings.base_url}{merchant_sheets.CONSENT_PATH}/{ticket}",
        "message": "Öppna länken och godkänn Google Sheets. Viks öppnar sedan samma förslag för granskning.",
    }


def finish_sheet_consent(owner, ticket, token_response):
    import json

    from ads_mcp.connections import crypto
    from ads_mcp.linkedin_auth import connection_store

    store = connection_store()
    data = store.peek(ticket, merchant_sheets.CONSENT_TICKET)
    if data["owner"] != owner:
        raise WriteBlocked("Förslagslänken tillhör en annan användare.")
    data = store.consume(ticket, merchant_sheets.CONSENT_TICKET)
    draft = json.loads(crypto().decrypt(data["draft"].encode(), ttl=600))
    google_grant.save(owner, token_response, google_grant.MERCHANT_SHEETS)
    return preview_sheet_repair(owner, **draft)


def recheck(client, change):
    account_id = change["customer_id"]
    if merchant.get_account(client, account_id) != change["account"]:
        raise WriteBlocked("Kontot har ändrats sedan förhandsvisningen.")
    if change["action"] == "shipping":
        return merchant_shipping.replacement(
            client, account_id, change["shipping"]
        )
    if change["action"] == "sheet_repair":
        target = change["sheet_repair"]["target"]
        if (
            merchant_sources.bound_sheet(
                client, account_id, target["product_key"]
            )
            != target
        ):
            raise WriteBlocked(
                "Produktens datakälla har ändrats. Skapa ett nytt förslag."
            )
        return
    if change["action"] == "fetch":
        name = change["feed"]["name"]
        if (
            fetchable_source(client, name) != change["feed"]
            or latest_upload(client, name).get("uploadTime")
            != change["previous_upload"]
        ):
            raise WriteBlocked(
                "Datakällan eller dess senaste inläsning har ändrats."
            )
        return
    sources = {}
    for repair in change["repairs"]:
        _, source, current = repair_snapshot(
            client, account_id, repair["product_key"], repair["after"], sources
        )
        if source != repair["source"] or current != repair["before"]:
            raise WriteBlocked(
                f"Produkt {repair['offer_id']} har ändrats. Skapa ett nytt förslag."
            )


def send_repair(client, account_id, repair):
    product_input = (
        f"accounts/{account_id}/productInputs/{repair['product_key']}"
    )
    return merchant.request(
        client,
        "PATCH",
        f"{merchant.PRODUCTS}/{product_input}",
        params={
            "dataSource": repair["source"]["name"],
            "updateMask": ",".join(
                f"productAttributes.{key}" for key in sorted(repair["after"])
            ),
        },
        json={"name": product_input, "productAttributes": repair["after"]},
    )


def apply(owner, plan_id):
    store = MerchantStore(policy())
    plan = checked_plan(store, owner, plan_id)
    if plan["status"] in {
        "applied",
        "failed",
        "executing",
        "needs_review",
        "verified",
    }:
        return summary(plan)
    check_plan(plan, owner)
    if plan["status"] != "approved":
        raise WriteBlocked("Godkänn förslaget i webbläsaren först.")
    change = plan["change"]
    account_id = change["customer_id"]
    with merchant.session(owner) as client:
        store.transition(plan_id, "approved", "executing", owner=owner)
        result = {"submitted": []}
        final_state = "applied"
        started_mutations = False
        try:
            shipping_settings = recheck(client, change)
            if change["action"] == "shipping":
                store.record_progress(
                    plan_id, owner, {"shipping_attempted": True}
                )
                started_mutations = True
                merchant_shipping.submit(client, account_id, shipping_settings)
                result["shipping_submitted"] = True
            elif change["action"] == "sheet_repair":
                proposal = change["sheet_repair"]
                with merchant_sheets.session(owner) as sheet_client:
                    merchant_sheets.recheck(sheet_client, proposal)
                    store.record_progress(
                        plan_id, owner, {"sheet_edit_attempted": True}
                    )
                    started_mutations = True
                    merchant_sheets.submit(sheet_client, proposal)
                    result["sheet_edit_submitted"] = True
                    current = merchant_sheets.snapshot(
                        sheet_client, proposal["target"], proposal["attribute"]
                    )
                    if current != {
                        **proposal["before"],
                        "value": proposal["after"],
                    }:
                        raise WriteBlocked(
                            "Kalkylbladet bekräftade inte det nya värdet på den godkända produktraden."
                        )
                    result["expected_source_value_visible"] = True
            elif change["action"] == "fetch":
                started_mutations = True
                store.record_progress(plan_id, owner, result)
                merchant.request(
                    client,
                    "POST",
                    f"{merchant.SOURCES}/{change['feed']['name']}:fetch",
                )
                result["feed_requested"] = True
            else:
                started_mutations = True
                for repair in change["repairs"]:
                    result["last_attempted"] = repair["product_key"]
                    store.record_progress(plan_id, owner, result)
                    send_repair(client, account_id, repair)
                    result["submitted"].append(repair["product_key"])
                    store.record_progress(plan_id, owner, result)
        except WriteBlocked as exc:
            rejected = (
                isinstance(exc, merchant_sheets.SheetsRejected)
                and not result.get("sheet_edit_submitted")
            ) or (
                isinstance(exc, merchant.MerchantError)
                and 400 <= exc.code < 500
                and exc.code != 408
            )
            final_state = (
                "failed"
                if not started_mutations or rejected
                else "needs_review"
            )
            result["message"] = str(exc)
        except Exception:
            final_state = "needs_review" if started_mutations else "failed"
            result["message"] = (
                "Google kunde inte bekräfta körningen. Kontrollera status före ett nytt förslag."
            )
        plan = store.transition(
            plan_id, "executing", final_state, owner=owner, result=result
        )
    return summary(plan)


def summary(plan):
    change = plan["change"]
    state = plan["status"]
    if (
        state in {"pending_approval", "approved"}
        and plan["expires_at"] <= time.time()
    ):
        state = "expired"
    return {
        "plan_id": plan["id"],
        "status": state,
        "account": change["account"],
        "action": change["action"],
        **plan.get("progress", {}),
        **plan.get("result", {}),
    }


def release_interrupted_execution(owner, plan_id):
    store = MerchantStore(policy())
    plan = checked_plan(store, owner, plan_id)
    if plan["status"] != "executing":
        return summary(plan)
    # Regular progress updates renew the execution while individual API calls are bounded.
    plan = store.transition(
        plan_id,
        "executing",
        "needs_review",
        owner=owner,
        stale_before=time.time() - 15 * 60,
        result={
            **plan.get("progress", {}),
            "message": "Körningen avbröts. Läs aktuell Merchant Center-status innan du gör ett nytt förslag.",
        },
    )
    return summary(plan)


def status(owner, plan_id, verify):
    plan = checked_plan(MerchantStore(policy()), owner, plan_id)
    output = summary(plan)
    if not verify or output["status"] not in {
        "applied",
        "failed",
        "needs_review",
        "executing",
    }:
        return output
    change = plan["change"]
    if change["action"] == "shipping":
        with merchant.session(owner, read_only=True) as client:
            output.update(
                merchant_shipping.status(
                    client, change["customer_id"], change["shipping"]
                )
            )
        return output
    if change["action"] == "sheet_repair":
        proposal = change["sheet_repair"]
        target = proposal["target"]
        with merchant.session(owner, read_only=True) as client:
            current_target = merchant_sources.bound_sheet(
                client, change["customer_id"], target["product_key"]
            )
        if current_target != target:
            output.update(
                {
                    "expected_source_value_visible": False,
                    "data_source_changed": True,
                }
            )
            return output
        with merchant_sheets.session(owner) as client:
            current = merchant_sheets.snapshot(
                client, target, proposal["attribute"]
            )
        output.update(
            {
                "current_source_value": current["value"],
                "expected_source_value_visible": current["value"]
                == proposal["after"],
                "data_source_id": target["source_name"].rsplit("/", 1)[-1],
                "product_key": target["product_key"],
            }
        )
        return output
    with merchant.session(owner) as client:
        if change["action"] == "fetch":
            upload = latest_upload(client, change["feed"]["name"])
            output.update(
                {
                    "latest_upload": upload,
                    "new_upload_observed": bool(
                        upload.get("uploadTime")
                        and upload.get("uploadTime")
                        != change["previous_upload"]
                    ),
                }
            )
        else:
            products = []
            for repair in change["repairs"]:
                try:
                    product = merchant.get_product(
                        client,
                        merchant.product_path(
                            change["customer_id"], repair["product_key"]
                        ),
                    )
                    view = merchant.product_view(product)
                    view["expected_fields_visible"] = all(
                        view["attributes"].get(key) == value
                        for key, value in repair["after"].items()
                    )
                    view["google_status_updated"] = bool(
                        view["status"].get("lastUpdateDate")
                        and view["status"]["lastUpdateDate"]
                        != repair["previous_update"]
                    )
                    products.append(view)
                except WriteBlocked as exc:
                    products.append(
                        {
                            "product_key": repair["product_key"],
                            "error": str(exc),
                        }
                    )
            output["products"] = products
    return output
