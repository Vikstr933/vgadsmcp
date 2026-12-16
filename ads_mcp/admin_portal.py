"""Administrator pages for Viks support, tool rollout and access."""

import asyncio
import hmac
import os
from collections import Counter, defaultdict
from datetime import datetime
from html import escape
from urllib.parse import urlencode

from starlette.concurrency import run_in_threadpool
from starlette.responses import RedirectResponse

from ads_mcp import activity, admin_layout, admin_state as state, membership, runtime
from ads_mcp.activity import PRODUCT_NAMES, STOCKHOLM, is_admin
from ads_mcp.admin_layout import AUDIT, MEMBERS, SUPPORT, TOOLS, link
from ads_mcp.linkedin_auth import config
from ads_mcp.membership import STATUS_LABELS, posted
from ads_mcp.product_icons import PRODUCTS, product_icon
from ads_mcp.support_diagnostics import KINDS, safe_details
from ads_mcp.write_policy import WriteBlocked

ACCESS = "/admin/behorigheter"
NAVIGATION = {
    SUPPORT: "Felsökning",
    TOOLS: "Verktyg och utrullning",
    ACCESS: "Medlemmar",
    AUDIT: "Ändringshistorik",
}
PRODUCT_KEYS = {label: key for key, (label, _, _) in PRODUCTS.items()}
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


def table(headers, rows, *, label, empty="Inga poster att visa.", table_class=""):
    if not rows:
        return f"<p>{escape(empty)}</p>"
    size = " admin-table--wide" if len(headers) >= 5 else ""
    variant = f" {table_class}" if table_class else ""
    return (
        f'<div class="table-wrap" tabindex="0" role="region" aria-label="{escape(label, quote=True)}">'
        f'<table class="admin-table{size}{variant}"><thead><tr>'
        + "".join(f'<th scope="col">{escape(title)}</th>' for title in headers)
        + "</tr></thead><tbody>"
        + "".join(
            "<tr>" + "".join(f"<td>{value}</td>" for value in row) + "</tr>"
            for row in rows
        )
        + "</tbody></table></div>"
    )


def panel(title, content):
    return f'<section class="admin-surface"><h2>{escape(title)}</h2>{content}</section>'


def proof(request, user, target, previous, *, action=None):
    from ads_mcp.connections import SESSION

    secret = config(storage_only=True)["encryption"]
    message = "\n".join(
        (
            "viks-admin-v1",
            action or request.url.path,
            user["owner"],
            request.cookies.get(SESSION, ""),
            target,
            previous,
        )
    )
    return hmac.digest(secret.encode(), message.encode(), "sha256").hex()


