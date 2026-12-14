"""Viks administration policy, minimal support records and grant metadata."""

import logging
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from threading import Lock

from cryptography.fernet import InvalidToken
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import Middleware
from google.cloud.firestore_v1.base_query import FieldFilter
from mcp.types import TextContent
from starlette.concurrency import run_in_threadpool

from ads_mcp import google_grant, runtime
from ads_mcp.activity import PRODUCT_BY_CATEGORY, is_admin
from ads_mcp.linkedin_auth import connection_store
from ads_mcp.membership import collection as members
from ads_mcp.membership import verified_user
from ads_mcp.support_diagnostics import ACCESS_KINDS, ToolFailure, http_kind, safe_details
from ads_mcp.write_policy import WriteBlocked

TOOLS = {
    "all": "Alla aktiva medlemmar",
    "pilot": "Pilot och administratörer",
    "off": "Pausad",
}
ROLES = {"member": "Medlem", "pilot": "Pilot"}
PROTECTED = frozenset({"status_tool_catalog", "status_check_connections"})
TOOL_ID = re.compile(r"[A-Za-z0-9_]{1,120}")
SHORT_ID = re.compile(r"[a-f0-9]{32}")
MEMBER_ID = re.compile(r"[a-f0-9]{64}")
RETENTION_DAYS = 30
POLICY_SECONDS = 5
RESULTS = {
    "failed": "Åtgärden misslyckades",
    "unknown": "Utfallet kunde inte verifieras",
    "expired": "Godkännandet har gått ut",
    "unavailable": "Uppgift otillgänglig",
    "partial": "Delvis genomfört",
    "partial_success": "Delvis genomfört",
    "blocked": "Åtgärden är blockerad",
}
SIGNALS = {
    "blocked": "Tidigare ändring behöver kontrolleras",
    "limited": "Begränsad åtkomst",
    "not_connected": "Ej ansluten",
    "unchecked": "Ej kontrollerad",
    "reachable": "Läsning nådde plattformen",
    "reconnect_required": "Behöver förnyas",
    "access_failed": "Åtkomst avvisad",
    "unavailable": "Uppgift otillgänglig",
    "configured": "Skrivflöde konfigurerat",
    "policy_missing": "Skrivpolicy saknas",
    "target_required": "Kontroll kräver valt konto",
    "account_role_visible": "Annonsroll hittades",
    "account_role_missing": "Annonsroll saknas",
    "permission_check_unavailable": "Annonsroll kunde inte kontrolleras",
    "ads_management_missing": "Behörighet för annonshantering saknas",
    "dry_run": "Förhandsläge",
    "approval_required": "Godkännande krävs",
}
PLAN_COLLECTIONS = {
    "Google Ads": "ads_mcp_write_plans",
    "Google Tag Manager": "viks_gtm_plans",
    "Snapchat Ads": "viks_snapchat_plans",
    "Meta Ads": "viks_meta_ads_plans",
    "Meta-bilder": "viks_meta_image_plans",
    "Meta och Drive": "viks_meta_drive_plans",
    "LinkedIn Ads": "viks_linkedin_write_plans",
    "Merchant Center": "viks_merchant_plans",
}
PLAN_STATES = frozenset(
    {
        "pending_approval",
        "approved",
        "executing",
        "verified",
        "failed",
        "unknown",
        "expired",
        "uploaded",
        "partially_uploaded",
        "used",
    }
)
GOOGLE_CONNECTIONS = {
    google_grant.ADS: ("google_ads", "Google Ads"),
    google_grant.GTM_READ: ("gtm", "Google Tag Manager"),
    google_grant.GTM_EDIT: ("gtm_edit", "Google Tag Manager – utkast"),
    google_grant.DRIVE_READ: ("drive", "Google Drive"),
    google_grant.GA4_READ: ("ga4", "Google Analytics 4"),
    google_grant.GSC_READ: ("gsc", "Google Search Console"),
    google_grant.MERCHANT: ("merchant", "Merchant Center"),
    google_grant.MERCHANT_SHEETS: (
        "merchant_sheets",
        "Google Sheets för Merchant Center",
    ),
}

