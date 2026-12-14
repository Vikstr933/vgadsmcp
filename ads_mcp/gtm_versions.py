"""Compare GTM versions and validate Viks workspaces with Google's compiler."""

import re
from collections import Counter

from google.auth.transport.requests import AuthorizedSession

from ads_mcp import google_grant, gtm_drafts
from ads_mcp.write_policy import WriteBlocked

ENTITY_IDS = {
    "tag": "tagId",
    "trigger": "triggerId",
    "variable": "variableId",
    "builtInVariable": "type",
    "folder": "folderId",
    "zone": "zoneId",
    "customTemplate": "templateId",
    "client": "clientId",
    "gtagConfig": "gtagConfigId",
    "transformation": "transformationId",
}
COMPARE_FIELDS = ",".join(("containerVersionId", "name", *ENTITY_IDS))
METADATA = {"fingerprint", "path", "accountId", "containerId", "workspaceId", "tagManagerUrl"}


def index_entities(version):
    entities = {}
    for kind, id_field in ENTITY_IDS.items():
        for entity in version.get(kind, []):
            key = (kind, entity[id_field])
            if not isinstance(key[1], str) or not key[1] or key in entities:
                raise ValueError("Invalid GTM entity identity")
            entities[key] = {
                field: value
                for field, value in entity.items()
                if field not in METADATA
            }
    return entities


def diff(before, after, *, limit, offset):
    left = index_entities(before)
    right = index_entities(after)
    changes = []
    for kind, entity_id in sorted(left.keys() | right.keys()):
        old = left.get((kind, entity_id))
        new = right.get((kind, entity_id))
        if old == new:
            continue
        change = {
            "kind": kind,
            "id": entity_id,
            "change": "added" if old is None else "removed" if new is None else "modified",
            "before_name": old.get("name") if old else None,
            "after_name": new.get("name") if new else None,
        }
        if old is not None and new is not None:
            change["changed_fields"] = sorted(
                key for key in old.keys() | new.keys()
                if key not in old or key not in new or old[key] != new[key]
            )
        changes.append(change)
    return {
        "from_version_id": before["containerVersionId"],
        "to_version_id": after["containerVersionId"],
        "counts": dict(Counter(item["change"] for item in changes)),
        "total": len(changes),
        "changes": changes[offset : offset + limit],
        "next_offset": offset + limit if offset + limit < len(changes) else None,
    }


def validate_draft(owner, plan_id):
    settings = gtm_drafts.policy()
    plan = gtm_drafts.checked_plan(gtm_drafts.GTMStore(settings), plan_id, owner)
    if plan["status"] != "applied":
        raise WriteBlocked("Validering kräver ett godkänt utkast som finns i GTM.")

    workspace_id = plan.get("result", {}).get("workspace_id")
    if not isinstance(workspace_id, str) or not re.fullmatch(r"[0-9]{1,24}", workspace_id):
        raise WriteBlocked("Förslaget saknar ett verifierat GTM-arbetsyte-ID.")

    change = plan["change"]
    path = change["container_path"] + f"/workspaces/{workspace_id}"
    target = {
        "plan_id": plan_id,
        "container": change["container"],
        "workspace_id": workspace_id,
    }
    try:
        credentials = google_grant.credentials(owner, google_grant.GTM_VERSION_PREVIEW)
    except google_grant.GrantMissing:
        return {
            **target,
            "status": "permission_required",
            "consent_url": settings.base_url + "/anslutningar/google?kanal=gtm_preview",
            "message": "Google kräver versionsbehörighet för att validera arbetsytan.",
        }

    with AuthorizedSession(
        credentials, refresh_timeout=12, max_refresh_attempts=0
    ) as client:
        preview = gtm_drafts.api_request(
            client,
            "POST",
            path + ":quick_preview",
            fields="containerVersion(containerVersionId),syncStatus(mergeConflict,syncError),compilerError",
        )

    sync = preview.get("syncStatus", {})
    flags = {
        "merge_conflict": sync.get("mergeConflict", False),
        "sync_error": sync.get("syncError", False),
        "compiler_error": preview.get("compilerError", False),
    }
    if any(type(value) is not bool for value in flags.values()):
        raise WriteBlocked("Google returnerade ogiltig status för förhandsvisningen.")
    version = preview.get("containerVersion")
    if flags["merge_conflict"] or flags["sync_error"]:
        status = "sync_blocked"
    elif flags["compiler_error"]:
        status = "compiler_error"
    elif isinstance(version, dict) and version.get("containerVersionId"):
        status = "compiled"
    else:
        status = "unconfirmed"
    return {**target, **flags, "status": status, "published": False}
