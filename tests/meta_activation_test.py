"""Regression tests for the separate Meta activation and budget guardrails."""

import json
from copy import deepcopy

import pytest

from ads_mcp import (
    meta_activation,
    meta_ad_editor,
    meta_ad_specs,
    meta_approval,
    meta_images,
    meta_workflow,
)
from ads_mcp.write_policy import WriteBlocked
from tests.meta_ads_test import ACCOUNT, AD, CAMPAIGN, OWNER, SET, budget, meta


@pytest.fixture
def hierarchy(meta, monkeypatch):
    graph = meta_images.graph
    meta.objects[CAMPAIGN].update(
        configured_status="PAUSED",
        effective_status="PAUSED",
        updated_time="2026-12-10T00:00:00+00:00",
    )
    meta.objects[SET].pop("lifetime_budget")
    meta.objects[SET].update(effective_status="CAMPAIGN_PAUSED")
    meta.objects[AD].update(
        effective_status="CAMPAIGN_PAUSED", creative={"id": "11004"}
    )
    meta.objects["955"] = {
        **meta.objects[AD],
        "id": "955",
        "name": "Pausad annons",
        "configured_status": "PAUSED",
    }

    def list_or_graph(conn, method, edge="", *, object_id=None, params=None, data=None):
        if method == "GET" and edge in {"/ads", "/adsets"}:
            meta.calls.append((method, edge, object_id, params, data))
            parent = "campaign_id" if object_id == CAMPAIGN else "adset_id"
            kind = "adset_id" if edge == "/ads" else "campaign_id"
            items = [
                row
                for row in meta.objects.values()
                if row.get(parent) == object_id
                and kind in row
                and (edge == "/ads" or "adset_id" not in row)
            ]
            return {"data": deepcopy(items)}
        return graph(conn, method, edge, object_id=object_id, params=params, data=data)

    monkeypatch.setattr(meta_images, "graph", list_or_graph)
    return meta


def approve(meta, proposal):
    plan_id = proposal["plan_id"]
    meta.store.transition(plan_id, "pending_approval", "approved", OWNER)
    return plan_id


def post_calls(meta):
    return [call for call in meta.calls if call[0] == "POST"]


def test_separate_activation_shows_only_eligible_ads_and_verifies_configured(hierarchy):
    proposal = meta_workflow.preview_activation(OWNER, ACCOUNT, "campaign", CAMPAIGN)
    preview = proposal["activation"]
    assert proposal["before"] == "PAUSED" and proposal["after"] == "ACTIVE"
    assert preview["target"]["effective_status"] == "PAUSED"
    assert preview["budgets"][0]["amount"] == "600.00"
    assert preview["budgets"][0]["shared"]
    assert [row["id"] for row in preview["ads"] if row["would_enable_delivery"]] == [AD]
    assert [row["id"] for row in preview["ad_sets"] if row["would_enable_delivery"]] == [SET]
    with pytest.raises(WriteBlocked, match="Godkänn"):
        meta_workflow.execute(OWNER, proposal["plan_id"])
    assert not post_calls(hierarchy)
    plan_id = approve(hierarchy, proposal)
    result = meta_workflow.execute(OWNER, plan_id)
    assert result["status"] == "verified"
    assert result["configured_status"] == "ACTIVE"
    assert result["effective_status"] == "PAUSED"
    assert [(call[2], call[4]) for call in post_calls(hierarchy)] == [
        (CAMPAIGN, {"status": "ACTIVE"})
    ]
    assert hierarchy.objects["955"]["configured_status"] == "PAUSED"
    assert meta_workflow.execute(OWNER, plan_id)["status"] == "verified"
    assert len(post_calls(hierarchy)) == 1


