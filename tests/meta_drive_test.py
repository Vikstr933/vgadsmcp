from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import re
import time

import httpx
import pytest
from PIL import Image
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from ads_mcp import meta_drive, meta_image_page, meta_images
from ads_mcp.write_policy import WriteBlocked, WritePolicy

OWNER = "member-1"
ACCOUNT_ID = "4362"
ORIGIN = "https://viks.example"
IMAGE_HASH = "b" * 32
VIDEO_ID = "9201"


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
        current.update(status=target, result=deepcopy(result), updated_at=time.time())
        return self.get(plan_id)

    def record_progress(self, plan_id, owner, result):
        current = self.plans[plan_id]
        assert current["owner"] == owner and current["status"] == "executing"
        current["progress"] = deepcopy(result)
        current["updated_at"] = time.time()


class DriveResponse:
    status_code = 200

    def __init__(self, value):
        self.value = value

    def json(self):
        return self.value

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def iter_content(self, chunk_size):
        yield self.value


class DriveClient:
    def __init__(self):
        image = BytesIO()
        Image.new("RGB", (40, 50)).save(image, "JPEG")
        video = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 12
        self.content = {"a": image.getvalue(), "b": image.getvalue(), "v": video}
        self.metadata = {}
        for file_id, data in self.content.items():
            video_file = file_id == "v"
            self.metadata[file_id] = {
                "id": file_id,
                "name": f"{file_id}.mp4" if video_file else f"<{file_id}>.jpg",
                "mimeType": "video/mp4" if video_file else "image/jpeg",
                "parents": ["child"],
                "trashed": False,
                "size": str(len(data)),
                "version": "8",
                "headRevisionId": "p83",
                "sha256Checksum": sha256(data).hexdigest(),
                "capabilities": {"canDownload": True},
            }
        self.downloads = []

    def get(self, url, *, params, **kwargs):
        assert url.startswith(meta_drive.drive.DRIVE + "/")
        assert params["supportsAllDrives"] == "true"
        assert not kwargs["allow_redirects"]
        file_id = url.split("/")[-1]
        if params.get("alt") == "media":
            assert kwargs["stream"]
            self.downloads.append(file_id)
            return DriveResponse(self.content[file_id])
        assert params["fields"] == meta_drive.META_MEDIA_FIELDS
        return DriveResponse(self.metadata[file_id])


@pytest.fixture
def flow(monkeypatch):
    settings = WritePolicy(
        "approval_required", {}, ORIGIN, "x" * 32, "test", "(default)"
    )
    store = Store()
    drive = DriveClient()
    current_person = {"owner": OWNER, "email": "member@example.test"}
    meta = {"processing": "processing", "rejection": "", "image_visible": True}
    requests = []

    def request(method, url, **kwargs):
        requests.append((method, url, kwargs))
        if url.endswith("/advideos"):
            assert (
                url
                == f"https://graph-video.facebook.com/v26.0/act_{ACCOUNT_ID}/advideos"
            )
            phase = kwargs["data"]["upload_phase"]
            if phase == "start":
                return httpx.Response(
                    200,
                    json={
                        "start_offset": "0",
                        "end_offset": str(len(drive.content["v"])),
                        "video_id": VIDEO_ID,
                        "upload_session_id": "9922",
                    },
                )
            if phase == "transfer":
                assert kwargs["files"]["video_file_chunk"][1] == drive.content["v"]
                return httpx.Response(
                    200,
                    json={
                        "start_offset": str(len(drive.content["v"])),
                        "end_offset": str(len(drive.content["v"])),
                    },
                )
            if phase == "finish":
                if meta["rejection"] == "video":
                    return httpx.Response(400, json={"error": {"code": 100}})
                return httpx.Response(200, json={"success": True})
            pytest.fail(f"Unknown upload phase {phase}")
        if url.endswith(f"/{VIDEO_ID}"):
            assert method == "GET"
            return httpx.Response(
                200,
                json={"id": VIDEO_ID, "status": {"video_status": meta["processing"]}},
            )
        if url.endswith("/adimages"):
            if method == "POST":
                filename, data, mime = kwargs["files"]["filename"]
                assert mime == "image/jpeg" and data == drive.content["a"]
                if meta["rejection"] in ("last", "transient") and filename == "<b>.jpg":
                    if meta["rejection"] == "transient":
                        raise httpx.ReadTimeout("unknown send outcome")
                    return httpx.Response(400, json={"error": {"code": 100}})
                return httpx.Response(
                    200, json={"images": {filename: {"hash": IMAGE_HASH}}}
                )
            rows = (
                [{"hash": IMAGE_HASH, "status": "ACTIVE"}]
                if meta["image_visible"]
                else []
            )
            return httpx.Response(200, json={"data": rows})
        assert url.endswith(f"/act_{ACCOUNT_ID}") and method == "GET"
        return httpx.Response(
            200,
            json={
                "id": f"act_{ACCOUNT_ID}",
                "account_id": ACCOUNT_ID,
                "name": "<Test>",
                "currency": "SEK",
                "timezone_name": "Europe/Stockholm",
                "user_tasks": ["ADVERTISE"],
            },
        )

    @contextmanager
    def google_session(owner, scope):
        assert owner == OWNER and scope == meta_drive.google_grant.DRIVE_READ
        yield drive

    def selected_folder(client, owner, root, children):
        assert (client, owner, root, children) == (drive, OWNER, "root", ["child"])
        return {
            "id": "child",
            "name": "<Kundens mapp>",
            "mimeType": meta_drive.drive.FOLDER,
        }

    async def browser_user(_):
        return current_person, None

    monkeypatch.setattr(meta_drive, "policy", lambda: settings)
    monkeypatch.setattr(meta_drive, "DriveStore", lambda _: store)
    monkeypatch.setattr(meta_drive.drive, "google_session", google_session)
    monkeypatch.setattr(meta_drive.drive, "selected_folder", selected_folder)
    monkeypatch.setattr(meta_image_page, "browser_user", browser_user)
    monkeypatch.setattr(meta_images.httpx, "request", request)
    monkeypatch.setattr(
        meta_images,
        "personal_connection",
        lambda owner, account_id: meta_images.Connection(
            account_id, "secure", "personal:123"
        ),
    )
    app = Starlette(
        routes=[
            Route(
                meta_drive.PATH + "/{plan_id}",
                meta_image_page.drive_upload_page,
                methods=["GET", "POST"],
            ),
        ]
    )
    return TestClient(app, base_url=ORIGIN), drive, meta, current_person, requests


