"""Administrator pages for Viks support, tool rollout and access."""

import hmac
import os
from collections import Counter, defaultdict
from datetime import datetime
from html import escape
from urllib.parse import urlencode

from starlette.concurrency import run_in_threadpool
from starlette.responses import RedirectResponse

from ads_mcp import admin_state as state, runtime
from ads_mcp.activity import PRODUCT_NAMES, STOCKHOLM, is_admin
from ads_mcp.linkedin_auth import config
from ads_mcp.membership import STATUS_LABELS, posted
from ads_mcp.write_policy import WriteBlocked

SUPPORT = "/admin/felsokning"
TOOLS = "/admin/verktyg"
ACCESS = "/admin/behorigheter"
AUDIT = "/admin/andringar"
NAVIGATION = {
    SUPPORT: "Felsökning",
    TOOLS: "Verktyg och utrullning",
    ACCESS: "Anslutningar och behörigheter",
    AUDIT: "Ändringshistorik",
}
LABELS = {
    **state.RESULTS,
    **STATUS_LABELS,
    "internal": "Serverfel",
    "tool_error": "Verktyget avvisade anropet",
    "approval": "Godkännande eller kontospärr",
    "access": "Anslutning eller behörighet",
    "provider": "Plattformens API avvisade anropet",
    "rollout": "Verktyget är inte tillgängligt för medlemmen",
    "pending_approval": "Väntar på godkännande",
    "approved": "Godkänd",
    "executing": "Pågår",
    "verified": "Verifierad",
}


def text(value):
    return escape(str(value)) if value is not None and value != "" else "—"


def timestamp(value):
    if not isinstance(value, datetime):
        return "—"
    return value.astimezone(STOCKHOLM).strftime("%Y-%m-%d %H:%M")


def link(path, label, **query):
    dest = path + ("?" + urlencode(query) if query else "")
    return f'<a href="{escape(dest, quote=True)}">{escape(label)}</a>'


def table(headers, rows):
    if not rows:
        return "<p>Inga poster att visa.</p>"
    return (
        '<div class="table-wrap"><table><thead><tr>'
        + "".join(f'<th scope="col">{escape(title)}</th>' for title in headers)
        + "</tr></thead><tbody>"
        + "".join(
            "<tr>" + "".join(f"<td>{value}</td>" for value in row) + "</tr>"
            for row in rows
        )
        + "</tbody></table></div>"
    )


def navigation(current):
    links = []
    for path, label in NAVIGATION.items():
        links.append(
            f'<strong aria-current="page">{escape(label)}</strong>'
            if path == current
            else link(path, label)
        )
    return (
        '<nav class="admin-links" aria-label="Administration">'
        + link("/admin", "Adminöversikt")
        + "".join(links)
        + "</nav>"
    )


def proof(request, user, target, previous):
    from ads_mcp.connections import SESSION

    secret = config(storage_only=True)["encryption"]
    message = "\n".join(
        (
            "viks-admin-v1",
            request.url.path,
            user["owner"],
            request.cookies.get(SESSION, ""),
            target,
            previous,
        )
    )
    return hmac.digest(secret.encode(), message.encode(), "sha256").hex()


def setting_form(request, user, target, before, choices):
    fields = {
        "target": target,
        "previous": before,
        "proof": proof(request, user, target, before),
    }
    hidden = "".join(
        f'<input type="hidden" name="{key}" value="{escape(value, quote=True)}">'
        for key, value in fields.items()
    )
    options = "".join(
        f'<option value="{value}"{" selected" if value == before else ""}>{escape(label)}</option>'
        for value, label in choices.items()
    )
    label = "Pilotroll" if request.url.path == ACCESS else f"Åtkomst för {target}"
    return (
        '<form method="post" class="admin-setting">'
        + hidden
        + f'<select name="value" aria-label="{escape(label, quote=True)}">{options}</select> '
        + '<button type="submit">Spara</button></form>'
    )


async def change_form(request, user):
    fields = await posted(request)
    if fields.keys() != {"target", "previous", "value", "proof"} or any(
        len(values) != 1 for values in fields.values()
    ):
        raise WriteBlocked("Ogiltigt formulär.")
    target, previous, value, supplied = (
        fields[name][0] for name in ("target", "previous", "value", "proof")
    )
    if not hmac.compare_digest(
        supplied.encode(), proof(request, user, target, previous).encode()
    ):
        raise WriteBlocked("Formuläret har gått ut. Ladda om sidan.")
    return target, previous, value


