"""Report on Meta ads and execute specifically approved account changes."""

from datetime import date
from typing import Annotated, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import AwareDatetime, Field

from ads_mcp import (
    meta_ad_batches as batches,
    meta_ad_editor as editor,
    meta_ad_specs as specs,
    meta_catalog as catalog,
    meta_catalog_writes as catalog_writes,
    meta_feed_health as feed_health,
    meta_images,
    meta_reels,
    meta_reporting as reporting,
    meta_workflow as workflow,
)
from ads_mcp.support_diagnostics import meta_failure
from ads_mcp.write_policy import WriteBlocked, principal

meta_ads_mcp = FastMCP("meta_ads")
READ = ToolAnnotations(readOnlyHint=True)
PREVIEW = ToolAnnotations(readOnlyHint=False, destructiveHint=False)
WRITE = ToolAnnotations(
    readOnlyHint=False, destructiveHint=True, idempotentHint=True
)
MetaId = Annotated[str, Field(pattern=f"^{meta_images.ACCOUNT_ID}$")]
PlanId = Annotated[str, Field(pattern=f"^{meta_images.PLAN_ID}$")]
Limit = Annotated[int, Field(ge=1, le=50)]
Cursor = Annotated[str, Field(min_length=1, max_length=4096)]
ReelsImages = Annotated[
    list[meta_reels.ReelsImage], Field(min_length=1, max_length=10)
]


def call(operation, *args, **kwargs):
    try:
        return operation(principal(), *args, **kwargs)
    except meta_images.MetaRejected as exc:
        raise meta_failure(exc) from None
    except WriteBlocked as exc:
        raise ToolError(str(exc)) from None
    except Exception:
        raise ToolError("Viks kunde inte slutföra Meta-anropet.") from None


@meta_ads_mcp.tool(annotations=READ)
def list_catalog_businesses(limit: Limit = 25, cursor: Cursor | None = None) -> dict:
    """List Meta business portfolios accessible to your personal Viks connection. Use a selected business ID with list_product_catalogs. Follow next_cursor."""
    return call(catalog.list_businesses, limit, cursor)


@meta_ads_mcp.tool(annotations=READ)
def list_product_catalogs(
    business_id: MetaId | None = None,
    account_id: MetaId | None = None,
    relationship: Literal["owned", "shared"] = "owned",
    limit: Limit = 25,
    cursor: Cursor | None = None,
) -> dict:
    """List owned or client-shared catalogs in one Meta business portfolio. Supply either business_id (including an agency portfolio) or account_id to discover the ad account owner's portfolio. This is a portfolio inventory, not a check that a catalog is attached to an ad account. Follow next_cursor."""
    return call(catalog.list_catalogs, business_id, account_id, relationship, limit, cursor)


@meta_ads_mcp.tool(annotations=READ)
def inspect_ad_set_catalog(account_id: MetaId, ad_set_id: MetaId) -> dict:
    """Read catalog and product-set references explicitly present on a Meta ad set and its campaign. Checks both objects belong to the selected ad account. A missing reference shows only what Meta returned for these objects."""
    return call(catalog.ad_set_catalog, account_id, ad_set_id)


@meta_ads_mcp.tool(annotations=READ)
def list_catalog_resources(
    catalog_id: MetaId, kind: Literal["feeds", "product_sets", "products"],
    limit: Limit = 25, cursor: Cursor | None = None,
) -> dict:
    """Read a Meta catalog's product feeds, sets or product status. Returns identifiers and basic metadata. Use a feed ID with list_catalog_feed_uploads to diagnose imports. Follow next_cursor."""
    return call(catalog.list_catalog_resources, catalog_id, kind, limit, cursor)


@meta_ads_mcp.tool(annotations=READ)
def diagnose_catalog_feed(feed_id: MetaId) -> dict:
    """Summarize a Meta feed's latest upload, expected cadence and last observed successful import. Shows latest errors and warnings from a prior successful import separately. A long-running row without an end time is an observation, not proof of cause. Reads Meta only; does not fetch the source file or start an import."""
    return call(feed_health.diagnose, feed_id)


@meta_ads_mcp.tool(annotations=READ)
def list_catalog_feed_uploads(
    feed_id: MetaId, limit: Limit = 25, cursor: Cursor | None = None
) -> dict:
    """Read one Meta catalog feed's upload history, latest upload ID, item counts and error counts. Use an upload ID with list_catalog_upload_errors. Follow next_cursor."""
    return call(catalog.list_feed_uploads, feed_id, limit, cursor)


