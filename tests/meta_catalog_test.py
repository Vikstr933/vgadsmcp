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
            {
                "data": [{"id": "20", "name": "Client Store", "product_count": 45}],
                "paging": {
                    "next": "https://example.invalid/?access_token=secret",
                    "cursors": {"after": "cursor"},
                },
            },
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
                "/businesses", "/client_product_catalogs",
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


def test_catalog_edge_retries_code_100_without_requiring_the_catalog_node():
    conn = meta_images.Connection("", "token", "personal:member")
    with (
        patch.object(meta_images, "personal_connection", return_value=conn),
        patch.object(meta_images, "graph", side_effect=[
            meta_images.MetaRejected("field rejected", code=100),
            {"data": [{"id": "30", "name": "Primary"}]},
        ]) as graph,
    ):
        result = meta_catalog.list_catalog_resources("member", "20", "feeds", 25, None)
    assert result["field_projection"] == "basic"
    assert result["items"] == [{"id": "30", "name": "Primary"}]
    assert [entry.args[2] for entry in graph.call_args_list] == ["/product_feeds", "/product_feeds"]
    assert graph.call_args.kwargs["params"]["fields"] == "id,name"


def test_trace_reads_creative_product_set_and_reports_only_sampled_feed_ids():
    conn = meta_images.Connection("11", "token", "personal:member")
    with (
        patch.object(meta_catalog.meta_reporting, "personal", return_value=conn),
        patch.object(meta_catalog.meta_reporting, "entity", side_effect=[
            {"adset_id": "12", "campaign_id": "13", "creative": {"id": "14"}},
            {"campaign_id": "13", "promoted_object": {}},
            {"promoted_object": {"product_catalog_id": "15"}},
        ]),
        patch.object(meta_images, "graph", side_effect=[
            {"id": "14", "account_id": "11", "product_set_id": "16"},
            {"id": "16", "name": "All", "product_catalog": {"id": "15", "name": "Store"}},
            meta_images.MetaRejected("request rejected", code=100),
            meta_images.MetaRejected("request rejected", code=100),
            {"data": [{"id": "17", "product_feed": {"id": "18", "name": "Woolytech"}}]},
        ]) as graph,
    ):
        result = meta_catalog.trace_ad("member", "11", "19")
    assert result["creative"]["product_set_id"] == "16"
    assert result["catalog_id"] == "15"
    assert result["feed_lookup"]["status"] == "unavailable"
    assert result["product_feed_sample"] == {
        "status": "sample", "items": [{"id": "18", "name": "Woolytech"}],
        "sampled_products": 1,
    }
    assert graph.call_args.kwargs["object_id"] == "16"
    assert graph.call_args.args[2] == "/products"


def test_catalog_samples_and_source_do_not_return_feed_urls_or_raw_rows():
    conn = meta_images.Connection("", "token", "personal:member")
    with (
        patch.object(meta_images, "personal_connection", return_value=conn),
        patch.object(meta_images, "graph", side_effect=[
            {"id": "30", "name": "Feed", "schedule": {"url": "https://source.example/private?token=secret", "interval": "HOURLY"}},
            {"data": []},
            {"data": [{"row_number": 2, "retailer_id": "SKU", "raw": "secret"}]},
        ]),
    ):
        source = meta_catalog.list_feed_uploads("member", "30", 25, None)
        samples = meta_catalog.list_error_samples("member", "40", 25, None)
    assert source["source"] == {"fetch_host": "source.example", "interval": "HOURLY"}
    assert samples["items"] == [{"row_number": 2, "retailer_id": "SKU"}]
    assert "secret" not in str((source, samples))


def test_catalog_access_distinguishes_denial_from_accessible_empty_results():
    conn = meta_images.Connection("", "token", "personal:member")
    with (
        patch.object(meta_images, "personal_connection", return_value=conn),
        patch.object(meta_images, "graph", side_effect=[
            {"data": [{"permission": "business_management", "status": "granted"}]},
            meta_images.MetaRejected("denied", code=200),
            {"data": []},
            {"data": []},
        ]),
    ):
        result = meta_catalog.check_access("member", "20")
    assert result["scopes"] == {"business_management": "granted", "catalog_management": "not_reported"}
    assert result["feeds"] == {"status": "unavailable", "meta_code": 200}
    assert result["product_sets"]["status"] == "read"


def test_retailer_id_lookup_refuses_a_response_that_ignored_the_filter():
    conn = meta_images.Connection("", "token", "personal:member")
    with (
        patch.object(meta_images, "personal_connection", return_value=conn),
        patch.object(meta_images, "graph", return_value={"data": [{"id": "40", "retailer_id": "OTHER"}]}) as request,
    ):
        with pytest.raises(WriteBlocked, match="SKU-filtret"):
            meta_catalog.find_product("member", "20", "SKU", 10, None)
    assert request.call_args.kwargs["params"]["filter"] == '{"retailer_id": {"eq": "SKU"}}'
