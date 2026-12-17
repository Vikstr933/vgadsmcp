"""Build exact, account-scoped Meta creation and editing plans from pinned inputs."""

import json
import re
from datetime import datetime, timezone
from decimal import Decimal

from ads_mcp import (
    meta_ad_creatives as creatives,
    meta_ad_specs as specs,
    meta_catalog,
    meta_images,
    meta_reporting as reporting,
    meta_targeting as targeting,
    meta_tracking as tracking,
)
from ads_mcp.write_policy import WriteBlocked

CREATE_EDGES = {"campaign": "/campaigns", "adset": "/adsets", "ad": "/ads"}
CAMPAIGN_META = (
    "special_ad_categories,special_ad_category_country,bid_strategy,buying_type"
)
SET_META = "targeting,optimization_goal,destination_type,promoted_object,billing_event,start_time,end_time,dsa_payor,dsa_beneficiary"
LEVEL_FIELDS = {"campaign": CAMPAIGN_META, "adset": SET_META, "ad": "creative"}
OPTIMIZATION = {
    "OUTCOME_TRAFFIC": {"LINK_CLICKS", "LANDING_PAGE_VIEWS"},
    "OUTCOME_SALES": {
        "LINK_CLICKS",
        "LANDING_PAGE_VIEWS",
        "OFFSITE_CONVERSIONS",
    },
    "OUTCOME_LEADS": {"OFFSITE_CONVERSIONS"},
    "OUTCOME_AWARENESS": {"REACH", "IMPRESSIONS"},
}
ASSETS = {
    "pages": ("/promote_pages", "id,name"),
    "images": ("/adimages", "hash,name,width,height,status"),
    "pixels": ("/adspixels", "id,name"),
    "audiences": ("/customaudiences", "id,name,subtype"),
    "creatives": ("/adcreatives", "id,name"),
}


def scope(conn, level, entity_id, *, tracking_specs=False):
    fields = LEVEL_FIELDS[level]
    if tracking_specs:
        fields += ",tracking_specs"
    row = reporting.entity(
        conn, level, entity_id, extra_fields=fields
    )
    if row.get("configured_status") not in {"ACTIVE", "PAUSED"} or not row.get(
        "name"
    ):
        raise WriteBlocked(
            "Meta bekräftade inte att den valda annonsenheten är aktiv eller pausad."
        )
    if level == "adset":
        row["targeting"] = (
            targeting.writable(row["targeting"]) if "targeting" in row else {}
        )
    if level == "ad" and "creative" in row:
        row["creative"] = {"id": creatives.creative_id(row)}
    row.pop("effective_status", None)
    return row


def budget_fields(budget, account):
    if budget is None:
        return {}
    if budget.currency != account["currency"]:
        raise WriteBlocked("Budgetens valuta måste stämma med annonskontot.")
    minor = Decimal(budget.amount) * reporting.currency_offset(budget.currency)
    if minor <= 0 or minor != minor.to_integral_value():
        raise WriteBlocked(
            "Budgeten måste vara positiv och ha en giltig precision för valutan."
        )
    return {budget.period + "_budget": int(minor)}


def check_schedule(body):
    start = body.get("start_time")
    end = body.get("end_time")
    if start and datetime.fromisoformat(start) <= datetime.now(timezone.utc):
        raise WriteBlocked(
            "Starttiden har passerat. Förhandsgranska en ny starttid."
        )
    if end and datetime.fromisoformat(end) <= (
        datetime.fromisoformat(start) if start else datetime.now(timezone.utc)
    ):
        raise WriteBlocked(
            "Sluttiden måste vara efter starttiden och ligga framåt i tiden."
        )


