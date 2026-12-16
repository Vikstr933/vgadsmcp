import re
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from google.cloud import firestore
from starlette.testclient import TestClient

from ads_mcp import (
    activity,
    admin_layout,
    admin_portal,
    admin_state,
    connections,
    membership,
    runtime,
)
from ads_mcp.write_policy import WriteBlocked

OWNER = "a" * 64
ADMIN = {"owner": OWNER, "email": "admin@example.test", "email_verified": True}
MEMBER = {**ADMIN, "owner": "b" * 64, "email": "member@example.test"}
MOUNTED = {
    "working_tool": "meta_ads",
    "pilot_tool": "meta_ads",
    "paused_tool": "meta_ads",
    "status_tool_catalog": "status",
}


@pytest.mark.anyio
async def test_rollout_filters_discovery_and_direct_calls_and_records_failures(
    monkeypatch,
):
    server = FastMCP("test")

    @server.tool()
    def working_tool(plan_id: str) -> dict:
        return {
            "status": "unknown",
            "plan_id": plan_id,
            "verification_differences": [
                {
                    "field": "creative.name",
                    "expected": "Customer data",
                }
            ],
        }

    @server.tool()
    def pilot_tool() -> str:
        return "pilot"

    @server.tool()
    def paused_tool() -> str:
        return "paused"

    @server.tool()
    def status_tool_catalog() -> str:
        return "available"

    role, user = "member", MEMBER
    log = []
    monkeypatch.setattr(admin_state, "caller", lambda: user)
    monkeypatch.setattr(runtime, "get_access_token", lambda: object())
    monkeypatch.setattr(admin_state, "member_role", lambda _: role)
    monkeypatch.setattr(admin_state, "is_admin", lambda account: account == ADMIN)
    monkeypatch.setattr(admin_state, "observe_catalog", lambda _: {})
    monkeypatch.setattr(
        admin_state,
        "live_policies",
        lambda: {
            "pilot_tool": {"mode": "pilot"},
            "paused_tool": {"mode": "off"},
            "status_tool_catalog": {"mode": "off"},
        },
    )
    monkeypatch.setattr(
        admin_state,
        "record_failure",
        lambda event, **values: log.append((event, values)),
    )
    server.add_middleware(admin_state.AdminControl(MOUNTED))
    plan_id = "1" * 32

    async with Client(server) as client:
        assert {tool.name for tool in await client.list_tools()} == {
            "working_tool",
            "status_tool_catalog",
        }
        assert (await runtime.tool_catalog(server))["tool_count"] == 2
        with pytest.raises(ToolError, match=r"Support-ID [a-f0-9]{32}"):
            await client.call_tool("pilot_tool", {})
        reply = await client.call_tool("working_tool", {"plan_id": plan_id})
        assert reply.structured_content["status"] == "unknown"
        assert reply.meta["viks/supportId"] == log[-1][0]
        assert log[-1][1]["reason"] == "unknown"
        role = "pilot"
        assert "pilot_tool" in {tool.name for tool in await client.list_tools()}
        assert (await client.call_tool("pilot_tool", {})).data == "pilot"
        role, user = "member", ADMIN
        assert "pilot_tool" in {tool.name for tool in await client.list_tools()}
        with pytest.raises(ToolError, match="Support-ID"):
            await client.call_tool("paused_tool", {})


def test_support_records_store_only_diagnostic_fields(monkeypatch):
    saved = []

    class Reference:
        def create(self, data, **kwargs):
            saved.append(data)

    client = SimpleNamespace(
        collection=lambda _: SimpleNamespace(document=lambda _: Reference())
    )
    monkeypatch.setattr(admin_state, "db", lambda: client)
    admin_state.record_failure(
        "2" * 32,
        user=MEMBER,
        mounted=MOUNTED,
        name="working_tool",
        reason="unknown",
        elapsed=0.25,
        code=400,
        data={
            "plan_id": "1" * 32,
            "message": "Do not retain this message",
            "access_token": "credential",
            "verification_differences": [
                {
                    "field": "creative.cards[2].name",
                    "expected": "a private value",
                    "actual": "<private>",
                },
                {"field": "https://example.test/a?token=private"},
            ],
        },
    )
    [record] = saved
    assert set(record) == {
        "at",
        "delete_after",
        "tool",
        "product",
        "member",
        "status",
        "release",
        "duration_ms",
        "plan_id",
        "fields",
        "http_code",
    }
    assert record["fields"] == ["creative.cards[2].name"]
    assert record["duration_ms"] == 250
    assert record["plan_id"] == "1" * 32
    assert (record["delete_after"] - record["at"]).days == 30


