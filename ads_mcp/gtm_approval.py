"""Review the exact GTM workspace draft as its signed-in owner."""

import hmac
import html
import json

from starlette.concurrency import run_in_threadpool

from ads_mcp import gtm_drafts, gtm_publish
from ads_mcp.connections import page
from ads_mcp.membership import posted
from ads_mcp.write_approval import browser_identity, confirmed, csrf_token
from ads_mcp.write_policy import WriteBlocked
from ads_mcp.write_store import check_plan


async def approval_page(request):
    owner, login = await browser_identity(request)
    if login is not None:
        return login
    title = "Granska GTM-utkast"
    try:
        settings = gtm_drafts.policy()
        store = gtm_drafts.GTMStore(settings)
        plan_id = request.path_params["plan_id"]
        plan = await run_in_threadpool(
            gtm_drafts.checked_plan, store, plan_id, owner
        )
        check_plan(plan, owner)
        if plan["status"] != "pending_approval":
            raise WriteBlocked("Förslaget har redan behandlats.")
        change = plan["change"]
        publishing = change.get("kind") == gtm_publish.KIND
        if publishing:
            title = "Granska GTM-publicering"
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
            if publishing:
                return page(
                    "<p>Publiceringen är godkänd. Gå tillbaka till Claude för att publicera och kontrollera den granskade versionen.</p>",
                    title="GTM-publicering godkänd",
                )
            return page(
                "<p>Förslaget är godkänt. Gå tillbaka till Claude och be om att skapa den granskade arbetsytan.</p>",
                title="GTM-utkast godkänt",
            )
        target = html.escape(
            f'{change["container"]["name"]} · {change["container"]["publicId"]} · {change["container_path"]}'
        )
        if publishing:
            return page(publication_review(change, target, csrf), title=title)
        edit = change.get("edit")
        tag_details = (
            "<p><strong>Befintlig tagg</strong> "
            + html.escape(
                f'{edit["tag_name"]} · ID {edit["tag_id"]} · version {edit["version_id"]}'
            )
            + "</p>"
            if edit
            else ""
        )
        summary = (
            "Granskade fält före och efter"
            if edit
            else "Exakta taggar, triggers och variabler"
        )
        contents = html.escape(
            json.dumps(change["changes"], ensure_ascii=False, indent=2)
        )
        return page(
            f'<section><p><strong>Container</strong> {target}</p><p><strong>Ny arbetsyta</strong> {html.escape(change["workspace_name"])}</p>{tag_details}'
            "<p>Förslaget skapar en ny arbetsyta för test i Tag Assistant. Publicering kräver ett separat godkännande.</p>"
            f"<details open><summary>{summary}</summary>"
            f'<pre class="draft-payload">{contents}</pre></details>'
            f'<form method="post"><input type="hidden" name="csrf" value="{csrf}">'
            '<label>Skriv Godkänn <input name="confirm" required autocomplete="off"></label> '
            "<button>Godkänn utkastet</button></form></section>",
            title=title,
        )
    except WriteBlocked as exc:
        return page(html.escape(str(exc)), 409, title=title)
    except Exception:
        return page(
            "Förslaget kunde inte kontrolleras just nu.", 503, title=title
        )


def publication_review(change, target, csrf):
    diff = change["diff"]
    before = html.escape(change["baseline"]["id"])
    after = html.escape(change["candidate"]["id"])
    version_url = html.escape(gtm_publish.safe_gtm_url(change["version_url"]), quote=True)
    labels = {"added": "Tillagd", "modified": "Ändrad", "removed": "Borttagen"}
    rows = []
    for item in diff["changes"]:
        name = item["after_name"] or item["before_name"] or item["id"]
        fields = ", ".join(item.get("changed_fields", [])) or "–"
        rows.append(
            f'<li><strong>{html.escape(name)}</strong> '
            f'({html.escape(item["kind"])} {html.escape(item["id"])}) · '
            f'{labels[item["change"]]} · {html.escape(fields)}</li>'
        )
    changes = (
        f"<p>Visar {len(rows)} av {diff['total']} ändrade objekt.</p>"
        + ("<ul>" + "".join(rows) + "</ul>" if rows else "")
    )
    return (
        f"<section><p><strong>Container</strong> {target}</p>"
        f"<p><strong>Live nu</strong> {before} · <strong>Ny liveversion</strong> {after}</p>"
        "<p>När förslaget genomförs börjar den sparade versionen gälla för hela containern.</p>"
        f'<p><a href="{version_url}" target="_blank" rel="noopener noreferrer">'
        "Öppna versionen i GTM för att granska konfigurationsvärdena</a></p>"
        f'<details open><summary>Ändrade objekt och fält</summary>{changes}</details>'
        f'<form method="post"><input type="hidden" name="csrf" value="{csrf}">'
        '<label>Skriv Godkänn <input name="confirm" required autocomplete="off"></label> '
        "<button>Godkänn publiceringen</button></form></section>"
    )


def register_gtm_approval_routes(mcp):
    mcp.custom_route("/gtm/approvals/{plan_id}", methods=["GET", "POST"])(
        approval_page
    )
