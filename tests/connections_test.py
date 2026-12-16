from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest
from urllib.parse import parse_qs, urlsplit

from google.api_core.exceptions import PermissionDenied
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from ads_mcp import connections as hub, merchant_workflow
from ads_mcp.write_policy import digest


async def original_callback(request):
    return PlainTextResponse("original callback")


def test_google_accounts_keeps_ids_when_individual_names_are_unavailable():
    ids = ["1234567890", "2345678901", "3456789012"]
    with patch.object(hub, "GoogleAdsClient") as google_client:
        accounts = MagicMock()
        details = MagicMock()
        google_client.return_value.get_service.side_effect = [accounts, details]
        accounts.list_accessible_customers.return_value.resource_names = [
            f"customers/{account_id}" for account_id in ids
        ]

        def find_name(customer_id, **kwargs):
            if customer_id == ids[1]:
                raise PermissionDenied("Name unavailable")
            return [SimpleNamespace(customer=SimpleNamespace(
                id=int(ids[0]), descriptive_name=" Kafé & Butik "
            ))]

        details.search.side_effect = find_name
        assert hub.google_accounts(object()) == [
            (ids[0], "Kafé & Butik"), (ids[1], ""), (ids[2], "")
        ]


@pytest.mark.parametrize("count", [7, 8])
def test_google_accounts_show_names_and_make_long_lists_focusable(count):
    async def render(request):
        card = await hub.google_details({"owner": "preview"})
        return hub.page(card.content)

    accounts = [(str(i), "Kafé & Butik" if i == 0 else "") for i in range(count)]
    with (
        patch.object(hub.google_grant, "credentials"),
        patch.object(hub, "google_accounts", return_value=accounts),
        TestClient(Starlette(routes=[Route("/", render)])) as client,
    ):
        markup = client.get("/").text

    assert 'class="google-account-name">Kafé &amp; Butik</span>' in markup
    assert f'class="google-account-id">{count - 1}</span>' in markup
    assert ('tabindex="0" aria-label="Google Ads-konton"' in markup) == (count > 7)


