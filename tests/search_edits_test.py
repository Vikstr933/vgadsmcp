"""Existing Search edits through the approval workflow with SDK messages and mock data."""

from copy import deepcopy
from unittest.mock import Mock

import pytest
from google.ads.googleads.client import GoogleAdsClient
from google.auth.credentials import AnonymousCredentials

from ads_mcp import search_edits as edits
from ads_mcp.search_edits_schema import (
    AddKeywordsEdit,
    BiddingEdit,
    NegativeListEdit,
    KeywordMatchEdit,
    SearchPartnersEdit,
)
from ads_mcp.write_policy import Change, WriteBlocked
from ads_mcp.write_approval import render_review
from ads_mcp.write_gateway import GoogleAdsWriteGateway
from ads_mcp.write_workflow import WriteWorkflow
from tests.write_workflow_test import CID, MemoryStore, policy


@pytest.fixture
def api():
    gateway = object.__new__(GoogleAdsWriteGateway)
    gateway.client = GoogleAdsClient(
        credentials=AnonymousCredentials(), use_proto_plus=True
    )
    gateway.service = Mock()
    return gateway


def change(edit):
    return Change(action="edit_search", customer_id=CID, search_edit=edit)


def campaigns(*ids):
    return {
        i: {"name": f"Campaign {i}", "channel": "SEARCH", "status": "ENABLED"}
        for i in ids
    }


def account(state):
    return {
        "account": {"id": CID, "currency": "SEK", "time_zone": "Europe/Stockholm"},
        "search_state": state,
    }


def test_add_keywords_existing_group_validate_approve_and_verify(api):
    edit = change(
        AddKeywordsEdit(
            campaign_id="42",
            ad_group_id="51",
            status="ENABLED",
            keywords=[
                {"text": "Befintlig fras", "match_type": "PHRASE"},
                {"text": "ny exakt", "match_type": "EXACT"},
                {"text": "ny bred", "match_type": "BROAD"},
            ],
        )
    )
    group = {
        "resource": f"customers/{CID}/adGroups/51",
        "name": "Byrå",
        "status": "ENABLED",
        "cpc_bid_micros": 7000000,
        "strategy": "MANUAL_CPC",
    }
    original = {
        "resource": f"customers/{CID}/adGroupCriteria/51~88",
        "status": "PAUSED",
        "text": "befintlig fras",
        "match_type": "PHRASE",
    }
    state = {"campaigns": campaigns("42"), "group": group, "keywords": [original]}
    api.snapshot = Mock(side_effect=lambda _: account(deepcopy(state)))

    def mutate(request, **kwargs):
        assert not request.partial_failure
        ops = [
            item.ad_group_criterion_operation.create
            for item in request.mutate_operations
        ]
        assert [(op.keyword.text, op.keyword.match_type.name) for op in ops] == [
            ("ny exakt", "EXACT"),
            ("ny bred", "BROAD"),
        ]
        assert all(
            op.ad_group == group["resource"]
            and op.status.name == "ENABLED"
            and not op.negative
            and op.cpc_bid_micros == 0
            for op in ops
        )
        if not request.validate_only:
            for index, op in enumerate(ops, 90):
                state["keywords"].append(
                    {
                        "resource": f"customers/{CID}/adGroupCriteria/51~{index}",
                        "status": op.status.name,
                        "text": op.keyword.text,
                        "match_type": op.keyword.match_type.name,
                    }
                )

    api.service.mutate.side_effect = mutate
    store = MemoryStore()
    flow = WriteWorkflow(policy(), store, lambda _: api)
    proposal = flow.preview(edit, "member")
    plan_id = proposal["plan_id"]
    assert "Byrå" in render_review(store.get(plan_id))
    with pytest.raises(WriteBlocked):
        flow.execute(plan_id, "member")
    store.transition(plan_id, "pending_approval", "approved", owner="member")
    assert flow.execute(plan_id, "member")["status"] == "verified"
    assert state["keywords"][0] == original
    assert api.service.mutate.call_count == 3


