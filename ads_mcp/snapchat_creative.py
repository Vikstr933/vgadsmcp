"""Approved WEB_VIEW assets, without creating or activating an ad."""

import re
from urllib.parse import urlsplit

from ads_mcp import snapchat as api, snapchat_media_api, snapchat_workflow as workflow
from ads_mcp.write_policy import WriteBlocked


def media_snapshot(token, account_id, media_id):
    row = snapchat_media_api.status(token, account_id, media_id)
    usages = row.get("media_usages")
    if (
        row.get("ad_account_id") != account_id
        or row.get("id") != media_id
        or row.get("type") not in ("IMAGE", "VIDEO")
        or row.get("media_status") != "READY"
        or (
            usages is not None
            and (not isinstance(usages, list) or "TOP_SNAP" not in usages)
        )
    ):
        raise WriteBlocked(
            "Välj en färdig bild eller video för TOP_SNAP på rätt annonskonto."
        )
    return {key: row[key] for key in ("id", "ad_account_id", "type", "media_status")}


def destination(url):
    try:
        if (
            not isinstance(url, str)
            or len(url) > 2048
            or not url.isprintable()
            or re.search(r"[\\\s]", url)
        ):
            raise ValueError
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.port not in (443, None)
            or not re.fullmatch(
                r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}",
                parts.hostname,
            )
        ):
            raise ValueError
    except ValueError:
        raise WriteBlocked(
            "Ange en giltig HTTPS-adress utan inloggningsuppgifter."
        ) from None
    return url


def preview(
    owner, account_id, media_id, profile_id, name, headline, url, call_to_action="MORE"
):
    settings = workflow.policy()
    headline = workflow.name_of(headline)
    if len(headline) > 34:
        raise WriteBlocked("Rubriken får innehålla högst 34 tecken.")
    if call_to_action not in (
        "MORE",
        "SHOP_NOW",
        "SIGN_UP",
        "BOOK_NOW",
        "READ",
        "WATCH",
    ):
        raise WriteBlocked("Välj en knapp för webbannonser.")
    fields = {
        "ad_account_id": api.checked_id(account_id),
        "type": "WEB_VIEW",
        "name": workflow.name_of(name),
        "headline": headline,
        "call_to_action": call_to_action,
        "profile_properties": {"profile_id": api.checked_id(profile_id)},
        "top_snap_media_id": api.checked_id(media_id),
        "web_view_properties": {"url": destination(url)},
    }
    token, conn = workflow.identity(owner)
    change = {
        "customer_id": account_id,
        "connection_id": conn,
        "before": workflow.snapshot(token, account_id, "media", media_id),
        "fields": fields,
        "kind": "creative",
        "action": "create",
        "target": media_id,
        "parent_kind": "media",
    }
    return workflow.save_plan(settings, owner, change)


def matches(token, change, key):
    rows = list(
        api.unwrap(api.get(token, f"creatives/{api.checked_id(key)}"), "creative")
    )
    if len(rows) != 1 or rows[0].get("id") != key:
        return False
    row = rows[0]
    if row.get("ad_account_id") != change["customer_id"]:
        return False
    for field, expected in change["fields"].items():
        actual = row.get(field)
        if isinstance(expected, dict):
            if not isinstance(actual, dict) or any(
                actual.get(k) != v for k, v in expected.items()
            ):
                return False
        elif actual != expected:
            return False
    return True
