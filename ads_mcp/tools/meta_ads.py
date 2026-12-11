"""Report on Meta ads and execute specifically approved account changes."""

from datetime import date
from typing import Annotated, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from ads_mcp import meta_images, meta_reporting as reporting, meta_workflow as workflow
from ads_mcp.write_policy import WriteBlocked, principal

meta_ads_mcp = FastMCP("meta_ads")
READ = ToolAnnotations(readOnlyHint=True)
PREVIEW = ToolAnnotations(readOnlyHint=False, destructiveHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True)
MetaId = Annotated[str, Field(pattern=f"^{meta_images.ACCOUNT_ID}$")]
PlanId = Annotated[str, Field(pattern=f"^{meta_images.PLAN_ID}$")]
Limit = Annotated[int, Field(ge=1, le=50)]
Cursor = Annotated[str, Field(min_length=1, max_length=4096)]


def call(operation, *args, **kwargs):
    try:
        return operation(principal(), *args, **kwargs)
    except WriteBlocked as exc:
        raise ToolError(str(exc)) from None
    except Exception:
        raise ToolError("Viks kunde inte slutföra Meta-anropet.") from None


@meta_ads_mcp.tool(annotations=READ)
def list_campaigns(
    account_id: MetaId, limit: Limit = 25, cursor: Cursor | None = None
) -> dict:
    """List Meta campaigns with IDs, objective, status and budgets. Discover the exact ad account with meta_images_list_accounts. Follow next_cursor."""
    return call(reporting.list_entities, account_id, "campaign", limit, cursor)


@meta_ads_mcp.tool(annotations=READ)
def list_ad_sets(
    account_id: MetaId,
    campaign_id: MetaId | None = None,
    limit: Limit = 25,
    cursor: Cursor | None = None,
) -> dict:
    """List Meta ad sets in the selected ad account, optionally under one campaign. Follow next_cursor to continue."""
    return call(
        reporting.list_entities,
        account_id,
        "adset",
        limit,
        cursor,
        parent_level="campaign",
        parent_id=campaign_id,
    )


@meta_ads_mcp.tool(annotations=READ)
def list_ads(
    account_id: MetaId,
    campaign_id: MetaId | None = None,
    ad_set_id: MetaId | None = None,
    limit: Limit = 25,
    cursor: Cursor | None = None,
) -> dict:
    """List Meta ads with campaign and ad set IDs and their configured and effective statuses. Optionally select one campaign or one ad set."""
    if campaign_id and ad_set_id:
        raise ToolError("Ange högst ett kampanj-ID eller annonsuppsättnings-ID.")
    return call(
        reporting.list_entities,
        account_id,
        "ad",
        limit,
        cursor,
        parent_level="adset" if ad_set_id else "campaign",
        parent_id=ad_set_id or campaign_id,
    )


@meta_ads_mcp.tool(annotations=READ)
def insights(
    account_id: MetaId,
    level: reporting.ReportLevel,
    since: date,
    until: date,
    entity_id: MetaId | None = None,
    limit: Limit = 25,
    cursor: Cursor | None = None,
) -> dict:
    """Read Meta Ads performance by account, campaign, ad set or ad for inclusive YYYY-MM-DD dates. Optionally specify one entity at the chosen level. Metrics include spend, reach, clicks, actions, action values and purchase ROAS. Preserve Meta's action types and attribution, and follow next_cursor."""
    return call(
        reporting.insights, account_id, level, since, until, entity_id, limit, cursor
    )


@meta_ads_mcp.tool(annotations=PREVIEW)
def preview_budget(
    account_id: MetaId,
    level: Literal["campaign", "adset"],
    entity_id: MetaId,
    budget_period: reporting.BudgetPeriod,
    amount: Annotated[str, Field(pattern=r"^[0-9]{1,12}(?:\.[0-9]{1,2})?$")],
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")],
) -> dict:
    """Propose an absolute change to an existing Meta campaign or ad set budget. Use the existing daily or lifetime period and a major-unit decimal string, e.g. '800.00' in SEK. Show the before/after amounts and approval URL. Preview reads Meta and does not change it."""
    return call(
        workflow.preview,
        account_id,
        level,
        entity_id,
        budget_period + "_budget",
        amount,
        currency,
    )


@meta_ads_mcp.tool(annotations=PREVIEW)
def preview_pause(
    account_id: MetaId, level: reporting.Level, entity_id: MetaId
) -> dict:
    """Propose pausing exactly one Meta campaign, ad set or ad. Show the approval URL and affected object. Preview reads Meta and does not change it."""
    return call(workflow.preview, account_id, level, entity_id, "status")


@meta_ads_mcp.tool(annotations=WRITE)
def execute_approved_plan(plan_id: PlanId) -> dict:
    """Apply one Meta budget or pause plan after the owner has approved the exact proposal in Viks. The plan is single-use. Report verified only after Meta read-back; reconcile unknown results instead of repeating them."""
    return call(workflow.execute, plan_id)


@meta_ads_mcp.tool(annotations=READ)
def plan_status(plan_id: PlanId) -> dict:
    """Read the status and stored verification of the signed-in member's Meta proposal."""
    return call(workflow.status, plan_id)


@meta_ads_mcp.tool(annotations=PREVIEW)
def reconcile_plan(plan_id: PlanId) -> dict:
    """Read back Meta after an uncertain change and update the proposal's verification state. Never submits a new change to Meta."""
    return call(workflow.reconcile, plan_id)
