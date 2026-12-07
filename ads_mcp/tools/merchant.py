"""Diagnose Merchant Center issues and apply explicitly approved repairs."""

from typing import Annotated, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from ads_mcp import (
    merchant as api,
    merchant_sheets as sheets,
    merchant_shipping as shipping,
    merchant_sources as sources,
    merchant_workflow as workflow,
)
from ads_mcp.write_policy import WriteBlocked, principal

merchant_mcp = FastMCP("merchant")
READ = ToolAnnotations(readOnlyHint=True)
PREVIEW = ToolAnnotations(readOnlyHint=False, destructiveHint=False)
WRITE = ToolAnnotations(
    readOnlyHint=False, destructiveHint=True, idempotentHint=True
)
PlanId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]


def read(path, **params):
    try:
        with api.session(principal(), read_only=True) as client:
            return api.request(client, "GET", path, params=params)
    except WriteBlocked as exc:
        raise ToolError(str(exc)) from None


def plan_call(action, *args):
    try:
        return action(principal(), *args)
    except WriteBlocked as exc:
        raise ToolError(str(exc)) from None


@merchant_mcp.tool(annotations=READ)
def list_accounts(
    manager_id: api.MerchantId | None = None,
    page_token: api.PageToken | None = None,
) -> dict:
    """Discover Merchant Center accounts available to the member's Google account. Pass an advanced account ID to list its subaccounts."""
    return plan_call(_list_accounts, manager_id, page_token)


def _list_accounts(owner, manager_id, page_token):
    with api.session(owner, read_only=True) as client:
        return api.list_accounts(client, manager_id, page_token)


@merchant_mcp.tool(annotations=READ)
def account_issues(
    account_id: api.MerchantId, page_token: api.PageToken | None = None
) -> dict:
    """Read account-level issues and Google's resolution guidance after confirming the customer's Merchant Center account ID."""
    return read(
        f"{api.ACCOUNTS}/accounts/{account_id}/issues",
        pageSize=50,
        languageCode="sv-SE",
        pageToken=page_token,
    )


@merchant_mcp.tool(annotations=READ)
def product_issue_summary(
    account_id: api.MerchantId, page_token: api.PageToken | None = None
) -> dict:
    """Find the most widespread Merchant Center product issues across the account. Results are grouped by destination and country. Follow nextPageToken."""
    return read(
        f"/issueresolution/v1/accounts/{account_id}/aggregateProductStatuses",
        pageSize=50,
        pageToken=page_token,
    )


@merchant_mcp.tool(annotations=READ)
def trace_product_issues(
    account_id: api.MerchantId,
    severity: (
        Literal["DISAPPROVED", "DEMOTED", "NOT_IMPACTED"] | None
    ) = "DISAPPROVED",
    page_token: api.PageToken | None = None,
) -> dict:
    """Group Merchant product issues by primary data source, issue, country and destination, with example product IDs. Counts cover one page of up to 250 products. Follow next_page_token and combine matching groups to cover the account. A provider_hint needs confirmation. For Multifeed check its feed mapping and storefront inputs before suggesting a fix. For a confirmed Google Sheets source use merchant_preview_sheet_repair for existing text cells."""
    return plan_call(sources.trace, account_id, severity, page_token)


@merchant_mcp.tool(annotations=READ)
def list_products(
    account_id: api.MerchantId,
    issue_code: (
        Annotated[str, Field(min_length=1, max_length=128)] | None
    ) = None,
    page_token: api.PageToken | None = None,
    page_size: Annotated[int, Field(ge=1, le=50)] = 25,
) -> dict:
    """List processed products, sources, issues and destination status. If issue_code is provided, filter this page locally. Continue with nextPageToken even when no matches are returned. Use product_key exactly as returned."""
    data = read(
        f"{api.PRODUCTS}/accounts/{account_id}/products",
        pageSize=page_size,
        pageToken=page_token,
    )
    products = [api.product_view(item) for item in data.get("products", [])]
    return {
        "scanned": len(products),
        "products": [
            item
            for item in products
            if issue_code is None
            or any(
                issue.get("code") == issue_code
                for issue in item["status"].get("itemLevelIssues", [])
            )
        ],
        "nextPageToken": data.get("nextPageToken"),
    }


@merchant_mcp.tool(annotations=READ)
def get_product(
    account_id: api.MerchantId, product_key: api.ProductKey
) -> dict:
    """Read one processed product with issue messages and approval by destination and country. Use the encoded product_key from merchant_list_products."""
    return api.product_view(
        read(f"{api.PRODUCTS}/{api.product_path(account_id, product_key)}")
    )


@merchant_mcp.tool(annotations=READ)
def list_data_sources(
    account_id: api.MerchantId, page_token: api.PageToken | None = None
) -> dict:
    """Identify API, file, Google Sheets, manually added or automatic Merchant Center sources."""
    return read(
        f"{api.SOURCES}/accounts/{account_id}/dataSources",
        fields=f"dataSources({api.SOURCE_FIELDS}),nextPageToken",
        pageSize=50,
        pageToken=page_token,
    )


