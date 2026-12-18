"""User-scoped Slack reads. Only the Slack API receives authorization headers."""

import http.client
import json
import re
from urllib.parse import parse_qs, urlencode, urlsplit

from ads_mcp.write_policy import WriteBlocked

TEAM_ID = r"T[A-Z0-9]{2,31}"
USER_ID = r"[UW][A-Z0-9]{2,31}"
CHANNEL_ID = r"[CDG][A-Z0-9]{2,31}"
TIMESTAMP = r"[0-9]{1,14}\.[0-9]{6}"
HOSTNAME = r"[a-z0-9][a-z0-9-]{0,62}\.slack\.com"
LINK = re.compile(rf"/archives/({CHANNEL_ID})/p([0-9]{{7,20}})")
PUBLIC = frozenset({"search:read.public", "channels:read", "channels:history"})
PRIVATE = frozenset({"search:read.private", "groups:read", "groups:history"})
DM = frozenset({"im:read", "im:history", "mpim:read", "mpim:history"})
ALL_SCOPES = PUBLIC | PRIVATE | DM
MAX_RESPONSE = 1_000_000
METHODS = {
    "oauth.v2.access", "auth.test", "assistant.search.context",
    "conversations.info", "conversations.replies",
}
RECONNECT = "Anslut den aktuella Slack-arbetsytan igen i Viks."
INVALID = "Slack returnerade ett oväntat svar."


def request(method, *, token=None, form=None, body=None, params=None):
    if method not in METHODS:
        raise WriteBlocked("Slack-metoden stöds inte.")
    path = "/api/" + method
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    payload = None
    if form is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        payload = urlencode(form).encode()
    elif body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
        payload = json.dumps(body).encode()
    if params:
        path += "?" + urlencode(params)
    client = http.client.HTTPSConnection("slack.com", timeout=12)
    try:
        client.request("POST" if payload is not None else "GET", path, payload, headers)
        response = client.getresponse()
        if response.status == 429:
            wait = response.getheader("Retry-After") or ""
            delay = f" Vänta minst {wait} sekunder." if re.fullmatch(r"[0-9]{1,6}", wait) else ""
            raise WriteBlocked("Slack begränsar antalet anrop." + delay)
        if response.status != 200:
            raise WriteBlocked(f"Slack avvisade anropet (HTTP {response.status}).")
        raw = response.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            raise WriteBlocked("Slack-svaret är för stort. Begränsa sökningen.")
        data = json.loads(raw)
    except WriteBlocked:
        raise
    except (OSError, ValueError, RecursionError, http.client.HTTPException):
        raise WriteBlocked("Slack kunde inte nås eller svarade i ett oväntat format.") from None
    finally:
        client.close()
    if not isinstance(data, dict):
        raise WriteBlocked(INVALID)
    if data.get("ok") is not True:
        error = data.get("error")
        if error in ("invalid_auth", "account_inactive", "token_revoked", "token_expired"):
            raise WriteBlocked(RECONNECT)
        if error in ("assistant_search_context_disabled", "feature_not_enabled"):
            raise WriteBlocked("Slack-sökning är inte tillgänglig för den här appen eller arbetsytan.")
        if error in ("missing_scope", "not_allowed_token_type", "not_authed"):
            raise WriteBlocked("Slack bekräftade inte behörighet för den här läsningen.")
        if error in ("channel_not_found", "not_in_channel", "thread_not_found", "access_denied"):
            raise WriteBlocked("Slack kunde inte visa konversationen för den anslutna användaren.")
        if error in ("ratelimited", "rate_limited"):
            raise WriteBlocked("Slack begränsar antalet anrop. Vänta innan du försöker igen.")
        raise WriteBlocked("Slack avvisade begäran.")
    return data


def workspace_host(url):
    try:
        parts = urlsplit(url)
    except (ValueError, TypeError):
        return None
    if (
        parts.scheme != "https"
        or not re.fullmatch(HOSTNAME, parts.netloc)
        or parts.path not in ("", "/")
        or parts.query or parts.fragment
        or parts.netloc in ("app.slack.com", "api.slack.com", "hooks.slack.com")
    ):
        return None
    return parts.netloc


def parse_link(url, host):
    """Match the exact connected workspace. The link is never requested."""
    try:
        parts = urlsplit(url)
        query = parse_qs(parts.query, max_num_fields=12)
    except (ValueError, TypeError):
        raise WriteBlocked("Använd en giltig Slack-meddelandelänk.") from None
    found = LINK.fullmatch(parts.path)
    if parts.scheme != "https" or parts.netloc != host or not found or parts.fragment:
        raise WriteBlocked("Använd Kopiera länk för ett meddelande i den valda Slack-arbetsytan.")
    channel, timestamp = found.groups()
    raw = timestamp[:-6] + "." + timestamp[-6:]
    thread_ts = query.get("thread_ts", [raw])
    cid = query.get("cid", [channel])
    if len(thread_ts) != 1 or not re.fullmatch(TIMESTAMP, thread_ts[0]) or cid != [channel]:
        raise WriteBlocked("Slack-länken har en ogiltig tråd eller kanal.")
    return channel, thread_ts[0]


