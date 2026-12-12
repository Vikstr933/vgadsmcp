"""Narrow typed write tools; neither raw mutations nor approval are tools."""

import re
from typing import Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from google.ads.googleads.errors import GoogleAdsException
from mcp.types import ToolAnnotations

from ads_mcp.write_policy import Change, WriteBlocked, WritePolicy, principal
from ads_mcp.write_workflow import WriteWorkflow
from ads_mcp.conversion_writes import ConversionSettings
from ads_mcp.search_edits_schema import AddKeywordsEdit, BiddingEdit, NegativeListEdit, KeywordMatchEdit, SearchPartnersEdit
from ads_mcp.search_campaign_schema import SearchCampaign
from ads_mcp.pmax_campaign_schema import PMaxCampaign, RetailPMaxCampaign
from ads_mcp.pmax_text_schema import PMaxTextEdit

writes_mcp = FastMCP("writes")
PREVIEW = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=False
)
APPLY = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True)


def preview(change):
    try:
        owner = principal()
        return WriteWorkflow().preview(change, owner)
    except WriteBlocked as error:
        raise ToolError(str(error)) from None
    except GoogleAdsException as error:
        from ads_mcp.utils import google_ads_error_codes

        raise ToolError(
            f"Google Ads rejected the preview ({google_ads_error_codes(error)}). "
            "No live write was sent."
        ) from None
    except Exception:
        raise ToolError(
            "Preview failed. No live write was sent. Check account access, policy, request values and service configuration."
        ) from None


@writes_mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def policy_status() -> dict:
    """Show write mode and setup readiness. No credentials or account data returned."""
    policy = WritePolicy.load()
    return {
        "mode": policy.mode,
        "account_policies_configured": bool(policy.accounts or policy.managers),
        "manager_policies_configured": bool(policy.managers),
        "mcc_usage": "Use the selected client as customer_id and your configured MCC as login_customer_id. Membership and currency are checked live.",
        "persistent_store_configured": bool(policy.project),
        "approval_secret_configured": len(policy.approval_secret) >= 32,
        "creation_status": "PAUSED",
        "conversion_tools_version": "1",
        "search_campaign_builder_version": "7",
        "existing_search_campaign_previews": {
            "strategy_and_base_bids_or_mobile_adjustment": "writes_preview_search_bidding",
            "change_keyword_match_type_or_keep_existing_variant": "writes_preview_keyword_match",
            "add_positive_keywords_to_existing_ad_group": "writes_preview_add_keywords",
            "create_or_attach_shared_negative_keyword_list": "writes_preview_shared_negatives",
            "include_or_exclude_google_search_partners": "writes_preview_search_partners",
            "individual_bid_when_already_on_manual_cpc": "writes_preview_cpc_bid",
        },
        "pmax_campaign_builder_version": "5",
        "retail_pmax_campaign_preview": "writes_preview_create_retail_pmax_campaign",
        "existing_pmax_text_preview": "writes_preview_pmax_text_replacements",
        "campaign_radius_targeting": "New complete Search and standard PMax campaigns accept radius_targets in kilometers around confirmed map pins.",
        "conversion_creation": "Native WEBPAGE, ENABLED and secondary; no tags installed. Separate primary/secondary approval. Shared MCC-owned conversions and GA4 imports excluded.",
        "approval": "Personal Google-session browser approval; never an MCP approval argument.",
    }


@writes_mcp.tool(annotations=PREVIEW)
def preview_pause(
    customer_id: str, campaign_id: str, login_customer_id: str | None = None
) -> dict:
    """Dry-run a campaign pause. No Google Ads changes. In approval mode return an owner review URL. Never approve on behalf of the owner."""
    return preview(
        Change(
            action="pause",
            customer_id=customer_id,
            campaign_id=campaign_id,
            login_customer_id=login_customer_id,
        )
    )