def build_campaign(conn, account, spec):
    if spec.budget and spec.budget.period != "daily":
        raise WriteBlocked(
            "Välj dagsbudget för kampanjen eller livstidsbudget på annonsuppsättningen."
        )
    if len(set(spec.special_ad_categories)) != len(spec.special_ad_categories):
        raise WriteBlocked(
            "Varje särskild annonskategori får bara anges en gång."
        )
    if spec.special_ad_category_countries and not spec.special_ad_categories:
        raise WriteBlocked(
            "Länder för särskild annonskategori kräver en kategori."
        )
    budget = budget_fields(spec.budget, account)
    body = {
        "name": spec.name,
        "objective": spec.objective,
        "status": "PAUSED",
        "buying_type": "AUCTION",
        "special_ad_categories": spec.special_ad_categories,
        **budget,
    }
    if spec.special_ad_category_countries:
        body["special_ad_category_country"] = spec.special_ad_category_countries
    if budget:
        body["bid_strategy"] = "LOWEST_COST_WITHOUT_CAP"
    else:
        body["is_adset_budget_sharing_enabled"] = False
    return body, None, None, None


def build_set(conn, account, spec):
    parent = scope(conn, "campaign", spec.campaign_id)
    if parent.get("buying_type", "AUCTION") != "AUCTION":
        raise WriteBlocked(
            "Den nya annonsuppsättningen kräver en auktionskampanj."
        )
    objective = parent["objective"]
    if spec.optimization_goal not in OPTIMIZATION.get(objective, set()):
        raise WriteBlocked(
            "Optimeringsmålet måste vara kompatibelt med kampanjmålet."
        )
    if spec.optimization_goal == "OFFSITE_CONVERSIONS":
        if not spec.pixel_id or not spec.conversion_event:
            raise WriteBlocked(
                "Ange Meta-pixelns ID och konverteringshändelsen för webbkonverteringar."
            )
        if objective == "OUTCOME_LEADS" and spec.conversion_event not in {
            "LEAD",
            "COMPLETE_REGISTRATION",
            "CONTACT",
        }:
            raise WriteBlocked(
                "Välj en lead-händelse för den befintliga lead-kampanjen."
            )
    elif spec.pixel_id or spec.conversion_event:
        raise WriteBlocked(
            "Pixel och konverteringshändelse hör till optimering för webbkonverteringar."
        )
    parent_budget = any(
        reporting.provider_budget(parent.get(key))
        for key in ("daily_budget", "lifetime_budget")
    )
    if (
        parent_budget
        and parent.get("bid_strategy", "LOWEST_COST_WITHOUT_CAP")
        != "LOWEST_COST_WITHOUT_CAP"
    ):
        raise WriteBlocked(
            "Kampanjbudgeten använder en budstrategi som kräver egna inställningar."
        )
    if parent_budget == bool(spec.budget):
        raise WriteBlocked(
            "Ange annonsuppsättningens budget endast när kampanjen saknar egen budget."
        )
    if (
        spec.budget
        and spec.budget.period == "lifetime"
        and spec.end_time is None
    ):
        raise WriteBlocked(
            "En livstidsbudget på annonsuppsättningen kräver en sluttid."
        )
    body = {
        "name": spec.name,
        "campaign_id": spec.campaign_id,
        "status": "PAUSED",
        "optimization_goal": spec.optimization_goal,
        "billing_event": "IMPRESSIONS",
        "targeting": targeting.merge(
            {}, spec.targeting, spec.placements, creating=True
        ),
        **budget_fields(spec.budget, account),
    }
    if not parent_budget:
        body["bid_strategy"] = "LOWEST_COST_WITHOUT_CAP"
    if objective != "OUTCOME_AWARENESS":
        body["destination_type"] = "WEBSITE"
    if spec.pixel_id:
        body["promoted_object"] = {
            "pixel_id": spec.pixel_id,
            "custom_event_type": spec.conversion_event,
        }
    if spec.payer is not None:
        body.update(dsa_payor=spec.payer, dsa_beneficiary=spec.beneficiary)
    for key in ("start_time", "end_time"):
        value = getattr(spec, key)
        if value is not None:
            body[key] = value.isoformat()
    check_schedule(body)
    return body, "campaign", parent, None


