"""Approve an exact text-cell correction in a Merchant-linked Google Sheet."""

import re
from contextlib import contextmanager
from decimal import Decimal
from typing import Literal
from urllib.parse import quote

from google.auth.exceptions import GoogleAuthError, RefreshError
from google.auth.transport.requests import AuthorizedSession
from pydantic import ValidationError
from requests.exceptions import RequestException

from ads_mcp import google_grant, merchant
from ads_mcp.write_policy import WriteBlocked

Attribute = Literal[
    "title",
    "description",
    "link",
    "image_link",
    "brand",
    "mpn",
    "gtin",
    "availability",
    "price",
]
BASE = "https://sheets.googleapis.com/v4/spreadsheets"
CONSENT_PATH = "/merchant/sheets/fortsatt"
CONSENT_TICKET = "merchant_sheet_consent"
PRICE = r"[0-9]{1,12}(?:\.[0-9]{1,6})? [A-Z]{3}"
AVAILABILITY = {"in_stock", "out_of_stock", "preorder", "backorder"}


class SheetsRejected(WriteBlocked):
    """Sheets returned a definite rejection of the request."""


class ConsentRequired(WriteBlocked):
    """The member needs to give Google Sheets consent for source edits."""


@contextmanager
def session(owner):
    try:
        credentials = google_grant.credentials(
            owner, google_grant.MERCHANT_SHEETS
        )
    except google_grant.GrantMissing:
        raise ConsentRequired(
            "Google behöver ditt godkännande för att öppna källans kalkylblad."
        ) from None
    with AuthorizedSession(
        credentials, refresh_timeout=12, max_refresh_attempts=0
    ) as client:
        yield client


def request(client, method, spreadsheet_id, suffix="", **kwargs):
    try:
        response = client.request(
            method,
            f"{BASE}/{spreadsheet_id}{suffix}",
            timeout=15,
            allow_redirects=False,
            **kwargs,
        )
    except RefreshError as exc:
        if exc.args and str(exc.args[0]).startswith("invalid_grant"):
            raise ConsentRequired(
                "Godkänn Sheets-åtkomsten på nytt hos Google."
            ) from None
        raise WriteBlocked(
            "Google kunde inte förnya Sheets-åtkomsten just nu."
        ) from None
    except (GoogleAuthError, RequestException):
        raise WriteBlocked(
            "Google Sheets kunde inte nås. Kontrollera anslutningen."
        ) from None
    if not 200 <= response.status_code < 300:
        reason, _ = merchant.google_error_details(response)
        if (
            response.status_code == 401
            or reason == "ACCESS_TOKEN_SCOPE_INSUFFICIENT"
        ):
            raise ConsentRequired(
                "Godkänn Sheets-åtkomsten på nytt hos Google."
            )
        if reason == "SERVICE_DISABLED":
            message = "Google Sheets API behöver aktiveras i Viks Google Cloud-projekt."
        elif response.status_code in {401, 403, 404}:
            message = "Kontrollera att det anslutna Google-kontot får redigera källans kalkylblad."
        else:
            message = f"Google Sheets svarade med HTTP {response.status_code}."
        error = (
            SheetsRejected
            if 400 <= response.status_code < 500 and response.status_code != 408
            else WriteBlocked
        )
        raise error(message)
    try:
        return response.json()
    except ValueError:
        raise WriteBlocked(
            "Google Sheets gav ett svar som inte kunde läsas."
        ) from None


def new_text(attribute, value):
    value = value.strip()
    if not value or value.startswith("="):
        raise WriteBlocked("Ange ett nytt produktvärde som vanlig text.")
    if attribute == "price":
        if not re.fullmatch(PRICE, value) or Decimal(value.split()[0]) <= 0:
            raise WriteBlocked(
                "Ange ett positivt pris och valuta, exempelvis 499.00 SEK."
            )
        return value
    if attribute == "availability":
        if value not in AVAILABILITY:
            raise WriteBlocked(
                "Ange in_stock, out_of_stock, preorder eller backorder."
            )
        return value
    try:
        fields = (
            {"gtins": [value]} if attribute == "gtin" else {attribute: value}
        )
        merchant.ProductRepair(product_key="validation", **fields)
    except ValidationError:
        raise WriteBlocked(
            "Det nya värdet följer inte formatet för produktfältet."
        ) from None
    return value


def column_letters(index):
    letters = ""
    index += 1
    while index:
        index, letter = divmod(index - 1, 26)
        letters = chr(ord("A") + letter) + letters
    return letters


def read_cells(client, spreadsheet_id, tab, cells):
    a1 = "'" + tab.replace("'", "''") + "'!" + cells
    return request(
        client,
        "GET",
        spreadsheet_id,
        "/values/" + quote(a1, safe=""),
        params={"valueRenderOption": "FORMULA"},
    ).get("values", [])