def setting_form(request, user, target, before, choices, *, action=None):
    fields = {
        "target": target,
        "previous": before,
        "proof": proof(request, user, target, before, action=action),
    }
    hidden = "".join(
        f'<input type="hidden" name="{key}" value="{escape(value, quote=True)}">'
        for key, value in fields.items()
    )
    options = "".join(
        f'<option value="{value}"{" selected" if value == before else ""}>{escape(label)}</option>'
        for value, label in choices.items()
    )
    form_action = f' action="{action}"' if action else ""
    label = (
        ""
        if action == ACCESS
        else f' aria-label="Åtkomst för {escape(target, quote=True)}"'
    )
    select = f'<select name="value"{label}>{options}</select>'
    control = f"<label>Pilotroll {select}</label>" if action == ACCESS else select
    return (
        f'<form method="post" class="admin-setting"{form_action}>'
        + hidden
        + control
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


def technical_text(value):
    return text(value).replace("_", "_<wbr>").replace(":", ":<wbr>").replace(".", ".<wbr>")


def support_timestamp(value):
    return " ".join(
        f'<span class="admin-support-time">{text(part)}</span>'
        for part in timestamp(value).split()
    )


def support_id_link(identifier):
    dest = f"{SUPPORT}?{urlencode({'id': identifier})}"
    return (
        f'<a class="admin-support-id" href="{escape(dest, quote=True)}">'
        f'{text(identifier[:16])}<wbr>{text(identifier[16:])}</a>'
    )


def reason_markup(label, indicators):
    return text(label) + "".join(
        f'<small class="admin-support-code">{technical_text(code)}</small>'
        for code in indicators
    )


def diagnostic_cell(item):
    diagnostic = safe_details(item)
    parts = []
    if field := diagnostic.get("provider_field"):
        parts.append(f"<small>Fält {technical_text(field)}</small>")
    if reference := diagnostic.get("provider_request_id"):
        parts.append(
            '<small>Plattformens referens'
            f'<span class="admin-support-code">{technical_text(reference)}</span></small>'
        )
    return reason_markup(*reason_parts(item)) + "".join(parts)


def run_rows(rows):
    return [
        (
            support_timestamp(item.get("at")),
            text(PRODUCT_NAMES.get(item.get("product"))),
            technical_text(item.get("tool")),
            diagnostic_cell(item),
            text(item.get("release")),
            text(item.get("duration_ms")),
            support_id_link(identifier),
            (
                support_id_link(item["plan_id"])
                if item.get("plan_id")
                else "—"
            ),
            technical_text(", ".join(item.get("fields", []))),
        )
        for identifier, item in rows
    ]


def reason_parts(item):
    diagnostic = safe_details(item)
    label = KINDS.get(diagnostic.get("diagnostic_kind")) or LABELS.get(item.get("status"), "Okänt utfall")
    indicators = []
    code = item.get("http_code")
    if type(code) is int and 400 <= code <= 599:
        indicators.append(f"HTTP {code}")
    indicators.extend(diagnostic.get("provider_codes", []))
    return label, tuple(indicators)


def reason_label(item):
    label, indicators = reason_parts(item)
    return f"{label} ({' · '.join(indicators)})" if indicators else label


async def dashboard():
    today = datetime.now(STOCKHOLM).date()
    usage, runs, pending = await asyncio.gather(
        run_in_threadpool(activity.activity_summary, today, dashboard=True),
        run_in_threadpool(state.recent_runs),
        run_in_threadpool(membership.application_list),
        return_exceptions=True,
    )
    unavailable = "Kunde inte hämtas"
    members = calls = stops = applications = "—"
    products = problems = f"<p>{unavailable} just nu.</p>"
    if isinstance(usage, list):
        members = sum(item["calls"] > 0 for item in usage)
        calls = sum(item["calls"] for item in usage)
        totals = Counter()
        for item in usage:
            totals.update(item["products"])
        products = (
            activity.product_summary_html(+totals, calls)
            if calls else "<p>Inga anrop under perioden.</p>"
        )
    if isinstance(runs, list):
        stops = "150+" if len(runs) == 150 else len(runs)
        reasons = Counter(reason_label(item) for _, item in runs)
        problems = table(
            ("Orsak", "Antal"),
            [(text(reason), str(count)) for reason, count in reasons.most_common(5)],
            label="Vanligaste stoppen",
            empty="Inga registrerade stopp under veckan.",
        )
        if len(runs) == 150:
            problems += "<p>Visar de 150 senaste stoppen.</p>"
    if isinstance(pending, list):
        applications = len(pending)
    period = f"{activity.DAYS} dagar"
    metrics = [
        ("Aktiva användare", members, period, activity.PATH),
        ("Verktygsanrop", calls, period, activity.PATH),
        ("Stopp", stops, "7 dagar", SUPPORT),
        ("Ansökningar", applications, "Väntar på beslut", MEMBERS),
    ]
    cards = "".join(
        f'<a href="{path}"><span>{label}</span><strong>{value}</strong>'
        f'<small>{caption if value != "—" else unavailable}</small></a>'
        for label, value, caption, path in metrics
    )
    return (
        f'<div class="admin-metrics">{cards}</div>'
        + '<div class="admin-insights">'
        + panel("Vanligaste stoppen · 7 dagar", problems + link(SUPPORT, "Öppna felsökning"))
        + panel(f"Användning · {period}", products + link(activity.PATH, "Jämför användare"))
        + "</div>"
    )


async def support_page(request):
    identifier = (request.query_params.get("id") or "").strip().lower()
    tool_filter = request.query_params.get("verktyg", "")
    if tool_filter and not state.TOOL_ID.fullmatch(tool_filter):
        raise WriteBlocked("Ange ett giltigt verktygsnamn.")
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
            overview = panel(
                "Förslag",
                table(
                    ("Produkt", "Status", "Senaste sparade steg"),
                    [
                        (
                            text(plan["product"]),
                            text(LABELS.get(plan["status"], plan["status"])),
                            text(plan["step"]),
                        )
                        for plan in plans
                    ],
                    label="Förslag",
                ),
            )
        title = "Händelser för sökningen"
    else:
        runs = await run_in_threadpool(state.recent_runs)
        if tool_filter:
            runs = [(identifier, item) for identifier, item in runs if item.get("tool") == tool_filter]
        counts = Counter()
        affected = defaultdict(set)
        for _, item in runs:
            key = item.get("tool"), reason_parts(item)
            counts[key] += 1
            if item.get("member"):
                affected[key].add(item["member"])
        def tool_link(name):
            if isinstance(name, str) and state.TOOL_ID.fullmatch(name):
                dest = f"{SUPPORT}?{urlencode({'verktyg': name})}"
                return f'<a href="{escape(dest, quote=True)}">{technical_text(name)}</a>'
            return text(name)

        overview = panel(
            "Vanligaste stoppen",
            table(
                ("Verktyg", "Orsak", "Händelser", "Berörda medlemmar"),
                [
                    (tool_link(key[0]), reason_markup(*key[1]), str(total), str(len(affected[key])))
                    for key, total in counts.most_common(10)
                ],
                label="Vanligaste stoppen",
                table_class="admin-support-table",
            ),
        )
        title = "Senaste stopphändelser"
        if tool_filter:
            title = f"Stopp för {tool_filter}"
    return (
        "<p>Översikten visar upp till 150 stopphändelser från de senaste sju dagarna. "
        "Välj ett verktyg för att se dess händelser och tillgängliga felkoder. "
        "Äldre poster kan sakna leverantörskod.</p>"
        + (f"<p>{link(SUPPORT, 'Visa alla verktyg')}</p>" if tool_filter else "")
        + search
        + overview
        + panel(
            title,
            table(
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
                label=title,
                table_class="admin-support-table admin-support-runs",
            ),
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
                f'<strong>{text(name)}</strong><small>{text(namespace)}</small>',
                f'<small>Upptäckt {timestamp(first_seen.get(name))}</small>'
                f'<small>Ändrad {timestamp(rule.get("updated_at"))}</small>',
                controls,
            )
        )
    release = text(runtime.RELEASE)
    revision = text(os.getenv("K_REVISION"))
    return (
        f"<p>Version <strong>{release}</strong> · {len(mounted)} verktyg</p>"
        f"<details><summary>Om version och åtkomst</summary><p>Cloud Run-revision {revision}</p>"
        "<p>Ändringar gäller inom cirka fem sekunder. Du kan behöva uppdatera verktygslistan i din klient.</p></details>"
        '<section class="admin-surface"><form method="get" class="admin-filter">'
        '<label>Verktyg eller kategori '
        f'<input type="search" name="q" value="{escape(query, quote=True)}" maxlength="120"></label>'
        '<button type="submit">Filtrera</button>'
        + (link(TOOLS, "Rensa filter") if query else "")
        + f'</form><small>Visar {len(rows)} av {len(mounted)} verktyg</small>'
        + table(
            ("Verktyg", "Historik", "Åtkomst"),
            rows,
            label="MCP-verktyg",
            empty="Inga verktyg matchar filtret.",
        )
        + "</section>"
    )


def status_badge(status):
    tone = {"active": "good", "pending": "warning", "declined": "warning"}.get(
        status, "neutral"
    )
    return f'<span class="channel-state channel-state--{tone} admin-status">{text(STATUS_LABELS.get(status, "Okänd"))}</span>'


def admin_badge(email):
    if activity.admin_email(email):
        return ' <span class="channel-state channel-state--good admin-status">Administratör</span>'
    return ""


def review_form(owner):
    return (
        f'<form method="post" action="{MEMBERS}" class="admin-actions">'
        f'<input type="hidden" name="id" value="{escape(owner, quote=True)}">'
        '<button name="decision" value="active">Godkänn ansökan</button>'
        '<button class="admin-secondary" name="decision" value="declined">Avslå</button></form>'
    )


async def member_workspace(request, user):
    owner = request.query_params.get("medlem")
    if owner:
        return await member_detail(request, user, owner)
    after = request.query_params.get("efter", "")
    if after and not state.MEMBER_ID.fullmatch(after):
        raise WriteBlocked("Ogiltig sidmarkör.")
    people, next_page = await run_in_threadpool(state.managed_members, after)
    applications = await run_in_threadpool(membership.application_list)
    review_rows = "".join(
        f"<li>{link(MEMBERS, email, medlem=owner)}{review_form(owner)}</li>"
        for email, owner in applications
    )
    reviews = (
        f'<ul class="admin-review-list" role="list">{review_rows}</ul>'
        if review_rows
        else "<p>Inga väntande ansökningar.</p>"
    )
    member_rows = [
        (
            link(MEMBERS, email, medlem=owner),
            status_badge(status) + admin_badge(email),
            text(issues[0] if issues and issues[0] else "–"),
        )
        for owner, email, status, *issues in people
    ]
    member_table = table(
        ("Google-konto", "Status", "Upprepade läsproblem"),
        member_rows,
        label="Medlemmar",
        empty="Inga medlemmar att visa.",
    )
    if next_page:
        member_table += f"<p>{link(MEMBERS, 'Nästa sida', efter=next_page)}</p>"
    return admin_layout.view(
        MEMBERS,
        "Medlemmar",
        "<p>Öppna en medlem för att se anslutningar, pilotroll och användning.</p>"
        + panel("Väntande ansökningar", reviews)
        + '<section class="admin-surface"><div class="admin-heading"><h2>Alla medlemmar</h2>'
        + link(activity.PATH, "Jämför användning")
        + f"</div>{member_table}</section>",
        user,
    )


async def member_detail(request, user, owner):
    if not state.MEMBER_ID.fullmatch(owner):
        raise WriteBlocked("Medlemmen hittades inte.")
    member = await run_in_threadpool(state.member_connections, owner)
    role = member["role"]
    role_controls = f'<p>{status_badge(member["status"])}{admin_badge(member["email"])}</p>'
    if member["status"] == "active" and activity.admin_email(member["email"]):
        role_controls += "<p>Tillgång till pilotverktyg ingår för administratörer.</p>"
    elif member["status"] == "active":
        role_controls += setting_form(
            request, user, owner, role, {"member": "Nej", "pilot": "Ja"}, action=ACCESS
        )
        role_controls += "<p>Pilotrollen ger tillgång till testfunktioner. Administratörsbehörigheten styrs separat.</p>"
    elif member["status"] == "pending":
        role_controls += review_form(owner)
    rows = []
    for item in member["connections"]:
        label = item["product"]
        key = PRODUCT_KEYS.get(label)
        name = (product_icon(key) if key else "") + text(label)
        tone = {
            "Sparad anslutning": (
                "good" if item["read"] == state.SIGNALS["reachable"] else "neutral"
            ),
            "Behöver förnyas": "warning",
        }.get(item["status"], "neutral")
        rows.append(
            (
                f'<div>{name}</div>'
                f'<span class="channel-state channel-state--{tone} admin-status">{text(item["status"])}</span>'
                + (f'<small>Utgår {timestamp(item["expires"])}</small>' if item["expires"] else ""),
                text(item["read"])
                + f'<small>Kontrollerad {timestamp(item["checked_at"])}</small>'
                + f'<small>Senast lyckad {timestamp(item.get("last_ok"))}</small>',
                text(item["write"]),
                text(item.get("failures")),
            )
        )
    connections = (
        "<p>Den senaste kontrollen kan avse ett särskilt kundkonto.</p>"
        + table(
            ("Produkt", "Senaste lästest", "Skrivkontroll", "Problem i följd"),
            rows,
            label="Anslutningar",
        )
    )
    today = datetime.now(STOCKHOLM).date()
    try:
        items = await run_in_threadpool(activity.activity_summary, today, owner)
    except Exception:
        usage = "<p>Statistiken kunde inte hämtas just nu.</p>"
    else:
        usage = activity.member_activity(today, items[0] if items else None)
    return admin_layout.view(
        MEMBERS,
        member["email"],
        f'<p>{link(MEMBERS, "Alla medlemmar")}</p>'
        + panel("Åtkomst", role_controls)
        + panel("Anslutningar", connections)
        + panel("Användning", usage),
        user,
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
                    else link(MEMBERS, "Medlem", medlem=target)
                ),
                text(choices.get(item["before"])),
                text(choices.get(item["after"])),
            )
        )
    return (
        "<p>De senaste ändringarna av verktygsåtkomst och pilotroller under 90 dagar.</p>"
        + '<section class="admin-surface">'
        + table(
            ("Tid", "Ändrad av", "Verktyg eller medlem", "Före", "Efter"),
            rows,
            label="Ändringshistorik",
        )
        + "</section>"
    )


