"""Single-entity, allowlisted Meta copies via the ordinary paused creation path."""

from datetime import datetime, timezone

from pydantic import ValidationError

from ads_mcp import meta_ad_editor as editor, meta_ad_specs as specs
from ads_mcp import meta_reporting as reporting, meta_targeting as targeting
from ads_mcp.write_policy import WriteBlocked


def budget(row, currency):
    values = []
    for period in ("daily", "lifetime"):
        minor = reporting.provider_budget(row.get(period + "_budget"))
        if minor:
            values.append(specs.Budget(
                amount=reporting.budget_amount(minor, currency)["amount"],
                currency=currency, period=period,
            ))
    if len(values) > 1:
        raise WriteBlocked("Källans budgettyp är oklar.")
    return values[0] if values else None


def source(conn, level, entity_id):
    row = editor.scope(conn, level, entity_id, tracking_specs=level == "ad")
    if level == "adset":
        extra = reporting.entity(conn, level, entity_id, extra_fields="bid_strategy,bid_amount")
        row.update({k: extra[k] for k in ("bid_strategy", "bid_amount") if k in extra})
    return row


def build(conn, account, level, row, name, parent, start, end):
    if level != "adset" and (start or end):
        raise WriteBlocked("Datum kan bara anges för annonsuppsättningar.")
    if level == "ad":
        pixels, complete = reporting.website_pixel_ids(row.get("tracking_specs"))
        if not complete or len(pixels) > 1:
            raise WriteBlocked("Källannonsens spårning kan inte kopieras säkert.")
        spec = specs.Ad(name=name, ad_set_id=parent or row["adset_id"],
                        creative_id=row["creative"]["id"], website_pixel_id=next(iter(pixels), None))
        built = editor.build_ad(conn, account, spec)
        if row["tracking_specs"]:
            built[0]["tracking_specs"] = row["tracking_specs"]
        return built

    if row.get("bid_strategy") not in (None, "LOWEST_COST_WITHOUT_CAP") or row.get("bid_amount"):
        raise WriteBlocked("Källans budstrategi kräver en egen granskning.")
    amount = budget(row, account["currency"])
    if level == "campaign":
        if parent or row.get("buying_type") != "AUCTION" or not isinstance(row.get("special_ad_categories"), list):
            raise WriteBlocked("Välj en auktionskampanj med bekräftad annonskategori och utan överordnat ID.")
        spec = specs.Campaign(
            name=name, objective=row["objective"], budget=amount,
            special_ad_categories=[v for v in row["special_ad_categories"] if v != "NONE"],
            special_ad_category_countries=row.get("special_ad_category_country") or [],
        )
        return editor.build_campaign(conn, account, spec)

    geo = row["targeting"].get("geo_locations") or {}
    promoted = row.get("promoted_object") or {}
    if (not (geo.get("countries") or geo.get("cities"))
            or row.get("billing_event") != "IMPRESSIONS"
            or set(promoted) - {"pixel_id", "custom_event_type"}):
        raise WriteBlocked("Källans geografi, debitering eller optimering stöds inte för kopiering.")
    if not start and row.get("start_time"):
        old = datetime.fromisoformat(row["start_time"])
        if old > datetime.now(timezone.utc):
            start = old
    spec = specs.AdSet(
        name=name, campaign_id=parent or row["campaign_id"], budget=amount,
        optimization_goal=row["optimization_goal"], start_time=start,
        end_time=end or row.get("end_time"), payer=row.get("dsa_payor"),
        beneficiary=row.get("dsa_beneficiary"), pixel_id=promoted.get("pixel_id"),
        conversion_event=promoted.get("custom_event_type"),
        targeting=specs.Targeting(countries=geo.get("countries"), cities=[
            {k: city[k] for k in ("key","radius","distance_unit") if k in city}
            for city in geo.get("cities", [])
        ]), placements=specs.Placements(mode="automatic"),
    )
    built = editor.build_set(conn, account, spec)
    body = built[0]
    if row.get("destination_type") != body.get("destination_type"):
        raise WriteBlocked("Annonsuppsättningens destination är inte kompatibel.")
    body["targeting"] = targeting.writable(row["targeting"])
    return built


def preview(owner, account_id, level, entity_id, name, parent=None, start=None, end=None):
    settings, conn, account = editor.context(owner, account_id)
    row = source(conn, level, entity_id)
    try:
        built = build(conn, account, level, row, name, parent, start, end)
    except (ValidationError, KeyError, TypeError, ValueError):
        raise WriteBlocked("Meta visade inte alla värden som behövs för en säker kopia.") from None
    return editor.save_creation(settings, owner, conn, account, level, name.strip(), built,
                                duplicate_source=row)
