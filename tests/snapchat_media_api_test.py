"""Exercise Snap's exact JSON envelopes, multipart paths and rejection handling."""

import io
import json
from email.parser import BytesParser

import pytest

from ads_mcp import snapchat_media_api as api
from ads_mcp.write_policy import WriteBlocked

ACCOUNT = "10000000-0000-0000-0000-000000000001"
MEDIA = "20000000-0000-0000-0000-000000000002"
UPLOAD = "30000000-0000-0000-0000-000000000003"
ROOT = f"/v1/media/{MEDIA}"
MULTI = ROOT + "/multipart-upload-v2?action="
INIT = {
    "upload_id": UPLOAD,
    "add_path": "/us" + MULTI + "ADD",
    "finalize_path": MULTI + "FINALIZE",
}
RESULT = {"result": {"id": MEDIA}}


def entity(**fields):
    row = {
        "id": MEDIA,
        "ad_account_id": ACCOUNT,
        "type": "VIDEO",
        "media_status": "READY",
        "download_link": "private",
        **fields,
    }
    return {"media": [{"sub_request_status": "success", "media": row}]}


@pytest.fixture
def network(monkeypatch):
    calls, replies = [], []

    class Client:
        def __init__(self, host, timeout):
            assert host == "adsapi.snapchat.com" and timeout > 0

        def request(self, method, path, body, headers):
            assert headers["Authorization"] == "Bearer token"
            obj = None
            if body is not None:
                typ = headers["Content-Type"]
                if typ == "application/json":
                    obj = json.loads(body)
                else:
                    parts = BytesParser().parsebytes(
                        f"Content-Type: {typ}\r\n\r\n".encode() + body
                    )
                    obj = {
                        part.get_param(
                            "name", header="Content-Disposition"
                        ): part.get_payload(decode=True)
                        for part in parts.get_payload()
                    }
            calls.append((method, path, obj))

        def getresponse(self):
            self.payload = replies.pop(0)
            if isinstance(self.payload, Exception):
                raise self.payload
            self.status = self.payload.pop("http", 200)
            return self

        def read(self, size):
            return json.dumps({"request_status": "success", **self.payload}).encode()[
                :size
            ]

        def close(self):
            pass

    monkeypatch.setattr(api.http.client, "HTTPSConnection", Client)
    return calls, replies


def test_create_and_independent_status(network):
    calls, replies = network
    replies.extend(
        [
            entity(media_status="PENDING_UPLOAD"),
            entity(media_status="PENDING_UPLOAD"),
            entity(media_usages=["TOP_SNAP"]),
        ]
    )
    assert api.create("token", ACCOUNT, "intro.mov", "VIDEO") == MEDIA
    assert not api.status("token", ACCOUNT, MEDIA)["ready"]
    ready = api.status("token", ACCOUNT, MEDIA)
    assert ready == {
        "id": MEDIA,
        "ad_account_id": ACCOUNT,
        "type": "VIDEO",
        "media_status": "READY",
        "ready": True,
        "media_usages": ["TOP_SNAP"],
    }
    assert calls == [
        (
            "POST",
            f"/v1/adaccounts/{ACCOUNT}/media",
            {
                "media": [
                    {"name": "intro.mov", "ad_account_id": ACCOUNT, "type": "VIDEO"}
                ]
            },
        ),
        ("GET", ROOT, None),
        ("GET", ROOT, None),
    ]


@pytest.mark.parametrize(
    "reply",
    [
        entity(ad_account_id=UPLOAD),
        entity(id=UPLOAD),
        entity(media_usages=["https://secret"]),
        {"media": []},
        {"request_status": "ERROR"},
    ],
)
def test_bad_status(network, reply):
    calls, replies = network
    replies.append(reply)
    with pytest.raises(WriteBlocked):
        api.status("token", ACCOUNT, MEDIA)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "name,mime",
    [
        ("foto.JPG", "image/jpeg"),
        ("bild.png", "image/png"),
        ("film.mp4", "video/mp4"),
        ("film.mov", "video/quicktime"),
    ],
)
def test_small_file(network, name, mime):
    calls, replies = network
    replies.append(RESULT.copy())
    api.upload("token", MEDIA, name, b"\x00abc", mime)
    assert calls == [("POST", ROOT + "/upload", {"file": b"\x00abc"})]


def test_chunks_are_one_based(network, monkeypatch):
    monkeypatch.setattr(api, "CHUNK_SIZE", 3)
    calls, replies = network
    replies.extend([INIT.copy(), {}, {}, {}, RESULT.copy()])
    api.upload("token", MEDIA, "film.mp4", io.BytesIO(b"abcdefgh"), "video/mp4")
    assert calls == [
        (
            "POST",
            MULTI + "INIT",
            {"file_size": b"8", "number_of_parts": b"3", "file_name": b"film.mp4"},
        ),
        *(
            (
                "POST",
                INIT["add_path"],
                {
                    "file": data,
                    "part_number": str(index).encode(),
                    "upload_id": UPLOAD.encode(),
                },
            )
            for index, data in enumerate((b"abc", b"def", b"gh"), 1)
        ),
        ("POST", INIT["finalize_path"], {"upload_id": UPLOAD.encode()}),
    ]


@pytest.mark.parametrize(
    "bad",
    [
        {"add_path": "https://evil.invalid" + MULTI + "ADD"},
        {"add_path": MULTI.replace(MEDIA, ACCOUNT) + "ADD"},
        {"finalize_path": MULTI + "FINALIZE&more=1"},
        {"upload_id": "x\r\n"},
    ],
)
def test_check_both_paths_before_sending_bytes(network, monkeypatch, bad):
    monkeypatch.setattr(api, "CHUNK_SIZE", 2)
    calls, replies = network
    replies.append({**INIT, **bad})
    with pytest.raises(WriteBlocked):
        api.upload("token", MEDIA, "film.mov", b"abc", "video/quicktime")
    assert len(calls) == 1 and "file" not in calls[0][2]


@pytest.mark.parametrize(
    "failure",
    [
        TimeoutError("secret"),
        {"http": 307},
        {"result": {"id": ACCOUNT}},
        {"request_status": "ERROR", "message": "secret"},
    ],
)
def test_no_retry_or_error_body_disclosure(network, failure):
    calls, replies = network
    replies.append(failure)
    with pytest.raises(WriteBlocked) as exc:
        api.upload("token", MEDIA, "film.mp4", b"abc", "video/mp4")
    assert len(calls) == 1 and "secret" not in str(exc.value)


def test_invalid_input_never_sent(network):
    calls, _ = network
    with pytest.raises(WriteBlocked):
        api.create("token", ACCOUNT + "/x", "name", "VIDEO")
    with pytest.raises(WriteBlocked):
        api.upload("token", MEDIA, "x\r\n.png", b"abc", "image/png")
    assert calls == []
