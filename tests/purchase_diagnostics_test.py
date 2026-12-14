"""Validate the read-only purchase workflow and how it qualifies evidence."""

import asyncio
from datetime import date
from unittest.mock import patch

from fastmcp import Client

from ads_mcp import google_grant, meta_images, purchase_diagnostics as diag
from ads_mcp.tools import gtm

START = date(2026, 12, 12)
END = date(2026, 12, 13)


def param(key, value):
    return {"key": key, "type": "template", "value": value}


WEB = {
    "containerVersionId": "10",
    "container": {"publicId": "GTM-Web", "usageContext": ["web"]},
    "tag": [{
        "tagId": "16", "name": "Purchase event", "type": "gaawe",
        "firingTriggerId": ["51"], "blockingTriggerId": ["52"],
        "parameter": [
            param("eventName", "purchase"), param("measurementIdOverride", "{{GA4 ID}}"),
            param("server_container_url", "https://tracking.example.com/private?token=secret"),
            {"key": "eventSettingsTable", "type": "list", "list": [{
                "type": "map", "map": [param("parameter", "transaction_id"), param("parameterValue", "{{Order ID}}")],
            }]},
        ],
        "consentSettings": {"consentStatus": "needed", "consentType": {"list": [{"value": "analytics_storage"}]}},
    }],
    "trigger": [{
        "triggerId": "51", "type": "customEvent", "name": "Store purchase",
        "customEventFilter": [{"type": "equals", "parameter": [param("arg0", "{{_event}}"), param("arg1", "purchase")]}],
    }],
    "variable": [
        {"name": "GA4 ID", "type": "c", "parameter": [param("value", "G-ABC123")]},
        {"name": "Order ID", "type": "v", "parameter": [param("name", "ecommerce.transaction_id")]},
    ],
}
SERVER = {
    "containerVersionId": "19",
    "container": {"publicId": "GTM-Server", "usageContext": ["server"],
                  "taggingServerUrls": ["https://tracking.example.com/private"]},
    "client": [{"clientId": "71"}],
}


def fake_google(owner, method, url, **kwargs):
    assert owner == "member"
    if url.endswith("/dataStreams"):
        assert method == "GET"
        return {"dataStreams": [{
            "name": "properties/123/dataStreams/456", "type": "WEB_DATA_STREAM",
            "webStreamData": {"measurementId": "G-ABC123"},
        }]}
    if url.endswith("/keyEvents"):
        assert method == "GET"
        return {"keyEvents": [{"eventName": "purchase", "countingMethod": "ONCE_PER_EVENT"}]}
    assert url.endswith("properties/123:runReport") and method == "POST"
    body = kwargs["json"]
    assert body["dimensionFilter"]["andGroup"]["expressions"][1] == diag.exact("streamId", "456")
    return {
        "metadata": {"timeZone": "Europe/Stockholm", "subjectToThresholding": True},
        "rows": [{"dimensionValues": [{"value": "purchase"}], "metricValues": [{"value": "7"}]}],
    }


