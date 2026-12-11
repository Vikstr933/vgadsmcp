"""PMax validation, approval and read-back using SDK messages."""

import asyncio
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import pytest
from fastmcp import Client
from pydantic import ValidationError

from ads_mcp.pmax_campaign_review import render_pmax_review
from ads_mcp.pmax_campaign_schema import PMaxCampaign, RetailPMaxCampaign
from ads_mcp.pmax_campaigns import AUTOMATION, compile_pmax, snapshot_pmax
from ads_mcp.search_campaigns import creation_receipt, verify_campaign_package
from ads_mcp.write_policy import Change, WriteBlocked
from ads_mcp.write_workflow import WriteWorkflow
from tests.search_campaigns_test import (
    CID,
    ProgressStore,
    before,
    gateway,
    install_readback,
    policy,
    response_for,
    snapshot_rows,
)


def proposal(**overrides):
    campaign = dict(
        name="Synthetic PMax",
        start_date="2030-04-01",
        end_date="2030-04-30",
        total_budget_micros=4_500_000_000,
        bidding="MAXIMIZE_CONVERSIONS",
        geo_target_ids=["2752"],
        excluded_geo_target_ids=["20300"],
        language_ids=["1015"],
        conversion_action_ids=["11"],
        asset_group_name="Visitors",
        final_url="https://tickets.example.com/event",
        business_name="Synthetic Event",
        logo_asset_id="101",
        landscape_image_asset_ids=["102"],
        square_image_asset_ids=["103"],
        video_asset_ids=["104"],
        allow_auto_video=False,
        headlines=["Buy tickets", "See the synthetic event", "Meet the exhibitors"],
        long_headlines=["Find out what is happening at the synthetic event"],
        descriptions=["Explore the event.", "Book a ticket to attend."],
    )
    return Change(
        action="create_pmax_campaign",
        customer_id=CID,
        eu_political_advertising="does_not_contain",
        pmax_campaign=PMaxCampaign.model_validate({**campaign, **overrides}),
    )


def retail_feed(**overrides):
    return {
        "merchant_id": "707416789",
        "feed_label": "NO",
        "target_country": "NO",
        "product_selection": "all_feed_products",
        **overrides,
    }


def retail_proposal(**overrides):
    return proposal(merchant_feed=retail_feed(**overrides))


def merchant_rows(gateway, status="ELIGIBLE", merchant_id=707416789, parent_id=0):
    row = gateway.client.get_type("GoogleAdsRow")
    row.product_link.resource_name = f"customers/{CID}/productLinks/42"
    row.product_link.merchant_center.merchant_center_id = merchant_id
    product = gateway.client.get_type("GoogleAdsRow")
    product.shopping_product.merchant_center_id = 707416789
    product.shopping_product.multi_client_account_id = parent_id
    product.shopping_product.feed_label = "NO"
    product.shopping_product.target_countries.append("NO")
    product.shopping_product.status = status
    return [row], [product]


@pytest.mark.parametrize(
    "overrides",
    [
        {"merchant_id": "9223372036854775808"},
        {"feed_label": "no"},
        {"feed_label": ""},
        {"target_country": "Norway"},
        {"product_selection": "custom_label"},
        {"custom_label": {"index": 0, "value": "Unexpected"}},
    ],
)
def test_retail_requires_exact_market_and_product_selection(overrides):
    with pytest.raises(ValidationError):
        retail_proposal(**overrides)
    with pytest.raises(ValidationError):
        RetailPMaxCampaign.model_validate(proposal().pmax_campaign.model_dump())


def test_retail_discovery_exposes_required_scoped_feed_fields():
    from ads_mcp.server import mcp

    async def run():
        async with Client(mcp) as client:
            tools = {tool.name: tool for tool in await client.list_tools()}
            schema = tools["writes_preview_create_retail_pmax_campaign"].input_schema
            retail = schema["properties"]["campaign"]
            assert "merchant_feed" in retail["required"]
            assert set(retail["properties"]["merchant_feed"]["required"]) == {
                "merchant_id",
                "feed_label",
                "target_country",
                "product_selection",
            }
            assert "approve" not in schema["properties"]

    asyncio.run(run())


