import copy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastmcp import Client
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from ads_mcp import snapchat_upload as upload, snapchat_upload_ui as ui
from ads_mcp.server import mcp
from ads_mcp.write_policy import WriteBlocked

OWNER = "member"
ACCOUNT = "3a2188f7-72a1-470c-a2c9-357ec68339aa"
MEDIA = "85198275-c233-4ca0-8291-b1e3d062324f"
VIDEO = bytes.fromhex("00000018667479706d703432000000006d70343269736f6d")


@pytest.fixture
def setup(monkeypatch):
    docs = {}

    class Store:
        def create(self, plan):
            docs[plan["id"]] = copy.deepcopy(plan)

        def get(self, pid):
            return copy.deepcopy(docs.get(pid))

        def transition(self, pid, before, after, *, owner, result=None):
            row = docs[pid]
            assert row["owner"] == owner and row["status"] == before
            row["status"] = after
            if result is not None:
                row["result"] = copy.deepcopy(result)
            return self.get(pid)

        def claim_part(self, pid, owner, index):
            assert docs[pid]["owner"] == owner
            progress = docs[pid]["progress"]
            large = progress["large"]
            if large["next_part"] != index or large["in_flight"]:
                raise WriteBlocked("Already claimed")
            large["in_flight"] = True
            return copy.deepcopy(progress)

        def record_progress(self, pid, owner, receipt):
            assert docs[pid]["owner"] == owner and docs[pid]["status"] == "executing"
            docs[pid]["progress"] = copy.deepcopy(receipt)

    settings = SimpleNamespace(approval_secret="u" * 40, base_url="https://viks.test")
    conn = SimpleNamespace(value="conn")
    monkeypatch.setattr(upload, "UploadStore", lambda _: Store())
    monkeypatch.setattr(upload.snapchat_workflow, "policy", lambda: settings)
    monkeypatch.setattr(upload.snapchat_workflow, "identity", lambda owner: ("token", conn.value))
    monkeypatch.setattr(upload.snapchat, "authorize", lambda _, aid: {"id": aid, "name": 'Viks <demo>'})
    monkeypatch.setattr(upload, "active_owner", lambda owner: owner == OWNER)
    create = Mock(return_value=MEDIA)
    send = Mock()
    state = Mock(return_value={"type": "VIDEO", "media_status": "PROCESSING", "ready": False})
    monkeypatch.setattr(upload.snapchat_media_api, "create", create)
    monkeypatch.setattr(upload.snapchat_media_api, "upload", send)
    monkeypatch.setattr(upload.snapchat_media_api, "status", state)
    return SimpleNamespace(settings=settings, docs=docs, conn=conn, create=create, send=send, state=state)


def test_card_requires_confirmation_and_valid_origin(setup):
    plan = upload.prepare(OWNER, ACCOUNT)
    pid = plan["plan_id"]
    token = upload.ticket(OWNER, pid)["upload_token"]
    app = Starlette(routes=[Route(upload.APP_PATH + "/{plan_id}", ui.app, methods=["POST"])])
    client = TestClient(app)
    path = upload.APP_PATH + "/" + pid
    origin = "https://" + ui.claude_domain(setup.settings.base_url)
    valid = {"Origin": origin, "Authorization": "Bearer " + token}

    def post(headers, confirm):
        return client.post(path, headers=headers, data={"confirm": confirm},
                           files={"images": ("test.mp4", VIDEO, "video/mp4")})

    assert post({"Origin": "https://other.example"}, "Godkänn").status_code == 403
    assert post({"Origin": origin}, "Godkänn").status_code == 409
    assert post(valid, "nej").status_code == 409
    assert not setup.create.called
    response = post(valid, "Godkänn")
    assert response.status_code == 200 and response.json()["status"] == "submitted"
    setup.create.assert_called_once_with("token", ACCOUNT, "test.mp4", "VIDEO")
    setup.send.assert_called_once_with("token", MEDIA, "test.mp4", VIDEO, "video/mp4")
    assert response.json()["uploaded"][0]["ready"] is False
    assert post(valid, "Godkänn").status_code == 409
    setup.state.return_value.update(ready=True, media_status="READY")
    assert upload.status(OWNER, pid)["status"] == "verified"
    with pytest.raises(WriteBlocked):
        upload.status("other", pid)


def test_upload_remembers_known_media_id_on_uncertain_send(setup):
    pid = upload.prepare(OWNER, ACCOUNT)["plan_id"]

    def fail(*args):
        assert setup.docs[pid]["progress"]["uploaded"][0]["media_id"] == MEDIA
        raise WriteBlocked("Unknown")

    setup.send.side_effect = fail
    result = upload.submit(setup.settings, OWNER, pid, [("test.mov", VIDEO)])
    assert result["status"] == "unknown"
    assert result["uploaded"][0]["media_id"] == MEDIA
    with pytest.raises(WriteBlocked):
        upload.submit(setup.settings, OWNER, pid, [("test.mov", VIDEO)])
    assert setup.send.call_count == 1


def test_reconnect_and_invalid_files_are_checked_before_writes(setup):
    pid = upload.prepare(OWNER, ACCOUNT)["plan_id"]
    with pytest.raises(WriteBlocked):
        upload.submit(setup.settings, OWNER, pid, [("test.mov", b"invalid")])
    setup.conn.value = "changed"
    with pytest.raises(WriteBlocked):
        upload.submit(setup.settings, OWNER, pid, [("test.mov", VIDEO)])
    assert not setup.create.called