@writes_mcp.tool(annotations=PREVIEW)
def preview_cpc_bid(
    customer_id: str, campaign_id: str, ad_group_id: str, cpc_bid_micros: int,
    criterion_id: str | None = None, login_customer_id: str | None = None,
) -> dict:
    """Preview one group or keyword bid on Search already using manual CPC. For a strategy switch or campaign-wide base bids use writes_preview_search_bidding. Supply criterion_id for a keyword override. One currency unit is one million micros."""
    return preview(Change(action="set_cpc_bid", customer_id=customer_id, campaign_id=campaign_id,
        ad_group_id=ad_group_id, criterion_id=criterion_id, cpc_bid_micros=cpc_bid_micros, login_customer_id=login_customer_id))


@writes_mcp.tool(annotations=PREVIEW)
def preview_shared_negatives(customer_id: str, edit: NegativeListEdit, login_customer_id: str | None = None) -> dict:
    """Preview a shared negative keyword list for selected Search campaigns. Supply match types for new terms. For link-only use the existing shared_set_id and list_name and omit keywords. Read current links and terms for review."""
    return preview(Change(action="edit_search", customer_id=customer_id, login_customer_id=login_customer_id, search_edit=edit))


@writes_mcp.tool(annotations=PREVIEW)
def preview_keyword_match(customer_id: str, edit: KeywordMatchEdit, login_customer_id: str | None = None) -> dict:
    """Preview changing a positive keyword's match type. If the destination already exists in the same group, inspect it and supply keep_existing_criterion_id to keep that enabled keyword and pause the original. Otherwise clone the source with the new match type and pause the original."""
    return preview(Change(action="edit_search", customer_id=customer_id, login_customer_id=login_customer_id, search_edit=edit))


@writes_mcp.tool(annotations=PREVIEW)
def preview_add_keywords(customer_id: str, edit: AddKeywordsEdit, login_customer_id: str | None = None) -> dict:
    """Validate adding positive keywords to one existing standard Search ad group. Use exact campaign and ad group IDs, bare text, explicit match type and ENABLED or PAUSED. Terms already present with the same match type are retained. New keywords use the group's existing ads and bidding settings. Share the Viks approval link before applying."""
    return preview(Change(action="edit_search", customer_id=customer_id, login_customer_id=login_customer_id, search_edit=edit))


@writes_mcp.tool(annotations=PREVIEW)
def preview_search_bidding(customer_id: str, edit: BiddingEdit, login_customer_id: str | None = None) -> dict:
    """Preview a standard Search strategy and/or campaign-level mobile bid reduction together. MAXIMIZE_CLICKS sets the strategy CPC ceiling. MANUAL_CPC sets every non-removed ad group's base max CPC and lowers higher individual keyword bids. Mobile adjustment is in percent (e.g. -30); -100 excludes devices. Review ad group overrides. Obtain exact owner-selected amounts and strategy. One currency unit is one million micros."""
    return preview(Change(action="edit_search", customer_id=customer_id, login_customer_id=login_customer_id, search_edit=edit))


@writes_mcp.tool(annotations=PREVIEW)
def preview_search_partners(customer_id: str, edit: SearchPartnersEdit, login_customer_id: str | None = None) -> dict:
    """Preview turning Google Search Partners on or off for one existing Search campaign. Only changes the Search Partners network setting."""
    return preview(Change(action="edit_search", customer_id=customer_id, login_customer_id=login_customer_id, search_edit=edit))


@writes_mcp.tool(annotations=PREVIEW)
def preview_budget(
    customer_id: str,
    campaign_id: str,
    amount_micros: int,
    login_customer_id: str | None = None,
) -> dict:
    """Dry-run a dedicated daily budget change. 1 currency unit = 1,000,000 micros. Rejects shared budgets and amounts above the owner's configured ceiling. No Google Ads changes."""
    return preview(
        Change(
            action="set_budget",
            customer_id=customer_id,
            campaign_id=campaign_id,
            amount_micros=amount_micros,
            login_customer_id=login_customer_id,
        )
    )