def test_retail_preflight_checks_mca_link_inventory_and_exact_country(gateway):
    rows = snapshot_rows(gateway)
    rows[4][0].geo_target_constant.country_code = "NO"
    links, inventory = merchant_rows(gateway, merchant_id=1234, parent_id=1234)
    change = retail_proposal(
        product_selection="custom_label",
        custom_label={"index": 2, "value": 'Stock "NO"'},
    )
    gateway.rows = Mock(side_effect=rows + [links, inventory, media_rows(gateway)])
    state = snapshot_pmax(gateway, change)
    assert state["merchant_feed"] == {
        "product_links": [f"customers/{CID}/productLinks/42"],
        "eligible_ads_inventory_found": True,
    }
    query = gateway.rows.call_args_list[-2].args[1]
    assert "shopping_product.merchant_center_id = 707416789" in query
    assert "shopping_product.feed_label = 'NO'" in query
    assert "shopping_product.target_countries CONTAINS ANY ('NO')" in query
    assert 'shopping_product.custom_attribute2 = "Stock \\"NO\\""' in query
    html = render_pmax_review(
        dict(change=change.model_dump(), snapshot=state, expires_at=2_000_000_000)
    )
    assert "707416789" in html and "Stock &quot;NO&quot;" in html
    assert "Övriga produkter utesluts" in html

    gateway.rows = Mock(side_effect=rows + [links, [], []])
    with pytest.raises(WriteBlocked, match="found no products"):
        snapshot_pmax(gateway, change)
    gateway.rows = Mock(side_effect=rows + [[], inventory])
    with pytest.raises(WriteBlocked, match="No active Merchant Center link"):
        snapshot_pmax(gateway, change)
    rows[4][0].geo_target_constant.country_code = "SE"
    gateway.rows = Mock(side_effect=rows)
    with pytest.raises(WriteBlocked, match="included location"):
        snapshot_pmax(gateway, change)


def test_retail_preflight_warns_when_products_exist_but_are_not_eligible(gateway):
    rows = snapshot_rows(gateway)
    rows[4][0].geo_target_constant.country_code = "NO"
    links, inventory = merchant_rows(gateway, status="NOT_ELIGIBLE")
    gateway.rows = Mock(side_effect=rows + [links, [], inventory, media_rows(gateway)])
    change = retail_proposal()
    state = snapshot_pmax(gateway, change)
    assert state["merchant_feed"]["eligible_ads_inventory_found"] is False
    assert "ingen kvalificerad produkt" in render_pmax_review(
        dict(
            change=change.model_dump(),
            snapshot=state,
            expires_at=2_000_000_000,
        )
    )


@pytest.mark.parametrize("filtered", [False, True])
def test_retail_creation_and_full_listing_tree_readback(gateway, filtered):
    kwargs = (
        {
            "product_selection": "custom_label",
            "custom_label": {"index": 1, "value": "Norway"},
        }
        if filtered
        else {}
    )
    change = retail_proposal(**kwargs)
    state = before()
    builder = compile_pmax(gateway, change, state)
    kinds = [entry["kind"] for entry in builder.expected]
    campaign_index = kinds.index("campaign")
    assert kinds[campaign_index + 1 : campaign_index + 4] == [
        "campaign_asset",
        "campaign_asset",
        "asset_group",
    ]
    campaign = builder.operations[campaign_index].campaign_operation.create
    assert campaign.status.name == "PAUSED"
    assert campaign.shopping_setting.merchant_id == 707416789
    assert campaign.shopping_setting.feed_label == "NO"
    groups = [
        op.asset_group_listing_group_filter_operation.create
        for op in builder.operations
        if "asset_group_listing_group_filter_operation" in op
    ]
    assert [g.listing_source.name for g in groups] == ["SHOPPING"] * len(groups)
    if filtered:
        root, included, excluded = groups
        assert [x.type_.name for x in groups] == [
            "SUBDIVISION",
            "UNIT_INCLUDED",
            "UNIT_EXCLUDED",
        ]
        assert (
            included.parent_listing_group_filter
            == excluded.parent_listing_group_filter
            == root.resource_name
        )
        assert included.case_value.product_custom_attribute.value == "Norway"
        assert excluded.case_value.product_custom_attribute.index.name == "INDEX1"
        assert excluded.case_value.product_custom_attribute.value == ""
    else:
        assert [x.type_.name for x in groups] == ["UNIT_INCLUDED"]
    receipt = creation_receipt(change, builder, response_for(gateway, builder))
    objects, _, _ = install_readback(gateway, builder, receipt)
    objects["campaign"][0].bidding_strategy_type = "MAXIMIZE_CONVERSIONS"
    for link in objects["asset_group_asset"]:
        link.status = "ENABLED"
    result = verify_campaign_package(gateway, change, state, receipt)
    assert (
        result["merchant_feed"]["feed_label"] == "NO" and result["status"] == "PAUSED"
    )
    assert len(result["listing_groups"]) == len(groups)
    objects["asset_group_listing_group_filter"][-1].type_ = "SUBDIVISION"
    with pytest.raises(WriteBlocked, match="listing_group_filter.type_"):
        verify_campaign_package(gateway, change, state, receipt)


