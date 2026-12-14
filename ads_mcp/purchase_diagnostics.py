"""Combine published GTM, GA4 and Meta evidence without writing to providers."""

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timezone
from typing import Annotated, Literal

from fastmcp.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field

from ads_mcp import google_grant, google_media, meta_images, meta_reporting, purchase_gtm
from ads_mcp.write_policy import WriteBlocked

NumericId = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,24}$")]
PropertyId = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,19}$")]
MeasurementId = Annotated[str, Field(pattern=r"^G-[A-Z0-9]{4,24}$")]
EventName = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,39}$")]
ADMIN = "https://analyticsadmin.googleapis.com/v1beta"
DATA = "https://analyticsdata.googleapis.com/v1beta"
PURCHASE = "purchase"


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Container(Target):
    account_id: NumericId
    container_id: NumericId


class Analytics(Target):
    property_id: PropertyId
    measurement_id: MeasurementId | None = None


class Meta(Target):
    account_id: NumericId
    pixel_id: NumericId
    ad_id: NumericId | None = None


class ObservedSignal(Target):
    pixel_id: NumericId
    event_name: EventName
    event_id_present: bool


class TestEvidence(Target):
    source: Literal["events_manager", "browser_and_server_preview"]
    browser: ObservedSignal | None = None
    server: ObservedSignal | None = None
    same_test_purchase: bool = False
    event_ids_match: bool | None = None


def safely(operation):
    try:
        return operation()
    except google_grant.GrantMissing:
        return {"status": "unavailable", "reason": "connection_missing"}
    except meta_images.MetaRejected as exc:
        return {"status": "unavailable", "reason": "meta_rejected", "meta_code": exc.code, **exc.diagnostics}
    except (WriteBlocked, ToolError) as exc:
        # Keep provider URLs, response content and credentials out of the report.
        text = str(exc)
        match = re.search(r"\bHTTP ([45][0-9]{2})\b", text)
        reason = "connection_missing_or_expired" if text.startswith(("Anslut", "GTM-åtkomsten behöver förnyas")) else "provider_read_failed"
        return {"status": "unavailable", "reason": reason, **({"http_status": int(match[1])} if match else {})}
    except (AttributeError, KeyError, TypeError, ValueError):
        return {"status": "unavailable", "reason": "unexpected_provider_response"}


def google(owner, method, url, **kwargs):
    with google_media.google_session(owner, google_grant.GA4_READ) as client:
        return google_media.checked(
            client.request(method, url, timeout=15, allow_redirects=False, **kwargs)
        )


def admin_pages(owner, target, resource, fields):
    rows = []
    cursor = None
    for _ in range(2):
        payload = google(
            owner, "GET", f"{ADMIN}/properties/{target.property_id}/{resource}",
            params={"fields": fields, "pageSize": 100, "pageToken": cursor},
        )
        page = payload.get(resource, [])
        if not isinstance(page, list) or not all(isinstance(item, dict) for item in page):
            raise ValueError("Invalid analytics configuration list")
        rows.extend(page)
        cursor = payload.get("nextPageToken")
        if not cursor:
            return rows, True
        if not isinstance(cursor, str) or len(cursor) > 4096:
            raise ValueError("Invalid analytics page token")
    return rows, False


def analytics_stream(owner, target):
    rows, complete = admin_pages(
        owner, target, "dataStreams",
        "dataStreams(name,type,webStreamData(measurementId)),nextPageToken",
    )
    candidates = []
    for row in rows:
        stream_data = row.get("webStreamData")
        if row.get("type") != "WEB_DATA_STREAM" or not isinstance(stream_data, dict):
            continue
        name = row.get("name", "")
        measurement = stream_data.get("measurementId", "")
        match = re.fullmatch(rf"properties/{target.property_id}/dataStreams/([1-9][0-9]{{0,24}})", name)
        if match and purchase_gtm.MEASUREMENT_ID.fullmatch(measurement):
            candidates.append({"stream_id": match[1], "measurement_id": measurement})
    filtered = (
        [item for item in candidates if item["measurement_id"] == target.measurement_id]
        if target.measurement_id else candidates
    )
    if len(filtered) == 1 and (target.measurement_id or complete):
        return {"status": "selected", **filtered[0], "basis": "explicit_id" if target.measurement_id else "only_web_stream"}
    return {
        "status": "not_listed" if target.measurement_id and complete and not filtered else "selection_unconfirmed",
        "listing_complete": complete,
        "visible_web_streams": len(candidates),
    }