def run_rows(rows):
    return [
        (
            timestamp(item.get("at")),
            text(PRODUCT_NAMES.get(item.get("product"))),
            text(item.get("tool")),
            text(reason_label(item)),
            text(item.get("release")),
            text(item.get("duration_ms")),
            link(SUPPORT, identifier, id=identifier),
            (
                link(SUPPORT, item["plan_id"], id=item["plan_id"])
                if item.get("plan_id")
                else "—"
            ),
            text(", ".join(item.get("fields", []))),
        )
        for identifier, item in rows
    ]


def reason_label(item):
    label = LABELS.get(item.get("status"), "Okänt utfall")
    code = item.get("http_code")
    return f"{label} (HTTP {code})" if code else label


async def support_page(request):
    identifier = (request.query_params.get("id") or "").strip().lower()
    search = (
        '<form method="get" class="admin-filter"><label>Support-ID eller förslags-ID '
        f'<input name="id" maxlength="32" value="{escape(identifier, quote=True)}"></label> '
        '<button type="submit">Sök</button></form>'
    )
    if identifier and not state.SHORT_ID.fullmatch(identifier):
        raise WriteBlocked(
            "Ange ett fullständigt support-ID eller förslags-ID med 32 tecken."
        )
    overview = ""
    if identifier:
        runs, plans = await run_in_threadpool(state.lookup_run, identifier)
        if plans:
            overview = "<h2>Förslag</h2>" + table(
                ("Produkt", "Status", "Senaste sparade steg"),
                [
                    (
                        text(plan["product"]),
                        text(LABELS.get(plan["status"], plan["status"])),
                        text(plan["step"]),
                    )
                    for plan in plans
                ],
            )
        title = "Händelser för sökningen"
    else:
        runs = await run_in_threadpool(state.recent_runs)
        counts = Counter()
        affected = defaultdict(set)
        for _, item in runs:
            key = item.get("tool"), reason_label(item)
            counts[key] += 1
            if item.get("member"):
                affected[key].add(item["member"])
        overview = "<h2>Vanligaste stoppen</h2>" + table(
            ("Verktyg", "Orsak", "Händelser", "Berörda medlemmar"),
            [
                (text(key[0]), text(key[1]), str(total), str(len(affected[key])))
                for key, total in counts.most_common(10)
            ],
        )
        title = "Senaste stopphändelser"
    return (
        "<p>Sök i Viks utan att öppna medlemskontot eller annonskontot. Översikten visar upp till 150 stopphändelser från de senaste sju dagarna.</p>"
        + search
        + overview
        + f"<h2>{title}</h2>"
        + table(
            (
                "Tid",
                "Produkt",
                "Verktyg",
                "Utfall",
                "Version",
                "Tid i ms",
                "Support-ID",
                "Förslag",
                "Avvikande fält",
            ),
            run_rows(runs),
        )
    )


async def tools_page(request, user, mounted):
    if request.method == "POST":
        name, before, value = await change_form(request, user)
        await run_in_threadpool(state.change_tool, name, before, value, user, mounted)
        return RedirectResponse(TOOLS + "?" + urlencode({"q": name}), 303)
    query = (request.query_params.get("q") or "")[:120]
    rules = await run_in_threadpool(state.policies)
    first_seen = await run_in_threadpool(state.observe_catalog, tuple(sorted(mounted)))
    rows = []
    for name, namespace in sorted(mounted.items()):
        if (
            query.casefold() not in name.casefold()
            and query.casefold() not in namespace.casefold()
        ):
            continue
        rule = rules.get(name, {})
        mode = rule.get("mode", "all")
        controls = (
            "Ingår alltid"
            if name in state.PROTECTED
            else setting_form(request, user, name, mode, state.TOOLS)
        )
        rows.append(
            (
                text(name),
                text(namespace),
                text(state.TOOLS.get(mode)),
                timestamp(first_seen.get(name)),
                timestamp(rule.get("updated_at")),
                controls,
            )
        )
    release = text(runtime.RELEASE)
    revision = text(os.getenv("K_REVISION"))
    return (
        f"<p>Aktiv version <strong>{release}</strong> · Cloud Run-revision {revision} · {len(mounted)} monterade verktyg</p>"
        "<p>Styr vilka som får använda ett MCP-verktyg. En ändring slår igenom på servern inom cirka fem sekunder. En klient kan behöva hämta verktygslistan på nytt.</p>"
        '<form method="get" class="admin-filter"><label>Verktyg eller kategori '
        f'<input name="q" value="{escape(query, quote=True)}" maxlength="120"></label> '
        '<button type="submit">Filtrera</button></form>'
        + table(
            (
                "Verktyg",
                "Kategori",
                "Åtkomst",
                "Först sedd i Viks",
                "Åtkomst ändrad",
                "Ändra åtkomst",
            ),
            rows,
        )
    )


