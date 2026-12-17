import re
import json
from copy import deepcopy
from datetime import date
from types import SimpleNamespace

import pytest
from fastmcp import Client
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from ads_mcp import (
    meta_ad_batches,
    meta_ad_creatives,
    meta_ad_editor,
    meta_ad_specs,
    meta_approval,
    meta_images,
    meta_reels,
    meta_reporting,
    meta_targeting,
    meta_workflow,
)
from ads_mcp.server import mcp
from ads_mcp.write_policy import WriteBlocked

OWNER, ACCOUNT, CAMPAIGN, SET, AD = "member", "123", "456", "789", "944"
BASE_URL = "https://viks.test"
OLD_IMAGE, NEW_IMAGE = "a" * 32, "b" * 32


@pytest.fixture
def meta(monkeypatch):
    class Store:
        records = {}
        locked = None

        def create(self, plan):
            self.records[plan["id"]] = deepcopy(plan)

        def get(self, plan_id):
            return deepcopy(self.records.get(plan_id))

        def get_locked_plan_id(self, customer_id):
            assert customer_id == ACCOUNT
            return self.locked

        def record_progress(self, plan_id, owner, receipt):
            assert self.locked == plan_id
            assert self.records[plan_id]["owner"] == owner
            self.records[plan_id]["progress"] = receipt

        def transition(
            self, plan_id, expected, target, owner, result=None, **kwargs
        ):
            plan = self.records[plan_id]
            assert plan["owner"] == owner and plan["status"] == expected
            if target == "executing":
                if self.locked is not None:
                    raise WriteBlocked("Kontot har redan en osäker ändring.")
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
        ads_scope_status="granted",
        role_field_denied=False,
        proof_account_id=ACCOUNT,
    )

    def graph(conn, method, edge="", *, params=None, object_id=None, data=None):
        state.calls.append((method, edge, object_id, params, data))
        if edge == "/permissions":
            assert method == "GET" and not conn.account_id
            return {
                "data": [
                    {
                        "permission": "ads_management",
                        "status": state.ads_scope_status,
                    }
                ]
            }
        assert conn.account_id == ACCOUNT
        if method == "POST":
            assert (
                store.locked
                and store.records[store.locked]["progress"][
                    "mutation_attempted"
                ]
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
        if object_id is None and (fields := (params or {}).get("fields", "")):
            if state.role_field_denied and "user_tasks" in fields:
                raise meta_images.MetaRejected(
                    "Rollfältet är inte tillgängligt.", code=200
                )
            if (
                "is_prepay_account" in fields
                and state.proof_account_id != ACCOUNT
            ):
                return {
                    **account,
                    "id": f"act_{state.proof_account_id}",
                    "account_id": state.proof_account_id,
                }
        return deepcopy(account if object_id is None else objects[object_id])

    def connection(owner, account_id):
        assert owner == OWNER
        return meta_images.Connection(
            account_id, "fake-token", state.connection_id
        )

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
        "check_website_pixels",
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
    for tool in ("list_assets", "get_ad_set_targeting", "get_ad_creative"):
        assert tools["meta_ads_" + tool].annotations.read_only_hint
    for tool in (
        "preview_create_campaign",
        "preview_create_ad_set",
        "preview_create_ad",
        "preview_ad_approval_batch",
        "execute_ad_approval_batch",
        "preview_edit_ad_set_targeting",
        "preview_edit_ad_creative",
        "preview_add_website_pixel",
    ):
        assert not tools["meta_ads_" + tool].annotations.read_only_hint
    assert "status" not in meta_ad_specs.Campaign.model_fields
    assert "status" not in meta_ad_specs.AdSet.model_fields
    assert "status" not in meta_ad_specs.Ad.model_fields


@pytest.mark.anyio
async def test_website_pixel_check_reads_exact_ads_with_partial_results(meta, monkeypatch):
    from ads_mcp.tools import meta_ads

    pixel = "334261564656219"
    other_pixel = "89345"
    template = meta.objects[AD]
    samples = {
        "101": {"tracking_specs": [
            {"action.type": ["offsite_conversion"], "fb_pixel": [pixel]},
            {"action.type": "offsite_conversion", "fb_pixel": int(other_pixel)},
        ]},
        "102": {"tracking_specs": [
            {"action.type": "offsite_conversion", "fb_pixel": other_pixel},
        ]},
        "103": {"tracking_specs": []},
        "104": {},
        "105": {"tracking_specs": [{"action.type": "offsite_conversion", "fb_pixel": True}]},
        "106": {"account_id": "234", "name": "Other account", "tracking_specs": [
            {"action.type": "offsite_conversion", "fb_pixel": pixel},
        ]},
        "108": {"tracking_specs": [
            {"action.type": ["post_engagement"], "post": pixel},
        ]},
        "109": {"tracking_specs": [
            {"action.type": ["offsite_conversion"], "conversion_id": "456789"},
        ]},
        "110": {"tracking_specs": [
            {"action.type": "offsite_conversion", "fb_pixel": int(pixel)},
            {"action.type": "offsite_conversion"},
        ]},
    }
    for ad_id, data in samples.items():
        meta.objects[ad_id] = {**template, "id": ad_id, **data}
    graph = meta_images.graph

    def selectively_reject(conn, method, edge="", *, params=None, object_id=None, data=None):
        if object_id == "107":
            assert method == "GET" and "tracking_specs" in params["fields"]
            raise meta_images.MetaRejected("Meta avvisade fältet.", code=200)
        return graph(conn, method, edge, params=params, object_id=object_id, data=data)

    monkeypatch.setattr(meta_images, "graph", selectively_reject)
    monkeypatch.setattr(meta_ads, "principal", lambda: OWNER)
    ad_ids = [str(number) for number in range(101, 111)]
    async with Client(mcp) as client:
        response = await client.call_tool(
            "meta_ads_check_website_pixels",
            {"account_id": ACCOUNT, "ad_ids": ad_ids, "expected_pixel_id": pixel},
        )
    result = response.structured_content
    assert result["expected_pixel_id"] == pixel
    assert result["source"] == "ad.tracking_specs"
    items = result["items"]
    assert [item["ad_id"] for item in items] == ad_ids
    assert [item["status"] for item in items] == [
        "match", "different_pixel", "not_listed", "unavailable",
        "unavailable", "unavailable", "unavailable", "not_listed", "unavailable", "match",
    ]
    assert items[0]["pixel_ids_in_tracking_specs"] == [pixel, other_pixel]
    assert items[3]["reason"] == "tracking_specs_unreturned"
    assert items[4]["reason"] == "tracking_specs_incomplete"
    assert items[5] == {"ad_id": "106", "status": "unavailable", "reason": "ad_read_failed"}
    assert items[6]["meta_code"] == 200
    assert items[-1]["pixel_ids_in_tracking_specs"] == [pixel]
    assert all(call[0] == "GET" for call in meta.calls)
    assert all("tracking_specs" in call[3]["fields"] for call in meta.calls if call[2])


def test_reports_are_scoped_and_never_expose_provider_paging_url(meta):
    meta.page = {
        "data": [
            {
                "account_id": ACCOUNT,
                "ad_id": AD,
                "spend": "120.00",
                "actions": [],
            }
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
    monkeypatch.setattr(
        "ads_mcp.membership.config", lambda **_: {"base_url": BASE_URL}
    )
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
        assert (
            client.get(path, headers={"x-test-owner": "other"}).status_code
            == 409
        )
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


@pytest.mark.parametrize("role_state", ["missing", "only_analyze", "rejected"])
def test_meta_partner_can_preview_pause_with_second_account_permission_check(
    meta, role_state
):
    from ads_mcp.tools.status import meta_check

    meta.account.pop("user_tasks")
    if role_state == "only_analyze":
        meta.account["user_tasks"] = ["ANALYZE"]
    if role_state == "rejected":
        meta.role_field_denied = True
    meta.account["is_prepay_account"] = False
    setup = meta_check(OWNER, ACCOUNT)["write_setup"]
    assert setup == {
        "result": "account_role_visible",
        "target": ACCOUNT,
        "evidence": "restricted_account_field",
    }

    proposal = meta_workflow.preview(
        OWNER, ACCOUNT, "campaign", CAMPAIGN, "status"
    )
    assert proposal["status"] == "pending_approval"
    assert proposal["before"] == "ACTIVE" and proposal["after"] == "PAUSED"
    assert "is_prepay_account" not in proposal["account"]
    with pytest.raises(WriteBlocked, match="Godkänn"):
        meta_workflow.execute(OWNER, proposal["plan_id"])
    assert all(call[0] == "GET" for call in meta.calls)
    meta.store.transition(
        proposal["plan_id"], "pending_approval", "approved", owner=OWNER
    )
    assert (
        meta_workflow.execute(OWNER, proposal["plan_id"])["status"]
        == "verified"
    )
    assert len([call for call in meta.calls if call[0] == "POST"]) == 1


def test_partner_write_check_requires_current_scope_and_exact_account(meta):
    from ads_mcp.tools.status import meta_check

    meta.account.pop("user_tasks")
    meta.account["is_prepay_account"] = False
    meta.ads_scope_status = "declined"
    setup = meta_check(OWNER, ACCOUNT)["write_setup"]
    assert setup["result"] == "scope_not_confirmed"
    assert not any(
        "is_prepay_account" in (call[3] or {}).get("fields", "")
        for call in meta.calls
    )
    meta.ads_scope_status = "granted"
    meta.proof_account_id = "321"
    with pytest.raises(WriteBlocked, match="valda annonskontot"):
        meta_workflow.preview(OWNER, ACCOUNT, "campaign", CAMPAIGN, "status")
    assert not meta.store.records
    assert all(call[0] == "GET" for call in meta.calls)


def test_partner_role_is_checked_again_after_approval(meta):
    meta.account.pop("user_tasks")
    meta.account["is_prepay_account"] = False
    proposal = meta_workflow.preview(
        OWNER, ACCOUNT, "campaign", CAMPAIGN, "status"
    )
    meta.store.transition(
        proposal["plan_id"], "pending_approval", "approved", owner=OWNER
    )
    meta.ads_scope_status = "expired"
    assert (
        meta_workflow.execute(OWNER, proposal["plan_id"])["status"] == "failed"
    )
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
    plan_id = meta_workflow.preview(OWNER, ACCOUNT, "ad", AD, "status")[
        "plan_id"
    ]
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


@pytest.fixture
def editor_meta(meta, monkeypatch):
    base = meta_images.graph
    meta.objects[SET]["targeting"] = {
        "geo_locations": {"countries": ["SE"], "location_types": ["home"]},
        "age_min": 25,
        "age_max": 65,
        "publisher_platforms": ["facebook"],
        "facebook_positions": ["feed"],
        "effective_facebook_positions": ["feed"],
        "excluded_custom_audiences": [{"id": "321", "name": "Köpt tidigare"}],
    }
    meta.objects[AD]["creative"] = {"id": "555"}
    meta.objects["555"] = {
        "id": "555",
        "account_id": ACCOUNT,
        "name": "Ursprung",
        "url_tags": "utm_source=meta",
        "object_story_spec": {
            "page_id": "222",
            "link_data": {
                "link": "https://example.test/produkt",
                "message": "Tidigare text",
                "image_hash": OLD_IMAGE,
                "name": "Tidigare rubrik",
                "description": "Original",
            },
        },
    }
    meta.active_images = {OLD_IMAGE, NEW_IMAGE}
    meta.fail_step = None

    def graph(conn, method, edge="", *, params=None, object_id=None, data=None):
        if method == "GET" and edge == "/adimages":
            meta.calls.append((method, edge, object_id, params, data))
            return {
                "data": [
                    {
                        "hash": value,
                        "name": value[:3] + ".png",
                        "height": 1080,
                        "width": 1080,
                        "status": "ACTIVE",
                        "original_width": 1080,
                        "original_height": 1920 if value == NEW_IMAGE else 1080,
                        "url": "https://scontent.example.fbcdn.net/example.jpg",
                    }
                    for value in json.loads(params["hashes"])
                    if value in meta.active_images
                ]
            }
        if method == "GET":
            return base(
                conn,
                method,
                edge,
                params=params,
                object_id=object_id,
                data=data,
            )
        meta.calls.append((method, edge, object_id, params, data))
        if data.get("execution_options") == '["validate_only"]':
            assert meta.store.locked is None
            assert edge in {"/adcreatives", "/ads"} or object_id == AD
            return {"success": True}
        current = meta.store.records[meta.store.locked]["progress"]
        assert current["mutation_attempted"]
        if current["last_step"] == meta.fail_step:
            raise WriteBlocked("Osäkert skrivresultat.")
        values = {
            key: (
                json.loads(value)
                if value[0] in "[{" or value in {"true", "false"}
                else value
            )
            for key, value in data.items()
        }
        if edge:
            entity_id = str(1000 + len(meta.objects))
            if edge == "/ads" and not values["creative"].get("creative_id"):
                new_creative_id = str(10000 + len(meta.objects))
                meta.objects[new_creative_id] = {
                    **values["creative"],
                    "id": new_creative_id,
                    "account_id": ACCOUNT,
                }
                values["creative"] = {"id": new_creative_id}
            elif edge == "/ads":
                values["creative"] = {"id": values["creative"]["creative_id"]}
            meta.objects[entity_id] = {
                **values,
                "id": entity_id,
                "account_id": ACCOUNT,
                "configured_status": values.get("status"),
                "effective_status": values.get("status"),
            }
            if edge == "/ads":
                meta.objects[entity_id]["campaign_id"] = meta.objects[
                    values["adset_id"]
                ]["campaign_id"]
            return {"id": entity_id}
        if "creative" in values:
            assert (
                current["created_creative_id"]
                == values["creative"]["creative_id"]
            )
            values["creative"] = {"id": values["creative"]["creative_id"]}
        meta.objects[object_id].update(values)
        return {"success": True}

    monkeypatch.setattr(meta_images, "graph", graph)
    return meta


def approve(editor_meta, proposal):
    editor_meta.store.transition(
        proposal["plan_id"], "pending_approval", "approved", owner=OWNER
    )


def batch_ad(name, ad_set_id=SET):
    return meta_ad_editor.preview_create(
        OWNER, ACCOUNT, "ad",
        meta_ad_specs.Ad(name=name, ad_set_id=ad_set_id, creative_id="555"),
    )["plan_id"]


def test_batch_browser_approves_selected_ads_then_remaining_ads(editor_meta, monkeypatch):
    async def identity(request):
        return request.headers.get("x-test-owner", OWNER), None

    def approve_members(owner, members):
        for member in members:
            editor_meta.store.transition(member["id"], "pending_approval", "approved", owner)

    monkeypatch.setattr(meta_approval, "browser_identity", identity)
    monkeypatch.setattr("ads_mcp.membership.config", lambda **_: {"base_url": BASE_URL})
    monkeypatch.setattr(editor_meta.store, "approve_ad_plans", approve_members, raising=False)
    editor_meta.objects["790"] = {
        **editor_meta.objects[SET], "id": "790", "name": "Fas 2",
    }
    ids = [batch_ad(f"Annons <{i}>", SET if i < 3 else "790") for i in range(14)]
    batch = meta_ad_batches.create(OWNER, ids)
    batch_id = batch["batch_id"]
    route = Route(
        "/meta/approval-batches/{batch_id}",
        meta_approval.batch_approval_page,
        methods=["GET", "POST"],
    )
    assert meta_ad_batches.execute(OWNER, batch_id, 5)["processed_plan_ids"] == []

    def form_from(review, mode, selection=None):
        assert review.status_code == 200
        form = {
            "csrf": re.search(r'name="csrf" value="([^"]+)"', review.text)[1],
            "mode": mode,
            "confirm": "Godkänn",
        }
        if selection:
            form["plan_id"] = selection
        return form

    with TestClient(Starlette(routes=[route]), base_url=BASE_URL) as client:
        path = batch["approval_url"]
        review = client.get(path)
        assert "Annons &lt;0&gt;" in review.text and "Fas 2" in review.text
        assert NEW_IMAGE not in review.text and OLD_IMAGE in review.text
        assert review.text.count('name="plan_id"') == 14
        assert client.get(path, headers={"x-test-owner": "other"}).status_code == 409
        headers = {"origin": BASE_URL}
        unrelated = batch_ad("Annons utanför granskningen")
        form = form_from(review, "selected", [ids[0], unrelated])
        assert client.post(path, headers=headers, data=form).status_code == 409
        form = form_from(review, "selected", ids[:3])
        assert client.post(path, data=form).status_code == 409
        assert client.post(path, headers=headers, data=form).status_code == 200
        assert client.post(path, headers=headers, data=form).status_code == 409
        assert not [entry for entry in editor_meta.calls if entry[0] == "POST"]

        result = meta_ad_batches.execute(OWNER, batch_id, 5)
        assert result["processed_plan_ids"] == ids[:3]
        assert [row["status"] for row in result["items"]] == (
            ["verified"] * 3 + ["pending_approval"] * 11
        )
        for row in result["items"][:3]:
            assert editor_meta.objects[row["ad_id"]]["configured_status"] == "PAUSED"
        assert meta_ad_batches.execute(OWNER, batch_id, 5)["processed_plan_ids"] == []

        form = form_from(client.get(path), "all", ids[3:])
        assert client.post(path, headers=headers, data=form).status_code == 200

    assert meta_ad_batches.execute(OWNER, batch_id, 10)["processed_plan_ids"] == ids[3:13]
    result = meta_ad_batches.execute(OWNER, batch_id, 5)
    assert result["processed_plan_ids"] == ids[13:]
    assert all(row["status"] == "verified" for row in result["items"])
    assert editor_meta.store.get(unrelated)["status"] == "pending_approval"
    assert len({row["ad_id"] for row in result["items"]}) == 14


def test_batch_rejects_mixed_campaigns_and_stops_at_uncertain_creation(editor_meta):
    first = batch_ad("En")
    editor_meta.objects["790"] = {
        **editor_meta.objects[SET], "id": "790", "campaign_id": "457",
    }
    wrong_campaign = batch_ad("Annan kampanj", "790")
    with pytest.raises(WriteBlocked, match="samma annonskonto och kampanj"):
        meta_ad_batches.create(OWNER, [first, wrong_campaign])
    with pytest.raises(WriteBlocked, match="pausade annonser"):
        meta_ad_batches.create(OWNER, [first, budget()["plan_id"]])
    second = batch_ad("Två")
    batch = meta_ad_batches.create(OWNER, [first, second])
    for plan_id in [first, second]:
        approve(editor_meta, {"plan_id": plan_id})
    editor_meta.fail_step = "create_object"
    result = meta_ad_batches.execute(OWNER, batch["batch_id"], 5)
    assert [row["status"] for row in result["items"]] == ["unknown", "approved"]
    meta_ad_batches.execute(OWNER, batch["batch_id"], 5)
    assert len([entry for entry in editor_meta.calls if entry[0] == "POST"]) == 1


PIXEL = "334261564656219"


@pytest.mark.parametrize("existing", [
    [],
    [{"action.type": "link_click", "post": "1234"}],
])
def test_add_website_pixel_to_existing_ad_after_approval(editor_meta, existing):
    row = editor_meta.objects[AD]
    row["tracking_specs"] = existing
    before = deepcopy(row)
    proposal = meta_ad_editor.preview_add_website_pixel(OWNER, ACCOUNT, AD, PIXEL)
    assert str(PIXEL) in meta_approval.render_review(
        editor_meta.store.get(proposal["plan_id"])["change"]
    )
    expected = [*existing, {"action.type": ["offsite_conversion"], "fb_pixel": [PIXEL]}]
    [validation] = [call for call in editor_meta.calls if call[0] == "POST"]
    assert validation[1:3] == ("", AD)
    assert validation[4]["execution_options"] == '["validate_only"]'
    assert json.loads(validation[4]["tracking_specs"]) == expected

    with pytest.raises(WriteBlocked, match="Godkänn"):
        meta_workflow.execute(OWNER, proposal["plan_id"])
    assert row == before
    approve(editor_meta, proposal)
    result = meta_workflow.execute(OWNER, proposal["plan_id"])
    assert result["status"] == "verified" and result["entity_id"] == AD
    assert row == {**before, "tracking_specs": expected}
    posts = [call for call in editor_meta.calls if call[0] == "POST"]
    assert len(posts) == 2 and posts[-1][2] == AD
    assert set(posts[-1][4]) == {"tracking_specs"}


def test_pixel_preflight_rejection_creates_no_plan(editor_meta, monkeypatch):
    editor_meta.objects[AD]["tracking_specs"] = []
    graph = meta_images.graph

    def reject(conn, method, edge="", *, params=None, object_id=None, data=None):
        if method == "POST":
            assert object_id == AD and data["execution_options"] == '["validate_only"]'
            raise meta_images.MetaRejected("Meta avvisade uppdateringen.", code=100)
        return graph(conn, method, edge, params=params, object_id=object_id, data=data)

    monkeypatch.setattr(meta_images, "graph", reject)
    with pytest.raises(WriteBlocked, match="avvisade"):
        meta_ad_editor.preview_add_website_pixel(OWNER, ACCOUNT, AD, PIXEL)
    assert not editor_meta.store.records
    assert editor_meta.objects[AD]["tracking_specs"] == []


def test_tracking_drift_blocks_approved_pixel_change(editor_meta):
    row = editor_meta.objects[AD]
    row["tracking_specs"] = []
    proposal = meta_ad_editor.preview_add_website_pixel(OWNER, ACCOUNT, AD, PIXEL)
    approve(editor_meta, proposal)
    row["tracking_specs"] = [{"action.type": "link_click", "post": "1234"}]
    result = meta_workflow.execute(OWNER, proposal["plan_id"])
    assert result["status"] == "failed"
    [validation] = [call for call in editor_meta.calls if call[0] == "POST"]
    assert validation[4]["execution_options"] == '["validate_only"]'


def test_tracking_needs_pixel_readback_and_reconciles_without_replaying(editor_meta, monkeypatch):
    row = editor_meta.objects[AD]
    row["tracking_specs"] = []
    proposal = meta_ad_editor.preview_add_website_pixel(OWNER, ACCOUNT, AD, PIXEL)
    approve(editor_meta, proposal)
    graph = meta_images.graph

    def delay(conn, method, edge="", *, params=None, object_id=None, data=None):
        response = graph(conn, method, edge, params=params, object_id=object_id, data=data)
        if method == "POST":
            row["tracking_specs"] = []
        return response

    monkeypatch.setattr(meta_images, "graph", delay)
    result = meta_workflow.execute(OWNER, proposal["plan_id"])
    assert result["status"] == "unknown"
    assert result["verification_differences"] == [{
        "field": "tracking_specs.fb_pixel", "expected": [PIXEL], "actual": [],
    }]
    row["tracking_specs"] = [{"action.type": "offsite_conversion", "fb_pixel": PIXEL}]
    result = meta_workflow.reconcile(OWNER, proposal["plan_id"])
    assert result["status"] == "verified" and result["reconciled"]
    assert sum(call[0] == "POST" for call in editor_meta.calls) == 2


def test_create_paused_ad_with_explicit_pixel(editor_meta):
    ad = meta_ad_specs.Ad(
        name="Ny annons med webbplatspixel",
        ad_set_id=SET,
        creative_id="555",
        website_pixel_id=PIXEL,
    )
    proposal = meta_ad_editor.preview_create(OWNER, ACCOUNT, "ad", ad)
    [validation] = [call for call in editor_meta.calls if call[0] == "POST"]
    assert validation[1] == "/ads"
    assert validation[4]["status"] == "PAUSED"
    assert validation[4]["execution_options"] == '["validate_only"]'
    approve(editor_meta, proposal)
    result = meta_workflow.execute(OWNER, proposal["plan_id"])
    assert result["status"] == "verified" and result["configured_status"] == "PAUSED"
    report = meta_reporting.check_website_pixels(
        OWNER, ACCOUNT, [result["entity_id"]], PIXEL
    )
    assert report["items"][0]["status"] == "match"


def test_creates_full_hierarchy_paused_only_after_each_approval(editor_meta):
    campaign = meta_ad_editor.preview_create(
        OWNER,
        ACCOUNT,
        "campaign",
        meta_ad_specs.Campaign(
            name="Webbförsäljning",
            objective="OUTCOME_SALES",
            special_ad_categories=[],
        ),
    )
    assert campaign["after"]["status"] == "PAUSED"
    assert all(call[0] == "GET" for call in editor_meta.calls)
    with pytest.raises(WriteBlocked, match="Godkänn"):
        meta_workflow.execute(OWNER, campaign["plan_id"])
    approve(editor_meta, campaign)
    created = meta_workflow.execute(OWNER, campaign["plan_id"])
    assert created["status"] == "verified"
    ad_set = meta_ad_editor.preview_create(
        OWNER,
        ACCOUNT,
        "adset",
        meta_ad_specs.AdSet(
            name="Sverige",
            campaign_id=created["entity_id"],
            optimization_goal="OFFSITE_CONVERSIONS",
            pixel_id="889",
            conversion_event="PURCHASE",
            budget={"amount": "250", "currency": "SEK"},
            targeting={"countries": ["SE"]},
            placements={"mode": "manual", "instagram": ["stream", "reels"]},
        ),
    )
    assert ad_set["after"]["daily_budget"]["amount"] == "250.00"
    approve(editor_meta, ad_set)
    created_set = meta_workflow.execute(OWNER, ad_set["plan_id"])
    assert created_set["status"] == "verified"
    ad = meta_ad_editor.preview_create(
        OWNER,
        ACCOUNT,
        "ad",
        meta_ad_specs.Ad(
            name="Ny bildannons",
            ad_set_id=created_set["entity_id"],
            website_creative={
                "page_id": "222",
                "url": "https://example.test/product",
                "primary_text": "Ny text",
                "headline": "Rubrik",
                "call_to_action": "SHOP_NOW",
                "image_hash": NEW_IMAGE,
            },
        ),
    )
    assert ad["images"][0]["hash"] == NEW_IMAGE
    approve(editor_meta, ad)
    result = meta_workflow.execute(OWNER, ad["plan_id"])
    assert result["status"] == "verified"
    posts = [call for call in editor_meta.calls if call[0] == "POST"]
    assert [call[1] for call in posts] == ["/campaigns", "/adsets", "/ads"]
    assert all(call[4]["status"] == "PAUSED" for call in posts)
    assert (
        meta_workflow.execute(OWNER, ad["plan_id"])["entity_id"]
        == result["entity_id"]
    )
    assert editor_meta.calls[-1][0] == "GET"


def test_reconcile_existing_carousel_reports_each_difference_without_replay(
    editor_meta, monkeypatch
):
    def carousel(name):
        return meta_ad_editor.preview_create(
            OWNER,
            ACCOUNT,
            "ad",
            meta_ad_specs.Ad(
                name=name,
                ad_set_id=SET,
                website_creative={
                    "page_id": "222",
                    "primary_text": name,
                    "url": "https://example.test/produkt",
                    "call_to_action": "LEARN_MORE",
                    "carousel_cards": [
                        {
                            "image_hash": image,
                            "headline": f"Kort {index}",
                            "url": "https://example.test/produkt",
                        }
                        for index, image in enumerate(
                            (OLD_IMAGE, NEW_IMAGE, OLD_IMAGE), start=1
                        )
                    ],
                },
            ),
        )

    graph = meta_images.graph

    def meta_readback(conn, method, edge="", *, params=None, object_id=None, data=None):
        result = graph(conn, method, edge, params=params, object_id=object_id, data=data)
        if method == "POST" and edge == "/ads":
            ad = editor_meta.objects[result["id"]]
            ad["effective_status"] = "IN_PROCESS"
            creative = editor_meta.objects[ad["creative"]["id"]]
            link_data = creative["object_story_spec"]["link_data"]
            original_cards.extend(link_data.pop("child_attachments"))
        return result

    original_cards = []
    monkeypatch.setattr(meta_images, "graph", meta_readback)
    approved_name = "Karusell | Leicht Westchester | Copy 1"
    svagertorp = carousel(approved_name)
    ystad = carousel("Ystad")
    svagertorp_plan = svagertorp["plan_id"]
    ystad_plan = ystad["plan_id"]
    approve(editor_meta, svagertorp)
    execution = meta_workflow.execute(OWNER, svagertorp_plan)
    ad_id = execution["created_object_id"]
    assert execution["status"] == "unknown"
    assert execution["entity_id"] == ad_id
    assert execution["configured_status"] == "PAUSED"
    assert execution["verification_differences"] == [{
        "field": "creative.object_story_spec.link_data.child_attachments",
        "expected": {"type": "array", "length": 3},
        "actual": None,
    }]
    assert meta_workflow.status(OWNER, svagertorp_plan)["verification_differences"]
    assert editor_meta.store.locked == svagertorp_plan

    # Simulate later Meta read-back and an old, expired approval.
    ad = editor_meta.objects[ad_id]
    ad["effective_status"] = "PENDING_REVIEW"
    creative = editor_meta.objects[ad["creative"]["id"]]
    link_data = creative["object_story_spec"]["link_data"]
    link_data["child_attachments"] = deepcopy(original_cards)
    link_data["child_attachments"][1]["image_hash"] = OLD_IMAGE
    link_data["child_attachments"][0]["description"] = "Extra provider field"
    suffix = " 2026-12-12-" + "f" * 32
    creative["name"] = "Annat namn" + suffix
    editor_meta.store.records[svagertorp_plan]["expires_at"] = 0
    before = len(editor_meta.calls)
    with pytest.raises(WriteBlocked, match="stämmer inte"):
        meta_workflow.reconcile(OWNER, account_id=ACCOUNT, created_object_id=AD)
    with pytest.raises(WriteBlocked, match="din användare"):
        meta_workflow.reconcile("other", account_id=ACCOUNT, created_object_id=ad_id)
    assert len(editor_meta.calls) == before

    checked = meta_workflow.reconcile(
        OWNER, account_id=ACCOUNT, created_object_id=ad_id
    )
    assert checked["plan_id"] == svagertorp_plan and checked["status"] == "unknown"
    assert checked["effective_status"] == "PENDING_REVIEW"
    assert checked["matches_approved_value"] is False
    assert checked["verification_differences"] == [
        {"field": "creative.name", "expected": approved_name, "actual": creative["name"]},
        {
            "field": "creative.object_story_spec.link_data.child_attachments[2].image_hash",
            "expected": NEW_IMAGE,
            "actual": OLD_IMAGE,
        },
    ]
    assert editor_meta.store.locked == svagertorp_plan
    creative["name"] = approved_name + suffix
    checked = meta_workflow.reconcile(
        OWNER, svagertorp_plan, created_object_id=ad_id
    )
    assert checked["status"] == "unknown"
    assert [
        item["field"] for item in checked["verification_differences"]
    ] == ["creative.object_story_spec.link_data.child_attachments[2].image_hash"]
    link_data["child_attachments"][1]["image_hash"] = NEW_IMAGE
    ad["name"] = creative["name"]
    checked = meta_workflow.reconcile(
        OWNER, svagertorp_plan, created_object_id=ad_id
    )
    assert checked["status"] == "unknown"
    assert checked["verification_differences"] == [
        {"field": "name", "expected": approved_name, "actual": ad["name"]},
    ]
    assert editor_meta.store.locked == svagertorp_plan
    ad["name"] = approved_name
    recovered = meta_workflow.reconcile(
        OWNER, account_id=ACCOUNT, created_object_id=ad_id
    )
    assert recovered["reconciled"] and recovered["status"] == "verified"
    assert recovered["entity_id"] == ad_id
    assert editor_meta.store.locked is None
    assert meta_workflow.status(OWNER, ystad_plan)["status"] == "pending_approval"
    with pytest.raises(WriteBlocked, match="Godkänn"):
        meta_workflow.execute(OWNER, ystad_plan)
    assert all(call[0] == "GET" for call in editor_meta.calls[before:])
    posts = [call for call in editor_meta.calls if call[0] == "POST"]
    assert [call[1] for call in posts] == ["/ads"]
    assert json.loads(posts[0][4]["creative"])["name"] == approved_name


def test_targeting_preserves_unedited_criteria_and_rechecks_snapshot(
    editor_meta,
):
    proposal = meta_ad_editor.preview_targeting(
        OWNER,
        ACCOUNT,
        SET,
        meta_ad_specs.Targeting(countries=["NO"]),
        meta_ad_specs.Placements(mode="manual", instagram=["reels", "story"]),
    )
    assert proposal["after"]["geo_locations"] == {
        "countries": ["NO"],
        "location_types": ["home"],
    }
    assert proposal["after"]["excluded_custom_audiences"] == [
        {"id": "321", "name": "Köpt tidigare"}
    ]
    assert "effective_facebook_positions" not in proposal["after"]
    assert "facebook_positions" not in proposal["after"]
    assert proposal["after"]["age_min"] == 25
    approve(editor_meta, proposal)
    result = meta_workflow.execute(OWNER, proposal["plan_id"])
    assert (
        result["status"] == "verified"
        and result["configured_status"] == "ACTIVE"
    )
    assert editor_meta.objects[SET]["targeting"]["publisher_platforms"] == [
        "instagram"
    ]
    second = meta_ad_editor.preview_targeting(
        OWNER, ACCOUNT, SET, meta_ad_specs.Targeting(age_min=30), None
    )
    editor_meta.objects[SET]["targeting"]["age_min"] = 28
    approve(editor_meta, second)
    assert meta_workflow.execute(OWNER, second["plan_id"])["status"] == "failed"
    assert len([item for item in editor_meta.calls if item[0] == "POST"]) == 1


def test_video_ad_requires_confirmed_upload_and_is_created_paused(
    editor_meta, monkeypatch
):
    from ads_mcp import meta_drive
    from ads_mcp.meta_approval import render_review

    receipt = {
        "video_id": "979",
        "filename": "Elon <video>.mp4",
        "processing": "ready",
    }
    checked = []

    def require_video(owner, connection, plan_id, video_id):
        assert (owner, connection.account_id, plan_id, video_id) == (
            OWNER,
            ACCOUNT,
            "a" * 32,
            receipt["video_id"],
        )
        checked.append(video_id)
        return receipt

    monkeypatch.setattr(meta_drive, "require_uploaded_video", require_video)
    ad = meta_ad_specs.Ad(
        name="Ny videoannons",
        ad_set_id=SET,
        website_creative={
            "page_id": "222",
            "url": "https://example.test/produkt",
            "primary_text": "Ny text",
            "headline": "Rubrik",
            "description": "Beskrivning",
            "call_to_action": "SHOP_NOW",
            "video": {
                "video_id": "979",
                "upload_plan_id": "a" * 32,
                "thumbnail_image_hash": NEW_IMAGE,
            },
        },
    )
    proposal = meta_ad_editor.preview_create(OWNER, ACCOUNT, "ad", ad)
    assert proposal["video_source"]["video_id"] == "979"
    review = render_review(editor_meta.store.get(proposal["plan_id"])["change"])
    assert "Elon &lt;video&gt;.mp4" in review
    preview_posts = [call for call in editor_meta.calls if call[0] == "POST"]
    assert [call[1] for call in preview_posts] == ["/adcreatives"]
    assert preview_posts[0][4]["execution_options"] == '["validate_only"]'
    with pytest.raises(WriteBlocked, match="Godkänn"):
        meta_workflow.execute(OWNER, proposal["plan_id"])
    approve(editor_meta, proposal)
    result = meta_workflow.execute(OWNER, proposal["plan_id"])
    assert (
        result["status"] == "verified"
        and result["configured_status"] == "PAUSED"
    )
    assert checked == ["979", "979"]
    assert [call[1] for call in editor_meta.calls if call[0] == "POST"] == [
        "/adcreatives",
        "/ads",
    ]


def test_edit_creative_replaces_material_in_same_ad_and_leaves_other_ads_untouched(
    editor_meta,
):
    original = deepcopy(editor_meta.objects["555"])
    proposal = meta_ad_editor.preview_creative(
        OWNER,
        ACCOUNT,
        AD,
        meta_ad_specs.CreativeEdit(
            primary_text="Ny text", image_hash=NEW_IMAGE
        ),
    )
    assert (
        proposal["before"]["object_story_spec"]["link_data"]["message"]
        == "Tidigare text"
    )
    assert len(proposal["images"]) == 2
    assert all(call[0] == "GET" for call in editor_meta.calls)
    approve(editor_meta, proposal)
    result = meta_workflow.execute(OWNER, proposal["plan_id"])
    assert result["status"] == "verified" and result["entity_id"] == AD
    assert result["configured_status"] == "ACTIVE"
    assert editor_meta.objects["555"] == original
    assert (
        editor_meta.objects[AD]["creative"]["id"]
        == result["created_creative_id"]
    )
    assert (
        editor_meta.objects[result["created_creative_id"]]["url_tags"]
        == "utm_source=meta"
    )
    assert [call[2] for call in editor_meta.calls if call[0] == "POST"] == [
        None,
        AD,
    ]


def test_creative_partial_failure_retains_receipt_and_never_replays(
    editor_meta,
):
    proposal = meta_ad_editor.preview_creative(
        OWNER,
        ACCOUNT,
        AD,
        meta_ad_specs.CreativeEdit(headline="Ny rubrik"),
    )
    approve(editor_meta, proposal)
    editor_meta.fail_step = "attach_creative"
    result = meta_workflow.execute(OWNER, proposal["plan_id"])
    assert result["status"] == "unknown" and result["created_creative_id"]
    assert (
        meta_workflow.execute(OWNER, proposal["plan_id"])["status"] == "unknown"
    )
    assert editor_meta.objects[AD]["creative"]["id"] == "555"
    editor_meta.objects[AD]["creative"]["id"] = result["created_creative_id"]
    assert (
        meta_workflow.reconcile(OWNER, proposal["plan_id"])["status"]
        == "verified"
    )
    assert len([call for call in editor_meta.calls if call[0] == "POST"]) == 2


def test_variant_and_carousel_edits_keep_labels_and_other_cards():
    original = {
        "object_story_spec": {
            "page_id": "222",
            "link_data": {
                "child_attachments": [
                    {"name": "Första", "image_hash": OLD_IMAGE},
                    {"name": "Andra", "image_hash": NEW_IMAGE},
                ]
            },
        }
    }
    before, after = meta_ad_creatives.change_assets(
        original,
        meta_ad_specs.CreativeEdit(
            carousel_cards=[{"position": 2, "headline": "Ändrad"}]
        ),
    )
    assert before == original
    assert (
        after["object_story_spec"]["link_data"]["child_attachments"][0]["name"]
        == "Första"
    )
    assert (
        after["object_story_spec"]["link_data"]["child_attachments"][1]["name"]
        == "Ändrad"
    )
    feed = {
        "object_story_spec": {
            "page_id": "222",
            "link_data": {"link": "https://example.test"},
        },
        "asset_feed_spec": {
            "images": [{"hash": OLD_IMAGE, "adlabels": [{"name": "story"}]}],
            "asset_customization_rules": [{"image_label": {"name": "story"}}],
        },
    }
    _, changed = meta_ad_creatives.change_assets(
        feed,
        meta_ad_specs.CreativeEdit(
            variants=[
                {"position": 1, "asset_type": "image", "value": NEW_IMAGE}
            ]
        ),
    )
    assert changed["asset_feed_spec"]["images"] == [
        {"hash": NEW_IMAGE, "adlabels": [{"name": "story"}]}
    ]
    assert (
        changed["asset_feed_spec"]["asset_customization_rules"]
        == feed["asset_feed_spec"]["asset_customization_rules"]
    )


@pytest.mark.parametrize(
    "meta_behavior",
    ["preserve", "drop_options", "reject_validation", "drop_screenshot", "change_screenshot"],
)
def test_carousel_replacement_validates_and_preserves_known_options_before_attach(
    editor_meta, monkeypatch, meta_behavior
):
    original = editor_meta.objects["555"]
    link = original["object_story_spec"]["link_data"]
    del link["image_hash"]
    link["child_attachments"] = [
        {"name": "Första", "image_hash": OLD_IMAGE, "link": link["link"]},
        {"name": "Andra", "image_hash": OLD_IMAGE, "link": link["link"]},
    ]
    original["portrait_customizations"] = {"carousel_delivery_mode": "fixed_num_cards"}
    original["creative_sourcing_spec"] = {
        "duplication_source": "test creative",
        "destination_screenshot_spec": {"is_enabled": False},
    }
    initial = deepcopy(original)
    graph = meta_images.graph

    def meta_readback(conn, method, edge="", *, params=None, object_id=None, data=None):
        response = graph(conn, method, edge, params=params, object_id=object_id, data=data)
        if method == "POST" and edge == "/adcreatives":
            validation = "execution_options" in data
            if validation and meta_behavior == "reject_validation":
                return {"success": False}
            if not validation:
                replacement = editor_meta.objects[response["id"]]
                sourcing = replacement["creative_sourcing_spec"]
                if meta_behavior == "drop_options":
                    replacement.pop("portrait_customizations")
                if meta_behavior == "drop_screenshot":
                    sourcing.pop("destination_screenshot_spec")
                if meta_behavior == "change_screenshot":
                    sourcing["destination_screenshot_spec"]["is_enabled"] = True
        return response

    monkeypatch.setattr(meta_images, "graph", meta_readback)
    edit = meta_ad_specs.CreativeEdit(
        carousel_cards=[{"position": 2, "image_hash": NEW_IMAGE}]
    )
    assert meta_ad_editor.ad_material(OWNER, ACCOUNT, AD)["carousel_image_copy_blockers"] == []
    if meta_behavior == "reject_validation":
        with pytest.raises(WriteBlocked, match="portrait_customizations"):
            meta_ad_editor.preview_creative(OWNER, ACCOUNT, AD, edit)
        assert not editor_meta.store.records
        assert editor_meta.objects[AD]["creative"] == {"id": "555"}
        return

    proposal = meta_ad_editor.preview_creative(OWNER, ACCOUNT, AD, edit)
    [validation] = [call for call in editor_meta.calls if call[0] == "POST"]
    assert validation[4]["execution_options"] == '["validate_only"]'
    assert json.loads(validation[4]["creative_sourcing_spec"]) == initial["creative_sourcing_spec"]
    assert editor_meta.objects[AD]["creative"] == {"id": "555"}
    assert editor_meta.objects["555"] == initial
    with pytest.raises(WriteBlocked, match="Godkänn"):
        meta_workflow.execute(OWNER, proposal["plan_id"])
    approve(editor_meta, proposal)
    result = meta_workflow.execute(OWNER, proposal["plan_id"])
    assert editor_meta.objects["555"] == initial
    assert editor_meta.objects[AD]["configured_status"] == "ACTIVE"
    if meta_behavior.startswith("drop_") or meta_behavior == "change_screenshot":
        assert result["status"] == "failed"
        field = (
            "portrait_customizations" if meta_behavior == "drop_options"
            else "creative_sourcing_spec.destination_screenshot_spec"
        )
        assert f"creative.{field}" in result["message"]
        assert editor_meta.objects[AD]["creative"] == {"id": "555"}
        return

    assert result["status"] == "verified" and result["entity_id"] == AD
    updated = editor_meta.objects[editor_meta.objects[AD]["creative"]["id"]]
    assert updated["portrait_customizations"] == initial["portrait_customizations"]
    assert updated["creative_sourcing_spec"] == initial["creative_sourcing_spec"]
    assert updated["url_tags"] == initial["url_tags"]
    assert updated["object_story_spec"]["link_data"]["child_attachments"] == [
        link["child_attachments"][0],
        {**link["child_attachments"][1], "image_hash": NEW_IMAGE},
    ]


def test_carousel_replacement_reports_exact_catalog_and_platform_blockers(editor_meta):
    original = editor_meta.objects["555"]
    original["object_story_spec"]["link_data"]["child_attachments"] = [
        {"image_hash": OLD_IMAGE}, {"image_hash": OLD_IMAGE},
    ]
    original["creative_sourcing_spec"] = {"associated_product_set_id": "222"}
    original["platform_customizations"] = {"instagram": {"image_hash": OLD_IMAGE}}
    edit = meta_ad_specs.CreativeEdit(
        carousel_cards=[{"position": 1, "image_hash": NEW_IMAGE}]
    )
    details = meta_ad_editor.ad_material(OWNER, ACCOUNT, AD)
    assert details["carousel_image_copy_blockers"] == [
        "platform_customizations", "creative_sourcing_spec.associated_product_set_id"
    ]
    with pytest.raises(WriteBlocked, match="creative_sourcing_spec.associated_product_set_id"):
        meta_ad_editor.preview_creative(OWNER, ACCOUNT, AD, edit)
    assert not editor_meta.store.records
    assert all(call[0] == "GET" for call in editor_meta.calls)


def test_automatic_placements_checks_old_positions_after_write():
    before = {
        "publisher_platforms": ["instagram"],
        "instagram_positions": ["story"],
        "device_platforms": ["mobile"],
    }
    after = meta_targeting.merge(
        before, placements=meta_ad_specs.Placements(mode="automatic")
    )
    assert after == {"device_platforms": ["mobile"]}
    assert not meta_targeting.matches(before, after, before)
    assert meta_targeting.matches(
        {**after, "effective_instagram_positions": ["story"]}, after, before
    )


def test_reels_validation_changes_only_the_dedicated_card(editor_meta):
    original = editor_meta.objects["555"]
    original["asset_feed_spec"] = {
        "images": [{"hash": OLD_IMAGE, "adlabels": [{"name": "source"}]}],
        "carousels": [
            {
                "adlabels": [{"name": label}],
                "child_attachments": [
                    {"image_label": {"name": "source"}},
                    {"image_label": {"name": "source"}},
                ],
            }
            for label in ("reels", "default")
        ],
        "asset_customization_rules": [
            {
                "customization_spec": meta_reels.REELS,
                "carousel_label": {"name": "reels"},
            },
            {"customization_spec": {}, "carousel_label": {"name": "default"}},
        ],
    }
    checked = meta_reels.validate(
        OWNER,
        ACCOUNT,
        AD,
        [meta_reels.ReelsImage(card=1, image_hash=NEW_IMAGE)],
    )
    assert (
        checked["status"] == "creative_spec_validated"
        and not checked["applied"]
    )
    request = editor_meta.calls[-1]
    assert request[:3] == ("POST", "/adcreatives", None)
    assert request[4]["execution_options"] == '["validate_only"]'
    after = json.loads(request[4]["asset_feed_spec"])
    assert after["carousels"][1] == original["asset_feed_spec"]["carousels"][1]
    assert (
        after["carousels"][0]["child_attachments"][1]
        == original["asset_feed_spec"]["carousels"][0]["child_attachments"][1]
    )
    assert (
        after["carousels"][0]["child_attachments"][0]
        != original["asset_feed_spec"]["carousels"][0]["child_attachments"][0]
    )
    with pytest.raises(WriteBlocked, match="9:16"):
        meta_ad_creatives.require_ratios(
            meta_reporting.personal(OWNER, ACCOUNT), {OLD_IMAGE: (9, 16)}
        )


def test_format_pair_is_validated_before_the_paused_ad_plan(editor_meta):
    editor_meta.objects[SET]["destination_type"] = "WEBSITE"
    proposal = meta_ad_editor.preview_create(
        OWNER,
        ACCOUNT,
        "ad",
        meta_ad_specs.Ad(
            name="Kvadrat och stående",
            ad_set_id=SET,
            website_creative={
                "page_id": "222",
                "url": "https://example.test/product",
                "primary_text": "Text",
                "call_to_action": "SHOP_NOW",
                "image_hash": OLD_IMAGE,
                "portrait_image_hash": NEW_IMAGE,
            },
        ),
    )
    posts = [call for call in editor_meta.calls if call[0] == "POST"]
    assert (
        len(posts) == 1
        and posts[0][4]["execution_options"] == '["validate_only"]'
    )
    assert proposal["status"] == "pending_approval"
    approve(editor_meta, proposal)
    assert (
        meta_workflow.execute(OWNER, proposal["plan_id"])["status"]
        == "verified"
    )
    sent = json.loads(editor_meta.calls[-3][4]["creative"])
    rules = sent["asset_feed_spec"]["asset_customization_rules"]
    assert rules[-1]["image_label"]["name"] == "viks_square"
    assert rules[1]["customization_spec"]["instagram_positions"] == [
        "story",
        "reels",
    ]


def test_review_image_is_bound_to_owner_plan_and_hash(editor_meta, monkeypatch):
    async def identity(request):
        return request.headers.get("x-test-owner", OWNER), None

    monkeypatch.setattr(meta_approval, "browser_identity", identity)
    proposal = meta_ad_editor.preview_creative(
        OWNER,
        ACCOUNT,
        AD,
        meta_ad_specs.CreativeEdit(image_hash=NEW_IMAGE),
    )
    routes = [
        Route(
            "/meta/approvals/{plan_id}",
            meta_approval.approval_page,
            methods=["GET"],
        ),
        Route(
            "/meta/approvals/{plan_id}/images/{image_hash}",
            meta_approval.review_image,
            methods=["GET"],
        ),
    ]
    path = "/meta/approvals/" + proposal["plan_id"]
    with TestClient(
        Starlette(routes=routes), base_url=BASE_URL, follow_redirects=False
    ) as client:
        review = client.get(path)
        assert (
            "https://*.fbcdn.net" in review.headers["Content-Security-Policy"]
        )
        assert NEW_IMAGE in review.text and OLD_IMAGE in review.text
        image = client.get(path + "/images/" + NEW_IMAGE)
        assert (
            image.status_code == 302
            and "fbcdn.net" in image.headers["Location"]
        )
        assert client.get(path + "/images/" + "f" * 32).status_code == 404
        assert (
            client.get(
                path + "/images/" + NEW_IMAGE, headers={"x-test-owner": "other"}
            ).status_code
            == 404
        )


def test_meta_activity_reads_only_selected_account_with_cursor_and_allowed_fields():
    from datetime import date
    from unittest.mock import patch

    from ads_mcp import meta_reporting

    start = date(2026, 12, 12)
    end = date(2026, 12, 14)
    row = {
        "event_type": "update_campaign_budget",
        "event_time": "2026-12-13T10:00:00+0000",
        "object_id": "456",
        "actor_name": "Private Name",
        "extra_data": "Raw provider details",
    }
    response = {
        "data": [row],
        "paging": {"next": "https://example.invalid/?access_token=secret", "cursors": {"after": "next"}},
    }
    with (
        patch.object(meta_reporting, "personal", return_value="selected-connection") as personal,
        patch.object(meta_reporting.meta_images, "graph", return_value=response) as graph,
    ):
        result = meta_reporting.list_activity("member", "123", start, end, 10, "prev")
        personal.assert_called_once_with("member", "123")
        assert graph.call_args.args == ("selected-connection", "GET", "/activities")
        params = graph.call_args.kwargs["params"]
        assert params["after"] == "prev"
        assert params["until"] - params["since"] == 3 * 86400
        assert "actor_name" not in params["fields"]
        assert result["next_cursor"] == "next"
        assert result["items"] == [{key: row[key] for key in ("event_type", "event_time", "object_id")}]
        assert "secret" not in str(result)
        graph.assert_called_once()


def test_catalog_product_requires_source_confirmation_in_browser(meta, monkeypatch):
    from ads_mcp import meta_catalog_writes

    async def identity(request):
        return OWNER, None

    monkeypatch.setattr(meta_approval, "browser_identity", identity)
    monkeypatch.setattr(
        "ads_mcp.membership.config", lambda **_: {"base_url": BASE_URL}
    )
    route = Route("/meta/approvals/{plan_id}", meta_approval.approval_page, methods=["GET", "POST"])
    before = {
        "catalog": {"id": "20", "name": "Store"}, "product_id": "30",
        "name": "Before", "retailer_id": "SKU", "value": "Before",
    }
    operation = {
        "operation": meta_catalog_writes.OPERATION,
        "customer_id": "catalog-20", "catalog_id": "20", "connection_id": meta.connection_id,
        "level": "catalog_product", "object": {"id": "30", "name": "Before", "level": "catalog_product"},
        "baseline": before, "field": "name", "before": "Before", "after": "After",
    }
    proposal = meta_workflow.save_plan(meta_workflow.policy(), OWNER, operation)
    path = "/meta/approvals/" + proposal["plan_id"]
    with TestClient(Starlette(routes=[route]), base_url=BASE_URL) as client:
        review = client.get(path).text
        assert 'name="native_source"' in review
        csrf = re.search(r'name="csrf" value="([^"]+)"', review)[1]
        form = {"csrf": csrf, "confirm": "Godkänn"}
        assert client.post(path, headers={"origin": BASE_URL}, data=form).status_code == 409
        with pytest.raises(WriteBlocked, match="Godkänn"):
            meta_workflow.execute(OWNER, proposal["plan_id"])
        assert client.post(
            path, headers={"origin": BASE_URL}, data={**form, "native_source": "confirmed"}
        ).status_code == 200
    assert not [entry for entry in meta.calls if entry[0] == "POST"]
    monkeypatch.setattr(meta_catalog_writes, "apply", lambda conn, change, send: {
        "entity_id": change["object"]["id"], "matches_approved_value": conn.account_id == "",
    })
    result = meta_workflow.execute(OWNER, proposal["plan_id"])
    assert result["status"] == "verified"


def test_duplicate_ad_checks_source_and_creates_paused(editor_meta):
    from ads_mcp import meta_duplicate

    editor_meta.objects[AD]["tracking_specs"] = [{"action.type": ["offsite_conversion"], "fb_pixel": ["128"]}]
    proposal = meta_duplicate.preview(OWNER, ACCOUNT, "ad", AD, "Kontrollerad kopia")
    assert proposal["duplicate_source"]["id"] == AD
    assert proposal["after"]["status"] == "PAUSED"
    assert proposal["after"]["tracking_specs"] == editor_meta.objects[AD]["tracking_specs"]
    with pytest.raises(WriteBlocked, match="Godkänn"):
        meta_workflow.execute(OWNER, proposal["plan_id"])
    approve(editor_meta, proposal)
    result = meta_workflow.execute(OWNER, proposal["plan_id"])
    assert result["status"] == "verified"
    assert result["created_object_id"] != AD
    assert editor_meta.objects[AD]["configured_status"] == "ACTIVE"


def test_duplicate_blocks_when_source_changes(editor_meta):
    from ads_mcp import meta_duplicate

    editor_meta.objects[AD]["tracking_specs"] = []
    proposal = meta_duplicate.preview(OWNER, ACCOUNT, "ad", AD, "Kopia")
    approve(editor_meta, proposal)
    editor_meta.objects[AD]["name"] = "Nytt namn"
    result = meta_workflow.execute(OWNER, proposal["plan_id"])
    assert result["status"] == "failed"
    assert "Källan har ändrats" in result["message"]
    assert not any(call[0] == "POST" for call in editor_meta.calls)


def test_later_approved_plan_recovers_confirmed_prior_lock(meta):
    earlier = budget("800")
    approve(meta, earlier)
    meta.fail_post = True
    assert meta_workflow.execute(OWNER, earlier["plan_id"])["status"] == "unknown"
    meta.objects[CAMPAIGN]["daily_budget"] = "80000"
    later = budget("850")
    approve(meta, later)
    meta.fail_post = False
    result = meta_workflow.execute(OWNER, later["plan_id"])
    assert result["status"] == "verified"
    assert meta_workflow.status(OWNER, earlier["plan_id"])["reconciled"] is True
    assert [call[4] for call in meta.calls if call[0] == "POST"] == [
        {"daily_budget": "80000"}, {"daily_budget": "85000"}
    ]


@pytest.mark.parametrize("http_status, body, code", [
    (400, {"error": {"code": 80004, "is_transient": True}}, 80004),
    (429, None, 429),
])
def test_rate_limit_checks_account_before_request(monkeypatch, http_status, body, code):
    import httpx

    conn = meta_images.Connection(ACCOUNT, "token", "limited")
    other = meta_images.Connection("234", "token", "limited")
    clock = SimpleNamespace(now=100.0)
    calls = []

    def request(method, url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            if body is None:
                return httpx.Response(http_status, text="limit", headers={"Retry-After": "30"})
            return httpx.Response(http_status, json=body, headers={"Retry-After": "30"})
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(meta_images, "_cooldowns", {})
    monkeypatch.setattr(meta_images.time, "monotonic", lambda: clock.now)
    monkeypatch.setattr(httpx, "request", request)
    with pytest.raises(meta_images.MetaRateLimited) as first:
        meta_images.graph(conn, "POST")
    assert first.value.code == code
    assert first.value.retry_after_seconds == 30
    with pytest.raises(meta_images.MetaRateLimited) as second:
        meta_images.graph(conn, "GET")
    assert second.value.local and len(calls) == 1
    assert meta_images.graph(other, "GET") == {"ok": True}
    clock.now += 30
    assert meta_images.graph(conn, "GET") == {"ok": True}
    assert len(calls) == 3