def build_ad(conn, account, spec):
    parent = scope(conn, "adset", spec.ad_set_id)
    if spec.creative_id:
        creative = creatives.read(conn, spec.creative_id)
        content = {"creative_id": spec.creative_id}
    else:
        creative = None
        if parent.get("destination_type") not in (None, "WEBSITE"):
            raise WriteBlocked(
                "Annonsuppsättningen använder en annan destination än webbplats."
            )
        content = creatives.build(spec.website_creative, spec.name)
        if spec.website_creative.portrait_image_hash:
            creatives.require_ratios(
                conn,
                {
                    spec.website_creative.image_hash: (1, 1),
                    spec.website_creative.portrait_image_hash: (9, 16),
                },
            )
        if (
            spec.website_creative.portrait_image_hash
            or spec.website_creative.video
        ):
            creatives.validate_only(conn, content)
    body = {
        "name": spec.name,
        "adset_id": spec.ad_set_id,
        "status": "PAUSED",
        "creative": content,
    }
    if spec.website_pixel_id:
        if parent.get("destination_type") not in (None, "WEBSITE"):
            raise WriteBlocked("En webbplatspixel kräver en annons med webbplatsdestination.")
        body["tracking_specs"] = [tracking.website_spec(spec.website_pixel_id)]
    return body, "adset", parent, creative


BUILDERS = {"campaign": build_campaign, "adset": build_set, "ad": build_ad}


def list_assets(owner, account_id, asset_type, limit, cursor):
    conn = reporting.personal(owner, account_id)
    account = reporting.account(conn)
    edge, fields = ASSETS[asset_type]
    response = meta_images.graph(
        conn,
        "GET",
        edge,
        params={"fields": fields, **reporting.paging_params(limit, cursor)},
    )
    data = response.get("data")
    if not isinstance(data, list) or not all(
        isinstance(row, dict) for row in data
    ):
        raise WriteBlocked(
            "Meta returnerade ingen giltig lista med tillgångar."
        )
    paging = response.get("paging") or {}
    cursors = paging.get("cursors") or {}
    after = cursors.get("after") if paging.get("next") else None
    if paging.get("next") and (
        not isinstance(after, str) or not 1 <= len(after) <= 4096
    ):
        raise WriteBlocked("Meta angav en nästa sida utan giltig sidmarkör.")
    return {
        "account": account,
        "asset_type": asset_type,
        "items": [
            {key: row[key] for key in fields.split(",") if key in row}
            for row in data
        ],
        "next_cursor": after,
    }


def context(owner, account_id):
    from ads_mcp.meta_workflow import policy

    settings = policy()
    conn = reporting.personal(owner, account_id)
    return settings, conn, reporting.account(conn, require_write=True)


def base_change(conn, account, level, operation, label, reference):
    return {
        "customer_id": conn.account_id,
        "account": account,
        "level": level,
        "connection_id": conn.connection_id,
        "operation": operation,
        "object": {
            "id": reference.get("id"),
            "name": label,
            "level": level,
            "campaign_id": reference.get("campaign_id"),
            "adset_id": reference.get("adset_id"),
        },
    }


def preview_create(owner, account_id, level, spec, *, catalog_source=None):
    settings, conn, account = context(owner, account_id)
    if catalog_source:
        source_ad_id, expected_catalog, expected_set = catalog_source
        catalog_context = confirmed_catalog_ad(conn, source_ad_id, expected_catalog, expected_set)
        spec = specs.Ad(
            name=spec,
            ad_set_id=catalog_context["ad_set_id"],
            creative_id=catalog_context["creative_id"],
        )
    video = (
        spec.website_creative.video
        if level == "ad" and spec.website_creative
        else None
    )
    video_source = None
    if video:
        from ads_mcp.meta_drive import require_uploaded_video

        video_source = require_uploaded_video(
            owner, conn, video.upload_plan_id, video.video_id
        )
    return save_creation(settings, owner, conn, account, level, spec.name,
                         BUILDERS[level](conn, account, spec),
                         catalog_context=catalog_context if catalog_source else None,
                         video_source={**video_source, "upload_plan_id": video.upload_plan_id}
                         if video_source is not None else None)


