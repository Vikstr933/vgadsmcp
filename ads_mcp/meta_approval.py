"""Browser approval for an exact, member-owned Meta Ads change."""

import hmac
import json
import re
from html import escape

from starlette.concurrency import run_in_threadpool
from starlette.responses import RedirectResponse, Response

from ads_mcp import (
    meta_ad_creatives as creatives,
    meta_images,
    meta_reporting as reporting,
    meta_workflow as workflow,
)
from ads_mcp.connections import page
from ads_mcp.membership import posted
from ads_mcp.write_approval import browser_identity, confirmed, csrf_token
from ads_mcp.write_policy import WriteBlocked
from ads_mcp.write_store import check_plan

LEVEL_LABEL = {
    "campaign": "Kampanj",
    "adset": "Annonsuppsättning",
    "ad": "Annons",
}
FIELD_LABEL = {
    "daily_budget": "Dagsbudget",
    "lifetime_budget": "Livstidsbudget",
    "status": "Status",
}
OPERATION_LABELS = {
    "create": "Skapa pausad",
    "targeting": "Ändra målgrupp eller placeringar",
    "creative": "Byt kreativmaterial",
    "tracking": "Lägg till webbplatspixel",
}
LABELS = {
    **FIELD_LABEL,
    "name": "Namn / rubrik",
    "objective": "Kampanjmål",
    "destination_type": "Destination",
    "optimization_goal": "Optimeringsmål",
    "buying_type": "Köptyp",
    "billing_event": "Debitering",
    "message": "Primärtext",
    "title": "Rubrik",
    "description": "Beskrivning",
    "link_description": "Beskrivning",
    "child_attachments": "Karusellkort",
    "image_hash": "Bildhash",
    "video_id": "Video-ID",
    "video_data": "Video",
    "hash": "Bildhash",
    "geo_locations": "Geografisk målgrupp",
    "countries": "Länder",
    "age_min": "Lägsta ålder",
    "age_max": "Högsta ålder",
    "genders": "Kön",
    "publisher_platforms": "Plattformar",
    "targeting": "Målgrupp och placeringar",
    "creative": "Kreativmaterial",
    "tracking_specs": "Spårningsinställningar",
    "fb_pixel": "Webbplatspixel",
    "page_id": "Facebook-sida",
    "link": "Landningssida",
    "start_time": "Starttid",
    "end_time": "Sluttid",
    "dsa_payor": "Betalare",
    "dsa_beneficiary": "Förmånstagare",
}


def display(value):
    if isinstance(value, dict) and {"amount", "currency"} <= value.keys():
        return escape(f"{value['amount']} {value['currency']}")
    if isinstance(value, (dict, list)):
        return (
            "<pre style='white-space:pre-wrap;overflow-wrap:anywhere'>"
            + escape(json.dumps(value, ensure_ascii=False, indent=2))
            + "</pre>"
        )
    if value is None:
        return "—"
    value = str(value)
    return escape({"ACTIVE": "Aktiv", "PAUSED": "Pausad"}.get(value, value))


def render_activation(activation):
    rows = []
    for level, items in (
        ("adset", activation["ad_sets"]),
        ("ad", activation["ads"]),
    ):
        for item in items:
            eligible = (
                "Ja, om Meta godkänner leverans"
                if item["would_enable_delivery"]
                else "Nej"
            )
            rows.append(
                f"<tr><th scope='row'>{LEVEL_LABEL[level]}: {escape(item['name'])} · {escape(item['id'])}</th>"
                f"<td>{display(item['configured_status'])}</td>"
                f"<td>{display(item['effective_status'])}</td><td>{eligible}</td></tr>"
            )
    budget_rows = "".join(
        f"<li>{LEVEL_LABEL[item['level']]}: {escape(item['name'])} · {escape(item['id'])} "
        f"· {FIELD_LABEL[item['period']]} {display(item)}"
        + (
            " · Delas av kampanjens annonsuppsättningar"
            if item["shared"]
            else ""
        )
        + "</li>"
        for item in activation["budgets"]
    )
    ancestors = "".join(
        f"<li>{LEVEL_LABEL[item['level']]}: {escape(item['name'])} · {escape(item['id'])} "
        f"· {display(item['configured_status'])}</li>"
        for item in activation["ancestors"]
    )
    return (
        "<h3>Budget</h3>"
        + (
            f"<ul>{budget_rows}</ul>"
            if budget_rows
            else "<p>Meta visade ingen budget för de här objekten.</p>"
        )
        + (
            f"<h3>Överordnade objekt</h3><ul>{ancestors}</ul>"
            if ancestors
            else ""
        )
        + "<h3>Berörda objekt</h3>"
        + (
            "<table><thead><tr><th>Objekt</th><th>Konfigurerad status nu</th>"
            "<th>Metas leveransstatus nu</th><th>Kan börja leverera</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table>"
            if rows
            else "<p>Inga underliggande annonser hittades.</p>"
        )
        + f"<p>{escape(activation['note'])}</p>"
    )


