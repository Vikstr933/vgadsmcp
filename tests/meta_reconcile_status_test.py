from copy import deepcopy
from types import SimpleNamespace

import pytest

from ads_mcp import meta_workflow


@pytest.mark.parametrize(
    "mutate, verified",
    [
        (lambda plan, result: None, True),
        (lambda plan, result: plan["result"].pop("configured_status"), False),
        (lambda plan, result: plan["result"].update(configured_status="ACTIVE"), False),
        (lambda plan, result: result.update(entity_id="456"), False),
        (lambda plan, result: plan["result"]["verification_differences"][0]["actual"].update(countries=["NO"]), False),
        (lambda plan, result: result["verification_differences"].append({"field": "targeting.age_min"}), False),
    ],
)
def test_reconcile_paused_ad_set_after_later_activation(monkeypatch, mutate, verified):
    country = {"countries": ["SE"]}
    plan = {
        "status": "unknown",
        "change": {
            "operation": "create",
            "level": "adset",
            "customer_id": "42",
            "account": {"currency": "SEK"},
            "after": {"status": "PAUSED", "targeting": {"geo_locations": country}},
        },
        "progress": {"created_object_id": "123"},
        "result": {
            "entity_id": "123",
            "configured_status": "PAUSED",
            "verification_differences": [{
                "field": "targeting.geo_locations",
                "expected": country,
                "actual": {**country, "location_types": ["frequently_in", "home", "recent"]},
            }],
        },
    }
    result = {
        "entity_id": "123",
        "configured_status": "ACTIVE",
        "matches_approved_value": False,
        "verification_differences": [{
            "field": "configured_status", "expected": "PAUSED", "actual": "ACTIVE",
        }],
    }
    mutate(plan, result)
    transitions = []

    def transition(plan_id, source, target, *, owner, result):
        transitions.append((plan_id, source, target, owner))
        return {**plan, "status": target, "result": result}

    monkeypatch.setattr(meta_workflow, "policy", lambda: None)
    monkeypatch.setattr(meta_workflow, "MetaPlanStore", lambda _: SimpleNamespace(transition=transition))
    monkeypatch.setattr(meta_workflow, "load_plan", lambda *_: deepcopy(plan))
    monkeypatch.setattr(meta_workflow, "summary", lambda plan, _: {"status": plan["status"], **plan["result"]})
    monkeypatch.setattr(meta_workflow.reporting, "personal", lambda *_: None)
    monkeypatch.setattr(meta_workflow.reporting, "account", lambda _: {"currency": "SEK"})
    monkeypatch.setattr(meta_workflow.editor, "verify", lambda *_: deepcopy(result))
    outcome = meta_workflow.reconcile("owner", "a" * 32)
    assert outcome["configured_status"] == "ACTIVE"
    if verified:
        assert outcome["status"] == "verified" and outcome["reconciled"]
        assert outcome["configured_status_at_creation"] == "PAUSED"
        assert transitions == [("a" * 32, "unknown", "verified", "owner")]
    else:
        assert outcome["status"] == "unknown"
        assert not transitions