def save_creation(settings, owner, conn, account, level, name, built, *,
                  duplicate_source=None, catalog_context=None, video_source=None):
    from ads_mcp.meta_workflow import save_plan

    body, parent_level, parent, creative = built
    change = base_change(conn, account, level, "create", name, body)
    if duplicate_source:
        change["duplicate_source"] = duplicate_source
    desired_images = creatives.image_hashes(body)
    asset_hashes = desired_images | creatives.image_hashes(creative)
    change.update(
        {
            "parent_level": parent_level,
            "baseline": parent,
            "source_creative": creative,
            "before": None,
            "after": body,
            "images": creatives.images(
                conn, asset_hashes, required=desired_images
            ),
        }
    )
    if catalog_context:
        change["catalog_source"] = catalog_context
    if video_source is not None:
        change["video_source"] = video_source
    if "tracking_specs" in body:
        tracking.validate_only(conn, serialize(body))
    return save_plan(settings, owner, change)


def confirmed_catalog_ad(conn, ad_id, catalog_id, product_set_id):
    refs = meta_catalog.ad_catalog_context(conn, ad_id)
    if refs["creative"].get("product_set_id") != product_set_id:
        raise WriteBlocked("Befintlig annons visar inte den valda produktuppsättningen på kreativmaterialet.")
    selected = meta_catalog.product_set(conn, product_set_id)
    if selected.get("catalog", {}).get("id") != catalog_id:
        raise WriteBlocked("Produktuppsättningen kunde inte knytas till den valda katalogen.")
    for scope in ("ad_set", "campaign"):
        reported = refs[scope].get("product_catalog_id")
        if reported and reported != catalog_id:
            raise WriteBlocked("Meta rapporterar olika kataloger för annonsen och kampanjen.")
    return {**refs, "product_set": selected}


def preview_catalog_ad(owner, account_id, ad_id, catalog_id, product_set_id, name):
    return preview_create(
        owner, account_id, "ad", name,
        catalog_source=(ad_id, catalog_id, product_set_id),
    )


def preview_targeting(
    owner, account_id, adset_id, audience, placements, disclosure=None
):
    from ads_mcp.meta_workflow import save_plan

    settings, conn, account = context(owner, account_id)
    row = scope(conn, "adset", adset_id)
    if not row.get("targeting"):
        raise WriteBlocked(
            "Meta visade ingen fullständig målgrupp att granska."
        )
    before = row["targeting"]
    after = targeting.merge(before, audience, placements)
    extra = (
        {
            "dsa_payor": disclosure.payer,
            "dsa_beneficiary": disclosure.beneficiary,
        }
        if disclosure
        else {}
    )
    if targeting.normalized(before) == targeting.normalized(after) and all(
        row.get(key) == value for key, value in extra.items()
    ):
        raise WriteBlocked(
            "Förslaget innehåller ingen förändring av målgrupp eller placering."
        )
    change = base_change(conn, account, "adset", "targeting", row["name"], row)
    change.update(
        {
            "baseline": row,
            "before": before,
            "after": after,
            "images": [],
            "disclosure": extra,
        }
    )
    return save_plan(settings, owner, change)


def preview_creative(owner, account_id, ad_id, spec):
    settings, conn, account = context(owner, account_id)
    row = scope(conn, "ad", ad_id)
    current = creatives.read(conn, creatives.creative_id(row))
    before, after = creatives.change_assets(current, spec)
    return save_creative_edit(
        settings, owner, conn, account, row, current, before, after
    )


def preview_add_website_pixel(owner, account_id, ad_id, pixel_id):
    from ads_mcp.meta_workflow import save_plan

    settings, conn, account = context(owner, account_id)
    row = scope(conn, "ad", ad_id, tracking_specs=True)
    existing = row.get("tracking_specs")
    after = {"tracking_specs": tracking.add_pixel(existing, pixel_id)}
    tracking.validate_only(conn, serialize(after), ad_id=ad_id)
    change = base_change(conn, account, "ad", "tracking", row["name"], row)
    change.update({
        "baseline": row,
        "before": {"tracking_specs": existing},
        "after": after,
        "images": [],
    })
    return save_plan(settings, owner, change)


