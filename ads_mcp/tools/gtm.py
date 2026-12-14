"""Read GTM configuration with the signed-in member's dedicated Google grant."""

from datetime import date
from typing import Annotated, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from google.auth.exceptions import RefreshError, TransportError
from google.auth.transport.requests import AuthorizedSession
from mcp.types import ToolAnnotations
from pydantic import Field
from requests.exceptions import RequestException

from ads_mcp import (
    google_grant, gtm_audit, gtm_drafts, gtm_publish, gtm_tag_edits, gtm_versions,
    purchase_diagnostics as purchases, purchase_gtm,
)
from ads_mcp.gtm_review_card import REVIEW_URI
from ads_mcp.write_policy import WriteBlocked, principal

gtm_mcp = FastMCP("gtm")
READ = ToolAnnotations(readOnlyHint=True)
ID = Annotated[str, Field(pattern=r"^[0-9]{1,24}$")]
PAGE = Annotated[str | None, Field(max_length=4096)]
PlanId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
BASE = gtm_drafts.BASE
ENTITY_FIELDS = {
    "tags": (
        "tag",
        "tagId,name,type,paused,firingTriggerId,blockingTriggerId,consentSettings",
    ),
    "triggers": ("trigger", "triggerId,name,type"),
    "variables": ("variable", "variableId,name,type"),
}


def read(path, *, fields, page_token=None, owner=None):
    try:
        credentials = google_grant.credentials(
            owner if owner is not None else principal(), google_grant.GTM_READ
        )
        params = {"fields": fields}
        if page_token:
            params["pageToken"] = page_token
        with AuthorizedSession(credentials, refresh_timeout=12) as client:
            response = client.get(
                BASE + path, params=params, timeout=15, allow_redirects=False
            )
    except WriteBlocked as exc:
        raise ToolError(str(exc)) from None
    except RefreshError:
        raise ToolError(
            "GTM-åtkomsten behöver förnyas i Min översikt."
        ) from None
    except (RequestException, TransportError):
        raise ToolError("Google Tag Manager svarar inte just nu.") from None
    if response.status_code == 401:
        raise ToolError("GTM-åtkomsten behöver förnyas i Min översikt.")
    if response.status_code == 403:
        raise ToolError(
            "GTM nekade åtkomst. Kontrollera att Tag Manager API är aktiverat och att ditt Google-konto har åtkomst till containern."
        )
    if response.status_code == 404:
        raise ToolError(
            "GTM-resursen hittades inte. Kontrollera ID:t och din åtkomst."
        )
    if response.status_code == 429:
        raise ToolError(
            "Google Tag Managers anropsgräns nåddes. Försök igen senare."
        )
    if response.status_code != 200:
        raise ToolError(
            f"Google Tag Manager returnerade HTTP {response.status_code}."
        )
    try:
        return response.json()
    except ValueError:
        raise ToolError(
            "Google Tag Manager returnerade ett oväntat svar."
        ) from None


@gtm_mcp.tool(annotations=READ)
def list_accounts(page_token: PAGE = None) -> dict:
    """List GTM accounts accessible to the connected Google user. Pass nextPageToken to continue."""
    return read(
        "accounts",
        fields="account(accountId,name,path),nextPageToken",
        page_token=page_token,
    )


@gtm_mcp.tool(annotations=READ)
def list_containers(account_id: ID, page_token: PAGE = None) -> dict:
    """List containers for a GTM account. The numeric containerId is used by other tools."""
    return read(
        f"accounts/{account_id}/containers",
        fields="container(containerId,publicId,name,path,usageContext),nextPageToken",
        page_token=page_token,
    )


@gtm_mcp.tool(annotations=READ)
def list_workspaces(
    account_id: ID, container_id: ID, page_token: PAGE = None
) -> dict:
    """List workspaces in a GTM container, including their numeric IDs."""
    return read(
        f"accounts/{account_id}/containers/{container_id}/workspaces",
        fields="workspace(workspaceId,path,name,description),nextPageToken",
        page_token=page_token,
    )


