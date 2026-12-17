"""User-confirmed Snapchat media uploads with durable per-file receipts."""

import hmac
import re
import time
import uuid
from hashlib import sha256
from pathlib import PurePath

from ads_mcp import meta_images, snapchat, snapchat_media_api, snapchat_workflow
from ads_mcp.membership import active_owner
from ads_mcp.write_policy import WriteBlocked, digest
from ads_mcp.write_store import FirestorePlanStore, check_plan

PATH = "/snapchat/media/upload"
APP_PATH = "/snapchat/media/app-upload"
MAX_FILES = 10
MAX_VIDEO = 25 * 1024 * 1024
MAX_LARGE_VIDEO = 256 * 1024 * 1024
PART_SIZE = 16 * 1024 * 1024
MAX_TOTAL = 28 * 1024 * 1024
TTL = 1800


class UploadStore(FirestorePlanStore):
    def __init__(self, settings):
        super().__init__(settings)
        self.plans = self.client.collection("viks_snapchat_media_plans")
        self.locks = self.client.collection("viks_snapchat_media_locks")

    def lock_for(self, plan):
        return self.locks.document(plan["id"])

    def claim_part(self, pid, owner, index):
        """Atomically claim the next part before contacting Snap."""
        from google.cloud import firestore

        ref = self.plans.document(pid)

        @firestore.transactional
        def claim(transaction):
            plan = ref.get(transaction=transaction).to_dict()
            check_plan(plan, owner)
            progress = plan.get("progress", {})
            large = progress.get("large")
            if (
                plan["status"] != "executing" or not large
                or large["next_part"] != index or large.get("in_flight")
            ):
                raise WriteBlocked("Videodelen har redan behandlats eller kommer i fel ordning.")
            lock = self.lock_for(plan).get(transaction=transaction).to_dict()
            if not lock or lock.get("plan_id") != pid:
                raise WriteBlocked("Uppladdningen saknar ett aktivt lås.")
            large["in_flight"] = True
            transaction.update(ref, {"progress": progress, "updated_at": time.time()})
            return progress

        return claim(self.client.transaction())


def load(store, pid, owner=None):
    if not re.fullmatch(meta_images.PLAN_ID, pid):
        raise WriteBlocked("Ogiltigt uppladdnings-ID.")
    plan = store.get(pid)
    if (not plan or (owner is not None and plan["owner"] != owner)
            or plan["review_digest"] != digest(plan["change"])):
        raise WriteBlocked("Uppladdningen finns inte för din användare.")
    return plan


def connection(plan):
    token, conn = snapchat_workflow.identity(plan["owner"])
    change = plan["change"]
    if conn != change["connection_id"]:
        raise WriteBlocked("Snapchat-anslutningen har ändrats. Skapa ett nytt förslag.")
    account = snapchat.authorize(token, change["customer_id"])
    if account["id"] != change["account"]["id"]:
        raise WriteBlocked("Snapchat kunde inte bekräfta målkontot.")
    return token


def prepare(owner, account_id):
    settings = snapchat_workflow.policy()
    token, conn = snapchat_workflow.identity(owner)
    account = snapchat.authorize(token, account_id)
    if not isinstance(account.get("name"), str) or not account["name"].strip():
        raise WriteBlocked("Snapchat bekräftade inte annonskontots namn.")
    change = {"customer_id": account_id, "account": account, "connection_id": conn}
    plan = {
        "id": uuid.uuid4().hex, "owner": owner, "status": "pending_approval",
        "expires_at": time.time() + TTL, "change": change, "review_digest": digest(change),
    }
    UploadStore(settings).create(plan)
    return {**summary(plan), "approval_url": f"{settings.base_url}{PATH}/{plan['id']}"}


def proof(settings, plan):
    claim = {"purpose": "viks-snapchat-media-v1", "plan_id": plan["id"],
             "owner": plan["owner"], "target": plan["review_digest"],
             "expires": plan["expires_at"]}
    return hmac.new(settings.approval_secret.encode(), digest(claim).encode(), sha256).hexdigest()