def save_creative_edit(
    settings, owner, conn, account, row, current, before, after
):
    from ads_mcp.meta_workflow import save_plan

    desired_images = creatives.image_hashes(after)
    change = base_change(conn, account, "ad", "creative", row["name"], row)
    change.update(
        {
            "baseline": row,
            "source_creative": current,
            "before": before,
            "after": after,
            "replacement_creative_name": row["name"][:82] + " · Viks",
            "images": creatives.images(
                conn,
                creatives.image_hashes(before) | desired_images,
                required=desired_images,
            ),
        }
    )
    carousel_options = creatives.CAROUSEL_OPTIONS.keys() & after.keys()
    if carousel_options:
        try:
            creatives.validate_only(
                conn, {**after, "name": change["replacement_creative_name"]}
            )
        except WriteBlocked as exc:
            raise WriteBlocked(
                "Bildbytet kunde inte förhandsvalideras med "
                + ", ".join(sorted(carousel_options))
                + f". {exc}"
            ) from None
    return save_plan(settings, owner, change)


def ad_material(owner, account_id, ad_id):
    conn = reporting.personal(owner, account_id)
    account = reporting.account(conn)
    row = scope(conn, "ad", ad_id)
    creative = creatives.read(conn, creatives.creative_id(row))
    return {
        "account": account,
        "ad": row,
        "creative": creative,
        "carousel_image_copy_blockers": list(creatives.copy_blockers(
            creative, preserve_carousel_options=creatives.carousel_option_scope(creative)
        )),
    }


def ad_targeting(owner, account_id, adset_id):
    conn = reporting.personal(owner, account_id)
    return {
        "account": reporting.account(conn),
        "ad_set": scope(conn, "adset", adset_id),
    }


def serialize(payload):
    return {
        key: (
            json.dumps(value, ensure_ascii=False)
            if isinstance(value, (dict, list, bool))
            else str(value)
        )
        for key, value in payload.items()
    }


def review(change):
    before, after = change["before"], change["after"]
    if change["operation"] == "create":
        after = dict(after)
        for key in ("daily_budget", "lifetime_budget"):
            if key in after:
                after[key] = reporting.budget_amount(
                    after[key], change["account"]["currency"]
                )
    if change.get("disclosure"):
        before = {
            "targeting": before,
            **{
                key: change["baseline"].get(key) for key in change["disclosure"]
            },
        }
        after = {"targeting": after, **change["disclosure"]}
    baseline = change["baseline"]
    parent = (
        {
            "level": change["parent_level"],
            "id": baseline["id"],
            "name": baseline["name"],
            "configured_status": baseline["configured_status"],
        }
        if change["operation"] == "create" and baseline
        else None
    )
    return {
        "account": change["account"],
        "object": change["object"],
        "operation": change["operation"],
        "before": before,
        "after": after,
        "parent": parent,
        **({"duplicate_source": {k: change["duplicate_source"][k] for k in ("name", "id")}}
           if change.get("duplicate_source") else {}),
        "images": change["images"],
        **({"catalog_source": change["catalog_source"]} if change.get("catalog_source") else {}),
        **(
            {"video_source": change["video_source"]}
            if change.get("video_source")
            else {}
        ),
        "configured_status": (
            "PAUSED"
            if change["operation"] == "create"
            else baseline["configured_status"]
        ),
        **(
            {"selected_creative": change["source_creative"]}
            if change["operation"] == "create" and change.get("source_creative")
            else {}
        ),
        **(
            {"replacement_creative_name": change["replacement_creative_name"]}
            if change["operation"] == "creative"
            else {}
        ),
    }


