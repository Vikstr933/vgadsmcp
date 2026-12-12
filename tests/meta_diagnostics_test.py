from datetime import date

import pytest

from ads_mcp import meta_diagnostics as diagnostics, meta_images
from ads_mcp.write_policy import WriteBlocked

OWNER, ACCOUNT, CAMPAIGN, ADSET, AD = "member", "345", "123", "456", "789"


@pytest.fixture
def meta(monkeypatch):
    account = {
        "id": f"act_{ACCOUNT}",
        "account_id": ACCOUNT,
        "name": "Kund",
        "account_status": 1,
        "disable_reason": 0,
        "spend_cap": "1000",
        "amount_spent": "250",
    }
    shared = {
        "account_id": ACCOUNT,
        "name": "Objekt",
        "effective_status": "ACTIVE",
        "configured_status": "ACTIVE",
    }
    campaign = {**shared, "id": CAMPAIGN, "objective": "OUTCOME_SALES"}
    adset = {**shared, "id": ADSET, "campaign_id": CAMPAIGN}
    ad = {**shared, "id": AD, "campaign_id": CAMPAIGN, "adset_id": ADSET}
    responses = {
        (None, ""): account,
        (CAMPAIGN, ""): campaign,
        (ADSET, ""): adset,
        (AD, ""): ad,
        (CAMPAIGN, "/ads"): {"data": [ad]},
        (ADSET, "/ads"): {"data": [ad]},
    }
    calls = []

    def connection(owner, account_id):
        assert (owner, account_id) == (OWNER, ACCOUNT)
        return meta_images.Connection(account_id, "fake-token", "personal:id")

    def graph(conn, method, edge="", *, params=None, object_id=None):
        assert method == "GET"
        assert conn.account_id == ACCOUNT
        calls.append((object_id, edge, params))
        response = responses[(object_id, edge)]
        if callable(response):
            return response(params)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(meta_images, "personal_connection", connection)
    monkeypatch.setattr(meta_images, "graph", graph)
    return responses, calls


def test_delivery_keeps_configured_and_effective_status_and_sanitizes_provider_feedback(
    meta,
):
    responses, calls = meta
    responses[(None, "")].update(account_status=3, amount_spent="1000")
    responses[(ADSET, "")].update(configured_status="PAUSED", effective_status="PAUSED")
    responses[(AD, "")].update(
        effective_status="ADSET_PAUSED",
        failed_delivery_checks=[
            {
                "check_name": "page_status",
                "summary": "Sidan är avpublicerad",
                "description": "Läs https://provider.example/?access_token=secret",
                "raw": "internal token",
            }
        ],
        ad_review_feedback={"global": {"policy": "Sida blockerad"}},
    )

    result = diagnostics.diagnose_delivery(OWNER, ACCOUNT, "ad", AD)

    assert result["current"] == "blocker_reported"
    assert result["account"]["status"] == "UNSETTLED"
    assert result["account"]["spend_cap_reached"] is True
    assert {finding["reason"] for finding in result["current_blockers"]} == {
        "UNSETTLED",
        "SPEND_CAP_REACHED",
        "PAUSED",
        "ADSET_PAUSED",
    }
    ad_result = result["hierarchy"]["ad"]
    assert ad_result["configured_status"] == "ACTIVE"
    assert ad_result["effective_status"] == "ADSET_PAUSED"
    assert ad_result["meta_review_feedback"] == [
        {"area": "global", "reason": "policy", "message": "Sida blockerad"}
    ]
    assert ad_result["meta_delivery_checks"] == [
        {
            "check_name": "page_status",
            "summary": "Sidan är avpublicerad",
            "description": "Läs [utelämnat]",
        },
    ]
    assert [object_id for object_id, _, _ in calls] == [None, AD, CAMPAIGN, ADSET]


