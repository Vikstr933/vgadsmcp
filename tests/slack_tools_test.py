"""Slack OAuth, workspace separation and read-only provider behavior."""

import asyncio
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.requests import Request

from ads_mcp import slack, slack_auth, slack_portal
from ads_mcp.connections import SESSION
from ads_mcp.write_policy import WriteBlocked, digest

OWNER = "a" * 64
OTHER = "b" * 64
TEAM = "T0123456"
SECOND = "T9876543"
TOKEN = "xoxp-test-fixture"
ROOT = "1746570052.123456"
APP = "https://app.viksannonsverktyg.se"
HOST = "customer-a.slack.com"


def grant(team=TEAM, scopes=slack.PUBLIC):
    return {"token": TOKEN, "team_id": team, "host": HOST, "scopes": sorted(scopes)}


def message(channel, *, team=TEAM, host=HOST, kind=None):
    return {
        "channel_id": channel, "team_id": team, "channel_type": kind,
        "content": "Hej från testarbetsytan",
        "permalink": f"https://{host}/archives/{channel}/p1746570052123456",
    }


def test_public_search_filters_other_workspaces_and_conversation_types(monkeypatch):
    def upstream(method, *, token, body):
        assert method == "assistant.search.context"
        assert token == TOKEN
        assert body["channel_types"] == ["public_channel"]
        assert body["content_types"] == ["messages"]
        assert body["include_context_messages"] is False
        return {"results": {"messages": [
            message("C0123456"),
            message("C0123456", team=SECOND),
            message("C0123456", host="customer-b.slack.com"),
            message("C0123456", kind="private_channel"),
            message("G0123456"),
            message("D0123456"),
        ]}}

    monkeypatch.setattr(slack, "request", upstream)
    result = slack.search(grant(), "brief", False, 8)
    assert [row["channel_id"] for row in result["messages"]] == ["C0123456"]
    assert result["workspace_id"] == TEAM
    assert result["excluded_unverified_messages"] == 5


def test_private_search_requires_optional_scope(monkeypatch):
    def upstream(method, *, token, body):
        assert body["channel_types"] == ["public_channel", "private_channel"]
        return {"results": {"messages": [message("G0123456", kind="private_channel")]}}

    monkeypatch.setattr(slack, "request", upstream)
    with pytest.raises(WriteBlocked):
        slack.search(grant(), "brief", True, 8)
    result = slack.search(grant(scopes=slack.PUBLIC | slack.PRIVATE), "brief", True, 8)
    assert result["messages"][0]["channel_id"] == "G0123456"


def test_read_dm_needs_both_exact_workspace_and_dm_permission(monkeypatch):
    def upstream(method, *, token, params):
        assert token == TOKEN
        if method == "conversations.info":
            assert params == {"channel": "D0123456"}
            return {"channel": {"id": "D0123456", "is_im": True, "context_team_id": TEAM}}
        assert method == "conversations.replies"
        assert params == {"channel": "D0123456", "ts": ROOT, "limit": 4}
        return {"messages": [
            {"text": "Test message", "ts": ROOT},
            {"text": "Different team", "ts": "1746570053.123456", "team": SECOND},
        ]}

    monkeypatch.setattr(slack, "request", upstream)
    link = f"https://{HOST}/archives/D0123456/p1746570053123456?thread_ts={ROOT}&cid=D0123456"
    authorized = grant(scopes=slack.PUBLIC | slack.DM)
    with pytest.raises(WriteBlocked, match="Slack-arbetsytan"):
        slack.read_thread(authorized, link.replace(HOST, "customer-b.slack.com"), 4)
    with pytest.raises(WriteBlocked, match="inte ansluten"):
        slack.read_thread(grant(), link, 4)
    result = slack.read_thread(authorized, link, 4)
    assert [row["text"] for row in result["messages"]] == ["Test message"]
    assert result["messages"][0]["permalink"].endswith("/p1746570052123456")


def test_same_domain_dm_link_cannot_read_other_workspace_thread(monkeypatch):
    def upstream(method, *, token, params):
        assert method == "conversations.info"
        return {"channel": {"id": "D0123456", "is_im": True, "context_team_id": SECOND}}

    monkeypatch.setattr(slack, "request", upstream)
    with pytest.raises(WriteBlocked, match="konversationens arbetsyta"):
        slack.read_thread(grant(scopes=slack.PUBLIC | slack.DM),
                          f"https://{HOST}/archives/D0123456/p1746570052123456", 4)


def test_read_group_dm_does_not_use_private_channel_grant(monkeypatch):
    def upstream(method, *, token, params):
        assert method == "conversations.info"
        return {"channel": {"id": "G0123456", "is_private": True, "is_mpim": True,
                            "context_team_id": TEAM}}

    monkeypatch.setattr(slack, "request", upstream)
    with pytest.raises(WriteBlocked, match="inte ansluten"):
        slack.read_thread(grant(scopes=slack.PUBLIC | slack.PRIVATE),
                          f"https://{HOST}/archives/G0123456/p1746570052123456", 4)