def bid_state():
    return {
        "campaigns": campaigns("42"),
        "strategy": "MAXIMIZE_CONVERSIONS",
        "portfolio": "",
        "ceiling": 0,
        "mobile_resource": f"customers/{CID}/campaignCriteria/42~30001",
        "mobile_modifier": 1.0,
        "mobile_overrides": {},
    }


def test_combined_click_ceiling_and_mobile_atomic_workflow(api):
    proposal = change(
        BiddingEdit(
            campaign_id="42",
            strategy="MAXIMIZE_CLICKS",
            max_cpc_micros=9_000_000,
            mobile_adjustment_percent=-30,
        )
    )
    state = bid_state()
    api.snapshot = Mock(side_effect=lambda _: account(deepcopy(state)))

    def mutate(request, **kwargs):
        first, second = request.mutate_operations
        assert request.partial_failure is False and kwargs["retry"] is None
        assert (
            first.campaign_operation.update.target_spend.cpc_bid_ceiling_micros
            == 9_000_000
        )
        assert list(first.campaign_operation.update_mask.paths) == [
            "target_spend.cpc_bid_ceiling_micros"
        ]
        assert second.campaign_criterion_operation.update.bid_modifier == pytest.approx(
            0.7
        )
        if not request.validate_only:
            state.update(
                strategy="TARGET_SPEND",
                ceiling=9_000_000,
                mobile_modifier=second.campaign_criterion_operation.update.bid_modifier,
            )

    api.service.mutate.side_effect = mutate
    store = MemoryStore()
    flow = WriteWorkflow(policy(), store, lambda _: api)
    pid = flow.preview(proposal, "member")["plan_id"]
    assert "-30%" in render_review(store.get(pid))
    with pytest.raises(WriteBlocked):
        flow.execute(pid, "member")
    store.transition(pid, "pending_approval", "approved", owner="member")
    assert flow.execute(pid, "member")["status"] == "verified"
    assert flow.execute(pid, "member")["status"] == "already_verified"
    assert api.service.mutate.call_count == 3
    store.plans[pid]["status"], store.lock = "unknown", pid
    assert (
        flow.reconcile_campaign_plan(pid, "member", "edit_search")["status"]
        == "verified"
    )
    assert api.service.mutate.call_count == 3


def test_manual_preserves_lower_overrides_and_clamps_higher(api):
    state = bid_state()
    state.update(groups={"group": 0}, overrides={"low": 3_000_000, "high": 12_000_000})
    edit = change(
        BiddingEdit(campaign_id="42", strategy="MANUAL_CPC", max_cpc_micros=8_000_000)
    )
    strategy, group, keyword = edits.operations(api, edit, account(state))
    assert "manual_cpc" in strategy.campaign_operation.update
    assert group.ad_group_operation.update.cpc_bid_micros == 8_000_000
    assert keyword.ad_group_criterion_operation.update.resource_name == "high"
    after = {
        **state,
        "strategy": "MANUAL_CPC",
        "groups": {"group": 8_000_000},
        "overrides": {"low": 3_000_000, "high": 8_000_000},
    }
    edits.verify(edit, account(state), account(after))
    with pytest.raises(WriteBlocked):
        edits.verify(edit, account(state), account(state))


def test_device_rules(api):
    state = bid_state()
    edit = change(BiddingEdit(campaign_id="42", mobile_adjustment_percent=-30))
    with pytest.raises(WriteBlocked, match="does not support"):
        edits.operations(api, edit, account(state))
    exclude = change(BiddingEdit(campaign_id="42", mobile_adjustment_percent=-100))
    assert (
        edits.operations(api, exclude, account(state))[
            0
        ].campaign_criterion_operation.update.bid_modifier
        == 0
    )
    state.update(strategy="MANUAL_CPC", mobile_resource=None)
    create = edits.operations(api, edit, account(state))[
        0
    ].campaign_criterion_operation.create
    assert (
        create.device.type_.name == "MOBILE"
        and create.bid_modifier == pytest.approx(0.7)
    )
    with pytest.raises(ValueError):
        BiddingEdit(campaign_id="42", mobile_adjustment_percent=-99)


