"""Read Google Search Console with the current Viks member's OAuth grant."""

from datetime import date
from typing import Annotated, Literal
from urllib.parse import quote, urlsplit

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from ads_mcp import google_grant, google_media
from ads_mcp.write_policy import WriteBlocked, principal

gsc_mcp = FastMCP("gsc")
READ = ToolAnnotations(readOnlyHint=True)
SITES = "https://www.googleapis.com/webmasters/v3/sites"
INSPECTION = (
    "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"
)
Url = Annotated[str, Field(min_length=1, max_length=2048)]
Dimension = Literal[
    "date", "query", "page", "country", "device", "searchAppearance"
]
SearchType = Literal["web", "image", "video", "news", "discover", "googleNews"]


class SearchFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dimension: Literal[
        "query", "page", "country", "device", "searchAppearance"
    ]
    operator: Literal[
        "equals",
        "notEquals",
        "contains",
        "notContains",
        "includingRegex",
        "excludingRegex",
    ] = "equals"
    expression: Annotated[str, Field(min_length=1, max_length=4096)]


def read(owner, method, url, **kwargs):
    with google_media.google_session(owner, google_grant.GSC_READ) as client:
        return google_media.checked(
            client.request(
                method, url, timeout=20, allow_redirects=False, **kwargs
            )
        )


def request(method, url, **kwargs):
    try:
        return read(principal(), method, url, **kwargs)
    except WriteBlocked as exc:
        raise ToolError(str(exc)) from None


def web_url(value):
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme in {"http", "https"}
            and parsed.hostname
            and parsed.username is None
            and not parsed.fragment
            and not any(
                ch.isspace() or ord(ch) < 32 or ch == "\\" for ch in value
            )
        ):
            return parsed
    except ValueError:
        pass
    raise ToolError(
        "Ange en giltig HTTP- eller HTTPS-adress från Search Console."
    )


def site_path(site_url):
    if site_url.startswith("sc-domain:"):
        domain = site_url.removeprefix("sc-domain:")
        parsed = web_url("https://" + domain)
        if parsed.hostname != domain.lower():
            raise ToolError(
                "Använd det exakta domän-ID:t från gsc_list_properties."
            )
    else:
        web_url(site_url)
    return f"{SITES}/{quote(site_url, safe='')}"


def dates(start, end):
    if end < start:
        raise ToolError("Slutdatum måste ligga på eller efter startdatum.")
    return {"startDate": start.isoformat(), "endDate": end.isoformat()}


def analytics(site_url, body):
    return request(
        "POST", site_path(site_url) + "/searchAnalytics/query", json=body
    )


@gsc_mcp.tool(annotations=READ)
def list_properties() -> dict:
    """List Search Console properties and permission levels for the connected Google account. Use the exact returned siteUrl, including sc-domain: or the URL prefix."""
    return request("GET", SITES)


@gsc_mcp.tool(annotations=READ)
def search_analytics(
    site_url: Url,
    start_date: date,
    end_date: date,
    dimensions: Annotated[list[Dimension], Field(max_length=6)] | None = None,
    filters: Annotated[list[SearchFilter], Field(max_length=8)] | None = None,
    search_type: SearchType = "web",
    data_state: Literal["final", "all"] = "final",
    limit: Annotated[int, Field(ge=1, le=500)] = 100,
    start_row: Annotated[int, Field(ge=0)] = 0,
) -> dict:
    """Read organic clicks, impressions, CTR (0 to 1) and average position. Group by query, page, date, device or country and filter as needed. Returned detail rows may omit anonymized queries and other rows. Omit dimensions for totals. Continue with next_start_row when present. Dates use Google's Pacific Time."""
    grouped_by = dimensions or []
    if len(set(grouped_by)) != len(grouped_by):
        raise ToolError("Varje dimension får bara anges en gång.")
    body = {
        **dates(start_date, end_date),
        "dimensions": grouped_by,
        "type": search_type,
        "dataState": data_state,
        "rowLimit": limit,
        "startRow": start_row,
    }
    if filters:
        body["dimensionFilterGroups"] = [
            {
                "groupType": "and",
                "filters": [item.model_dump() for item in filters],
            }
        ]
    result = analytics(site_url, body)
    rows = result.get("rows", [])
    return {
        **result,
        "rows": rows,
        "dimensions": grouped_by,
        "next_start_row": start_row + limit if len(rows) == limit else None,
    }


@gsc_mcp.tool(annotations=READ)
def compare_periods(
    site_url: Url,
    start_date: date,
    end_date: date,
    previous_start_date: date,
    previous_end_date: date,
    search_type: SearchType = "web",
    filters: Annotated[list[SearchFilter], Field(max_length=8)] | None = None,
) -> dict:
    """Compare two inclusive periods using Google's finalized aggregate totals, without summing detail rows. Report unequal period lengths and missing totals explicitly. Use search_analytics with dimensions to find the affected queries and pages."""
    current = dates(start_date, end_date)
    previous = dates(previous_start_date, previous_end_date)
    options = {"type": search_type, "dataState": "final", "rowLimit": 1}
    if filters:
        options["dimensionFilterGroups"] = [
            {
                "groupType": "and",
                "filters": [item.model_dump() for item in filters],
            }
        ]
    periods = []
    for period in (current, previous):
        result = analytics(site_url, {**period, **options})
        rows = result.get("rows", [])
        periods.append({**period, "totals": rows[0] if rows else None})
    return {
        "current": periods[0],
        "previous": periods[1],
        "equal_length": end_date - start_date
        == previous_end_date - previous_start_date,
        "data_state": "final",
    }


@gsc_mcp.tool(annotations=READ)
def inspect_url(
    site_url: Url,
    page_url: Url,
    language_code: Annotated[
        str, Field(pattern=r"^[a-z]{2}(?:-[A-Za-z0-9]{2,8})*$")
    ] = "sv-SE",
) -> dict:
    """Read Google's indexed view of a URL, including coverage, crawl status, and declared/selected canonical when available. This is not a live page test and never requests indexing."""
    site_path(site_url)
    web_url(page_url)
    return request(
        "POST",
        INSPECTION,
        json={
            "siteUrl": site_url,
            "inspectionUrl": page_url,
            "languageCode": language_code,
        },
    )


@gsc_mcp.tool(annotations=READ)
def list_sitemaps(site_url: Url) -> dict:
    """List submitted sitemaps and Google's processing, warning and error status for the selected property."""
    return request("GET", site_path(site_url) + "/sitemaps")