def recheck(conn, change, *, owner=None):
    if original := change.get("duplicate_source"):
        from ads_mcp.meta_duplicate import source
        if original != source(conn, change["level"], original["id"]):
            raise WriteBlocked("Källan har ändrats. Granska en ny kopia.")
    if catalog_source := change.get("catalog_source"):
        selected = catalog_source["product_set"]
        actual = confirmed_catalog_ad(
            conn, catalog_source["ad_id"], selected["catalog"]["id"], selected["id"]
        )
        if actual != catalog_source:
            raise WriteBlocked("Annonsens katalogkoppling har ändrats. Granska ett nytt förslag.")
    baseline = change["baseline"]
    if baseline:
        level = change.get("parent_level") or change["level"]
        if scope(
            conn, level, str(baseline["id"]),
            tracking_specs=change["operation"] == "tracking",
        ) != baseline:
            raise WriteBlocked(
                "Objektet eller dess överordnade annonsenhet har ändrats. Skapa ett nytt förslag."
            )
    source = change.get("source_creative")
    if source and creatives.read(conn, str(source["id"])) != source:
        raise WriteBlocked(
            "Det befintliga kreativmaterialet har ändrats. Skapa ett nytt förslag."
        )
    creatives.images(conn, creatives.image_hashes(change["after"]))
    if video := change.get("video_source"):
        from ads_mcp.meta_drive import require_uploaded_video

        if owner is None:
            raise WriteBlocked(
                "Viks kunde inte verifiera videoförslagets ägare."
            )
        require_uploaded_video(
            owner, conn, video["upload_plan_id"], video["video_id"]
        )
    if change["operation"] == "create" and change["level"] == "adset":
        check_schedule(change["after"])


def apply(conn, change, send, record):
    op, level = change["operation"], change["level"]
    if op == "create":
        response = send(
            "create_object",
            edge=CREATE_EDGES[level],
            data=serialize(change["after"]),
        )
        record(created_object_id=response_id(response))
    elif op == "targeting":
        response = send(
            "update_targeting",
            object_id=str(change["object"]["id"]),
            data=serialize(
                {"targeting": change["after"], **change.get("disclosure", {})}
            ),
        )
        response_success(response)
    elif op == "tracking":
        response = send(
            "update_tracking",
            object_id=str(change["object"]["id"]),
            data=serialize(change["after"]),
        )
        response_success(response)
    else:
        response = send(
            "create_creative",
            edge="/adcreatives",
            data=serialize(
                {**change["after"], "name": change["replacement_creative_name"]}
            ),
        )
        new_id = response_id(response)
        record(created_creative_id=new_id)
        difference = next(creatives.replacement_differences(
            creatives.read(conn, new_id), change["after"]
        ), None)
        if difference:
            raise WriteBlocked(
                f"Meta visade ett annat värde för {difference['field']} i det nya kreativmaterialet."
            )
        recheck(conn, change)
        response = send(
            "attach_creative",
            object_id=str(change["object"]["id"]),
            data=serialize({"creative": {"creative_id": new_id}}),
        )
        response_success(response)


def response_id(response):
    entity_id = str(response.get("id") or "")
    if not re.fullmatch(meta_images.ACCOUNT_ID, entity_id):
        raise WriteBlocked(
            "Meta bekräftade inte ett ID för det skapade objektet."
        )
    return entity_id


def response_success(response):
    if response.get("success") is not True:
        raise WriteBlocked("Meta bekräftade inte att ändringen togs emot.")


def verify(conn, change, progress):
    op, level, body = change["operation"], change["level"], change["after"]
    entity_id = (
        progress.get("created_object_id")
        if op == "create"
        else str(change["object"]["id"])
    )
    if not entity_id:
        return verification_result(
            None,
            {},
            [creatives.field_difference("created_object_id", "Bekräftat Meta-ID", None)],
        )
    fields = LEVEL_FIELDS[level]
    if "tracking_specs" in body:
        fields += ",tracking_specs"
    row = reporting.entity(conn, level, entity_id, extra_fields=fields)
    expected_status = (
        "PAUSED" if op == "create" else change["baseline"]["configured_status"]
    )
    differences = list(
        creatives.differences(
            row.get("configured_status"), expected_status, "configured_status"
        )
    )
    if op == "create":
        differences.extend(created_object_differences(conn, row, body))
    elif op == "tracking":
        differences.extend(
            tracking.differences(row.get("tracking_specs"), body["tracking_specs"])
        )
    elif op == "targeting":
        differences.extend(
            targeting.differences(row.get("targeting"), body, change["before"])
        )
        for field, value in change.get("disclosure", {}).items():
            differences.extend(creatives.differences(row.get(field), value, field))
    else:
        new_creative = progress.get("created_creative_id")
        if not new_creative:
            differences.append(
                creatives.field_difference(
                    "created_creative_id", "Bekräftat Meta-ID", None
                )
            )
        else:
            differences.extend(
                creative_differences(conn, row, {"creative_id": new_creative}, body)
            )
    return verification_result(entity_id, row, differences)


