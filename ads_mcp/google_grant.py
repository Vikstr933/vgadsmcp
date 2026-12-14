"""Separate, encrypted Google service grants bound to the Viks member."""

import json
import os
from datetime import datetime, timedelta, timezone

from google.oauth2.credentials import Credentials
from ads_mcp.write_policy import WriteBlocked

ADS = "https://www.googleapis.com/auth/adwords"


GTM_READ = "https://www.googleapis.com/auth/tagmanager.readonly"
GTM_EDIT = "https://www.googleapis.com/auth/tagmanager.edit.containers"
GTM_VERSION_PREVIEW = "https://www.googleapis.com/auth/tagmanager.edit.containerversions"
GTM_PUBLISH = "https://www.googleapis.com/auth/tagmanager.publish"
DRIVE_READ = "https://www.googleapis.com/auth/drive.readonly"
GA4_READ = "https://www.googleapis.com/auth/analytics.readonly"
GSC_READ = "https://www.googleapis.com/auth/webmasters.readonly"
MERCHANT = "https://www.googleapis.com/auth/content"
MERCHANT_SHEETS = "https://www.googleapis.com/auth/spreadsheets"
SERVICES = {
    MERCHANT: ("Merchant Center", "viks_merchant_grants"),
    MERCHANT_SHEETS: (
        "Google Sheets för Merchant Center",
        "viks_merchant_sheets_grants",
    ),
    DRIVE_READ: ("Google Drive", "viks_drive_grants"),
    GA4_READ: ("Google Analytics 4", "viks_ga4_grants"),
    GSC_READ: ("Google Search Console", "viks_gsc_grants"),
    ADS: ("Google Ads", "viks_google_ads_grants"),
    GTM_READ: ("Google Tag Manager", "viks_gtm_grants"),
    GTM_EDIT: ("Google Tag Manager – utkast", "viks_gtm_edit_grants"),
    GTM_VERSION_PREVIEW: ("Google Tag Manager – validering", "viks_gtm_preview_grants"),
    GTM_PUBLISH: ("Google Tag Manager – publicering", "viks_gtm_publish_grants"),
}


class GrantMissing(WriteBlocked):
    """The member has not authorized this Google service."""


def grant_ref(owner, scope=ADS):
    from ads_mcp.linkedin_auth import connection_store

    return connection_store().client.collection(SERVICES[scope][1]).document(owner)


def save(owner, response, scope=ADS):
    from ads_mcp.connections import crypto

    refresh = response.get("refresh_token")
    if scope not in response.get("scope", "").split() or not refresh:
        raise WriteBlocked(f"{SERVICES[scope][0]} behöver ett nytt godkännande.")
    data = {
        "access": response["access_token"],
        "refresh": refresh,
        "expiry": (
            datetime.now(timezone.utc) + timedelta(seconds=response["expires_in"])
        ).isoformat(),
    }
    record = {"encrypted": crypto().encrypt(json.dumps(data).encode()).decode()}
    if scope == GTM_READ:
        from ads_mcp.linkedin_auth import connection_store

        if GTM_EDIT not in response["scope"].split():
            raise WriteBlocked(
                "Godkänn både läsning och utkast när du ansluter GTM. Tidigare anslutning är oförändrad."
            )
        batch = connection_store().client.batch()
        for permission in (GTM_READ, GTM_EDIT):
            batch.set(grant_ref(owner, permission), record)
        batch.commit()
    else:
        grant_ref(owner, scope).set(record)


def disconnect(owner, scopes):
    from ads_mcp.linkedin_auth import connection_store

    batch = connection_store().client.batch()
    for scope in scopes:
        ref = grant_ref(owner, scope)
        if scope == ADS:
            # Older MCP sessions can carry their own Ads token.
            batch.set(ref, {"disconnected": True})
        else:
            batch.delete(ref)
    batch.commit()


def credentials(owner, scope=ADS, *, legacy_token=None):
    from ads_mcp.connections import crypto

    record = grant_ref(owner, scope).get().to_dict()
    if not record and legacy_token and scope == ADS:
        return Credentials(token=legacy_token)
    if not record or record.get("disconnected"):
        raise GrantMissing(
            f"Anslut {SERVICES[scope][0]} på https://app.viksannonsverktyg.se/mitt-konto."
        )
    data = json.loads(crypto().decrypt(record["encrypted"].encode()))
    return Credentials(
        token=data["access"],
        refresh_token=data["refresh"],
        expiry=datetime.fromisoformat(data["expiry"])
        .astimezone(timezone.utc)
        .replace(tzinfo=None),
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.environ["GOOGLE_ADS_MCP_OAUTH_CLIENT_ID"],
        client_secret=os.environ["GOOGLE_ADS_MCP_OAUTH_CLIENT_SECRET"],
    )