def test_existing_callbacks_and_browser_binding():
    app = Starlette(
        routes=[
            Route("/auth/callback", original_callback),
            Route(hub.HOME, hub.dashboard, methods=["GET", "POST"]),
            Route(hub.HOME + "/google", hub.google_start),
            Route(
                hub.merchant_sheets.CONSENT_PATH + "/{ticket}",
                hub.sheet_consent_start,
            ),
        ],
        middleware=[Middleware(hub.DashboardCallback)],
    )
    client = TestClient(app, base_url="https://testserver")
    other = TestClient(app, base_url="https://testserver")
    environment = {
        "GOOGLE_ADS_MCP_OAUTH_CLIENT_SECRET": "test-secret",
        "GOOGLE_ADS_MCP_OAUTH_CLIENT_ID": "test-id",
    }
    db = MagicMock()
    docs = {}

    def issue(kind, record):
        sid = ("d" if kind == "dashboard" else "t") * 43
        docs[(sid, kind)] = record
        return sid

    db.issue.side_effect = issue
    db.peek.side_effect = lambda sid, kind: docs[(sid, kind)]
    with (
        patch.dict("os.environ", environment),
        patch.object(
            hub, "config", return_value={"base_url": "https://testserver"}
        ),
        patch.object(hub, "connection_store", return_value=db),
        patch.object(hub, "member_state", return_value="active") as member,
        patch.object(hub.google_grant, "grant_ref") as grant_ref,
        patch.object(hub.google_grant, "credentials"),
        patch.object(hub.google_grant, "save") as save,
        patch.object(hub, "google_accounts", return_value=[("123", "Övningskonto")]),
        patch.object(
            hub,
            "linkedin_details",
            return_value=hub.ChannelDetails(
                "Anslutet",
                "good",
                True,
                hub.accounts_disclosure(["LinkedIn-konto 456"]),
            ),
        ),
        patch.object(hub.httpx, "AsyncClient") as transport,
    ):
        http = AsyncMock()
        transport.return_value.__aenter__.return_value = http
        http.post.return_value = MagicMock(
            **{"json.return_value": {"access_token": "secret-token"}}
        )
        http.get.return_value = MagicMock(
            **{
                "json.return_value": {
                    "sub": "member-1",
                    "email_verified": True,
                    "email": "v@example.com",
                }
            }
        )
        assert "Mitt konto" in client.get(hub.HOME).text
        assert (
            client.get("/auth/callback?state=ordinary").text
            == "original callback"
        )
        begin = client.get(hub.HOME + "/google", follow_redirects=False)
        params = parse_qs(urlsplit(begin.headers["location"]).query)
        assert params["redirect_uri"] == ["https://testserver/auth/callback"]
        callback = "/auth/callback?code=test&state=" + params["state"][0]
        assert other.get(callback).status_code == 400
        http.post.assert_not_called()
        assert client.get(callback).status_code == 200
        assert "secret-token" not in str(docs)
        assert params["scope"] == ["openid email"]
        begin_ads = client.get(
            hub.HOME + "/google?kanal=google", follow_redirects=False
        )
        ads_params = parse_qs(urlsplit(begin_ads.headers["location"]).query)
        assert hub.ADS in ads_params["scope"][0]
        assert (
            client.get(
                "/auth/callback?code=ads&state=" + ads_params["state"][0]
            ).status_code
            == 200
        )
        save.assert_called_once()
        gtm_start = client.get(
            hub.HOME + "/google?kanal=gtm", follow_redirects=False
        )
        gtm_params = parse_qs(urlsplit(gtm_start.headers["location"]).query)
        assert gtm_params["scope"] == [
            "openid email " + hub.google_grant.GTM_READ + " " + hub.google_grant.GTM_EDIT
        ]
        callback_params = {"code": "gtm", "state": gtm_params["state"][0]}
        original_identity = http.get.return_value.json.return_value
        http.get.return_value.json.return_value = {
            **original_identity,
            "sub": "other-member",
        }
        mismatch = client.get("/auth/callback", params=callback_params)
        assert mismatch.status_code == 403
        save.assert_called_once()
        grant_ref.return_value.get.return_value.exists = False
        assert "kanal=gtm" in client.get(hub.HOME).text
        http.get.return_value.json.return_value = original_identity
        gtm_start = client.get(
            hub.HOME + "/google?kanal=gtm", follow_redirects=False
        )
        gtm_params = parse_qs(urlsplit(gtm_start.headers["location"]).query)
        gtm_result = client.get(
            "/auth/callback",
            params={"code": "gtm", "state": gtm_params["state"][0]},
            follow_redirects=False,
        )
        assert gtm_result.headers["location"] == hub.ACCOUNT
        assert save.call_args.args[-1] == hub.google_grant.GTM_READ
        edit_start = client.get(
            hub.HOME + "/google?kanal=gtm_edit", follow_redirects=False
        )
        edit_params = parse_qs(urlsplit(edit_start.headers["location"]).query)
        assert edit_params["scope"] == [
            "openid email " + hub.google_grant.GTM_READ + " " + hub.google_grant.GTM_EDIT
        ]
        assert (
            client.get(
                "/auth/callback",
                params={"code": "gtm-edit", "state": edit_params["state"][0]},
                follow_redirects=False,
            ).headers["location"]
            == hub.ACCOUNT
        )
        assert save.call_args.args[-1] == hub.google_grant.GTM_READ
        for key, scope in (
            ("drive", hub.google_grant.DRIVE_READ),
            ("ga4", hub.google_grant.GA4_READ),
            ("gsc", hub.google_grant.GSC_READ),
            ("merchant", hub.google_grant.MERCHANT),
            ("gtm_preview", hub.google_grant.GTM_VERSION_PREVIEW),
            ("gtm_publish", hub.google_grant.GTM_PUBLISH),
        ):
            start = client.get(
                hub.HOME + "/google?kanal=" + key, follow_redirects=False
            )
            query = parse_qs(urlsplit(start.headers["location"]).query)
            assert query["scope"] == ["openid email " + scope]
            result = client.get(
                "/auth/callback",
                params={"code": "test", "state": query["state"][0]},
                follow_redirects=False,
            )
            assert result.headers["location"] == hub.ACCOUNT
            assert save.call_args.args[-1] == scope
        grant_ref.return_value.get.return_value.exists = True
        dashboard = client.get(hub.HOME)
        assert all(x in dashboard.text for x in ("123", "456", "v@example.com"))
        assert dashboard.text.count("<summary>Visa konton</summary>") == 2
        assert dashboard.text.count('class="channel-card__primary"') == 9
        assert 'id="snapchat-konton"' in dashboard.text
        assert 'id="meta-konton"' in dashboard.text
        for channel in ("google", "linkedin", "gtm", "ga4", "merchant", "gsc"):
            assert (
                f'action="{hub.HOME}/{channel}/koppla-bort"' in dashboard.text
            )
        assert "Anslut igen" in dashboard.text
        assert 'id="drive-konton"' in dashboard.text
        assert "kanal=merchant_sheets" not in dashboard.text
        assert all(
            f"/icons/{filename}" in dashboard.text
            for filename in (
                "google-ads.webp",
                "linkedin-in.png",
                "google-tag-manager.svg",
                "google-search-console.png",
                "google-merchant-center.png",
                "google-drive.png",
            )
        )
        assert (
            client.post(
                hub.HOME, headers={"origin": "https://example.com"}
            ).status_code
            == 403
        )
        response = client.post(
            hub.HOME,
            headers={"origin": "https://testserver"},
            follow_redirects=False,
        )
        assert response.headers["location"].startswith("/linkedin/connect/")
        assert db.issue.call_args.args == (
            "connect",
            {"owner": digest({"provider": "google", "subject": "member-1"})},
        )
        owner = digest({"provider": "google", "subject": "member-1"})
        ticket = db.issue(hub.merchant_sheets.CONSENT_TICKET, {"owner": owner})
        path = f"{hub.merchant_sheets.CONSENT_PATH}/{ticket}"
        begin = other.get(path, follow_redirects=False)
        scope = parse_qs(urlsplit(begin.headers["location"]).query)
        assert scope["scope"] == [
            "openid email " + hub.google_grant.MERCHANT_SHEETS
        ]
        assert scope["access_type"] == ["offline"]
        callback_params = {"code": "sheets", "state": scope["state"][0]}
        with patch.object(
            merchant_workflow,
            "finish_sheet_consent",
            return_value={"plan_id": "b" * 32},
        ) as finish:
            http.get.return_value.json.return_value = {
                **original_identity,
                "sub": "different",
            }
            assert (
                other.get(
                    "/auth/callback",
                    params=callback_params,
                    follow_redirects=False,
                ).status_code
                == 403
            )
            finish.assert_not_called()
            http.get.return_value.json.return_value = original_identity
            begin = other.get(path, follow_redirects=False)
            callback_params["state"] = parse_qs(
                urlsplit(begin.headers["location"]).query
            )["state"][0]
            approved = other.get(
                "/auth/callback", params=callback_params, follow_redirects=False
            )
            assert (
                approved.headers["location"]
                == "/merchant/approvals/" + "b" * 32
            )
            finish.assert_called_once_with(
                owner, ticket, {"access_token": "secret-token"}
            )
        assert client.get(callback).status_code == 400
        begin = client.get(
            hub.HOME + "/google?kanal=linkedin", follow_redirects=False
        )
        params = parse_qs(urlsplit(begin.headers["location"]).query)
        direct = client.get(
            "/auth/callback?code=another&state=" + params["state"][0],
            follow_redirects=False,
        )
        assert direct.headers["location"].startswith("/linkedin/connect/")

        proposal_path = "/approvals/" + "a" * 32
        batch_path = "/meta/approval-batches/" + "b" * 32
        for requested, expected in (
            (proposal_path, proposal_path),
            (batch_path, batch_path),
            (hub.ACTIVITY_PATH, hub.ACTIVITY_PATH),
            ("//example.com", hub.HOME),
        ):
            begin = client.get(
                hub.HOME + "/google",
                params={"till": requested},
                follow_redirects=False,
            )
            state = parse_qs(urlsplit(begin.headers["location"]).query)[
                "state"
            ][0]
            result = client.get(
                "/auth/callback",
                params={"code": "test", "state": state},
                follow_redirects=False,
            )
            assert result.headers["location"] == expected
        member.return_value = "pending"
        begin = client.get(
            hub.HOME + "/google?kanal=google", follow_redirects=False
        )
        assert begin.headers["location"] == hub.ACCOUNT


