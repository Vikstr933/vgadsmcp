"""Shared navigation and page layout for the Viks administration."""

from html import escape
from urllib.parse import urlencode

HOME = "/admin"
MEMBERS = "/admin/medlemmar"
ACTIVITY = "/admin/aktivitet"
SUPPORT = "/admin/felsokning"
TOOLS = "/admin/verktyg"
AUDIT = "/admin/andringar"

SECTIONS = {
    HOME: ("Översikt", "", "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z"),
    MEMBERS: (
        "Medlemmar",
        "Granska ansökningar och se en medlems roll, anslutningar och användning.",
        "M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2 M13 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0 M22 21v-2a4 4 0 0 0-3-3.9 M16 3.2a4 4 0 0 1 0 7.6",
    ),
    SUPPORT: (
        "Felsökning",
        "Följ ett support-ID eller se vilka stopp som berör flest medlemmar.",
        "M3 12h4l3-7 4 14 3-7h4",
    ),
    TOOLS: (
        "Verktyg",
        "Se aktiv version och styr åtkomst till verktygen.",
        "M5 3v6m0 4v8 M12 3v11m0 4v3 M19 3v3m0 4v11 M2 9h6v4H2z M9 14h6v4H9z M16 6h6v4h-6z",
    ),
    AUDIT: (
        "Ändringshistorik",
        "Se vem som ändrade verktygsåtkomst eller pilotroller.",
        "M3 12a9 9 0 1 1 3 6.7 M3 6v6h6 M12 7v5l3 2",
    ),
}


def icon(path):
    return (
        '<span class="admin-icon" aria-hidden="true">'
        '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        f'stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="{SECTIONS[path][2]}"/>'
        "</svg></span>"
    )


def link(path, label, **query):
    dest = path + ("?" + urlencode(query) if query else "")
    return f'<a href="{escape(dest, quote=True)}">{escape(label)}</a>'


def landing():
    cards = "".join(
        f'<a class="admin-shortcut" href="{path}">{icon(path)}'
        f"<span><strong>{label}</strong><span>{description}</span></span>"
        '<span class="admin-arrow" aria-hidden="true">→</span></a>'
        for path, (label, description, _) in SECTIONS.items()
        if path != HOME
    )
    return f'<div class="admin-shortcuts">{cards}</div>'


def view(current, title, content, user, status=200):
    from ads_mcp.connections import page

    navigation = []
    for path, (label, _, _) in SECTIONS.items():
        current_page = ' aria-current="page"' if path == current else ""
        navigation.append(
            f'<a href="{path}"{current_page}>{icon(path)}<span>{label}</span></a>'
        )
    return page(
        '<div class="admin-frame">'
        '<nav class="admin-navigation" aria-label="Administration">'
        '<div class="admin-navigation__label">Administration</div>'
        + "".join(navigation)
        + '</nav><div class="admin-workspace">'
        f"<h1>{escape(title)}</h1>{content}</div></div>",
        status,
        title=title,
        user=user,
        landing=True,
        admin=True,
    )