def test_policy_and_role_changes_write_audit_and_reject_stale_forms(monkeypatch):
    rows = {MEMBER["owner"]: {"status": "active", "email": "existing"}}
    audit = []

    class Ref:
        def __init__(self, path):
            self.path = path

        def get(self, **kwargs):
            return SimpleNamespace(to_dict=lambda: rows.get(self.path))

    class Transaction:
        def set(self, ref, data):
            rows[ref.path] = data

        def update(self, ref, data):
            rows[ref.path].update(data)

        def create(self, ref, data):
            audit.append(data)

    client = SimpleNamespace(
        collection=lambda name: SimpleNamespace(document=lambda: Ref(name)),
        transaction=Transaction,
    )
    monkeypatch.setattr(firestore, "transactional", lambda fn: fn)
    monkeypatch.setattr(admin_state, "db", lambda: client)
    monkeypatch.setattr(admin_state, "policy_ref", lambda: Ref("rollout"))
    monkeypatch.setattr(admin_state, "members", lambda: SimpleNamespace(document=Ref))
    monkeypatch.setattr(
        admin_state, "audit_actor", lambda actor: {"actor": actor["owner"]}
    )
    admin_state.change_tool("working_tool", "all", "off", ADMIN, MOUNTED)
    with pytest.raises(WriteBlocked, match="ändrats"):
        admin_state.change_tool("working_tool", "all", "pilot", ADMIN, MOUNTED)
    with pytest.raises(WriteBlocked, match="kan inte ändras"):
        admin_state.change_tool("status_tool_catalog", "all", "off", ADMIN, MOUNTED)
    admin_state.change_role(MEMBER["owner"], "member", "pilot", ADMIN)
    with pytest.raises(WriteBlocked, match="ändrats"):
        admin_state.change_role(MEMBER["owner"], "member", "pilot", ADMIN)
    assert rows["rollout"]["tools"]["working_tool"]["mode"] == "off"
    assert rows[MEMBER["owner"]] == {
        "status": "active",
        "email": "existing",
        "rollout_role": "pilot",
    }
    assert [(item["kind"], item["actor"], item["after"]) for item in audit] == [
        ("tool", OWNER, "off"),
        ("role", OWNER, "pilot"),
    ]


def test_admin_pages_check_identity_and_require_valid_post_proof(monkeypatch):
    access = None
    changes = []
    monkeypatch.setattr(connections, "session", lambda _: access)
    monkeypatch.setattr(admin_portal, "is_admin", lambda user: user == ADMIN)
    monkeypatch.setattr(admin_portal, "config", lambda **_: {"encryption": "test-key"})
    monkeypatch.setattr(
        "ads_mcp.membership.config", lambda **_: {"base_url": "https://viks.test"}
    )
    monkeypatch.setattr(admin_state, "policies", lambda: {})
    monkeypatch.setattr(admin_state, "observe_catalog", lambda _: {})
    monkeypatch.setattr(admin_state, "change_tool", lambda *args: changes.append(args))
    monkeypatch.setattr(admin_state, "change_role", lambda *args: changes.append(args))
    monkeypatch.setattr(membership, "application_list", lambda: [])
    monkeypatch.setattr(
        activity,
        "activity_summary",
        lambda *_: [
            {"calls": 2, "days": 1, "last": "2026-12-12", "products": {"meta": 2}}
        ],
    )
    monkeypatch.setattr(
        admin_state,
        "lookup_run",
        lambda _: (
            [],
            [
                {
                    "product": "Meta Ads",
                    "status": "unknown",
                    "step": "attach_creative",
                }
            ],
        ),
    )
    monkeypatch.setattr(
        admin_state,
        "managed_members",
        lambda _: ([(MEMBER["owner"], MEMBER["email"], "active")], None),
    )
    monkeypatch.setattr(
        admin_state,
        "member_connections",
        lambda _: {
            "email": MEMBER["email"],
            "status": "active",
            "role": "member",
            "connections": [
                {
                    "product": "Meta Ads",
                    "status": "Behöver förnyas",
                    "expires": None,
                    "read": "",
                    "write": "",
                    "checked_at": None,
                }
            ],
        },
    )
    monkeypatch.setattr(
        admin_state,
        "audit_log",
        lambda: [
            {
                "kind": "tool",
                "target": "working_tool",
                "at": datetime.now(timezone.utc),
                "actor_name": ADMIN["email"],
                "before": "all",
                "after": "pilot",
            }
        ],
    )
    server = FastMCP("test")
    admin_portal.register_admin_portal(server, MOUNTED)
    with TestClient(
        server.http_app(stateless_http=True), base_url="https://viks.test"
    ) as client:
        for path in admin_portal.NAVIGATION:
            assert client.get(path).status_code == 401
        access = MEMBER
        for path in admin_portal.NAVIGATION:
            assert client.get(path).status_code == 403
        access = ADMIN
        client.cookies.set(connections.SESSION, "s" * 43)
        member_listing = client.get(admin_portal.ACCESS)
        assert (
            f'href="{admin_layout.MEMBERS}?medlem={MEMBER["owner"]}"'
            in member_listing.text
        )

        assert (
            "attach_creative"
            in client.get(admin_portal.SUPPORT, params={"id": "1" * 32}).text
        )
        member_view = client.get(
            admin_portal.ACCESS, params={"medlem": MEMBER["owner"]}
        )
        assert all(
            label in member_view.text
            for label in (
                "Behöver förnyas",
                "Anrop per produkt",
                "2 anrop totalt",
                "Pilotroll",
            )
        )
        assert ADMIN["email"] in client.get(admin_portal.AUDIT).text
        cases = [
            (admin_portal.TOOLS, {"q": "working"}, "working_tool", "all"),
            (
                admin_portal.ACCESS,
                {"medlem": MEMBER["owner"]},
                MEMBER["owner"],
                "member",
            ),
        ]
        for path, query, target, previous in cases:
            response = client.get(path, params=query)
            assert response.status_code == 200
            assert 'class="admin-navigation"' in response.text
            assert f'href="{admin_layout.MEMBERS}"' in response.text
            assert 'href="/admin.css"' in response.text
            token = re.search(r'name="proof" value="([a-f0-9]{64})"', response.text)[1]
            fields = {
                "target": target,
                "previous": previous,
                "value": "pilot",
                "proof": token,
            }
            headers = {"origin": "https://viks.test"}
            assert client.post(path, data=fields).status_code == 409
            assert (
                client.post(
                    path, data={**fields, "proof": "c" * 64}, headers=headers
                ).status_code
                == 409
            )
            assert (
                client.post(
                    path, data=fields, headers=headers, follow_redirects=False
                ).status_code
                == 303
            )
        assert [change[:3] for change in changes] == [
            ("working_tool", "all", "pilot"),
            (MEMBER["owner"], "member", "pilot"),
        ]