def safe_link(url, host, channel):
    if not isinstance(url, str) or len(url) > 1600:
        return None
    try:
        return url if parse_link(url, host)[0] == channel else None
    except WriteBlocked:
        return None


def require_scope(grant, scope):
    if scope not in grant["scopes"]:
        raise WriteBlocked("Den här arbetsytan är inte ansluten för den valda typen av Slack-innehåll.")


def search(grant, query, include_private, limit, cursor=None):
    require_scope(grant, "search:read.public")
    channels = ["public_channel"]
    if include_private:
        require_scope(grant, "search:read.private")
        channels.append("private_channel")
    body = {
        "query": query, "channel_types": channels, "content_types": ["messages"],
        "include_context_messages": False, "limit": limit,
    }
    if cursor:
        body["cursor"] = cursor
    data = request("assistant.search.context", token=grant["token"], body=body)
    results = data.get("results")
    rows = results.get("messages", []) if isinstance(results, dict) else None
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise WriteBlocked(INVALID)
    matches = []
    skipped = 0
    for row in rows[:limit]:
        channel = row.get("channel_id")
        text = row.get("content")
        if (
            row.get("team_id") != grant["team_id"]
            or not isinstance(channel, str)
            or not re.fullmatch(r"[CG][A-Z0-9]{2,31}", channel)
            or (
                not include_private
                and (not channel.startswith("C") or row.get("channel_type") == "private_channel")
            )
            or row.get("channel_type") in ("im", "mpim")
            or not isinstance(text, str)
        ):
            skipped += 1
            continue
        link = safe_link(row.get("permalink"), grant["host"], channel)
        if not link:
            skipped += 1
            continue
        matches.append({
            "channel_id": channel,
            "channel_name": str(row.get("channel_name") or "")[:160],
            "text": text[:3000],
            "permalink": link,
        })
    metadata = data.get("response_metadata") or {}
    next_cursor = metadata.get("next_cursor") if isinstance(metadata, dict) else None
    if not isinstance(next_cursor, str) or len(next_cursor) > 4096:
        next_cursor = None
    return {
        "workspace_id": grant["team_id"], "messages": matches,
        "next_cursor": next_cursor or None, "excluded_unverified_messages": skipped,
        "page_limit_reached": data.get("page_limit_reached") is True
        or (isinstance(metadata, dict) and metadata.get("page_limit_reached") is True),
    }


def conversation_scope(grant, channel):
    if channel.startswith("D"):
        require_scope(grant, "im:read")
        require_scope(grant, "im:history")
    if channel.startswith("G") and not {"groups:read", "mpim:read"}.intersection(grant["scopes"]):
        raise WriteBlocked("Privata konversationer måste godkännas för arbetsytan först.")
    # Slack private channels and group DMs can share the G prefix.
    data = request("conversations.info", token=grant["token"], params={"channel": channel})
    info = data.get("channel")
    if not isinstance(info, dict) or info.get("id") != channel:
        raise WriteBlocked(INVALID)
    if info.get("context_team_id") != grant["team_id"]:
        raise WriteBlocked("Slack kunde inte bekräfta konversationens arbetsyta.")
    if info.get("is_im") is True:
        return "im:history"
    if info.get("is_mpim") is True:
        return "mpim:history"
    if info.get("is_private") is True or info.get("is_group") is True:
        return "groups:history"
    if info.get("is_channel") is True and info.get("is_private") is False:
        return "channels:history"
    raise WriteBlocked("Slack kunde inte bekräfta konversationens typ.")


def read_thread(grant, url, limit, cursor=None):
    channel, ts = parse_link(url, grant["host"])
    require_scope(grant, conversation_scope(grant, channel))
    params = {"channel": channel, "ts": ts, "limit": limit}
    if cursor:
        params["cursor"] = cursor
    result = request("conversations.replies", token=grant["token"], params=params)
    rows = result.get("messages")
    if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
        raise WriteBlocked(INVALID)
    if not cursor and rows[0].get("ts") != ts:
        raise WriteBlocked("Slack returnerade en annan tråd än den valda.")
    messages = []
    for row in rows[:limit]:
        stamp, content = row.get("ts"), row.get("text")
        if (
            not isinstance(stamp, str) or not re.fullmatch(TIMESTAMP, stamp)
            or not isinstance(content, str)
            or row.get("team", grant["team_id"]) != grant["team_id"]
        ):
            continue
        messages.append({
            "text": content[:3000], "ts": stamp,
            "permalink": f"https://{grant['host']}/archives/{channel}/p{stamp.replace('.', '')}",
        })
    meta = result.get("response_metadata") or {}
    next_cursor = meta.get("next_cursor") if isinstance(meta, dict) else None
    return {
        "workspace_id": grant["team_id"], "channel_id": channel,
        "messages": messages, "has_more": result.get("has_more") is True,
        "next_cursor": next_cursor if isinstance(next_cursor, str) and 0 < len(next_cursor) <= 4096 else None,
    }