@pytest.fixture
def store(monkeypatch):
    records = {}

    class Ref:
        def __init__(self, path):
            self.path = path
            self.id = path[-1] if path else ""

        def to_dict(self):
            return records.get(self.path)

        def get(self):
            return self

        def collection(self, name):
            return Ref((*self.path, name))

        document = collection

        def set(self, data):
            records[self.path] = data

        def delete(self):
            records.pop(self.path, None)

        def stream(self):
            return [Ref(path) for path in records if path[:-1] == self.path]

    monkeypatch.setattr(slack_auth, "connection_store", lambda: SimpleNamespace(client=Ref(())))
    monkeypatch.setattr(slack_auth, "config", lambda **kw: {"base_url": APP, "encryption": "test-key"})
    monkeypatch.setenv("SLACK_MCP_CLIENT_ID", "1234.5678")
    monkeypatch.setenv("SLACK_MCP_CLIENT_SECRET", "test-client-secret")
    return records


def test_oauth_grants_are_encrypted_and_separate_per_owner_and_workspace(monkeypatch, store):
    def exchange(**params):
        team = params["code"]
        return {"team": {"id": team, "name": team}, "authed_user": {
            "id": "U0123456", "token_type": "user", "access_token": TOKEN,
            "scope": ",".join(sorted(slack.ALL_SCOPES)),
        }}

    def identity(method, *, token):
        assert method == "auth.test"
        return {"url": f"https://{HOST}/", "team_id": TEAM, "user_id": "U0123456"}

    intent = {"team_id": TEAM, "scopes": sorted(slack.PUBLIC)}
    monkeypatch.setattr(slack_auth, "oauth_exchange", exchange)
    monkeypatch.setattr(slack, "request", identity)
    with pytest.raises(WriteBlocked, match="annan arbetsyta"):
        slack_auth.finish(OWNER, SECOND, intent)
    assert store == {}
    slack_auth.finish(OWNER, TEAM, intent)
    assert TOKEN not in str(store)
    assert slack_auth.grant_for(OWNER, TEAM)["scopes"] == sorted(slack.PUBLIC)
    with pytest.raises(WriteBlocked):
        slack_auth.grant_for(OTHER, TEAM)
    with pytest.raises(WriteBlocked):
        slack_auth.grant_for(OWNER, SECOND)
    assert slack_auth.workspaces(OTHER) == []
    assert slack_auth.workspaces(OWNER)[0]["direct_messages"] is False

    original = slack_auth.documents(OWNER).document(TEAM)
    slack_auth.documents(OTHER).document(TEAM).set(original.to_dict())
    with pytest.raises(WriteBlocked):
        slack_auth.grant_for(OTHER, TEAM)

    slack_auth.disconnect(OTHER, TEAM)
    monkeypatch.setattr(slack, "request", lambda *args, **kwargs: {
        "url": "https://customer-b.slack.com/", "team_id": SECOND, "user_id": "U0123456",
    })
    slack_auth.finish(OWNER, SECOND, {"team_id": None, "scopes": sorted(slack.PUBLIC)})
    rows = slack_auth.workspaces(OWNER)
    assert {(row["id"], row["domain"]) for row in rows} == {
        (TEAM, HOST), (SECOND, "customer-b.slack.com"),
    }
    slack_auth.disconnect(OWNER, TEAM)
    assert [row["id"] for row in slack_auth.workspaces(OWNER)] == [SECOND]


def post_form(origin, form):
    async def receive():
        return {"type": "http.request", "body": form.encode()}
    return Request({
        "type": "http", "method": "POST", "path": "/slack/connect",
        "headers": [
            (b"cookie", f"{SESSION}=browser-session".encode()),
            (b"origin", origin.encode()),
            (b"content-type", b"application/x-www-form-urlencoded"),
        ],
    }, receive)


def test_oauth_start_origin_and_explicit_scope_choice(monkeypatch, store):
    async def member(_request):
        return {"owner": OWNER}, None

    def issue(kind, data):
        assert kind == slack_auth.NONCE_KIND
        assert data["browser"] == digest({"browser": "browser-session"})
        assert data["owner"] == OWNER
        assert data["team_id"] == TEAM
        assert set(data["scopes"]) == slack.PUBLIC | slack.DM
        return "test-state"

    monkeypatch.setattr(slack_portal, "browser_user", member)
    monkeypatch.setattr(slack_portal, "config", slack_auth.config)
    monkeypatch.setattr("ads_mcp.membership.config", slack_auth.config)
    monkeypatch.setattr(slack_portal, "connection_store", lambda: SimpleNamespace(issue=issue))
    form = f"team={TEAM}&dm=yes"
    assert asyncio.run(slack_portal.connect(post_form("https://elsewhere.test", form))).status_code == 400
    result = asyncio.run(slack_portal.connect(post_form(APP, form)))
    assert result.status_code == 303
    link = urlsplit(result.headers["location"])
    assert link.netloc == "slack.com"
    params = parse_qs(link.query)
    assert params["redirect_uri"] == [APP + slack_auth.CALLBACK]
    assert set(params["user_scope"][0].split(",")) == slack.PUBLIC | slack.DM
    assert "scope" not in params
    assert "client_secret" not in params
