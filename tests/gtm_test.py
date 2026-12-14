"""Test the separate, read-only GTM grant and mounted tool inputs."""

import asyncio
from unittest.mock import patch

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from ads_mcp import google_grant
from ads_mcp.tools import gtm


def test_gtm_reads_use_only_the_signed_in_members_grant():
    async def verify():
        with (
            patch.object(gtm, "principal", return_value="member"),
            patch.object(google_grant, "credentials") as credential,
            patch.object(gtm, "AuthorizedSession") as transport,
        ):
            session = transport.return_value.__enter__.return_value
            session.get.return_value.status_code = 200
            session.get.return_value.json.return_value = {
                "tag": [{"tagId": "4"}]
            }
            async with Client(gtm.gtm_mcp) as client:
                args = {
                    "account_id": "1",
                    "container_id": "2",
                    "workspace_id": "3",
                    "kind": "tags",
                    "page_token": "next",
                }
                await client.call_tool("list_entities", args)
                credential.assert_called_once_with(
                    "member", google_grant.GTM_READ
                )
                url = gtm.BASE + "accounts/1/containers/2/workspaces/3/tags"
                assert session.get.call_args.args == (url,)
                assert session.get.call_args.kwargs["allow_redirects"] is False
                assert (
                    session.get.call_args.kwargs["params"]["pageToken"]
                    == "next"
                )
                with pytest.raises(ToolError):
                    await client.call_tool(
                        "list_entities", {**args, "account_id": "1/2"}
                    )
                session.get.assert_called_once()

    asyncio.run(verify())


def test_oauth_grants_use_different_firestore_collections():
    with patch("ads_mcp.linkedin_auth.connection_store") as store:
        collection = store.return_value.client.collection
        google_grant.grant_ref("member")
        collection.assert_called_once_with("viks_google_ads_grants")
        google_grant.grant_ref("member", google_grant.GTM_READ)
        collection.assert_called_with("viks_gtm_grants")


def test_container_audit_traces_references_without_returning_configuration_values():
    async def verify():
        tag = {
            "tagId": "4",
            "name": "Purchase",
            "type": "gaawe",
            "firingTriggerId": ["8"],
            "blockingTriggerId": ["2147479553"],
            "setupTag": [{"tagName": "Base"}],
            "parameter": [{"value": "{{Order ID}} private-config-value"}],
            "consentSettings": {
                "consentStatus": "needed",
                "consentType": {"list": [{"type": "template", "value": "analytics_storage"}]},
            },
        }
        version = {
            "containerVersionId": "22",
            "tag": [tag, {"tagId": "5", "name": "Base", "type": "googtag"}],
            "trigger": [{
                "triggerId": "8", "name": "Purchase event", "type": "customEvent",
                "customEventFilter": [{"parameter": [{"value": "{{Event}}"}]}],
            }],
            "variable": [{"variableId": "7", "name": "Order ID", "type": "v"}],
            "builtInVariable": [{"name": "Event", "type": "event"}],
            "client": [{"clientId": "6"}],
        }

        with patch.object(gtm, "read", return_value=version) as read:
            async with Client(gtm.gtm_mcp) as client:
                args = {"account_id": "1", "container_id": "2"}
                result = await client.call_tool(
                    "audit_published_container", {**args, "limit": 1}
                )
                assert read.call_args.args == ("accounts/1/containers/2/versions:live",)
                snapshot = result.structured_content
                assert snapshot["source"] == "published"
                assert snapshot["next_offset"] == 1
                assert snapshot["summary"]["server_clients"] == 1
                row = snapshot["tags"][0]
                assert row["firing_triggers"][0]["variable_references"] == [
                    {"name": "Event", "kind": "built_in"}
                ]
                assert row["variable_references"] == [{"name": "Order ID", "kind": "custom"}]
                assert row["blocking_triggers"][0]["found_in_version"] is False
                assert row["additional_consent"]["types"] == ["analytics_storage"]
                assert row["tag_sequence"]["setupTag"][0]["found_in_version"] is True
                assert "private-config-value" not in str(snapshot)
                await client.call_tool("audit_published_container", {
                    **args, "offset": 1, "version_id": "22"
                })
                assert read.call_args.args == ("accounts/1/containers/2/versions/22",)
                with pytest.raises(ToolError, match="version_id"):
                    await client.call_tool("audit_published_container", {**args, "offset": 1})
                assert read.call_count == 2

    asyncio.run(verify())