def differences(before, after, path=()):
    if before == after:
        return
    if isinstance(before, dict) and isinstance(after, dict):
        for key in dict.fromkeys((*before, *after)):
            yield from differences(
                before.get(key), after.get(key), (*path, LABELS.get(key, key))
            )
    elif (
        isinstance(before, list)
        and isinstance(after, list)
        and len(before) == len(after)
        and any(isinstance(item, dict) for item in before)
    ):
        for index, (old, new) in enumerate(zip(before, after, strict=True), 1):
            yield from differences(old, new, (*path, str(index)))
    else:
        yield " / ".join(path), before, after


def render_operation(review, plan_id):
    account, target = review["account"], review["object"]
    op = review["operation"]
    title = OPERATION_LABELS[op]
    target_label = LEVEL_LABEL[target["level"]]
    parent = review.get("parent")
    parent_text = (
        f"<p><strong>{LEVEL_LABEL[parent['level']]}</strong> {escape(parent['name'])} · {escape(parent['id'])}</p>"
        if parent
        else ""
    )
    details = (
        (
            (LABELS.get(key, key), None, value)
            for key, value in review["after"].items()
        )
        if op == "create"
        else differences(review["before"], review["after"])
    )
    rows = "".join(
        f"<tr><th scope='row'>{escape(label)}</th><td>{display(old)}</td><td>{display(new)}</td></tr>"
        for label, old, new in details
    )
    images = ""
    if review["images"]:
        images = "<h3>Bilder i granskningen</h3>" + "".join(
            f'<figure style="display:inline-block;margin:.5rem"><img style="max-width:180px;height:auto" '
            f'src="{workflow.APPROVAL_PATH}/{plan_id}/images/{escape(item["hash"], quote=True)}" '
            f'alt="{escape(item.get("name") or "Material från Meta", quote=True)}" loading="lazy">'
            f'<figcaption>{escape(item.get("name") or item["hash"])}<br>{escape(item["hash"])}</figcaption></figure>'
            for item in review["images"]
        )
    active = (
        "<p>Annonsenheten är aktiv. Ändringen kan påverka pågående leverans och Metas granskning.</p>"
        if review["configured_status"] == "ACTIVE"
        else ""
    )
    replacement = (
        f"<p>Viks skapar kreativmaterialet {escape(review['replacement_creative_name'])} "
        "och kopplar det till samma annons. Befintliga reaktioner kan höra till det tidigare inlägget.</p>"
        if op == "creative"
        else ""
    )
    existing = (
        "<details><summary>Befintligt kreativmaterial som används</summary>"
        + display(review["selected_creative"])
        + "</details>"
        if review.get("selected_creative")
        else ""
    )
    catalog_info = ""
    if source := review.get("catalog_source"):
        selected = source["product_set"]
        catalog_info = (
            "<p><strong>Katalog</strong> " + display(selected["catalog"])
            + " · <strong>Produktuppsättning</strong> " + display(selected["name"] if "name" in selected else selected["id"])
            + " · <strong>Källannons</strong> " + escape(source["ad_id"]) + "</p>"
        )
    video = review.get("video_source")
    video_text = (
        f"<p><strong>Video</strong> {escape(video['filename'])} · {escape(video['video_id'])}</p>"
        if video
        else ""
    )
    return (
        f"<h2>{title}</h2><p><strong>Annonskonto</strong> {escape(account['name'])} · {escape(account['id'])}</p>"
        f"<p><strong>{target_label}</strong> {escape(target['name'])}"
        + (f" · {escape(target['id'])}" if target["id"] else "")
        + f"</p><p><strong>Status</strong> {display(review['configured_status'])}</p>"
        + parent_text
        + active
        + replacement
        + video_text
        + catalog_info
        + "<table><thead><tr><th>Fält</th><th>Före</th><th>Efter</th></tr></thead>"
        + f"<tbody>{rows}</tbody></table>"
        + existing
        + images
    )


def render_catalog_product(review):
    catalog = review["catalog"]
    product = review["object"]
    return (
        "<h2>Rätta produkt i Meta-katalogen</h2>"
        f"<p><strong>Katalog</strong> {escape(catalog.get('name', ''))} · {escape(catalog['id'])}</p>"
        f"<p><strong>Produkt</strong> {escape(product['name'])} · {escape(product['id'])} "
        f"· SKU {escape(review['retailer_id'])}</p>"
        "<table><thead><tr><th>Fält</th><th>Före</th><th>Efter</th></tr></thead>"
        f"<tbody><tr><th scope='row'>{escape(LABELS.get(review['field'], review['field']))}</th>"
        f"<td>{display(review['before'])}</td><td>{display(review['after'])}</td>"
        "</tr></tbody></table>"
    )


