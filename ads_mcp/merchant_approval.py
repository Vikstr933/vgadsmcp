"""Browser review for the signed-in member's Merchant Center proposal."""

import hmac
import html
import json

from starlette.concurrency import run_in_threadpool

from ads_mcp import (
    merchant_sheets,
    merchant_shipping,
    merchant_workflow as workflow,
)
from ads_mcp.connections import page
from ads_mcp.membership import posted
from ads_mcp.write_approval import browser_identity, confirmed, csrf_token
from ads_mcp.write_policy import WriteBlocked
from ads_mcp.write_store import check_plan


def cell(value):
    if value is None:
        return "Saknas"
    if (
        isinstance(value, dict)
        and {"amountMicros", "currencyCode"} <= value.keys()
    ):
        from decimal import Decimal

        amount = Decimal(value["amountMicros"]) / 1_000_000
        return html.escape(f"{amount:f} {value['currencyCode']}")
    return html.escape(
        value
        if isinstance(value, str)
        else json.dumps(value, ensure_ascii=False)
    )


def new_shipping_html(shipping):
    delivery = shipping["delivery_time"]
    cutoff = delivery.get("cutoffTime")
    cutoff_display = (
        f"{cutoff['hour']:02d}.{cutoff['minute']:02d} · {cutoff['timeZone']}"
        if cutoff
        else "08.00 Pacific Time (Googles standard)"
    )
    labels = shipping["shipping_labels"]
    rows = (
        ("Fraktpris", shipping["after"]["flat_rate"]),
        (
            "Fri frakt vid ordervärde över",
            shipping["after"]["free_shipping_over"],
        ),
        (
            "Hantering",
            f"{delivery['minHandlingDays']}–{delivery['maxHandlingDays']} arbetsdagar",
        ),
        (
            "Transport",
            f"{delivery['minTransitDays']}–{delivery['maxTransitDays']} arbetsdagar",
        ),
        ("Sista ordertid", cutoff_display),
        (
            "Status efter ändringen",
            "Aktiv" if shipping["active"] else "Inaktiv",
        ),
    )
    existing = shipping["existing_services_in_country"]
    return (
        f"<h2>Ny frakttjänst · {cell(shipping['service_name'])}</h2>"
        f"<p>{cell(shipping['country'])} · {cell(shipping['currency'])}</p>"
        f"<p><strong>Produkter</strong> {cell(', '.join(labels) if labels else 'Alla berättigade produkter i landet, oavsett datakälla')}</p>"
        + (
            f"<p><strong>Befintliga frakttjänster i landet</strong> {cell(', '.join(entry['name'] for entry in existing))}</p>"
            if existing
            else ""
        )
        + "<table><thead><tr><th>Inställning</th><th>Nytt värde</th></tr></thead><tbody>"
        + "".join(
            f"<tr><th scope='row'>{label}</th><td>{cell(value)}</td></tr>"
            for label, value in rows
        )
        + "</tbody></table>"
    )


def review_html(change):
    account = change["account"]
    target = cell(account.get("accountName") or account["name"])
    summary = f"<p><strong>Konto</strong> {target} · {cell(change['customer_id'])}</p>"
    if change["action"] == "fetch":
        feed = change["feed"]
        return (
            summary
            + f"<p><strong>Datakälla</strong> {cell(feed.get('displayName'))} · {cell(feed['name'])}</p>"
            "<p>Google hämtar och bearbetar det befintliga flödet på nytt.</p>"
        )
    if change["action"] == "shipping":
        shipping = merchant_shipping.review(change["shipping"])
        if shipping.get("operation") == "create_service":
            return summary + new_shipping_html(shipping)
        labels = shipping["shipping_labels"]
        rows = (
            ("Fraktpris", "flat_rate"),
            ("Fri frakt vid ordervärde över", "free_shipping_over"),
        )
        return (
            summary
            + f"<p><strong>Frakttjänst</strong> {cell(shipping['service_name'])} · {cell(shipping['country'])} · {cell(shipping['currency'])}</p>"
            + f"<p><strong>Prisgrupp</strong> {cell(shipping['rate_group'] or 'Enda prisgruppen')}</p>"
            + f"<p><strong>Produkter</strong> {cell(', '.join(labels) if labels else 'Produkter utan annan matchande prisgrupp')}</p>"
            + "<table><thead><tr><th>Fält</th><th>Före</th><th>Efter</th></tr></thead><tbody>"
            + "".join(
                f"<tr><th scope='row'>{label}</th><td>{cell(shipping['before'][key])}</td>"
                f"<td>{cell(shipping['after'][key])}</td></tr>"
                for label, key in rows
            )
            + "</tbody></table>"
        )
    if change["action"] == "sheet_repair":
        sheet = merchant_sheets.review(change["sheet_repair"])
        return (
            summary
            + f"<p><strong>Datakälla</strong> {cell(sheet['data_source_name'] or sheet['data_source'])}</p>"
            + f"<p><strong>Produkt-ID</strong> {cell(sheet['offer_id'])} · {cell(sheet['feed_label'])} · {cell(sheet['language'])}</p>"
            + f"<p><strong>Kalkylblad</strong> {cell(sheet['spreadsheet_title'])} · {cell(sheet['tab'])} · {cell(sheet['cell'])}</p>"
            + "<table><thead><tr><th>Fält</th><th>Före</th><th>Efter</th></tr></thead><tbody>"
            + f"<tr><th scope='row'>{cell(sheet['attribute'])}</th><td>{cell(sheet['before'])}</td><td>{cell(sheet['after'])}</td></tr>"
            + "</tbody></table><p>Efter rättelsen kan du begära att Merchant Center hämtar källan igen.</p>"
        )
    for repair in change["repairs"]:
        summary += (
            f"<h2>Produkt {cell(repair['offer_id'])}</h2>"
            f"<p>{cell(repair['source'].get('displayName'))} · {cell(repair['source']['name'])}</p>"
            "<table><thead><tr><th>Fält</th><th>Före</th><th>Efter</th></tr></thead><tbody>"
            + "".join(
                f"<tr><th scope='row'>{cell(key)}</th>"
                f"<td>{cell(repair['before'][key])}</td><td>{cell(value)}</td></tr>"
                for key, value in repair["after"].items()
            )
            + "</tbody></table>"
        )
    return summary


async def approval_page(request):
    owner, login = await browser_identity(request)
    if login is not None:
        return login
    title = "Granska Merchant Center-förslag"
    try:
        settings = workflow.policy()
        store = workflow.MerchantStore(settings)
        plan_id = request.path_params["plan_id"]
        plan = await run_in_threadpool(
            workflow.checked_plan, store, owner, plan_id
        )
        check_plan(plan, owner)
        if plan["status"] != "pending_approval":
            raise WriteBlocked("Förslaget har redan behandlats.")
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
                "<p>Förslaget är godkänt. Gå tillbaka till Claude och be den köra ändringen.</p>",
                title="Merchant Center-förslaget är godkänt",
            )
        return page(
            "<section>"
            + review_html(plan["change"])
            + f'<form method="post"><input type="hidden" name="csrf" value="{csrf}">'
            '<label>Skriv Godkänn <input name="confirm" required autocomplete="off"></label> '
            "<button>Godkänn förslaget</button></form></section>",
            title=title,
        )
    except WriteBlocked as exc:
        return page(html.escape(str(exc)), 409, title=title)
    except Exception:
        return page(
            "Förslaget kunde inte kontrolleras just nu.", 503, title=title
        )


def register_merchant_approval_routes(mcp):
    mcp.custom_route("/merchant/approvals/{plan_id}", methods=["GET", "POST"])(
        approval_page
    )