def verification_result(entity_id, row, differences):
    return {
        "entity_id": entity_id,
        "configured_status": row.get("configured_status"),
        "effective_status": row.get("effective_status"),
        "matches_approved_value": not differences,
        **({"verification_differences": differences} if differences else {}),
    }


def created_object_differences(conn, row, body):
    for field in (
        "name", "campaign_id", "adset_id", "objective", "optimization_goal",
        "daily_budget", "lifetime_budget", "start_time", "end_time",
        "destination_type", "billing_event", "dsa_payor", "dsa_beneficiary",
        "special_ad_categories", "special_ad_category_country",
    ):
        if field not in body or (
            field == "special_ad_category_country" and not body[field]
        ):
            continue
        actual, expected = row.get(field), body[field]
        if field in {"campaign_id", "adset_id", "objective", "optimization_goal"}:
            actual = str(actual) if actual is not None else None
            expected = str(expected)
        elif field in {"daily_budget", "lifetime_budget"}:
            try:
                actual = reporting.provider_budget(actual)
            except WriteBlocked:
                yield creatives.field_difference(field, expected, actual)
                continue
        elif field in {"start_time", "end_time"}:
            try:
                if datetime.fromisoformat(actual) == datetime.fromisoformat(expected):
                    continue
            except (TypeError, ValueError):
                yield creatives.field_difference(field, expected, actual)
                continue
        elif field in {"special_ad_categories", "special_ad_category_country"}:
            actual = set(actual or [])
            if field == "special_ad_categories":
                actual.discard("NONE")
            actual = sorted(actual)
            expected = sorted(set(expected))
        yield from creatives.differences(actual, expected, field)

    if "targeting" in body:
        yield from targeting.differences(
            row.get("targeting"), body["targeting"], creating=True
        )
    if "promoted_object" in body:
        yield from creatives.differences(
            row.get("promoted_object"), body["promoted_object"], "promoted_object"
        )
    if "creative" in body:
        yield from creative_differences(conn, row, body["creative"])
    if "tracking_specs" in body:
        yield from tracking.differences(row.get("tracking_specs"), body["tracking_specs"])


def creative_differences(conn, row, expected, material=None):
    raw = row.get("creative")
    current_id = str((raw.get("id") if isinstance(raw, dict) else None) or "")
    if not re.fullmatch(meta_images.ACCOUNT_ID, current_id):
        yield creatives.field_difference(
            "creative.id",
            expected.get("creative_id", "Bekräftat Meta-ID"),
            current_id or None,
        )
        return
    expected_id = expected.get("creative_id")
    if expected_id:
        if current_id != expected_id:
            yield creatives.field_difference(
                "creative.id", expected_id, current_id
            )
            return
    else:
        material = expected
    if material is not None:
        actual = creatives.read(conn, current_id)
        if not expected_id and has_inline_name_suffix(
            actual.get("name"), material.get("name")
        ):
            actual = {**actual, "name": material["name"]}
        if expected_id:
            yield from creatives.replacement_differences(actual, material)
        else:
            yield from creatives.differences(actual, material, "creative")


def has_inline_name_suffix(actual, approved):
    """Recognize the dated internal name returned for an inline creative."""
    if not isinstance(actual, str) or not isinstance(approved, str) or not approved:
        return False
    suffix = r" [0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9a-f]{32}"
    return re.fullmatch(re.escape(approved) + suffix, actual) is not None
