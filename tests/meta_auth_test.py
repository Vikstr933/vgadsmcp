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
        invalid = client.get(callback)
        assert invalid.status_code == 400 and "annan Viks-session" in invalid.text
        assert invalid.headers["referrer-policy"] == "no-referrer"
        assert calls == []
        client.cookies.set(connections.SESSION, "session")
        assert client.get(callback, headers={"owner": "other-owner"}).status_code == 400
        assert calls == []
        client.post(meta_auth.CONNECT, headers={"origin": settings["base_url"]})
        assert client.get(callback).status_code == 303
        assert client.get(callback).status_code == 400
        assert calls == [("test-owner", "login-code", settings)]
        client.post(meta_auth.CONNECT, headers={"origin": settings["base_url"]})
        refused = client.get(
            meta_auth.CALLBACK,
            params={
                "state": "generated-state",
                "error_code": "1349048",
                "error_message": "private provider message",
            },
        )
        assert refused.status_code == 400 and "1349048" in refused.text
        assert "private provider message" not in refused.text
        assert len(calls) == 1


@pytest.mark.parametrize(
    "token_type, scopes, app_id, expected_error",
    [
        ("USER", ["ads_management"], "123", None),
        ("USER", ["ads_management"], 123, None),
        ("SYSTEM_USER", ["ads_management"], "123", "User access token"),
        ("USER", ["ads_read"], "123", "ads_management"),
        ("USER", ["ads_management"], "789", "giltig för Viks-appen"),
    ],
)
def test_token_exchange_accepts_only_personal_ads_management(
    monkeypatch, settings, token_type, scopes, app_id, expected_error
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
    requests = []

    def oauth_get(edge, params):
        requests.append((edge, params))
        return next(responses)

    monkeypatch.setattr(meta_auth, "oauth_get", oauth_get)
    monkeypatch.setattr(
        meta_auth,
        "store",
        lambda: type("Store", (), {"save": lambda _, *args: calls.append(args)})(),
    )
    if expected_error:
        with pytest.raises(WriteBlocked, match=expected_error):
            meta_auth.finish_login("owner", "login-code", settings)
        assert calls == []
    else:
        meta_auth.finish_login("owner", "login-code", settings)
        assert calls == [("owner", "123", "long", now + 600)]
    assert requests[-1] == (
        "debug_token",
        {"input_token": "long", "access_token": "123|app-secret"},
    )


def test_graph_failure_identifies_the_step_and_omits_raw_error(monkeypatch, settings):
    def reject(*args, **kwargs):
        raise meta_auth.MetaOAuthResponseError(
            400,
            {"code": 190, "error_subcode": 36007, "message": "app-secret login-code"},
        )

    monkeypatch.setattr(meta_auth, "oauth_get", reject)
    with pytest.raises(WriteBlocked, match="växla inloggningskoden") as error:
        meta_auth.finish_login("owner", "login-code", settings)
    assert "HTTP 400, kod 190, underkod 36007" in str(error.value)
    assert "app-secret" not in str(error.value) and "login-code" not in str(error.value)


def test_invalid_app_secret_shows_safe_diagnostic(monkeypatch, settings):
    def reject(*args, **kwargs):
        raise meta_auth.MetaOAuthResponseError(
            400,
            {
                "code": 1,
                "message": "Error validating client secret.",
                "fbtrace_id": "AXf_123456",
            },
        )

    monkeypatch.setattr(meta_auth, "oauth_get", reject)
    with pytest.raises(WriteBlocked, match="Meta avvisade Viks apphemlighet") as error:
        meta_auth.finish_login("owner", "login-code", settings)
    assert "Meta-referens AXf_123456" in str(error.value)
    assert settings["secret"] not in str(error.value)