@pytest.mark.anyio
async def test_upload_mcp_app_uses_snapchat_resource_and_token():
    async with Client(mcp) as client:
        tools = {item.name: item for item in await client.list_tools()}
        assert tools["snapchat_prepare_upload"].meta["ui"]["resourceUri"] == ui.URI
        assert tools["snapchat_upload_ticket"].meta["ui"]["visibility"] == ["app"]
        html = (await client.read_resource(ui.URI))[0].text
        assert "const snapchat = true;" in html
        assert "/snapchat/media/app-upload" in html
        assert "__VIKS_" not in html


def test_approved_large_video_sends_each_part_once(setup, monkeypatch):
    monkeypatch.setattr(upload, "PART_SIZE", 32)
    monkeypatch.setattr(upload, "MAX_VIDEO", 40)
    monkeypatch.setattr(upload, "MAX_LARGE_VIDEO", 256)
    begin = Mock(return_value={"upload_id": "snap-private"})
    send = Mock()
    finish = Mock()
    monkeypatch.setattr(upload.snapchat_media_api, "begin", begin)
    monkeypatch.setattr(upload.snapchat_media_api, "send_part", send)
    monkeypatch.setattr(upload.snapchat_media_api, "finish", finish)
    pid = upload.prepare(OWNER, ACCOUNT)["plan_id"]
    token = upload.ticket(OWNER, pid)["upload_token"]
    app = Starlette(routes=[Route(upload.APP_PATH + "/{plan_id}/video/{index:int}", ui.video_part, methods=["POST"])])
    client = TestClient(app)
    headers = {"Origin": "https://" + ui.claude_domain(setup.settings.base_url),
               "Authorization": "Bearer " + token}

    def post(index, data, name="Test.mp4", confirm="Godkänn", size="70"):
        return client.post(upload.APP_PATH + f"/{pid}/video/{index}", headers=headers,
                           data={"size": size, "confirm": confirm},
                           files={"file": (name, data, "video/mp4")})

    first = VIDEO.ljust(32, b"0")
    assert post(1, first, confirm="ej godkänt").status_code == 409
    assert post(1, first, size="257").status_code == 409
    assert not setup.create.called
    assert post(1, first).json()["parts_sent"] == 1
    assert "snap-private" not in repr(upload.status(OWNER, pid))
    assert post(1, first).status_code == 409
    assert post(3, b"c" * 6).status_code == 409
    assert post(2, b"b" * 32, name="different.mp4").status_code == 409
    assert post(2, b"b" * 31).status_code == 409
    assert post(2, b"b" * 32).json()["parts_sent"] == 2
    assert post(2, b"b" * 32).status_code == 409
    assert post(3, b"c" * 6).json()["status"] == "submitted"
    assert post(3, b"c" * 6).status_code == 409
    setup.create.assert_called_once()
    begin.assert_called_once_with("token", MEDIA, "Test.mp4", 70, 3)
    assert [call.args[3] for call in send.call_args_list] == [1, 2, 3]
    assert b"".join(call.args[-1] for call in send.call_args_list) == first + b"b" * 32 + b"c" * 6
    finish.assert_called_once()
    assert not setup.send.called


def test_large_video_stops_at_uncertain_part(setup, monkeypatch):
    monkeypatch.setattr(upload, "PART_SIZE", 32)
    monkeypatch.setattr(upload, "MAX_VIDEO", 40)
    monkeypatch.setattr(upload.snapchat_media_api, "begin", Mock(return_value={"upload_id": "secret"}))
    send = Mock(side_effect=[None, WriteBlocked("unknown")])
    finish = Mock()
    monkeypatch.setattr(upload.snapchat_media_api, "send_part", send)
    monkeypatch.setattr(upload.snapchat_media_api, "finish", finish)
    pid = upload.prepare(OWNER, ACCOUNT)["plan_id"]
    upload.submit_part(setup.settings, OWNER, pid, 1, "x.mov", 64, VIDEO.ljust(32, b"0"))
    result = upload.submit_part(setup.settings, OWNER, pid, 2, "x.mov", 64, b"a" * 32)
    assert result["status"] == "unknown"
    assert result["uploaded"][0]["media_id"] == MEDIA
    assert "secret" not in repr(result)
    with pytest.raises(WriteBlocked):
        upload.submit_part(setup.settings, OWNER, pid, 2, "x.mov", 64, b"a" * 32)
    assert send.call_count == 2 and not finish.called


def test_large_video_browser_requires_session_and_csrf(setup, monkeypatch):
    async def signed_in(_request):
        return {"owner": OWNER}, None

    monkeypatch.setattr(ui, "browser_user", signed_in)
    submit = Mock(return_value={"status": "executing", "parts_sent": 1})
    monkeypatch.setattr(ui.upload, "submit_part", submit)
    pid = upload.prepare(OWNER, ACCOUNT)["plan_id"]
    csrf = ui.csrf_token(setup.docs[pid], setup.settings.approval_secret)
    app = Starlette(routes=[Route(upload.PATH + "/{plan_id}/video/{index:int}", ui.video_part, methods=["POST"])])
    client = TestClient(app)
    path = upload.PATH + f"/{pid}/video/1"

    def post(proof):
        return client.post(path, headers={"Origin": setup.settings.base_url},
                           data={"confirm": "Godkänn", "size": "268435456", "csrf": proof},
                           files={"file": ("sample.mov", VIDEO, "video/quicktime")})

    assert post("bad").status_code == 409
    assert not submit.called
    assert post(csrf).status_code == 200
    submit.assert_called_once_with(setup.settings, OWNER, pid, 1, "sample.mov", 268435456, VIDEO)
