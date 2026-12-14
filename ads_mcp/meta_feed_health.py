"""Summarize what Meta reports about recent catalog feed uploads."""

from datetime import datetime, timezone
from statistics import median

from ads_mcp import meta_catalog, meta_images
from ads_mcp.write_policy import WriteBlocked

HISTORY_LIMIT = 25
ISSUE_LIMIT = 10
SCHEDULE_UNITS = {"hourly": 3600, "daily": 86400, "weekly": 604800}


def timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        date = datetime.fromisoformat(value)
    except ValueError:
        return None
    return date.astimezone(timezone.utc) if date.tzinfo else None


def count(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 12:
        return int(value)
    return None


def completed(row):
    end = timestamp(row.get("end_time"))
    start = timestamp(row.get("start_time"))
    return end is not None and (start is None or end >= start)


def successful(row):
    return (
        completed(row)
        and count(row.get("error_count")) == 0
        and (count(row.get("num_persisted_items")) or 0) > 0
    )


def expected_interval(source, history):
    unit = source.get("interval")
    seconds = SCHEDULE_UNITS.get(unit.casefold()) if isinstance(unit, str) else None
    intervals = count(source.get("interval_count"))
    if seconds and intervals:
        return {"source": "meta_schedule", "seconds": seconds * intervals}
    starts = sorted(
        value for row in history
        if successful(row) and (value := timestamp(row.get("start_time")))
    )[-7:]
    gaps = [
        int((right - left).total_seconds())
        for left, right in zip(starts, starts[1:])
        if right > left
    ]
    if len(gaps) >= 3:
        return {"source": "successful_import_history", "seconds": int(median(gaps))}
    return None


def describe(history, now):
    rows = history["items"]
    source = history["source"]
    ordered = sorted(
        (row for row in rows if timestamp(row.get("start_time"))),
        key=lambda row: timestamp(row["start_time"]),
        reverse=True,
    )
    reported_id = history.get("latest_upload_id")
    reported = next((row for row in rows if row["id"] == reported_id), None)
    latest = ordered[0] if ordered else reported
    if reported_id and reported is None:
        latest = None
    elif reported and timestamp(reported.get("start_time")) is None:
        latest = reported

    last_success = next((row for row in ordered if successful(row)), None)
    interval = expected_interval(source, rows)
    status = "latest_unconfirmed" if rows or reported_id else "no_imports_reported"
    age = None
    missed_window = False
    if latest:
        start = timestamp(latest.get("start_time"))
        age = int((now - start).total_seconds()) if start and start <= now else None
        missed_window = bool(interval and age is not None and age >= 2 * interval["seconds"])
        if completed(latest):
            status = "no_recent_start_reported" if missed_window else "completed"
        elif not latest.get("end_time"):
            status = "overdue_without_end_time" if missed_window else "end_time_not_reported"
        else:
            status = "end_time_unconfirmed"
    return {
        "feed": history["feed"],
        "source": source,
        "checked_at_utc": now.isoformat(),
        "status": status,
        "expected_interval": interval,
        "age_since_latest_start_seconds": age,
        "latest_upload_id_reported_by_feed": reported_id,
        "latest": latest,
        "last_successful_in_history": last_success,
        "history_rows_checked": len(rows),
        "history_next_cursor": history["next_cursor"],
        "observation_scope": "Meta upload records only. Source response and cause are unverified.",
    }


def issues(conn, upload_id):
    try:
        return {"status": "read", **meta_catalog.upload_errors(conn, upload_id, ISSUE_LIMIT, None)}
    except meta_images.MetaRejected as exc:
        return {"upload_id": upload_id, "status": "unavailable", "meta_code": exc.code, **exc.diagnostics}
    except WriteBlocked:
        return {"upload_id": upload_id, "status": "unavailable"}


def diagnose(owner, feed_id):
    conn = meta_catalog.connection(owner)
    history = meta_catalog.feed_uploads(conn, feed_id, HISTORY_LIMIT, None)
    result = describe(history, datetime.now(timezone.utc))
    latest = result["latest"]
    if latest:
        result["latest_issues"] = issues(conn, latest["id"])
    prior = result["last_successful_in_history"]
    if prior and (not latest or latest["id"] != prior["id"]) and (count(prior.get("warning_count")) or 0):
        result["prior_success_issues"] = issues(conn, prior["id"])
    return result
