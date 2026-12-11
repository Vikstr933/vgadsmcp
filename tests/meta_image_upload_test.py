from copy import deepcopy
from io import BytesIO
import re

import httpx
import pytest
from PIL import Image
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from ads_mcp import meta_images as uploads
from ads_mcp import meta_image_page as browser
from ads_mcp import membership
from ads_mcp.write_policy import WriteBlocked, WritePolicy

ACCOUNT = "23456"
USER = {"owner": "member-1", "email": "member@example.com", "email_verified": True}
ORIGIN = "https://viks.example"


class Store:
    def __init__(self):
        self.plans = {}

    def create(self, plan):
        self.plans[plan["id"]] = deepcopy(plan)

    def get(self, plan_id):
        return deepcopy(self.plans.get(plan_id))

    def transition(self, plan_id, expected, target, *, owner, result=None):
        current = self.plans[plan_id]
        assert current["owner"] == owner and current["status"] == expected
        current.update(status=target, result=deepcopy(result))
        return self.get(plan_id)

    def record_progress(self, plan_id, owner, result):
        assert self.plans[plan_id]["owner"] == owner
        self.plans[plan_id]["progress"] = deepcopy(result)


def files(count=8):
    data = BytesIO()
    Image.new("RGB", (40, 50)).save(data, "JPEG")
    return [
        ("images", (f"ad-{i}.jpg", data.getvalue(), "image/jpeg")) for i in range(count)
    ]


@pytest.fixture
def flow(monkeypatch):
    monkeypatch.setenv("META_IMAGE_UPLOAD_OWNER_EMAIL", USER["email"])
    monkeypatch.setenv("META_IMAGE_UPLOAD_ACCOUNT_ID", ACCOUNT)
    monkeypatch.setenv("META_IMAGE_UPLOAD_ACCESS_TOKEN", "test-token")
    settings = WritePolicy(
        "approval_required", {}, ORIGIN, "x" * 32, "test", "(default)"
    )
    monkeypatch.setattr(uploads, "policy", lambda: settings)
    store = Store()
    monkeypatch.setattr(uploads, "ImageStore", lambda _: store)
    calls = []

    def request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        if method == "GET":
            return httpx.Response(
                200,
                json={
                    "id": f"act_{ACCOUNT}",
                    "account_id": ACCOUNT,
                    "name": "<Folkness>",
                },
            )
        filename, _, _ = kwargs["files"]["filename"]
        return httpx.Response(200, json={"images": {filename: {"hash": "c" * 32}}})

    monkeypatch.setattr(uploads.httpx, "request", request)

    async def current_user(request):
        return USER, None

    monkeypatch.setattr(browser, "browser_user", current_user)
    monkeypatch.setattr(
        membership, "active_owner", lambda owner: owner == USER["owner"]
    )
    app = Starlette(
        routes=[
            Route(
                uploads.PATH + "/{plan_id}",
                browser.upload_page,
                methods=["GET", "POST"],
            ),
            Route(
                uploads.APP_PATH + "/{plan_id}",
                browser.app_upload,
                methods=["OPTIONS", "POST"],
            ),
        ]
    )
    return TestClient(app, base_url=ORIGIN), store, calls