def key_event(owner, target):
    rows, complete = admin_pages(
        owner, target, "keyEvents", "keyEvents(eventName,countingMethod),nextPageToken"
    )
    observed = next((row for row in rows if row.get("eventName") == PURCHASE), None)
    if observed is not None:
        return {"status": "configured", "counting_method": observed.get("countingMethod")}
    return {"status": "not_listed" if complete else "listing_incomplete"}


def exact(field, value):
    return {"filter": {"fieldName": field, "stringFilter": {
        "matchType": "EXACT", "value": value, "caseSensitive": True,
    }}}


def nonnegative_integer(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,14}", value):
        return int(value)
    return None


def analytics_report(owner, target, stream_id, since, until):
    dimension_filter = exact("eventName", PURCHASE)
    if stream_id:
        dimension_filter = {
            "andGroup": {"expressions": [dimension_filter, exact("streamId", stream_id)]}
        }
    payload = google(
        owner, "POST", f"{DATA}/properties/{target.property_id}:runReport",
        json={
            "dateRanges": [{"startDate": since.isoformat(), "endDate": until.isoformat()}],
            "dimensions": [{"name": "eventName"}],
            "metrics": [{"name": "eventCount"}],
            "dimensionFilter": dimension_filter,
            "limit": "10",
        },
    )
    metadata = payload.get("metadata") or {}
    rows = payload.get("rows", [])
    result = {
        "timezone": purchase_gtm.text(metadata.get("timeZone")),
        "scope": "web_stream" if stream_id else "property",
        "subject_to_thresholding": metadata.get("subjectToThresholding") is True,
        "sampling_reported": bool(metadata.get("samplingMetadatas")),
        "data_loss_reported": metadata.get("dataLossFromOtherRow") is True,
    }
    if rows == []:
        return {**result, "status": "no_purchase_rows", "purchase_event_count": None}
    if not isinstance(rows, list) or len(rows) != 1:
        raise ValueError("Unexpected analytics report rows")
    row = rows[0]
    if row["dimensionValues"] != [{"value": PURCHASE}] or (
        len(row["metricValues"]) != 1
        or (count := nonnegative_integer(row["metricValues"][0].get("value"))) is None
    ):
        raise ValueError("Analytics did not return the expected Purchase aggregate")
    return {**result, "status": "reported", "purchase_event_count": count}


def analytics(owner, target, since, until):
    stream = safely(lambda: analytics_stream(owner, target))
    key = safely(lambda: key_event(owner, target))
    if target.measurement_id and stream.get("status") != "selected":
        report = {"status": "stream_unconfirmed"}
    else:
        report = safely(lambda: analytics_report(owner, target, stream.get("stream_id"), since, until))
    return {"property_id": target.property_id, "stream": stream, "purchase_key_event": key, "report": report}


def pixel_in_account(conn, pixel_id):
    cursor = None
    for _ in range(3):
        data = meta_images.graph(
            conn, "GET", "/adspixels",
            params={"fields": "id", **meta_reporting.paging_params(50, cursor)},
        )
        rows = data.get("data")
        if not isinstance(rows, list) or not all(isinstance(item, dict) for item in rows):
            raise ValueError("Unexpected account pixel list")
        if any(str(item.get("id")) == pixel_id for item in rows):
            return True
        cursor = meta_reporting.next_cursor(data)
        if not cursor:
            return False
    return None


