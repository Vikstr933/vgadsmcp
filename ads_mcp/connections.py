"""Browser channel dashboard. The Google subject is shared with the MCP grant."""

import base64
import hashlib
import html
import json
import os
import re
import secrets
from concurrent.futures import ThreadPoolExecutor
from time import monotonic
from typing import NamedTuple
from urllib.parse import urlencode

import httpx
from cryptography.fernet import Fernet, InvalidToken
from google.api_core.exceptions import GoogleAPICallError
from google.ads.googleads.client import GoogleAdsClient
from google.ads.googleads.errors import GoogleAdsException
from google.auth.exceptions import GoogleAuthError
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse

from ads_mcp import snapchat, snapchat_auth, connection_health as health
from ads_mcp import google_grant, google_media, merchant_sheets, meta_auth, meta_images
from ads_mcp.membership import (
    ACCOUNT,
    ADMIN,
    ADMIN_HOME,
    MEMBERS,
    admin_page,
    membership_page,
    member_state,
    verified_user,
)
from ads_mcp.activity import PATH as ACTIVITY_PATH, activity_page, is_admin
from ads_mcp.linkedin_auth import DASHBOARD_TTL, config, connection_store
from ads_mcp.linkedin_client import LinkedInAPI
from ads_mcp.mcp_header_interceptor import MCPHeaderInterceptor
from ads_mcp.product_icons import PRODUCTS, product_icon
from ads_mcp.public_site import CONTACT_LINK
from ads_mcp.write_approval import HEADERS
from ads_mcp.write_policy import WriteBlocked, digest

HOME = "/anslutningar"
MERCHANT_CHECK = HOME + "/merchant/kontroll"
FLOW = "__Host-viks-dashboard-google"
SESSION = "__Host-viks-dashboard-session"
PREFIX = "viks.dashboard."
ADS = google_grant.ADS
CHANNEL_SCOPES = {
    "google": ADS,
    "gtm": google_grant.GTM_READ,
    "drive": google_grant.DRIVE_READ,
    "ga4": google_grant.GA4_READ,
    "gsc": google_grant.GSC_READ,
    "merchant": google_grant.MERCHANT,
    "gtm_edit": google_grant.GTM_EDIT,
    "gtm_preview": google_grant.GTM_VERSION_PREVIEW,
    "gtm_publish": google_grant.GTM_PUBLISH,
}
HEAD = {
    **HEADERS,
    "Referrer-Policy": "same-origin",
    "Content-Security-Policy": HEADERS["Content-Security-Policy"].replace(
        "style-src 'unsafe-inline'",
        "style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self'; connect-src 'self'",
    ),
}


def page(
    content,
    status=200,
    *,
    title="Anslutningar",
    user=None,
    landing=False,
    google_site_verification=None,
    meta_login=False,
    product_folder=False,
    admin=False,
):
    navigation = (
        '<a href="/mitt-konto">Min översikt</a>'
        if user
        else ('<a href="/anslutningar/google?till=/mitt-konto">Logga in</a>')
    )
    if is_admin(user):
        navigation += '<a href="/admin">Admin</a>'
    if user:
        navigation += '<form method="post" action="/logga-ut"><button class="subtle">Logga ut</button></form>'
    heading = "" if landing else f"<h1>{html.escape(title)}</h1>"
    verification = (
        '<meta name="google-site-verification" '
        f'content="{html.escape(google_site_verification, quote=True)}">'
        if google_site_verification
        else ""
    )
    headers = HEAD
    if meta_login:
        headers = {
            **HEAD,
            "Content-Security-Policy": HEAD["Content-Security-Policy"].replace(
                "form-action 'self'", "form-action 'self' https://www.facebook.com"
            ),
        }
    if (product_folder or title == "Anslutningar") and snapchat_auth.configured():
        headers = {
            **headers,
            "Content-Security-Policy": headers["Content-Security-Policy"].replace(
                "form-action 'self'", "form-action 'self' https://accounts.snapchat.com"
            ),
        }
    folder_assets = (
        '<link rel="stylesheet" href="/produktmapp.css"><script src="/produktmapp.js" defer></script>'
        if product_folder
        else ""
    )
    admin_styles = '<link rel="stylesheet" href="/admin.css">' if admin else ""
    return HTMLResponse(
        '<!doctype html><html lang="sv"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{html.escape(title)} · Viks Annonsverktyg</title>"
        '<link rel="icon" href="/favicon.ico"><link rel="stylesheet" href="/portal.css"><script src="/portal.js" defer></script>'
        + folder_assets
        + admin_styles
        + verification
        + '</head><body><a class="skip" href="#main">Hoppa till innehåll</a>'
        '<header><div class="shell top"><a class="brand" href="/">'
        '<span class="mark" aria-hidden="true">V</span>Viks Annonsverktyg</a>'
        f'<nav aria-label="Huvudmeny">{navigation}</nav></div></header>'
        f'<main class="shell" id="main">{heading}{content}</main>'
        '<footer class="shell"><a href="/privacy.html">Integritet</a>'
        f'<a href="/terms.html">Villkor</a>{CONTACT_LINK}</footer></body></html>',
        status,
        headers=headers,
    )


