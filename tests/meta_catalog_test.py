"""Exercise the Meta catalog tools with signed-in members and simulated Graph responses."""

import asyncio
from unittest.mock import patch

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from ads_mcp import meta_catalog, meta_images
from ads_mcp.tools import meta_ads
from ads_mcp.write_policy import WriteBlocked


def test_catalog_diagnostics_walk_only_the_selected_ids_and_drop_sensitive_fields():
    async def verify():
        conn = meta_images.Connection("", "member-token", "personal:member")
        replies = [
            {"data": [{"id": "10", "name": "Agency"}]},
            {"id": "10", "name": "Agency"},
            {
                "data": [{"id": "20", "name": "Client Store", "product_count": 45}],
                "paging": {
                    "next": "https://example.invalid/?access_token=secret",
                    "cursors": {"after": "cursor"},
                },
            },
            {"id": "20", "name": "Client Store"},
            {"data": [{"id": "30", "name": "Primary", "schedule": {"password": "private"}}]},
            {"id": "30", "name": "Primary", "latest_upload": {"id": "40"}},
            {"data": [{"id": "40", "num_invalid_items": 3, "url": "private"}]},
            {"data": [{"id": "50", "error_type": "missing_field", "total_count": 3, "samples": ["private"]}]},
        ]
        with (
            patch.object(meta_ads, "principal", return_value="member"),
            patch.object(meta_images, "personal_connection", return_value=conn) as connection,
            patch.object(meta_images, "graph", side_effect=replies) as graph,
        ):
            async with Client(meta_ads.meta_ads_mcp) as client:
                results = []
                for name, args in (
                    ("list_catalog_businesses", {}),
                    ("list_product_catalogs", {"business_id": "10", "relationship": "shared"}),
                    ("list_catalog_resources", {"catalog_id": "20", "kind": "feeds"}),
                    ("list_catalog_feed_uploads", {"feed_id": "30"}),
                    ("list_catalog_upload_errors", {"upload_id": "40"}),
                ):
                    result = await client.call_tool(name, args)
                    results.append(result.structured_content)
            assert all(call.args[0] == "member" for call in connection.call_args_list)
            assert all(call.args[1] == "GET" for call in graph.call_args_list)
            assert [call.args[2] for call in graph.call_args_list] == [
                "/businesses", "", "/client_product_catalogs", "",
                "/product_feeds", "", "/uploads", "/errors",
            ]
            assert results[1]["next_cursor"] == "cursor"
            assert results[3]["latest_upload_id"] == "40"
            assert results[4]["items"][0]["total_count"] == 3
            assert "private" not in str(results)
            assert "access_token" not in str(results)

    asyncio.run(verify())


def test_catalog_discovery_from_ad_account_requires_the_exact_account():
    conn = meta_images.Connection("15", "member-token", "personal:member")
    wrong = {"id": "act_16", "account_id": "16", "name": "Wrong", "business": {"id": "20"}}
    with (
        patch.object(meta_images, "personal_connection", return_value=conn),
        patch.object(meta_images, "graph", return_value=wrong) as graph,
    ):
        with pytest.raises(WriteBlocked, match="valda annonskontot"):
            meta_catalog.list_catalogs("member", None, "15", "owned", 25, None)
        graph.assert_called_once()

    actual = {**wrong, "id": "act_15", "account_id": "15", "name": "Chosen"}
    with (
        patch.object(meta_images, "personal_connection", return_value=conn),
        patch.object(meta_images, "graph", side_effect=[actual, {"data": []}]) as graph,
    ):
        result = meta_catalog.list_catalogs("member", None, "15", "owned", 25, None)
        assert result["business"]["id"] == "20"
        assert result["account"]["id"] == "15"
        assert graph.call_args.kwargs["object_id"] == "20"
        assert graph.call_args.args[2] == "/owned_product_catalogs"


def test_ad_set_catalog_checks_both_objects_against_the_explicit_account():
    conn = meta_images.Connection("11", "member-token", "personal:member")
    ad_set = {
        "id": "12", "account_id": "11", "campaign_id": "13",
        "promoted_object": {"product_set_id": "14", "pixel_id": "99"},
    }
    campaign = {
        "id": "13", "account_id": "11", "objective": "OUTCOME_SALES",
        "promoted_object": {"product_catalog_id": "15"},
    }
    with (
        patch.object(meta_images, "personal_connection", return_value=conn),
        patch.object(meta_images, "graph", side_effect=[ad_set, campaign, ad_set, {**campaign, "account_id": "61"}]),
    ):
        result = meta_catalog.ad_set_catalog("member", "11", "12")
        assert result["campaign"] == {"reported": True, "product_catalog_id": "15"}
        assert result["ad_set"] == {"reported": True, "product_set_id": "14"}
        with pytest.raises(WriteBlocked, match="valda annonskontot"):
            meta_catalog.ad_set_catalog("member", "11", "12")


def test_catalog_reads_have_no_fallback_to_shared_credentials():
    async def verify():
        with (
            patch.object(meta_ads, "principal", return_value="member"),
            patch.object(meta_images, "personal_connection", return_value=None),
            patch.object(meta_images, "graph") as graph,
        ):
            async with Client(meta_ads.meta_ads_mcp) as client:
                with pytest.raises(ToolError, match="Anslut ditt eget Meta-konto"):
                    await client.call_tool("list_catalog_resources", {"catalog_id": "20", "kind": "feeds"})
            graph.assert_not_called()

    asyncio.run(verify())