def pixel_stats(conn, pixel_id, since, until):
    start_time = int(datetime.combine(since, time.min, tzinfo=timezone.utc).timestamp())
    end_time = int(datetime.combine(until, time(23, 59, 59), tzinfo=timezone.utc).timestamp())
    payload = meta_images.graph(
        conn, "GET", "/stats", object_id=pixel_id,
        params={
            "aggregation": "event_total_counts",
            "fields": "aggregation,data",
            "start_time": start_time,
            "end_time": end_time,
            "limit": 25,
        },
    )
    groups = payload.get("data")
    if not isinstance(groups, list):
        raise ValueError("Malformed Meta stats")
    result = {"timezone": "UTC", "scope": "pixel_event_totals"}
    if meta_reporting.next_cursor(payload) or len(groups) > 1:
        return {**result, "status": "unconfirmed_aggregate", "purchase_event_count": None}
    if not groups:
        return {**result, "status": "no_purchase_rows", "purchase_event_count": None}
    group = groups[0]
    values = group.get("data")
    if group.get("aggregation") != "event_total_counts" or not isinstance(values, list):
        raise ValueError("Meta did not return event totals")
    observed = [item for item in values if item.get("value") == "Purchase"]
    if not observed:
        return {**result, "status": "no_purchase_rows", "purchase_event_count": None}
    if len(observed) != 1 or (count := nonnegative_integer(observed[0].get("count"))) is None:
        raise ValueError("Ambiguous Meta Purchase aggregate")
    return {**result, "status": "reported", "purchase_event_count": count}


def meta(owner, target, since, until):
    conn = meta_reporting.personal(owner, target.account_id)
    link = (
        meta_reporting.ad_website_pixel(conn, target.ad_id, target.pixel_id)
        if target.ad_id else {"status": "not_requested"}
    )

    def read_stats():
        if link.get("status") != "match":
            related = pixel_in_account(conn, target.pixel_id)
            if related is not True:
                return {"status": "pixel_account_binding_unconfirmed", "account_listing_complete": related is False}
        return pixel_stats(conn, target.pixel_id, since, until)

    return {
        "account_id": target.account_id,
        "pixel_id": target.pixel_id,
        "ad_tracking_specs": link,
        "report": safely(read_stats),
    }


def test_observation(evidence, pixel_id):
    if evidence is None:
        return {"status": "test_required"}
    result = {"source": evidence.source, "evidence": "supplied_observation"}
    browser, server = evidence.browser, evidence.server
    if not browser or not server:
        return {**result, "status": "both_channels_required"}
    if not evidence.same_test_purchase:
        return {**result, "status": "same_test_purchase_required"}
    if browser.event_name != "Purchase" or server.event_name != "Purchase":
        return {**result, "status": "purchase_name_mismatch"}
    if browser.pixel_id != server.pixel_id or (pixel_id is not None and browser.pixel_id != pixel_id):
        return {**result, "status": "pixel_id_mismatch"}
    if not (browser.event_id_present and server.event_id_present):
        return {**result, "status": "event_id_missing"}
    if evidence.event_ids_match is None:
        return {**result, "status": "event_id_comparison_required"}
    return {**result, "status": "deduplication_keys_match" if evidence.event_ids_match else "event_id_mismatch"}


def gtm_snapshot(container, target_context, read_gtm):
    path = f"accounts/{container.account_id}/containers/{container.container_id}/versions:live"
    return purchase_gtm.summarize(read_gtm(path), target_context=target_context)