def test_eight_images_upload_only_after_approval_to_exact_account(flow):
    client, _, calls = flow
    plan = uploads.new_plan(USER, ACCOUNT)
    link = plan["approval_url"]
    page = client.get(link)
    assert "&lt;Folkness&gt;" in page.text
    assert "multiple required" in page.text
    csrf = re.search(r'name="csrf" value="([a-f0-9]+)"', page.text)[1]
    form = {"csrf": csrf, "confirm": "Godkänn"}
    assert (
        client.post(
            link, files=files(), data=form, headers={"origin": "https://other.example"}
        ).status_code
        == 409
    )
    assert (
        client.post(
            link,
            files=files(),
            data={**form, "confirm": " "},
            headers={"origin": ORIGIN},
        ).status_code
        == 409
    )
    assert [call[0] for call in calls] == ["GET"]
    submitted = client.post(link, files=files(), data=form, headers={"origin": ORIGIN})
    assert "8 bilder bekräftade" in submitted.text
    assert "test-token" not in submitted.text
    result = uploads.status(USER["owner"], plan["plan_id"])
    assert result["status"] == "verified"
    assert result["uploaded"][0] == {
        "filename": "ad-0.jpg",
        "mime": "image/jpeg",
        "width": 40,
        "height": 50,
        "image_hash": "c" * 32,
    }
    assert len(result["uploaded"]) == 8
    assert all(
        call[1].endswith(f"/act_{ACCOUNT}/adimages")
        for call in calls
        if call[0] == "POST"
    )
    assert not any(call[2]["follow_redirects"] for call in calls)
    client.post(link, files=files(), data=form, headers={"origin": ORIGIN})
    assert sum(call[0] == "POST" for call in calls) == 8


def test_upload_plan_and_receipts_are_bound_to_viks_member_and_account(flow):
    _, _, calls = flow
    with pytest.raises(WriteBlocked, match="inte aktiverat"):
        uploads.new_plan(USER, "999")
    with pytest.raises(WriteBlocked, match="inte tillgång"):
        uploads.new_plan({**USER, "email": "other@example.com"}, ACCOUNT)
    assert not calls
    plan = uploads.new_plan(USER, ACCOUNT)
    with pytest.raises(WriteBlocked, match="din användare"):
        uploads.status("different-owner", plan["plan_id"])


def test_uncertain_upload_keeps_confirmed_images_and_stops_batch(monkeypatch, flow):
    _, store, _ = flow
    plan = uploads.new_plan(USER, ACCOUNT)
    sent = []

    def send(conn, filename, data, mime):
        sent.append(filename)
        if len(sent) == 2:
            raise WriteBlocked("No receipt")
        return "c" * 32

    monkeypatch.setattr(uploads, "send_image", send)
    batch = [(name, data) for _, (name, data, _) in files(3)]
    result = uploads.submit(uploads.policy(), USER, plan["plan_id"], batch)
    assert result["status"] == "unknown"
    assert result["current_file"] == "ad-1.jpg"
    assert [image["filename"] for image in result["uploaded"]] == ["ad-0.jpg"]
    with pytest.raises(WriteBlocked, match="redan behandlats"):
        uploads.submit(uploads.policy(), USER, plan["plan_id"], batch)
    assert sent == ["ad-0.jpg", "ad-1.jpg"]
    assert store.get(plan["plan_id"])["status"] == "unknown"


def test_all_files_are_validated_before_the_first_upload(flow):
    _, _, calls = flow
    plan = uploads.new_plan(USER, ACCOUNT)
    [(_, (name, data, _))] = files(1)
    with pytest.raises(WriteBlocked, match="giltig stillbild"):
        uploads.submit(
            uploads.policy(),
            USER,
            plan["plan_id"],
            [(name, data), ("disguised.jpg", b"not an image")],
        )
    assert [call[0] for call in calls] == ["GET"]
    assert (
        uploads.status(USER["owner"], plan["plan_id"])["status"] == "pending_approval"
    )


