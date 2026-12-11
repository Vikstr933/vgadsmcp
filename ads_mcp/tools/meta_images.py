"""Prepare and check browser-confirmed image uploads to Meta Ads."""

from typing import Annotated

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_access_token
from mcp.types import ToolAnnotations
from pydantic import Field

from ads_mcp import meta_images as uploads
from ads_mcp.membership import verified_user
from ads_mcp.meta_image_card import UPLOAD_URI
from ads_mcp.write_policy import WriteBlocked, principal

meta_images_mcp = FastMCP("meta_images")
AccountId = Annotated[str, Field(pattern=f"^{uploads.ACCOUNT_ID}$")]
PlanId = Annotated[str, Field(pattern=f"^{uploads.PLAN_ID}$")]
Cursor = Annotated[str, Field(min_length=1, max_length=4096)]


@meta_images_mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def list_accounts(cursor: Cursor | None = None) -> dict:
    """List Meta ad accounts available to the signed-in Viks member. Use the exact returned ID when preparing a Meta image upload. Follow next_cursor for more accounts. An active personal connection can be set up from https://app.viksannonsverktyg.se/mitt-konto."""
    try:
        token = get_access_token()
        return uploads.list_accounts(
            verified_user((token.claims or {}) if token else {}), cursor
        )
    except WriteBlocked as exc:
        raise ToolError(str(exc)) from None


@meta_images_mcp.tool(
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False),
    app={"resourceUri": UPLOAD_URI},
)
def prepare_upload(account_id: AccountId) -> dict:
    """Open a Viks card in Claude for the user's selection and approval of up to ten JPG or PNG images to a specific Meta ad account. The card sends an in-chat request to check status after submission. Use meta_images_upload_status to read confirmed image hashes. The approval URL is a fallback for clients without app support. Does not read Drive or create ads."""
    try:
        token = get_access_token()
        return uploads.new_plan(
            verified_user((token.claims or {}) if token else {}), account_id
        )
    except WriteBlocked as exc:
        raise ToolError(str(exc)) from None


@meta_images_mcp.tool(
    annotations=ToolAnnotations(readOnlyHint=True),
    app={"visibility": ["app"]},
)
def app_ticket(plan_id: PlanId) -> dict:
    """Authorize the app-origin upload for a verified Viks member's exact pending image plan."""
    try:
        token = get_access_token()
        return uploads.app_ticket(
            verified_user((token.claims or {}) if token else {}), plan_id
        )
    except WriteBlocked as exc:
        raise ToolError(str(exc)) from None


@meta_images_mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def upload_status(plan_id: PlanId) -> dict:
    """Read confirmed Meta image hashes, filenames and dimensions from this signed-in member's approved upload. Use only confirmed hashes from the intended ad account. Does not retry uploads or create ads."""
    try:
        return uploads.status(principal(), plan_id)
    except WriteBlocked as exc:
        raise ToolError(str(exc)) from None
