"""Exercise self-registration, manual approval and the direct MCP boundary."""

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient
from ads_mcp import membership as m, google_grant
from google.api_core.exceptions import AlreadyExists


def user(email="one@example.com", hd=None):
    return m.verified_user(
        {"sub": "synthetic", "email": email, "email_verified": True, "hd": hd}
    )


def test_automatic_requires_workspace_and_verified_address():
    assert m.automatic(user("one@socialzense.se", "socialzense.se"))
    assert not m.automatic(user("one@socialzense.se"))
    assert not m.automatic(
        user("one@socialzense.se.example.com", "socialzense.se")
    )
    with pytest.raises(ValueError):
        m.verified_user(
            {
                "sub": "x",
                "email": "one@socialzense.se",
                "email_verified": "false",
                "hd": "socialzense.se",
            }
        )


def test_register_once_does_not_override_an_existing_decision():
    person = user()
    with (
        patch.object(m, "collection") as col,
        patch("ads_mcp.connections.crypto") as crypto,
    ):
        ref = col.return_value.document.return_value
        ref.get.return_value.to_dict.return_value = None
        crypto.return_value.encrypt.return_value = b"ciphertext"
        assert m.member_state(person) == "missing"
        ref.create.assert_not_called()
        assert m.member_state(person, signup=True) == "registered"
        assert ref.create.call_args.args[0]["email"] == "ciphertext"
        ref.get.return_value.to_dict.side_effect = [
            None,
            {"status": "declined"},
        ]
        ref.create.side_effect = AlreadyExists("race")
        assert m.member_state(person, signup=True) == "declined"


def test_direct_mcp_gate_protects_mounted_tools():
    app = FastMCP("members")
    app.add_middleware(m.MemberGate())
    ads = FastMCP("ads")
    calls = []

    @ads.tool
    def report():
        calls.append(1)
        return "ok"

    app.mount(ads, namespace="google")

    async def run():
        async with Client(app) as client:
            for status in ("missing", "registered", "pending", "declined"):
                lookup.return_value = status
                with pytest.raises(ToolError):
                    await client.call_tool("google_report", {})
            assert not calls
            lookup.return_value = "active"
            await client.call_tool("google_report", {})
            assert calls == [1]

    with (
        patch.object(
            m,
            "get_access_token",
            return_value=SimpleNamespace(
                claims={
                    "sub": "x",
                    "email": "a@example.com",
                    "email_verified": True,
                }
            ),
        ),
        patch.object(m, "member_state") as lookup,
    ):
        asyncio.run(run())


def test_admin_and_application_forms():
    client = TestClient(
        Starlette(
            routes=[
                Route(path, m.membership_page, methods=["GET", "POST"])
                for path in (m.ACCOUNT, m.ADMIN)
            ]
        ),
        base_url="https://testserver",
    )
    person = user()
    uid = "a" * 64
    with (
        patch("ads_mcp.connections.session", return_value=person),
        patch.object(m, "member_state", return_value="registered"),
        patch.object(m, "change_state") as change,
        patch.object(
            m, "config", return_value={"base_url": "https://testserver"}
        ),
        patch.object(m, "is_admin", return_value=False) as admin,
    ):
        assert client.get(m.ADMIN).status_code == 403
        form = {"decision": "active", "id": uid}
        origin = {"origin": "https://testserver"}
        assert (
            client.post(m.ADMIN, data=form, headers=origin).status_code == 403
        )
        assert (
            client.post(
                m.ACCOUNT,
                data={"request": "yes"},
                headers={"origin": "https://elsewhere.test"},
            ).status_code
            == 403
        )
        change.assert_not_called()
        assert (
            client.post(
                m.ACCOUNT,
                data={"request": "yes"},
                headers=origin,
                follow_redirects=False,
            ).status_code
            == 303
        )
        change.assert_called_once_with(
            person["owner"], "registered", "pending", person["owner"]
        )
        admin.return_value = True
        assert (
            client.post(
                m.ADMIN, data=form, headers=origin, follow_redirects=False
            ).status_code
            == 303
        )
        change.assert_called_with(uid, "pending", "active", person["owner"])


def test_ads_grant_requires_separate_consent_and_is_encrypted(monkeypatch):
    monkeypatch.setenv("GOOGLE_ADS_MCP_OAUTH_CLIENT_SECRET", "secret")
    monkeypatch.setenv("GOOGLE_ADS_MCP_OAUTH_CLIENT_ID", "client")
    with patch.object(google_grant, "grant_ref") as ref:
        with pytest.raises(ValueError):
            google_grant.save("id", {"scope": "openid", "refresh_token": "r"})
        google_grant.save(
            "id",
            {
                "access_token": "example-access",
                "refresh_token": "example-refresh",
                "scope": google_grant.ADS,
                "expires_in": 3600,
            },
        )
        record = ref.return_value.set.call_args.args[0]
        assert "example-" not in str(record)
        ref.return_value.get.return_value.to_dict.return_value = record
        assert google_grant.credentials("id").refresh_token == "example-refresh"


