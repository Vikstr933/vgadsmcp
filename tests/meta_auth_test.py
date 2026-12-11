from time import time
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from ads_mcp import connections, meta_auth
from ads_mcp.write_policy import WriteBlocked, digest


@pytest.fixture
def settings(monkeypatch):
    values = {
        "app_id": "123",
        "secret": "app-secret",
        "config_id": "456",
        "base_url": "https://viks.example",
    }
    monkeypatch.setattr(meta_auth, "oauth_settings", lambda: values)
    return values


def test_login_is_bound_to_owner_and_browser_and_consumed_once(monkeypatch, settings):
    class Nonces:
        record = None

        def issue(self, kind, data):
            self.record = (kind, data)
            return "generated-state"

        def consume(self, state, kind, session):
            if not self.record or state != "generated-state" or self.record[0] != kind:
                raise WriteBlocked("Invalid state.")
            data = self.record[1]
            if data["browser"] != digest({"browser": session}):
                raise WriteBlocked("Invalid browser.")
            self.record = None
            return data

    nonces = Nonces()
    monkeypatch.setattr(meta_auth, "connection_store", lambda: nonces)
    calls = []
    monkeypatch.setattr(meta_auth, "finish_login", lambda *args: calls.append(args))

    async def signed_in(request):
        return {"owner": request.headers.get("owner", "test-owner")}, None

    monkeypatch.setattr(meta_auth, "browser_user", signed_in)
    app = Starlette(
        routes=[
            Route(meta_auth.CONNECT, meta_auth.connect_page, methods=["POST"]),
            Route(meta_auth.CALLBACK, meta_auth.callback_page),
        ]
    )
    with TestClient(
        app, base_url=settings["base_url"], follow_redirects=False
    ) as client:
        client.cookies.set(connections.SESSION, "session")
        assert (
            client.post(
                meta_auth.CONNECT, headers={"origin": "https://elsewhere.test"}
            ).status_code
            == 403
        )
        response = client.post(
            meta_auth.CONNECT, headers={"origin": settings["base_url"]}
        )
        assert response.status_code == 303
        target = urlsplit(response.headers["location"])
        assert target.netloc == "www.facebook.com"
        query = parse_qs(target.query)
        assert query["config_id"] == ["456"]
        assert query["response_type"] == ["code"]
        assert query["redirect_uri"] == [settings["base_url"] + meta_auth.CALLBACK]
        assert "scope" not in query and "app-secret" not in target.query

        callback = meta_auth.CALLBACK + "?code=login-code&state=generated-state"
        client.cookies.set(connections.SESSION, "different-session")
        assert client.get(callback).status_code == 400
        assert calls == []
        client.cookies.set(connections.SESSION, "session")
        assert client.get(callback, headers={"owner": "other-owner"}).status_code == 400
        assert calls == []
        client.post(meta_auth.CONNECT, headers={"origin": settings["base_url"]})
        assert client.get(callback).status_code == 303
        assert client.get(callback).status_code == 400
        assert calls == [("test-owner", "login-code", settings)]


@pytest.mark.parametrize(
    "token_type, scopes, app_id, succeeds",
    [
        ("USER", ["ads_management"], "123", True),
        ("SYSTEM_USER", ["ads_management"], "123", False),
        ("USER", ["ads_read"], "123", False),
        ("USER", ["ads_management"], "789", False),
    ],
)
def test_token_exchange_accepts_only_personal_ads_management(
    monkeypatch, settings, token_type, scopes, app_id, succeeds
):
    now = int(time())
    responses = iter(
        [
            {"access_token": "short"},
            {"access_token": "long"},
            {
                "data": {
                    "is_valid": True,
                    "type": token_type,
                    "scopes": scopes,
                    "app_id": app_id,
                    "expires_at": now + 800,
                    "data_access_expires_at": now + 600,
                }
            },
        ]
    )
    calls = []
    monkeypatch.setattr(meta_auth, "oauth_get", lambda *args, **kwargs: next(responses))
    monkeypatch.setattr(
        meta_auth,
        "store",
        lambda: type("Store", (), {"save": lambda _, *args: calls.append(args)})(),
    )
    if succeeds:
        meta_auth.finish_login("owner", "login-code", settings)
        assert calls == [("owner", "123", "long", now + 600)]
    else:
        with pytest.raises(WriteBlocked, match="ads_management"):
            meta_auth.finish_login("owner", "login-code", settings)
        assert calls == []