@merchant_mcp.tool(annotations=READ)
def feed_status(
    account_id: api.MerchantId, data_source_id: api.MerchantId
) -> dict:
    """Read the latest file processing status, counts and errors for a data source."""
    return read(
        f"{api.SOURCES}/{api.source_path(account_id, data_source_id)}/fileUploads/latest"
    )


@merchant_mcp.tool(annotations=PREVIEW)
def preview_product_repairs(
    account_id: api.MerchantId,
    repairs: Annotated[
        list[api.ProductRepair], Field(min_length=1, max_length=10)
    ],
) -> dict:
    """Build one browser approval for up to ten existing products in primary API sources. Use trusted corrections and exact product_key values. Price uses millionths of the currency unit. No change is sent to Google during preview. File and storefront feed errors may need correction at the original source."""
    return plan_call(workflow.preview_repairs, account_id, repairs)


@merchant_mcp.tool(annotations=PREVIEW)
def preview_feed_refresh(
    account_id: api.MerchantId, data_source_id: api.MerchantId
) -> dict:
    """Prepare browser approval to re-fetch an existing scheduled file or Google Sheets source after its original data has been fixed. This does not edit the file."""
    return plan_call(workflow.preview_fetch, account_id, data_source_id)


@merchant_mcp.tool(annotations=PREVIEW)
def preview_sheet_repair(
    account_id: api.MerchantId,
    product_key: api.ProductKey,
    attribute: sheets.Attribute,
    new_value: Annotated[str, Field(min_length=1, max_length=5000)],
) -> dict:
    """Prepare browser approval to replace one existing text cell in the product's actual Merchant-linked Google Sheet. Use the encoded product_key and a verified source value. For price confirm storefront and currency, and use e.g. '499.00 SEK'. If status is google_consent_required, show consent_url and keep the returned plan_id. The link opens the same proposal for approval after Google consent. Run the existing plan ID only after browser approval, then verify the source and request feed refresh."""
    return plan_call(
        workflow.preview_sheet_repair,
        account_id,
        product_key,
        attribute,
        new_value,
    )


@merchant_mcp.tool(annotations=READ)
def get_shipping_settings(account_id: api.MerchantId) -> dict:
    """Read an account's Merchant Center shipping services, rate groups, delivery countries, currencies and warehouse names. Use the store's Merchant Center ID and exact service and group names for shipping previews."""
    return plan_call(shipping.shipping_view, account_id)


@merchant_mcp.tool(annotations=PREVIEW)
def preview_create_shipping_service(
    account_id: api.MerchantId, service: shipping.NewShippingService
) -> dict:
    """Prepare browser approval to add a delivery service for one country, including a new market. Read current settings and confirm price, currency, handling days, transit days, activation and cutoff with the user. Omit cutoff only if Google's default 08:00 Pacific is acceptable. Set flat_rate to "0" for always free shipping. With no shipping_labels, the service covers eligible products in the country across all data sources. If automatic feeds may contain duplicates, inspect affected sources before proposing an active all-product service. No changes are submitted until browser approval and execution."""
    return plan_call(
        workflow.preview_create_shipping_service, account_id, service
    )


@merchant_mcp.tool(annotations=PREVIEW)
def preview_shipping_rate(
    account_id: api.MerchantId,
    service_name: shipping.ServiceName,
    country: shipping.Country,
    currency: shipping.Currency,
    rate_group: shipping.ServiceName | None = None,
    flat_rate: shipping.Money | None = None,
    free_shipping_over: shipping.Money | None = None,
) -> dict:
    """Prepare browser approval to update one existing simple flat rate or free-shipping threshold. Read current settings first. Use checkout-confirmed prices and decimal strings in the given currency. The order pays shipping up to and including free_shipping_over, then ships for free. Omit an amount to keep it. Pass a group name when there are multiple groups. Google is updated only after approval and execution."""
    target = {
        "service_name": service_name,
        "country": country,
        "currency": currency,
        "rate_group": rate_group,
    }
    return plan_call(
        workflow.preview_shipping,
        account_id,
        target,
        flat_rate,
        free_shipping_over,
    )


@merchant_mcp.tool(annotations=WRITE)
def execute_approved_plan(plan_id: PlanId) -> dict:
    """Apply the exact approved Merchant Center proposal once. Repeating the plan ID returns existing execution status. Use merchant_plan_status with verify=true to check shipping rates, product or feed status. A submitted operation does not imply Google approved the product."""
    return plan_call(workflow.apply, plan_id)


@merchant_mcp.tool(annotations=PREVIEW)
def release_interrupted_execution(plan_id: PlanId) -> dict:
    """Release a Merchant Center execution interrupted for at least 15 minutes. This changes only Viks' plan state. Use merchant_plan_status to check the actual Google result before previewing any outstanding corrections."""
    return plan_call(workflow.release_interrupted_execution, plan_id)


@merchant_mcp.tool(annotations=READ)
def plan_status(plan_id: PlanId, verify: bool = True) -> dict:
    """Read a Merchant plan and optionally verify the current shipping rate, processed products or latest file upload. Report Google product approval or disapproval by country and destination only when reported in destinationStatuses."""
    return plan_call(workflow.status, plan_id, verify)
