"""Single-attempt Snap Ads Media transport. Caller owns approval and recovery.

https://developers.snap.com/marketing-api/Ads-API/media
"""

import http.client
import io
import json
import re
import secrets

from ads_mcp import snapchat as snap
from ads_mcp.write_policy import WriteBlocked

CHUNK_SIZE = 32 * 1024 * 1024
MAX_PARTS = 32
MAX_IMAGE = 5 * 1024 * 1024
MAX_RESPONSE = 1_000_000
EXTENSIONS = {
    "image/jpeg": {"jpg", "jpeg"},
    "image/png": {"png"},
    "video/mp4": {"mp4"},
    "video/quicktime": {"mov"},
}
INVALID = "Snapchat lämnade ett oväntat mediasvar. Kontrollera status före nytt försök."


def _request(token, path, body=None, content_type=None):
    """No redirects, retries, provider URLs or raw error bodies."""
    headers = {"Authorization": "Bearer " + token}
    if content_type:
        headers["Content-Type"] = content_type
    client = http.client.HTTPSConnection(snap.HOST, timeout=60)
    try:
        client.request(
            "GET" if body is None else "POST", path, body=body, headers=headers
        )
        response = client.getresponse()
        if response.status not in (200, 201):
            raise WriteBlocked(
                f"Snapchats mediaanrop gav HTTP {response.status}. Kontrollera status före nytt försök."
            )
        raw = response.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            raise WriteBlocked(INVALID)
        data = json.loads(raw)
    except (OSError, ValueError, RecursionError, http.client.HTTPException):
        raise WriteBlocked(INVALID) from None
    finally:
        client.close()
    if (
        not isinstance(data, dict)
        or str(data.get("request_status")).upper() != "SUCCESS"
    ):
        raise WriteBlocked(INVALID)
    return data


def _entity(data, account_id):
    items = data.get("media")
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        raise WriteBlocked(INVALID)
    item = items[0]
    row = item.get("media")
    if (
        str(item.get("sub_request_status")).upper() != "SUCCESS"
        or not isinstance(row, dict)
        or row.get("ad_account_id") != account_id
        or row.get("type") not in ("IMAGE", "VIDEO")
    ):
        raise WriteBlocked(INVALID)
    snap.checked_id(row.get("id"))
    return row


def create(token, account_id, name, media_type):
    """Persist the returned ID before calling upload, even for small files."""
    snap.checked_id(account_id)
    if (
        media_type not in ("IMAGE", "VIDEO")
        or not isinstance(name, str)
        or not name.strip()
    ):
        raise WriteBlocked("Ange ett namn och en giltig mediatyp.")
    entity = {"ad_account_id": account_id, "name": name, "type": media_type}
    data = _request(
        token,
        f"/v1/adaccounts/{account_id}/media",
        json.dumps({"media": [entity]}).encode(),
        "application/json",
    )
    row = _entity(data, account_id)
    if row["type"] != media_type or row.get("media_status") != "PENDING_UPLOAD":
        raise WriteBlocked(INVALID)
    return row["id"]


def status(token, account_id, media_id):
    """Verify ownership independently. Never expose download links."""
    snap.checked_id(account_id)
    row = _entity(_request(token, f"/v1/media/{snap.checked_id(media_id)}"), account_id)
    state = row.get("media_status")
    usages = row.get("media_usages")
    if (
        row["id"] != media_id
        or not isinstance(state, str)
        or not re.fullmatch("[A-Z_]{1,48}", state)
    ):
        raise WriteBlocked(INVALID)
    if usages is not None and (
        not isinstance(usages, list)
        or len(usages) > 100
        or any(
            not isinstance(value, str) or not re.fullmatch("[A-Z0-9_]{1,64}", value)
            for value in usages
        )
    ):
        raise WriteBlocked(INVALID)
    return {
        "id": media_id,
        "ad_account_id": account_id,
        "type": row["type"],
        "media_status": state,
        "ready": state == "READY",
        "media_usages": usages,
    }


def _form(token, path, fields, file=None):
    boundary = secrets.token_hex(24)
    parts = []
    for key, value in fields.items():
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
        )
    if file is not None:
        filename, mime, content = file
        parts.extend(
            [
                (
                    f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
                    f"Content-Type: {mime}\r\n\r\n"
                ).encode(),
                content,
                b"\r\n",
            ]
        )
    parts.append(f"--{boundary}--\r\n".encode())
    return _request(
        token, path, b"".join(parts), f"multipart/form-data; boundary={boundary}"
    )


def _path(data, root, action):
    # Snap returns a region prefix (e.g. /us) on ADD. Only allow the
    # expected media ID and exact action, including the query string.
    path = data.get(action.lower() + "_path")
    expected = root + "?action=" + action
    if not isinstance(path, str) or not re.fullmatch(
        r"(?:/[a-z]{2})?" + re.escape(expected), path
    ):
        raise WriteBlocked(INVALID)
    return path


def upload(token, media_id, filename, content, mime):
    """Send an approved file once. Verify with a separate status call."""
    root = f"/v1/media/{snap.checked_id(media_id)}"
    if (
        not isinstance(filename, str)
        or not re.fullmatch(r'[^"\\/\x00-\x1f\x7f]{1,255}', filename)
        or filename.rpartition(".")[2].lower() not in EXTENSIONS.get(mime, ())
        or "." not in filename
    ):
        raise WriteBlocked("Ange ett giltigt filnamn och filformat.")
    stream = io.BytesIO(content) if isinstance(content, bytes) else content
    size = stream.seek(0, io.SEEK_END)
    stream.seek(0)
    maximum = MAX_IMAGE if mime.startswith("image/") else MAX_PARTS * CHUNK_SIZE
    if not 0 < size <= maximum:
        raise WriteBlocked("Filstorleken stöds inte för valt Snapchat-format.")

    def part(length):
        block = stream.read(length)
        if not isinstance(block, bytes) or len(block) != length:
            raise WriteBlocked("Kunde inte läsa hela mediafilen.")
        return filename, mime, block

    if size <= CHUNK_SIZE:
        data = _form(token, root + "/upload", {}, part(size))
    else:
        count = (size + CHUNK_SIZE - 1) // CHUNK_SIZE
        session = begin(token, media_id, filename, size, count)
        for index in range(count):
            length = min(CHUNK_SIZE, size - index * CHUNK_SIZE)
            send_part(token, media_id, session, index + 1, *part(length))
        finish(token, media_id, session)
        return
    verify_receipt(data, media_id)


def part_root(media_id):
    return f"/v1/media/{snap.checked_id(media_id)}/multipart-upload-v2"


def begin(token, media_id, filename, size, count):
    root = part_root(media_id)
    data = _form(
        token, root + "?action=INIT",
        {"file_name": filename, "file_size": size, "number_of_parts": count},
    )
    return {
        "upload_id": snap.checked_id(data.get("upload_id")),
        "add_path": _path(data, root, "ADD"),
        "finalize_path": _path(data, root, "FINALIZE"),
    }


def send_part(token, media_id, session, index, filename, mime, content):
    _form(
        token, _path(session, part_root(media_id), "ADD"),
        {"upload_id": snap.checked_id(session["upload_id"]), "part_number": index},
        (filename, mime, content),
    )


def finish(token, media_id, session):
    data = _form(
        token, _path(session, part_root(media_id), "FINALIZE"),
        {"upload_id": snap.checked_id(session["upload_id"])},
    )
    verify_receipt(data, media_id)


def verify_receipt(data, media_id):
    result = data.get("result")
    if not isinstance(result, dict) or result.get("id") != media_id:
        raise WriteBlocked(INVALID)
