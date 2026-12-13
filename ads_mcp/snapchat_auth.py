"""Personal Snapchat grants and single-use, session-bound browser authorization."""

import base64
import hashlib
import http.client
import json
import os
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlencode

from cryptography.fernet import Fernet, InvalidToken
from starlette.concurrency import run_in_threadpool
from starlette.responses import PlainTextResponse, RedirectResponse

from ads_mcp import snapchat
from ads_mcp.linkedin_auth import config, connection_store
from ads_mcp.write_approval import HEADERS, browser_user
from ads_mcp.write_policy import WriteBlocked, digest

CONNECT = "/snapchat/connect"
CALLBACK = "/snapchat/callback"
KIND = "snapchat_oauth_callback"
HEAD = {**HEADERS, "Referrer-Policy": "no-referrer"}


def document(owner):
    return connection_store().client.collection("viks_snapchat_grants").document(owner)


def cipher():
    key = hashlib.sha256(
        ("viks-snapchat-grants-v1:" + config(storage_only=True)["encryption"]).encode()
    )
    return Fernet(base64.urlsafe_b64encode(key.digest()))


SCOPE = "snapchat-marketing-api"
RECONNECT = "Anslut Snapchat Ads igen i Min översikt."


def configured():
    return bool(
        os.getenv("SNAPCHAT_MCP_CLIENT_ID", "").strip()
        and os.getenv("SNAPCHAT_MCP_CLIENT_SECRET", "").strip()
    )


def client_id():
    if not configured():
        raise WriteBlocked("Snapchat Ads är ännu inte aktiverat i Viks.")
    return os.environ["SNAPCHAT_MCP_CLIENT_ID"]


def exchange(**params):
    body = urlencode(
        dict(
            client_id=client_id(),
            client_secret=os.environ["SNAPCHAT_MCP_CLIENT_SECRET"].strip(),
            **params,
        )
    )
    client = http.client.HTTPSConnection("accounts.snapchat.com", timeout=10)
    try:
        client.request(
            "POST",
            "/login/oauth2/access_token",
            body,
            {"Content-Type": "application/x-www-form-urlencoded"},
        )
        response = client.getresponse()
        if response.status != 200:
            raise WriteBlocked(
                f"Snapchat nekade inloggningen (HTTP {response.status}). " + RECONNECT
            )
        data = json.loads(response.read(65536))
    except (OSError, ValueError, http.client.HTTPException):
        raise WriteBlocked("Kunde inte nå Snapchat för inloggning.") from None
    finally:
        client.close()
    if not isinstance(data, dict):
        raise WriteBlocked(RECONNECT)
    token = data.get("access_token")
    refresh = data.get("refresh_token") or params.get("refresh_token")
    ttl = data.get("expires_in")
    if (
        type(ttl) is not int
        or ttl <= 60
        or data.get("scope", SCOPE) != SCOPE
        or not all(
            isinstance(v, str) and re.fullmatch(r"[!-~]{1,8192}", v)
            for v in (token, refresh)
        )
    ):
        raise WriteBlocked(RECONNECT)
    return dict(token=token, refresh=refresh, expires=time.time() + ttl)


def encrypt(data):
    return cipher().encrypt(json.dumps(data).encode()).decode()


def grant(owner, *, with_identity=False):
    app = client_id()
    ref = document(owner)
    snap = ref.get()
    record = snap.to_dict()
    if not record:
        return None
    try:
        data = json.loads(cipher().decrypt(record["encrypted"].encode()))
        if (
            data["app_id"] != app
            or data["owner"] != owner
            or data["until"] <= time.time() + 60
        ):
            raise WriteBlocked(RECONNECT)
        if data["expires"] <= time.time() + 60:
            from google.cloud.firestore_v1 import LastUpdateOption

            data.update(
                exchange(grant_type="refresh_token", refresh_token=data["refresh"])
            )
            # A disconnect or a newer login must win over the refresh.
            ref.update(
                {"encrypted": encrypt(data)}, option=LastUpdateOption(snap.update_time)
            )
        if with_identity:
            return data["token"],digest({"app":app,"owner":owner,"until":data["until"]})
        return data["token"]
    except (InvalidToken, KeyError, TypeError, ValueError):
        raise WriteBlocked(RECONNECT) from None


def personal(owner):
    token = grant(owner)
    if not token:
        raise WriteBlocked("Anslut Snapchat Ads under Min översikt i Viks.")
    return token


def finish(owner, code):
    data = exchange(
        grant_type="authorization_code",
        code=code,
        redirect_uri=config(storage_only=True)["base_url"] + CALLBACK,
    )
    if not snapchat.accounts(data["token"]):
        raise WriteBlocked("Snapchat gav ingen åtkomst till annonskonton.")
    until = time.time() + 90 * 86400
    data.update(owner=owner, app_id=client_id(), until=until)
    document(owner).set(
        {
            "encrypted": encrypt(data),
            "delete_after": datetime.fromtimestamp(until, timezone.utc),
        }
    )


async def connect(request):
    from ads_mcp.connections import SESSION

    user, login = await browser_user(request)
    if login is not None:
        return login
    try:
        base = config(storage_only=True)["base_url"]
        if request.headers.get("origin") != base:
            return PlainTextResponse("Ogiltigt ursprung.", 403, headers=HEAD)
        app_id = client_id()
        state = await run_in_threadpool(
            connection_store().issue,
            KIND,
            {
                "owner": user["owner"],
                "browser": digest({"browser": request.cookies[SESSION]}),
                "app_id": app_id,
            },
        )
        query = urlencode(
            {
                "client_id": app_id,
                "scope": SCOPE,
                "response_type": "code",
                "redirect_uri": base + CALLBACK,
                "state": state,
            }
        )
        return RedirectResponse(
            "https://accounts.snapchat.com/login/oauth2/authorize?" + query,
            303,
            headers=HEAD,
        )
    except Exception:
        return PlainTextResponse(
            "Snapchat-anslutningen kunde inte startas.", 503, headers=HEAD
        )


async def callback(request):
    from ads_mcp.connections import SESSION

    user, login = await browser_user(request)
    if login is not None:
        return PlainTextResponse("Logga in i Viks och börja om.", 401, headers=HEAD)
    try:
        state = await run_in_threadpool(
            connection_store().consume,
            request.query_params.get("state", ""),
            KIND,
            request.cookies[SESSION],
        )
        code = request.query_params.get("code", "")
        if (
            state["owner"] != user["owner"]
            or state["app_id"] != os.getenv("SNAPCHAT_MCP_CLIENT_ID")
            or request.query_params.get("error")
            or not 1 <= len(code) <= 8192
        ):
            raise ValueError()
    except Exception:
        return PlainTextResponse(
            "Anslutningen avbröts eller har gått ut. Börja om från Min översikt.",
            400,
            headers=HEAD,
        )
    try:
        await run_in_threadpool(finish, user["owner"], code)
    except WriteBlocked as exc:
        return PlainTextResponse(str(exc), 400, headers=HEAD)
    except Exception:
        return PlainTextResponse(
            "Snapchat-anslutningen kunde inte sparas.", 503, headers=HEAD
        )
    return RedirectResponse("/mitt-konto#snapchat-konton", 303, headers=HEAD)


def register(mcp):
    mcp.custom_route(CONNECT, methods=["POST"])(connect)
    mcp.custom_route(CALLBACK, methods=["GET"])(callback)
