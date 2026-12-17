"""Upload user-selected still images to a confirmed Meta ad account."""

import hmac
import math
from threading import Lock
import os
import re
import time
import uuid
from dataclasses import dataclass, field, replace
from hashlib import sha256
from io import BytesIO

import httpx
from PIL import Image

from ads_mcp import meta_auth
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
    connection_id: str
    secret_proof: str = field(default="", repr=False)


def pilot_connection(email, account_id=None):
    allowed_email = os.getenv("META_IMAGE_UPLOAD_OWNER_EMAIL", "").strip().casefold()
    allowed_account = os.getenv("META_IMAGE_UPLOAD_ACCOUNT_ID", "")
    token = os.getenv("META_IMAGE_UPLOAD_ACCESS_TOKEN", "")
    if not (allowed_email and re.fullmatch(ACCOUNT_ID, allowed_account) and token):
        raise WriteBlocked("Meta-bilduppladdning är ännu inte ansluten i Viks.")
    if not hmac.compare_digest(email.encode(), allowed_email.encode()):
        raise WriteBlocked(
            "Din Viks-användare har inte tillgång till Meta-uppladdningen."
        )
    if account_id is not None and account_id != allowed_account:
        raise WriteBlocked("Annonskontot är inte aktiverat för uppladdning i Viks.")
    return Connection(
        allowed_account, token, "pilot:" + meta_auth.proof(allowed_account, token)
    )


def personal_connection(owner, account_id=""):
    grant = meta_auth.grant(owner)
    if grant is None:
        return None
    token = grant["access_token"]
    return Connection(
        account_id,
        token,
        "personal:" + grant["connection_id"],
        meta_auth.proof(token, os.environ["META_MCP_APP_SECRET"].strip()),
    )


def connection(user, account_id=None):
    conn = personal_connection(user["owner"], account_id or "")
    if conn is not None:
        return conn
    pilot_email = os.getenv("META_IMAGE_UPLOAD_OWNER_EMAIL", "").strip().casefold()
    if meta_auth.configured() and user["email"] != pilot_email:
        raise WriteBlocked("Anslut ditt Meta-konto under Min översikt i Viks först.")
    return pilot_connection(user["email"], account_id)


def plan_connection(user, plan):
    change = plan["change"]
    expected = change.get("connection_id", "")
    account_id = change["customer_id"]
    if expected.startswith("personal:"):
        conn = personal_connection(user["owner"], account_id)
    else:
        conn = pilot_connection(user["email"], account_id)
    if conn is None or (expected and conn.connection_id != expected):
        raise WriteBlocked(
            "Meta-anslutningen har ändrats. Skapa ett nytt uppladdningsförslag."
        )
    return conn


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

    def __init__(self, message, *, code=None, diagnostics=None):
        super().__init__(message)
        self.code = code
        self.diagnostics = diagnostics or {}