def pending(plan, owner=None):
    check_plan(plan, owner)
    if plan["status"] != "pending_approval":
        raise WriteBlocked("Uppladdningen har redan behandlats.")


def ticket(owner, pid):
    settings = snapchat_workflow.policy()
    plan = load(UploadStore(settings), pid, owner)
    pending(plan, owner)
    connection(plan)
    return {"upload_token": proof(settings, plan)}


def app_owner(settings, pid, supplied, *, continuation=False):
    if not re.fullmatch(r"[a-f0-9]{64}", supplied):
        raise WriteBlocked("En giltig uppladdningsbiljett krävs.")
    plan = load(UploadStore(settings), pid)
    if not hmac.compare_digest(supplied, proof(settings, plan)):
        raise WriteBlocked("En giltig uppladdningsbiljett krävs.")
    check_plan(plan)
    if continuation:
        if plan["status"] != "executing" or "large" not in plan.get("progress", {}):
            raise WriteBlocked("Det finns ingen pågående videouppladdning.")
    else:
        pending(plan)
    if not active_owner(plan["owner"]):
        raise WriteBlocked("Uppladdningen kräver ett aktivt Viks-konto.")
    return plan["owner"]


def inspect_file(filename, data):
    if (not filename or len(filename) > 160
            or any(ord(char) < 32 or ord(char) == 127 or char in '/\\"' for char in filename)):
        raise WriteBlocked("Välj ett giltigt filnamn.")
    ext = PurePath(filename).suffix.lower()
    if ext in {".jpg", ".jpeg", ".png"}:
        return {**meta_images.prepare_image(filename, data), "type": "IMAGE"}
    if ext not in {".mp4", ".mov"} or not 16 <= len(data) <= MAX_VIDEO:
        raise WriteBlocked("Välj JPG, PNG, MP4 eller MOV. Video får vara högst 25 MiB.")
    # Check the ISO Base Media File Format container before sending bytes.
    size = int.from_bytes(data[:4], "big")
    if data[4:8] != b"ftyp" or not 16 <= size <= len(data):
        raise WriteBlocked("Filen har inte ett giltigt MP4- eller MOV-format.")
    mime = "video/quicktime" if ext == ".mov" else "video/mp4"
    return {"filename": filename, "mime": mime, "type": "VIDEO"}


def summary(plan, token=None):
    state = plan["status"]
    if state == "pending_approval" and plan["expires_at"] <= time.time():
        state = "expired"
    result = dict(plan.get("result") or plan.get("progress") or {})
    large = result.pop("large", None)
    if large:
        result["parts_sent"] = large["next_part"] - 1
        result["parts_total"] = large["count"]
    if state == "executing" and plan["expires_at"] <= time.time():
        state = "unknown"
        result["message"] = "Uppladdningen avbröts. Kontrollera Snapchat före ett nytt försök."
    uploaded = []
    account = plan["change"]["account"]
    for entry in result.get("uploaded", []):
        item = dict(entry)
        if token and item.get("media_id") and not item.get("ready"):
            try:
                current = snapchat_media_api.status(token, account["id"], item["media_id"])
                if current["type"] != item["type"]:
                    raise WriteBlocked("Medietypen stämmer inte med uppladdningen.")
                item.update(ready=current["ready"], media_status=current["media_status"])
            except WriteBlocked:
                item["status_check_unavailable"] = True
        uploaded.append(item)
    if state == "submitted" and uploaded and all(item.get("ready") for item in uploaded):
        state = "verified"
    return {"plan_id": plan["id"], "account": account, "status": state,
            **result, "uploaded": uploaded}


def status(owner, pid):
    settings = snapchat_workflow.policy()
    plan = load(UploadStore(settings), pid, owner)
    return summary(plan, connection(plan))