def test_shared_list_create_then_readback_and_reuse(api):
    terms = [
        {"text": "webbdesign", "match_type": "BROAD"},
        {"text": "top 10", "match_type": "PHRASE"},
    ]
    edit = NegativeListEdit(
        campaign_ids=["41", "42"], list_name="Testlista", keywords=terms
    )
    state = {
        "campaigns": campaigns("41", "42"),
        "list_resource": None,
        "linked": [],
        "terms": [],
    }
    ops = edits.operations(api, change(edit), account(state))
    shared = ops[0].shared_set_operation.create
    assert shared.type_.name == "NEGATIVE_KEYWORDS"
    assert all(
        o.shared_criterion_operation.create.shared_set == shared.resource_name
        for o in ops[1:3]
    )
    assert len(ops) == 5
    new = {
        **state,
        "list_resource": f"customers/{CID}/sharedSets/9",
        "linked": ["41", "42"],
        "terms": terms,
    }
    edits.verify(change(edit), account(state), account(new))
    with pytest.raises(WriteBlocked):
        edits.verify(change(edit), account(state), account({**new, "linked": ["41"]}))
    with pytest.raises(WriteBlocked, match="reuse"):
        edits.operations(api, change(edit), account(new))
    reuse = edit.model_copy(update={"shared_set_id": "9"})
    state = {
        **new,
        "campaigns": campaigns("41", "42", "43"),
        "terms": terms[:1],
        "linked": ["41", "43"],
    }
    ops = edits.operations(api, change(reuse), account(state))
    assert (
        len(ops) == 2
        and ops[0].shared_criterion_operation.create.keyword.text == "top 10"
    )
    assert "Campaign 43" in str(edits.review(change(reuse), account(state)))
    link_only = NegativeListEdit(
        campaign_ids=["42"], list_name="Testlista", shared_set_id="9"
    )
    (link,) = edits.operations(api, change(link_only), account(state))
    assert link.campaign_shared_set_operation.create.campaign.endswith("/42")
    edits.verify(
        change(link_only),
        account(state),
        account({**state, "linked": ["41", "42", "43"]}),
    )
    with pytest.raises(ValueError):
        NegativeListEdit(campaign_ids=["42"], list_name="Ny")


