"""Build a paused Performance Max campaign from reviewed assets and inventory."""

import json
import re

from ads_mcp.conversion_writes import blocked
from ads_mcp.search_campaigns import (
    TEXT_AUTOMATION,
    Compiler,
    add_custom_goal,
    add_targeting,
    campaign_fields,
    set_campaign_bidding,
    snapshot_campaign_package,
)

AUTOMATION = TEXT_AUTOMATION + (
    "GENERATE_IMAGE_EXTRACTION",
    "GENERATE_IMAGE_ENHANCEMENT",
    "GENERATE_ENHANCED_YOUTUBE_VIDEOS",
)


def snapshot_merchant_feed(gateway, change, locations):
    spec = change.pmax_campaign
    feed = spec.merchant_feed
    if {
        location["country"]
        for location in locations
        if location["id"] in spec.geo_target_ids
    } != {feed.target_country}:
        blocked("Every included location must be in the selected Merchant market.")
    links = gateway.rows(
        change.customer_id,
        "SELECT product_link.resource_name, product_link.merchant_center.merchant_center_id "
        "FROM product_link WHERE product_link.type = 'MERCHANT_CENTER'",
    )
    by_merchant = {}
    for row in links:
        link = row.product_link
        if not re.fullmatch(
            rf"customers/{change.customer_id}/productLinks/[0-9]+", link.resource_name
        ):
            blocked("Google Ads returned an unexpected Merchant Center link.")
        merchant_id = str(link.merchant_center.merchant_center_id)
        by_merchant.setdefault(merchant_id, []).append(link.resource_name)
    if not by_merchant:
        blocked("No active Merchant Center link was found for this Google Ads account.")

    query = (
        "SELECT shopping_product.merchant_center_id, shopping_product.multi_client_account_id, "
        "shopping_product.feed_label, shopping_product.target_countries, shopping_product.status "
        "FROM shopping_product "
        f"WHERE shopping_product.merchant_center_id = {feed.merchant_id} "
        f"AND shopping_product.feed_label = '{feed.feed_label}' "
        f"AND shopping_product.target_countries CONTAINS ANY ('{feed.target_country}')"
    )
    custom_label = feed.custom_label
    if custom_label is not None:
        value = json.dumps(custom_label.value, ensure_ascii=False)
        query += f" AND shopping_product.custom_attribute{custom_label.index} = {value}"
    eligible = gateway.rows(
        change.customer_id,
        query
        + " AND shopping_product.status IN ('ELIGIBLE', 'ELIGIBLE_LIMITED') LIMIT 1",
    )
    products = eligible or gateway.rows(change.customer_id, query + " LIMIT 1")
    if not products:
        blocked(
            f"Google Ads found no products for Merchant Center "
            f"{feed.merchant_id}, feed label {feed.feed_label}, market {feed.target_country} and the selected product filter. "
            "Check the account link and Merchant Center product status."
        )
    item = products[0].shopping_product
    if (
        str(item.merchant_center_id) != feed.merchant_id
        or item.feed_label != feed.feed_label
        or feed.target_country not in item.target_countries
        or (eligible and item.status.name not in {"ELIGIBLE", "ELIGIBLE_LIMITED"})
    ):
        blocked("Google Ads did not confirm the requested Merchant inventory.")
    active_links = by_merchant.get(feed.merchant_id) or by_merchant.get(
        str(item.multi_client_account_id)
    )
    if not active_links:
        blocked(
            "The requested Merchant Center account has no confirmed direct or parent link to this Google Ads account."
        )
    return {
        "product_links": sorted(active_links),
        "eligible_ads_inventory_found": bool(eligible),
    }