def submit(settings, owner, pid, files):
    store = UploadStore(settings)
    plan = load(store, pid, owner)
    pending(plan, owner)
    if not 1 <= len(files) <= MAX_FILES or sum(len(data) for _, data in files) > MAX_TOTAL:
        raise WriteBlocked("Välj högst tio filer och högst 28 MiB sammanlagt.")
    items = [inspect_file(name, data) for name, data in files]
    if len({item["filename"].casefold() for item in items}) != len(items):
        raise WriteBlocked("Välj filer med olika filnamn.")
    token = connection(plan)
    account_id = plan["change"]["customer_id"]
    store.transition(pid, "pending_approval", "executing", owner=owner)
    result = {"uploaded": [], "selected": [item["filename"] for item in items]}
    state = "submitted"
    try:
        for item, (_, data) in zip(items, files, strict=True):
            check_plan(plan, owner)
            token = connection(plan)
            result["current_file"] = item["filename"]
            store.record_progress(pid, owner, result)
            key = snapchat_media_api.create(token, account_id, item["filename"], item["type"])
            receipt = {**item, "media_id": key, "ready": False}
            result["uploaded"].append(receipt)
            store.record_progress(pid, owner, result)
            snapchat_media_api.upload(token, key, item["filename"], data, item["mime"])
            receipt["submitted"] = True
            store.record_progress(pid, owner, result)
        result.pop("current_file", None)
    except Exception:
        state = "unknown"
        result["message"] = (
            "Hela uppladdningen kunde inte bekräftas. Kontrollera sparade ID:n "
            "och annonskontots mediebibliotek före ett nytt försök."
        )
    saved = store.transition(pid, "executing", state, owner=owner, result=result)
    return summary(saved, token)


def submit_part(settings, owner, pid, index, filename, total, data):
    store = UploadStore(settings)
    plan = load(store, pid, owner)
    check_plan(plan, owner)
    count = (total + PART_SIZE - 1) // PART_SIZE
    if (
        not MAX_VIDEO < total <= MAX_LARGE_VIDEO
        or not 1 <= index <= count
        or len(data) != min(PART_SIZE, total - PART_SIZE * (index - 1))
    ):
        raise WriteBlocked("Videons storlek eller delnummer stämmer inte.")
    if index == 1:
        pending(plan, owner)
        item = inspect_file(filename, data)
        if item["type"] != "VIDEO":
            raise WriteBlocked("Välj en MP4- eller MOV-video för stor uppladdning.")
        token = connection(plan)
        store.transition(pid, "pending_approval", "executing", owner=owner)
        result = {
            "selected": [filename], "uploaded": [],
            "large": {"total": total, "count": count, "next_part": 1, "in_flight": True},
        }
    else:
        previous = plan.get("progress", {})
        large = previous.get("large", {})
        if large.get("total") != total or previous.get("selected") != [filename]:
            raise WriteBlocked("Filnamn eller storlek matchar inte den godkända videon.")
        token = connection(plan)
        result = store.claim_part(pid, owner, index)
    large = result["large"]
    try:
        if index == 1:
            store.record_progress(pid, owner, result)
            key = snapchat_media_api.create(token, plan["change"]["customer_id"], filename, "VIDEO")
            result["uploaded"].append({**item, "media_id": key, "ready": False})
            store.record_progress(pid, owner, result)
            large["provider"] = snapchat_media_api.begin(token, key, filename, total, count)
        receipt = result["uploaded"][0]
        key = receipt["media_id"]
        snapchat_media_api.send_part(
            token, key, large["provider"], index, filename, receipt["mime"], data,
        )
        large["next_part"] = index + 1
        if index < count:
            large["in_flight"] = False
            store.record_progress(pid, owner, result)
            return {"status": "executing", "parts_sent": index, "parts_total": count}
        snapchat_media_api.finish(token, key, large["provider"])
        receipt["submitted"] = True
        state = "submitted"
    except Exception:
        state = "unknown"
        result["message"] = (
            "Hela videon kunde inte bekräftas. Kontrollera Snapchat innan du försöker igen."
        )
    result.pop("large", None)
    saved = store.transition(pid, "executing", state, owner=owner, result=result)
    return summary(saved, token)