def test_disconnect_targets_only_the_members_product():
    base = "https://testserver"
    app = Starlette(
        routes=[
            Route(
                hub.HOME + "/{channel}/koppla-bort",
                hub.disconnect_channel,
                methods=["POST"],
            ),
        ]
    )
    client = TestClient(app, base_url=base, follow_redirects=False)
    path = hub.HOME + "/gtm/koppla-bort"
    with (
        patch.object(hub, "config", return_value={"base_url": base}),
        patch.object(hub, "session", return_value={"owner": "me"}) as session,
        patch.object(hub, "member_state", return_value="active") as state,
        patch.object(hub.google_grant, "disconnect") as disconnect,
        patch.object(hub, "connection_store") as store,
    ):
        assert client.get(path).status_code == 405
        assert client.post(path).status_code == 403
        assert (
            client.post(
                path, headers={"origin": "https://other.example"}
            ).status_code
            == 403
        )
        headers = {"origin": base}
        assert (
            client.post(
                hub.HOME + "/unknown/koppla-bort", headers=headers
            ).status_code
            == 404
        )
        session.return_value = None
        assert client.post(path, headers=headers).status_code == 303
        session.return_value = {"owner": "me"}
        state.return_value = "pending"
        assert client.post(path, headers=headers).status_code == 303
        disconnect.assert_not_called()
        store.assert_not_called()
        state.return_value = "active"
        for channel, scopes in (
            (
                "gtm",
                [
                    hub.google_grant.GTM_READ,
                    hub.google_grant.GTM_EDIT,
                    hub.google_grant.GTM_VERSION_PREVIEW,
                    hub.google_grant.GTM_PUBLISH,
                ],
            ),
            ("ga4", [hub.google_grant.GA4_READ]),
            ("gsc", [hub.google_grant.GSC_READ]),
            (
                "merchant",
                [hub.google_grant.MERCHANT, hub.google_grant.MERCHANT_SHEETS],
            ),
            ("merchant_sheets", [hub.google_grant.MERCHANT_SHEETS]),
            ("google", [hub.ADS]),
        ):
            response = client.post(
                f"{hub.HOME}/{channel}/koppla-bort",
                headers=headers,
                data={"owner": "other"},
            )
            assert response.headers["location"] == hub.ACCOUNT
            disconnect.assert_called_with("me", scopes)
        assert (
            client.post(
                hub.HOME + "/linkedin/koppla-bort", headers=headers
            ).status_code
            == 303
        )
        store.return_value.disconnect.assert_called_once_with("me")


def test_google_disconnect_removes_grants_and_blocks_legacy_ads_sessions():
    grants = hub.google_grant
    with (
        patch("ads_mcp.linkedin_auth.connection_store") as store,
        patch.object(grants, "grant_ref") as ref,
    ):
        ref.side_effect = lambda owner, scope: (owner, scope)
        batch = store.return_value.client.batch.return_value
        grants.disconnect("member", [grants.GTM_READ, grants.GTM_EDIT])
        assert batch.delete.call_args_list == [
            call(("member", grants.GTM_READ)),
            call(("member", grants.GTM_EDIT)),
        ]
        batch.commit.assert_called_once()
        grants.disconnect("member", [hub.ADS])
        batch.set.assert_called_once_with(
            ("member", hub.ADS), {"disconnected": True}
        )
        ref.side_effect = None
        document = ref.return_value.get.return_value
        document.to_dict.return_value = None
        assert grants.credentials("member", legacy_token="old").token == "old"
        document.to_dict.return_value = {"disconnected": True}
        with pytest.raises(hub.WriteBlocked):
            grants.credentials("member", legacy_token="old")