@writes_mcp.tool(annotations=PREVIEW)
def preview_create_paused_search(
    customer_id: str,
    name: str,
    amount_micros: int,
    eu_political_advertising: Literal["contains", "does_not_contain"],
    login_customer_id: str | None = None,
) -> dict:
    """Dry-run an empty PAUSED Search campaign with a dedicated daily budget and manual CPC. No ads, keywords or targeting are created. Obtain the EU political-ad declaration from the owner. No Google Ads changes; there is no enabled creation option."""
    return preview(
        Change(
            action="create_paused_search",
            customer_id=customer_id,
            name=name,
            amount_micros=amount_micros,
            eu_political_advertising=eu_political_advertising,
            login_customer_id=login_customer_id,
        )
    )


@writes_mcp.tool(annotations=PREVIEW)
def preview_create_search_campaign(
    customer_id: str,
    campaign: SearchCampaign,
    eu_political_advertising: Literal["contains", "does_not_contain"],
    login_customer_id: str | None = None,
) -> dict:
    """Preview a COMPLETE PAUSED Search campaign: budget, dates, locations/languages, ad groups, EXACT/PHRASE keywords and negatives, responsive search ads, sitelinks/callouts and explicit client-owned conversion action IDs. For a radius, set radius_targets with label, confirmed latitude/longitude and one exact radius_km (minimum 1). Ask for a map pin if the center is ambiguous. Leave geo_target_ids empty for radius-only targeting; other included areas expand reach. Use this instead of preview_create_paused_search for full builds. Use keyword_planning tools first when search-volume research or forecasts are needed; never invent those metrics. Supply exactly one of daily_budget_micros or total_budget_micros. Total budget is a hard campaign-period cap, requires 3 to 90 days, and does not cap each individual day. 1 currency unit = 1,000,000 micros. Requires real URLs, confirmed year/dates, budget, bidding, targeting and EU political-ad declaration; never invent missing facts. Google Search only, presence targeting, AI Max/text customization/URL expansion off. Children are enabled UNDER a paused campaign; no delivery until separate activation. Account-wide automatic assets/recommendations need manual review. Preview does not mutate Google Ads. After human browser approval, execute_approved_plan creates the package, configures campaign-only conversion goals in a second stage, and reads back. Selected custom-goal conversions count for bidding even if secondary. Shared MCC-owned conversions unsupported. On an uncertain result inspect plan_status; never retry creation."""
    return preview(
        Change(
            action="create_search_campaign",
            customer_id=customer_id,
            login_customer_id=login_customer_id,
            search_campaign=campaign,
            eu_political_advertising=eu_political_advertising,
        )
    )


@writes_mcp.tool(annotations=PREVIEW)
def preview_activation(
    customer_id: str, campaign_id: str, login_customer_id: str | None = None
) -> dict:
    """Dry-run SEPARATE activation of a paused campaign. Requires allow_activation in server account policy and a NEW owner browser approval. Can start spending. Ask the owner to review ads, targeting, bids and policy eligibility in Google Ads."""
    return preview(
        Change(
            action="activate",
            customer_id=customer_id,
            campaign_id=campaign_id,
            login_customer_id=login_customer_id,
        )
    )


def validated_plan_id(plan_id):
    if not re.fullmatch(r"[a-f0-9]{32}", plan_id):
        raise ToolError("Invalid plan ID.")
    return plan_id


@writes_mcp.tool(annotations=PREVIEW)
def preview_pmax_text_replacements(
    customer_id: str, edit: PMaxTextEdit, login_customer_id: str | None = None
) -> dict:
    """Replace selected advertiser headlines, long headlines or descriptions in one existing PMax asset group, including retail groups with a Merchant Center feed and linked custom text. Find the exact group and current asset IDs via search_search on asset_group and asset_group_asset (asset.id, asset.text_asset.text, asset_group_asset.field_type, source and status). Supply the approved new text per existing asset ID and field type. Validates in Google and returns an owner approval link. Keeps campaign status, budget, media and product feed. Do not create a replacement campaign."""
    return preview(
        Change(action="edit_pmax_text", customer_id=customer_id,
               login_customer_id=login_customer_id, pmax_text_edit=edit)
    )