async def access_page(request, user):
    if request.method == "POST":
        owner, before, value = await change_form(request, user)
        await run_in_threadpool(state.change_role, owner, before, value, user)
        return RedirectResponse(ACCESS + "?" + urlencode({"medlem": owner}), 303)
    owner = request.query_params.get("medlem")
    if owner:
        if not state.MEMBER_ID.fullmatch(owner):
            raise WriteBlocked("Medlemmen hittades inte.")
        member = await run_in_threadpool(state.member_connections, owner)
        role = member["role"]
        rows = [
            (
                text(item["product"]),
                text(item["status"]),
                timestamp(item["expires"]),
                text(item["read"]),
                text(item["write"]),
                timestamp(item["checked_at"]),
            )
            for item in member["connections"]
        ]
        return f'<p>{link(ACCESS, "Alla medlemmar")}</p>' f'<h2>{text(member["email"])}</h2><p>{text(LABELS.get(member["status"]))} · {text(state.ROLES.get(role))}</p>' + (
            setting_form(request, user, owner, role, state.ROLES)
            if member["status"] == "active"
            else ""
        ) + "<h2>Anslutningar</h2><p>Tabellen visar sparade anslutningar och medlemmens senaste test per produkt. Testet kan avse ett särskilt kundkonto. Läs- och rollkontroller gäller åtkomst. Genomförda skrivningar verifieras i respektive förslag.</p>" + table(
            (
                "Produkt",
                "Anslutning",
                "Utgår",
                "Senaste lästest",
                "Skrivkontroll",
                "Kontrollerad",
            ),
            rows,
        )
    after = request.query_params.get("efter", "")
    if after and not state.MEMBER_ID.fullmatch(after):
        raise WriteBlocked("Ogiltig sidmarkör.")
    people, next_page = await run_in_threadpool(state.managed_members, after)
    rows = [
        (link(ACCESS, email, medlem=owner), text(LABELS.get(status)))
        for owner, email, status in people
    ]
    return (
        "<p>Öppna en medlem för att se anslutningsstatus och hantera medlemmens åtkomst till pilotverktyg.</p>"
        + table(("Medlem", "Medlemskap"), rows)
        + (f"<p>{link(ACCESS, 'Nästa sida', efter=next_page)}</p>" if next_page else "")
    )


async def audit_page():
    history = await run_in_threadpool(state.audit_log)
    rows = []
    for item in history:
        target = item["target"]
        tool = item["kind"] == "tool"
        choices = state.TOOLS if tool else state.ROLES
        rows.append(
            (
                timestamp(item["at"]),
                text(item["actor_name"]),
                (
                    link(TOOLS, target, q=target)
                    if tool
                    else link(ACCESS, "Medlem", medlem=target)
                ),
                text(choices.get(item["before"])),
                text(choices.get(item["after"])),
            )
        )
    return (
        "<p>De senaste ändringarna av verktygsåtkomst och pilotroller under 90 dagar.</p>"
        + table(("Tid", "Ändrad av", "Verktyg eller medlem", "Före", "Efter"), rows)
    )


def register_admin_portal(mcp, mounted):
    from ads_mcp.connections import page, session

    async def portal(request):
        path = request.url.path
        title = NAVIGATION[path]
        user = None
        try:
            user = await run_in_threadpool(session, request)
            if not user:
                return page(
                    "<p>Logga in med ditt administratörskonto.</p>"
                    + link("/anslutningar/google", "Fortsätt med Google", till=path),
                    401,
                    title=title,
                )
            if not is_admin(user):
                return page(
                    "<p>Ditt konto saknar administratörsbehörighet.</p>",
                    403,
                    title=title,
                    user=user,
                )
            if path == SUPPORT:
                content = await support_page(request)
            elif path == TOOLS:
                content = await tools_page(request, user, mounted)
            elif path == ACCESS:
                content = await access_page(request, user)
            else:
                content = await audit_page()
            return (
                content
                if isinstance(content, RedirectResponse)
                else page(
                    navigation(path) + content,
                    title=title,
                    user=user,
                )
            )
        except WriteBlocked as exc:
            return page(
                navigation(path) + f"<p>{text(exc)}</p>", 409, title=title, user=user
            )
        except Exception:
            return page(
                "<p>Administrationen kunde inte hämtas just nu.</p>",
                503,
                title=title,
                user=user,
            )

    for path in NAVIGATION:
        methods = ["GET", "POST"] if path in {TOOLS, ACCESS} else ["GET"]
        mcp.custom_route(path, methods=methods)(portal)
