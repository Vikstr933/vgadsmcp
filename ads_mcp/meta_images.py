"""Upload user-selected still images to one explicitly enabled Meta account."""

import hmac
import os
import re
import time
import uuid
from dataclasses import dataclass, field, replace
from hashlib import sha256
from io import BytesIO

import httpx
from PIL import Image

from ads_mcp.linkedin_creatives import MAX_BYTES, validate_image
from ads_mcp.write_policy import WriteBlocked, WritePolicy, digest
from ads_mcp.write_store import FirestorePlanStore, check_plan

PATH = "/meta/images/upload"
APP_PATH = "/meta/images/app-upload"
ACCOUNT_ID = r"[1-9][0-9]{0,24}"
PLAN_ID = r"[a-f0-9]{32}"
HASH = r"[a-f0-9]{32}"
MAX_FILES = 10
MAX_TOTAL_BYTES = 20 * 1024 * 1024
TTL = 1800


@dataclass(frozen=True)
class Connection:
    account_id: str
    token: str = field(repr=False)
    version: str = "v26.0"


def connection(email, account_id):
    allowed_email = os.getenv("META_IMAGE_UPLOAD_OWNER_EMAIL", "").strip().casefold()
    allowed_account = os.getenv("META_IMAGE_UPLOAD_ACCOUNT_ID", "")
    token = os.getenv("META_IMAGE_UPLOAD_ACCESS_TOKEN", "")
    if not (allowed_email and re.fullmatch(ACCOUNT_ID, allowed_account) and token):
        raise WriteBlocked("Meta-bilduppladdning är ännu inte ansluten i Viks.")
    if not hmac.compare_digest(email.encode(), allowed_email.encode()):
        raise WriteBlocked(
            "Din Viks-användare har inte tillgång till Meta-uppladdningen."
        )
    if account_id != allowed_account:
        raise WriteBlocked("Annonskontot är inte aktiverat för uppladdning i Viks.")
    return Connection(account_id, token)


def policy():
    settings = replace(WritePolicy.load(), mode="approval_required")
    settings.require_writes()
    return settings


class ImageStore(FirestorePlanStore):
    def __init__(self, settings):
        super().__init__(settings)
        self.plans = self.client.collection("viks_meta_image_plans")
        self.locks = self.client.collection("viks_meta_image_locks")

    def lock_for(self, plan):
        # Uploads are additive and cannot interfere with other approved batches.
        # An unknown outcome blocks replay of this batch, not the entire account.
        return self.locks.document(plan["id"])


class MetaRejected(WriteBlocked):
    """A complete client error response from Meta."""


def graph(conn, method, edge="", **kwargs):
    try:
        response = httpx.request(
            method,
            f"https://graph.facebook.com/{conn.version}/act_{conn.account_id}{edge}",
            headers={"Authorization": f"Bearer {conn.token}"},
            timeout=httpx.Timeout(15, connect=5),
            follow_redirects=False,
            **kwargs,
        )
        body = response.json()
    except (httpx.HTTPError, ValueError):
        raise WriteBlocked("Meta kunde inte bekräfta anropet.") from None
    if not isinstance(body, dict):
        raise WriteBlocked("Meta returnerade ett oväntat svar.")
    if response.is_success and "error" not in body:
        return body
    error = body.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    suffix = f", kod {code}" if type(code) is int else ""
    detail = f"Meta avvisade anropet (HTTP {response.status_code}{suffix})."
    if (
        type(code) is int
        and not error.get("is_transient")
        and response.status_code in {400, 401, 403, 404}
    ):
        raise MetaRejected(detail)
    raise WriteBlocked(detail)


def target(conn):
    response = graph(conn, "GET", params={"fields": "id,account_id,name"})
    name = response.get("name")
    if (
        response.get("id") != f"act_{conn.account_id}"
        or str(response.get("account_id")) != conn.account_id
        or not isinstance(name, str)
        or not name.strip()
    ):
        raise WriteBlocked("Meta bekräftade inte det valda annonskontot.")
    return {"id": conn.account_id, "name": name}