@gtm_mcp.tool(annotations=READ)
def list_entities(
    account_id: ID,
    container_id: ID,
    workspace_id: ID,
    kind: Literal["tags", "triggers", "variables"],
    page_token: PAGE = None,
) -> dict:
    """Inventory workspace tags, triggers or variables. Includes tag firing, blocking and consent references."""
    name, fields = ENTITY_FIELDS[kind]
    return read(
        f"accounts/{account_id}/containers/{container_id}/workspaces/{workspace_id}/{kind}",
        fields=f"{name}({fields}),nextPageToken",
        page_token=page_token,
    )


@gtm_mcp.tool(annotations=READ)
def live_version(account_id: ID, container_id: ID) -> dict:
    """Read the published version and its tag, trigger and variable inventory."""
    entities = ",".join(
        f"{name}({fields})" for name, fields in ENTITY_FIELDS.values()
    )
    return read(
        f"accounts/{account_id}/containers/{container_id}/versions:live",
        fields=f"containerVersionId,name,fingerprint,{entities}",
    )


@gtm_mcp.tool(annotations=READ)
def audit_published_container(
    account_id: ID,
    container_id: ID,
    tag_id: ID | None = None,
    version_id: ID | None = None,
    offset: Annotated[int, Field(ge=0)] = 0,
    limit: Annotated[int, Field(ge=1, le=50)] = 20,
) -> dict:
    """Trace GTM tags to firing/blocking triggers, referenced variables and sequenced tags. Shows additional consent and server-container counts. Reads live by default or a saved version when version_id is supplied. For pagination, pass next_offset and the returned version_id to keep the same snapshot. Verify delivery separately."""
    if offset and version_id is None:
        raise ToolError("Ange version_id när du fortsätter till nästa sida.")
    resource = f"versions/{version_id}" if version_id else "versions:live"
    version = read(
        f"accounts/{account_id}/containers/{container_id}/{resource}",
        fields=gtm_audit.FIELDS,
    )
    try:
        if version_id is not None and version["containerVersionId"] != version_id:
            raise ValueError("Unexpected container version")
        return {
            "source": "saved_version" if version_id else "published",
            **gtm_audit.describe_version(
                version, tag_id=tag_id, offset=offset, limit=limit
            ),
        }
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ToolError("GTM returnerade en version i oväntat format.") from None


@gtm_mcp.tool(annotations=READ)
def diagnose_purchase_tracking(
    web: purchases.Container,
    since: date,
    until: date,
    server: purchases.Container | None = None,
    analytics: purchases.Analytics | None = None,
    meta: purchases.Meta | None = None,
    test_evidence: purchases.TestEvidence | None = None,
    shopify_orders: Annotated[int, Field(ge=0, le=1_000_000_000)] | None = None,
) -> dict:
    """Trace purchase measurement using published web GTM and optionally server GTM, GA4 and Meta. Select known customer resources. Reads configuration and aggregate Purchase activity for up to 31 inclusive dates. Identifies observable triggers, destinations, consent settings, stream reports and ad pixel links. A supplied Shopify count is a reference. Supply only observed event-ID presence/match, without IDs or customer data. Runtime measurements and deduplication require a separate test. No settings are changed."""
    owner = principal()
    return purchases.diagnose(
        owner, web=web, server=server, analytics_target=analytics, meta_target=meta,
        since=since, until=until, test_evidence=test_evidence, shopify_orders=shopify_orders,
        read_gtm=lambda path: read(path, fields=purchase_gtm.CONFIG_FIELDS, owner=owner),
    )


@gtm_mcp.tool(annotations=READ)
def list_versions(
    account_id: ID, container_id: ID, page_token: PAGE = None
) -> dict:
    """List saved GTM version IDs and entity counts. Read live_version to identify the currently published version. Follow nextPageToken."""
    return read(
        f"accounts/{account_id}/containers/{container_id}/version_headers",
        fields="containerVersionHeader(containerVersionId,name,numTags,numTriggers,numVariables),nextPageToken",
        page_token=page_token,
    )


