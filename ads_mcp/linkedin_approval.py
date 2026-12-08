"""Owner-only browser review for LinkedIn. Approval itself performs no API write."""

import html
import json
import re
from urllib.parse import parse_qs, quote, urlsplit

from ads_mcp.linkedin_auth import connection_store
from ads_mcp.linkedin_client import LinkedInAPI

from starlette.concurrency import run_in_threadpool
from starlette.responses import HTMLResponse, PlainTextResponse

from ads_mcp.linkedin_workflow import LinkedInPlanStore, approval_policy
from ads_mcp.write_approval import (
    HEADERS,
    browser_identity,
    confirmed,
    csrf_token,
)
from ads_mcp.write_policy import WriteBlocked, digest
from ads_mcp.write_store import check_plan


async def linkedin_approval_page(request):
    try:
        policy = approval_policy()
        policy.require_writes()
    except Exception:
        return PlainTextResponse(
            "LinkedIn-godkännanden är avstängda.", 503, headers=HEADERS
        )
    owner, login = await browser_identity(request)
    if login is not None:
        return login
    try:
        plan_id = request.path_params["plan_id"]
        if not re.fullmatch(r"[a-f0-9]{32}", plan_id):
            raise WriteBlocked("Invalid plan.")
        store = LinkedInPlanStore(policy)
        plan = await run_in_threadpool(store.get, plan_id)
        check_plan(plan, owner)
        if plan["status"] != "pending_approval":
            raise WriteBlocked("Already handled.")
        expected = digest(
            {
                key: plan[key]
                for key in ("customer_id", "change", "snapshot", "review")
            }
        )
        if expected != plan["review_digest"]:
            raise WriteBlocked("Changed plan.")
        csrf = csrf_token(plan, policy.approval_secret)
        if request.method == "POST":
            if request.headers.get("origin") != policy.base_url:
                raise WriteBlocked("Invalid origin.")
            if (
                request.headers.get("content-type", "").split(";")[0]
                != "application/x-www-form-urlencoded"
            ):
                raise WriteBlocked("Invalid form.")
            body = b""
            async for chunk in request.stream():
                body += chunk
                if len(body) > 2048:
                    raise WriteBlocked("Form too large.")
            fields = parse_qs(body.decode())
            if fields.get("csrf") != [csrf] or not confirmed(fields):
                raise WriteBlocked("Invalid proof.")
            if plan["change"]["action"] == "create_campaign" and fields.get(
                "non_political"
            ) != ["yes"]:
                raise WriteBlocked(
                    "Advertiser political intent confirmation is required."
                )
            await run_in_threadpool(
                store.transition,
                plan_id,
                "pending_approval",
                "approved",
                owner=owner,
            )
            return HTMLResponse(
                '<!doctype html><html lang="sv"><meta charset="utf-8"><h1>LinkedIn-förslaget är godkänt</h1><p>Ingen annons har ändrats. Gå tillbaka till chatten och be om genomförande av exakt detta förslag.</p></html>',
                headers=HEADERS,
            )

        def block(value):
            return html.escape(json.dumps(value, ensure_ascii=False, indent=2))

        preview_html = ""
        headers = HEADERS.copy()
        if plan["change"]["action"] == "create_image_ad":

            def image_url():
                grant = connection_store().grant(plan["owner"])
                if grant["connection_id"] != plan["review"]["connection_id"]:
                    raise WriteBlocked("Connection changed.")
                ad = plan["change"]["creative"]
                image = LinkedInAPI(grant["access_token"]).request(
                    "GET", "images/" + quote(ad["image"], safe="")
                )[0]
                url = image.get("downloadUrl", "")
                parsed = urlsplit(url)
                if (
                    image.get("id") != ad["image"]
                    or image.get("status") != "AVAILABLE"
                    or image.get("owner")
                    != plan["snapshot"]["campaign"]["associatedEntity"]
                    or parsed.scheme != "https"
                    or parsed.netloc
                    not in ("media.licdn.com", "media.licdn-ei.com")
                ):
                    raise WriteBlocked("Image preview is unavailable.")
                return url

            url = await run_in_threadpool(image_url)
            headers[
                "Content-Security-Policy"
            ] += "; img-src https://media.licdn.com https://media.licdn-ei.com"
            ad = plan["change"]["creative"]
            preview_html = (
                f'<h2>{html.escape(ad["name"])}</h2><p>{html.escape(ad["commentary"])}</p>'
                f'<img style="max-width:100%" alt="Annonsbild" referrerpolicy="no-referrer" src="{html.escape(url, quote=True)}">'
                f'<h3>{html.escape(ad["headline"])}</h3><p>{html.escape(ad["call_to_action"])} · {html.escape(ad["landing_page"])}</p>'
            )
        if plan["change"]["action"] == "create_video_post_ad":
            video = plan["snapshot"]["video_post"]
            post = html.escape(video["post_url"], quote=True)
            preview_html = (
                f'<h2>Befintligt videoinlägg</h2><p><a href="{post}" rel="noreferrer">Öppna originalinlägget på LinkedIn</a></p>'
                f'<p>{html.escape(video["commentary"])}</p>'
            )
        account = html.escape(str(plan["customer_id"]))
        action = {
            "create_image_ad": "Skapa pausad bildannons",
            "create_video_post_ad": "Skapa utkast till annons från ett videoinlägg",
            "pause": "Pausa kampanj",
            "set_budget": "Ändra dagsbudget",
            "create_campaign": "Skapa pausad kampanj utan annonser",
        }[plan["change"]["action"]]
        political_confirmation = (
            "<p>LinkedIns verktyg får inte användas för att diskriminera utifrån personliga egenskaper som kön, ålder, ras eller etnicitet.</p>"
            '<label><input type="checkbox" name="non_political" value="yes" required>'
            "Jag bekräftar att detta inte är politisk reklam och att inga annonser i kampanjen är politiska enligt reglerna i de länder som målgruppen omfattar, inklusive EU.</label><br>"
            if plan["change"]["action"] == "create_campaign"
            else ""
        )
        return HTMLResponse(
            '<!doctype html><html lang="sv"><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            "<title>Granska LinkedIn-ändring</title><style>body{font:17px system-ui;max-width:900px;margin:2rem auto;padding:1rem}"
            "pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f1f4f8;padding:1rem}button,input{font:inherit;padding:.7rem}</style>"
            f"<h1>{action}</h1><p>LinkedIn-konto {account}</p>{preview_html}"
            "<p>Budgetändringar kan påverka pågående annonsering. Nya kampanjer skapas pausade. "
            "Förhandsgranskningen har kontrollerats lokalt, men LinkedIn har inte validerat någon skrivning ännu. "
            "Kontrollera konto, valuta, budget, bud, datum och inriktning.</p>"
            f'<h2>Före</h2><pre>{block(plan["snapshot"])}</pre>'
            f'<h2>Efter</h2><pre>{block(plan["review"]["proposed"])}</pre>'
            "<p>Den föreslagna ändringen visas ovan. Nya bildannonser skapas pausade och annonser från befintliga videoinlägg skapas som utkast. "
            "Vid avbrott kontrolleras utfallet före nya försök. Återställning av en budgetändring kräver ett nytt godkännande. "
            "En skapad kampanj lämnas pausad om du avstår från fortsättning.</p>"
            f'<form method="post"><input type="hidden" name="csrf" value="{csrf}">'
            f"{political_confirmation}"
            '<label>Skriv Godkänn <input name="confirm" required autocomplete="off" ></label>'
            "<button>Godkänn förslaget</button></form></html>",
            headers=headers,
        )
    except Exception:
        return PlainTextResponse(
            "Förslaget kan inte godkännas. Det saknas, har ändrats, behandlats eller gått ut. Ingen ändring har skickats till LinkedIn.",
            409,
            headers=HEADERS,
        )


def register_linkedin_approval_routes(mcp):
    mcp.custom_route("/linkedin/approvals/{plan_id}", methods=["GET", "POST"])(
        linkedin_approval_page
    )