def snapshot(client, target, attribute):
    spreadsheet_id = target["spreadsheet_id"]
    info = request(
        client,
        "GET",
        spreadsheet_id,
        params={
            "fields": "spreadsheetId,properties(title),sheets(properties(sheetId,title,sheetType,gridProperties(rowCount)))"
        },
    )
    tabs = [sheet["properties"] for sheet in info.get("sheets", [])]
    if target["tab_id"] is not None:
        tabs = [
            tab for tab in tabs if tab.get("sheetId", 0) == target["tab_id"]
        ]
    if (
        info.get("spreadsheetId") != spreadsheet_id
        or len(tabs) != 1
        or tabs[0].get("sheetType") != "GRID"
    ):
        raise WriteBlocked(
            "Google bekräftade inte exakt en produktflik i källan."
        )
    tab = tabs[0]
    tab_name = tab["title"]
    row_limit = tab.get("gridProperties", {}).get("rowCount", 0)
    if not 2 <= row_limit <= 50_000:
        raise WriteBlocked(
            "Produktfliken kan inte läsas i sin helhet för att verifiera unika produkt-ID:n."
        )
    headers = next(
        iter(read_cells(client, spreadsheet_id, tab_name, "1:1")), []
    )
    if headers.count("id") != 1 or headers.count(attribute) != 1:
        raise WriteBlocked(
            "Produktfliken måste ha exakt en id-kolumn och en kolumn för det valda produktfältet."
        )
    id_column = column_letters(headers.index("id"))
    ids = read_cells(
        client, spreadsheet_id, tab_name, f"{id_column}2:{id_column}{row_limit}"
    )
    rows = [
        (row_number, values[0])
        for row_number, values in enumerate(ids, 2)
        if values and str(values[0]) == target["offer_id"]
    ]
    if (
        len(rows) != 1
        or rows[0][1] != target["offer_id"]
        or target["offer_id"].startswith("=")
    ):
        raise WriteBlocked(
            "Produktens offer-ID måste finnas exakt en gång som text i källans id-kolumn."
        )
    row = rows[0][0]
    column = headers.index(attribute)
    cell = f"{column_letters(column)}{row}"
    values = read_cells(client, spreadsheet_id, tab_name, cell)
    value = values[0][0] if values and values[0] else None
    if (
        not isinstance(value, str)
        or not value.strip()
        or value.startswith("=")
        or len(value) > 5000
    ):
        raise WriteBlocked(
            f"Cell {cell} behöver en manuell rättelse i källan. Viks kan ersätta en befintlig textcell."
        )
    return {
        "spreadsheet_title": (info.get("properties") or {}).get("title")
        or "Google Sheets",
        "tab_id": tab.get("sheetId", 0),
        "tab_name": tab_name,
        "row": row,
        "column": column,
        "cell": cell,
        "value": value,
    }


def recheck(client, proposal):
    current = snapshot(client, proposal["target"], proposal["attribute"])
    if current != proposal["before"]:
        raise WriteBlocked(
            "Produktraden eller cellvärdet har ändrats. Skapa ett nytt förslag."
        )


def submit(client, proposal):
    target = proposal["target"]
    before = proposal["before"]
    row_index = before["row"] - 1
    column = before["column"]
    reply = request(
        client,
        "POST",
        target["spreadsheet_id"],
        ":batchUpdate",
        json={
            "requests": [
                {
                    "findReplace": {
                        "find": before["value"],
                        "replacement": proposal["after"],
                        "matchCase": True,
                        "matchEntireCell": True,
                        "includeFormulas": False,
                        "range": {
                            "sheetId": before["tab_id"],
                            "startRowIndex": row_index,
                            "endRowIndex": row_index + 1,
                            "startColumnIndex": column,
                            "endColumnIndex": column + 1,
                        },
                    }
                }
            ]
        },
    )
    changes = reply.get("replies") or [{}]
    match = changes[0].get("findReplace")
    if isinstance(match, dict) and not match.get("occurrencesChanged"):
        raise SheetsRejected(
            "Kalkylbladet bekräftade ingen träff på det godkända cellvärdet."
        )
    if not isinstance(match, dict) or match.get("occurrencesChanged") != 1:
        raise WriteBlocked("Google bekräftade inte exakt en ändrad cell.")


def review(proposal):
    target = proposal["target"]
    before = proposal["before"]
    return {
        "data_source": target["source_name"],
        "data_source_name": target["source_display_name"],
        "offer_id": target["offer_id"],
        "feed_label": target["feed_label"],
        "language": target["language"],
        "spreadsheet_title": before["spreadsheet_title"],
        "spreadsheet_url": f"https://docs.google.com/spreadsheets/d/{target['spreadsheet_id']}/edit#gid={before['tab_id']}",
        "tab": before["tab_name"],
        "cell": before["cell"],
        "attribute": proposal["attribute"],
        "before": before["value"],
        "after": proposal["after"],
    }