def test_purchase_tool_connects_provider_evidence_and_excludes_private_config_values():
    async def verify():
        def gtm_read(path, *, fields, owner):
            assert owner == "member"
            assert "taggingServerUrls" in fields
            return WEB if path == "accounts/11/containers/12/versions:live" else SERVER

        conn = meta_images.Connection("13", "mock-token", "personal:member")
        with (
            patch.object(gtm, "principal", return_value="member"),
            patch.object(gtm, "read", side_effect=gtm_read),
            patch.object(diag, "google", side_effect=fake_google),
            patch.object(diag.meta_reporting, "personal", return_value=conn) as personal,
            patch.object(diag.meta_reporting, "ad_website_pixel", return_value={"status": "match"}),
            patch.object(meta_images, "graph", return_value={"data": [{
                "aggregation": "event_total_counts",
                "data": [{"value": "Purchase", "count": 4}, {"value": "AddToCart", "count": 7}],
            }]}) as graph,
        ):
            async with Client(gtm.gtm_mcp) as client:
                result = await client.call_tool(
                    "diagnose_purchase_tracking",
                    {
                        "web": {"account_id": "11", "container_id": "12"},
                        "server": {"account_id": "11", "container_id": "14"},
                        "analytics": {"property_id": "123", "measurement_id": "G-ABC123"},
                        "meta": {"account_id": "13", "ad_id": "15", "pixel_id": "16"},
                        "since": START.isoformat(), "until": END.isoformat(),
                        "shopify_orders": 9,
                    },
                )
            personal.assert_called_once_with("member", "13")
            assert graph.call_args.args == (conn, "GET", "/stats")
            assert graph.call_args.kwargs["object_id"] == "16"
            report = result.structured_content
            assert report["ga4"]["purchase_key_event"]["status"] == "configured"
            assert report["ga4"]["report"]["purchase_event_count"] == 7
            assert report["ga4"]["report"]["subject_to_thresholding"] is True
            assert report["meta"]["report"]["scope"] == "pixel_event_totals"
            assert report["meta"]["report"]["purchase_event_count"] == 4
            assert "server_route_host_listed" in report["findings"]
            [tag] = report["gtm_web"]["tags"]
            assert tag["measurement_ids"] == ["G-ABC123"]
            assert tag["parameters"]["transaction_id"]["data_layer_key"] == "ecommerce.transaction_id"
            assert tag["firing_triggers"][0]["matches_purchase"]
            assert tag["blocking_trigger_ids"] == ["52"]
            assert tag["additional_consent"]["types"] == ["analytics_storage"]
            assert report["shopify"] == {"source": "supplied_total", "order_count": 9}
            assert "private" not in repr(report) and "secret" not in repr(report)
            assert report["meta_test"]["status"] == "test_required"

    asyncio.run(verify())


def test_missing_scope_or_pixel_membership_leaves_counts_unavailable():
    def no_google(*args, **kwargs):
        raise google_grant.GrantMissing("Connect Google")

    ga4 = diag.Analytics(property_id="123", measurement_id="G-ABC123")
    conn = meta_images.Connection("13", "mock-token", "personal:member")
    with (
        patch.object(diag, "google", side_effect=no_google) as google,
        patch.object(diag.meta_reporting, "personal", return_value=conn),
        patch.object(meta_images, "graph", return_value={"data": [{"id": "17"}]}) as graph,
    ):
        result = diag.analytics("member", ga4, START, END)
        assert result["stream"] == {"status": "unavailable", "reason": "connection_missing"}
        assert result["report"]["status"] == "stream_unconfirmed"
        assert all(call.args[1] == "GET" for call in google.call_args_list)
        meta = diag.meta("member", diag.Meta(account_id="13", pixel_id="16"), START, END)
        assert meta["report"]["status"] == "pixel_account_binding_unconfirmed"
        graph.assert_called_once()
        assert graph.call_args.args == (conn, "GET", "/adspixels")


def test_manual_evidence_only_confirms_that_keys_match_for_one_test_purchase():
    signal = diag.ObservedSignal(pixel_id="16", event_name="Purchase", event_id_present=True)
    observed = diag.TestEvidence(
        source="events_manager", browser=signal, server=signal, event_ids_match=True,
    )
    assert diag.test_observation(observed, "16")["status"] == "same_test_purchase_required"
    observed.same_test_purchase = True
    assert diag.test_observation(observed, "16")["status"] == "deduplication_keys_match"
    assert diag.test_observation(observed, "17")["status"] == "pixel_id_mismatch"
    observed.event_ids_match = False
    assert diag.test_observation(observed, "16")["status"] == "event_id_mismatch"


def test_meta_and_google_empty_aggregate_are_distinct_from_reported_zero():
    conn = meta_images.Connection("13", "mock-token", "personal:member")
    with patch.object(meta_images, "graph", return_value={"data": []}):
        report = diag.pixel_stats(conn, "16", START, END)
        assert report["status"] == "no_purchase_rows"
        assert report["purchase_event_count"] is None
    with patch.object(diag, "google", return_value={"metadata": {"subjectToThresholding": True}}):
        report = diag.analytics_report("member", diag.Analytics(property_id="123"), None, START, END)
        assert report["status"] == "no_purchase_rows" and report["subject_to_thresholding"] is True
        assert report["purchase_event_count"] is None
