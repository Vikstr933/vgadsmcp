"""Read-only Google product sessions and member-selected Drive folders."""

import re
from contextlib import contextmanager

from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from requests.exceptions import RequestException

from ads_mcp import google_grant
from ads_mcp.write_policy import WriteBlocked

DRIVE = "https://www.googleapis.com/drive/v3/files"
FOLDER = "application/vnd.google-apps.folder"
FILE_ID = r"[A-Za-z0-9_-]{1,200}"
FILE_FIELDS = "id,name,mimeType,parents,trashed,driveId,size,modifiedTime,imageMediaMetadata(width,height)"


@contextmanager
def google_session(owner, scope):
    try:
        with AuthorizedSession(
            google_grant.credentials(owner, scope), refresh_timeout=12
        ) as client:
            yield client
    except (GoogleAuthError, RequestException):
        raise WriteBlocked(
            "Google kunde inte nås. Kontrollera anslutningen i Min översikt."
        ) from None


DISABLED = {"SERVICE_DISABLED", "accessNotConfigured"}
SCOPE = {"ACCESS_TOKEN_SCOPE_INSUFFICIENT", "insufficientPermissions"}
SAFE_REASON = re.compile(r"[A-Za-z0-9_]{1,100}")
SAFE_SERVICE = re.compile(r"[a-z0-9.-]{1,100}\.googleapis\.com")


def error_reason(response):
    """Read Google's machine-readable reason and API name, never free text."""
    try:
        error = response.json().get("error") or {}
    except (ValueError, AttributeError):
        return "", ""
    reason = service = ""
    for detail in error.get("details") or []:
        if not isinstance(detail, dict):
            continue
        if detail.get("@type") == "type.googleapis.com/google.rpc.ErrorInfo":
            reason = str(detail.get("reason", ""))
            service = str((detail.get("metadata") or {}).get("service", ""))
            break
    if not reason:
        legacy = error.get("errors") or [{}]
        if isinstance(legacy[0], dict):
            reason = str(legacy[0].get("reason", ""))
    return (
        reason if SAFE_REASON.fullmatch(reason) else "",
        service if SAFE_SERVICE.fullmatch(service) else "",
    )


def checked(response):
    if response.status_code == 200:
        return response.json()
    reason, service = error_reason(response)
    message = f"Google returnerade HTTP {response.status_code}"
    if reason:
        message += f" ({reason})"
    if reason in DISABLED:
        guidance = (
            f"{service or 'API:et'} är inte aktiverat i Viks Google Cloud-projekt."
        )
    elif reason in SCOPE:
        guidance = (
            "Inloggningen saknar behörigheten. Välj Förnya läsåtkomst i Min översikt "
            "och kryssa i alla rutor hos Google."
        )
    elif response.status_code == 404 or reason == "notFound":
        guidance = "Det inloggade Google-kontot har inte åtkomst till objektet."
    else:
        guidance = "Kontrollera API och läsåtkomst."
    raise WriteBlocked(f"{message}. {guidance}")


def folders(owner):
    return google_grant.grant_ref(owner, google_grant.DRIVE_READ).collection(
        "folders"
    )


def folder_id(link):
    match = re.fullmatch(
        r"https://drive\.google\.com/drive/(?:u/\d+/)?folders/("
        + FILE_ID
        + r")/?(?:\?[^#\s]*)?",
        link,
    )
    if not match:
        raise WriteBlocked("Ange en mapplänk från drive.google.com.")
    return match[1]


def metadata(client, file_id):
    if not re.fullmatch(FILE_ID, file_id):
        raise WriteBlocked("Ogiltigt Drive-ID.")
    data = checked(
        client.get(
            f"{DRIVE}/{file_id}",
            params={"supportsAllDrives": "true", "fields": FILE_FIELDS},
            timeout=15,
        )
    )
    if data.get("trashed") or data.get("id") != file_id:
        raise WriteBlocked("Drive-objektet är inte tillgängligt.")
    return data


def link_folder(owner, link):
    root = folder_id(link.strip())
    with google_session(owner, google_grant.DRIVE_READ) as client:
        data = metadata(client, root)
    if data["mimeType"] != FOLDER:
        raise WriteBlocked("Välj en mapp i Drive.")
    folders(owner).document(root).set({"name": data["name"]})
    return {"root_id": root, "name": data["name"]}


def selected_folder(client, owner, root, subfolders):
    if (
        not re.fullmatch(FILE_ID, root)
        or not folders(owner).document(root).get().exists
    ):
        raise WriteBlocked(
            "Klistra in kundens Drive-mapplänk i chatten och be Viks koppla mappen."
        )
    current = metadata(client, root)
    for child_id in subfolders:
        child = metadata(client, child_id)
        if child["mimeType"] != FOLDER or current["id"] not in child.get(
            "parents", []
        ):
            raise WriteBlocked("Undermappen ligger utanför den valda sökvägen.")
        current = child
    return current
