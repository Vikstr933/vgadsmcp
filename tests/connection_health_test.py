import asyncio
from types import SimpleNamespace as Obj
from unittest.mock import Mock

from ads_mcp import (
    connections as hub,
    connection_health as health,
    meta_workflow,
    admin_state,
)
from ads_mcp.tools import status


def test_limited_is_not_disconnected():
    for key in (
        "has_accounts",
        "has_visible_accounts",
        "account_count_on_first_page",
        "direct_account_count",
    ):
        assert health.signal({"result": "reachable", key: False}) == "limited"
    assert (
        status.safe_check(
            Mock(side_effect=status.google_grant.GrantMissing("missing"))
        )["result"]
        == "not_connected"
    )


def test_manager_deduplication(monkeypatch):
    customer = Mock()
    customer.list_accessible_customers.return_value.resource_names = ["customers/123"]
    ads = Mock()
    child = Obj(customer_client=Obj(id=456, descriptive_name="Butik", manager=False))
    ads.search.side_effect = [
        [Obj(customer=Obj(id=123, descriptive_name="Byrå", manager=True))],
        [child, child],
    ]
    client = Mock()
    client.get_service.side_effect = [customer, ads]
    monkeypatch.setattr(hub, "GoogleAdsClient", Mock(return_value=client))
    assert hub.google_accounts(None) == [
        ("123", "Byrå · MCC"),
        ("456", "Butik · via 123"),
    ]


def test_probe_is_private_and_folder_does_not_wait(monkeypatch):
    monkeypatch.setattr(
        hub, "config", lambda **kw: {"base_url": "https://viks.invalid"}
    )
    session = Mock(return_value=None)
    monkeypatch.setattr(hub, "session", session)
    request = Obj(path_params={"channel": "google"}, headers={})
    assert asyncio.run(hub.channel_probe(request)).status_code == 403
    session.assert_not_called()
    request.headers["origin"] = "https://viks.invalid"
    assert asyncio.run(hub.channel_probe(request)).status_code == 401
    monkeypatch.setattr(hub, "render_channel", Mock(side_effect=AssertionError))
    html = asyncio.run(hub.channel_cards({}, request, product_folder=True))
    assert html.count('data-check="pending"') == len(hub.CHANNELS)
    assert 'id="drive-konton"' not in html


def test_foreign_meta_lock_is_private(monkeypatch):
    account = {"id": "123", "name": "Example"}
    monkeypatch.setattr(status.meta_reporting, "personal", Mock())
    monkeypatch.setattr(status.meta_reporting, "account", Mock(return_value=account))
    monkeypatch.setattr(
        status.meta_reporting,
        "account_write_access",
        Mock(return_value=(account, "role")),
    )
    monkeypatch.setattr(meta_workflow, "policy", Mock())
    store = Mock()
    store.get_locked_plan_id.return_value = "a" * 32
    store.get.return_value = {"owner": "other"}
    monkeypatch.setattr(meta_workflow, "MetaPlanStore", Mock(return_value=store))
    row = health.guidance("meta", status.meta_check("owner", "123"))
    assert row["pending_change"] == {"status": "blocked"}
    assert "a" * 32 not in str(row)
    assert any("Stäm av" in line for line in row["next_steps"])


def test_admin_stores_only_signals(monkeypatch):
    client = Mock()
    monkeypatch.setattr(admin_state, "db", lambda: client)
    for result in ("reachable", "limited"):
        admin_state.record_connection_checks(
            "example",
            {
                "checks": {
                    "meta": {"read": {"result": result, "name": "private customer"}}
                }
            },
        )
        call = client.batch.return_value.set.call_args
        assert call.kwargs["merge"]
        data = call.args[1]
        assert ("last_ok" in data) == (result == "reachable")
        assert "private customer" not in str(data)