def test_match_preserves_settings_and_prevents_merge(api):
    edit = change(
        KeywordMatchEdit(
            campaign_id="42", ad_group_id="11", criterion_id="17", match_type="EXACT"
        )
    )
    old = {
        "text": "digital byrå",
        "match_type": "BROAD",
        "resource": f"customers/{CID}/adGroupCriteria/11~17",
        "status": "ENABLED",
        "cpc": 4_000_000,
        "urls": ["https://shop.example/"],
        "mobile_urls": [],
        "template": "",
        "suffix": "x=y",
        "parameters": {"a": "b"},
        "labels": [f"customers/{CID}/labels/7"],
    }
    state = {
        "campaigns": campaigns("42"),
        "strategy": "MANUAL_CPC",
        "source": old,
        "destination": None,
    }
    create, label, pause = edits.operations(api, edit, account(state))
    keyword = create.ad_group_criterion_operation.create
    assert (
        keyword.keyword.match_type.name == "EXACT" and keyword.status.name == "ENABLED"
    )
    assert (
        keyword.cpc_bid_micros == old["cpc"] and list(keyword.final_urls) == old["urls"]
    )
    assert (
        keyword.final_url_suffix == old["suffix"]
        and keyword.url_custom_parameters[0].value == "b"
    )
    assert (
        label.ad_group_criterion_label_operation.create.ad_group_criterion
        == keyword.resource_name
    )
    assert pause.ad_group_criterion_operation.update.status.name == "PAUSED"
    new = {
        **state,
        "source": {**old, "status": "PAUSED"},
        "destination": {**old, "resource": "new", "match_type": "EXACT"},
    }
    edits.verify(edit, account(state), account(new))
    with pytest.raises(WriteBlocked, match="already exists"):
        edits.operations(api, edit, account(new))
    new["destination"]["cpc"] = 0
    with pytest.raises(WriteBlocked):
        edits.verify(edit, account(state), account(new))

    dest = {
        **old,
        "resource": f"customers/{CID}/adGroupCriteria/11~18",
        "match_type": "EXACT",
        "cpc": 123,
    }
    existing = {**state, "destination": dest}
    reuse = change(
        edit.search_edit.model_copy(update={"keep_existing_criterion_id": "18"})
    )
    (pause,) = edits.operations(api, reuse, account(existing))
    assert pause.ad_group_criterion_operation.update.resource_name == old["resource"]
    assert pause.ad_group_criterion_operation.update.status.name == "PAUSED"
    assert "Behåll befintligt sökord" in str(edits.review(reuse, account(existing)))
    after = {**existing, "source": {**old, "status": "PAUSED"}}
    edits.verify(reuse, account(existing), account(after))
    with pytest.raises(WriteBlocked):
        edits.verify(
            reuse,
            account(existing),
            account({**after, "destination": {**dest, "cpc": 999}}),
        )
    for bad in (None, old, {**dest, "status": "PAUSED"}):
        with pytest.raises(WriteBlocked):
            edits.operations(api, reuse, account({**state, "destination": bad}))


def test_search_partners_preview_and_readback(api):
    edit = change(SearchPartnersEdit(campaign_id="42", include_search_partners=False))
    row = api.client.get_type("GoogleAdsRow")
    row.campaign.id, row.campaign.status, row.campaign.advertising_channel_type = (
        42,
        "ENABLED",
        "SEARCH",
    )
    row.campaign.network_settings.target_search_network = True
    api.rows = Mock(return_value=[row])
    before = account(edits.snapshot(api, edit))
    (op,) = edits.operations(api, edit, before)
    assert list(op.campaign_operation.update_mask.paths) == [
        "network_settings.target_search_network"
    ]
    assert not op.campaign_operation.update.network_settings.target_search_network
    assert "På → Av" in str(edits.review(edit, before))
    with pytest.raises(WriteBlocked):
        edits.verify(edit, before, before)
    row.campaign.network_settings.target_search_network = False
    after = account(edits.snapshot(api, edit))
    edits.verify(edit, before, after)
    with pytest.raises(WriteBlocked, match="Already configured"):
        edits.operations(api, edit, after)


def test_bid_snapshot_reads_real_protos(api):
    row = api.client.get_type("GoogleAdsRow")
    c = row.campaign
    c.id, c.name, c.status, c.advertising_channel_type, c.bidding_strategy_type = (
        42,
        "Core",
        "ENABLED",
        "SEARCH",
        "MANUAL_CPC",
    )
    k = row.campaign_criterion
    k.resource_name, k.bid_modifier = f"customers/{CID}/campaignCriteria/42~30001", 0
    api.rows = Mock(side_effect=[[row], [row], [row], []])
    state = edits.snapshot(
        api, change(BiddingEdit(campaign_id="42", mobile_adjustment_percent=-30))
    )
    assert state["mobile_modifier"] == 0 and state["campaigns"]["42"]["name"] == "Core"