def findings(report):
    result = []
    gtm = report["gtm_web"]
    ga4 = report.get("ga4") or {}
    meta_data = report.get("meta") or {}
    stream = ga4.get("stream", {})
    server = report.get("gtm_server") or {}

    if gtm.get("status") == "read":
        if not gtm.get("purchase_tag_count"):
            result.append("purchase_tag_not_identified_in_published_gtm")
        for tag in gtm["tags"]:
            if tag["paused"]:
                result.append({"code": "purchase_tag_paused", "tag_id": tag["id"]})
            if tag["kind"] == "ga4_event" and tag["static_event_names"] == ["Purchase"]:
                result.append({"code": "ga4_purchase_event_case_differs", "tag_id": tag["id"]})
            expected = stream.get("measurement_id")
            if expected and tag["kind"] == "ga4_event" and tag["measurement_ids"] and expected not in tag["measurement_ids"]:
                result.append({"code": "ga4_tag_destination_differs", "tag_id": tag["id"]})
        if gtm["configured_forwarding_hosts"] and server.get("tagging_server_hosts"):
            route = set(gtm["configured_forwarding_hosts"]) & set(server["tagging_server_hosts"])
            result.append("server_route_host_listed" if route else "server_route_hosts_differ")
    if ga4.get("report", {}).get("status") == "no_purchase_rows":
        result.append("ga4_report_returned_no_purchase_rows")
    if meta_data.get("ad_tracking_specs", {}).get("status") in {"different_pixel", "not_listed"}:
        result.append("expected_pixel_not_listed_on_ad")
    if meta_data.get("report", {}).get("status") == "no_purchase_rows":
        result.append("meta_report_returned_no_purchase_rows")
    return result


def diagnose(
    owner, *, web, server, analytics_target, meta_target, since, until,
    test_evidence, shopify_orders, read_gtm,
):
    if since > until or (until - since).days >= 31:
        raise ToolError("Ange en period på högst 31 dagar med giltiga start- och slutdatum.")
    if server is not None and server == web:
        raise ToolError("Ange olika GTM-containrar för webb och server.")

    jobs = {"gtm_web": lambda: gtm_snapshot(web, "web", read_gtm)}
    if server is not None:
        jobs["gtm_server"] = lambda: gtm_snapshot(server, "server", read_gtm)
    if analytics_target is not None:
        jobs["ga4"] = lambda: analytics(owner, analytics_target, since, until)
    if meta_target is not None:
        jobs["meta"] = lambda: meta(owner, meta_target, since, until)
    with ThreadPoolExecutor(max_workers=len(jobs)) as executor:
        tasks = {key: executor.submit(safely, operation) for key, operation in jobs.items()}
        result = {key: task.result() for key, task in tasks.items()}
    stages = [
        result["gtm_web"], result.get("gtm_server") or {},
        result.get("ga4") or {}, result.get("meta") or {},
        (result.get("ga4") or {}).get("report") or {},
        (result.get("meta") or {}).get("report") or {},
        (result.get("meta") or {}).get("ad_tracking_specs") or {},
    ]
    incomplete = {"unavailable", "container_context_mismatch", "stream_unconfirmed", "pixel_account_binding_unconfirmed", "unconfirmed_aggregate"}
    result["status"] = "partial" if any(stage.get("status") in incomplete for stage in stages) else "read"
    result["date_range"] = {"start": since.isoformat(), "end": until.isoformat()}
    result["meta_test"] = test_observation(test_evidence, meta_target.pixel_id if meta_target else None)
    if shopify_orders is not None:
        result["shopify"] = {"order_count": shopify_orders, "source": "supplied_total"}
    result["findings"] = findings(result)
    result["runtime_checks"] = [
        "Use one test purchase in the website preview to verify the purchase trigger, consent and transaction_id.",
        "If server-side tagging is used, verify that the same test reaches server preview and the expected destinations.",
        "In Meta Events Manager verify the reported test on the expected pixel and compare Browser/Server event IDs.",
    ]
    result["scope"] = (
        "Published GTM and aggregate provider reports. Tag configuration does not show real firing. "
        "GA4 and Meta counts have different scopes and may use different timezones. "
        "A supplied test checks deduplication keys; provider deduplication requires runtime verification."
    )
    return result