def render_review(change, plan_id=""):
    review = workflow.review(change)
    if review.get("source_confirmation_required"):
        return render_catalog_product(review)
    if "operation" in review:
        return render_operation(review, plan_id)
    account, target = review["account"], review["object"]
    field = review["field"]
    activation = review.get("activation")
    impact = (
        "<p>Pausen påverkar även leveransen för underliggande annonser.</p>"
        if not activation and field == "status" and target["level"] != "ad"
        else ""
    )
    activation_text = (
        "<h2>Aktivera efter godkännande</h2>"
        "<p>Ändringen kan starta leverans och annonskostnader. Granska budgeten och vilka annonser det gäller.</p>"
        if activation
        else ""
    )
    return (
        activation_text
        + f"<p><strong>Annonskonto</strong> {escape(account['name'])} · {escape(account['id'])}</p>"
        f"<p><strong>{LEVEL_LABEL[target['level']]}</strong> {escape(target['name'])} · {escape(target['id'])}</p>"
        "<table><thead><tr><th>Fält</th><th>Före</th><th>Efter</th></tr></thead><tbody>"
        f"<tr><th scope='row'>{FIELD_LABEL[field]}</th><td>{display(review['before'])}</td>"
        f"<td>{display(review['after'])}</td></tr></tbody></table>"
        + impact
        + (render_activation(activation) if activation else "")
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
        plan = await run_in_threadpool(
            workflow.load_plan, store, owner, plan_id
        )
        check_plan(plan, owner)
        if plan["status"] != "pending_approval":
            raise WriteBlocked("Meta-förslaget har redan behandlats.")
        csrf = csrf_token(plan, settings.approval_secret)
        confirm_source = plan["change"].get("operation") == "catalog_product"
        if request.method == "POST":
            fields = await posted(request)
            proof = fields.get("csrf", [])
            if (
                len(proof) != 1
                or not hmac.compare_digest(proof[0].encode(), csrf.encode())
                or not confirmed(fields)
            ):
                raise WriteBlocked("Skriv Godkänn för att bekräfta förslaget.")
            if confirm_source and fields.get("native_source") != ["confirmed"]:
                raise WriteBlocked("Bekräfta att produktens original hanteras direkt i Meta.")
            await run_in_threadpool(
                store.transition,
                plan_id,
                "pending_approval",
                "approved",
                owner=owner,
            )
            return page(
                "<p>Förslaget är godkänt. Gå tillbaka till Claude för att genomföra ändringen.</p>",
                title="Meta-förslaget är godkänt",
            )
        source_checkbox = (
            '<p><label><input type="checkbox" name="native_source" value="confirmed" required> '
            'Jag har kontrollerat att produktens original hanteras direkt i Meta.</label></p>'
            if confirm_source else ""
        )
        response = page(
            "<section>"
            + render_review(plan["change"], plan_id)
            + f'<form method="post"><input type="hidden" name="csrf" value="{csrf}">'
            + source_checkbox
            + '<label>Skriv Godkänn <input name="confirm" required autocomplete="off"></label> '
            "<button>Godkänn förslaget</button></form></section>",
            title=title,
        )
        if plan["change"].get("images"):
            response.headers["Content-Security-Policy"] = response.headers[
                "Content-Security-Policy"
            ].replace(
                "img-src 'self'",
                "img-src 'self' https://*.fbcdn.net https://*.fbsbx.com",
            )
        return response
    except WriteBlocked as exc:
        return page(f"<p>{escape(str(exc))}</p>", 409, title=title)
    except Exception:
        return page(
            "<p>Meta-förslaget kunde inte kontrolleras just nu.</p>",
            503,
            title=title,
        )


async def review_image(request):
    headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
    owner, login = await browser_identity(request)
    if login is not None:
        return Response(status_code=401, headers=headers)
    plan_id, image_hash = (
        request.path_params["plan_id"],
        request.path_params["image_hash"],
    )
    try:
        if not re.fullmatch(meta_images.HASH, image_hash):
            raise WriteBlocked("Ogiltig bild.")
        store = workflow.MetaPlanStore(workflow.policy())
        plan = await run_in_threadpool(
            workflow.load_plan, store, owner, plan_id
        )
        check_plan(plan, owner)
        change = plan["change"]
        if plan["status"] != "pending_approval" or not any(
            row["hash"] == image_hash for row in change.get("images", [])
        ):
            raise WriteBlocked(
                "Bilden hör inte till det granskningsbara förslaget."
            )
        conn = await run_in_threadpool(
            reporting.personal, owner, change["customer_id"]
        )
        if conn.connection_id != change["connection_id"]:
            raise WriteBlocked("Meta-anslutningen har ändrats.")
        rows = await run_in_threadpool(
            creatives.images, conn, {image_hash}, include_url=True
        )
        url = creatives.preview_url(rows[0])
        if url:
            return RedirectResponse(url, status_code=302, headers=headers)
    except Exception:
        pass
    return Response(status_code=404, headers=headers)


def register_meta_approval_routes(mcp):
    mcp.custom_route(
        workflow.APPROVAL_PATH + "/{plan_id}", methods=["GET", "POST"]
    )(approval_page)
    mcp.custom_route(
        workflow.APPROVAL_PATH + "/{plan_id}/images/{image_hash}",
        methods=["GET"],
    )(review_image)