_policy_lock = Lock()
_policy_cache = (0, {})
_logger = logging.getLogger(__name__)


def db():
    return connection_store().client


def policy_ref():
    return db().collection("viks_admin_settings").document("mcp")


def policies():
    row = policy_ref().get(timeout=3).to_dict() or {}
    return row.get("tools", {})


def live_policies():
    global _policy_cache
    with _policy_lock:
        deadline, saved = _policy_cache
        if time.monotonic() >= deadline:
            saved = policies()
            _policy_cache = (time.monotonic() + POLICY_SECONDS, saved)
        return saved


def reset_policies():
    global _policy_cache
    with _policy_lock:
        _policy_cache = (0, {})


@lru_cache(maxsize=1)
def observe_catalog(names):
    """Keep actual first observations without inventing timestamps for older releases."""
    from google.cloud import firestore

    client = db()
    ref = client.collection("viks_admin_settings").document("tool_catalog")

    @firestore.transactional
    def apply(tx):
        stored = ref.get(transaction=tx, timeout=3).to_dict() or {}
        previous = stored.get("first_seen", {})
        now = datetime.now(timezone.utc)
        first_seen = {**{name: now for name in names}, **previous}
        if first_seen != previous:
            tx.set(ref, {"first_seen": first_seen})
        return first_seen

    return apply(client.transaction())


def member_role(owner):
    row = (
        members()
        .document(owner)
        .get(field_paths=["status", "rollout_role"], timeout=3)
        .to_dict()
        or {}
    )
    return (
        "pilot"
        if row.get("status") == "active" and row.get("rollout_role") == "pilot"
        else "member"
    )


def allowed(name, user, rules, role="member"):
    mode = rules.get(name, {}).get("mode", "all")
    return (
        name in PROTECTED
        or mode == "all"
        or (mode == "pilot" and (is_admin(user) or role == "pilot"))
    )


def audit_actor(actor):
    from ads_mcp.connections import crypto

    return {
        "actor": actor["owner"],
        "actor_email": crypto().encrypt(actor["email"].encode()).decode(),
    }


def change_tool(name, before, mode, actor, mounted):
    from google.cloud import firestore

    if name not in mounted or name in PROTECTED or not TOOL_ID.fullmatch(name):
        raise WriteBlocked("Verktyget kan inte ändras här.")
    if before not in TOOLS or mode not in TOOLS or before == mode:
        raise WriteBlocked("Välj en annan giltig åtkomstnivå.")
    client = db()
    ref = policy_ref()
    audit = client.collection("viks_admin_audit").document()
    actor_fields = audit_actor(actor)

    @firestore.transactional
    def apply(tx):
        row = ref.get(transaction=tx).to_dict() or {}
        rules = dict(row.get("tools", {}))
        if rules.get(name, {}).get("mode", "all") != before:
            raise WriteBlocked("Inställningen har ändrats. Ladda om sidan.")
        rules[name] = {"mode": mode, "updated_at": datetime.now(timezone.utc)}
        tx.set(ref, {"tools": rules})
        tx.create(
            audit,
            {
                **actor_fields,
                "kind": "tool",
                "target": name,
                "before": before,
                "after": mode,
                "at": firestore.SERVER_TIMESTAMP,
                "delete_after": datetime.now(timezone.utc) + timedelta(days=90),
            },
        )

    apply(client.transaction())
    reset_policies()


def change_role(owner, before, role, actor):
    from google.cloud import firestore

    if (
        not MEMBER_ID.fullmatch(owner)
        or before not in ROLES
        or role not in ROLES
        or before == role
    ):
        raise WriteBlocked("Välj en annan giltig roll för medlemmen.")
    client = db()
    ref = members().document(owner)
    audit = client.collection("viks_admin_audit").document()
    actor_fields = audit_actor(actor)

    @firestore.transactional
    def apply(tx):
        row = ref.get(transaction=tx).to_dict() or {}
        if row.get("status") != "active":
            raise WriteBlocked("Medlemmen måste ha aktiv åtkomst till Viks.")
        if row.get("rollout_role", "member") != before:
            raise WriteBlocked("Rollen har ändrats. Ladda om sidan.")
        tx.update(ref, {"rollout_role": role})
        tx.create(
            audit,
            {
                **actor_fields,
                "kind": "role",
                "target": owner,
                "before": before,
                "after": role,
                "at": firestore.SERVER_TIMESTAMP,
                "delete_after": datetime.now(timezone.utc) + timedelta(days=90),
            },
        )

    apply(client.transaction())