def media_rows(gateway):
    rows = []
    for asset_id, width, height in ((101, 128, 128), (102, 1200, 628), (103, 300, 300)):
        asset = gateway.client.get_type("Asset")
        asset.id = asset_id
        asset.resource_name = f"customers/{CID}/assets/{asset_id}"
        asset.name = "Test <image>"
        asset.type_ = "IMAGE"
        asset.image_asset.full_size.width_pixels = width
        asset.image_asset.full_size.height_pixels = height
        rows.append(NS(asset=asset))
    video = gateway.client.get_type("Asset")
    video.id = 104
    video.resource_name = f"customers/{CID}/assets/104"
    video.type_ = "YOUTUBE_VIDEO"
    video.youtube_video_asset.youtube_video_id = "placeholder"
    video.youtube_video_asset.youtube_video_title = "Approved fixture"
    return rows + [NS(asset=video)]


@pytest.mark.parametrize(
    "overrides",
    [
        {"video_asset_ids": []},
        {"headline": ["Unexpected field"]},
        {"bidding": "MANUAL_CPC"},
        {"headlines": ["Long synthetic headline"] * 3},
        {"daily_budget_micros": 300_000_000},
        {"landscape_image_asset_ids": []},
    ],
)
def test_schema_rejects_invalid_pmax_packages(overrides):
    with pytest.raises(ValidationError):
        proposal(**overrides)


def test_snapshot_checks_asset_account_ratio_and_conversion(gateway):
    change = proposal()
    assets = media_rows(gateway)
    rows = snapshot_rows(gateway) + [assets]
    gateway.rows = Mock(side_effect=rows)
    state = snapshot_pmax(gateway, change)
    assert state["assets"]["104"]["video_id"] == "placeholder"
    assert state["assets"]["102"]["width"] == 1200

    rendered = render_pmax_review(
        dict(change=change.model_dump(), snapshot=state, expires_at=2_000_000_000)
    )
    assert "4,500.00 SEK" in rendered and "Buy tickets" in rendered
    assert "Test &lt;image&gt;" in rendered and "<image>" not in rendered
    assert "Approved fixture" in rendered and "Purchase" in rendered
    radius_plan = proposal(
        radius_targets=[
            dict(label="Venue", latitude=55.5, longitude=13.0, radius_km=10)
        ]
    )
    rendered = render_pmax_review(
        dict(change=radius_plan.model_dump(), snapshot=state, expires_at=2_000_000_000)
    )
    assert "10.0 km runt Venue" in rendered

    assets[1].asset.image_asset.full_size.width_pixels = 500
    gateway.rows = Mock(side_effect=rows)
    with pytest.raises(WriteBlocked, match="size or ratio"):
        snapshot_pmax(gateway, change)
    rows[2][0].conversion_action.category = "OUTBOUND_CLICK"
    gateway.rows = Mock(side_effect=rows)
    with pytest.raises(WriteBlocked, match="completed purchase"):
        snapshot_pmax(gateway, change)


