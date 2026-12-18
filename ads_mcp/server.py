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

"""Entry point for the MCP server."""

import os

from starlette.middleware import Middleware
from ads_mcp.coordinator import mcp, mounted_tools
from ads_mcp.connections import DashboardCallback, register_dashboard
from ads_mcp.admin_portal import register_admin_portal
from ads_mcp.public_site import register_public_site_routes
from ads_mcp.write_approval import register_approval_routes
from ads_mcp.linkedin_auth import register_linkedin_routes
from ads_mcp.linkedin_approval import register_linkedin_approval_routes
from ads_mcp.gtm_approval import register_gtm_approval_routes
from ads_mcp.merchant_approval import register_merchant_approval_routes
from ads_mcp import slack_portal, snapchat_auth
from ads_mcp.tools.snapchat import register_card as register_snapchat_card
from ads_mcp import snapchat_approval, snapchat_upload_ui
from ads_mcp.meta_auth import register_meta_auth_routes
from ads_mcp.meta_approval import register_meta_approval_routes
from ads_mcp.meta_image_page import register_meta_image_routes
from ads_mcp.meta_image_card import register_meta_image_card
from ads_mcp.gtm_review_card import register_gtm_review_card

from ads_mcp.linkedin_upload import register_upload_route

register_dashboard(mcp)
register_admin_portal(mcp, mounted_tools)
register_approval_routes(mcp)
register_public_site_routes(mcp)

register_upload_route(mcp)
register_linkedin_routes(mcp)
register_linkedin_approval_routes(mcp)
register_gtm_approval_routes(mcp)
register_gtm_review_card(mcp)
register_merchant_approval_routes(mcp)
register_meta_auth_routes(mcp)
slack_portal.register(mcp)
snapchat_auth.register(mcp)
snapchat_approval.register(mcp)
snapchat_upload_ui.register(mcp)
register_snapchat_card(mcp)
register_meta_approval_routes(mcp)
register_meta_image_routes(mcp)
register_meta_image_card(mcp)

# The following imports are necessary to register the resources with the `mcp`
# object, even though they are not directly used in this file.
# Tools are loaded dynamically via reflection in coordinator.py.
# The `# noqa: F401` comment tells the linter to ignore the "unused import"
# warning.
from ads_mcp.resources import (
    discovery,
    metrics,
    release_notes,
    segments,
)  # noqa: F401


def run_server() -> None:
    _CLIENT_ID = os.environ.get("GOOGLE_ADS_MCP_OAUTH_CLIENT_ID")
    _CLIENT_SECRET = os.environ.get("GOOGLE_ADS_MCP_OAUTH_CLIENT_SECRET")
    port = int(os.environ.get("PORT", "8080"))

    if _CLIENT_ID and _CLIENT_SECRET:
        mcp.run(
            transport="streamable-http",
            port=port,
            host="0.0.0.0",
            middleware=[Middleware(DashboardCallback)],
            uvicorn_config={"access_log": False},
        )
    else:
        mcp.run()


if __name__ == "__main__":
    run_server()
