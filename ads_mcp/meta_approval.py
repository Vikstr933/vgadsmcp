"""Browser approval for an exact, member-owned Meta Ads change."""

import hmac
from html import escape

from starlette.concurrency import run_in_threadpool

from ads_mcp import meta_workflow as workflow
from ads_mcp.connections import page
from ads_mcp.membership import posted
from ads_mcp.write_approval import browser_identity, confirmed, csrf_token
from ads_mcp.write_policy import WriteBlocked
from ads_mcp.write_store import check_plan

LEVEL_LABEL = {"campaign": "Kampanj", "adset": "Annonsuppsättning", "ad": "Annons"}
FIELD_LABEL = {
    "daily_budget": "Dagsbudget",
    "lifetime_budget": "Livstidsbudget",
    "status": "Status",
}


def display(value):
    if isinstance(value, dict):
        return escape(f"{value['amount']} {value['currency']}")
    return escape({"ACTIVE": "Aktiv", "PAUSED": "Pausad"}.get(value, value))


def render_review(change):
    review = workflow.review(change)
    account, target = review["account"], review["object"]
    field = review["field"]
    impact = (
        "<p>Pausen påverkar även leveransen för underliggande annonser.</p>"
        if field == "status" and target["level"] != "ad"
        else ""
    )
    return (
        f"<p><strong>Annonskonto</strong> {escape(account['name'])} · {escape(account['id'])}</p>"
        f"<p><strong>{LEVEL_LABEL[target['level']]}</strong> {escape(target['name'])} · {escape(target['id'])}</p>"
        "<table><thead><tr><th>Fält</th><th>Före</th><th>Efter</th></tr></thead><tbody>"
        f"<tr><th scope='row'>{FIELD_LABEL[field]}</th><td>{display(review['before'])}</td>"
        f"<td>{display(review['after'])}</td></tr></tbody></table>" + impact
    )


async def approval_page(request):
    owner, login = await browser_identity(request)
    if login is not None:
        return login
    title = "Granska ändring i Meta Ads"
    try:
        settings = workflow.policy()
        store = workflow.MetaPlanStore(settings)
        plan_id = request.path_params["plan_id"]
        plan = await run_in_threadpool(workflow.load_plan, store, owner, plan_id)
        check_plan(plan, owner)
        if plan["status"] != "pending_approval":
            raise WriteBlocked("Meta-förslaget har redan behandlats.")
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
                store.transition, plan_id, "pending_approval", "approved", owner=owner
            )
            return page(
                "<p>Förslaget är godkänt. Gå tillbaka till Claude för att genomföra ändringen.</p>",
                title="Meta-förslaget är godkänt",
            )
        return page(
            "<section>"
            + render_review(plan["change"])
            + f'<form method="post"><input type="hidden" name="csrf" value="{csrf}">'
            '<label>Skriv Godkänn <input name="confirm" required autocomplete="off"></label> '
            "<button>Godkänn förslaget</button></form></section>",
            title=title,
        )
    except WriteBlocked as exc:
        return page(f"<p>{escape(str(exc))}</p>", 409, title=title)
    except Exception:
        return page(
            "<p>Meta-förslaget kunde inte kontrolleras just nu.</p>", 503, title=title
        )


def register_meta_approval_routes(mcp):
    mcp.custom_route(workflow.APPROVAL_PATH + "/{plan_id}", methods=["GET", "POST"])(
        approval_page
    )