def test_compile_and_verify_standard_pmax_with_explicit_goals(gateway):
    change = proposal(
        radius_targets=[
            dict(label="Venue", latitude=55.5, longitude=13.0, radius_km=10)
        ]
    )
    state = before()
    builder = compile_pmax(gateway, change, state)
    budget = builder.operations[0].campaign_budget_operation.create
    campaign = builder.operations[1].campaign_operation.create
    assert (
        budget.period.name == "CUSTOM_PERIOD"
        and budget.total_amount_micros == 4_500_000_000
    )
    assert campaign.status.name == "PAUSED"
    assert campaign.advertising_channel_type.name == "PERFORMANCE_MAX"
    assert (
        campaign.brand_guidelines_enabled and campaign.shopping_setting.merchant_id == 0
    )
    assert {
        a.asset_automation_type.name
        for a in campaign.asset_automation_settings
        if a.asset_automation_status.name == "OPTED_OUT"
    } == set(AUTOMATION)
    brand_links = [
        x.campaign_asset_operation.create
        for x in builder.operations
        if "campaign_asset_operation" in x
    ]
    assert [x.field_type.name for x in brand_links] == ["BUSINESS_NAME", "LOGO"]
    group_links = [
        x.asset_group_asset_operation.create
        for x in builder.operations
        if "asset_group_asset_operation" in x
    ]
    assert len(group_links) == 9
    assert {x.field_type.name for x in group_links} == {
        "HEADLINE",
        "LONG_HEADLINE",
        "DESCRIPTION",
        "MARKETING_IMAGE",
        "SQUARE_MARKETING_IMAGE",
        "YOUTUBE_VIDEO",
    }

    receipt = creation_receipt(change, builder, response_for(gateway, builder))
    objects, _, _ = install_readback(gateway, builder, receipt)
    objects["campaign"][0].bidding_strategy_type = "MAXIMIZE_CONVERSIONS"
    for link in objects["asset_group_asset"]:
        link.status = "ENABLED"
    assert (
        verify_campaign_package(gateway, change, state, receipt)["status"] == "PAUSED"
    )
    objects["asset_group"][0].final_urls[0] = "https://different.example.com/"
    with pytest.raises(WriteBlocked, match="asset_group.final_urls"):
        verify_campaign_package(gateway, change, state, receipt)


@pytest.mark.parametrize("retail", [False, True])
def test_pmax_workflow_applies_only_after_approval(gateway, retail):
    change, state = (retail_proposal() if retail else proposal()), before()
    if retail:
        state["merchant_feed"] = {
            "product_links": [f"customers/{CID}/productLinks/42"],
            "eligible_ads_inventory_found": True,
        }
    builder = compile_pmax(gateway, change, state)
    response = response_for(gateway, builder)
    store = ProgressStore()
    workflow = WriteWorkflow(policy(), store, lambda _: gateway)
    gateway.snapshot = Mock(return_value=state)
    gateway.mutate = Mock(
        side_effect=lambda *args, validate_only: None if validate_only else response
    )
    gateway.verify = Mock(return_value={"status": "PAUSED"})
    plan = workflow.preview(change, "owner")
    with pytest.raises(WriteBlocked, match="approve"):
        workflow.execute(plan["plan_id"], "owner")
    assert all(call.kwargs["validate_only"] for call in gateway.mutate.call_args_list)
    store.transition(plan["plan_id"], "pending_approval", "approved")
    with patch("ads_mcp.search_campaigns.configure_campaign_goals") as configure:
        result = workflow.execute(plan["plan_id"], "owner")
    assert configure.call_count == 1 and result["status"] == "verified"
    assert (
        sum(not call.kwargs["validate_only"] for call in gateway.mutate.call_args_list)
        == 1
    )


def test_pmax_reconciliation_reads_the_saved_campaign_without_writing(gateway):
    change, state = proposal(), before()
    builder = compile_pmax(gateway, change, state)
    response = response_for(gateway, builder)
    receipt = creation_receipt(change, builder, response)
    store = ProgressStore()
    workflow = WriteWorkflow(policy(), store, lambda _: gateway)
    gateway.snapshot = Mock(return_value=state)
    gateway.mutate = Mock(
        side_effect=lambda *args, validate_only: None if validate_only else response
    )
    gateway.verify = Mock(side_effect=TimeoutError)
    plan_id = workflow.preview(change, "owner")["plan_id"]
    store.transition(plan_id, "pending_approval", "approved")
    with patch("ads_mcp.search_campaigns.configure_campaign_goals"):
        with pytest.raises(WriteBlocked, match="uncertain"):
            workflow.execute(plan_id, "owner")
    assert store.lock == plan_id
    with pytest.raises(WriteBlocked, match="campaign type"):
        workflow.reconcile_search_plan(plan_id, "owner")

    objects, _, _ = install_readback(gateway, builder, receipt)
    objects["campaign"][0].bidding_strategy_type = "MAXIMIZE_CONVERSIONS"
    for link in objects["asset_group_asset"]:
        link.status = "ENABLED"
    outcome = workflow.reconcile_campaign_plan(plan_id, "owner", "create_pmax_campaign")
    assert outcome["result"]["reconciled_by_readback"] and store.lock is None
    assert (
        sum(not call.kwargs["validate_only"] for call in gateway.mutate.call_args_list)
        == 1
    )
