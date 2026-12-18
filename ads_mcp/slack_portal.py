"""Manage personal Slack workspace access in the Viks member portal."""

import html
import re
from urllib.parse import urlencode

from starlette.concurrency import run_in_threadpool
from starlette.responses import PlainTextResponse, RedirectResponse

from ads_mcp import slack, slack_auth
from ads_mcp.connections import SESSION, page
from ads_mcp.linkedin_auth import config, connection_store
from ads_mcp.membership import posted
from ads_mcp.write_approval import HEADERS, browser_user
from ads_mcp.write_policy import WriteBlocked, digest

PATH = "/slack"
HEAD = {**HEADERS, "Referrer-Policy": "no-referrer"}


def connect_form(team_id="", private=False, dm=False):
    binding = (
        f'<input type="hidden" name="team" value="{html.escape(team_id, quote=True)}">'
        if team_id else ""
    )
    label = "Anslut igen" if team_id else "Anslut en Slack-arbetsyta"
    private_checked = " checked" if private else ""
    dm_checked = " checked" if dm else ""
    return (
        '<form method="post" action="/slack/connect">'
        + binding
        + f'<p><label><input type="checkbox" name="private" value="yes"{private_checked}> '
          'Tillåt sökning i mina privata kanaler</label></p>'
        + f'<p><label><input type="checkbox" name="dm" value="yes"{dm_checked}> '
          'Tillåt läsning av DM-trådar via en meddelandelänk</label></p>'
        + f'<button type="submit">{label}</button></form>'
    )


def workspace_card(row):
    team = html.escape(row["id"], quote=True)
    name = html.escape(row.get("name") or row["id"])
    domain = html.escape(row.get("domain", ""))
    connected = row["status"] == "connected"
    status = "Ansluten" if connected else "Förnya åtkomst"
    description = ["Offentliga kanaler"] if connected else []
    if connected and row.get("private_channels"):
        description.append("privata kanaler")
    if connected and row.get("direct_messages"):
        description.append("DM via meddelandelänk")
    return (
        f'<section class="card"><h2>{name}</h2><p>{status}'
        + (f' · {domain}' if domain else "")
        + '</p>'
        + (f'<p>{", ".join(description)}</p>' if description else "")
        + '<details><summary>Hantera åtkomst</summary>'
        + connect_form(row["id"], row.get("private_channels", False), row.get("direct_messages", False))
        + '<form method="post" action="/slack/disconnect">'
          f'<input type="hidden" name="team" value="{team}">'
          '<button class="subtle" type="submit">Koppla bort från Viks</button></form>'
          '</details></section>'
    )


async def workspaces(request):
    user, login = await browser_user(request)
    if login is not None:
        return login
    if not slack_auth.configured():
        content = '<p>Slack är ännu inte aktiverat i Viks.</p>'
    else:
        try:
            rows = await run_in_threadpool(slack_auth.workspaces, user["owner"])
        except Exception:
            return page("<p>Arbetsytorna kunde inte läsas. Försök igen.</p>",
                        503, title="Slack-arbetsytor", user=user)
        content = (
            '<p>Logga in med ditt eget Slack-konto för varje arbetsyta. '
            'I Claude väljer du arbetsytan du vill läsa från.</p>'
            '<p>Offentliga kanaler ingår. Meddelanden du ber Claude hämta kan synas i din Claude-chatt.</p>'
            '<section class="card"><h2>Anslut en arbetsyta</h2>'
            + connect_form() + '</section>'
            + "".join(workspace_card(row) for row in rows)
        )
    response = page(content, title="Slack-arbetsytor", user=user)
    csp = response.headers["Content-Security-Policy"]
    response.headers["Content-Security-Policy"] = csp.replace("form-action 'self'", "form-action 'self' https://slack.com")
    return response


async def connect(request):
    user, login = await browser_user(request)
    if login is not None:
        return login
    try:
        fields = await posted(request)
        if set(fields) - {"team", "private", "dm"} or any(len(v) != 1 for v in fields.values()):
            raise WriteBlocked("Ogiltigt formulär.")
        team = slack_auth.team_key(fields["team"][0]) if "team" in fields else None
        scopes = set(slack.PUBLIC)
        if fields.get("private") == ["yes"]:
            scopes.update(slack.PRIVATE)
        if fields.get("dm") == ["yes"]:
            scopes.update(slack.DM)
        app_id = slack_auth.app_id()
        redirect = config(storage_only=True)["base_url"] + slack_auth.CALLBACK
        state = await run_in_threadpool(
            lambda: connection_store().issue(slack_auth.NONCE_KIND, {
                "owner": user["owner"], "team_id": team, "app_id": app_id,
                "browser": digest({"browser": request.cookies[SESSION]}),
                "scopes": sorted(scopes),
            })
        )
        params = {
            "client_id": app_id, "user_scope": ",".join(sorted(scopes)),
            "redirect_uri": redirect, "state": state,
        }
        if team:
            params["team"] = team
    except WriteBlocked as exc:
        return PlainTextResponse(str(exc), 400, headers=HEAD)
    except Exception:
        return PlainTextResponse("Slack-anslutningen kunde inte startas.", 503, headers=HEAD)
    return RedirectResponse("https://slack.com/oauth/v2/authorize?" + urlencode(params), 303, headers=HEAD)


async def callback(request):
    user, login = await browser_user(request)
    if login is not None:
        return PlainTextResponse("Logga in i Viks och börja om.", 401, headers=HEAD)
    try:
        nonce = request.query_params.get("state", "")
        intent = await run_in_threadpool(
            lambda: connection_store().consume(nonce, slack_auth.NONCE_KIND, request.cookies[SESSION])
        )
        code = request.query_params.get("code", "")
        if (
            intent["owner"] != user["owner"] or intent["app_id"] != slack_auth.app_id()
            or "error" in request.query_params or not re.fullmatch(r"[!-~]{1,2048}", code)
        ):
            raise ValueError()
    except Exception:
        return PlainTextResponse("Slack-inloggningen avbröts eller gick ut. Börja om från Min översikt.",
                                 400, headers=HEAD)
    try:
        await run_in_threadpool(slack_auth.finish, user["owner"], code, intent)
    except WriteBlocked as exc:
        return PlainTextResponse(str(exc), 400, headers=HEAD)
    except Exception:
        return PlainTextResponse("Slack-anslutningen kunde inte sparas.", 503, headers=HEAD)
    return RedirectResponse(PATH, 303, headers=HEAD)


async def disconnect(request):
    user, login = await browser_user(request)
    if login is not None:
        return login
    try:
        fields = await posted(request)
        if set(fields) != {"team"} or len(fields["team"]) != 1:
            raise WriteBlocked("Ogiltigt formulär.")
        await run_in_threadpool(slack_auth.disconnect, user["owner"], fields["team"][0])
    except WriteBlocked as exc:
        return PlainTextResponse(str(exc), 400, headers=HEAD)
    except Exception:
        return PlainTextResponse("Arbetsytan kunde inte kopplas bort. Försök igen.", 503, headers=HEAD)
    return RedirectResponse(PATH, 303, headers=HEAD)


def register(mcp):
    mcp.custom_route(PATH, methods=["GET"])(workspaces)
    mcp.custom_route(PATH + "/connect", methods=["POST"])(connect)
    mcp.custom_route(slack_auth.CALLBACK, methods=["GET"])(callback)
    mcp.custom_route(PATH + "/disconnect", methods=["POST"])(disconnect)
