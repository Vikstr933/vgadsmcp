import re
from copy import deepcopy
from datetime import date
from types import SimpleNamespace

import pytest
from fastmcp import Client
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from ads_mcp import meta_approval, meta_images, meta_reporting, meta_workflow
from ads_mcp.server import mcp
from ads_mcp.write_policy import WriteBlocked

OWNER, ACCOUNT, CAMPAIGN, SET, AD = "member", "123", "456", "789", "944"
BASE_URL = "https://viks.test"


@pytest.fixture
def meta(monkeypatch):
    class Store:
        records = {}
        locked = None

        def create(self, plan):
            self.records[plan["id"]] = deepcopy(plan)

        def get(self, plan_id):
            return deepcopy(self.records.get(plan_id))

        def record_progress(self, plan_id, owner, receipt):
            assert self.locked == plan_id
            assert self.records[plan_id]["owner"] == owner
            self.records[plan_id]["progress"] = receipt

        def transition(self, plan_id, expected, target, owner, result=None, **kwargs):
            plan = self.records[plan_id]
            assert plan["owner"] == owner and plan["status"] == expected
            if target == "executing":
                assert self.locked is None
                self.locked = plan_id
            if target in {"verified", "failed"}:
                assert self.locked == plan_id
                self.locked = None
            plan["status"] = target
            if result is not None:
                plan["result"] = result
            return deepcopy(plan)

    store = Store()
    account = {
        "id": "act_123",
        "account_id": ACCOUNT,
        "name": "Folkness <test>",
        "currency": "SEK",
        "timezone_name": "Europe/Stockholm",
        "user_tasks": ["ADVERTISE"],
    }
    common = {
        "account_id": ACCOUNT,
        "configured_status": "ACTIVE",
        "effective_status": "ACTIVE",
    }
    objects = {
        CAMPAIGN: {
            **common,
            "id": CAMPAIGN,
            "name": "Kampanj",
            "objective": "OUTCOME_SALES",
            "daily_budget": "60000",
        },
        SET: {
            **common,
            "id": SET,
            "name": "Annonsuppsättning",
            "campaign_id": CAMPAIGN,
            "lifetime_budget": "100000",
        },
        AD: {
            **common,
            "id": AD,
            "name": "Annons",
            "campaign_id": CAMPAIGN,
            "adset_id": SET,
        },
    }
    state = SimpleNamespace(
        account=account,
        objects=objects,
        calls=[],
        store=store,
        connection_id="connection",
        fail_post=False,
    )

    def graph(conn, method, edge="", *, params=None, object_id=None, data=None):
        state.calls.append((method, edge, object_id, params, data))
        assert conn.account_id == ACCOUNT
        if method == "POST":
            assert (
                store.locked
                and store.records[store.locked]["progress"]["mutation_attempted"]
            )
            if state.fail_post:
                raise WriteBlocked("Utfall oklart.")
            if "status" in data:
                objects[object_id]["configured_status"] = data["status"]
            else:
                objects[object_id].update(data)
            return {"success": True}
        if edge:
            return deepcopy(state.page)
        return deepcopy(account if object_id is None else objects[object_id])

    def connection(owner, account_id):
        assert owner == OWNER
        return meta_images.Connection(account_id, "fake-token", state.connection_id)

    monkeypatch.setattr(meta_images, "personal_connection", connection)
    monkeypatch.setattr(meta_images, "graph", graph)
    monkeypatch.setattr(meta_workflow, "MetaPlanStore", lambda _: store)
    monkeypatch.setattr(
        meta_workflow,
        "policy",
        lambda: SimpleNamespace(
            base_url=BASE_URL, approval_secret="test-approval-secret"
        ),
    )
    return state


def budget(amount="800", currency="SEK"):
    return meta_workflow.preview(
        OWNER, ACCOUNT, "campaign", CAMPAIGN, "daily_budget", amount, currency
    )


@pytest.mark.anyio
async def test_meta_tools_discoverable_with_read_and_write_annotations():
    async with Client(mcp) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
    for tool in (
        "list_campaigns",
        "list_ad_sets",
        "list_ads",
        "insights",
        "plan_status",
    ):
        assert tools["meta_ads_" + tool].annotations.read_only_hint
    for tool in (
        "preview_budget",
        "preview_pause",
        "execute_approved_plan",
        "reconcile_plan",
    ):
        assert not tools["meta_ads_" + tool].annotations.read_only_hint


def test_reports_are_scoped_and_never_expose_provider_paging_url(meta):
    meta.page = {
        "data": [
            {"account_id": ACCOUNT, "ad_id": AD, "spend": "120.00", "actions": []}
        ],
        "paging": {
            "next": "https://graph.facebook.com/ads?access_token=secret",
            "cursors": {"after": "cursor"},
        },
    }
    report = meta_reporting.insights(
        OWNER,
        ACCOUNT,
        "ad",
        date(2026, 12, 1),
        date(2026, 12, 7),
        AD,
        25,
        None,
    )
    assert report["rows"][0]["spend"] == "120.00"
    assert report["account"]["currency"] == "SEK"
    assert report["next_cursor"] == "cursor" and "secret" not in str(report)
    assert meta.calls[-1][:3] == ("GET", "/insights", AD)
    assert meta.calls[-1][3]["use_unified_attribution_setting"] == "true"
    meta.page["data"][0]["account_id"] = "999"
    with pytest.raises(WriteBlocked, match="kontobunden"):
        meta_reporting.insights(
            OWNER,
            ACCOUNT,
            "ad",
            date(2026, 12, 1),
            date(2026, 12, 7),
            AD,
            25,
            None,
        )