@gtm_mcp.tool(annotations=READ)
def compare_versions(
    account_id: ID,
    container_id: ID,
    to_version_id: ID,
    from_version_id: ID | None = None,
    offset: Annotated[int, Field(ge=0)] = 0,
    limit: Annotated[int, Field(ge=1, le=50)] = 25,
) -> dict:
    """Compare two saved GTM container versions or compare the live version to a saved version. Reports added, removed and modified entities and changed field names, without returning their parameter values. For pagination supply next_offset and the returned from_version_id."""
    if offset and from_version_id is None:
        raise ToolError("Ange from_version_id när du fortsätter till nästa sida.")
    path = f"accounts/{account_id}/containers/{container_id}/versions"
    try:
        before = read(
            f"{path}/{from_version_id}" if from_version_id else f"{path}:live",
            fields=gtm_versions.COMPARE_FIELDS,
        )
        after = read(f"{path}/{to_version_id}", fields=gtm_versions.COMPARE_FIELDS)
        if (
            from_version_id and before["containerVersionId"] != from_version_id
        ) or after["containerVersionId"] != to_version_id:
            raise ValueError("Unexpected GTM version")
        return gtm_versions.diff(before, after, limit=limit, offset=offset)
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ToolError("GTM returnerade versioner i oväntat format.") from None


@gtm_mcp.tool(annotations=READ)
def workspace_status(
    account_id: ID, container_id: ID, workspace_id: ID
) -> dict:
    """Read workspace changes and merge conflicts. Does not sync or modify the workspace."""
    return read(
        f"accounts/{account_id}/containers/{container_id}/workspaces/{workspace_id}/status",
        fields="workspaceChange(changeStatus,tag(tagId,name),trigger(triggerId,name),variable(variableId,name)),mergeConflict(entityInWorkspace(changeStatus,tag(tagId,name),trigger(triggerId,name),variable(variableId,name))",
    )


def draft_call(operation):
    try:
        return operation()
    except WriteBlocked as exc:
        raise ToolError(str(exc)) from None
    except RefreshError:
        raise ToolError(
            "Förnya utkaståtkomsten för GTM i Min översikt."
        ) from None
    except Exception:
        raise ToolError(
            "GTM-utkastet kunde inte hanteras. Kontrollera förslagets status före ett nytt försök."
        ) from None


@gtm_mcp.tool(
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False)
)
def propose_tracking_draft(
    account_id: ID, container_id: ID, draft: gtm_drafts.TrackingDraft
) -> dict:
    """Preview a new GTM web workspace with a GA4 event or Google Ads conversion tag and a data-layer trigger. Use verified IDs and data-layer keys. Returns an owner approval URL; no workspace is created yet."""
    return draft_call(
        lambda: gtm_drafts.propose(principal(), account_id, container_id, draft)
    )


@gtm_mcp.tool(
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False)
)
def propose_data_layer_draft(
    account_id: ID, container_id: ID, draft: gtm_drafts.DataLayerDraft
) -> dict:
    """Preview a batch of custom-event triggers and data-layer variables for a GTM web container. Use verified event names and data-layer paths from the website. Returns an approval URL without creating a workspace. After approval, use apply_tracking_draft with the same plan ID."""
    return draft_call(
        lambda: gtm_drafts.propose_data_layer(
            principal(), account_id, container_id, draft
        )
    )


@gtm_mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=True
    )
)
def apply_tracking_draft(plan_id: str) -> dict:
    """Create the exact reviewed GTM draft in its own workspace after browser approval. Never creates or publishes a container version. Check draft status after an uncertain result."""
    return draft_call(lambda: gtm_drafts.apply(principal(), plan_id))


