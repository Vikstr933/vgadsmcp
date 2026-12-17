"""Snap Marketing API. Reads of known paths on the Ads host."""

import http.client
import json
import re
from datetime import datetime, time, timedelta, timezone
from urllib.parse import parse_qs, urlencode, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ads_mcp.write_policy import WriteBlocked

ID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
INVALID = "Snapchat skickade ofullständiga uppgifter. Försök igen."
HOST = "adsapi.snapchat.com"


def checked_id(value):
    if not isinstance(value, str) or not re.fullmatch(ID, value):
        raise WriteBlocked(INVALID)
    return value


def get(token, path, **params):
    if not re.fullmatch(
        rf"me/organizations|adaccounts/{ID}/(?:campaigns|stats|creatives)|campaigns/{ID}/(?:stats|adsquads)|adsquads/{ID}/(?:ads|stats)|ads/{ID}/stats|(?:ads|campaigns|adsquads|creatives)/{ID}",
        path,
    ):
        raise WriteBlocked("Ogiltig Snapchat-resurs.")
    client = http.client.HTTPSConnection(HOST, timeout=12)
    try:
        client.request(
            "GET",
            f"/v1/{path}?{urlencode(params)}",
            headers={"Authorization": "Bearer " + token},
        )
        response = client.getresponse()
        if response.status == 401:
            raise WriteBlocked("Anslut Snapchat på nytt i Min översikt.")
        if response.status == 403:
            raise WriteBlocked(
                "Snapchat nekade åtkomst. Kontrollera din behörighet till kontot."
            )
        if response.status != 200:
            raise WriteBlocked(
                f"Snapchat kunde inte besvara anropet (HTTP {response.status})."
            )
        data = json.loads(response.read(4_000_000))
    except (OSError, ValueError, http.client.HTTPException):
        raise WriteBlocked("Kunde inte läsa svaret från Snapchat.") from None
    finally:
        client.close()
    if (
        not isinstance(data, dict)
        or str(data.get("request_status")).upper() != "SUCCESS"
    ):
        raise WriteBlocked(INVALID)
    return data


def unwrap(data, kind):
    items = data.get(kind + "s")
    if not isinstance(items, list):
        raise WriteBlocked(INVALID)
    for row in items:
        if (
            not isinstance(row, dict)
            or str(row.get("sub_request_status")).upper() != "SUCCESS"
            or not isinstance(row.get(kind), dict)
        ):
            raise WriteBlocked(INVALID)
        yield row[kind]


def pages(token, path, kind, **params):
    seen = set()
    for _ in range(10):
        data = get(token, path, **params)
        yield from unwrap(data, kind)
        paging = data.get("paging") or {}
        link = paging.get("next_link")
        if not link:
            return
        # Never forward credentials to a provider-supplied URL.
        url = urlsplit(link)
        cursors = parse_qs(url.query).get("cursor", [])
        if (
            url.scheme != "https"
            or url.netloc != HOST
            or url.path != "/v1/" + path
            or len(cursors) != 1
            or cursors[0] in seen
        ):
            raise WriteBlocked(INVALID)
        params["cursor"] = cursors[0]
        seen.add(cursors[0])
    raise WriteBlocked(
        "För många resultatsidor från Snapchat. Ingen komplett lista kunde hämtas."
    )


def accounts(token):
    result = {}
    for org in pages(
        token, "me/organizations", "organization", with_ad_accounts="true"
    ):
        items = org.get("ad_accounts", [])
        if not isinstance(items, list):
            raise WriteBlocked(INVALID)
        for item in items:
            key = checked_id(item.get("id"))
            result[key] = {
                field: item.get(field)
                for field in ("id", "name", "currency", "timezone", "status")
            }
    return list(result.values())


def authorize(token, account_id):
    for account in accounts(token):
        if account["id"] == checked_id(account_id):
            return account
    raise WriteBlocked("Kontot finns inte bland dina tillgängliga Snapchat-konton.")


