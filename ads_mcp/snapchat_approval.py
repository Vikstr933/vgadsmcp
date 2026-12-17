"""Browser-only Snapchat approval using the same identity and proof as Meta."""

import hmac
import json
from decimal import Decimal
from html import escape
from starlette.concurrency import run_in_threadpool
from ads_mcp import snapchat_workflow as workflow
from ads_mcp.connections import page
from ads_mcp.membership import posted
from ads_mcp.write_approval import browser_identity, confirmed, csrf_token
from ads_mcp.write_policy import WriteBlocked
from ads_mcp.write_store import check_plan


def render_review(change):
    review = workflow.review(change)
    acct = review["before"]["account"]
    kind = {
        "creative": "Annonsmaterial",
        "adsquad": "Annonsgrupp",
        "ad": "Annons",
        "campaign": "Kampanj",
    }[review["kind"]]
    target = review["before"].get(review["kind"], review["fields"])
    if "budget" in review:
        b = review["budget"]
        text = f'Dagsbudget {b["from"]} → {b["to"]} {b["currency"]} per dag'
    elif review["action"] == "pause":
        text = "Aktiv → Pausad"
    elif review["action"] == "activate":
        limits = []
        for item in review["budgets"]:
            level = "Kampanj" if item["level"] == "campaign" else "Annonsgrupp"
            period = "per dag" if item["field"] == "daily_budget_micro" else "totalt"
            limits.append(
                f'{level} {item["name"] or item["id"]} · {item["amount"]} {item["currency"]} {period}'
            )
        text = (
            "Pausad → Aktiv. Bara det valda objektets status ändras. "
            + review["delivery_warning"]
            + " "
            + " · ".join(limits)
        )
        if "affected_ads" in review:
            ads = review["affected_ads"]
            text += f" · Berörda aktiva annonser ({len(ads)}) " + ", ".join(
                f'{ad["name"] or "Annons"} ({ad["id"]})' for ad in ads
            )
    elif review["kind"] == "creative":
        text = "Skapa webbmaterial i Snapchat. Ingen annons skapas eller aktiveras."
    elif review["kind"] == "adsquad":
        fields = review["fields"]
        country = fields["targeting"]["geos"][0]["country_code"].upper()
        age = fields["targeting"]["demographics"][0]["min_age"]
        daily = Decimal(fields["daily_budget_micro"]) / 1000000
        text = (
            f'Skapa pausad i {review["before"]["campaign"]["name"]} · {country}, {age}+ · '
            f'{daily} {acct["currency"]} per dag · automatiska placeringar och bud · '
            f'optimering för svep · {fields["start_time"]} – {fields["end_time"]}'
        )
    else:
        text = "Skapa pausad"
    return (
        f'<p>{escape(str(acct.get("name")))} · {escape(acct["id"])}</p>'
        f'<h2>{kind} · {escape(str(target.get("name")))}</h2><p>{escape(text)}</p>'
        "<h3>Föreslagna värden</h3><pre>"
        + escape(json.dumps(review["fields"], ensure_ascii=False, indent=2))
        + "</pre>"
        "<h3>Underlag från Snapchat</h3><pre>"
        + escape(json.dumps(review["before"], ensure_ascii=False, indent=2))
        + "</pre>"
    )


async def approval_page(request):
    owner, login = await browser_identity(request)
    if login is not None:
        return login
    title = "Granska ändring i Snapchat Ads"
    try:
        settings = workflow.policy()
        store = workflow.SnapStore(settings)
        plan_id = request.path_params["plan_id"]
        plan = await run_in_threadpool(workflow.load, store, owner, plan_id)
        check_plan(plan, owner)
        if plan["status"] != "pending_approval":
            raise WriteBlocked("Snapchat-förslaget har redan behandlats.")
        csrf = csrf_token(plan, settings.approval_secret)
        if request.method == "POST":
            fields = await posted(request)
            proof = fields.get("csrf", [])
            if (
                len(proof) != 1
                or not hmac.compare_digest(proof[0].encode(), csrf.encode())
                or not confirmed(fields)
            ):
                raise WriteBlocked("Skriv Godkänn för att bekräfta förslaget.")
            await run_in_threadpool(
                store.transition,
                plan_id,
                "pending_approval",
                "approved",
                owner=owner,
            )
            return page(
                "<p>Förslaget är godkänt. Gå tillbaka till Claude för att genomföra ändringen.</p>",
                title="Snapchat-förslaget är godkänt",
            )
        response = page(
            "<section>"
            + render_review(plan["change"])
            + f'<form method="post"><input type="hidden" name="csrf" value="{csrf}">'
            '<label>Skriv Godkänn <input name="confirm" required autocomplete="off"></label> '
            "<button>Godkänn förslaget</button></form></section>",
            title=title,
        )
        return response
    except WriteBlocked as exc:
        return page(f"<p>{escape(str(exc))}</p>", 409, title=title)
    except Exception:
        return page(
            "<p>Snapchat-förslaget kunde inte kontrolleras just nu.</p>",
            503,
            title=title,
        )


def register(mcp):
    mcp.custom_route(workflow.APPROVAL_PATH + "/{plan_id}", methods=["GET", "POST"])(
        approval_page
    )
