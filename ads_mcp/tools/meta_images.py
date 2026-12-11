"""Prepare and check browser-confirmed image uploads to Meta Ads."""

from typing import Annotated

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_access_token
from mcp.types import ToolAnnotations
from pydantic import Field

from ads_mcp import meta_images as uploads
from ads_mcp.membership import verified_user
from ads_mcp.write_policy import WriteBlocked, principal

meta_images_mcp = FastMCP("meta_images")
AccountId = Annotated[str, Field(pattern=f"^{uploads.ACCOUNT_ID}$")]
PlanId = Annotated[str, Field(pattern=f"^{uploads.PLAN_ID}$")]


@meta_images_mcp.tool(
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False)
)
def prepare_upload(account_id: AccountId) -> dict:
    """Prepare a personal Viks approval link to upload up to ten JPG or PNG files selected by the user on their device. Show the link and account to the user. After browser approval call meta_images_upload_status with the returned plan_id to get image hashes. Does not read Drive or create any ads."""
    try:
        token = get_access_token()
        return uploads.new_plan(
            verified_user((token.claims or {}) if token else {}), account_id
        )
    except WriteBlocked as exc:
        raise ToolError(str(exc)) from None


@meta_images_mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def upload_status(plan_id: PlanId) -> dict:
    """Read confirmed Meta image hashes, filenames and dimensions from the signed-in member's browser upload. Use only confirmed hashes from the intended ad account. Does not retry uploads or create ads."""
    try:
        return uploads.status(principal(), plan_id)
    except WriteBlocked as exc:
        raise ToolError(str(exc)) from None