@meta_ads_mcp.tool(annotations=READ)
def list_catalog_upload_errors(
    upload_id: MetaId, limit: Limit = 25, cursor: Cursor | None = None
) -> dict:
    """Read error categories, severities and affected counts for an upload selected from a Meta catalog feed's upload history. An empty page is specific to that import. Follow next_cursor."""
    return call(catalog.list_upload_errors, upload_id, limit, cursor)


@meta_ads_mcp.tool(annotations=READ)
def check_catalog_access(catalog_id: MetaId | None = None) -> dict:
    """Check Viks' current Meta catalog and business OAuth grants. With a catalog ID, test its feeds, sets and products separately using read-only requests. Report missing grants and unavailable collections explicitly. This does not test write access."""
    return call(catalog.check_access, catalog_id)


@meta_ads_mcp.tool(annotations=READ)
def trace_catalog_ad(account_id: MetaId, ad_id: MetaId) -> dict:
    """Trace an existing Meta catalog ad using Viks. Reads the ad creative and its campaign/ad set references, resolves the product set and tries the catalog's feeds. When detailed listing is rejected, tries a bounded sample of product-set items to identify their reported feeds. Keep access errors distinct from empty results. Follow a confirmed feed ID with meta_ads_list_catalog_feed_uploads."""
    return call(catalog.trace_ad, account_id, ad_id)


@meta_ads_mcp.tool(annotations=READ)
def find_catalog_product(
    catalog_id: MetaId,
    retailer_id: Annotated[str, Field(min_length=1, max_length=150)],
    limit: Limit = 10,
    cursor: Cursor | None = None,
) -> dict:
    """Find an exact retailer SKU from a Meta import error in the selected catalog. Returns matching Graph product IDs; use inspect_catalog_product for upstream feed evidence. An absent item may have failed ingestion."""
    return call(catalog.find_product, catalog_id, retailer_id, limit, cursor)


@meta_ads_mcp.tool(annotations=READ)
def inspect_catalog_product(catalog_id: MetaId, product_id: MetaId) -> dict:
    """Read one existing Meta catalog item by its Graph object ID, confirm it belongs to the catalog, and show its retailer ID, review status and source feed when provided. An omitted feed cannot establish that the item is managed manually."""
    return call(catalog.inspect_product, catalog_id, product_id)


@meta_ads_mcp.tool(annotations=READ)
def list_catalog_error_samples(
    error_id: MetaId, limit: Limit = 25, cursor: Cursor | None = None
) -> dict:
    """Read retailer IDs (SKUs) and row numbers for samples of a Meta upload error. Use an error ID returned by meta_ads_list_catalog_upload_errors. Samples are a subset, and a retailer ID is distinct from a Meta Graph product ID."""
    return call(catalog.list_error_samples, error_id, limit, cursor)


@meta_ads_mcp.tool(annotations=PREVIEW)
def preview_edit_catalog_product(
    catalog_id: MetaId,
    product_id: MetaId,
    field: catalog_writes.ProductField,
    value: catalog_writes.ProductValue,
) -> dict:
    """Preview a text correction on an existing product managed directly in Meta. The catalog must report zero feeds. The owner confirms the source and approves the exact before/after in Viks. For external feeds or Shopify fix the upstream source. Execute an approved plan via meta_ads_execute_approved_plan."""
    return call(catalog_writes.preview, catalog_id, product_id, field, value)


