"""Personal Meta Marketing API grants bound to the signed-in Viks member."""

import base64
import hashlib
import hmac
import http.client
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from html import escape
from urllib.parse import urlencode

from cryptography.fernet import Fernet, InvalidToken
from starlette.concurrency import run_in_threadpool
from starlette.responses import PlainTextResponse, RedirectResponse

from ads_mcp.linkedin_auth import config as storage_config, connection_store
from ads_mcp.write_approval import HEADERS, browser_user
from ads_mcp.write_policy import WriteBlocked, digest

VERSION = "v26.0"
CONNECT = "/meta/connect"
CALLBACK = "/meta/callback"
CALLBACK_HEADERS = {**HEADERS, "Referrer-Policy": "no-referrer"}
STATE_KIND = "meta_oauth_callback"
LOGGER = logging.getLogger(__name__)


class MetaConnectionError(WriteBlocked):
    """An OAuth failure with a message safe to display to the signed-in member."""


class MetaOAuthResponseError(Exception):
    def __init__(self, status=None, error=None):
        parts = []
        self.invalid_client_secret = False
        if type(status) is int:
            parts.append(f"HTTP {status}")
        if isinstance(error, dict):
            message = error.get("message")
            self.invalid_client_secret = (
                isinstance(message, str)
                and message.strip().rstrip(".").casefold()
                == "error validating client secret"
            )
            for key, label in (("code", "kod"), ("error_subcode", "underkod")):
                value = error.get(key)
                if type(value) is int and 0 <= value <= 9_999_999_999:
                    parts.append(f"{label} {value}")
            trace = error.get("fbtrace_id")
            if isinstance(trace, str) and re.fullmatch(r"[a-zA-Z0-9_-]{6,64}", trace):
                parts.append(f"Meta-referens {trace}")
        super().__init__(f" ({', '.join(parts)})" if parts else "")


class ReconnectMeta(WriteBlocked):
    """The saved personal authorization cannot be used."""


def configured():
    return bool(
        re.fullmatch(r"[0-9]+", os.getenv("META_MCP_APP_ID", ""))
        and os.getenv("META_MCP_APP_SECRET", "").strip()
        and re.fullmatch(r"[0-9]+", os.getenv("META_MCP_LOGIN_CONFIG_ID", ""))
    )


def oauth_settings():
    if not configured():
        raise WriteBlocked("Personlig Meta-anslutning är inte aktiverad i Viks ännu.")
    return {
        "app_id": os.environ["META_MCP_APP_ID"],
        "secret": os.environ["META_MCP_APP_SECRET"].strip(),
        "config_id": os.environ["META_MCP_LOGIN_CONFIG_ID"],
        "base_url": storage_config(storage_only=True)["base_url"],
    }


class MetaStore:
    def __init__(self):
        settings = storage_config(storage_only=True)
        key = hashlib.sha256(("viks-meta-grants-v1:" + settings["encryption"]).encode())
        self.crypto = Fernet(base64.urlsafe_b64encode(key.digest()))
        self.grants = connection_store().client.collection("viks_meta_grants")

    def save(self, owner, app_id, token, expires_at):
        data = {
            "app_id": app_id,
            "access_token": token,
            "expires_at": expires_at,
            "connection_id": secrets.token_hex(16),
        }
        self.grants.document(owner).set(
            {
                "encrypted": self.crypto.encrypt(json.dumps(data).encode()).decode(),
                "delete_after": datetime.fromtimestamp(expires_at, timezone.utc)
                + timedelta(days=1),
            }
        )

    def grant(self, owner):
        record = self.grants.document(owner).get().to_dict()
        if record is None:
            return None
        try:
            data = json.loads(self.crypto.decrypt(record["encrypted"].encode()))
            if data["expires_at"] <= time.time() + 60 or data["app_id"] != os.getenv(
                "META_MCP_APP_ID"
            ):
                raise ReconnectMeta(
                    "Meta-åtkomsten har gått ut. Anslut Meta igen i Viks."
                )
        except (InvalidToken, KeyError, TypeError, ValueError):
            raise ReconnectMeta(
                "Meta-åtkomsten kunde inte läsas. Anslut Meta igen i Viks."
            ) from None
        return data

    def disconnect(self, owner):
        self.grants.document(owner).delete()


