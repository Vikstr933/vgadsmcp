"""One encrypted Slack authorization per Viks member and workspace."""

import base64
import hashlib
import json
import os
import re
import secrets
import time
from datetime import datetime, timezone

from cryptography.fernet import Fernet, InvalidToken

from ads_mcp import slack
from ads_mcp.linkedin_auth import config, connection_store
from ads_mcp.write_policy import WriteBlocked

CALLBACK = "/slack/callback"
NONCE_KIND = "slack_oauth_callback"
MAX_AGE = 90 * 86400
CLIENT = re.compile(r"[0-9]+\.[0-9]+")
TOKEN = re.compile(r"(?:xoxp-|xoxe\.xoxp-)[!-~]{1,2048}")
REFRESH = re.compile(r"xoxe-[!-~]{1,2048}")


def configured():
    return bool(
        CLIENT.fullmatch(os.getenv("SLACK_MCP_CLIENT_ID", "").strip())
        and os.getenv("SLACK_MCP_CLIENT_SECRET", "").strip()
    )


def app_id():
    if not configured():
        raise WriteBlocked("Slack är ännu inte aktiverat i Viks.")
    return os.environ["SLACK_MCP_CLIENT_ID"].strip()


def documents(owner):
    if not re.fullmatch(r"[a-f0-9]{64}", owner):
        raise WriteBlocked("Logga in i Viks.")
    return (
        connection_store().client.collection("viks_slack_members")
        .document(owner).collection("viks_slack_grants")
    )


def team_key(team_id):
    if not isinstance(team_id, str) or not re.fullmatch(slack.TEAM_ID, team_id):
        raise WriteBlocked("Ange en ansluten Slack-arbetsyta.")
    return team_id


def cipher():
    seed = "viks-slack-grants-v1:" + config(storage_only=True)["encryption"]
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(seed.encode()).digest()))


def encrypt(grant):
    return cipher().encrypt(json.dumps(grant).encode()).decode()


def decrypt(record, owner, team_id):
    try:
        grant = json.loads(cipher().decrypt(record["encrypted"].encode()))
        if (
            grant["owner"] != owner or grant["team_id"] != team_id
            or grant["app_id"] != app_id() or grant["until"] <= time.time()
        ):
            raise WriteBlocked(slack.RECONNECT)
        return grant
    except WriteBlocked:
        raise
    except (InvalidToken, KeyError, TypeError, ValueError):
        raise WriteBlocked(slack.RECONNECT) from None


def scopes(raw):
    if not isinstance(raw, str):
        return set()
    return {value for value in re.split(r"[, ]+", raw) if value in slack.ALL_SCOPES}


def token_fields(row):
    if row.get("token_type") not in (None, "user"):
        raise WriteBlocked("Slack gav inte en personlig användaranslutning.")
    token = row.get("access_token")
    if not isinstance(token, str) or not TOKEN.fullmatch(token):
        raise WriteBlocked("Slack gav inte en personlig användaranslutning.")
    refresh = row.get("refresh_token")
    ttl = row.get("expires_in")
    if refresh is not None or ttl is not None or token.startswith("xoxe."):
        if (
            not isinstance(refresh, str) or not REFRESH.fullmatch(refresh)
            or type(ttl) is not int or not 60 < ttl <= 86400
        ):
            raise WriteBlocked("Slack gav ingen giltig förnybar åtkomst.")
        return {"token": token, "refresh": refresh, "expires": time.time() + ttl}
    return {"token": token, "refresh": None, "expires": None}


def oauth_exchange(**params):
    return slack.request("oauth.v2.access", form={
        "client_id": app_id(),
        "client_secret": os.environ["SLACK_MCP_CLIENT_SECRET"].strip(),
        **params,
    })


def checked_identity(token, team_id, user_id):
    details = slack.request("auth.test", token=token)
    host = slack.workspace_host(details.get("url"))
    if details.get("team_id") != team_id or details.get("user_id") != user_id or not host:
        raise WriteBlocked("Slack bekräftade inte den valda arbetsytan och användaren.")
    return host


