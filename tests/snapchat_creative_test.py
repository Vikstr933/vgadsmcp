"""Verify WEB_VIEW proposals and their original approved values."""

import pytest
from ads_mcp import (
    snapchat_creative as creative,
    snapchat_workflow as w,
    snapchat_approval,
)
from ads_mcp.write_policy import WriteBlocked
from tests.snapchat_changes_test import A, C, S, D, R, env


@pytest.fixture
def ready(env, monkeypatch):
    media = dict(
        id=C,
        ad_account_id=A,
        type="IMAGE",
        media_status="READY",
        media_usages=["TOP_SNAP"],
    )
    monkeypatch.setattr(
        creative.snapchat_media_api, "status", lambda *args: media.copy()
    )
    return media


def proposal(**kwargs):
    args = dict(
        owner="me",
        account_id=A,
        media_id=C,
        profile_id=S,
        name="<Webb>",
        headline="Test",
        url="https://example.com/abc?q=utm",
    )
    return creative.preview(**{**args, **kwargs})


def test_approved_only_once(ready, env):
    store, rows, client = env
    p = proposal()
    assert p["fields"]["profile_properties"] == {"profile_id": S}
    assert p["fields"]["top_snap_media_id"] == C
    assert p["fields"]["type"] == "WEB_VIEW"
    assert p["fields"]["call_to_action"] == "MORE"
    review = snapchat_approval.render_review(store.get.return_value["change"])
    assert "Ingen annons skapas" in review and "&lt;Webb&gt;" in review
    for user in ["me", "other"]:
        with pytest.raises(WriteBlocked):
            w.process(user, p["plan_id"], "execute")
    client.request.assert_not_called()
    store.get.return_value["status"] = "approved"
    for _ in range(2):
        result = w.process("me", p["plan_id"], "execute")
        assert result["status"] == "verified" and result["object_id"] == D
    client.request.assert_called_once()
    assert client.request.call_args.args == ("POST", f"/v1/adaccounts/{A}/creatives")
    assert rows[D] == {"id": D, **p["fields"]}


@pytest.mark.parametrize(
    "bad",
    [
        {"headline": "a" * 35},
        {"url": "http://example.org"},
        {"url": "https://user@example.com"},
        {"url": "https://example.com\\evil"},
        {"call_to_action": "INSTALL_NOW"},
        {"profile_id": "bad"},
    ],
)
def test_bad_proposal(ready, env, bad):
    with pytest.raises(WriteBlocked):
        proposal(**bad)
    env[0].create.assert_not_called()


@pytest.mark.parametrize(
    "bad",
    [
        {"media_status": "PENDING_UPLOAD"},
        {"ad_account_id": R},
        {"media_usages": ["PLAYABLE"]},
        {"type": "LENS"},
        {"id": R},
    ],
)
def test_recheck_media_before_writing(ready, env, bad):
    store, rows, client = env
    p = proposal()
    store.get.return_value["status"] = "approved"
    ready.update(bad)
    assert w.process("me", p["plan_id"], "execute")["status"] == "failed"
    client.request.assert_not_called()
    with pytest.raises(WriteBlocked):
        proposal()


def test_mismatched_destination_requires_reconciliation(ready, env):
    store, rows, client = env
    p = proposal()
    plan = store.get.return_value
    plan["status"] = "approved"

    def change_destination(pid, owner, progress):
        plan["progress"] = progress
        rows[D]["web_view_properties"]["url"] = "https://other.example"

    store.record_progress.side_effect = change_destination
    assert w.process("me", p["plan_id"], "execute")["status"] == "unknown"
    with pytest.raises(WriteBlocked):
        w.process("me", p["plan_id"], "reconcile")
    rows[D]["web_view_properties"].update(
        url=p["fields"]["web_view_properties"]["url"], block_preload=False
    )
    assert w.process("me", p["plan_id"], "reconcile")["status"] == "verified"
    client.request.assert_called_once()


def test_profile_discovery_only_returns_id(ready, env, monkeypatch):
    row = dict(
        id=R, ad_account_id=A, profile_properties={"profile_id": S, "private": "skip"}
    )
    monkeypatch.setattr(w.api, "pages", lambda *_: [row])
    assert w.children("token", A, "creative", A)["items"] == [
        {"id": R, "profile_properties": {"profile_id": S}}
    ]