@lru_cache(maxsize=1)
def store():
    return MetaStore()


def grant(owner):
    return store().grant(owner) if configured() else None


def proof(token, secret):
    return hmac.new(secret.encode(), token.encode(), hashlib.sha256).hexdigest()


def oauth_get(edge, params):
    # Meta documents GET for these OAuth endpoints. Keep credential-bearing URLs
    # out of HTTP request logging and never follow a redirect with those URLs.
    client = http.client.HTTPSConnection("graph.facebook.com", timeout=12)
    try:
        client.request("GET", f"/{VERSION}/{edge}?{urlencode(params)}")
        response = client.getresponse()
        try:
            data = json.loads(response.read(65536))
        except ValueError:
            data = None
        if response.status == 200 and isinstance(data, dict) and "error" not in data:
            return data
        raise MetaOAuthResponseError(
            response.status, data.get("error") if isinstance(data, dict) else None
        )
    except (OSError, http.client.HTTPException):
        raise MetaOAuthResponseError() from None
    finally:
        client.close()


def request_login_data(edge, params, error_message):
    try:
        return oauth_get(edge, params)
    except MetaOAuthResponseError as exc:
        if exc.invalid_client_secret:
            raise MetaConnectionError(
                f"Meta avvisade Viks apphemlighet{exc}. "
                "Viks administratör behöver kontrollera apphemligheten i Google Cloud."
            ) from None
        raise MetaConnectionError(f"{error_message}{exc}.") from None


def token_value(data):
    token = data.get("access_token")
    if not isinstance(token, str) or not re.fullmatch(r"[\x21-\x7e]{1,4096}", token):
        raise MetaConnectionError("Meta skickade ingen giltig användartoken.")
    return token


def finish_login(owner, code, settings):
    credentials = {"client_id": settings["app_id"], "client_secret": settings["secret"]}
    short_token = token_value(
        request_login_data(
            "oauth/access_token",
            {
                **credentials,
                "code": code,
                "redirect_uri": settings["base_url"] + CALLBACK,
            },
            "Meta kunde inte växla inloggningskoden mot en användartoken",
        )
    )
    long_token = token_value(
        request_login_data(
            "oauth/access_token",
            {
                **credentials,
                "grant_type": "fb_exchange_token",
                "fb_exchange_token": short_token,
            },
            "Meta kunde inte förlänga användartoken",
        )
    )
    data = request_login_data(
        "debug_token",
        {
            "input_token": long_token,
            "access_token": settings["app_id"] + "|" + settings["secret"],
        },
        "Meta kunde inte kontrollera den utfärdade användartoken",
    ).get("data")
    if (
        not isinstance(data, dict)
        or data.get("is_valid") is not True
        or str(data.get("app_id")) != settings["app_id"]
    ):
        raise MetaConnectionError(
            "Meta bekräftade inte att användartoken är giltig för Viks-appen."
        )
    if data.get("type") != "USER":
        raise MetaConnectionError(
            "Välj User access token i konfigurationen för Facebook Login for Business."
        )
    if (
        not isinstance(data.get("scopes"), list)
        or "ads_management" not in data["scopes"]
    ):
        raise MetaConnectionError(
            "Meta beviljade inte ads_management. Kontrollera Permissions i inloggningskonfigurationen och godkänn behörigheten hos Meta."
        )
    expires = data.get("expires_at")
    data_expires = data.get("data_access_expires_at")
    if type(data_expires) is int and data_expires > 0 and type(expires) is int:
        expires = min(expires, data_expires)
    now = time.time()
    if type(expires) is not int or expires <= now + 60:
        raise MetaConnectionError(
            "Meta gav ingen giltig utgångstid för användaråtkomsten. Starta en ny inloggning i Viks."
        )
    try:
        store().save(owner, settings["app_id"], long_token, expires)
    except Exception:
        raise MetaConnectionError(
            "Meta bekräftade åtkomsten, men Viks kunde inte spara den."
        ) from None