@meta_ads_mcp.tool(annotations=PREVIEW)
def preview_create_catalog_ad(
    account_id: MetaId,
    source_ad_id: MetaId,
    catalog_id: MetaId,
    product_set_id: MetaId,
    name: Annotated[str, Field(min_length=1, max_length=100)],
) -> dict:
    """Preview a new PAUSED Meta catalog ad using the selected existing catalog creative and the source ad's ad set. Supply the catalog and product-set IDs verified with trace_catalog_ad. Uses the identical creative and validates the catalog binding before execution. Activation is a separate approval."""
    return call(editor.preview_catalog_ad, account_id, source_ad_id, catalog_id, product_set_id, name)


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
        raise ToolError(
            "Ange högst ett kampanj-ID eller annonsuppsättnings-ID."
        )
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
def list_activity(
    account_id: MetaId,
    since: date,
    until: date,
    limit: Limit = 25,
    cursor: Cursor | None = None,
) -> dict:
    """Read the selected Meta ad account's activity history to investigate when changes occurred and which objects were affected. Dates are inclusive UTC, at most 31 days. Use next_cursor for more activity in the same interval. Actor names and raw activity payloads are omitted."""
    return call(reporting.list_activity, account_id, since, until, limit, cursor)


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
        reporting.insights,
        account_id,
        level,
        since,
        until,
        entity_id,
        limit,
        cursor,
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
    """Propose pausing exactly one Meta campaign, ad set or ad. Show the approval URL and affected object. Preview reads Meta and does not change it. For multiple ads in one campaign, collect pending ad plan IDs for this action and share one meta_ads_preview_ad_approval_batch link."""
    return call(workflow.preview, account_id, level, entity_id, "status")


@meta_ads_mcp.tool(annotations=PREVIEW)
def preview_activation(
    account_id: MetaId, level: reporting.Level, entity_id: MetaId
) -> dict:
    """Preview enabling one paused Meta campaign, ad set or ad. Show exactly which ads may start serving, budget and currency, then share the separate Viks approval link. An active configured status does not establish delivery. For multiple ads in one campaign, collect pending ad plan IDs for this action and share one meta_ads_preview_ad_approval_batch link."""
    return call(workflow.preview_activation, account_id, level, entity_id)


@meta_ads_mcp.tool(annotations=READ)
def diagnose_delivery(
    account_id: MetaId,
    level: reporting.Level,
    entity_id: MetaId,
    since: date | None = None,
    until: date | None = None,
) -> dict:
    """Explain Meta delivery signals for one scoped campaign, ad set or ad and its parents. Optionally provide both dates to read observed impressions. Show provider-reported blockers separately from unknown reasons for zero delivery."""
    from ads_mcp.meta_diagnostics import diagnose_delivery as diagnose

    return call(diagnose, account_id, level, entity_id, since, until)


@meta_ads_mcp.tool(annotations=READ)
def search_cities(account_id: MetaId, query: Annotated[str, Field(min_length=2, max_length=100)],
                  country: Annotated[str, Field(pattern="^[A-Z]{2}$")], limit: Limit = 20) -> dict:
    """Find Meta city keys by name and ISO country. Confirm region before targeting. A country inclusion alongside cities may reach the whole country."""
    from ads_mcp.meta_diagnostics import search_cities as search
    return call(search, account_id, query, country, limit)


@meta_ads_mcp.tool(annotations=READ)
def search_interests(
    account_id: MetaId,
    query: Annotated[str, Field(min_length=2, max_length=100)],
    limit: Limit = 20,
) -> dict:
    """Find Meta targeting interests by name under the selected account. Use provider-returned numeric IDs and show any provider-supplied audience ranges as estimates."""
    from ads_mcp.meta_diagnostics import search_interests as search

    return call(search, account_id, query, limit)


@meta_ads_mcp.tool(annotations=READ)
def estimate_reach(account_id: MetaId, ad_set_id: MetaId) -> dict:
    """Request a provider estimate for the exact targeting on an existing Meta ad set. This reads the account and does not change targeting."""
    from ads_mcp.meta_diagnostics import estimate_reach as estimate

    return call(estimate, account_id, ad_set_id)


@meta_ads_mcp.tool(annotations=READ)
def list_assets(
    account_id: MetaId,
    asset_type: specs.AssetKind,
    limit: Limit = 25,
    cursor: Cursor | None = None,
) -> dict:
    """Find pages, images, pixels, audiences or existing creatives available to the selected Meta account. Follow next_cursor. Use image hashes for paused ad creation or creative edits."""
    return call(editor.list_assets, account_id, asset_type, limit, cursor)


@meta_ads_mcp.tool(annotations=READ)
def get_ad_creative(account_id: MetaId, ad_id: MetaId) -> dict:
    """Inspect one Meta ad's current creative, including copy, carousel cards, image hashes and variant positions, before proposing an edit."""
    return call(editor.ad_material, account_id, ad_id)


