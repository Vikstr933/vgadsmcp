"""Exercise the browser and the original per-ad workflow for Meta status batches."""

import re

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from ads_mcp import meta_ad_batches as batches, meta_approval, meta_images, meta_workflow
from ads_mcp.write_policy import WriteBlocked
from tests.meta_activation_test import approve, hierarchy, post_calls
from tests.meta_ads_test import ACCOUNT, AD, BASE_URL, CAMPAIGN, OWNER, meta


def preview(ad_id, kind):
    if kind == "activate":
        return meta_workflow.preview_activation(OWNER, ACCOUNT, "ad", ad_id)["plan_id"]
    return meta_workflow.preview(OWNER, ACCOUNT, "ad", ad_id, "status")["plan_id"]


@pytest.mark.parametrize("kind", ["activate", "pause"])
def test_status_batch_browser_and_execution(hierarchy, monkeypatch, kind):
    async def identity(request):
        return OWNER, None

    def approve_members(owner, members):
        for member in members:
            hierarchy.store.transition(member["id"], "pending_approval", "approved", owner)

    monkeypatch.setattr(meta_approval, "browser_identity", identity)
    monkeypatch.setattr("ads_mcp.membership.config", lambda **_: {"base_url": BASE_URL})
    monkeypatch.setattr(hierarchy.store, "approve_ad_plans", approve_members, raising=False)

    ads = [AD, "955"]
    before, after = ("PAUSED", "ACTIVE") if kind == "activate" else ("ACTIVE", "PAUSED")
    for ad in ads:
        hierarchy.objects[ad]["configured_status"] = before
    ids = [preview(ad, kind) for ad in ads]
    batch = batches.create(OWNER, ids)
    assert batch["action"] == kind
    assert [row["ad_id"] for row in batch["items"]] == ads
    assert batches.execute(OWNER, batch["batch_id"], 5)["processed_plan_ids"] == []
    route = Route("/meta/approval-batches/{batch_id}", meta_approval.batch_approval_page,
                  methods=["GET", "POST"])
    with TestClient(Starlette(routes=[route]), base_url=BASE_URL) as client:
        path = batch["approval_url"]
        review = client.get(path)
        assert review.status_code == 200 and "skapa pausade" not in review.text
        if kind == "activate":
            assert "Pausad → Aktiv" in review.text and "annonskostnader" in review.text
            assert "600.00" in review.text and "Överordnat objekt är pausat" in review.text
        else:
            assert "Aktiv → Pausad" in review.text
        form = {
            "csrf": re.search(r'name="csrf" value="([^"]+)"', review.text)[1],
            "mode": "all",
            "confirm": "Godkänn",
        }
        receipt = client.post(path, headers={"origin": BASE_URL}, data=form)
        assert receipt.status_code == 200 and "skapa dem" not in receipt.text
        assert not post_calls(hierarchy)
    result = batches.execute(OWNER, batch["batch_id"], 5)
    assert result["processed_plan_ids"] == ids
    assert all(row["status"] == "verified" for row in result["items"])
    assert batches.execute(OWNER, batch["batch_id"], 5)["processed_plan_ids"] == []
    assert [(call[2], call[4]) for call in post_calls(hierarchy)] == [
        (ad, {"status": after}) for ad in ads
    ]


def test_reject_duplicate_mixed_or_non_ad_targets(hierarchy):
    pause = preview(AD, "pause")
    activate = preview("955", "activate")
    campaign = meta_workflow.preview_activation(OWNER, ACCOUNT, "campaign", CAMPAIGN)
    for other in (preview(AD, "pause"), activate, campaign["plan_id"]):
        with pytest.raises(WriteBlocked):
            batches.create(OWNER, [pause, other])
    assert not post_calls(hierarchy)


def test_batch_stops_on_failed_rate_limit(hierarchy, monkeypatch):
    hierarchy.objects[AD]["configured_status"] = "PAUSED"
    ids = [preview(ad, "activate") for ad in (AD, "955")]
    batch = batches.create(OWNER, ids)
    for plan_id in ids:
        approve(hierarchy, {"plan_id": plan_id})

    def limited(*args, **kwargs):
        raise meta_images.MetaRateLimited(120)

    monkeypatch.setattr(meta_workflow.reporting, "account", limited)
    result = batches.execute(OWNER, batch["batch_id"], 5)
    issue = result["execution_issue"]
    assert issue["plan_id"] == ids[0] and "80004" in issue["message"]
    assert issue["rate_limited"] and issue["retry_after_seconds"] == 120
    assert [item["status"] for item in result["items"]] == ["failed", "approved"]
    assert not post_calls(hierarchy)