def cookie(response, key, value, *, max_age=600):
    response.set_cookie(
        key,
        value,
        max_age=max_age,
        secure=True,
        httponly=True,
        samesite="lax",
        path="/",
    )


def crypto():
    key = os.environ["GOOGLE_ADS_MCP_OAUTH_CLIENT_SECRET"]
    if not key:
        raise ValueError("Missing OAuth configuration")
    return Fernet(
        base64.urlsafe_b64encode(
            hashlib.sha256(("viks-dashboard-v1:" + key).encode()).digest()
        )
    )


async def google_start(request, *, sheet_ticket=None):
    from ads_mcp.admin_portal import NAVIGATION as ADMIN_NAVIGATION

    try:
        settings = config(storage_only=True)
        state = PREFIX + secrets.token_urlsafe(32)
        channel = request.query_params.get("kanal")
        linkedin_first = channel == "linkedin"
        if channel == "gtm_edit":
            channel = "gtm"
        scope = CHANNEL_SCOPES.get(channel)
        if channel == "gtm":
            scope += " " + google_grant.GTM_EDIT
        target = request.query_params.get("till", "")
        if (
            target
            not in (
                ACTIVITY_PATH,
                ACCOUNT,
                ADMIN,
                ADMIN_HOME,
                MEMBERS,
                MERCHANT_CHECK,
                "/slack",
            )
            and target not in ADMIN_NAVIGATION
            and not re.fullmatch(
                r"/(?:(?:(?:linkedin|gtm|merchant|meta|snapchat)/)?approvals/[a-f0-9]{32}|meta/(?:approval-batches|images/upload)/[a-f0-9]{32}|linkedin/(?:connect|images/upload)/[A-Za-z0-9_-]{43})",
                target,
            )
        ):
            target = HOME
        bound = None
        if sheet_ticket is not None:
            record = await run_in_threadpool(
                connection_store().peek,
                sheet_ticket,
                merchant_sheets.CONSENT_TICKET,
            )
            bound = record["owner"]
            channel = "merchant_sheets"
            linkedin_first = False
            scope = google_grant.MERCHANT_SHEETS
        elif scope:
            current = await run_in_threadpool(session, request)
            if (
                not current
                or await run_in_threadpool(member_state, current) != "active"
            ):
                return RedirectResponse(ACCOUNT, 303, headers=HEAD)
            bound = current["owner"]
            if channel != "google":
                target = ACCOUNT
        verifier = secrets.token_urlsafe(48)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
            .decode()
            .rstrip("=")
        )
        query = urlencode(
            {
                "client_id": os.environ["GOOGLE_ADS_MCP_OAUTH_CLIENT_ID"],
                "redirect_uri": settings["base_url"] + "/auth/callback",
                "response_type": "code",
                "scope": "openid email " + scope if scope else "openid email",
                "prompt": ("select_account consent" if bound else "select_account"),
                **({"access_type": "offline"} if bound else {}),
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        response = RedirectResponse(
            "https://accounts.google.com/o/oauth2/v2/auth?" + query,
            303,
            headers=HEAD,
        )
        cookie(
            response,
            FLOW,
            crypto()
            .encrypt(
                json.dumps(
                    [
                        state,
                        verifier,
                        linkedin_first,
                        target,
                        bound,
                        channel,
                        sheet_ticket,
                    ]
                ).encode()
            )
            .decode(),
        )
        return response
    except WriteBlocked:
        if sheet_ticket is not None:
            return page("Länken har gått ut. Be Claude öppna samma förslag igen.", 410)
        return page("Google-inloggningen kunde inte startas.", 503)
    except Exception:
        return page("Google-inloggningen kunde inte startas.", 503)


async def sheet_consent_start(request):
    return await google_start(request, sheet_ticket=request.path_params["ticket"])


class AccountList(list):
    incomplete = False


def google_accounts(credentials):
    client = GoogleAdsClient(
        credentials=credentials,
        developer_token=os.getenv("GOOGLE_ADS_DEVELOPER_TOKEN"),
        use_proto_plus=True,
    )
    service = client.get_service(
        "CustomerService", interceptors=[MCPHeaderInterceptor()]
    )
    ids = [
        item.removeprefix("customers/")
        for item in service.list_accessible_customers(timeout=12).resource_names
    ]
    if not ids:
        return []

    details = client.get_service(
        "GoogleAdsService", interceptors=[MCPHeaderInterceptor()]
    )
    deadline = monotonic() + 4

    def account_name(account_id):
        remaining = deadline - monotonic()
        if remaining <= 0:
            return ""
        try:
            rows = details.search(
                customer_id=account_id,
                query="SELECT customer.id, customer.descriptive_name, customer.manager FROM customer LIMIT 1",
                retry=None,
                timeout=remaining,
            )
            row = next(iter(rows), None)
            if row is not None and str(row.customer.id) == account_id:
                return (
                    row.customer.descriptive_name.strip(),
                    getattr(row.customer, "manager", False) is True,
                )
        except (GoogleAdsException, GoogleAPICallError, GoogleAuthError):
            pass
        return ""

    with ThreadPoolExecutor(max_workers=8) as pool:
        names = list(pool.map(account_name, ids))
    result = AccountList()
    seen = set(ids)
    for account_id, item in zip(ids, names):
        name, manager = item or ("", False)
        result.append((account_id, name + (" · MCC" if manager else "")))
        if not item:
            result.incomplete = True
        if not manager:
            continue
        remaining = deadline + 6 - monotonic()
        if remaining <= 0:
            result.incomplete = True
            continue
        try:
            rows = details.search(
                customer_id=account_id,
                query=(
                    "SELECT customer_client.id, customer_client.descriptive_name, customer_client.manager "
                    "FROM customer_client WHERE customer_client.level > 0 LIMIT 1001"
                ),
                retry=None,
                timeout=remaining,
            )
            for i, row in enumerate(rows):
                if i == 1000:
                    result.incomplete = True
                    break
                child = row.customer_client
                key = str(child.id)
                if key not in seen:
                    seen.add(key)
                    label = child.descriptive_name + (" · MCC" if child.manager else "")
                    result.append((key, f"{label} · via {account_id}"))
        except (GoogleAdsException, GoogleAPICallError, GoogleAuthError):
            result.incomplete = True
    return result


async def google_callback(request):
    try:
        flow = json.loads(
            crypto().decrypt(request.cookies.get(FLOW, "").encode(), ttl=600)
        )
        state, verifier, linkedin_first = flow[:3]
        target = flow[3] if len(flow) >= 4 else HOME
        bound = flow[4] if len(flow) >= 5 else None
        channel = flow[5] if len(flow) >= 6 else "google"
        sheet_ticket = flow[6] if len(flow) >= 7 else None
        if not secrets.compare_digest(
            state, request.query_params.get("state", "")
        ) or not request.query_params.get("code"):
            raise ValueError("Unverified login")
        settings = config(storage_only=True)
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
            exchange = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": os.environ["GOOGLE_ADS_MCP_OAUTH_CLIENT_ID"],
                    "client_secret": os.environ["GOOGLE_ADS_MCP_OAUTH_CLIENT_SECRET"],
                    "redirect_uri": settings["base_url"] + "/auth/callback",
                    "grant_type": "authorization_code",
                    "code": request.query_params["code"],
                    "code_verifier": verifier,
                },
            )
            exchange.raise_for_status()
            token = exchange.json()["access_token"]
            info = await client.get(
                "https://openidconnect.googleapis.com/v1/userinfo",
                headers={"Authorization": "Bearer " + token},
            )
            info.raise_for_status()
            user = info.json()
        identity = verified_user(user)
        owner = identity["owner"]
        if bound and bound != owner:
            raise WriteBlocked(
                "Välj samma Google-konto som du använder för ditt medlemskap."
            )
        state = await run_in_threadpool(member_state, identity, signup=True)
        if sheet_ticket is not None:
            from ads_mcp import merchant_workflow

            if not bound or state != "active":
                raise WriteBlocked(
                    "Ett aktivt Viks-konto krävs för att öppna förslaget."
                )
            proposal = await run_in_threadpool(
                merchant_workflow.finish_sheet_consent,
                owner,
                sheet_ticket,
                exchange.json(),
            )
            target = "/merchant/approvals/" + proposal["plan_id"]
        elif bound and state == "active":
            if channel in CHANNEL_SCOPES and channel != "google":
                await run_in_threadpool(
                    google_grant.save,
                    owner,
                    exchange.json(),
                    CHANNEL_SCOPES[channel],
                )
            else:
                await run_in_threadpool(google_grant.save, owner, exchange.json())
        snapshot = crypto().encrypt(json.dumps(identity).encode()).decode()
        sid = await run_in_threadpool(
            lambda: connection_store().issue("dashboard", {"snapshot": snapshot})
        )
        destination = (
            await run_in_threadpool(linkedin_link, owner)
            if linkedin_first and state == "active"
            else (target if state == "active" else ACCOUNT)
        )
        response = RedirectResponse(destination, 303, headers=HEAD)
        cookie(response, SESSION, sid, max_age=DASHBOARD_TTL)
    except WriteBlocked as exc:
        response = page(html.escape(str(exc)), 403)
    except Exception:
        response = page(
            '<p>Google-inloggningen avbröts eller hann gå ut.</p><a href="/anslutningar">Försök igen</a>',
            400,
        )
    response.delete_cookie(FLOW, path="/", secure=True, httponly=True, samesite="lax")
    return response


