"""Publish a reviewed saved GTM version and verify what became live."""

import re
import time
import uuid
from urllib.parse import urlsplit

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import AuthorizedSession

from ads_mcp import google_grant, gtm_drafts, gtm_versions
from ads_mcp.write_policy import WriteBlocked, digest
from ads_mcp.write_store import check_plan

KIND = "publish_version"
VERSION_ID = re.compile(r"[0-9]{1,24}")
DEFINITE_REJECTIONS = {400, 401, 403, 404, 409, 412, 429}
VERSION_FIELDS = gtm_versions.COMPARE_FIELDS + ",fingerprint,container(publicId,name),tagManagerUrl,deleted"
STALE_EXECUTION_SECONDS = 180


def safe_gtm_url(value):
    if isinstance(value, str):
        parts = urlsplit(value)
        if parts.scheme == "https" and parts.netloc == "tagmanager.google.com":
            return value
    return "https://tagmanager.google.com/"


def version(client, container_path, version_id=None):
    if version_id is not None and not VERSION_ID.fullmatch(version_id):
        raise WriteBlocked("Välj ett numeriskt GTM-versions-ID.")
    resource = f"versions/{version_id}" if version_id else "versions:live"
    data = gtm_drafts.api_request(
        client, "GET", f"{container_path}/{resource}", fields=VERSION_FIELDS
    )
    identifier = data.get("containerVersionId")
    fingerprint = data.get("fingerprint")
    if (
        not isinstance(identifier, str)
        or not VERSION_ID.fullmatch(identifier)
        or (version_id is not None and version_id != identifier)
        or not isinstance(fingerprint, str)
        or not fingerprint
        or data.get("deleted")
    ):
        raise WriteBlocked("GTM bekräftade inte den valda versionen och dess fingeravtryck.")
    return data


def version_receipt(data):
    entities = gtm_versions.index_entities(data)
    return {
        "id": data["containerVersionId"],
        "fingerprint": data["fingerprint"],
        "configuration_digest": digest({
            "entities": [
                [kind, identifier, entities[kind, identifier]]
                for kind, identifier in sorted(entities)
            ]
        }),
    }


def describe(plan, settings):
    change = plan["change"]
    status = plan["status"]
    if status in {"pending_approval", "approved"} and plan["expires_at"] <= time.time():
        status = "expired"
    return {
        "plan_id": plan["id"],
        "status": status,
        "container": change["container"],
        "from_version_id": change["baseline"]["id"],
        "to_version_id": change["candidate"]["id"],
        "diff": change["diff"],
        "version_url": change["version_url"],
        "approval_url": (
            settings.base_url + "/gtm/approvals/" + plan["id"]
            if status == "pending_approval" else None
        ),
        **plan.get("result", {}),
    }


def checked_publish_plan(store, plan_id, owner):
    plan = gtm_drafts.checked_plan(store, plan_id, owner)
    if plan["change"].get("kind") != KIND:
        raise WriteBlocked("Välj ett GTM-publiceringsförslag.")
    return plan


def propose(owner, account_id, container_id, version_id):
    container_path = gtm_drafts.container_path_for(account_id, container_id)
    settings = gtm_drafts.policy()
    read_grant = google_grant.credentials(owner, google_grant.GTM_READ)
    with AuthorizedSession(read_grant, refresh_timeout=12) as client:
        before = version(client, container_path)
        after = version(client, container_path, version_id)
    if before["containerVersionId"] == version_id:
        raise WriteBlocked("Den valda versionen är redan publicerad.")
    container = before.get("container", {})
    public_id = container.get("publicId")
    if not public_id or after.get("container", {}).get("publicId") != public_id:
        raise WriteBlocked("GTM bekräftade inte att versionerna hör till samma container.")
    change = {
        "kind": KIND,
        "customer_id": f"publish-{account_id}-{container_id}",
        "container_path": container_path,
        "container": {"name": container.get("name", ""), "publicId": public_id},
        "baseline": version_receipt(before),
        "candidate": version_receipt(after),
        "diff": gtm_versions.diff(before, after, offset=0, limit=100),
        "version_url": safe_gtm_url(after.get("tagManagerUrl")),
    }
    plan = gtm_drafts.create_plan(gtm_drafts.GTMStore(settings), owner, uuid.uuid4().hex, change)
    return describe(plan, settings)


def blocked(store, plan, owner, message):
    return store.transition(
        plan["id"], "executing", "blocked", owner=owner, result={"message": message}
    )