def send_image(conn, filename, data, mime):
    response = graph(
        conn, "POST", "/adimages", files={"filename": (filename, data, mime)}
    )
    images = response.get("images")
    if not isinstance(images, dict) or len(images) != 1:
        raise WriteBlocked("Meta returnerade inget entydigt bild-ID.")
    image = next(iter(images.values()))
    image_hash = image.get("hash") if isinstance(image, dict) else None
    if not isinstance(image_hash, str) or not re.fullmatch(HASH, image_hash):
        raise WriteBlocked("Meta returnerade inget giltigt bild-ID.")
    return image_hash


def prepare_image(filename, data):
    if (
        not filename
        or len(filename) > 160
        or any(ord(char) < 32 or char in "/\\" for char in filename)
    ):
        raise WriteBlocked("Välj en bild med ett giltigt filnamn.")
    validate_image(data)
    with Image.open(BytesIO(data), formats=["PNG", "JPEG"]) as image:
        mime, extensions = (
            ("image/png", (".png",))
            if image.format == "PNG"
            else ("image/jpeg", (".jpg", ".jpeg"))
        )
        if not filename.casefold().endswith(extensions):
            raise WriteBlocked("Filnamnets ändelse måste stämma med bildformatet.")
        return {
            "filename": filename,
            "width": image.width,
            "height": image.height,
            "mime": mime,
        }


def new_plan(user, account_id):
    conn = connection(user["email"], account_id)
    settings = policy()
    change = {"customer_id": account_id, "account": target(conn)}
    plan = {
        "id": uuid.uuid4().hex,
        "owner": user["owner"],
        "status": "pending_approval",
        "expires_at": time.time() + TTL,
        "change": change,
        "review_digest": digest(change),
    }
    ImageStore(settings).create(plan)
    return {
        **summary(plan),
        "approval_url": f"{settings.base_url}{PATH}/{plan['id']}",
        "max_images": MAX_FILES,
    }


def load_plan(store, owner, plan_id):
    plan = read_plan(store, plan_id)
    if plan["owner"] != owner:
        raise WriteBlocked("Uppladdningen finns inte för din användare.")
    return plan


def read_plan(store, plan_id):
    if not re.fullmatch(PLAN_ID, plan_id):
        raise WriteBlocked("Ogiltigt uppladdnings-ID.")
    plan = store.get(plan_id)
    if not plan:
        raise WriteBlocked("Uppladdningen finns inte.")
    if plan["review_digest"] != digest(plan["change"]):
        raise WriteBlocked(
            "Uppladdningens målkonto har ändrats. Skapa ett nytt förslag."
        )
    return plan


def claude_domain(base_url):
    server_url = base_url.rstrip("/") + "/mcp"
    return f"{sha256(server_url.encode()).hexdigest()[:32]}.claudemcpcontent.com"


def app_proof(settings, plan, email):
    claim = {
        "purpose": "viks-meta-image-app-upload-v1",
        "plan_id": plan["id"],
        "owner": plan["owner"],
        "email": email,
        "target": plan["review_digest"],
        "expires": plan["expires_at"],
    }
    return hmac.new(
        settings.approval_secret.encode(), digest(claim).encode(), sha256
    ).hexdigest()


def app_ticket(user, plan_id):
    settings = policy()
    plan = load_plan(ImageStore(settings), user["owner"], plan_id)
    check_plan(plan, user["owner"])
    if plan["status"] != "pending_approval":
        raise WriteBlocked("Uppladdningen har redan behandlats.")
    connection(user["email"], plan["change"]["customer_id"])
    return {"upload_token": app_proof(settings, plan, user["email"])}


