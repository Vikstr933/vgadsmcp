# Copyright 2026 Google LLC.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Module declaring the singleton MCP instance.

The singleton allows other modules to register their tools with the same MCP
server using `@mcp.tool` annotations, thereby 'coordinating' the bootstrapping
of the server.
"""

import os
from typing import Any
from fastmcp import FastMCP
from fastmcp.server.auth.providers.google import GoogleProvider
from mcp import types as mcp_types
from mcp.server.subscriptions import InMemorySubscriptionBus, ListenHandler
from ads_mcp.auth_storage import create_client_storage

_CLIENT_ID = os.environ.get("GOOGLE_ADS_MCP_OAUTH_CLIENT_ID")
_CLIENT_SECRET = os.environ.get("GOOGLE_ADS_MCP_OAUTH_CLIENT_SECRET")
_BASE_URL = os.environ.get("GOOGLE_ADS_MCP_BASE_URL", "http://localhost:8080")
_JWT_SIGNING_KEY = os.environ.get("GOOGLE_ADS_MCP_JWT_SIGNING_KEY")

DRIVE_INSTRUCTIONS = (
    "For images from Google Drive in Claude, prefer the user's existing Google Drive connector. "
    "If it provides the actual image or a file download, use Claude's native file tools to present "
    "a preview of those exact pixels in the conversation. If it only returns links or extracted "
    "text, explain that and invite the user to attach the image. Do not change sharing settings. "
    "Use Viks drive_* tools only when the user specifically wants the separate Viks Drive connection. "
    "For Meta Ads, use meta_images_list_accounts to confirm the account. If the member needs to connect Meta, direct them to Min översikt at https://app.viksannonsverktyg.se/mitt-konto. "
    "For a Meta image upload, use meta_images_prepare_upload to show a file-selection and approval card in the current chat. "
    "After approval read meta_images_upload_status for confirmed image hashes. Share the fallback link only if the card is unavailable."
)

SERVER_INSTRUCTIONS = DRIVE_INSTRUCTIONS + (
    " Follow connection_state and next_steps. Check pending_change before Meta edits. Reconcile uncertain results without repeating writes. For Drive discovery use the separate Google Drive connector when available. When a feature is missing in Claude, start with status_tool_catalog to compare the live deployment and available tools, then use status_check_connections for the exact account when needed. A readable account or visible role is not a successful write test. "
    "For Snapchat use snapchat_list_objects and preview one change at a time. Show the account, object, before/after, currency and approval link. Execute only after owner approval. For unknown status use snapchat_reconcile_plan and never retry the write. GTM read and draft consent are requested together. Reconnect GTM if the draft grant is missing. "
    " For Meta reporting, use meta_images_list_accounts to select the exact account, then meta_ads_list_campaigns, meta_ads_list_ad_sets, meta_ads_list_ads or meta_ads_insights. "
    "For media in a customer folder linked to Viks, use the Viks Drive tools and meta_images_preview_drive_upload. Share the owner-only approval link and read meta_images_drive_upload_status after approval. Use the approved account's image hashes and only ready video IDs with their upload plan IDs. "
    "Use meta_ads_diagnose_delivery for blocked or absent Meta delivery, meta_ads_search_interests for targeting IDs and meta_ads_estimate_reach for eligible estimates. Label unavailable or unknown signals. "
    "Use meta_ads_check_website_pixels with exact ad IDs and the expected pixel ID to verify the website pixel listed in ad-level tracking_specs. Discover IDs with meta_ads_list_ads if needed. Report unavailable separately from returned specs that do not list the pixel. Pixel configuration is separate from events and ad-set optimization. "
    "For an approved pixel change to an existing Meta ad, use meta_ads_preview_add_website_pixel and show the separate Viks approval link for each ad. For a new paused website ad use website_pixel_id on meta_ads_preview_create_ad if the pixel is known. Report Meta validation rejections and never recreate or activate as an automatic fallback. "
    "For Meta budget changes or pauses, show the exact before/after values and Viks approval link from meta_ads_preview_budget or meta_ads_preview_pause. Execute only after the owner approves in Viks. "
    "For several existing ads in one campaign, collect separate previews for a single action (pause OR activation) into meta_ads_preview_ad_approval_batch. Share one review link and use meta_ads_execute_ad_approval_batch only after approval. Keep creation separate. Stop on rate limits, wait as instructed, never replay uncertain writes. "
    "For one paused copy use meta_ads_preview_duplicate. Child entities require separate proposals. Resolve city IDs with meta_ads_search_cities. Explain possible audience expansion before approval. "
    "For Snapchat traffic start with a paused campaign and squad. Use snapchat_prepare_upload to let the user select and approve a media upload. Read snapchat_upload_status and use a READY media ID in snapchat_preview_create_web_creative with the confirmed Public Profile. Prepare a paused ad with the verified creative. "
    "Snapchat activation is separate. Use snapchat_preview_activation, show the budget, affected ads and parent status, and wait for owner approval in Viks. Check configured status and delivery separately. "
    "For Meta campaign creation, preview and approve the paused campaign, then the paused ad set using its verified campaign ID, then the paused ad using its verified ad set ID. "
    "Use meta_ads_list_assets for account assets, and read the current ad creative or ad set targeting before using its preview edit tool. Show the Viks approval link for each change. "
    "Meta activation is a separate preview and owner approval. Show the budget and affected ads from meta_ads_preview_activation, then distinguish verified configured status from any delivery observed. "
    "For dedicated Instagram Reels carousels use meta_ads_inspect_reels_carousel and meta_ads_validate_reels_carousel_images before an approved replacement. "
    "Use meta_ads_reconcile_plan to read back the existing object after an uncertain result. If the plan ID is missing, use the exact account ID and saved created object ID. Report verification_differences by field and keep independent approvals for other plans. Never replay an uncertain write. "
    " For changes to existing Google Ads Search campaigns, consult writes_policy_status for the preview tool names. "
    "To replace text in an existing Performance Max asset group, including one using a product feed, use writes_preview_pmax_text_replacements. "
    "To create a new paused Performance Max Shopping campaign with a Merchant Center feed, use writes_preview_create_retail_pmax_campaign. Confirm the exact linked Merchant account, feed label, market and product selection before preview. Never substitute a standard Performance Max campaign for retail. "
    " For organic Search Console data, start with gsc_list_properties and use the exact returned siteUrl. Keep organic clicks separate from Google Ads clicks and GA4 sessions. "
    " For Merchant Center, start with merchant_list_accounts and merchant_product_issue_summary. Use merchant_preview_product_repairs or merchant_preview_feed_refresh for changes. Verify processed status with merchant_plan_status. "
    "Use writes_preview_search_bidding to switch strategy and set base max CPC in one preview, including from Maximize Conversions. "
    "Use writes_preview_keyword_match for match types, writes_preview_shared_negatives for shared negative lists, "
    "and writes_preview_add_keywords to add positive keywords to an existing Search ad group. "
    "Use writes_preview_search_partners for the Search Partners setting. Only report Google validation after a successful preview."
)

if _CLIENT_ID and _CLIENT_SECRET:
    client_storage = create_client_storage()
    provider_kwargs: dict[str, Any] = {
        "client_id": _CLIENT_ID,
        "client_secret": _CLIENT_SECRET,
        "base_url": _BASE_URL,
        "required_scopes": [
            "openid",
            "https://www.googleapis.com/auth/userinfo.email",
            "https://www.googleapis.com/auth/userinfo.profile",
        ],
    }
    if _JWT_SIGNING_KEY:
        provider_kwargs["jwt_signing_key"] = _JWT_SIGNING_KEY
    if client_storage is not None:
        provider_kwargs["client_storage"] = client_storage

    auth = GoogleProvider(**provider_kwargs)
    from ads_mcp.membership import MemberGate

    mcp = FastMCP(
        "Google Ads Server", auth=auth, instructions=SERVER_INSTRUCTIONS
    )
    mcp.add_middleware(MemberGate())
else:
    mcp = FastMCP("Google Ads Server", instructions=SERVER_INSTRUCTIONS)


def ensure_subscriptions_listen(server: FastMCP) -> bool:
    """Register the MCP 2026 subscription stream when FastMCP omits it.

    FastMCP 4 (including 4.0.3) builds its low-level ``Server`` without the SDK's
    ``on_subscriptions_listen`` handler. Some modern clients open that stream
    while loading tools; without it, the SDK returns HTTP 404 / method not
    found, which mcp-go reports misleadingly as a missing session.

    The guard preserves a native FastMCP implementation once one is shipped.

    Returns:
        True when the compatibility handler was installed, otherwise False.
    """
    low_level_server = server._mcp_server
    if "subscriptions/listen" in low_level_server._request_handlers:
        return False

    subscription_bus = InMemorySubscriptionBus()
    low_level_server.add_request_handler(
        "subscriptions/listen",
        mcp_types.SubscriptionsListenRequestParams,
        ListenHandler(subscription_bus),
    )
    return True


ensure_subscriptions_listen(mcp)


def initialize_and_mount_tools(parent_mcp: FastMCP) -> dict[str, str]:
    """Loads the tools configuration and dynamically mounts the tools sub-servers."""
    from ads_mcp.config import ToolsConfig
    import importlib
    import pkgutil
    import ads_mcp.tools as tools_pkg

    # Map of category name -> FastMCP sub-server
    sub_servers = {}

    # Discover and dynamically load all tool modules
    for _, module_name, _ in pkgutil.iter_modules(tools_pkg.__path__):
        full_module_name = f"ads_mcp.tools.{module_name}"
        module = importlib.import_module(full_module_name)

        # Find any FastMCP instances defined in the module
        for attr_name in dir(module):
            attr_val = getattr(module, attr_name)
            if isinstance(attr_val, FastMCP):
                category = attr_val.name
                sub_servers[category] = attr_val

    config = ToolsConfig.load()

    mounted_tools = {}
    for category, sub_mcp in sub_servers.items():
        if not config.is_namespace_enabled(category):
            continue

        # Filter disabled tools inside the sub-server before mounting
        tool_names = []
        for key, val in sub_mcp.local_provider._components.items():
            if key.startswith("tool:"):
                tool_names.append(val.name)

        namespace_prefix = config.get_namespace_prefix(category)
        for name in tool_names:
            if not config.is_tool_enabled(category, name):
                sub_mcp.local_provider.remove_tool(name)
                continue
            public_name = (
                f"{namespace_prefix}_{name}" if namespace_prefix else name
            )
            mounted_tools[public_name] = category

        # Mount the sub-server
        parent_mcp.mount(sub_mcp, namespace=namespace_prefix or None)

    return mounted_tools


mounted_tools = initialize_and_mount_tools(mcp)
if _CLIENT_ID and _CLIENT_SECRET:
    from ads_mcp.activity import ActivityCounts
    from ads_mcp.admin_state import AdminControl

    mcp.add_middleware(ActivityCounts(mounted_tools))
    mcp.add_middleware(AdminControl(mounted_tools))