def caller():
    token = get_access_token()
    return verified_user(token.claims if token else {})


def permitted_tools(tools, user, rules):
    needs_role = any(rules.get(tool.name, {}).get("mode") == "pilot" for tool in tools)
    role = member_role(user["owner"]) if needs_role and not is_admin(user) else "member"
    return [tool for tool in tools if allowed(tool.name, user, rules, role)]


def safe_status(data):
    status = data.get("status")
    return status if isinstance(status, str) and status in RESULTS else None


def failure_fields(data):
    fields = data.get("verification_differences")
    if not isinstance(fields, list):
        return []
    return list(
        dict.fromkeys(
            entry["field"]
            for entry in fields[:15]
            if isinstance(entry, dict)
            and isinstance(entry.get("field"), str)
            and re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_.\[\]-]{0,150}", entry["field"])
        )
    )


def classify_error(exc):
    if isinstance(exc, google_grant.GrantMissing):
        return "access", None
    if isinstance(exc, ToolFailure):
        kind = exc.support.get("diagnostic_kind")
        return ("access" if kind in ACCESS_KINDS else "provider"), exc.http_status
    if not isinstance(exc, ToolError):
        return "internal", None
    message = str(exc)
    code = re.search(r"\bHTTP ([45][0-9]{2})\b", message)
    if code:
        return "provider", int(code[1])
    folded = message.casefold()
    if any(
        fragment in folded
        for fragment in ("godkänn", "approval", "unresolved", "kontospärr")
    ):
        return "approval", None
    if any(
        fragment in folded
        for fragment in ("behörighet", "reconnect", "anslut", "permission")
    ):
        return "access", None
    return "tool_error", None


def failure_support(exc):
    if isinstance(exc, ToolFailure):
        return exc.support
    if isinstance(exc, google_grant.GrantMissing):
        return {"diagnostic_kind": "connection_missing"}
    if isinstance(exc, ToolError):
        message = str(exc)
        if message.casefold().startswith((
            "anslut ditt meta-konto", "anslut ditt eget meta-konto", "connect linkedin first",
        )):
            return {"diagnostic_kind": "connection_missing"}
        match = re.search(r"\bHTTP ([45][0-9]{2})\b", message)
        if match and int(match[1]) not in {400, 422}:
            kind = http_kind(int(match[1]))
            if kind:
                return {"diagnostic_kind": kind}
    return {}


def record_failure(
    event, *, user, mounted, name, reason, elapsed, data=None, plan_id=None, code=None, support=None
):
    data = data or {}
    now = datetime.now(timezone.utc)
    plan = data.get("plan_id", plan_id)
    fields = failure_fields(data)
    db().collection("viks_admin_runs").document(event).create(
        {
            "at": now,
            "delete_after": now + timedelta(days=RETENTION_DAYS),
            "tool": name,
            "product": PRODUCT_BY_CATEGORY.get(mounted.get(name), "unclassified"),
            "member": user["owner"],
            "status": reason,
            "release": runtime.RELEASE,
            "duration_ms": round(elapsed * 1000),
            **(
                {"plan_id": plan}
                if isinstance(plan, str) and SHORT_ID.fullmatch(plan)
                else {}
            ),
            **({"fields": fields} if fields else {}),
            **({"http_code": code} if code else {}),
            **safe_details(support or {}),
        },
        retry=None,
        timeout=2,
    )