def finish(owner, code, intent):
    callback = config(storage_only=True)["base_url"] + CALLBACK
    data = oauth_exchange(code=code, redirect_uri=callback)
    row, team = data.get("authed_user"), data.get("team")
    if (
        data.get("is_enterprise_install") is True
        or not isinstance(row, dict) or not isinstance(team, dict)
    ):
        raise WriteBlocked("Anslut en specifik Slack-arbetsyta med ditt eget konto.")
    team_id = team_key(team.get("id"))
    if intent.get("team_id") not in (None, team_id):
        raise WriteBlocked("Slack öppnade en annan arbetsyta. Välj rätt arbetsyta och börja om.")
    user_id = row.get("id")
    if not isinstance(user_id, str) or not re.fullmatch(slack.USER_ID, user_id):
        raise WriteBlocked("Slack bekräftade inte din användare.")
    fields = token_fields(row)
    granted = scopes(row.get("scope")) & set(intent["scopes"])
    if not slack.PUBLIC <= granted:
        raise WriteBlocked("Slack gav inte den läsbehörighet för offentliga kanaler som Viks behöver.")
    host = checked_identity(fields["token"], team_id, user_id)
    until = time.time() + MAX_AGE
    team_name = team.get("name")
    grant = {
        **fields, "owner": owner, "app_id": app_id(), "team_id": team_id,
        "user_id": user_id, "name": team_name.strip()[:160]
        if isinstance(team_name, str) and team_name.strip() else host,
        "host": host, "scopes": sorted(granted), "until": until,
    }
    documents(owner).document(team_id).set({
        "encrypted": encrypt(grant),
        "delete_after": datetime.fromtimestamp(until, tz=timezone.utc),
    })
    return team_id


def refresh_grant(ref, snapshot, grant):
    from google.api_core.exceptions import FailedPrecondition, NotFound
    from google.cloud.firestore_v1 import LastUpdateOption

    # Slack refresh tokens are single-use. Claim this rotation before the network call.
    if snapshot.to_dict().get("refresh_claim") or not grant.get("refresh"):
        raise WriteBlocked(slack.RECONNECT)
    claim = secrets.token_hex(16)
    try:
        ref.update({"refresh_claim": claim}, option=LastUpdateOption(snapshot.update_time))
        locked = ref.get()
        if (locked.to_dict() or {}).get("refresh_claim") != claim:
            raise WriteBlocked(slack.RECONNECT)
        data = oauth_exchange(grant_type="refresh_token", refresh_token=grant["refresh"])
        fields = token_fields(data)
        if not fields["refresh"]:
            raise WriteBlocked(slack.RECONNECT)
        host = checked_identity(fields["token"], grant["team_id"], grant["user_id"])
        allowed = set(grant["scopes"])
        if "scope" in data:
            allowed &= scopes(data["scope"])
        if not slack.PUBLIC <= allowed:
            raise WriteBlocked(slack.RECONNECT)
        updated = {**grant, **fields, "host": host, "scopes": sorted(allowed)}
        ref.update(
            {"encrypted": encrypt(updated), "refresh_claim": None},
            option=LastUpdateOption(locked.update_time),
        )
        return updated
    except (FailedPrecondition, NotFound):
        raise WriteBlocked("Slack-anslutningen har ändrats. Försök igen.") from None


def grant_for(owner, team_id):
    app_id()
    ref = documents(owner).document(team_key(team_id))
    snapshot = ref.get()
    record = snapshot.to_dict()
    if not record:
        raise WriteBlocked("Anslut den aktuella Slack-arbetsytan i Viks.")
    grant = decrypt(record, owner, team_id)
    if grant["expires"] is not None and grant["expires"] <= time.time() + 60:
        return refresh_grant(ref, snapshot, grant)
    return grant


def workspaces(owner):
    app_id()
    items = []
    for doc in documents(owner).stream():
        record = doc.to_dict()
        try:
            grant = decrypt(record, owner, doc.id)
        except WriteBlocked:
            items.append({"id": doc.id, "status": "reconnect_required"})
        else:
            granted = set(grant["scopes"])
            items.append({
                "id": doc.id, "name": grant["name"], "domain": grant["host"],
                "status": "connected" if not record.get("refresh_claim") else "reconnect_required",
                "private_channels": slack.PRIVATE <= granted,
                "direct_messages": {"im:read", "im:history"} <= granted,
                "group_dms": {"mpim:read", "mpim:history"} <= granted,
            })
    return sorted(items, key=lambda row: (row.get("name") or row["id"]).casefold())


def disconnect(owner, team_id):
    documents(owner).document(team_key(team_id)).delete()
