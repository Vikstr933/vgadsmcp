"""Exercise the approval boundary and no-replay GTM publication workflow."""

import copy
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from ads_mcp import google_grant, gtm_drafts, gtm_publish
from ads_mcp.gtm_approval import publication_review
from ads_mcp.write_policy import WriteBlocked, digest

OWNER = "member"
PLAN = "1" * 32
PATH = "accounts/1/containers/2"
LIVE = {
    "containerVersionId": "11", "fingerprint": "live-11",
    "container": {"publicId": "GTM-Web", "name": "Web"},
    "tag": [{"tagId": "1", "name": "Checkout", "type": "gaawe"}],
}
SAVED = {
    "containerVersionId": "9", "fingerprint": "saved-9",
    "container": LIVE["container"],
    "tag": [{"tagId": "1", "name": "Purchase <script>", "type": "gaawe"}],
    "tagManagerUrl": "https://tagmanager.google.com/#/versions/accounts/1/containers/2/versions/9",
}


@pytest.fixture
def env():
    offers = {"base_url": "https://viks.example"}
    record = {}
    with (
        patch.object(gtm_drafts, "policy", return_value=SimpleNamespace(**offers)),
        patch.object(gtm_drafts, "GTMStore") as store_type,
        patch.object(gtm_drafts, "api_request") as api,
        patch.object(gtm_publish, "AuthorizedSession"),
        patch.object(google_grant, "credentials", side_effect=lambda owner, scope: scope) as creds,
        patch.object(gtm_publish.uuid, "uuid4", return_value=SimpleNamespace(hex=PLAN)),
    ):
        store = store_type.return_value

        def create(plan):
            record.update(copy.deepcopy(plan))

        def transition(plan_id, prior, next_status, *, owner, result=None, **_kwargs):
            assert plan_id == PLAN and owner == OWNER and record["status"] == prior
            assert digest(record["change"]) == record["review_digest"]
            record["status"] = next_status
            if result is not None:
                record["result"] = result
            return copy.deepcopy(record)

        store.create.side_effect = create
        store.get.side_effect = lambda _: copy.deepcopy(record)
        store.transition.side_effect = transition
        api.side_effect = [LIVE, SAVED]
        preview = gtm_publish.propose(OWNER, "1", "2", "9")
        assert preview["approval_url"] == f"https://viks.example/gtm/approvals/{PLAN}"
        assert [call.args[1] for call in api.call_args_list] == ["GET", "GET"]
        api.reset_mock()
        creds.reset_mock()
        yield SimpleNamespace(api=api, store=store, record=record, creds=creds)


def test_publish_requires_owner_browser_approval_and_separate_grant(env):
    with pytest.raises(WriteBlocked):
        gtm_publish.apply("another member", PLAN)
    with pytest.raises(WriteBlocked, match="Godkänn"):
        gtm_publish.apply(OWNER, PLAN)
    env.api.assert_not_called()
    env.creds.assert_not_called()

    env.record["status"] = "approved"
    env.creds.side_effect = google_grant.GrantMissing("Missing permission")
    result = gtm_publish.apply(OWNER, PLAN)
    assert result["status"] == "permission_required"
    assert result["consent_url"].endswith("kanal=gtm_publish")
    env.creds.assert_called_once_with(OWNER, google_grant.GTM_PUBLISH)
    env.api.assert_not_called()
    env.store.transition.assert_not_called()


def test_approved_rollback_posts_once_and_verifies_live_configuration(env):
    env.record["status"] = "approved"
    env.api.side_effect = [LIVE, SAVED, {}, {**SAVED, "fingerprint": "now-live"}]
    result = gtm_publish.apply(OWNER, PLAN)
    assert result["status"] == "verified"
    assert result["live_version_id"] == "9"
    assert env.api.call_args_list[2].args[1:] == ("POST", PATH + "/versions/9:publish")
    assert env.api.call_args_list[2].kwargs["fingerprint"] == SAVED["fingerprint"]
    assert env.api.call_count == 4
    assert gtm_publish.apply(OWNER, PLAN)["status"] == "verified"
    assert env.api.call_count == 4


@pytest.mark.parametrize("drift", ["live", "saved"])
def test_changes_since_review_block_publishing(env, drift):
    env.record["status"] = "approved"
    env.api.side_effect = [
        {**LIVE, "fingerprint": "changed"} if drift == "live" else LIVE,
        {**SAVED, "fingerprint": "changed"} if drift == "saved" else SAVED,
    ]
    assert gtm_publish.apply(OWNER, PLAN)["status"] == "blocked"
    assert all(call.args[1] == "GET" for call in env.api.call_args_list)


def test_uncertain_publication_can_be_verified_without_resending_it(env):
    env.record["status"] = "approved"
    env.api.side_effect = [LIVE, SAVED, TimeoutError(), LIVE]
    assert gtm_publish.apply(OWNER, PLAN)["status"] == "unknown"
    assert gtm_publish.apply(OWNER, PLAN)["status"] == "unknown"
    assert env.api.call_count == 4
    env.api.reset_mock()
    env.api.side_effect = [SAVED]
    assert gtm_publish.reconcile(OWNER, PLAN)["status"] == "verified"
    assert env.api.call_args.args[1:] == ("GET", PATH + "/versions:live")


def test_active_execution_remains_untouched(env):
    env.record.update(status="executing", updated_at=time.time())
    assert gtm_publish.reconcile(OWNER, PLAN)["status"] == "executing"
    env.api.assert_not_called()
    env.store.transition.assert_not_called()


def test_review_shows_the_impact_and_escapes_provider_names(env):
    html = publication_review(env.record["change"], "GTM-Web", "csrf")
    assert "Godkänn publiceringen" in html
    assert "Live nu</strong> 11" in html and "Ny liveversion</strong> 9" in html
    assert "Purchase &lt;script&gt;" in html
    assert "Purchase <script>" not in html
    assert gtm_publish.safe_gtm_url("https://tagmanager.google.com.example/") == "https://tagmanager.google.com/"
    with pytest.raises(WriteBlocked, match="publiceringsförslag"):
        gtm_drafts.require_workspace_plan(env.record)