def record_connection_checks(owner, result):
    checks = result.get("checks")
    if not isinstance(checks, dict):
        return
    now = datetime.now(timezone.utc)
    products = {}
    for product in (
        "google_ads",
        "gtm",
        "linkedin",
        "ga4",
        "drive",
        "merchant",
        "gsc",
        "meta",
        "snapchat",
    ):
        row = checks.get(product)
        if not isinstance(row, dict):
            continue
        signals = {}
        for key in ("read", "write_setup", "edit_grant_read_check"):
            check = row.get(key, {})
            if isinstance(check, dict):
                signal = check.get("result") or check.get("mode")
                if isinstance(signal, str) and signal in SIGNALS:
                    signals[key] = signal
        if row.get("connection_state") in (
            "limited",
            "not_connected",
            "unavailable",
            "access_failed",
            "reconnect_required",
        ):
            signals["read"] = row["connection_state"]
        if signals:
            products[product] = signals
    if products:
        client = db()
        collection = client.collection("viks_admin_connection_checks")
        batch = client.batch()
        from google.cloud.firestore_v1 import Increment, DELETE_FIELD

        for product, signals in products.items():
            read = signals.get("read")
            if read == "reachable":
                signals["last_ok"] = now
            signals["failures"] = (
                Increment(1)
                if read
                in ("limited", "access_failed", "unavailable", "reconnect_required")
                else 0
            )
            for key in ("write_setup", "edit_grant_read_check"):
                signals.setdefault(key, DELETE_FIELD)
            batch.set(
                collection.document(f"{owner}_{product}"),
                {
                    **signals,
                    "at": now,
                    "delete_after": now + timedelta(days=RETENTION_DAYS),
                },
                merge=True,
            )
        batch.commit(retry=None, timeout=2)


async def record_best_effort(operation, *args, **kwargs):
    try:
        await run_in_threadpool(operation, *args, **kwargs)
    except Exception:
        _logger.warning("Viks admin statistics unavailable")


class AdminControl(Middleware):
    def __init__(self, mounted):
        self.mounted = mounted

    async def on_list_tools(self, context, call_next):
        tools = await call_next(context)
        try:
            user = caller()
            rules = await run_in_threadpool(live_policies)
            await record_best_effort(observe_catalog, tuple(sorted(self.mounted)))
            return await run_in_threadpool(permitted_tools, tools, user, rules)
        except Exception:
            return [tool for tool in tools if tool.name in PROTECTED]

    async def on_call_tool(self, context, call_next):
        name = context.message.name
        if name not in self.mounted:
            return await call_next(context)
        user = caller()
        started = time.monotonic()
        event = uuid.uuid4().hex
        args = context.message.arguments or {}
        if name not in PROTECTED:
            try:
                rules = await run_in_threadpool(live_policies)
                role = (
                    await run_in_threadpool(member_role, user["owner"])
                    if rules.get(name, {}).get("mode") == "pilot" and not is_admin(user)
                    else "member"
                )
            except Exception:
                raise ToolError(
                    "Verktygets tillgänglighet kunde inte kontrolleras. Försök igen."
                ) from None
            if not allowed(name, user, rules, role):
                await record_best_effort(
                    record_failure,
                    event,
                    user=user,
                    mounted=self.mounted,
                    name=name,
                    reason="rollout",
                    elapsed=time.monotonic() - started,
                )
                raise ToolError(
                    f"Verktyget är inte tillgängligt för ditt konto just nu. Support-ID {event}."
                )
        try:
            response = await call_next(context)
        except Exception as exc:
            reason, code = classify_error(exc)
            await record_best_effort(
                record_failure,
                event,
                user=user,
                mounted=self.mounted,
                name=name,
                reason=reason,
                elapsed=time.monotonic() - started,
                code=code,
                support=failure_support(exc),
                plan_id=args.get("plan_id"),
            )
            if isinstance(exc, (ToolError, google_grant.GrantMissing)):
                raise ToolError(f"{exc} Support-ID {event}.") from None
            raise ToolError(
                f"Viks kunde inte slutföra anropet. Support-ID {event}."
            ) from None
        data = response.structured_content or {}
        reason = "tool_error" if response.is_error else safe_status(data)
        if reason:
            await record_best_effort(
                record_failure,
                event,
                user=user,
                mounted=self.mounted,
                name=name,
                reason=reason,
                elapsed=time.monotonic() - started,
                data=data,
                plan_id=args.get("plan_id"),
            )
            response = response.model_copy(
                update={
                    "meta": {**(response.meta or {}), "viks/supportId": event},
                    **(
                        {
                            "content": [
                                *response.content,
                                TextContent(type="text", text=f"Support-ID {event}."),
                            ]
                        }
                        if response.is_error
                        else {}
                    ),
                }
            )
        if name == "status_check_connections":
            await record_best_effort(record_connection_checks, user["owner"], data)
        return response