def test_claude_app_upload_requires_exact_origin_ticket_and_explicit_confirmation(flow):
    client, _, calls = flow
    plan = uploads.new_plan(USER, ACCOUNT)
    other_plan = uploads.new_plan(USER, ACCOUNT)
    assert "upload_token" not in plan
    link = uploads.APP_PATH + "/" + plan["plan_id"]
    origin = f"https://{uploads.claude_domain(ORIGIN)}"
    preflight = client.options(link, headers={"origin": origin})
    assert preflight.status_code == 204
    assert preflight.headers["access-control-allow-origin"] == origin
    assert "access-control-allow-credentials" not in preflight.headers

    with pytest.raises(WriteBlocked, match="din användare"):
        uploads.app_ticket({**USER, "owner": "other"}, plan["plan_id"])
    ticket = uploads.app_ticket(USER, plan["plan_id"])["upload_token"]
    headers = {"origin": origin, "authorization": f"Bearer {ticket}"}
    assert (
        client.post(
            link,
            files=files(),
            data={"confirm": "Godkänn"},
            headers={**headers, "origin": "https://evil.example"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            link, files=files(), data={"confirm": "Godkänn"}, headers={"origin": origin}
        ).status_code
        == 409
    )
    assert (
        client.post(
            uploads.APP_PATH + "/" + other_plan["plan_id"],
            files=files(),
            data={"confirm": "Godkänn"},
            headers=headers,
        ).status_code
        == 409
    )
    assert (
        client.post(
            link, files=files(), data={"confirm": "nej"}, headers=headers
        ).status_code
        == 409
    )
    assert all(call[0] == "GET" for call in calls)

    result = client.post(
        link, files=files(), data={"confirm": "Godkänn"}, headers=headers
    )
    assert result.status_code == 200 and result.json()["status"] == "verified"
    assert len(result.json()["uploaded"]) == 8
    assert (
        client.post(
            link, files=files(), data={"confirm": "Godkänn"}, headers=headers
        ).status_code
        == 409
    )
    assert sum(call[0] == "POST" for call in calls) == 8


def test_personal_card_uses_only_the_owners_meta_grant(monkeypatch, flow):
    client, _, calls = flow
    grants = {
        USER["owner"]: {"connection_id": "original", "access_token": "personal-token"}
    }
    monkeypatch.setattr(uploads.meta_auth, "grant", grants.get)
    monkeypatch.setenv("META_MCP_APP_SECRET", "meta-app-secret")

    plan = uploads.new_plan(USER, ACCOUNT)
    ticket = uploads.app_ticket(USER, plan["plan_id"])["upload_token"]
    headers = {
        "origin": f"https://{uploads.claude_domain(ORIGIN)}",
        "authorization": f"Bearer {ticket}",
    }
    url = uploads.APP_PATH + "/" + plan["plan_id"]
    grants[USER["owner"]]["connection_id"] = "replacement"
    denied = client.post(
        url, files=files(1), data={"confirm": "Godkänn"}, headers=headers
    )
    assert denied.status_code == 409 and all(call[0] == "GET" for call in calls)

    new_plan = uploads.new_plan(USER, ACCOUNT)
    ticket = uploads.app_ticket(USER, new_plan["plan_id"])["upload_token"]
    sent = client.post(
        uploads.APP_PATH + "/" + new_plan["plan_id"],
        files=files(1),
        data={"confirm": "Godkänn"},
        headers={**headers, "authorization": f"Bearer {ticket}"},
    )
    assert sent.status_code == 200 and sent.json()["status"] == "verified"
    assert calls[-1][2]["headers"]["Authorization"] == "Bearer personal-token"
    assert calls[-1][2]["params"]["appsecret_proof"] == uploads.meta_auth.proof(
        "personal-token", "meta-app-secret"
    )


def test_account_list_uses_personal_meta_session_and_opaque_cursor(monkeypatch):
    conn = uploads.Connection("", "member-token", "personal:test")
    calls = []

    def graph(*args, **kwargs):
        calls.append((args, kwargs))
        return {
            "data": [{"id": "act_23456", "account_id": "23456", "name": "Folkness"}],
            "paging": {"next": "https://ignore.example", "cursors": {"after": "next"}},
        }

    monkeypatch.setattr(uploads, "graph", graph)
    assert uploads.accounts(conn, "prior") == {
        "accounts": [{"id": "23456", "name": "Folkness"}],
        "next_cursor": "next",
    }
    assert calls[0][0] == (conn, "GET", "/adaccounts")
    assert calls[0][1]["params"]["after"] == "prior"