def test_empty_insights_missing_impressions_and_explicit_zero_are_distinct(meta):
    responses, _ = meta
    since, until = date(2026, 12, 4), date(2026, 12, 11)
    lookup = (AD, "/insights")
    responses[lookup] = {"data": []}
    diagnose = lambda: diagnostics.diagnose_delivery(
        OWNER, ACCOUNT, "ad", AD, since, until
    )

    result = diagnose()
    assert result["current"] == "active_status"
    assert result["period_delivery"]["status"] == "no_data"
    assert result["period_delivery"]["impressions"] is None
    row = {
        "account_id": ACCOUNT,
        "ad_id": AD,
        "date_start": str(since),
        "date_stop": str(until),
    }
    responses[lookup] = {"data": [row]}
    assert diagnose()["period_delivery"]["status"] == "unavailable"
    row["impressions"] = "0"
    assert diagnose()["period_delivery"]["status"] == "zero_impressions_reported"
    row["impressions"] = "5"
    assert diagnose()["period_delivery"]["impressions"] == 5
    row["date_stop"] = "2026-12-10"
    assert diagnose()["period_delivery"]["status"] == "unavailable"


def test_rejects_mismatched_parent_before_reading_insights(meta):
    responses, calls = meta
    responses[(ADSET, "")]["campaign_id"] = "922"

    with pytest.raises(WriteBlocked, match="annan kampanj"):
        diagnostics.diagnose_delivery(
            OWNER,
            ACCOUNT,
            "ad",
            AD,
            date(2026, 12, 4),
            date(2026, 12, 11),
        )

    assert not any(edge == "/insights" for _, edge, _ in calls)


def test_parent_scope_reports_blocked_children_only_with_complete_results(meta):
    responses, _ = meta
    page = responses[(CAMPAIGN, "/ads")]
    page["data"][0]["effective_status"] = "DISAPPROVED"

    result = diagnostics.diagnose_delivery(OWNER, ACCOUNT, "campaign", CAMPAIGN)
    assert result["current_blockers"][0]["reason"] == "ALL_CHILD_ADS_BLOCKED"

    page["paging"] = {
        "next": "https://provider.test/?access_token=hidden",
        "cursors": {"after": "cursor"},
    }
    result = diagnostics.diagnose_delivery(OWNER, ACCOUNT, "campaign", CAMPAIGN)
    assert result["child_ads"]["complete"] is False
    assert result["current"] == "active_status"
    assert "hidden" not in repr(result)


def test_optional_diagnostics_rejection_does_not_remove_verified_status(meta):
    responses, _ = meta
    row = responses[(AD, "")]
    row["effective_status"] = "PENDING_REVIEW"

    def read_ad(params):
        if "ad_review_feedback" in params["fields"]:
            raise meta_images.MetaRejected("Meta avvisade anropet", code=100)
        return row

    responses[(AD, "")] = read_ad
    result = diagnostics.diagnose_delivery(OWNER, ACCOUNT, "ad", AD)
    assert result["current"] == "pending_review"
    assert result["hierarchy"]["ad"]["provider_diagnostics_available"] is False


def test_interest_lookup_and_reach_estimate_keep_resource_scope(meta):
    responses, calls = meta
    responses[(None, "/targetingsearch")] = {
        "data": [
            {"id": 1234, "name": "Cykling", "type": "interests", "path": ["Outdoor"]},
            {"id": 1235, "name": "Utelämna", "type": "employers"},
            {"id": "external-url", "name": "Utelämna"},
        ]
    }
    result = diagnostics.search_interests(OWNER, ACCOUNT, " Cykling ")
    assert result["interests"] == [
        {"id": "1234", "name": "Cykling", "path": ["Outdoor"]}
    ]
    assert calls[-1][2]["q"] == "Cykling"
    assert calls[-1][2]["whitelisted_types"] == '["interests"]'

    row = {
        "estimate_ready": True,
        "estimate_mau_lower_bound": 10,
        "estimate_mau_upper_bound": 100,
    }
    responses[(ADSET, "/delivery_estimate")] = {"data": [row]}
    result = diagnostics.estimate_reach(OWNER, ACCOUNT, ADSET)
    assert result["metric"] == "estimated_monthly_active_people"
    assert (result["lower_bound"], result["upper_bound"]) == (10, 100)
    row["estimate_ready"] = False
    assert diagnostics.estimate_reach(OWNER, ACCOUNT, ADSET)["status"] == "not_ready"
    responses[(ADSET, "")]["account_id"] = "112"
    with pytest.raises(WriteBlocked, match="tillhör"):
        diagnostics.estimate_reach(OWNER, ACCOUNT, ADSET)