def recent_runs():
    since = datetime.now(timezone.utc) - timedelta(days=7)
    docs = (
        db()
        .collection("viks_admin_runs")
        .where(filter=FieldFilter("at", ">=", since))
        .order_by("at", direction="DESCENDING")
        .limit(150)
        .stream(timeout=5)
    )
    return [(doc.id, doc.to_dict()) for doc in docs]


def lookup_run(identifier):
    collection = db().collection("viks_admin_runs")
    now = datetime.now(timezone.utc)
    item = collection.document(identifier).get(timeout=3).to_dict()
    if item and item.get("delete_after", now) > now:
        return [(identifier, item)], []
    events = [
        (doc.id, row)
        for doc in collection.where(filter=FieldFilter("plan_id", "==", identifier))
        .limit(30)
        .stream(timeout=5)
        if (row := doc.to_dict()).get("delete_after", now) > now
    ]
    events.sort(key=lambda item: item[1]["at"], reverse=True)

    client = db()
    refs = [
        client.collection(name).document(identifier)
        for name in PLAN_COLLECTIONS.values()
    ]
    products = {name: label for label, name in PLAN_COLLECTIONS.items()}
    plans = []
    for snap in client.get_all(
        refs,
        field_paths=["status", "expires_at", "updated_at", "progress.last_step"],
        timeout=5,
    ):
        row = snap.to_dict() or {}
        status = row.get("status")
        if not isinstance(status, str) or status not in PLAN_STATES:
            continue
        expiry = row.get("expires_at")
        if (
            status in {"pending_approval", "approved"}
            and type(expiry) in (float, int)
            and expiry <= now.timestamp()
        ):
            status = "expired"
        step = (row.get("progress") or {}).get("last_step")
        plans.append(
            {
                "product": products[snap.reference.parent.id],
                "status": status,
                "step": (
                    step if isinstance(step, str) and TOOL_ID.fullmatch(step) else ""
                ),
            }
        )
    return events, plans


def managed_members(after):
    from ads_mcp.connections import crypto

    ref = members()
    query = ref.order_by("__name__")
    if after:
        query = query.start_after({"__name__": ref.document(after)})
    docs = list(query.limit(51).stream(timeout=5))
    result = []
    issues = {}
    try:
        cutoff = datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)
        for snap in (
            db()
            .collection("viks_admin_connection_checks")
            .where(filter=FieldFilter("failures", ">=", 2))
            .stream(timeout=3)
        ):
            info = snap.to_dict()
            if info.get("at") and info["at"] >= cutoff:
                owner, _, product = snap.id.partition("_")
                issues.setdefault(owner, []).append(
                    {
                        "google_ads": "Google Ads",
                        "gsc": "Search Console",
                        "ga4": "GA4",
                        "gtm": "GTM",
                    }.get(product, product.capitalize())
                )
    except Exception:
        issues = None
    for doc in docs[:50]:
        row = doc.to_dict()
        result.append(
            (
                doc.id,
                crypto().decrypt(row["email"].encode()).decode(),
                row.get("status", "missing"),
                (
                    ", ".join(sorted(issues.get(doc.id, [])))
                    if issues is not None
                    else "Kontroll otillgänglig"
                ),
            )
        )
    return result, docs[49].id if len(docs) > 50 else None