@writes_mcp.tool(annotations=PREVIEW)
def preview_create_pmax_campaign(
    customer_id: str,
    campaign: PMaxCampaign,
    eu_political_advertising: Literal["contains", "does_not_contain"],
    login_customer_id: str | None = None,
) -> dict:
    """Validate a complete PAUSED standard Performance Max campaign for purchases, registrations or leads. For a Merchant Center feed use writes_preview_create_retail_pmax_campaign. For a radius, set radius_targets with a label, confirmed latitude/longitude and one exact radius_km (minimum 1). Leave geo_target_ids empty for radius-only targeting. Select client-owned conversion actions and existing Ads asset IDs for images, logo and any YouTube videos. Supply approved text, URL, dates, targeting and one budget (1 currency unit = 1,000,000 micros). Ask the owner if no video assets exist before selecting possible Google-generated video. After independent browser approval, execute_approved_plan creates paused and verifies the campaign. For an uncertain write with saved IDs, use reconcile_pmax_plan."""
    return pmax_preview(customer_id, campaign, eu_political_advertising, login_customer_id)


@writes_mcp.tool(annotations=PREVIEW)
def preview_create_retail_pmax_campaign(
    customer_id: str,
    campaign: RetailPMaxCampaign,
    eu_political_advertising: Literal["contains", "does_not_contain"],
    login_customer_id: str | None = None,
) -> dict:
    """Preview a paused Performance Max Shopping campaign using a linked Merchant Center product feed. Provide merchant_feed with the exact merchant_id, feed_label, target_country and a confirmed product_selection: all_feed_products, or custom_label with an existing Merchant label index and value. Check Merchant sources and country-specific Shopping approval first. Confirm which products to include if multiple sources share the feed label. Set real geo target IDs in the selected country, approved local-language assets, a client-owned purchase conversion, budget and dates. Uses Google validate_only, then returns an independent browser approval link. Execute only after the owner approves. Creation, including the product group, is paused; activation requires separate approval. Use writes_reconcile_pmax_plan for uncertain writes."""
    return pmax_preview(customer_id, campaign, eu_political_advertising, login_customer_id)


def pmax_preview(customer_id, campaign, eu_political_advertising, login_customer_id):
    return preview(
        Change(
            action="create_pmax_campaign",
            customer_id=customer_id,
            login_customer_id=login_customer_id,
            eu_political_advertising=eu_political_advertising,
            pmax_campaign=campaign,
        )
    )


@writes_mcp.tool(annotations=PREVIEW)
def preview_create_conversion(
    customer_id: str,
    settings: ConversionSettings,
    login_customer_id: str | None = None,
) -> dict:
    """Validate creating a native WEBPAGE conversion in the selected client account. Requires name/category/counting_type. Creates SECONDARY, with ENABLED status (conversions have no pause state), only after separate human browser approval. Does not deploy tags or import GA4 events. Shared MCC-owned conversions are blocked. No Google Ads changes during preview."""
    return preview(
        Change(
            action="create_conversion",
            customer_id=customer_id,
            login_customer_id=login_customer_id,
            conversion_settings=settings,
        )
    )


@writes_mcp.tool(annotations=PREVIEW)
def preview_update_conversion(
    customer_id: str,
    conversion_action_id: str,
    settings: ConversionSettings,
    login_customer_id: str | None = None,
) -> dict:
    """Validate changing explicit settings on an enabled native WEBPAGE conversion owned by the selected client. Only non-null settings change; no deletion, type/status/primary changes, GA4 imports or shared MCC conversions. Reporting and bidding may be affected, including for custom goals. Return an exact before/after and independent human approval URL."""
    return preview(
        Change(
            action="update_conversion",
            customer_id=customer_id,
            login_customer_id=login_customer_id,
            conversion_action_id=conversion_action_id,
            conversion_settings=settings,
        )
    )