def snapshot_pmax(gateway, change):
    spec = change.pmax_campaign
    state = snapshot_campaign_package(gateway, change)
    if any(
        conversion["category"] in ("PAGE_VIEW", "OUTBOUND_CLICK", "ENGAGEMENT")
        for conversion in state["conversions"]
    ):
        blocked("Select a completed purchase, registration or lead action for PMax.")
    if spec.merchant_feed:
        if any(
            conversion["category"] != "PURCHASE" for conversion in state["conversions"]
        ):
            blocked("Select purchase conversion actions for PMax with a product feed.")
        state["merchant_feed"] = snapshot_merchant_feed(
            gateway, change, state["locations"]
        )
    asset_ids = {
        spec.logo_asset_id,
        *spec.landscape_image_asset_ids,
        *spec.square_image_asset_ids,
        *spec.video_asset_ids,
    }
    rows = gateway.rows(
        change.customer_id,
        "SELECT asset.id, asset.resource_name, asset.name, asset.type, "
        "asset.image_asset.full_size.width_pixels, asset.image_asset.full_size.height_pixels, "
        "asset.youtube_video_asset.youtube_video_id, asset.youtube_video_asset.youtube_video_title "
        "FROM asset WHERE asset.id IN (" + ",".join(sorted(asset_ids)) + ")",
    )
    assets = {}
    for row in rows:
        asset = row.asset
        asset_id = str(asset.id)
        if asset.resource_name != f"customers/{change.customer_id}/assets/{asset_id}":
            blocked("All selected media assets must belong to this Ads account.")
        details = dict(id=asset_id, name=asset.name, type=asset.type_.name)
        if details["type"] == "IMAGE":
            size = asset.image_asset.full_size
            details.update(width=size.width_pixels, height=size.height_pixels)
        if details["type"] == "YOUTUBE_VIDEO":
            video = asset.youtube_video_asset
            details.update(
                video_id=video.youtube_video_id, title=video.youtube_video_title
            )
        assets[asset_id] = details
    if assets.keys() != asset_ids:
        blocked("One or more selected media assets are unavailable in this account.")
    for ids, min_width, min_height, ratio in (
        ([spec.logo_asset_id], 128, 128, 1),
        (spec.landscape_image_asset_ids, 600, 314, 1.91),
        (spec.square_image_asset_ids, 300, 300, 1),
    ):
        for asset_id in ids:
            asset = assets[asset_id]
            if (
                asset["type"] != "IMAGE"
                or asset["width"] < min_width
                or asset["height"] < min_height
                or abs(asset["width"] / asset["height"] - ratio) > 0.01
            ):
                blocked(f"Asset {asset_id} does not meet its PMax image size or ratio.")
    for asset_id in spec.video_asset_ids:
        asset = assets[asset_id]
        if asset["type"] != "YOUTUBE_VIDEO" or not asset["video_id"]:
            blocked(f"Asset {asset_id} must be an existing YouTube video asset.")
    state["assets"] = assets
    return state


def create_text_assets(builder, spec):
    texts = {}
    for text in dict.fromkeys(
        [spec.business_name, *spec.headlines, *spec.long_headlines, *spec.descriptions]
    ):
        resource = builder.resource("assets")
        builder.create("asset", {"resource_name": resource, "text_asset.text": text})
        texts[text] = resource
    return texts


def create_listing_groups(builder, asset_group, feed):
    kind = "asset_group_listing_group_filter"
    fields = {"asset_group": asset_group, "listing_source": "SHOPPING"}
    if feed.custom_label is None:
        builder.create(kind, {**fields, "type_": "UNIT_INCLUDED"})
        return

    collection, temporary_id = builder.resource("assetGroupListingGroupFilters").rsplit(
        "/", 1
    )
    asset_group_id = asset_group.rsplit("/", 1)[-1]
    root = f"{collection}/{asset_group_id}~{temporary_id}"
    builder.create(kind, {**fields, "type_": "SUBDIVISION", "resource_name": root})
    child_fields = {
        **fields,
        "parent_listing_group_filter": root,
        "case_value.product_custom_attribute.index": f"INDEX{feed.custom_label.index}",
    }
    builder.create(
        kind,
        {
            **child_fields,
            "type_": "UNIT_INCLUDED",
            "case_value.product_custom_attribute.value": feed.custom_label.value,
        },
    )
    builder.create(kind, {**child_fields, "type_": "UNIT_EXCLUDED"})
    builder.expected[-1]["fields"]["case_value.product_custom_attribute.value"] = ""