def test_portal_navigation_and_channel_setup_are_role_aware():
    from ads_mcp import admin_layout, admin_state
    from ads_mcp import connections as hub
    from ads_mcp.product_icons import PRODUCTS
    from ads_mcp.public_site import homepage

    client = TestClient(
        Starlette(
            routes=[
                Route("/", homepage),
                Route(m.ACCOUNT, m.membership_page),
                Route(m.ADMIN, m.membership_page),
                Route(m.ADMIN_HOME, m.admin_page),
                Route(m.MEMBERS, m.admin_page),
                Route("/logga-ut", hub.logout, methods=["POST"]),
            ]
        ),
        base_url="https://testserver",
    )
    with (
        patch.object(hub, "session", return_value=None) as session,
        patch.object(m, "member_state", return_value="pending") as state,
        patch.object(
            admin_state,
            "managed_members",
            return_value=([("a" * 64, "member@example.com", "active")], None),
        ) as members,
        patch.object(
            m, "application_list", return_value=[("pending@example.com", "b" * 64)]
        ),
        patch.object(hub, "config", return_value={"base_url": "https://testserver"}),
        patch.object(hub, "connection_store") as storage,
        patch.object(
            hub,
            "google_details",
            return_value=hub.ChannelDetails("Anslutet", "good", True),
        ),
        patch.object(hub.google_grant, "grant_ref") as grant_ref,
        patch.object(
            hub,
            "linkedin_details",
            return_value=hub.ChannelDetails("Ej anslutet", "neutral", False),
        ),
        patch.object(m, "is_admin", return_value=False) as admin,
        patch.object(hub, "is_admin", return_value=False) as nav_admin,
    ):
        landing = client.get("/")
        assert "Skapa konto" in landing.text and "Logga in" in landing.text
        assert landing.headers["cache-control"] == "no-store"
        assert "/produktmapp.js" not in landing.text
        product_overview = landing.text.split('id="produkter"', 1)[1].split(
            "</section>", 1
        )[0]
        assert product_overview.count("<article>") == len(PRODUCTS)
        assert all(
            f"{title}</h3>" in product_overview for title, _, _ in PRODUCTS.values()
        )
        assert "#produkter" in landing.text
        assert 'href="/privacy.html"' in landing.text
        assert 'href="/terms.html"' in landing.text
        from ads_mcp.public_site import ASSETS

        for html in (landing.text, ASSETS["/privacy.html"][0], ASSETS["/terms.html"][0]):
            assert 'href="mailto:info@viksannonsverktyg.se"' in html
            assert html.count("mailto:") == html.count("mailto:info@viksannonsverktyg.se")
        head = landing.text.split("<head>", 1)[1].split("</head>", 1)[0]
        assert (
            '<meta name="google-site-verification" '
            'content="Pueu-BxDE9Q8Ho1CLnDW4t1czkIy4kZTAXoCFedHwbg">'
        ) in head
        assert client.get(m.ADMIN_HOME).status_code == 401
        session.return_value = user()
        assert "Öppna min översikt" in client.get("/").text
        pending = client.get(m.ACCOUNT).text
        assert "väntar på granskning" in pending and "mcp-address" not in pending
        assert "data-product-folder" not in pending
        assert client.get(m.MEMBERS).status_code == 403
        members.assert_not_called()
        state.return_value = "active"
        grant_ref.return_value.get.return_value.exists = False
        active = client.get(m.ACCOUNT).text
        assert all(
            part in active
            for part in (
                "Google Ads",
                "LinkedIn Ads",
                "Kopiera adress",
                "https://testserver/mcp",
            )
        )
        assert "Kontrollerar…" in active
        assert all(
            part in active
            for part in (
                'href="/produktmapp.css"',
                'src="/produktmapp.js" defer',
                'data-product-folder role="region"',
                'class="product-folder__stage" hidden',
                'aria-controls="viks-product-folder-choices"',
                'id="google-konton"',
                'data-check="pending"',
                'id="meta-konton"',
                'src="/icons/meta-ads-manager.png"',
            )
        )
        assert 'href="/admin"' not in active
        admin.return_value = nav_admin.return_value = True
        assert (
            client.get(m.MEMBERS, follow_redirects=False).headers["location"] == m.ADMIN
        )
        listing = client.get(m.MEMBERS)
        assert "member@example.com" in listing.text
        assert "pending@example.com" in listing.text
        assert 'aria-current="page"' in listing.text
        assert "/admin/aktivitet" in listing.text
        with (
            patch("ads_mcp.activity.activity_summary", return_value=[
                {"calls": 42, "products": {"google_ads": 42}}
            ]),
            patch("ads_mcp.admin_state.recent_runs", return_value=[("id", {"status": "access"})]),
        ):
            admin_home = client.get(m.ADMIN_HOME).text
        assert "admin-shortcut" not in admin_home
        assert "Aktiva användare" in admin_home and "<strong>42</strong>" in admin_home
        assert "Anslutning eller behörighet" in admin_home and "Anrop per produkt" in admin_home
        assert all(f'href="{path}"' in admin_home for path in admin_layout.SECTIONS)

        client.cookies.set(hub.SESSION, "a" * 43)
        assert (
            client.post(
                "/logga-ut", headers={"origin": "https://elsewhere.test"}
            ).status_code
            == 403
        )
        storage.return_value.consume.assert_not_called()
        logout = client.post(
            "/logga-ut",
            headers={"origin": "https://testserver"},
            follow_redirects=False,
        )
        assert (
            logout.headers["location"] == "/"
            and "Max-Age=0" in logout.headers["set-cookie"]
        )
        storage.return_value.consume.assert_called_once_with("a" * 43, "dashboard")