def campaign_rows(token, account_id):
    items = []
    for row in pages(token, f"adaccounts/{account_id}/campaigns", "campaign"):
        checked_id(row.get("id"))
        if row.get("ad_account_id") != account_id:
            raise WriteBlocked(INVALID)
        items.append(
            {
                key: row.get(key)
                for key in (
                    "id",
                    "name",
                    "status",
                    "daily_budget_micro",
                    "delivery_status",
                    "objective_v2_properties",
                    "buy_model",
                    "start_time",
                    "end_time",
                )
            }
        )
    return items


def campaigns(token, account_id):
    account = authorize(token, account_id)
    return {"account": account, "campaigns": campaign_rows(token, account_id)}


DELIVERY = ("impressions", "swipes", "spend")
PURCHASE_METRICS = (
    "conversion_add_cart",
    "conversion_start_checkout",
    "conversion_purchases",
    "conversion_purchases_value",
)


def total_row(token, resource, key, start, end, fields):
    data = get(
        token,
        f"{resource}/{key}/stats",
        granularity="TOTAL",
        fields=",".join(fields),
        start_time=start.isoformat(),
        end_time=end.isoformat(),
    )
    rows = list(unwrap(data, "total_stat"))
    if not rows:
        return None
    if (
        len(rows) != 1
        or rows[0].get("id") != key
        or not isinstance(rows[0].get("stats"), dict)
    ):
        raise WriteBlocked(INVALID)
    return rows[0]


def metric_values(row, fields):
    stats = row["stats"]
    result = {}
    for field in fields:
        value = stats.get(field)
        if value is not None and (type(value) is not int or value < 0):
            raise WriteBlocked(INVALID)
        result[field] = (
            value / 1_000_000
            if field in ("spend", "conversion_purchases_value") and value is not None
            else value
        )
    return result


def totals(token, resource, key, start, end):
    row = total_row(token, resource, key, start, end, DELIVERY)
    return metric_values(row, DELIVERY) if row else None


def period(token, account_id, start, end):
    days = (end - start).days + 1
    if not 1 <= days <= 28 or start.year < 2014 or end.year > 9998:
        raise WriteBlocked("Välj 1–28 avslutade dagar från 2014 eller senare.")
    account = authorize(token, account_id)
    try:
        zone = ZoneInfo(account["timezone"])
    except (ZoneInfoNotFoundError, TypeError, ValueError):
        raise WriteBlocked("Snapchat angav ingen giltig tidszon för kontot.") from None
    now = datetime.now(timezone.utc)
    if end >= now.astimezone(zone).date():
        raise WriteBlocked("Välj avslutade dagar i annonskontots tidszon.")
    first = datetime.combine(start, time.min, zone)
    after = first + timedelta(days=days)
    return account, first, after, now - after < timedelta(hours=48)


def compare(token, account_id, start, end, campaign_id=None):
    account, first, after, preliminary = period(token, account_id, start, end)
    campaign = None
    if campaign_id:
        campaign = next(
            (
                row
                for row in campaign_rows(token, account_id)
                if row["id"] == campaign_id
            ),
            None,
        )
        if not campaign:
            raise WriteBlocked("Kampanjen hittades inte i valt Snapchat-konto.")
    resource, key = (
        ("campaigns", campaign_id) if campaign else ("adaccounts", account_id)
    )
    previous = first - (after - first)
    old = totals(token, resource, key, previous, first)
    current = totals(token, resource, key, first, after)
    change = {}
    for field in ("impressions", "swipes", "spend"):
        a, b = (old or {}).get(field), (current or {}).get(field)
        change[field] = round((b - a) * 100 / a, 2) if a and b is not None else None
    return {
        "account": account,
        "campaign": campaign,
        "period": [start.isoformat(), end.isoformat()],
        "previous_period": [
            previous.date().isoformat(),
            (start - timedelta(days=1)).isoformat(),
        ],
        "current": current,
        "previous": old,
        "change_pct": change,
        "preliminary": preliminary,
    }
