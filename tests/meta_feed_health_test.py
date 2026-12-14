"""Verify the difference between stale Meta import observations and prior warnings."""

from datetime import datetime, timezone
from unittest.mock import patch

from ads_mcp import meta_catalog, meta_feed_health, meta_images


def upload(identifier, start, end=None, *, warnings=0, items=0):
    return {
        "id": identifier,
        "start_time": start,
        "end_time": end,
        "warning_count": warnings,
        "num_persisted_items": items,
        "error_count": 0,
    }


def history(*rows, latest="28", source=None):
    return {
        "feed": {"id": "25"},
        "source": source if source is not None else {"interval": "HOURLY", "interval_count": 1},
        "latest_upload_id": latest,
        "items": list(rows),
        "next_cursor": None,
    }


def test_overdue_import_and_prior_success_are_independent():
    latest = upload("28", "2026-12-14T03:59:00+0000")
    previous = upload("27", "2026-12-14T02:59:00+0000", "2026-12-14T03:10:00+0000", warnings=1, items=136)
    now = datetime(2026, 12, 14, 11, 0, tzinfo=timezone.utc)
    result = meta_feed_health.describe(history(previous, latest), now)
    assert result["status"] == "overdue_without_end_time"
    assert result["latest"]["id"] == "28"
    assert result["last_successful_in_history"]["id"] == "27"
    assert result["expected_interval"] == {"source": "meta_schedule", "seconds": 3600}

    report = history(latest, previous)
    conn = meta_images.Connection("", "token", "personal:member")
    with (
        patch.object(meta_catalog, "connection", return_value=conn),
        patch.object(meta_catalog, "feed_uploads", return_value=report),
        patch.object(meta_catalog, "upload_errors", side_effect=[
            {"items": []},
            {"items": [{"error_type": "property_value_missing", "total_count": 2}]},
        ]) as errors,
    ):
        result = meta_feed_health.diagnose("member", "25")
    assert result["latest_issues"]["items"] == []
    assert result["prior_success_issues"]["items"][0]["total_count"] == 2
    assert [call.args[1] for call in errors.call_args_list] == ["28", "27"]


def test_delay_requires_a_configured_or_observed_interval():
    latest = upload("28", "2026-12-14T03:59:00Z")
    now = datetime(2026, 12, 14, 11, 0, tzinfo=timezone.utc)
    assert meta_feed_health.describe(history(latest, source={}), now)["status"] == "end_time_not_reported"
    observed = [
        upload(str(20 + hour), f"2026-12-13T0{hour}:00:00Z", f"2026-12-13T0{hour}:10:00Z", items=136)
        for hour in range(1, 5)
    ]
    report = meta_feed_health.describe(history(latest, *observed, source={}), now)
    assert report["expected_interval"] == {"source": "successful_import_history", "seconds": 3600}
    assert meta_feed_health.describe(history(latest, latest="99"), now)["status"] == "latest_unconfirmed"


def test_meta_diagnostics_keep_subcode_and_trace_without_raw_message():
    metadata = meta_images.rejection_diagnostics(400, {
        "error_subcode": 33,
        "fbtrace_id": "AZ1_trace",
        "message": "Tried accessing nonexisting field (product_count) on node type (ProductFeed) token=private",
    })
    error = meta_images.MetaRejected("Meta rejected the request", code=100, diagnostics=metadata)
    assert meta_catalog.unavailable(error) == {
        "status": "unavailable", "meta_code": 100, "http_status": 400,
        "meta_subcode": 33, "meta_trace_id": "AZ1_trace",
        "unsupported_field": "product_count", "node_type": "ProductFeed",
    }
    assert "private" not in str(metadata)


def test_grouped_issue_text_omits_links_and_credentials():
    conn = meta_images.Connection("", "token", "personal:member")
    with patch.object(meta_catalog, "graph_read", return_value={"data": [{
        "id": "22", "error_type": "property_value_missing",
        "summary": "Missing value", "description": "Open https://feed.example/?token=secret",
    }]}):
        result = meta_catalog.upload_errors(conn, "28", 10, None)
    assert result["items"] == [{"id": "22", "error_type": "property_value_missing", "summary": "Missing value"}]