def register_admin_portal(mcp, mounted):
    from ads_mcp.connections import page, session

    async def portal(request):
        path = request.url.path
        title = NAVIGATION[path]
        current = MEMBERS if path == ACCESS else path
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
                if request.method == "POST":
                    owner, before, value = await change_form(request, user)
                    await run_in_threadpool(
                        state.change_role, owner, before, value, user
                    )
                    return RedirectResponse(
                        MEMBERS + "?" + urlencode({"medlem": owner}), 303
                    )
                return await member_workspace(request, user)
            else:
                content = await audit_page()
            return (
                content
                if isinstance(content, RedirectResponse)
                else admin_layout.view(current, title, content, user)
            )
        except WriteBlocked as exc:
            return admin_layout.view(current, title, f"<p>{text(exc)}</p>", user, 409)
        except Exception:
            if is_admin(user):
                return admin_layout.view(
                    current,
                    title,
                    "<p>Administrationen kunde inte hämtas just nu.</p>",
                    user,
                    503,
                )
            return page(
                "<p>Administrationen kunde inte hämtas just nu.</p>",
                503,
                title=title,
                user=user,
            )

    for path in NAVIGATION:
        methods = ["GET", "POST"] if path in {TOOLS, ACCESS} else ["GET"]
        mcp.custom_route(path, methods=methods)(portal)