def member_connections(owner):
    from ads_mcp.connections import crypto

    row = (
        members()
        .document(owner)
        .get(field_paths=["email", "status", "rollout_role"], timeout=3)
        .to_dict()
    )
    if not row:
        raise WriteBlocked("Medlemmen hittades inte.")
    client = db()
    names = {
        google_grant.SERVICES[scope][1]: product
        for scope, product in GOOGLE_CONNECTIONS.items()
    }
    names.update(
        {
            "viks_snapchat_grants": ("snapchat", "Snapchat Ads"),
            "viks_meta_grants": ("meta", "Meta Ads"),
            "viks_linkedin_grants": ("linkedin", "LinkedIn Ads"),
        }
    )
    snapshots = {
        snap.reference.parent.id: snap
        for snap in client.get_all(
            [client.collection(name).document(owner) for name in names],
            field_paths=["disconnected", "expires_at", "delete_after"],
            timeout=5,
        )
    }
    connection_checks = client.collection("viks_admin_connection_checks")
    check_products = {
        "google_ads",
        "gtm",
        "linkedin",
        "ga4",
        "drive",
        "merchant",
        "gsc",
        "meta",
        "snapchat",
    }
    checks = {
        snap.id.removeprefix(f"{owner}_"): snap.to_dict() or {}
        for snap in client.get_all(
            [
                connection_checks.document(f"{owner}_{product}")
                for product in check_products
            ],
            field_paths=[
                "at",
                "read",
                "write_setup",
                "edit_grant_read_check",
                "last_ok",
                "failures",
            ],
            timeout=5,
        )
    }
    now = datetime.now(timezone.utc)
    data = []
    for name, (product, label) in names.items():
        snap = snapshots.get(name)
        grant = (snap.to_dict() or {}) if snap else {}
        saved = bool(snap and snap.exists and not grant.get("disconnected"))
        expires = None
        if (
            saved
            and product == "linkedin"
            and type(grant.get("expires_at")) in (float, int)
        ):
            expires = datetime.fromtimestamp(grant["expires_at"], timezone.utc)
        elif (
            saved
            and product in ("meta", "snapchat")
            and isinstance(grant.get("delete_after"), datetime)
        ):
            expires = grant["delete_after"] - timedelta(
                days=1 if product == "meta" else 0
            )
        status = "Sparad anslutning" if saved else "Ingen sparad anslutning"
        if expires and expires <= now + timedelta(minutes=1):
            status = "Behöver förnyas"
        check = checks.get("gtm" if product == "gtm_edit" else product, {})
        checked_at = check.get("at")
        updated_at = snap.update_time if snap and snap.exists else None
        if (
            not isinstance(checked_at, datetime)
            or now - checked_at >= timedelta(days=RETENTION_DAYS)
            or (updated_at and checked_at < updated_at)
        ):
            check = {}
        read_key = "edit_grant_read_check" if product == "gtm_edit" else "read"
        if saved and check.get(read_key) == "reconnect_required":
            status = "Behöver förnyas"
        data.append(
            {
                "product": label,
                "status": status,
                "expires": expires,
                "read": SIGNALS.get(check.get(read_key), ""),
                "write": (
                    SIGNALS.get(check.get("write_setup"), "")
                    if product != "gtm_edit"
                    else ""
                ),
                "checked_at": check.get("at"),
                "last_ok": (
                    check["last_ok"]
                    if product != "gtm_edit"
                    and isinstance(check.get("last_ok"), datetime)
                    and now - check["last_ok"] < timedelta(days=RETENTION_DAYS)
                    else None
                ),
                "failures": check.get("failures", 0) if product != "gtm_edit" else 0,
            }
        )
    return {
        "email": crypto().decrypt(row["email"].encode()).decode(),
        "status": row.get("status", "missing"),
        "role": row.get("rollout_role", "member"),
        "connections": data,
    }


def audit_log():
    from ads_mcp.connections import crypto

    since = datetime.now(timezone.utc) - timedelta(days=90)
    records = []
    for doc in (
        db()
        .collection("viks_admin_audit")
        .where(filter=FieldFilter("at", ">=", since))
        .order_by("at", direction="DESCENDING")
        .limit(50)
        .stream(timeout=5)
    ):
        data = doc.to_dict()
        try:
            actor = crypto().decrypt(data.pop("actor_email").encode()).decode()
        except (InvalidToken, ValueError, KeyError):
            actor = "Administratör"
        records.append({**data, "actor_name": actor})
    return records