def compile_pmax(gateway, change, before):
    spec = change.pmax_campaign
    feed = spec.merchant_feed
    builder = Compiler(gateway.client, change.customer_id)
    fields = campaign_fields(builder, change, "PERFORMANCE_MAX")
    fields["brand_guidelines_enabled"] = True
    if feed:
        fields["shopping_setting.merchant_id"] = int(feed.merchant_id)
        fields["shopping_setting.feed_label"] = feed.feed_label
        # Google requires consecutive campaign brand links after campaign creation.
        texts = create_text_assets(builder, spec)
    obj = builder.create("campaign", fields)
    set_campaign_bidding(builder, obj, spec.bidding, AUTOMATION)
    campaign = fields["resource_name"]
    group = builder.resource("assetGroups")
    if not feed:
        builder.expected[-1]["fields"]["shopping_setting.merchant_id"] = 0
        add_targeting(builder, spec, campaign)
        texts = create_text_assets(builder, spec)
    for field_type, resource in (
        ("BUSINESS_NAME", texts[spec.business_name]),
        ("LOGO", f"{builder.root}/assets/{spec.logo_asset_id}"),
    ):
        builder.create(
            "campaign_asset",
            dict(
                campaign=campaign,
                asset=resource,
                field_type=field_type,
                status="ENABLED",
            ),
        )
    builder.create(
        "asset_group",
        dict(
            resource_name=group,
            campaign=campaign,
            name=spec.asset_group_name,
            final_urls=[spec.final_url],
            status="ENABLED",
        ),
    )
    for field_type, resources in (
        ("HEADLINE", [texts[text] for text in spec.headlines]),
        ("LONG_HEADLINE", [texts[text] for text in spec.long_headlines]),
        ("DESCRIPTION", [texts[text] for text in spec.descriptions]),
        (
            "MARKETING_IMAGE",
            [f"{builder.root}/assets/{i}" for i in spec.landscape_image_asset_ids],
        ),
        (
            "SQUARE_MARKETING_IMAGE",
            [f"{builder.root}/assets/{i}" for i in spec.square_image_asset_ids],
        ),
        ("YOUTUBE_VIDEO", [f"{builder.root}/assets/{i}" for i in spec.video_asset_ids]),
    ):
        for resource in resources:
            builder.create(
                "asset_group_asset",
                dict(asset_group=group, asset=resource, field_type=field_type),
            )
            builder.expected[-1]["fields"]["status"] = "ENABLED"
    if feed:
        create_listing_groups(builder, group, feed)
        add_targeting(builder, spec, campaign)
    add_custom_goal(builder, spec, before)
    return builder


def describe_pmax(change, before):
    feed = change.pmax_campaign.merchant_feed
    return {
        "before": "No campaign created by this plan.",
        "after": change.pmax_campaign.model_dump(),
        "status": "PAUSED",
        "automation_opt_outs": list(AUTOMATION),
        "warnings": [
            "Google still optimizes bidding and delivery across eligible inventory.",
            "Google may generate video if suitable video assets are missing.",
            "Selected custom goal actions can be used for bidding even if marked secondary.",
            "Verify the completed conversion and its value before activation.",
        ],
        "existing_custom_goal": before.get("existing_custom_goal"),
        **(
            {"merchant_feed": {**feed.model_dump(), **before["merchant_feed"]}}
            if feed
            else {}
        ),
        "rollback": "Keep the campaign paused. Activation requires a separate decision.",
    }