async def connect_page(request):
    from ads_mcp.connections import SESSION

    user, login = await browser_user(request)
    if login is not None:
        return login
    try:
        settings = oauth_settings()
        if request.headers.get("origin") != settings["base_url"]:
            return PlainTextResponse("Ogiltigt ursprung.", 403, headers=HEADERS)
        state = await run_in_threadpool(
            connection_store().issue,
            STATE_KIND,
            {
                "owner": user["owner"],
                "browser": digest({"browser": request.cookies[SESSION]}),
            },
        )
        query = urlencode(
            {
                "client_id": settings["app_id"],
                "redirect_uri": settings["base_url"] + CALLBACK,
                "state": state,
                "config_id": settings["config_id"],
                "response_type": "code",
                "override_default_response_type": "true",
            }
        )
        return RedirectResponse(
            f"https://www.facebook.com/{VERSION}/dialog/oauth?{query}",
            303,
            headers=HEADERS,
        )
    except Exception:
        return PlainTextResponse(
            "Meta-anslutningen kunde inte startas.", 503, headers=HEADERS
        )


async def callback_page(request):
    from ads_mcp.connections import SESSION, page

    user, login = await browser_user(request)
    if login is not None:
        return PlainTextResponse(
            "Logga in på Viks och starta om Meta-anslutningen från Min översikt.",
            401,
            headers=CALLBACK_HEADERS,
        )
    try:
        settings = oauth_settings()
        try:
            data = await run_in_threadpool(
                connection_store().consume,
                request.query_params.get("state", ""),
                STATE_KIND,
                request.cookies[SESSION],
            )
        except WriteBlocked:
            raise MetaConnectionError(
                "Inloggningsförsöket har gått ut, har redan använts eller startades i en annan Viks-session. Starta en ny inloggning från Min översikt."
            ) from None
        if data.get("owner") != user["owner"]:
            raise MetaConnectionError(
                "Anslutningen startades av en annan Viks-användare. Starta en ny inloggning från Min översikt."
            )
        code = request.query_params.get("code", "")
        error_code = request.query_params.get("error_code", "")
        if error_code == "1349048":
            raise MetaConnectionError(
                "Meta avvisade callback-adressen (kod 1349048). Kontrollera appdomänen och Valid OAuth Redirect URIs hos Meta."
            )
        if request.query_params.get("error") or error_code:
            detail = (
                f" (kod {error_code})"
                if re.fullmatch(r"[0-9]{1,10}", error_code)
                else ""
            )
            raise MetaConnectionError(f"Meta avbröt inloggningen{detail}.")
        if not 1 <= len(code) <= 8192:
            raise MetaConnectionError(
                "Meta skickade ingen inloggningskod. Starta en ny inloggning från Min översikt."
            )
        await run_in_threadpool(finish_login, user["owner"], code, settings)
    except MetaConnectionError as exc:
        message = str(exc)
        LOGGER.warning("Meta OAuth callback failed: %s", message)
    except Exception:
        LOGGER.warning(
            "Meta OAuth callback failed before authorization could be saved."
        )
        message = "Viks kunde inte slutföra Meta-anslutningen just nu. Starta en ny inloggning från Min översikt."
    else:
        return RedirectResponse("/mitt-konto#meta-konton", 303, headers=CALLBACK_HEADERS)
    response = page(
        f"<p>{escape(message)}</p>"
        '<a href="/mitt-konto#meta-konton">Till Min översikt</a>',
        400,
        title="Anslut Meta",
        user=user,
    )
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def register_meta_auth_routes(mcp):
    mcp.custom_route(CONNECT, methods=["POST"])(connect_page)
    mcp.custom_route(CALLBACK, methods=["GET"])(callback_page)
