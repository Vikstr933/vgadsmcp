"""Merchant API v1 diagnostics and explicit product-field updates."""

import re
from typing import Annotated, Literal

from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator
from requests.exceptions import RequestException

from ads_mcp import google_grant
from ads_mcp.write_policy import WriteBlocked

BASE = "https://merchantapi.googleapis.com"
ACCOUNTS = "/accounts/v1"
PRODUCTS = "/products/v1"
SOURCES = "/datasources/v1"
SOURCE_FIELDS = "name,displayName,input,fileInput(fileInputType)"
ID = r"[1-9][0-9]{0,19}"
MerchantId = Annotated[str, Field(pattern=f"^{ID}$")]
ProductKey = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,512}$")]
PageToken = Annotated[str, Field(max_length=4096)]


class MerchantError(WriteBlocked):
    def __init__(self, response):
        self.code = response.status_code
        self.reason = ""
        try:
            error = response.json().get("error", {})
            for detail in error.get("details", []):
                if (
                    detail.get("@type")
                    == "type.googleapis.com/google.rpc.ErrorInfo"
                ):
                    reason = detail.get("reason", "")
                    if re.fullmatch(r"[A-Z0-9_]{1,100}", reason):
                        self.reason = reason
                        break
        except (ValueError, AttributeError, TypeError):
            pass
        message = f"Merchant API svarade HTTP {self.code}"
        if self.reason:
            message += f" ({self.reason})"
        guidance = {
            401: "Kontrollera utvecklarregistreringen och anslut Merchant Center igen.",
            403: "Kontrollera Merchant API och Google-kontots behörighet i Merchant Center.",
            404: "Kontrollera konto, produkt eller datakälla.",
            429: "Googles anropsgräns har nåtts.",
        }
        super().__init__(f"{message}. {guidance.get(self.code, '')}".strip())


def session(owner):
    return AuthorizedSession(
        google_grant.credentials(owner, google_grant.MERCHANT),
        refresh_timeout=12,
        max_refresh_attempts=0,
    )


def request(client, method, path, **kwargs):
    try:
        response = client.request(
            method, BASE + path, timeout=15, allow_redirects=False, **kwargs
        )
    except (GoogleAuthError, RequestException):
        raise WriteBlocked(
            "Merchant API kunde inte nås. Kontrollera anslutningen."
        ) from None
    if not 200 <= response.status_code < 300:
        raise MerchantError(response)
    try:
        return response.json() if response.content else {}
    except ValueError:
        raise WriteBlocked(
            "Merchant API gav ett svar som inte kunde läsas."
        ) from None


def account_path(account_id):
    return f"accounts/{account_id}"


def list_accounts(client, manager_id=None, page_token=None, page_size=50):
    path = (
        "/accounts"
        if not manager_id
        else f"/accounts/{manager_id}:listSubaccounts"
    )
    return request(
        client,
        "GET",
        ACCOUNTS + path,
        params={"pageSize": page_size, "pageToken": page_token},
    )


def get_account(client, account_id):
    reply = request(
        client,
        "GET",
        f"{ACCOUNTS}/{account_path(account_id)}",
        params={"fields": "name,accountName"},
    )
    if reply.get("name") != account_path(account_id):
        raise WriteBlocked("Google bekräftade inte Merchant Center-kontot.")
    return reply


def source_path(account_id, source_id):
    return f"{account_path(account_id)}/dataSources/{source_id}"


def get_source(client, name):
    return request(
        client, "GET", f"{SOURCES}/{name}", params={"fields": SOURCE_FIELDS}
    )


def upload_status(client, name):
    return request(client, "GET", f"{SOURCES}/{name}/fileUploads/latest")


def product_path(account_id, key):
    return f"{account_path(account_id)}/products/{key}"


def get_product(client, name):
    return request(client, "GET", f"{PRODUCTS}/{name}")


def product_view(product):
    status = product.get("productStatus") or {}
    attrs = product.get("productAttributes") or {}
    return {
        "product_key": (product.get("base64EncodedName") or "").rsplit("/", 1)[
            -1
        ],
        "offer_id": product.get("offerId"),
        "language": product.get("contentLanguage"),
        "feed_label": product.get("feedLabel"),
        "data_source": product.get("dataSource"),
        "attributes": {
            field: attrs[field] for field in PATCH_FIELDS if field in attrs
        },
        "archived": product.get("archived", False),
        "status": status,
    }


class Price(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount_micros: Annotated[int, Field(gt=0, le=9_223_372_036_854_775_807)]
    currency_code: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]


class ProductRepair(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    product_key: ProductKey
    title: Annotated[str, Field(min_length=1, max_length=150)] | None = None
    description: Annotated[str, Field(min_length=1, max_length=5000)] | None = (
        None
    )
    link: HttpUrl | None = None
    image_link: HttpUrl | None = None
    brand: Annotated[str, Field(min_length=1, max_length=70)] | None = None
    mpn: Annotated[str, Field(min_length=1, max_length=70)] | None = None
    gtins: (
        Annotated[
            list[Annotated[str, Field(pattern=r"^(?:[0-9]{8}|[0-9]{12,14})$")]],
            Field(min_length=1, max_length=10),
        ]
        | None
    ) = None
    availability: (
        Literal["IN_STOCK", "OUT_OF_STOCK", "PREORDER", "BACKORDER"] | None
    ) = None
    identifier_exists: bool | None = None
    google_product_category: (
        Annotated[str, Field(pattern=r"^[1-9][0-9]{0,9}$")] | None
    ) = None
    condition: Literal["NEW", "REFURBISHED", "USED"] | None = None
    price: Price | None = None

    @field_validator("link", "image_link")
    @classmethod
    def public_url(cls, value):
        if value and (value.username is not None or value.password is not None):
            raise ValueError("Ange en URL utan inloggningsuppgifter.")
        return value

    @field_validator("gtins")
    @classmethod
    def validate_gtins(cls, values):
        for gtin in values or []:
            if (
                sum(
                    int(digit) * (1 if index % 2 == 0 else 3)
                    for index, digit in enumerate(reversed(gtin))
                )
                % 10
            ):
                raise ValueError("GTIN har fel kontrollsiffra.")
        return values

    def attributes(self):
        attributes = self.model_dump(
            mode="json", exclude={"product_key", "price"}, exclude_none=True
        )
        if "image_link" in attributes:
            attributes["imageLink"] = attributes.pop("image_link")
        if "identifier_exists" in attributes:
            attributes["identifierExists"] = attributes.pop("identifier_exists")
        if "google_product_category" in attributes:
            attributes["googleProductCategory"] = attributes.pop(
                "google_product_category"
            )
        if self.price:
            attributes["price"] = {
                "amountMicros": str(self.price.amount_micros),
                "currencyCode": self.price.currency_code,
            }
        return attributes


PATCH_FIELDS = {
    "title",
    "description",
    "link",
    "imageLink",
    "brand",
    "mpn",
    "gtins",
    "availability",
    "condition",
    "price",
    "identifierExists",
    "googleProductCategory",
}
