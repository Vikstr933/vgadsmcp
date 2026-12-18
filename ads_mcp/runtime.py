"""Viks deployment and MCP tool availability diagnostics."""

import os

from fastmcp.server.dependencies import get_access_token
from starlette.responses import JSONResponse

RELEASE = "2026.12.18.2"

WORKFLOWS = {
    "slack_workspace_read": (
        "slack_list_workspaces", "slack_search_messages", "slack_read_thread",
    ),
    "purchase_tracking_diagnostics": ("gtm_diagnose_purchase_tracking",),
    "meta_catalog_diagnostics": (
        "meta_ads_list_catalog_businesses",
        "meta_ads_list_product_catalogs",
        "meta_ads_inspect_ad_set_catalog",
        "meta_ads_list_catalog_resources",
        "meta_ads_list_catalog_feed_uploads",
        "meta_ads_diagnose_catalog_feed",
        "meta_ads_list_catalog_upload_errors",
        "meta_ads_check_catalog_access",
        "meta_ads_trace_catalog_ad",
        "meta_ads_find_catalog_product",
        "meta_ads_inspect_catalog_product",
        "meta_ads_list_catalog_error_samples",
    ),
    "meta_catalog_changes": (
        "meta_ads_preview_edit_catalog_product",
        "meta_ads_preview_create_catalog_ad",
        "meta_ads_execute_approved_plan",
    ),
    "gtm_version_publish": (
        "gtm_preview_publish_version",
        "gtm_publish_approved_version",
        "gtm_publish_version_status",
        "gtm_reconcile_publish_version",
    ),
    "gtm_version_review": (
        "gtm_list_versions", "gtm_compare_versions", "gtm_validate_tracking_draft",
    ),
    "gtm_published_audit": ("gtm_audit_published_container",),
    "gtm_data_layer_drafts": ("gtm_propose_data_layer_draft", "gtm_apply_tracking_draft"),
    "ga4_tracking_diagnostics": ("ga4_list_tracking_config", "ga4_run_event_funnel"),
    "meta_duplication": ("meta_ads_preview_duplicate",),
    "meta_geography": ("meta_ads_search_cities",),
    "meta_activity": ("meta_ads_list_activity",),
    "snapchat_media": ("snapchat_prepare_upload", "snapchat_upload_status", "snapchat_preview_create_web_creative"),
    "snapchat_activation": ("snapchat_preview_activation", "snapchat_execute_plan"),
    "snapchat_changes": ("snapchat_preview_change","snapchat_preview_create_campaign","snapchat_preview_create_ad_squad","snapchat_preview_create_ad","snapchat_execute_plan","snapchat_plan_status","snapchat_reconcile_plan"),
    "snapchat_reporting": ("snapchat_list_accounts", "snapchat_list_campaigns", "snapchat_compare_delivery", "snapchat_insights"),
    "google_search_keywords": ("writes_preview_add_keywords",),
    "meta_reels_carousel": (
        "meta_ads_inspect_reels_carousel",
        "meta_ads_validate_reels_carousel_images",
    ),
    "meta_paused_creation": (
        "meta_ads_preview_create_campaign",
        "meta_ads_preview_create_ad_set",
        "meta_ads_preview_create_ad",
    ),
    "meta_ad_batch_approval": (
        "meta_ads_preview_ad_approval_batch",
        "meta_ads_execute_ad_approval_batch",
    ),
    "meta_drive_media": (
        "meta_images_preview_drive_upload",
        "meta_images_drive_upload_status",
    ),
    "meta_delivery": (
        "meta_ads_diagnose_delivery",
        "meta_ads_search_interests",
        "meta_ads_estimate_reach",
    ),
    "meta_activation": ("meta_ads_preview_activation",),
    "meta_pixel_tracking": (
        "meta_ads_check_website_pixels",
        "meta_ads_preview_add_website_pixel",
    ),
}


async def version_page(_request):
    return JSONResponse(
        {"release": RELEASE}, headers={"Cache-Control": "no-store"}
    )


async def tool_catalog(server):
    # Local stdio has no user. OAuth sessions use exactly the same filtering
    # as tools/list, including the member's rollout role.
    tools = await server.list_tools(run_middleware=get_access_token() is not None)
    names = {tool.name for tool in tools}
    return {
        "release": RELEASE,
        "revision": os.getenv("K_REVISION") or None,
        "tool_count": len(names),
        "workflows": {
            key: {
                "available": [name for name in expected if name in names],
                "missing": [name for name in expected if name not in names],
            }
            for key, expected in WORKFLOWS.items()
        },
        "account_access_checked": False,
        "connection_check_tool": "status_check_connections",
    }