@writes_mcp.tool(annotations=PREVIEW)
def preview_conversion_primary(
    customer_id: str,
    conversion_action_id: str,
    primary_for_goal: bool,
    login_customer_id: str | None = None,
) -> dict:
    """Validate a SEPARATE primary/secondary change for a native WEBPAGE conversion. Can affect reporting and Smart Bidding immediately across the client account; review goals first. Secondary actions can still be used by custom goals. No other setting changes. Requires a NEW human browser approval before execute_approved_plan."""
    return preview(
        Change(
            action="set_conversion_primary",
            customer_id=customer_id,
            login_customer_id=login_customer_id,
            conversion_action_id=conversion_action_id,
            primary_for_goal=primary_for_goal,
        )
    )


@writes_mcp.tool(annotations=APPLY)
def execute_approved_plan(plan_id: str) -> dict:
    """Apply only a plan independently approved by the human on the owner-only browser page. Dry-run mode blocks execution. Validates again, rejects stale plans, applies once and reads back. No approval or arbitrary operation parameters exist. Never retry an uncertain write."""
    try:
        return WriteWorkflow().execute(validated_plan_id(plan_id), principal())
    except WriteBlocked as error:
        raise ToolError(str(error)) from None
    except Exception:
        raise ToolError(
            "Execution could not be confirmed. Inspect plan status and Google Ads; do not retry automatically."
        ) from None


@writes_mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def plan_status(plan_id: str) -> dict:
    """Read only this OAuth user's proposal and execution result. Does not approve or execute anything."""
    try:
        return WriteWorkflow().get_plan(validated_plan_id(plan_id), principal())
    except WriteBlocked as error:
        raise ToolError(str(error)) from None
    except Exception:
        raise ToolError(
            "Plan could not be read. Check persistent storage configuration."
        ) from None


def reconcile_campaign(action, plan_id, customer_id):
    try:
        if (plan_id is None) == (customer_id is None):
            raise WriteBlocked("Supply exactly one of plan_id or customer_id.")
        try:
            account_id = Change.account_id(customer_id)
        except ValueError as error:
            raise WriteBlocked(str(error)) from None
        return WriteWorkflow().reconcile_campaign_plan(
            validated_plan_id(plan_id) if plan_id is not None else None,
            principal(),
            action,
            customer_id=account_id,
        )
    except WriteBlocked as error:
        raise ToolError(str(error)) from None
    except Exception:
        raise ToolError(
            "Read-back could not be confirmed. The account lock remains in place."
        ) from None


@writes_mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=True
    )
)
def reconcile_cpc_bid(plan_id: str | None = None, customer_id: str | None = None) -> dict:
    """Read back an unresolved manual CPC plan. Releases the lock only when the exact target has the approved explicit bid. Sends no bid update."""
    return reconcile_campaign("set_cpc_bid", plan_id, customer_id)


@writes_mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True))
def reconcile_search_plan(
    plan_id: str | None = None, customer_id: str | None = None
) -> dict:
    """Read back this OAuth user's unresolved Search creation without mutating Google Ads. Supply a full plan_id or the customer_id of the locked account. Releases the lock only after successful read-back."""
    return reconcile_campaign("create_search_campaign", plan_id, customer_id)


@writes_mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=True
    )
)
def reconcile_pmax_plan(
    plan_id: str | None = None, customer_id: str | None = None
) -> dict:
    """Read back this OAuth user's unresolved standard PMax creation without mutating Google Ads. Supply a full plan_id or the customer_id of the locked account. Releases the lock only after successful read-back."""
    return reconcile_campaign("create_pmax_campaign", plan_id, customer_id)


@writes_mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True))
def reconcile_pmax_text_edit(plan_id: str | None = None, customer_id: str | None = None) -> dict:
    """Read back an uncertain PMax text replacement. Release the account lock only after confirming the approved text links. Sends no Google Ads changes."""
    return reconcile_campaign("edit_pmax_text", plan_id, customer_id)


@writes_mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True))
def reconcile_search_edit(plan_id: str | None = None, customer_id: str | None = None) -> dict:
    """Read back an uncertain shared negative, keyword match, strategy or mobile edit; release the lock only if the approved state is confirmed. Never repeat the original mutation."""
    return reconcile_campaign("edit_search", plan_id, customer_id)