def readback(client, change):
    live = version_receipt(version(client, change["container_path"]))
    expected = change["candidate"]
    return {
        "live_version_id": live["id"],
        "matches_approved_version": (
            live["id"] == expected["id"]
            and live["configuration_digest"] == expected["configuration_digest"]
        ),
    }


def apply(owner, plan_id):
    settings = gtm_drafts.policy()
    store = gtm_drafts.GTMStore(settings)
    plan = checked_publish_plan(store, plan_id, owner)
    if plan["status"] in {"verified", "executing", "unknown", "blocked"}:
        return describe(plan, settings)
    check_plan(plan, owner)
    if plan["status"] != "approved":
        raise WriteBlocked("Godkänn publiceringen i Viks först.")
    try:
        publish_grant = google_grant.credentials(owner, google_grant.GTM_PUBLISH)
    except google_grant.GrantMissing:
        return {
            **describe(plan, settings),
            "status": "permission_required",
            "consent_url": settings.base_url + "/anslutningar/google?kanal=gtm_publish",
        }

    read_grant = google_grant.credentials(owner, google_grant.GTM_READ)
    change = plan["change"]
    container = change["container_path"]
    expected = change["candidate"]
    with (
        AuthorizedSession(read_grant, refresh_timeout=12) as reader,
        AuthorizedSession(publish_grant, refresh_timeout=12, max_refresh_attempts=0) as writer,
    ):
        store.transition(plan_id, "approved", "executing", owner=owner)
        try:
            live = version_receipt(version(reader, container))
            candidate = version_receipt(version(reader, container, expected["id"]))
        except Exception:
            return describe(blocked(
                store, plan, owner, "GTM-versionerna kunde inte kontrolleras före publiceringen."
            ), settings)
        if live != change["baseline"] or candidate != expected:
            return describe(blocked(
                store, plan, owner,
                "En GTM-version har ändrats sedan godkännandet. Granska ett nytt förslag.",
            ), settings)
        try:
            reply = gtm_drafts.api_request(
                writer,
                "POST",
                f"{container}/versions/{expected['id']}:publish",
                fingerprint=expected["fingerprint"],
                fields="compilerError,containerVersion(containerVersionId)",
            )
        except RefreshError:
            return describe(blocked(
                store, plan, owner, "Publiceringsbehörigheten behöver förnyas i Viks."
            ), settings)
        except gtm_drafts.GTMRejected as exc:
            if exc.status_code in DEFINITE_REJECTIONS:
                return describe(blocked(
                    store, plan, owner, f"Google avvisade publiceringen (HTTP {exc.status_code})."
                ), settings)
            reply = {}
        except Exception:
            reply = {}
        try:
            result = readback(reader, change)
        except Exception:
            result = {"matches_approved_version": False}
        if result["matches_approved_version"]:
            final = "verified"
        elif reply.get("compilerError") is True:
            final = "blocked"
            result["message"] = "Google rapporterade ett kompileringsfel vid publiceringen."
        else:
            final = "unknown"
            result["message"] = "Kontrollera den publicerade versionen med avstämningsverktyget."
        finished = store.transition(plan_id, "executing", final, owner=owner, result=result)
        return describe(finished, settings)


def status(owner, plan_id):
    settings = gtm_drafts.policy()
    plan = checked_publish_plan(gtm_drafts.GTMStore(settings), plan_id, owner)
    return describe(plan, settings)


def reconcile(owner, plan_id):
    settings = gtm_drafts.policy()
    store = gtm_drafts.GTMStore(settings)
    plan = checked_publish_plan(store, plan_id, owner)
    if plan["status"] == "executing":
        cutoff = time.time() - STALE_EXECUTION_SECONDS
        if plan["updated_at"] >= cutoff:
            return describe(plan, settings)
        plan = store.transition(
            plan_id, "executing", "unknown", stale_before=cutoff, owner=owner
        )
    if plan["status"] != "unknown":
        return describe(plan, settings)
    read_grant = google_grant.credentials(owner, google_grant.GTM_READ)
    with AuthorizedSession(read_grant, refresh_timeout=12) as reader:
        result = readback(reader, plan["change"])
    if not result["matches_approved_version"]:
        return {**describe(plan, settings), **result}
    verified = store.transition(plan_id, "unknown", "verified", owner=owner, result=result)
    return describe(verified, settings)
