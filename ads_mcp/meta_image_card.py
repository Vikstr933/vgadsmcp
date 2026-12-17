"""MCP App for user-selected images and approval in the Claude conversation."""

import json
import os
from importlib.resources import files

from ads_mcp import meta_images as uploads

UPLOAD_URI = "ui://viks/meta-images.html"
CARD = (
    files("ads_mcp")
    .joinpath("portal_assets")
    .joinpath("meta-image-card.html")
    .read_text(encoding="utf-8")
)


def register_meta_image_card(mcp):
    base_url = os.getenv(
        "GOOGLE_ADS_MCP_BASE_URL", "https://app.viksannonsverktyg.se"
    ).rstrip("/")
    endpoint = json.dumps(base_url + uploads.APP_PATH).replace("<", r"\u003c")

    @mcp.resource(
        UPLOAD_URI,
        mime_type="text/html;profile=mcp-app",
        app={
            "domain": uploads.claude_domain(base_url),
            "csp": {"connectDomains": [base_url]},
        },
    )
    def meta_image_upload_card() -> str:
        """Render the in-chat Meta image upload and approval card."""
        return (CARD.replace("__VIKS_UPLOAD_ENDPOINT__", endpoint)
                .replace("__VIKS_SNAPCHAT_UPLOAD__", "false")
                .replace("__VIKS_SNAPCHAT_HELP__", "")
                .replace("__VIKS_SNAPCHAT_ACCEPT__", "")
                .replace("__VIKS_SNAPCHAT_LARGE_SCRIPT__", ""))