@pytest.mark.parametrize("changed", ["budget", "child", "creative", "new_ad"])
def test_activation_refuses_stale_hierarchy(hierarchy, changed):
    proposal = meta_workflow.preview_activation(OWNER, ACCOUNT, "campaign", CAMPAIGN)
    if changed == "budget":
        hierarchy.objects[CAMPAIGN]["daily_budget"] = "90000"
    elif changed == "child":
        hierarchy.objects["955"]["configured_status"] = "ACTIVE"
    elif changed == "creative":
        hierarchy.objects[AD]["creative"]["id"] = "11005"
    else:
        hierarchy.objects["956"] = {**hierarchy.objects[AD], "id": "956"}
    result = meta_workflow.execute(OWNER, approve(hierarchy, proposal))
    assert result["status"] == "failed" and "har ändrats" in result["message"]
    assert not post_calls(hierarchy)


def test_ad_activation_discloses_paused_ancestor(hierarchy):
    hierarchy.objects[AD]["configured_status"] = "PAUSED"
    proposal = meta_workflow.preview_activation(OWNER, ACCOUNT, "ad", AD)
    preview = proposal["activation"]
    assert [row["id"] for row in preview["ancestors"]] == [CAMPAIGN, SET]
    assert [row["id"] for row in preview["ads"]] == [AD]
    assert not preview["ads"][0]["would_enable_delivery"]
    assert preview["budgets"][0]["shared"]


def test_browser_shows_activation_budget_and_child_status(hierarchy):
    hierarchy.objects[AD]["name"] = "Meta <annons>"
    proposal = meta_workflow.preview_activation(OWNER, ACCOUNT, "campaign", CAMPAIGN)
    review = meta_approval.render_review(
        hierarchy.store.get(proposal["plan_id"])["change"], proposal["plan_id"]
    )
    assert "Aktivera" in review
    assert "600.00 SEK" in review
    assert "Meta &lt;annons&gt;" in review
    assert "Pausad annons" in review
    assert "CAMPAIGN_PAUSED" in review


def test_child_pagination_rejects_repeated_cursor(hierarchy, monkeypatch):
    row = hierarchy.objects[AD]

    def repeated_page(conn, method, edge="", **kwargs):
        body = {**row, "id": "9001"} if kwargs["params"].get("after") else row
        return {
            "data": [body],
            "paging": {"next": "https://example.invalid", "cursors": {"after": "one"}},
        }

    monkeypatch.setattr(meta_images, "graph", repeated_page)
    conn = meta_images.Connection(ACCOUNT, "fake-token", "connection")
    with pytest.raises(WriteBlocked, match="hierarkin"):
        meta_activation.children(conn, "ad", "campaign", CAMPAIGN)


def set_limits(monkeypatch, **values):
    monkeypatch.setenv(
        meta_activation.LIMITS_ENV, json.dumps({ACCOUNT: {"currency": "SEK", **values}})
    )


def test_budget_limits_apply_at_preview_and_again_after_approval(meta, monkeypatch):
    set_limits(monkeypatch, max_daily_minor=85000, max_increase_percent=40, max_decrease_percent=30)
    with pytest.raises(WriteBlocked, match="850.00 SEK"):
        budget("900")
    with pytest.raises(WriteBlocked, match="30 %"):
        budget("400")
    plan_id = approve(meta, budget("800"))
    set_limits(monkeypatch, max_daily_minor=85000, max_increase_percent=25)
    result = meta_workflow.execute(OWNER, plan_id)
    assert result["status"] == "failed" and "25 %" in result["message"]
    assert not post_calls(meta)


def test_creation_and_activation_share_absolute_budget_limit(hierarchy, monkeypatch):
    set_limits(monkeypatch, max_daily_minor=59999)
    campaign = meta_ad_specs.Campaign(
        name="Ny",
        objective="OUTCOME_SALES",
        special_ad_categories=[],
        budget={"period": "daily", "amount": "600", "currency": "SEK"},
    )
    with pytest.raises(WriteBlocked, match="599.99 SEK"):
        meta_ad_editor.preview_create(OWNER, ACCOUNT, "campaign", campaign)
    with pytest.raises(WriteBlocked, match="599.99 SEK"):
        meta_workflow.preview_activation(OWNER, ACCOUNT, "campaign", CAMPAIGN)
    assert not post_calls(hierarchy)