def preview(*file_ids):
    return meta_drive.preview(OWNER, ACCOUNT_ID, "root", ["child"], list(file_ids))


def approve(client, plan):
    csrf = re.search(
        r'name="csrf" value="([a-f0-9]+)"', client.get(plan["approval_url"]).text
    )[1]
    result = client.post(
        plan["approval_url"],
        data={"csrf": csrf, "confirm": "Godkänn"},
        headers={"origin": ORIGIN},
    )
    return result


def test_browser_owner_and_form_approve_exact_images_once(flow):
    client, drive, _, person, requests = flow
    plan = preview("a", "b")
    review = client.get(plan["approval_url"])
    assert "Kundens mapp" in review.text and "&lt;a&gt;.jpg" in review.text
    assert "drive.google.com/file/d/a/view" in review.text
    assert plan["status"] == "pending_approval" and not drive.downloads
    assert all(method == "GET" for method, *_ in requests)
    person["owner"] = "different-member"
    assert client.get(plan["approval_url"]).status_code == 409
    person["owner"] = OWNER
    assert (
        client.post(
            plan["approval_url"],
            data={"csrf": "forged", "confirm": "Godkänn"},
            headers={"origin": ORIGIN},
        ).status_code
        == 403
    )
    assert not drive.downloads
    assert approve(client, plan).is_success
    result = meta_drive.status(OWNER, plan["plan_id"])
    assert result["status"] == "verified"
    assert [item["image_hash"] for item in result["uploaded"]] == [
        IMAGE_HASH,
        IMAGE_HASH,
    ]
    assert drive.downloads == ["a", "b"]
    assert client.get(plan["approval_url"]).is_success
    assert sum(method == "POST" for method, *_ in requests) == 2


@pytest.mark.parametrize("change", ["version", "content", "lineage"])
def test_changed_drive_files_block_whole_batch(flow, change):
    client, drive, _, _, requests = flow
    plan = preview("a", "b")
    if change == "version":
        drive.metadata["b"]["version"] = "9"
    if change == "content":
        drive.content["b"] += b"!"
    if change == "lineage":
        drive.metadata["b"]["parents"] = ["other"]
    assert approve(client, plan).status_code == 409
    assert all(method == "GET" for method, *_ in requests)
    assert meta_drive.status(OWNER, plan["plan_id"])["status"] == "pending_approval"


@pytest.mark.parametrize(
    ("rejection", "expected"), [("last", "partial"), ("transient", "unknown")]
)
def test_partial_or_uncertain_media_does_not_repeat(flow, rejection, expected):
    client, _, meta, _, requests = flow
    plan = preview("a", "b")
    meta["rejection"] = rejection
    assert approve(client, plan).is_success
    status = meta_drive.status(OWNER, plan["plan_id"])
    assert status["status"] == expected
    assert [item["filename"] for item in status["uploaded"]] == ["<a>.jpg"]
    assert client.post(
        plan["approval_url"], data={"confirm": "Godkänn"}, headers={"origin": ORIGIN}
    ).is_success
    assert sum(method == "POST" for method, *_ in requests) == 2