def rejection_diagnostics(http_status, error):
    """Keep structured Meta support identifiers and allowlisted field names."""
    info = {"http_status": http_status}
    subcode = error.get("error_subcode")
    if type(subcode) is int:
        info["meta_subcode"] = subcode
    trace_id = error.get("fbtrace_id")
    if isinstance(trace_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", trace_id):
        info["meta_trace_id"] = trace_id
    message = error.get("message")
    if isinstance(message, str):
        missing = re.search(
            r"nonexisting field \(([A-Za-z_][A-Za-z0-9_]{0,79})\) "
            r"on node type \(([A-Za-z_][A-Za-z0-9_]{0,79})\)",
            message,
        )
        if missing:
            info["unsupported_field"] = missing[1]
            info["node_type"] = missing[2]
    return info


def graph(conn, method, edge="", *, params=None, object_id=None, **kwargs):
    return _graph("graph.facebook.com", conn, method, edge, params, object_id, **kwargs)


def graph_video_upload(conn, *, fields, files=None):
    if not re.fullmatch(ACCOUNT_ID, conn.account_id):
        raise WriteBlocked("Ett bekräftat Meta-annonskonto krävs för videouppladdning.")
    return _graph(
        "graph-video.facebook.com",
        conn,
        "POST",
        "/advideos",
        None,
        None,
        data=fields,
        files=files,
    )


class MetaRateLimited(MetaRejected):
    """Stop subsequent requests without replaying a mutation."""

    def __init__(self, seconds, *, code=80004, diagnostics=None, local=False):
        self.retry_after_seconds = seconds
        self.local = local
        super().__init__(
            f"Meta begränsar anropen (kod {code}). Vänta minst {seconds} sekunder. "
            "Kontrollera status före nästa försök. Upprepa aldrig en osäker skrivning.",
            code=code, diagnostics=diagnostics,
        )


_cooldowns = {}
_cooldown_lock = Lock()


def check_cooldown(conn):
    key = (conn.connection_id, conn.account_id)
    with _cooldown_lock:
        entry = _cooldowns.get(key)
        if entry:
            remaining = math.ceil(entry[0] - time.monotonic())
            if remaining > 0:
                raise MetaRateLimited(remaining, code=entry[1], local=True)
            del _cooldowns[key]


def rate_limit(conn, response, error, code):
    delay = str(getattr(response, "headers", {}).get("Retry-After", ""))
    seconds = max(1, int(delay)) if re.fullmatch(r"[0-9]{1,8}", delay) else 60
    key = (conn.connection_id, conn.account_id)
    now = time.monotonic()
    with _cooldown_lock:
        for old in [k for k, v in _cooldowns.items() if v[0] <= now]:
            del _cooldowns[old]
        deadline = max(now + seconds, _cooldowns.get(key, (0,))[0])
        _cooldowns[key] = (deadline, code)
    raise MetaRateLimited(
        math.ceil(deadline - now), code=code,
        diagnostics=rejection_diagnostics(response.status_code, error),
    )


def _graph(host, conn, method, edge, params, object_id, **kwargs):
    check_cooldown(conn)
    path = f"act_{conn.account_id}" if conn.account_id else "me"
    if edge == "/search" and method == "GET" and object_id is None:
        path = ""
        edge = "search"
    if object_id is not None:
        if not re.fullmatch(ACCOUNT_ID, object_id):
            raise WriteBlocked("Ogiltigt Meta-objekt-ID.")
        path = object_id
    params = dict(params or {})
    if conn.secret_proof:
        params["appsecret_proof"] = conn.secret_proof
    try:
        response = httpx.request(
            method,
            f"https://{host}/{meta_auth.VERSION}/{path}{edge}",
            headers={"Authorization": f"Bearer {conn.token}"},
            params=params,
            timeout=httpx.Timeout(15, connect=5),
            follow_redirects=False,
            **kwargs,
        )
    except httpx.HTTPError:
        raise WriteBlocked("Meta kunde inte bekräfta anropet.") from None
    if response.status_code == 429:
        rate_limit(conn, response, {}, 429)
    try:
        body = response.json()
    except ValueError:
        raise WriteBlocked("Meta kunde inte bekräfta anropet.") from None
    if not isinstance(body, dict):
        raise WriteBlocked("Meta returnerade ett oväntat svar.")
    if response.is_success and "error" not in body:
        return body
    error = body.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    if type(code) is int and code in {4, 17, 32, 613, 80004}:
        rate_limit(conn, response, error, code)
    suffix = f", kod {code}" if type(code) is int else ""
    detail = f"Meta avvisade anropet (HTTP {response.status_code}{suffix})."
    if (
        type(code) is int
        and not error.get("is_transient")
        and response.status_code in {400, 401, 403, 404}
    ):
        raise MetaRejected(
            detail, code=code, diagnostics=rejection_diagnostics(response.status_code, error)
        )
    raise WriteBlocked(detail)


def target(conn):
    response = graph(conn, "GET", params={"fields": "id,account_id,name"})
    return account_details(response, conn.account_id)


def account_details(response, account_id):
    name = response.get("name")
    if (
        not re.fullmatch(ACCOUNT_ID, account_id)
        or response.get("id") != f"act_{account_id}"
        or str(response.get("account_id")) != account_id
        or not isinstance(name, str)
        or not name.strip()
    ):
        raise WriteBlocked("Meta bekräftade inte det valda annonskontot.")
    return {"id": account_id, "name": name}


def accounts(conn, cursor=None):
    if conn.account_id:
        return {"accounts": [target(conn)]}
    query = {"fields": "id,account_id,name", "limit": 50}
    if cursor:
        query["after"] = cursor
    result = graph(conn, "GET", "/adaccounts", params=query)
    rows = result.get("data")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise WriteBlocked("Meta returnerade ingen giltig kontolista.")
    items = [account_details(row, str(row.get("account_id", ""))) for row in rows]
    page = result.get("paging")
    cursors = (
        page.get("cursors") if isinstance(page, dict) and page.get("next") else None
    )
    after = cursors.get("after") if isinstance(cursors, dict) else None
    if not isinstance(after, str) or not 1 <= len(after) <= 4096:
        after = None
    return {"accounts": items, "next_cursor": after}


def list_accounts(user, cursor=None):
    return accounts(connection(user), cursor)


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
    conn = connection(user, account_id)
    settings = policy()
    change = {
        "customer_id": account_id,
        "account": target(conn),
        "connection_id": conn.connection_id,
    }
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
    conn = plan_connection(user, plan)
    email = "" if conn.connection_id.startswith("personal:") else user["email"]
    return {"upload_token": app_proof(settings, plan, email)}


def app_user(settings, plan_id, token):
    # CORS restricts which app origins can submit, but is not authorization.
    # Require the owner-bound one-use proof before reading any image bytes.
    if not re.fullmatch(r"[a-f0-9]{64}", token):
        raise WriteBlocked("En giltig uppladdningsbiljett krävs.")
    plan = read_plan(ImageStore(settings), plan_id)
    personal = plan["change"].get("connection_id", "").startswith("personal:")
    email = (
        ""
        if personal
        else os.getenv("META_IMAGE_UPLOAD_OWNER_EMAIL", "").strip().casefold()
    )
    if (not personal and not email) or not hmac.compare_digest(
        token, app_proof(settings, plan, email)
    ):
        raise WriteBlocked("En giltig uppladdningsbiljett krävs.")
    check_plan(plan, plan["owner"])
    if plan["status"] != "pending_approval":
        raise WriteBlocked("Uppladdningen har redan behandlats.")
    from ads_mcp.membership import active_owner

    if not active_owner(plan["owner"]):
        raise WriteBlocked("Uppladdningen kräver ett aktivt Viks-konto.")
    user = {"owner": plan["owner"], "email": email}
    plan_connection(user, plan)
    return user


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
    conn = plan_connection(user, plan)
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
            conn = plan_connection(user, plan)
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