def test_admin_badge_is_not_authorization(monkeypatch):
    import hashlib
    from ads_mcp import activity

    digest = hashlib.sha256(ADMIN["email"].encode()).hexdigest()
    monkeypatch.setattr(activity, "ADMIN_EMAIL_DIGESTS", {digest})
    assert "Administratör" in admin_portal.admin_badge(ADMIN["email"].upper())
    assert not admin_portal.admin_badge(MEMBER["email"])
    assert not activity.is_admin({**ADMIN, "email_verified": False})
    assert activity.is_admin(ADMIN)


@pytest.mark.anyio
async def test_dashboard_partial_failure(monkeypatch):
    def offline(*args, **kwargs):
        raise RuntimeError("private details")

    monkeypatch.setattr(admin_portal.activity, "activity_summary", offline)
    monkeypatch.setattr(admin_state, "recent_runs", lambda: [])
    monkeypatch.setattr(admin_portal.membership, "application_list", lambda: [])
    html = await admin_portal.dashboard()
    assert "Kunde inte hämtas" in html and "private details" not in html
    assert "Inga registrerade stopp" in html


@pytest.mark.anyio
async def test_tool_failure_keeps_structured_codes_for_admin_without_persisting_messages(monkeypatch):
    from ads_mcp.support_diagnostics import ToolFailure

    server = FastMCP("test")

    @server.tool()
    def working_tool():
        raise ToolFailure(
            "Provider message with private usage data",
            kind="query_validation",
            codes=("query_error:UNRECOGNIZED_FIELD", "https://private.example/?token=secret"),
            request_id="request-id",
        )

    records = []

    class Reference:
        def create(self, data, **kwargs):
            records.append(data)

    database = SimpleNamespace(
        collection=lambda _: SimpleNamespace(document=lambda _: Reference())
    )
    monkeypatch.setattr(admin_state, "db", lambda: database)
    monkeypatch.setattr(admin_state, "caller", lambda: MEMBER)
    monkeypatch.setattr(admin_state, "live_policies", lambda: {})
    server.add_middleware(admin_state.AdminControl(MOUNTED))

    async with Client(server) as client:
        with pytest.raises(ToolError, match="Support-ID"):
            await client.call_tool("working_tool", {})
    [item] = records
    assert item["status"] == "provider"
    assert item["diagnostic_kind"] == "query_validation"
    assert item["provider_codes"] == ["query_error:UNRECOGNIZED_FIELD"]
    assert item["provider_request_id"] == "request-id"
    assert "private" not in repr(item)


@pytest.mark.anyio
async def test_admin_can_filter_by_tool_and_see_provider_reference(monkeypatch):
    rows = [
        ("1" * 32, {
            "tool": "search_search", "status": "provider",
            "diagnostic_kind": "query_validation",
            "provider_codes": ["query_error:UNRECOGNIZED_FIELD"],
            "provider_request_id": "request-id",
        }),
        ("2" * 32, {"tool": "linkedin_list_accounts", "status": "tool_error"}),
    ]
    monkeypatch.setattr(admin_state, "recent_runs", lambda: rows)
    html = await admin_portal.support_page(SimpleNamespace(query_params={"verktyg": "search_search"}))
    assert "verktyg=search_search" in html
    assert "query_<wbr>error:<wbr>UNRECOGNIZED_<wbr>FIELD" in html and "request-id" in html
    assert "linkedin_list_accounts" not in html
    assert "Visa alla verktyg" in html