class DashboardCallback:
    """Dispatch only dashboard-prefixed state at the registered Google callback."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] == "http"
            and scope["path"] == "/auth/callback"
            and scope["method"] == "GET"
        ):
            request = Request(scope, receive)
            if request.query_params.get("state", "").startswith(PREFIX):
                response = await google_callback(request)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def session(request):
    sid = request.cookies.get(SESSION, "")
    if not re.fullmatch(r"[\w-]{43}", sid, re.ASCII):
        return None
    try:
        record = connection_store().peek(sid, "dashboard")
        return json.loads(
            crypto().decrypt(record["snapshot"].encode(), ttl=DASHBOARD_TTL)
        )
    except (WriteBlocked, InvalidToken):
        return None


class ChannelDetails(NamedTuple):
    label: str
    tone: str
    linked: bool
    content: str = ""


def inventory_status(has_items, content):
    return ChannelDetails(
        *health.LABELS["reachable" if has_items else "limited"], True, content
    )


def accounts_disclosure(rows, *, following="", expanded=False, google=False):
    attributes = ""
    if google:
        attributes = ' class="google-account-list" role="list"'
        if len(rows) > 7:
            attributes += ' tabindex="0" aria-label="Google Ads-konton"'
    listing = f"<ul{attributes}>" + "".join(f"<li>{row}</li>" for row in rows) + "</ul>"
    return (
        f'<details class="channel-accounts"{" open" if expanded else ""}>'
        f"<summary>Visa konton</summary>{listing}{following}</details>"
    )


def linkedin_details(owner, cursor):
    if len(cursor) > 4096:
        raise WriteBlocked("Invalid cursor")
    try:
        config()
        grant = connection_store().grant(owner)
    except WriteBlocked as exc:
        if "Connect LinkedIn first" in str(exc):
            return ChannelDetails("Ej anslutet", "neutral", False)
        if "expired" in str(exc):
            return ChannelDetails(*health.LABELS["reconnect_required"], True)
        return ChannelDetails("Status kunde inte hämtas", "warning", False)
    try:
        result = LinkedInAPI(grant["access_token"]).accounts(cursor or None, 100)
        rows = [
            html.escape(str(item.get("name", "")))
            + " · "
            + html.escape(str(item["id"]))
            for item in result["elements"]
        ]
        token = result.get("metadata", {}).get("nextPageToken")
        following = (
            '<a href="?'
            + html.escape(urlencode({"sida": token}), quote=True)
            + '#linkedin-konton">Nästa sida</a>'
            if token
            else ""
        )
        listing = (
            accounts_disclosure(rows, following=following, expanded=bool(cursor))
            if rows or following
            else "<p>Inga annonskonton hittades.</p>"
        )
        return inventory_status(bool(rows or following), listing)
    except Exception:
        return ChannelDetails(
            "Åtkomst sparad",
            "warning",
            True,
            "<p>Kontolistan kunde inte hämtas.</p>",
        )


def linkedin_link(owner):
    config()
    ticket = connection_store().issue("connect", {"owner": owner})
    return "/linkedin/connect/" + ticket


def snapchat_card(user):
    if not snapchat_auth.configured():
        return channel_card(
            "snapchat", ChannelDetails("Ej aktiverad", "neutral", False), ""
        )
    connect = '<form method="post" action="/snapchat/connect"><button>Anslut Snapchat Ads</button></form>'
    note = "<p>Snap ger läs- och skrivbehörighet. Varje ändring kräver ditt godkännande.</p>"
    try:
        token = snapchat_auth.grant(user["owner"])
        if not token:
            return channel_card(
                "snapchat",
                ChannelDetails("Ej anslutet", "neutral", False, note),
                connect,
            )
        rows = [
            f"{html.escape(a['name'] or '')} · {a['id']}"
            for a in snapchat.accounts(token)
        ]
        listing = (
            accounts_disclosure(rows) if rows else "<p>Inga annonskonton hittades.</p>"
        )
        info = inventory_status(bool(rows), listing + note)
    except Exception:
        info = ChannelDetails("Åtkomst kunde inte bekräftas", "warning", True, note)
    return channel_card(
        "snapchat", info, connect, connect.replace("Anslut Snapchat Ads", "Anslut igen")
    )


def meta_card(user, cursor):
    if not meta_auth.configured():
        return channel_card(
            "meta", ChannelDetails("Anslutning kommer snart", "neutral", False), ""
        )
    connect = f'<form method="post" action="{meta_auth.CONNECT}"><button>Anslut Meta</button></form>'
    renew = f'<form method="post" action="{meta_auth.CONNECT}"><button class="subtle">Anslut Meta igen</button></form>'
    try:
        conn = meta_images.personal_connection(user["owner"])
    except meta_auth.ReconnectMeta:
        return channel_card(
            "meta",
            ChannelDetails(*health.LABELS["reconnect_required"], True),
            connect,
            renew,
        )
    except Exception:
        return channel_card(
            "meta",
            ChannelDetails("Status kunde inte hämtas", "warning", False),
            connect,
        )
    if conn is None:
        return channel_card(
            "meta", ChannelDetails("Ej anslutet", "neutral", False), connect
        )
    try:
        result = meta_images.accounts(conn, cursor if len(cursor) <= 4096 else None)
    except Exception:
        info = ChannelDetails(
            "Åtkomst sparad", "warning", True, "<p>Kontolistan kunde inte hämtas.</p>"
        )
        return channel_card("meta", info, connect, renew)
    rows = [
        f"{html.escape(account['name'])} · {account['id']}"
        for account in result["accounts"]
    ]
    after = result.get("next_cursor")
    following = (
        '<a href="?'
        + html.escape(urlencode({"meta_sida": after}), quote=True)
        + '#meta-konton">Nästa sida</a>'
        if after
        else ""
    )
    listing = (
        accounts_disclosure(rows, following=following, expanded=bool(cursor))
        if rows or following
        else "<p>Inga annonskonton hittades.</p>"
    )
    return channel_card(
        "meta", inventory_status(bool(rows or following), listing), connect
    )


async def dashboard(request):
    try:
        user = await run_in_threadpool(session, request)
        if not user:
            return page(
                "<section><h2>Google Ads</h2><p>Välj samma Google-konto som du använder för vAds i Claude.</p>"
                '<a class="btn" href="/anslutningar/google?till=/mitt-konto">Öppna eller skapa Mitt konto</a></section>'
                "<section><h2>LinkedIn Ads</h2><p>Välj ditt Google-konto och fortsätt sedan till LinkedIn.</p>"
                '<a class="btn" href="/anslutningar/google?kanal=linkedin">Anslut LinkedIn</a></section>'
                '<small>Behöriga administratörer kan se användningsstatistik och felsökningsuppgifter. <a href="/privacy.html">Integritetspolicy</a></small>'
            )
        if await run_in_threadpool(member_state, user) != "active":
            return RedirectResponse(ACCOUNT, 303, headers=HEAD)
        if request.method == "POST":
            if request.headers.get("origin") != config(storage_only=True)["base_url"]:
                return page("Ogiltigt ursprung.", 403)
            destination = await run_in_threadpool(linkedin_link, user["owner"])
            return RedirectResponse(destination, 303, headers=HEAD)
        return page(
            "<p>Inloggad som "
            + html.escape(user["email"])
            + "</p>"
            + await channel_cards(user, request),
            title="Anslutningar",
            user=user,
            meta_login=meta_auth.configured(),
        )
    except Exception:
        return page(
            '<p>Anslutningen kunde inte öppnas just nu.</p><a href="/anslutningar">Tillbaka till anslutningar</a>',
            503,
        )


async def google_details(user):
    try:
        credentials = await run_in_threadpool(google_grant.credentials, user["owner"])
    except google_grant.GrantMissing:
        return ChannelDetails("Ej anslutet", "neutral", False)
    except Exception:
        return ChannelDetails("Status kunde inte hämtas", "warning", False)
    try:
        accounts = await run_in_threadpool(google_accounts, credentials)
    except Exception:
        return ChannelDetails(
            "Åtkomst sparad",
            "warning",
            True,
            "<p>Kontolistan kunde inte hämtas.</p>",
        )
    rows = [
        (
            f'<span class="google-account-name">{html.escape(name)}</span>'
            if name
            else ""
        )
        + f'<span class="google-account-id">{html.escape(account_id)}</span>'
        for account_id, name in accounts
    ]
    listing = (
        accounts_disclosure(rows, google=True)
        if rows
        else "<p>Inga direkt åtkomliga annonskonton hittades.</p>"
    )
    if getattr(accounts, "incomplete", False):
        listing += "<p>Vissa namn eller underkonton kunde inte hämtas. Testa igen.</p>"
        return ChannelDetails(*health.LABELS["limited"], True, listing)
    return inventory_status(bool(accounts), listing)


def channel_card(key, info, primary, secondary=""):
    title = PRODUCTS[key][0]
    state = next(
        (k for k, (label, _) in health.LABELS.items() if label == info.label), None
    )
    if info.label == "Kontrollerar…":
        state = "pending"
    if not state:
        state = "not_connected" if info.tone == "neutral" else "unavailable"
    if info.tone == "warning" and state == "unavailable":
        info = info._replace(label=health.LABELS[state][0], tone="error")
    if info.linked and key != "drive":
        if key in ("snapchat", "meta") and secondary:
            primary, secondary = secondary, ""
        primary = re.sub(r">(Anslut [^<]+|Förnya läsåtkomst)<", ">Anslut igen<", primary)
        secondary = (
            f'<form method="post" action="{HOME}/{key}/koppla-bort">'
            f'<button class="disconnect" aria-label="Koppla bort {title}">Koppla bort</button></form>'
        ) + secondary
    return (
        f'<section class="channel-card" id="{key}-konton" data-check="{state}" aria-labelledby="{key}-product">'
        '<div class="channel-card__heading">'
        + product_icon(key)
        + f'<h2 id="{key}-product">{title}</h2></div>'
        f'<div class="channel-card__body"><p class="channel-state channel-state--{info.tone}">{info.label}</p>{info.content}</div>'
        '<div class="channel-card__actions">'
        f'<div class="channel-card__primary">{primary}</div>'
        f'<div class="channel-card__secondary">{secondary}</div></div></section>'
    )


CHANNELS = (
    "google", "linkedin", "gtm", "ga4", "drive", "merchant", "gsc", "meta", "snapchat",
)


async def render_channel(key, user, request):
    if key == "google":
        return channel_card(
            key,
            await google_details(user),
            '<a class="btn" href="/anslutningar/google?kanal=google&amp;till=/mitt-konto">Anslut Google Ads</a>',
        )
    if key == "linkedin":
        info = await run_in_threadpool(
            linkedin_details, user["owner"], request.query_params.get("sida", "")[:4096]
        )
        return channel_card(
            key,
            info,
            '<form method="post" action="/anslutningar"><button>Anslut LinkedIn</button></form>',
        )
    if key == "meta":
        return await run_in_threadpool(
            meta_card, user, request.query_params.get("meta_sida", "")
        )
    if key == "snapchat":
        return await run_in_threadpool(snapchat_card, user)
    if key == "gtm":
        return await run_in_threadpool(gtm_card, user["owner"])
    return await run_in_threadpool(read_card, user["owner"], key)


async def channel_probe(request):
    from ads_mcp import admin_state

    key = request.path_params["channel"]
    if (
        key not in CHANNELS
        or request.headers.get("origin") != config(storage_only=True)["base_url"]
    ):
        return HTMLResponse("", 403, headers=HEAD)
    user = await run_in_threadpool(session, request)
    if not user or await run_in_threadpool(member_state, user) != "active":
        return HTMLResponse("", 401, headers=HEAD)
    try:
        card = await render_channel(key, user, request)
    except Exception:
        return HTMLResponse("", 503, headers=HEAD)
    state = re.search(r'data-check="([a-z_]+)"', card)[1]
    product = "google_ads" if key == "google" else key
    if state not in ("unchecked", "not_connected"):
        await admin_state.record_best_effort(
            admin_state.record_connection_checks,
            user["owner"],
            {"checks": {product: {"read": {"result": state}}}},
        )
    return HTMLResponse(card, headers=HEAD)


async def channel_cards(user, request, *, product_folder=False):
    import asyncio

    if product_folder:
        cards = "".join(
            channel_card(
                key,
                ChannelDetails("Kontrollerar…", "neutral", False),
                '<a href="/anslutningar">Visa anslutningar</a>',
            )
            for key in CHANNELS
        )
    else:
        cards = "".join(
            await asyncio.gather(
                *(render_channel(key, user, request) for key in CHANNELS)
            )
        )
    if product_folder:
        cards = (
            '<div class="product-folder" data-product-folder role="region" aria-label="Plattformar">'
            '<div class="product-folder__stage" hidden>'
            '<div class="product-folder__back" aria-hidden="true"></div>'
            '<button type="button" class="product-folder__front" aria-expanded="false" '
            'aria-controls="viks-product-folder-choices">'
            '<span class="product-folder__title">Plattformar</span>'
            '<span class="product-folder__count"></span></button>'
            '<div id="viks-product-folder-choices" class="product-folder__choices" inert '
            'role="group" aria-label="Välj plattform"></div></div>'
            '<div class="grid channels-grid product-folder__panels">'
            '<p class="product-folder__hint" hidden>Välj en plattform i mappen.</p>'
            + cards
            + "</div></div>"
        )
    else:
        cards = '<div class="grid channels-grid">' + cards + "</div>"
    from ads_mcp import slack_auth

    slack_card = (
        '<section class="card"><h2>Slack</h2><p>Sök i dina anslutna kundarbetsytor via Claude.</p>'
        '<a class="btn" href="/slack">Hantera Slack-arbetsytor</a></section>'
        if slack_auth.configured() else ""
    )
    return (
        cards
        + slack_card
        + '<small class="channel-trademarks">Google Ads, Google Tag Manager, Google Analytics, Google Drive, Google Search Console och Merchant Center är varumärken som tillhör Google LLC. '
        "LinkedIn är ett varumärke som tillhör LinkedIn Corporation och dess närstående bolag.</small>"
    )


def verified_google(owner, channel, status):
    from ads_mcp import merchant
    from ads_mcp.tools.status import safe_check, gtm_access

    items = []

    def probe():
        if channel == "gtm":
            return gtm_access(owner, google_grant.GTM_READ, None)
        if channel == "merchant":
            with merchant.session(owner, read_only=True) as client:
                data = merchant.list_accounts(client, page_size=100)
                items.extend(
                    str(x.get("accountName", "")) + " · " + x["name"].split("/")[-1]
                    for x in data.get("accounts", [])
                )
                return {
                    "result": "reachable",
                    "has_visible_accounts": bool(items),
                    "partial": bool(data.get("nextPageToken")),
                }
        read, labels = health.google_inventory(owner, CHANNEL_SCOPES[channel])
        items.extend(labels)
        return read

    read = safe_check(probe)
    label, tone = health.LABELS[health.signal(read)]
    body = status.content
    if items:
        body += accounts_disclosure([html.escape(x) for x in items])
    if read.get("partial"):
        body += "<p>Fler konton finns. Sökningen gäller visade konton.</p>"
    return ChannelDetails(label, tone, True, body)


def read_card(owner, channel):
    merchant_links = ""
    try:
        linked = google_grant.grant_ref(owner, CHANNEL_SCOPES[channel]).get().exists
        status = ChannelDetails(
            *health.LABELS["unchecked" if linked else "not_connected"], linked
        )
        if channel == "gsc":
            status = status._replace(
                content="<p>Analysera organiska sökningar och kontrollera indexeringen av landningssidor.</p>"
            )
        if channel == "merchant":
            status = status._replace(
                content="<p>Felsök produktfel och granska rättningar i Claude.</p>"
            )
            if linked:
                sheet_linked = (
                    google_grant.grant_ref(owner, google_grant.MERCHANT_SHEETS)
                    .get()
                    .exists
                )
                sheet_action = (
                    f'<form method="post" action="{HOME}/merchant_sheets/koppla-bort">'
                    '<button class="subtle">Koppla bort Google Sheets</button></form>'
                    if sheet_linked
                    else ""
                )
                merchant_links = sheet_action
        if channel == "drive" and linked:
            listed = "".join(
                f'<li>{html.escape(row.get("name"))} <button name="remove" value="{html.escape(row.id, quote=True)}">Koppla från mappen</button></li>'
                for row in google_media.folders(owner).stream()
            )
            status = status._replace(
                content=(
                    f'<form method="post" action="/anslutningar/drive-mappar"><ul>{listed}</ul></form>'
                    '<form method="post" action="/anslutningar/drive-mappar"><label>Kundens mapplänk (kan också skickas i Claude) <input type="url" required name="link"></label><button>Koppla mapp</button></form>'
                )
            )
        elif channel == "drive":
            status = status._replace(
                content="<p>Google ber om läsåtkomst till din Drive. I Viks väljer du vilka kundmappar Claude får läsa.</p>"
            )
    except Exception:
        status = ChannelDetails("Status kunde inte hämtas", "warning", False)
    if status.linked and channel != "drive":
        status = verified_google(owner, channel, status)
    action = "Förnya läsåtkomst" if status.linked else "Anslut " + PRODUCTS[channel][0]
    return channel_card(
        channel,
        status,
        f'<a class="btn" href="/anslutningar/google?kanal={channel}">{action}</a>',
        merchant_links,
    )


async def merchant_connection_page(request):
    from ads_mcp import merchant

    title = "Kontrollera Merchant Center"
    user = await run_in_threadpool(session, request)
    if not user:
        return RedirectResponse(
            HOME + "/google?" + urlencode({"till": MERCHANT_CHECK}),
            303,
            headers=HEAD,
        )
    if await run_in_threadpool(member_state, user) != "active":
        return RedirectResponse(ACCOUNT, 303, headers=HEAD)
    try:
        result = await run_in_threadpool(merchant.check_connection, user["owner"])
        if result["result"] == "reachable":
            message = (
                "Merchant API fungerar. Google hittar Merchant Center-konton för ditt konto."
                if result["has_visible_accounts"]
                else "Merchant API fungerar. Google visar inga Merchant Center-konton för ditt konto."
            )
        else:
            message = result["message"]
    except WriteBlocked as exc:
        message = str(exc)
    return page(
        f"<p>{html.escape(message)}</p>"
        f'<a href="{ACCOUNT}">Tillbaka till Min översikt</a>',
        title=title,
        user=user,
    )


async def manage_drive_folders(request):
    user = await run_in_threadpool(session, request)
    if not user or await run_in_threadpool(member_state, user) != "active":
        return RedirectResponse(ACCOUNT, 303, headers=HEAD)
    if request.method == "GET":
        card = await run_in_threadpool(read_card, user["owner"], "drive")
        return page(card, title="Drive-mappar i Viks", user=user)
    if request.headers.get("origin") != config(storage_only=True)["base_url"]:
        return page("Ogiltigt ursprung.", 403)
    form = await request.form()
    try:
        if "remove" in form:
            root = str(form["remove"])
            if not re.fullmatch(google_media.FILE_ID, root):
                raise WriteBlocked("Ogiltigt mapp-ID.")
            await run_in_threadpool(
                lambda: google_media.folders(user["owner"]).document(root).delete()
            )
        else:
            await run_in_threadpool(
                google_media.link_folder,
                user["owner"],
                str(form.get("link", "")).strip(),
            )
    except WriteBlocked as exc:
        return page(html.escape(str(exc)), 400, user=user)
    return RedirectResponse(HOME + "/drive-mappar", 303, headers=HEAD)


def gtm_card(owner):
    try:
        linked = google_grant.grant_ref(owner, google_grant.GTM_READ).get().exists
        edit_linked = google_grant.grant_ref(owner, google_grant.GTM_EDIT).get().exists
    except Exception:
        status = ChannelDetails("Status kunde inte hämtas", "warning", False)
        linked = edit_linked = False
    else:
        connected = linked or edit_linked
        status = ChannelDetails(
            "Anslutet" if connected else "Ej anslutet",
            "good" if connected else "neutral",
            connected,
        )
    if linked:
        status = verified_google(owner, "gtm", status)
    elif edit_linked:
        status = ChannelDetails(*health.LABELS["limited"], True)
    if not linked or not edit_linked:
        note = (
            "Anslut igen för läsning och utkast."
            if status.linked
            else "Läsning och utkast ingår i samma anslutning."
        )
        status = status._replace(content=f"<p>{note} Publicering sker i GTM.</p>")
        if status.linked and status.tone == "good":
            status = ChannelDetails(*health.LABELS["limited"], True, status.content)
    return channel_card(
        "gtm",
        status,
        '<a class="btn" href="/anslutningar/google?kanal=gtm">Anslut GTM</a>',
    )


async def disconnect_channel(request):
    if request.headers.get("origin") != config(storage_only=True)["base_url"]:
        return page("Ogiltigt ursprung.", 403)
    channel = request.path_params["channel"]
    if channel not in (
        "google",
        "linkedin",
        "ga4",
        "gsc",
        "gtm",
        "merchant",
        "merchant_sheets",
        "meta",
        "snapchat",
    ):
        return page("Okänd produkt.", 404)
    try:
        user = await run_in_threadpool(session, request)
        if not user or await run_in_threadpool(member_state, user) != "active":
            return RedirectResponse(ACCOUNT, 303, headers=HEAD)
        if channel == "linkedin":
            await run_in_threadpool(connection_store().disconnect, user["owner"])
        elif channel == "snapchat":
            await run_in_threadpool(
                lambda: snapchat_auth.document(user["owner"]).delete()
            )
        elif channel == "meta":
            await run_in_threadpool(meta_auth.store().disconnect, user["owner"])
        else:
            scopes = [
                (
                    google_grant.MERCHANT_SHEETS
                    if channel == "merchant_sheets"
                    else CHANNEL_SCOPES[channel]
                )
            ]
            if channel == "gtm":
                scopes.extend(
                    (google_grant.GTM_EDIT, google_grant.GTM_VERSION_PREVIEW, google_grant.GTM_PUBLISH)
                )
            if channel == "merchant":
                scopes.append(google_grant.MERCHANT_SHEETS)
            await run_in_threadpool(google_grant.disconnect, user["owner"], scopes)
    except Exception:
        return page(
            '<p>Produkten kunde inte kopplas bort. Försök igen.</p><a href="/mitt-konto">Min översikt</a>',
            503,
        )
    return RedirectResponse(ACCOUNT, 303, headers=HEAD)


def claude_setup():
    address = html.escape(config(storage_only=True)["base_url"] + "/mcp", quote=True)
    return (
        '<section id="claude"><h2>Anslut i Claude</h2>'
        "<p>Lägg till Viks Annonsverktyg en gång i Claude. Samma adress fungerar för Google Ads, LinkedIn Ads och Google Tag Manager.</p>"
        '<label for="mcp-address">Anslutningsadress</label><div class="copy">'
        f'<input id="mcp-address" value="{address}" readonly>'
        '<button type="button" id="copy-address" hidden>Kopiera adress</button></div><div id="copy-status" role="status"></div>'
        "<ol><li>Öppna <strong>Customize → Connectors</strong> i Claude och lägg till en anpassad webbanslutning.</li>"
        "<li>Ange namnet Viks Annonsverktyg och klistra in adressen.</li>"
        "<li>Logga in med samma Google-konto som här. Aktivera anslutningen i chatten för att använda dina anslutna produkter.</li></ol>"
        '<a href="https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp">Claude: guide för att lägga till en anslutning</a></section>'
    )


async def logout(request):
    if request.headers.get("origin") != config(storage_only=True)["base_url"]:
        return page("Ogiltigt ursprung.", 403)
    sid = request.cookies.get(SESSION)
    if sid:
        try:
            await run_in_threadpool(connection_store().consume, sid, "dashboard")
        except WriteBlocked:
            pass
    response = RedirectResponse("/", 303, headers=HEAD)
    response.delete_cookie(
        SESSION, path="/", secure=True, httponly=True, samesite="lax"
    )
    return response


def register_dashboard(mcp):
    for path in (ACCOUNT, ADMIN):
        mcp.custom_route(path, methods=["GET", "POST"])(membership_page)
    for path in (ADMIN_HOME, MEMBERS):
        mcp.custom_route(path, methods=["GET"])(admin_page)
    mcp.custom_route("/logga-ut", methods=["POST"])(logout)
    mcp.custom_route(ACTIVITY_PATH, methods=["GET"])(activity_page)
    mcp.custom_route(HOME + "/{channel}/kontrollera", methods=["POST"])(channel_probe)
    mcp.custom_route(HOME, methods=["GET", "POST"])(dashboard)
    mcp.custom_route(HOME + "/drive-mappar", methods=["GET", "POST"])(
        manage_drive_folders
    )
    mcp.custom_route(HOME + "/{channel}/koppla-bort", methods=["POST"])(
        disconnect_channel
    )
    mcp.custom_route(MERCHANT_CHECK, methods=["GET"])(merchant_connection_page)
    mcp.custom_route(merchant_sheets.CONSENT_PATH + "/{ticket}", methods=["GET"])(
        sheet_consent_start
    )
    mcp.custom_route(HOME + "/google", methods=["GET"])(google_start)