@meta_ads_mcp.tool(annotations=READ)
def check_website_pixels(
    account_id: MetaId,
    ad_ids: Annotated[list[MetaId], Field(min_length=1, max_length=10)],
    expected_pixel_id: MetaId,
) -> dict:
    """Check up to ten exact Meta ad IDs for a website pixel in ad-level tracking_specs. Match means the expected ID is explicitly listed. not_listed and different_pixel describe the returned specs only. unavailable means Meta did not expose a complete answer. Does not verify event delivery or ad-set optimization."""
    return call(reporting.check_website_pixels, account_id, ad_ids, expected_pixel_id)


@meta_ads_mcp.tool(annotations=READ)
def get_ad_set_targeting(account_id: MetaId, ad_set_id: MetaId) -> dict:
    """Read the selected Meta ad set's audience and configured placements before preparing a targeted edit."""
    return call(editor.ad_targeting, account_id, ad_set_id)


@meta_ads_mcp.tool(annotations=PREVIEW)
def preview_duplicate(
    account_id: MetaId,
    level: reporting.Level,
    entity_id: MetaId,
    name: Annotated[str, Field(min_length=1, max_length=100)],
    parent_id: MetaId | None = None,
    start_time: AwareDatetime | None = None,
    end_time: AwareDatetime | None = None,
) -> dict:
    """Preview a single PAUSED copy in the same account, without children. Copies supported settings only. Optional destination campaign for an ad set or ad set for an ad. Specify fresh dates for expired schedules. Review budget, targeting and tracking before sharing the approval link. Never activate automatically."""
    from ads_mcp.meta_duplicate import preview
    return call(preview, account_id, level, entity_id, name, parent_id, start_time, end_time)


@meta_ads_mcp.tool(annotations=PREVIEW)
def preview_create_campaign(
    account_id: MetaId, campaign: specs.Campaign
) -> dict:
    """Preview a new paused Meta auction campaign. Confirm the user's objective and Special Ad Category selection, including an explicit empty list when appropriate. An optional daily budget is at campaign level. Share the Viks approval link before any creation."""
    return call(editor.preview_create, account_id, "campaign", campaign)


@meta_ads_mcp.tool(annotations=PREVIEW)
def preview_create_ad_set(account_id: MetaId, ad_set: specs.AdSet) -> dict:
    """Preview a paused Meta ad set in an existing campaign, with explicit budget ownership, market, optimization and placements. For website conversions provide pixel and event. Use search_cities for city keys. Explicitly confirm targeting_automation.advantage_audience and targeting_relaxation_types.custom_audience when relevant. Explain possible broadening. Share the Viks approval link."""
    return call(editor.preview_create, account_id, "adset", ad_set)


@meta_ads_mcp.tool(annotations=PREVIEW)
def preview_create_ad(account_id: MetaId, ad: specs.Ad) -> dict:
    """Preview a new paused Meta ad in an existing ad set. Supply website_pixel_id to set and verify explicit ad-level website tracking. For a 1:1 feed and separate 9:16 Reels and Stories images, use image_hash and portrait_image_hash. For video use video.video_id, video.upload_plan_id and an account-owned video.thumbnail_image_hash after Drive upload reports ready. A carousel or account-owned creative ID is also supported. For several ads in the same campaign, collect the pending plan IDs and use meta_ads_preview_ad_approval_batch to share one review link. For a single ad, share its Viks approval link."""
    return call(editor.preview_create, account_id, "ad", ad)


@meta_ads_mcp.tool(annotations=PREVIEW)
def preview_ad_approval_batch(
    plan_ids: Annotated[list[PlanId], Field(min_length=2, max_length=batches.MAX_ADS)],
) -> dict:
    """Combine 2–25 pending Viks ad plans in one account and campaign into one browser approval link. Use only one action per batch: create paused ads, activate existing paused ads OR pause existing active ads. First preview each ad. Share only the batch approval_url. The user can approve a subset or all pending ads. Original expiry and checks still apply. Activation can start spend and always needs separate approval."""
    return call(batches.create, plan_ids)


@meta_ads_mcp.tool(annotations=WRITE)
def execute_ad_approval_batch(
    batch_id: PlanId, limit: Annotated[int, Field(ge=1, le=10)] = 5
) -> dict:
    """Execute approved Meta ad plans sequentially: create paused ads, activate existing ads or pause existing ads. Skip unapproved plans. Check item statuses. Stop on execution_issue, rate limit, unknown or executing results and investigate before continuing. Never replay uncertain changes. If successful, call again for remaining approved plans. Creating ads never activates them."""
    return call(batches.execute, batch_id, limit)