def test_image_receipt_waits_on_exact_account_readback(flow):
    client, _, meta, _, _ = flow
    plan = preview("a")
    meta["image_visible"] = False
    assert approve(client, plan).is_success
    status = meta_drive.status(OWNER, plan["plan_id"])
    assert status["status"] == "unknown"
    assert status["uploaded"] == []
    assert status["current_file"]["provisional_image_hash"] == IMAGE_HASH


def test_meta_video_receipt_and_readiness_stay_account_and_owner_bound(flow):
    client, drive, meta, _, requests = flow
    plan = preview("v")
    assert approve(client, plan).is_success
    assert drive.downloads == ["v"]
    assert [
        request["data"]["upload_phase"]
        for method, _, request in requests
        if method == "POST"
    ] == ["start", "transfer", "finish"]
    result = meta_drive.status(OWNER, plan["plan_id"])
    assert result["status"] == "submitted"
    conn = meta_images.personal_connection(OWNER, ACCOUNT_ID)
    assert result["uploaded"][0]["processing"] == "processing"
    with pytest.raises(WriteBlocked, match="inte klar"):
        meta_drive.require_uploaded_video(OWNER, conn, plan["plan_id"], VIDEO_ID)
    with pytest.raises(WriteBlocked, match="annat Meta-konto"):
        meta_drive.require_uploaded_video(
            OWNER,
            meta_images.personal_connection(OWNER, "222"),
            plan["plan_id"],
            VIDEO_ID,
        )
    with pytest.raises(WriteBlocked, match="din användare"):
        meta_drive.require_uploaded_video("other", conn, plan["plan_id"], VIDEO_ID)
    meta["processing"] = "ready"
    assert meta_drive.require_uploaded_video(
        OWNER, conn, plan["plan_id"], VIDEO_ID
    ) == {"filename": "v.mp4", "video_id": VIDEO_ID, "processing": "ready"}


def test_video_rejected_after_start_is_uncertain(flow):
    client, _, meta, _, _ = flow
    plan = preview("v")
    meta["rejection"] = "video"
    assert approve(client, plan).is_success
    result = meta_drive.status(OWNER, plan["plan_id"])
    assert result["status"] == "unknown"
    assert result["current_file"]["provisional_video_id"] == VIDEO_ID
    assert not result["uploaded"]


def video_row(name, mime, size, data=b""):
    return {
        "id": "v",
        "name": name,
        "mimeType": mime,
        "parents": ["child"],
        "trashed": False,
        "size": str(size),
        "version": "8",
        "headRevisionId": "p83",
        "sha256Checksum": sha256(data).hexdigest(),
        "capabilities": {"canDownload": True},
    }


class OneFile:
    def __init__(self, row, content=b""):
        self.row, self.content = row, content

    def get(self, url, *, params, **kwargs):
        if params.get("alt") == "media":
            return DriveResponse(self.content)
        return DriveResponse(self.row)


@pytest.mark.parametrize(
    ("name", "mime"),
    [("REEL Loehne.mp4", "video/mp4"), ("Küche 6 Leicht.mov", "video/quicktime")],
)
def test_videos_up_to_256_mib_are_accepted(name, mime):
    size = 163 * meta_drive.MIB
    item = meta_drive.file_manifest(
        OneFile(video_row(name, mime, size)), "child", "v"
    )
    assert item["mime"] == mime and item["size_bytes"] == size


def test_videos_over_256_mib_are_refused():
    row = video_row("big.mp4", "video/mp4", meta_drive.MAX_VIDEO_BYTES + 1)
    with pytest.raises(WriteBlocked, match="256 MiB"):
        meta_drive.file_manifest(OneFile(row), "child", "v")


def test_mov_extension_must_match_quicktime():
    row = video_row("clip.mp4", "video/quicktime", 100)
    with pytest.raises(WriteBlocked, match="MOV"):
        meta_drive.file_manifest(OneFile(row), "child", "v")


@pytest.mark.parametrize(
    "content",
    [
        b"\x00\x00\x00\x14ftypqt  " + b"\x00" * 12,
        b"\x00\x00\x00\x08wide" + b"\x00" * 12,
        b"\x00\x00\x00\x10moov" + b"\x00" * 12,
    ],
)
def test_quicktime_download_accepts_mov_headers(content):
    item = meta_drive.file_manifest(
        OneFile(video_row("a.mov", "video/quicktime", len(content), content)),
        "child",
        "v",
    )
    from contextlib import ExitStack

    with ExitStack() as stack:
        data, image = meta_drive.download(OneFile({}, content), item, stack)
        assert image is None and data.read() == content


def test_mp4_still_requires_ftyp():
    content = b"\x00\x00\x00\x08wide" + b"\x00" * 12
    item = meta_drive.file_manifest(
        OneFile(video_row("a.mp4", "video/mp4", len(content), content)), "child", "v"
    )
    from contextlib import ExitStack

    with ExitStack() as stack, pytest.raises(WriteBlocked, match="MP4"):
        meta_drive.download(OneFile({}, content), item, stack)
