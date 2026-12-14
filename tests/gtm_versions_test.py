"""Check GTM version comparisons and workspace validation boundaries."""

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastmcp import Client

from ads_mcp import google_grant, gtm_drafts, gtm_versions
from ads_mcp.tools import gtm
from ads_mcp.write_policy import WriteBlocked, digest


def test_compare_tools_show_configuration_changes_without_parameter_values():
    async def verify():
        before = {
            "containerVersionId": "10",
            "tag": [{"tagId": "2", "name": "Purchase", "fingerprint": "a", "parameter": [{"value": "secret-old"}]}],
            "variable": [{"variableId": "9", "name": "Old"}],
        }
        after = {
            "containerVersionId": "11",
            "tag": [{"tagId": "2", "name": "Purchase", "fingerprint": "b", "parameter": [{"value": "secret-new"}]}],
            "gtagConfig": [{"gtagConfigId": "1", "name": "Main tag"}],
        }
        with patch.object(gtm, "read", side_effect=[before, after]) as read:
            async with Client(gtm.gtm_mcp) as client:
                result = await client.call_tool(
                    "compare_versions",
                    {"account_id": "1", "container_id": "2", "to_version_id": "11"},
                )
        assert [call.args[0] for call in read.call_args_list] == [
            "accounts/1/containers/2/versions:live",
            "accounts/1/containers/2/versions/11",
        ]
        data = result.structured_content
        assert data["counts"] == {"added": 1, "removed": 1, "modified": 1}
        tag = next(item for item in data["changes"] if item["kind"] == "tag")
        assert tag["changed_fields"] == ["parameter"]
        assert "secret-" not in str(data)

    asyncio.run(verify())


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ({"containerVersion": {"containerVersionId": "0"}}, "compiled"),
        ({"compilerError": True}, "compiler_error"),
        ({"syncStatus": {"mergeConflict": True}}, "sync_blocked"),
        ({}, "unconfirmed"),
    ],
)
def test_validate_uses_a_separate_grant_and_only_previews_applied_workspaces(reply, expected):
    plan_id = "1" * 32
    change = {"container": {"publicId": "GTM-Web"}, "container_path": "accounts/1/containers/2"}
    plan = {
        "id": plan_id,
        "change": change,
        "owner": "member",
        "review_digest": digest(change),
        "status": "approved",
        "result": {"workspace_id": "87"},
    }
    settings = SimpleNamespace(base_url="https://viks.example")
    with (
        patch.object(gtm_drafts, "policy", return_value=settings),
        patch.object(gtm_drafts, "GTMStore") as store,
        patch.object(gtm_drafts, "api_request", return_value=reply) as api,
        patch.object(gtm_versions, "AuthorizedSession"),
        patch.object(google_grant, "credentials") as credentials,
    ):
        store.return_value.get.return_value = plan
        with pytest.raises(WriteBlocked):
            gtm_versions.validate_draft("another-member", plan_id)
        with pytest.raises(WriteBlocked, match="godkänt utkast"):
            gtm_versions.validate_draft("member", plan_id)
        credentials.assert_not_called()

        plan["status"] = "applied"
        credentials.side_effect = google_grant.GrantMissing("Missing permission")
        consent = gtm_versions.validate_draft("member", plan_id)
        assert consent["status"] == "permission_required"
        assert consent["consent_url"].endswith("/anslutningar/google?kanal=gtm_preview")
        api.assert_not_called()

        credentials.side_effect = None
        result = gtm_versions.validate_draft("member", plan_id)
        assert credentials.call_args.args == ("member", google_grant.GTM_VERSION_PREVIEW)
        assert api.call_args.args[1:] == (
            "POST", "accounts/1/containers/2/workspaces/87:quick_preview"
        )
        assert result["status"] == expected
        assert result["published"] is False
        api.assert_called_once()