def test_reads_existing_list_including_other_campaigns(api):
    edit = NegativeListEdit(
        campaign_ids=["42"],
        list_name="Testlista",
        shared_set_id="9",
        keywords=[{"text": "seo", "match_type": "EXACT"}],
    )
    row = api.client.get_type("GoogleAdsRow")
    shared = row.shared_set
    shared.id, shared.name, shared.type_, shared.reference_count = (
        9,
        "Testlista",
        "NEGATIVE_KEYWORDS",
        1,
    )
    shared.resource_name = f"customers/{CID}/sharedSets/9"
    row.shared_criterion.keyword.text, row.shared_criterion.keyword.match_type = (
        "seo",
        "EXACT",
    )
    row.campaign_shared_set.campaign = f"customers/{CID}/campaigns/43"
    rows = []
    for cid in (42, 43):
        c = api.client.get_type("GoogleAdsRow")
        c.campaign.id, c.campaign.status, c.campaign.advertising_channel_type = (
            cid,
            "ENABLED",
            "SEARCH",
        )
        rows.append(c)
    api.rows = Mock(side_effect=[[row], [row], [row], rows])
    state = edits.snapshot(api, change(edit))
    assert state["linked"] == ["43"] and set(state["campaigns"]) == {"42", "43"}
    ops = edits.operations(api, change(edit), account(state))
    assert len(ops) == 1 and ops[
        0
    ].campaign_shared_set_operation.create.campaign.endswith("/42")


def test_keyword_snapshot_and_scoped_queries(api):
    edit = KeywordMatchEdit(
        campaign_id="42", ad_group_id="11", criterion_id="17", match_type="EXACT"
    )
    row = api.client.get_type("GoogleAdsRow")
    row.campaign.id, row.campaign.status, row.campaign.advertising_channel_type = (
        42,
        "PAUSED",
        "SEARCH",
    )
    row.ad_group.status = "ENABLED"
    k = row.ad_group_criterion
    k.keyword.text, k.keyword.match_type, k.status = "by's", "PHRASE", "ENABLED"
    k.resource_name = f"customers/{CID}/adGroupCriteria/11~17"
    api.rows = Mock(side_effect=[[row], [], [row]])
    state = edits.snapshot(api, change(edit))
    assert state["source"]["text"] == "by's" and state["destination"] is None
    queries = [item.args[1] for item in api.rows.call_args_list]
    assert all("campaign.id = 42" in q and "ad_group.id = 11" in q for q in queries[:2])
    assert edits.quote("by's") in queries[1]


def test_add_keywords_snapshot_matches_group_and_paused_duplicate(api):
    edit = AddKeywordsEdit(
        campaign_id="42",
        ad_group_id="11",
        status="PAUSED",
        keywords=[{"text": "ny exakt", "match_type": "EXACT"}],
    )
    group = api.client.get_type("GoogleAdsRow")
    group.ad_group.resource_name = f"customers/{CID}/adGroups/11"
    group.ad_group.name = "Byrå"
    group.ad_group.type_ = "SEARCH_STANDARD"
    group.ad_group.status = "ENABLED"
    group.campaign.bidding_strategy_type = "MANUAL_CPC"
    criterion = api.client.get_type("GoogleAdsRow").ad_group_criterion
    criterion.resource_name = f"customers/{CID}/adGroupCriteria/11~17"
    criterion.keyword.text = "Ny  exakt"
    criterion.keyword.match_type = "EXACT"
    criterion.status = "PAUSED"
    criterion_row = api.client.get_type("GoogleAdsRow")
    criterion_row.ad_group_criterion = criterion
    campaign = api.client.get_type("GoogleAdsRow")
    campaign.campaign.id = 42
    campaign.campaign.status = "ENABLED"
    campaign.campaign.advertising_channel_type = "SEARCH"
    api.rows = Mock(side_effect=[[group], [criterion_row], [campaign]])

    state = edits.snapshot(api, change(edit))
    assert state["group"]["strategy"] == "MANUAL_CPC"
    assert state["keywords"][0]["status"] == "PAUSED"
    assert not edits.new_keywords(edit, state)
    queries = [item.args[1] for item in api.rows.call_args_list]
    assert all("campaign.id = 42 AND ad_group.id = 11" in q for q in queries[:2])
    assert "ad_group_criterion.negative = FALSE" in queries[1]
