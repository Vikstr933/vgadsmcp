"""Browser approval for an exact, member-owned Meta Ads change."""

import hmac
import json
import re
from html import escape

from starlette.concurrency import run_in_threadpool
from starlette.responses import RedirectResponse, Response

from ads_mcp import (
    meta_ad_batches as batches,
    meta_ad_creatives as creatives,
    meta_images,
    meta_reporting as reporting,
    meta_workflow as workflow,
)
from ads_mcp.connections import page
from ads_mcp.membership import posted
from ads_mcp.write_approval import browser_identity, confirmed, csrf_token
from ads_mcp.write_policy import WriteBlocked, digest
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
        + ("<p><strong>Kopia av</strong> " + display(review["duplicate_source"])
           + " · Endast valt objekt. Underliggande objekt kopieras inte.</p>"
           if review.get("duplicate_source") else "")
        + ("<p>Kontrollera valda områden och åldrar. Advantage+ och målgruppsbreddning kan nå fler personer än urvalet.</p>"
           if target.get("level") == "adset" else "")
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


def allow_review_images(response):
    header = "Content-Security-Policy"
    response.headers[header] = response.headers[header].replace(
        "img-src 'self'", "img-src 'self' https://*.fbcdn.net https://*.fbsbx.com"
    )
    return response


def render_batch_review(plans, pending, csrf):
    groups = {}
    for plan in plans:
        groups.setdefault(batches.ad_set(plan["change"]), []).append(plan)

    account = plans[0]["change"]["account"]
    campaign_id = batches.campaign_id(plans[0]["change"])
    kind = batches.action(plans[0]["change"])
    notice = {
        "create": "Granska annonserna och välj vilka Claude får skapa pausade. Aktivering kräver ett eget godkännande.",
        "activate": "<strong>Aktivera annonser · Pausad → Aktiv</strong><br>Aktivering kan starta leverans och annonskostnader. Annonser med samma budget delar på den.",
        "pause": "<strong>Pausa annonser · Aktiv → Pausad</strong><br>Pausen stoppar leveransen för valda annonser.",
    }[kind]
    status_labels = {
        "expired": "Utgånget", "approved": "Godkänd", "executing": "Pågår",
        "verified": "Verifierad", "failed": "Misslyckad",
        "unknown": "Avstämning krävs",
    }
    sections = []
    for (group_id, group_name), ads in groups.items():
        rows = []
        for plan in ads:
            plan_id = plan["id"]
            change = plan["change"]
            name = escape(change["object"]["name"])
            if kind != "create":
                name += " · " + escape(change["object"]["id"])
            if plan_id in pending:
                if kind == "activate":
                    activation = workflow.review(change)["activation"]
                    name += "<br>" + " · ".join(
                        f"{FIELD_LABEL[item['period']]} {display(item)} ({LEVEL_LABEL[item['level']]})"
                        for item in activation["budgets"]
                    )
                    if not activation["ads"][0]["would_enable_delivery"]:
                        name += " · Överordnat objekt är pausat"
                row = (
                    f'<label><input type="checkbox" name="plan_id" value="{plan_id}"> {name}</label>'
                    "<details><summary>Granska annons</summary>"
                    + render_review(change, plan_id)
                    + "</details>"
                )
            else:
                state = batches.plan_state(plan)
                row = f"{name} · {escape(status_labels.get(state, state))}"
            rows.append(f"<li>{row}</li>")
        sections.append(
            f"<fieldset><legend>{escape(group_name)} · {escape(group_id)}</legend>"
            f"<ul>{''.join(rows)}</ul></fieldset>"
        )
    items = "".join(sections)
    if pending:
        items = (
            f'<form class="meta-batch" method="post"><input type="hidden" name="csrf" value="{csrf}">'
            + items
            + '<label>Skriv Godkänn <input name="confirm" required autocomplete="off"></label> '
            + '<div class="batch-actions">'
            + '<button name="mode" value="selected">Godkänn valda</button> '
            + f'<button name="mode" value="all">Godkänn alla väntande ({len(pending)})</button>'
            + "</div></form>"
        )
    response = page(
        '<style>.meta-batch fieldset{margin:1rem 0;border:1px solid #d5e0d8;border-radius:12px}'
        '.meta-batch li{padding:.35rem 0;overflow-wrap:anywhere}'
        '.meta-batch details{margin:.25rem 0 .4rem;overflow:auto}'
        '.meta-batch .batch-actions{display:flex;flex-wrap:wrap;gap:.5rem;margin-top:.75rem}</style>'
        f"<p><strong>Annonskonto</strong> {escape(account['name'])} · {escape(account['id'])}<br>"
        f"<strong>Kampanj-ID</strong> {escape(campaign_id)}</p>"
        f"<p>{notice}</p>"
        + items,
        title="Granska Meta-annonser",
    )
    return allow_review_images(response)


async def batch_approval_page(request):
    owner, login = await browser_identity(request)
    if login is not None:
        return login
    title = "Granska Meta-annonser"
    try:
        settings = workflow.policy()
        store = workflow.MetaPlanStore(settings)
        batch, plans = await run_in_threadpool(
            batches.load, store, owner, request.path_params["batch_id"]
        )
        pending = [
            plan["id"] for plan in plans if batches.plan_state(plan) == "pending_approval"
        ]
        csrf = csrf_token(
            {**batch, "review_digest": digest({"batch": batch["review_digest"], "pending": pending})},
            settings.approval_secret,
        )
        if request.method == "GET":
            return render_batch_review(plans, pending, csrf)

        fields = await posted(
            request, max_bytes=2048, max_fields=batches.MAX_ADS + 3
        )
        proof = fields.get("csrf", [])
        if (
            len(proof) != 1
            or not hmac.compare_digest(proof[0].encode(), csrf.encode())
            or not confirmed(fields)
        ):
            raise WriteBlocked("Ladda om granskningen och skriv Godkänn för att bekräfta.")
        mode = fields.get("mode")
        selected = fields.get("plan_id", []) if mode == ["selected"] else pending
        if (
            mode not in (["all"], ["selected"])
            or not selected
            or len(set(selected)) != len(selected)
            or not set(selected).issubset(pending)
        ):
            raise WriteBlocked("Välj väntande annonser i den här granskningen.")
        members = [
            member for member in batch["manifest"]["members"] if member["id"] in selected
        ]
        await run_in_threadpool(store.approve_ad_plans, owner, members)
        again = (
            f'<p><a href="{batches.BATCH_PATH}/{batch["id"]}">Granska återstående annonser</a></p>'
            if len(selected) < len(pending)
            else ""
        )
        verb = {"create": "skapa dem pausade", "activate": "aktivera dem", "pause": "pausa dem"}[
            batches.action(plans[0]["change"])
        ]
        return page(
            f"<p>Godkända annonser: {len(selected)}. Gå tillbaka till Claude för att {verb}.</p>"
            + again,
            title="Meta-annonserna är godkända",
        )
    except WriteBlocked as exc:
        return page(f"<p>{escape(str(exc))}</p>", 409, title=title)
    except Exception:
        return page("<p>Granskningen kunde inte kontrolleras just nu.</p>", 503, title=title)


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
        return allow_review_images(response) if plan["change"].get("images") else response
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
        batches.BATCH_PATH + "/{batch_id}", methods=["GET", "POST"]
    )(batch_approval_page)
    mcp.custom_route(
        workflow.APPROVAL_PATH + "/{plan_id}", methods=["GET", "POST"]
    )(approval_page)
    mcp.custom_route(
        workflow.APPROVAL_PATH + "/{plan_id}/images/{image_hash}",
        methods=["GET"],
    )(review_image)