@gtm_mcp.tool(
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False)
)
def validate_tracking_draft(plan_id: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]) -> dict:
    """Run GTM quick preview for an approved and applied Viks workspace. Reports compiler and sync status. May need a separate Google consent link. Does not publish or test whether live website events fire."""
    return draft_call(lambda: gtm_versions.validate_draft(principal(), plan_id))


@gtm_mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
def preview_publish_version(account_id: ID, container_id: ID, version_id: ID) -> dict:
    """Preview publication of an existing saved GTM version, including a rollback to a prior version. Compare to live and return a Viks approval link. This proposal makes no change in GTM. To test draft compilation separately, use validate_tracking_draft."""
    return draft_call(
        lambda: gtm_publish.propose(principal(), account_id, container_id, version_id)
    )


@gtm_mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True))
def publish_approved_version(plan_id: PlanId) -> dict:
    """Publish only the saved GTM version approved in Viks. Rechecks both versions, then reads back live. First use may require Google publishing consent. For an uncertain result use reconcile_publish_version rather than creating a new proposal."""
    return draft_call(lambda: gtm_publish.apply(principal(), plan_id))


@gtm_mcp.tool(annotations=READ)
def publish_version_status(plan_id: PlanId) -> dict:
    """Check a Viks GTM publication proposal, including its approval and verified live version receipt."""
    return draft_call(lambda: gtm_publish.status(principal(), plan_id))


@gtm_mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True))
def reconcile_publish_version(plan_id: PlanId) -> dict:
    """Read the GTM live version to reconcile an uncertain publication. Can confirm the receipt and release the Viks lock when the approved version is live. Sends no publication request."""
    return draft_call(lambda: gtm_publish.reconcile(principal(), plan_id))


@gtm_mcp.tool(annotations=READ)
def tracking_draft_status(plan_id: str) -> dict:
    """Check a tracking proposal's approval and execution status, including a known workspace ID."""
    return draft_call(lambda: gtm_drafts.status(principal(), plan_id))


@gtm_mcp.tool(annotations=READ)
def inspect_published_tag(account_id: ID, container_id: ID, tag_id: ID) -> dict:
    """Inspect an existing published tag, its editable fields and available user-defined triggers. The numeric tag_id comes from live_version."""
    version = read(
        f"accounts/{account_id}/containers/{container_id}/versions:live",
        fields="containerVersionId,tag(tagId,name,type,paused,firingTriggerId,blockingTriggerId,parameter(key,type,value)),trigger(triggerId,name)",
    )
    return draft_call(lambda: gtm_tag_edits.inspect_tag(version, tag_id))


@gtm_mcp.tool(
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False)
)
def propose_tag_edit(
    account_id: ID, container_id: ID, tag_id: ID, edit: gtm_tag_edits.TagEdit
) -> dict:
    """Preview edits to a published tag in a new GTM web workspace. Use inspect_published_tag first for its fields and trigger IDs. Returns a before/after diff and browser approval URL. After approval, use apply_tracking_draft with the same plan ID. No production publishing."""
    return draft_call(
        lambda: gtm_drafts.propose_tag_edit(
            principal(), account_id, container_id, tag_id, edit
        )
    )


@gtm_mcp.tool(annotations=READ, app={"resourceUri": REVIEW_URI})
def review_tracking_draft(
    plan_id: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")] | None = None,
) -> dict:
    """Show an existing GTM proposal and its exact changes in Claude using its plan ID. For an explicit demo, omit the ID to show a fictional card. This is read-only. The owner approves real proposals via the link to Viks."""

    def read_review():
        owner = principal()
        if plan_id:
            return gtm_drafts.review(owner, plan_id)
        return {
            "status": "demo",
            "container": {"publicId": "Exempelcontainer"},
            "tag": {"tag_name": "Exempel: köp"},
            "changes": {"paused": {"before": False, "after": True}},
            "message": "Demokort med exempeldata. Inget förslag har skapats.",
        }

    return draft_call(read_review)
