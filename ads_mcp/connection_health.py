"""Shared read diagnostics. Never store provider payloads or customer identifiers."""

from ads_mcp import google_grant
from ads_mcp.write_policy import WriteBlocked

LABELS = {
    "reachable": ("Läsning verifierad", "good"),
    "not_connected": ("Ej ansluten", "neutral"),
    "limited": ("Begränsad åtkomst", "warning"),
    "reconnect_required": ("Förnya åtkomst", "warning"),
    "access_failed": ("Åtkomst nekad", "warning"),
    "unavailable": ("Kontrollen misslyckades", "error"),
    "unchecked": ("Ej kontrollerad", "neutral"),
}


def signal(read):
    result = read.get("result")
    if result == "reachable":
        if any(
            read.get(k) is False for k in ("has_accounts", "has_visible_accounts")
        ) or any(
            read.get(k) == 0
            for k in ("direct_account_count", "account_count_on_first_page")
        ):
            return "limited"
        return result
    return result if result in LABELS else "unavailable"


def guidance(product, checks):
    state = signal(checks["read"])
    steps = []
    if state in ("reconnect_required", "not_connected"):
        steps.append("Anslut produkten i Min översikt och testa igen.")
    elif state in ("limited", "access_failed"):
        steps.append(
            "Kontrollera vald identitet och kontoroll. Skilj saknad åtkomst från tomma rapporter."
        )
        if product == "google_ads":
            steps.append("Testa kund-ID tillsammans med rätt förvaltarkonto (MCC).")
    elif state != "reachable":
        steps.append(
            "Läs felkoden och försök igen. Gör inga ändringar vid oklar åtkomst."
        )
    if product == "meta" and state == "reachable":
        role = checks.get("write_setup", {}).get("result")
        if role == "target_required":
            steps.append(
                "Testa igen med meta_account_id för att kontrollera annonsrollen."
            )
        elif role == "ads_management_missing":
            steps.append("Förnya Meta med behörighet att hantera annonser.")
        elif role != "account_role_visible":
            steps.append(
                "Kontrollera Viks skrivläge och annonsrollen i Meta innan förhandsgranskning."
            )
        if checks.get("pending_change", {}).get("status") == "unknown":
            steps.append(
                "Kontrollen av kontolås misslyckades. Kontrollera tidigare förslag före ändring."
            )
        elif checks.get("pending_change"):
            steps.append(
                "Stäm av föregående förslag före en ny ändring. Upprepa aldrig en osäker skrivning."
            )
        steps.append(
            "Använd meta_ads_diagnose_delivery för leveransfel. Validera annonstypen via förhandsgranskning och invänta godkännande före ändring."
        )
    elif product == "snapchat" and state == "reachable":
        setup = checks.get("write_setup", {}).get("result")
        if setup == "blocked":
            steps.append(
                "Kontot är spärrat. Kontrollera förslagets status och använd snapchat_reconcile_plan för en osäker ändring."
            )
        elif setup == "target_required":
            steps.append("Ange snapchat_account_id för att kontrollera kontot.")
        elif setup != "configured":
            steps.append(
                "Kontrollera skrivläge, godkännandeflöde och lagring innan ändringar."
            )
        else:
            steps.append(
                "Förhandsgranska och invänta godkännande i Viks. Stäm av osäkra ändringar utan att köra om dem."
            )
    elif checks.get("write_setup", {}).get("result") == "policy_missing":
        steps.append("Kontrollera Viks skrivpolicy för det valda kontot.")
    return {**checks, "connection_state": state, "next_steps": steps}


def google_inventory(owner, scope):
    from google.auth.transport.requests import AuthorizedSession

    # Return only values needed for selection, not the full provider response.
    if scope == google_grant.GSC_READ:
        url = "https://www.googleapis.com/webmasters/v3/sites"
        params = {"fields": "siteEntry(siteUrl,permissionLevel)"}
    elif scope == google_grant.GA4_READ:
        url = "https://analyticsadmin.googleapis.com/v1beta/accountSummaries"
        params = {"pageSize": 200}
    else:
        raise WriteBlocked("Okänd produkt.")
    items = []
    with AuthorizedSession(
        google_grant.credentials(owner, scope), refresh_timeout=8
    ) as client:
        for _ in range(5):
            response = client.get(url, params=params, timeout=9)
            if response.status_code in (401, 403):
                return {
                    "result": (
                        "reconnect_required"
                        if response.status_code == 401
                        else "access_failed"
                    )
                }, []
            if response.status_code != 200:
                raise WriteBlocked("Kunde inte läsa Google-konton.")
            data = response.json()
            if scope == google_grant.GSC_READ:
                items.extend(
                    str(site["siteUrl"])
                    for site in data.get("siteEntry", [])
                    if site.get("permissionLevel") != "siteUnverifiedUser"
                )
            else:
                for account in data.get("accountSummaries", []):
                    for prop in account.get("propertySummaries", []):
                        items.append(
                            f"{prop.get('displayName','')} · {prop['property'].split('/')[-1]}"
                        )
            cursor = data.get("nextPageToken")
            if not cursor:
                break
            params["pageToken"] = cursor
    return {
        "result": "reachable",
        "has_visible_accounts": bool(items),
        "partial": bool(cursor),
    }, items
