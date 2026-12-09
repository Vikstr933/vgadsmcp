from copy import deepcopy
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from ads_mcp.pmax_text_schema import PMaxTextEdit
from ads_mcp.write_approval import render_review
from ads_mcp.write_policy import Change, WriteBlocked
from ads_mcp.write_workflow import WriteWorkflow
from tests.search_campaigns_test import CID, ProgressStore, gateway, policy

ROOT = f"customers/{CID}"
GROUP = f"{ROOT}/assetGroups/2"


def edit(text="Jul i Borås <test>"):
    return Change(
        action="edit_pmax_text",
        customer_id=CID,
        pmax_text_edit=PMaxTextEdit(
            campaign_id="1",
            asset_group_id="2",
            replacements=[
                {"asset_id": "10", "field_type": "HEADLINE", "text": text},
                {
                    "asset_id": "11",
                    "field_type": "DESCRIPTION",
                    "text": "Boka biljetten idag.",
                },
            ],
        ),
    )


def link_row(gateway, asset_id, field, text):
    link = gateway.client.get_type("AssetGroupAsset")
    link.asset_group = GROUP
    link.asset = f"{ROOT}/assets/{asset_id}"
    link.field_type = field
    link.resource_name = f"{ROOT}/assetGroupAssets/2~{asset_id}~{field}"
    link.status = "ENABLED"
    link.source = "ADVERTISER"
    asset = gateway.client.get_type("Asset")
    asset.id = asset_id
    asset.text_asset.text = text
    return NS(asset_group_asset=link, asset=asset)


def install_rows(gateway):
    campaign = gateway.client.get_type("Campaign")
    campaign.id = 1
    campaign.name = "Borås <campaign>"
    campaign.status = "PAUSED"
    campaign.advertising_channel_type = "PERFORMANCE_MAX"
    campaign.shopping_setting.merchant_id = 123
    campaign.shopping_setting.feed_label = "SE"
    group = gateway.client.get_type("AssetGroup")
    group.resource_name = GROUP
    group.campaign = f"{ROOT}/campaigns/1"
    group.status = "ENABLED"
    links = [
        link_row(gateway, 10, "HEADLINE", "Gamla rubriken"),
        link_row(gateway, 11, "DESCRIPTION", "Gamla beskrivningen"),
        link_row(gateway, 12, "HEADLINE", "Lämnas kvar"),
    ]

    def rows(customer, query):
        assert customer == CID
        if "FROM asset_group_asset " in query:
            return links
        if "FROM asset_group " in query:
            return [NS(asset_group=group, campaign=campaign)]
        return [
            NS(
                customer=NS(
                    id=int(CID), currency_code="SEK", time_zone="Europe/Stockholm"
                )
            )
        ]

    gateway.rows = rows
    return links, group, campaign


def test_existing_retail_group_preview_and_approved_atomic_replacement(gateway):
    links, _, _ = install_rows(gateway)
    change = edit()
    workflow = WriteWorkflow(policy(), ProgressStore(), lambda _: gateway)
    gateway.service = Mock()

    def mutate(*, request, **kwargs):
        assert request.partial_failure is False
        assert [op._pb.WhichOneof("operation") for op in request.mutate_operations] == [
            "asset_operation",
            "asset_operation",
            "asset_group_asset_operation",
            "asset_group_asset_operation",
            "asset_group_asset_operation",
            "asset_group_asset_operation",
        ]
        create_headline, _, remove_headline, _, link_headline, link_description = (
            request.mutate_operations
        )
        assert (
            create_headline.asset_operation.create.text_asset.text
            == "Jul i Borås <test>"
        )
        assert (
            remove_headline.asset_group_asset_operation.remove
            == f"{ROOT}/assetGroupAssets/2~10~HEADLINE"
        )
        assert (
            link_headline.asset_group_asset_operation.create.asset
            == create_headline.asset_operation.create.resource_name
        )
        assert link_description.asset_group_asset_operation.create.asset_group == GROUP
        if not request.validate_only:
            links[:2] = [
                link_row(gateway, 20, "HEADLINE", "Jul i Borås <test>"),
                link_row(gateway, 21, "DESCRIPTION", "Boka biljetten idag."),
            ]

    gateway.service.mutate.side_effect = mutate
    plan = workflow.preview(change, "owner")
    assert plan["status"] == "pending_approval"
    assert plan["review"]["target"]["merchant_id"] == "123"
    assert "Jul i Borås &lt;test&gt;" in render_review(plan)
    with pytest.raises(WriteBlocked, match="approval URL"):
        workflow.execute(plan["plan_id"], "owner")
    assert gateway.service.mutate.call_count == 1
    workflow.store.transition(
        plan["plan_id"], "pending_approval", "approved", owner="owner"
    )
    result = workflow.execute(plan["plan_id"], "owner")
    assert result["status"] == "verified"
    assert result["result"]["pmax_text"]["target"]["campaign_status"] == "PAUSED"
    assert [
        call.kwargs["request"].validate_only
        for call in gateway.service.mutate.call_args_list
    ] == [True, True, False]


def test_pmax_text_edit_rejects_duplicate_wrong_group_and_long_headlines(gateway):
    _, group, _ = install_rows(gateway)
    change = edit("Lämnas kvar")
    before = gateway.snapshot(change)
    with pytest.raises(WriteBlocked, match="distinct"):
        gateway.operations(change, before)
    group.campaign = f"{ROOT}/campaigns/3"
    with pytest.raises(WriteBlocked, match="Performance Max"):
        gateway.snapshot(change)
    with pytest.raises(ValidationError, match="30 characters"):
        edit("x" * 31)


def test_read_back_requires_approved_text_links_and_feed(gateway):
    links, _, campaign = install_rows(gateway)
    change = edit()
    before = gateway.snapshot(change)
    links[:2] = [
        link_row(gateway, 20, "HEADLINE", "Jul i Borås <test>"),
        link_row(gateway, 21, "DESCRIPTION", "Boka biljetten idag."),
    ]
    assert (
        gateway.verify(change, before, None)["pmax_text"]["target"]["merchant_id"]
        == "123"
    )
    campaign.shopping_setting.merchant_id = 456
    with pytest.raises(WriteBlocked, match="reviewed PMax text changes"):
        gateway.verify(change, deepcopy(before), None)