def app_user(settings, plan_id, token):
    # CORS restricts which app origins can submit, but is not authorization.
    # Require the owner-bound one-use proof before reading any image bytes.
    if not re.fullmatch(r"[a-f0-9]{64}", token):
        raise WriteBlocked("En giltig uppladdningsbiljett krävs.")
    plan = read_plan(ImageStore(settings), plan_id)
    email = os.getenv("META_IMAGE_UPLOAD_OWNER_EMAIL", "").strip().casefold()
    if not email or not hmac.compare_digest(token, app_proof(settings, plan, email)):
        raise WriteBlocked("En giltig uppladdningsbiljett krävs.")
    check_plan(plan, plan["owner"])
    if plan["status"] != "pending_approval":
        raise WriteBlocked("Uppladdningen har redan behandlats.")
    connection(email, plan["change"]["customer_id"])
    from ads_mcp.membership import active_owner

    if not active_owner(plan["owner"]):
        raise WriteBlocked("Uppladdningen kräver ett aktivt Viks-konto.")
    return {"owner": plan["owner"], "email": email}


def summary(plan):
    status = plan["status"]
    if status == "pending_approval" and plan["expires_at"] <= time.time():
        status = "expired"
    result = plan.get("result") or plan.get("progress") or {}
    if status == "executing" and plan["updated_at"] < time.time() - 15 * 60:
        status = "unknown"
        result = {
            **result,
            "message": "Körningen avbröts. Kontrollera bildbiblioteket före en ny uppladdning.",
        }
    return {
        "plan_id": plan["id"],
        "account": plan["change"]["account"],
        "status": status,
        **result,
    }


def status(owner, plan_id):
    return summary(load_plan(ImageStore(policy()), owner, plan_id))


def submit(settings, user, plan_id, files):
    owner = user["owner"]
    store = ImageStore(settings)
    plan = load_plan(store, owner, plan_id)
    check_plan(plan, owner)
    if plan["status"] != "pending_approval":
        raise WriteBlocked("Uppladdningen har redan behandlats.")
    conn = connection(user["email"], plan["change"]["customer_id"])
    if (
        not 1 <= len(files) <= MAX_FILES
        or sum(len(data) for _, data in files) > MAX_TOTAL_BYTES
    ):
        raise WriteBlocked("Välj högst tio bilder på sammanlagt högst 20 MiB.")
    images = [prepare_image(filename, data) for filename, data in files]
    if len({item["filename"].casefold() for item in images}) != len(images):
        raise WriteBlocked("Välj bilder med olika filnamn.")
    if target(conn) != plan["change"]["account"]:
        raise WriteBlocked("Målkontot har ändrats. Skapa ett nytt förslag.")

    # This call is only reachable after the signed-in member submits the
    # browser form with the exact files and confirmation. Claim it once.
    store.transition(plan_id, "pending_approval", "executing", owner=owner)
    result = {"selected": [item["filename"] for item in images], "uploaded": []}
    state = "verified"
    attempted = False
    try:
        for image, (_, data) in zip(images, files):
            check_plan(plan, owner)
            result["current_file"] = image["filename"]
            store.record_progress(plan_id, owner, result)
            attempted = True
            image_hash = send_image(conn, image["filename"], data, image["mime"])
            result["uploaded"].append({**image, "image_hash": image_hash})
            store.record_progress(plan_id, owner, result)
            attempted = False
        result.pop("current_file", None)
    except MetaRejected as exc:
        state = "partial" if result["uploaded"] else "failed"
        result["message"] = str(exc)
    except Exception:
        state = (
            "unknown" if attempted else ("partial" if result["uploaded"] else "failed")
        )
        result["message"] = (
            "Meta kunde inte bekräfta den sista bilden. Kontrollera bildbiblioteket före en ny uppladdning."
            if attempted
            else "Uppladdningen avbröts innan nästa bild skickades."
        )
    return summary(
        store.transition(plan_id, "executing", state, owner=owner, result=result)
    )