def test_hierarchy_reads_and_currency_values(meta):
    meta.page = {"data": [meta.objects[SET]]}
    result = meta_reporting.list_entities(
        OWNER,
        ACCOUNT,
        "adset",
        25,
        None,
        parent_level="campaign",
        parent_id=CAMPAIGN,
    )
    assert meta.calls[-1][:3] == ("GET", "/adsets", CAMPAIGN)
    assert result["items"][0]["lifetime_budget"] == {
        "amount": "1000.00",
        "amount_minor": 100000,
        "currency": "SEK",
    }
    meta.objects[CAMPAIGN]["account_id"] = "999"
    with pytest.raises(WriteBlocked, match="tillhör"):
        meta_reporting.list_entities(
            OWNER,
            ACCOUNT,
            "adset",
            25,
            None,
            parent_level="campaign",
            parent_id=CAMPAIGN,
        )


def test_budget_approval_browser_owner_csrf_origin_and_verified_readback(
    meta, monkeypatch
):
    async def identity(request):
        return request.headers.get("x-test-owner", OWNER), None

    monkeypatch.setattr(meta_approval, "browser_identity", identity)
    monkeypatch.setattr("ads_mcp.membership.config", lambda **_: {"base_url": BASE_URL})
    route = Route(
        "/meta/approvals/{plan_id}",
        meta_approval.approval_page,
        methods=["GET", "POST"],
    )

    proposal = budget("800.50")
    plan_id = proposal["plan_id"]
    path = "/meta/approvals/" + plan_id
    assert proposal["before"]["amount"] == "600.00"
    assert proposal["after"]["amount_minor"] == 80050
    assert all(call[0] == "GET" for call in meta.calls)
    with pytest.raises(WriteBlocked, match="Godkänn"):
        meta_workflow.execute(OWNER, plan_id)
    with TestClient(Starlette(routes=[route]), base_url=BASE_URL) as client:
        review = client.get(path).text
        assert "Folkness &lt;test&gt;" in review and "800.50 SEK" in review
        csrf = re.search(r'name="csrf" value="([^"]+)"', review)[1]
        assert client.get(path, headers={"x-test-owner": "other"}).status_code == 409
        assert (
            client.post(
                path,
                headers={"origin": "https://other.test"},
                data={"csrf": csrf, "confirm": "Godkänn"},
            ).status_code
            == 409
        )
        assert (
            client.post(
                path,
                headers={"origin": BASE_URL},
                data={"csrf": "wrong", "confirm": "Godkänn"},
            ).status_code
            == 409
        )
        assert (
            client.post(
                path,
                headers={"origin": BASE_URL},
                data={"csrf": csrf, "confirm": "Godkänn"},
            ).status_code
            == 200
        )
    assert all(call[0] == "GET" for call in meta.calls)
    result = meta_workflow.execute(OWNER, plan_id)
    assert result["status"] == "verified" and result["matches_approved_value"]
    assert meta_workflow.execute(OWNER, plan_id)["status"] == "verified"
    assert [call[4] for call in meta.calls if call[0] == "POST"] == [
        {"daily_budget": "80050"}
    ]
    assert meta.calls[-1][:3] == ("GET", "", CAMPAIGN)


def test_budget_currency_role_and_campaign_budget_control(meta):
    with pytest.raises(WriteBlocked, match="samma valuta"):
        budget(currency="NOK")
    with pytest.raises(WriteBlocked, match="Kampanjen har"):
        meta_workflow.preview(
            OWNER, ACCOUNT, "adset", SET, "lifetime_budget", "800", "SEK"
        )
    meta.account["currency"] = "JPY"
    with pytest.raises(WriteBlocked, match="steg"):
        budget(amount="800.01", currency="JPY")
    assert budget(amount="800", currency="JPY")["after"]["amount_minor"] == 800
    meta.account["user_tasks"] = ["ANALYZE"]
    with pytest.raises(WriteBlocked, match="hantera annonser"):
        meta_workflow.preview(OWNER, ACCOUNT, "ad", AD, "status")
    assert all(call[0] == "GET" for call in meta.calls)


def test_execution_stops_after_reconnection_or_snapshot_change(meta):
    plan_id = budget()["plan_id"]
    meta.store.transition(plan_id, "pending_approval", "approved", owner=OWNER)
    meta.connection_id = "reconnected"
    with pytest.raises(WriteBlocked, match="anslutningen har ändrats"):
        meta_workflow.execute(OWNER, plan_id)
    meta.connection_id = "connection"
    meta.objects[CAMPAIGN]["daily_budget"] = "70000"
    assert meta_workflow.execute(OWNER, plan_id)["status"] == "failed"
    assert all(call[0] == "GET" for call in meta.calls)


def test_ambiguous_pause_requires_readback_and_cannot_replay(meta):
    plan_id = meta_workflow.preview(OWNER, ACCOUNT, "ad", AD, "status")["plan_id"]
    meta.store.transition(plan_id, "pending_approval", "approved", owner=OWNER)
    meta.fail_post = True
    assert meta_workflow.execute(OWNER, plan_id)["status"] == "unknown"
    assert meta_workflow.execute(OWNER, plan_id)["status"] == "unknown"
    assert meta_workflow.reconcile(OWNER, plan_id)["current_value"] == "ACTIVE"
    meta.objects[AD]["configured_status"] = "PAUSED"
    recovered = meta_workflow.reconcile(OWNER, plan_id)
    assert recovered["reconciled"] and recovered["status"] == "verified"
    assert len([call for call in meta.calls if call[0] == "POST"]) == 1
    assert meta.store.locked is None