@meta_ads_mcp.tool(annotations=PREVIEW)
def preview_add_website_pixel(
    account_id: MetaId, ad_id: MetaId, pixel_id: MetaId
) -> dict:
    """Preview adding a website pixel to the same Meta ad while preserving its existing tracking rules. Meta must accept validate_only before a separate Viks approval link is issued for each ad. No ad status, budget, or creative is included in the edit. Use check_website_pixels to read back configuration."""
    return call(editor.preview_add_website_pixel, account_id, ad_id, pixel_id)


@meta_ads_mcp.tool(annotations=PREVIEW)
def preview_edit_ad_set_targeting(
    account_id: MetaId,
    ad_set_id: MetaId,
    audience: specs.Targeting | None = None,
    placements: specs.Placements | None = None,
    disclosure: specs.Disclosure | None = None,
) -> dict:
    """Preview changes to the chosen Meta ad set's audience and/or placements. Read current targeting first. Explain possible Advantage+ and custom audience expansion. For city-only targeting explicitly clear country inclusions and check all other geo areas. Preserve unrelated settings, then show the exact changes and Viks approval link."""
    return call(
        editor.preview_targeting,
        account_id,
        ad_set_id,
        audience,
        placements,
        disclosure,
    )


@meta_ads_mcp.tool(annotations=PREVIEW)
def preview_edit_ad_creative(
    account_id: MetaId, ad_id: MetaId, edits: specs.CreativeEdit
) -> dict:
    """Preview edits to copy or images of the same Meta ad. For carousel cards and asset-feed variants, use one-based positions from get_ad_creative. Approval covers creating replacement creative and attaching it to this ad at its current status."""
    return call(editor.preview_creative, account_id, ad_id, edits)


@meta_ads_mcp.tool(annotations=READ)
def inspect_reels_carousel(account_id: MetaId, ad_id: MetaId) -> dict:
    """Read card numbers and image hashes for the ad's dedicated Instagram Reels carousel variant. Requires a separate default carousel."""
    return call(meta_reels.inspect, account_id, ad_id)


@meta_ads_mcp.tool(annotations=READ)
def validate_reels_carousel_images(
    account_id: MetaId, ad_id: MetaId, replacements: ReelsImages
) -> dict:
    """Check original 9:16 ratios and send a Meta validate_only request for replacements on the existing Instagram Reels carousel. No changes are made. A passed check is creative spec validation, not a rendering or delivery test."""
    return call(meta_reels.validate, account_id, ad_id, replacements)


@meta_ads_mcp.tool(annotations=PREVIEW)
def preview_edit_reels_carousel(
    account_id: MetaId, ad_id: MetaId, replacements: ReelsImages
) -> dict:
    """Validate dedicated Instagram Reels carousel image replacements and prepare a Viks approval link. Keep fallback card images and other placement rules. Applying the plan replaces the creative on the same ad."""
    return call(meta_reels.preview, account_id, ad_id, replacements)


@meta_ads_mcp.tool(annotations=WRITE)
def execute_approved_plan(plan_id: PlanId) -> dict:
    """Apply one Meta Ads plan after its owner approves it in Viks. New campaigns, ad sets and ads are created paused. The plan is single-use. Report verified only after Meta read-back; reconcile unknown results instead of repeating them."""
    return call(workflow.execute, plan_id)


@meta_ads_mcp.tool(annotations=READ)
def plan_status(plan_id: PlanId) -> dict:
    """Read the status and stored verification of the signed-in member's Meta proposal."""
    return call(workflow.status, plan_id)


@meta_ads_mcp.tool(annotations=PREVIEW)
def reconcile_plan(
    plan_id: PlanId | None = None,
    created_object_id: MetaId | None = None,
    account_id: MetaId | None = None,
) -> dict:
    """Recheck an uncertain Meta change by plan_id, or find the locked plan by account_id and its saved created_object_id. Returns field-level expected and actual differences. Reads the existing Meta object and clears its lock only after a match. Does not create, edit or re-submit ads and does not approve any other plan."""
    return call(workflow.reconcile, plan_id, created_object_id, account_id=account_id)
