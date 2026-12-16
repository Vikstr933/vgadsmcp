"""Approval-bound transfer of private, versioned Drive media to Meta."""

import hashlib
import json
import os
import re
import time
import uuid
from contextlib import ExitStack
from tempfile import SpooledTemporaryFile

from ads_mcp import google_grant, google_media as drive, meta_images, meta_reporting
from ads_mcp.write_policy import WriteBlocked, digest
from ads_mcp.write_store import FirestorePlanStore, check_plan

PATH = "/meta/drive/approvals"
MIB = 1024 * 1024
# The verified file is buffered on Cloud Run's in-memory disk before transfer,
# so the service needs well over this much memory (1 GiB or more).
MAX_VIDEO_BYTES = 256 * MIB
MAX_IMAGE_TOTAL = meta_images.MAX_TOTAL_BYTES
MAX_TRANSFER_STEPS = 512
# Drive download budget: a base plus one second per MiB (a 1 MiB/s floor).
DOWNLOAD_BASE_SECONDS = 60
MAX_SUBFOLDERS = 24
STALE_EXECUTION = 15 * 60
META_MEDIA_FIELDS = "id,name,mimeType,parents,trashed,size,version,headRevisionId,sha256Checksum,capabilities(canDownload)"
FORMATS = {
    "image/jpeg": (".jpg", ".jpeg"),
    "image/png": (".png",),
}
VIDEO_FORMATS = {
    "video/mp4": (".mp4",),
    "video/quicktime": (".mov",),
}
FORMATS.update(VIDEO_FORMATS)
# Top-level atoms a QuickTime file may start with when it has no ftyp atom.
QUICKTIME_ATOMS = {b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"}


class DriveStore(FirestorePlanStore):
    def __init__(self, settings):
        super().__init__(settings)
        self.plans = self.client.collection("viks_meta_drive_plans")
        self.locks = self.client.collection("viks_meta_drive_locks")

    def lock_for(self, plan):
        return self.locks.document(plan["id"])


def policy():
    if os.getenv("META_MCP_WRITE_MODE", "approval_required") != "approval_required":
        raise WriteBlocked("Drive-uppladdning till Meta är avstängd i Viks.")
    return meta_images.policy()


def selection_inputs(root_id, subfolder_ids, file_ids):
    if (
        len(subfolder_ids) > MAX_SUBFOLDERS
        or not 1 <= len(file_ids) <= meta_images.MAX_FILES
        or len(set(file_ids)) != len(file_ids)
        or len({root_id, *subfolder_ids}) != len(subfolder_ids) + 1
        or not all(
            isinstance(value, str) and re.fullmatch(drive.FILE_ID, value)
            for value in (root_id, *subfolder_ids, *file_ids)
        )
    ):
        raise WriteBlocked(
            "Välj högst tio olika filer i en befintlig länkad Drive-mapp."
        )


def file_manifest(client, parent_id, file_id):
    row = drive.checked(
        client.get(
            f"{drive.DRIVE}/{file_id}",
            params={"supportsAllDrives": "true", "fields": META_MEDIA_FIELDS},
            timeout=15,
            allow_redirects=False,
        )
    )
    if not isinstance(row, dict):
        raise WriteBlocked("Drive kunde inte bekräfta den valda filen.")
    filename, mime, parents = row.get("name"), row.get("mimeType"), row.get("parents")
    capabilities = row.get("capabilities")
    size, version = str(row.get("size", "")), str(row.get("version", ""))
    revision, checksum = row.get("headRevisionId"), row.get("sha256Checksum")
    if (
        row.get("id") != file_id
        or row.get("trashed") is not False
        or not isinstance(parents, list)
        or parent_id not in parents
        or not all(isinstance(item, str) for item in parents)
        or not isinstance(capabilities, dict)
        or capabilities.get("canDownload") is not True
    ):
        raise WriteBlocked(
            "Filen måste vara tillgänglig direkt i den valda Drive-mappen."
        )
    if (
        not isinstance(filename, str)
        or not 1 <= len(filename) <= 160
        or any(ord(char) < 32 or ord(char) == 127 or char in "/\\" for char in filename)
        or not isinstance(mime, str)
        or mime not in FORMATS
        or not filename.casefold().endswith(FORMATS[mime])
    ):
        raise WriteBlocked(
            "Välj en JPG-, PNG-, MP4- eller MOV-fil med giltigt filnamn."
        )
    if (
        not re.fullmatch(r"[1-9][0-9]{0,17}", version)
        or not isinstance(revision, str)
        or not re.fullmatch(drive.FILE_ID, revision)
        or not isinstance(checksum, str)
        or not re.fullmatch(r"[0-9a-f]{64}", checksum)
    ):
        raise WriteBlocked(
            "Drive lämnade ingen verifierbar version och SHA-256 för filen."
        )
    maximum = MAX_VIDEO_BYTES if mime in VIDEO_FORMATS else meta_images.MAX_BYTES
    if not re.fullmatch(r"[1-9][0-9]{0,8}", size) or int(size) > maximum:
        raise WriteBlocked(
            "Välj bilder på högst 5 MiB eller en video (MP4 eller MOV) på högst 256 MiB."
        )
    return {
        "file_id": file_id,
        "filename": filename,
        "mime": mime,
        "size_bytes": int(size),
        "version": version,
        "head_revision": revision,
        "sha256": checksum,
        "parents": sorted(parents),
    }


def read_selection(client, owner, root_id, subfolder_ids, file_ids):
    selection_inputs(root_id, subfolder_ids, file_ids)
    parent = drive.selected_folder(client, owner, root_id, subfolder_ids)
    if parent.get("mimeType") != drive.FOLDER or not isinstance(
        parent.get("name"), str
    ):
        raise WriteBlocked("Drive kunde inte bekräfta den valda mappen.")
    files = [file_manifest(client, parent["id"], file_id) for file_id in file_ids]
    video = [item for item in files if item["mime"] in VIDEO_FORMATS]
    if video and len(files) != 1:
        raise WriteBlocked(
            "Skicka en video per förslag. Lägg bilderna i ett eget förslag."
        )
    if not video and sum(item["size_bytes"] for item in files) > MAX_IMAGE_TOTAL:
        raise WriteBlocked("Sammanlagd bildstorlek får vara högst 20 MiB.")
    return {
        "root_id": root_id,
        "subfolder_ids": list(subfolder_ids),
        "folder_id": parent["id"],
        "folder_name": parent["name"],
        "files": files,
    }


def manifest_for_client(selection):
    return [
        {
            key: item[key]
            for key in ("file_id", "filename", "mime", "size_bytes", "version")
        }
        for item in selection["files"]
    ]


def preview(owner, account_id, root_id, subfolder_ids, file_ids):
    settings = policy()
    conn = meta_reporting.personal(owner, account_id)
    account = meta_reporting.account(conn, require_write=True)
    with drive.google_session(owner, google_grant.DRIVE_READ) as client:
        selection = read_selection(client, owner, root_id, subfolder_ids, file_ids)
    change = {
        "customer_id": account_id,
        "account": account,
        "connection_id": conn.connection_id,
        "selection": selection,
    }
    plan = {
        "id": uuid.uuid4().hex,
        "owner": owner,
        "status": "pending_approval",
        "expires_at": time.time() + meta_images.TTL,
        "change": change,
        "review_digest": digest(change),
    }
    DriveStore(settings).create(plan)
    return {
        **summary(plan),
        "approval_url": f"{settings.base_url}{PATH}/{plan['id']}",
    }


def download(client, item, stack):
    data = stack.enter_context(SpooledTemporaryFile(max_size=meta_images.MAX_BYTES))
    size = 0
    checksum = hashlib.sha256()
    expected = item["size_bytes"]
    with client.get(
        f"{drive.DRIVE}/{item['file_id']}",
        params={"supportsAllDrives": "true", "alt": "media"},
        timeout=(5, 15),
        stream=True,
        allow_redirects=False,
    ) as response:
        if response.status_code != 200:
            raise WriteBlocked(
                f"Drive kunde inte hämta filen (HTTP {response.status_code})."
            )
        started = time.monotonic()
        budget = DOWNLOAD_BASE_SECONDS + expected / MIB
        for chunk in response.iter_content(chunk_size=128 * 1024):
            size += len(chunk)
            if size > expected or time.monotonic() - started > budget:
                raise WriteBlocked(
                    "Drive-filen kunde inte hämtas inom förslagets gränser."
                )
            checksum.update(chunk)
            data.write(chunk)
    if size != expected or checksum.hexdigest() != item["sha256"]:
        raise WriteBlocked("Drive-filens innehåll har ändrats. Skapa ett nytt förslag.")
    data.seek(0)
    if item["mime"] in VIDEO_FORMATS:
        header = data.read(12)
        atoms = {b"ftyp"} if item["mime"] == "video/mp4" else QUICKTIME_ATOMS
        box = int.from_bytes(header[:4], "big") if len(header) == 12 else 0
        if (
            len(header) != 12
            or header[4:8] not in atoms
            or not (8 <= box <= size or box in (0, 1))
            or (header[4:8] == b"ftyp" and box < 12)
        ):
            raise WriteBlocked(
                "Drive-filen kunde inte identifieras som "
                + ("MP4." if item["mime"] == "video/mp4" else "MOV.")
            )
        image = None
    else:
        image = meta_images.prepare_image(item["filename"], data.read())
        if image["mime"] != item["mime"]:
            raise WriteBlocked(
                "Drive-filens faktiska format stämmer inte med förslaget."
            )
    data.seek(0)
    return data, image


def video_offsets(reply, size, minimum):
    offsets = (str(reply.get("start_offset", "")), str(reply.get("end_offset", "")))
    if not all(re.fullmatch(r"[0-9]{1,9}", value) for value in offsets):
        raise WriteBlocked("Meta returnerade ogiltiga överföringsintervall.")
    start, end = map(int, offsets)
    if not minimum == start <= end <= size or (start == end and end != size):
        raise WriteBlocked("Meta returnerade ogiltiga överföringsintervall.")
    return start, end


def upload_video(conn, item, data, record_video_id):
    size = item["size_bytes"]
    start_result = meta_images.graph_video_upload(
        conn, fields={"upload_phase": "start", "file_size": size}
    )
    video = str(start_result.get("video_id", ""))
    session = str(start_result.get("upload_session_id", ""))
    if not all(
        re.fullmatch(meta_images.ACCOUNT_ID, value) for value in (video, session)
    ):
        raise WriteBlocked("Meta returnerade inget bekräftat ID för videoöverföringen.")
    record_video_id(video)
    start, end = video_offsets(start_result, size, 0)
    for _ in range(MAX_TRANSFER_STEPS):
        data.seek(start)
        chunk = data.read(end - start)
        if len(chunk) != end - start:
            raise WriteBlocked("Den verifierade videoöverföringen kunde inte läsas.")
        response = meta_images.graph_video_upload(
            conn,
            fields={
                "upload_phase": "transfer",
                "start_offset": start,
                "upload_session_id": session,
            },
            files={"video_file_chunk": (item["filename"], chunk, item["mime"])},
        )
        start, end = video_offsets(response, size, end)
        if start == end == size:
            break
    else:
        raise WriteBlocked("Meta slutförde inte den begränsade videoöverföringen.")
    finished = meta_images.graph_video_upload(
        conn,
        fields={
            "upload_phase": "finish",
            "upload_session_id": session,
            "title": item["filename"],
        },
    )
    if finished.get("success") is not True:
        raise WriteBlocked("Meta bekräftade inte att videon togs emot.")
    return video


def video_processing(conn, video_id):
    row = meta_images.graph(
        conn, "GET", object_id=video_id, params={"fields": "id,status"}
    )
    if str(row.get("id", "")) != video_id or not isinstance(row.get("status"), dict):
        raise WriteBlocked("Meta bekräftade inte den uppladdade videon.")
    raw = row["status"]
    state = raw.get("video_status")
    if not isinstance(state, str) or state.casefold() not in (
        "ready",
        "processing",
        "error",
    ):
        raise WriteBlocked("Meta kunde inte bekräfta videons bearbetningsstatus.")
    result = {"processing": state.casefold()}
    percentage = raw.get("processing_progress")
    if type(percentage) is int and 0 <= percentage <= 100:
        result["processing_percent"] = percentage
    return result


def confirmed_image(conn, image_hash):
    row = meta_images.graph(
        conn,
        "GET",
        "/adimages",
        params={
            "fields": "hash,status",
            "hashes": json.dumps([image_hash]),
            "limit": 1,
        },
    )
    images = row.get("data")
    return isinstance(images, list) and any(
        isinstance(image, dict)
        and image.get("hash") == image_hash
        and image.get("status", "ACTIVE") == "ACTIVE"
        for image in images
    )


def current_connection(owner, change, *, write=False):
    conn = meta_reporting.personal(owner, change["customer_id"])
    if conn.connection_id != change["connection_id"]:
        raise WriteBlocked("Meta-anslutningen har ändrats. Skapa ett nytt förslag.")
    if write and meta_reporting.account(conn, require_write=True) != change["account"]:
        raise WriteBlocked("Målkontot i Meta har ändrats. Skapa ett nytt förslag.")
    return conn


def read_plan(store, owner, plan_id):
    return meta_images.load_plan(store, owner, plan_id)


def summary(plan):
    change = plan["change"]
    result = plan.get("result") or plan.get("progress") or {}
    state = plan["status"]
    if state == "pending_approval" and plan["expires_at"] <= time.time():
        state = "expired"
    if (
        state == "executing"
        and plan.get("updated_at", 0) < time.time() - STALE_EXECUTION
    ):
        state = "unknown"
        result = {
            **result,
            "message": "Körningen avbröts. Kontrollera Meta-biblioteket före en ny uppladdning.",
        }
    return {
        "plan_id": plan["id"],
        "status": state,
        "account": change["account"],
        "folder_name": change["selection"]["folder_name"],
        "files": manifest_for_client(change["selection"]),
        **result,
    }


def status(owner, plan_id):
    plan = read_plan(DriveStore(policy()), owner, plan_id)
    result = summary(plan)
    assets = result.get("uploaded", [])
    if not any(item.get("video_id") for item in assets):
        return result
    conn = current_connection(owner, plan["change"])
    updated = []
    for item in assets:
        if not item.get("video_id"):
            updated.append(item)
            continue
        try:
            processing = video_processing(conn, item["video_id"])
        except WriteBlocked:
            processing = {"processing": "unknown"}
        updated.append({**item, **processing})
    return {**result, "uploaded": updated}


def require_uploaded_video(owner, conn, plan_id, video_id):
    plan = read_plan(DriveStore(policy()), owner, plan_id)
    change = plan["change"]
    if (
        change["customer_id"] != conn.account_id
        or change["connection_id"] != conn.connection_id
    ):
        raise WriteBlocked(
            "Videouppladdningen hör till ett annat Meta-konto eller en annan anslutning."
        )
    accepted = (plan.get("result") or {}).get("uploaded", [])
    item = next(
        (entry for entry in accepted if entry.get("video_id") == video_id), None
    )
    if plan["status"] != "submitted" or item is None:
        raise WriteBlocked("Meta mottog inte den valda videon i det här förslaget.")
    state = video_processing(conn, video_id)
    if state["processing"] != "ready":
        raise WriteBlocked(
            "Videon är inte klar att användas i en Meta-annons. Kontrollera uppladdningsstatus."
        )
    return {"video_id": video_id, "filename": item["filename"], **state}


def submit(settings, owner, plan_id):
    """Single-use execution reached only by the authenticated approval page."""
    store = DriveStore(settings)
    plan = read_plan(store, owner, plan_id)
    check_plan(plan, owner)
    if plan["status"] != "pending_approval":
        raise WriteBlocked("Drive-överföringen har redan behandlats.")
    change = plan["change"]
    selection = change["selection"]
    current_connection(owner, change, write=True)
    scope = (
        owner,
        selection["root_id"],
        selection["subfolder_ids"],
        [item["file_id"] for item in selection["files"]],
    )
    with ExitStack() as stack:
        with drive.google_session(owner, google_grant.DRIVE_READ) as client:
            if read_selection(client, *scope) != selection:
                raise WriteBlocked("Drive-urvalet har ändrats. Skapa ett nytt förslag.")
            files = [download(client, item, stack) for item in selection["files"]]
            if read_selection(client, *scope) != selection:
                raise WriteBlocked("Drive-urvalet har ändrats. Skapa ett nytt förslag.")
        current_connection(owner, change, write=True)
        store.transition(plan_id, "pending_approval", "executing", owner=owner)
        result = {"uploaded": []}
        state, attempted, provisional = "verified", False, {}

        def record_provisional(**values):
            provisional.update(values)
            store.record_progress(plan_id, owner, result)

        try:
            for item, (data, image) in zip(selection["files"], files, strict=True):
                check_plan(plan, owner)
                conn = current_connection(owner, change)
                provisional = {"filename": item["filename"]}
                result["current_file"] = provisional
                store.record_progress(plan_id, owner, result)
                attempted = True
                if image is None:
                    video = upload_video(
                        conn,
                        item,
                        data,
                        lambda value: record_provisional(provisional_video_id=value),
                    )
                    result["uploaded"].append(
                        {
                            "filename": item["filename"],
                            "video_id": video,
                            "processing": "unknown",
                        }
                    )
                    state = "submitted"
                else:
                    image_hash = meta_images.send_image(
                        conn, image["filename"], data.read(), image["mime"]
                    )
                    record_provisional(provisional_image_hash=image_hash)
                    if not confirmed_image(conn, image_hash):
                        raise WriteBlocked(
                            "Meta kunde inte bekräfta bilden i biblioteket."
                        )
                    result["uploaded"].append({**image, "image_hash": image_hash})
                result.pop("current_file")
                store.record_progress(plan_id, owner, result)
                attempted = False
        except meta_images.MetaRejected as exc:
            state = (
                "unknown"
                if len(provisional) > 1
                else ("partial" if result["uploaded"] else "failed")
            )
            result["message"] = (
                "Meta kunde inte bekräfta den senaste överföringen. Kontrollera biblioteket före en ny uppladdning."
                if state == "unknown"
                else str(exc)
            )
        except Exception:
            state = (
                "unknown"
                if attempted
                else ("partial" if result["uploaded"] else "failed")
            )
            result["message"] = (
                "Meta kunde inte bekräfta den senaste överföringen. Kontrollera biblioteket före en ny uppladdning."
                if attempted
                else "Överföringen avbröts innan nästa fil skickades."
            )
        return summary(
            store.transition(plan_id, "executing", state, owner=owner, result=result)
        )
