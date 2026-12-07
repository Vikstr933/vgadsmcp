"""Read Merchant shipping settings and prepare approved service changes."""

import re
from copy import deepcopy
from decimal import Decimal
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ads_mcp import merchant
from ads_mcp.write_policy import WriteBlocked, digest

ServiceName = Annotated[str, Field(min_length=1, max_length=250)]
Country = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
Money = Annotated[str, Field(pattern=r"^[0-9]{1,12}(\.[0-9]{1,6})?$")]
Days = Annotated[int, Field(ge=0, le=2_147_483_647)]


class Cutoff(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    time: Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]
    time_zone: Annotated[str, Field(min_length=1, max_length=100)]

    def api_payload(self):
        hour, minute = map(int, self.time.split(":"))
        return {"hour": hour, "minute": minute, "timeZone": self.time_zone}


class NewShippingService(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    service_name: ServiceName
    country: Country
    currency: Currency
    active: bool
    flat_rate: Money
    min_handling_days: Days
    max_handling_days: Days
    min_transit_days: Days
    max_transit_days: Days
    free_shipping_over: Money | None = None
    cutoff: Cutoff | None = None
    shipping_labels: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=100)]],
        Field(max_length=20),
    ] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_service(self):
        if self.min_handling_days > self.max_handling_days:
            raise ValueError(
                "Minsta hanteringstid får inte överstiga den längsta."
            )
        if self.min_transit_days > self.max_transit_days:
            raise ValueError(
                "Minsta transporttid får inte överstiga den längsta."
            )
        if self.cutoff:
            try:
                ZoneInfo(self.cutoff.time_zone)
            except (ValueError, ZoneInfoNotFoundError):
                raise ValueError(
                    "Ange en giltig tidszon för sista ordertid."
                ) from None
        if len(set(self.shipping_labels)) != len(self.shipping_labels):
            raise ValueError("Ange varje fraktetikett en gång.")
        return self


def get_settings(client, account_id):
    name = f"accounts/{account_id}/shippingSettings"
    settings = merchant.request(client, "GET", f"{merchant.ACCOUNTS}/{name}")
    if not isinstance(settings, dict) or settings.get("name") != name:
        raise WriteBlocked("Google bekräftade inte kontots fraktinställningar.")
    return settings


def shipping_view(owner, account_id):
    with merchant.session(owner, read_only=True) as client:
        settings = get_settings(client, account_id)
    return {
        "account_id": account_id,
        "services": settings.get("services", []),
        "warehouse_names": [
            warehouse["name"]
            for warehouse in settings.get("warehouses", [])
            if warehouse.get("name")
        ],
    }


def select_group(settings, target):
    services = [
        service
        for service in settings.get("services", [])
        if service.get("serviceName") == target["service_name"]
    ]
    if len(services) != 1:
        raise WriteBlocked(
            "Välj det exakta namnet på en befintlig frakttjänst."
        )
    service = services[0]
    if service.get("deliveryCountries") != [target["country"]]:
        raise WriteBlocked("Frakttjänsten måste gälla enbart det valda landet.")
    if service.get("currencyCode") != target["currency"]:
        raise WriteBlocked("Valutan matchar inte frakttjänstens valuta.")
    groups = service.get("rateGroups", [])
    if target["rate_group"] is not None:
        groups = [
            group
            for group in groups
            if group.get("name") == target["rate_group"]
        ]
    if len(groups) != 1:
        raise WriteBlocked(
            "Välj exakt en prisgrupp. Ange prisgruppens namn om tjänsten har flera."
        )
    return groups[0]


def price_micros(price, currency):
    if (
        not isinstance(price, dict)
        or price.get("currencyCode") != currency
        or set(price) - {"amountMicros", "currencyCode"}
    ):
        raise ValueError
    amount = price.get("amountMicros", "0")
    if type(amount) not in (str, int) or not re.fullmatch(
        r"-?[0-9]{1,19}", str(amount)
    ):
        raise ValueError
    return int(amount)


def flat_micros(cell, currency):
    if set(cell) != {"flatRate"}:
        raise ValueError
    return price_micros(cell["flatRate"], currency)


def simple_rate(group, currency):
    """Return canonical prices only for an unambiguous flat rate or two price bands."""
    try:
        if group.get("subtables") or group.get("carrierRates"):
            raise ValueError
        if "singleValue" in group and "mainTable" not in group:
            rate = flat_micros(group["singleValue"], currency)
            upper = None
        else:
            table = group["mainTable"]
            if "singleValue" in group or set(table) - {
                "name",
                "rowHeaders",
                "rows",
            }:
                raise ValueError
            headers = table["rowHeaders"]
            if set(headers) != {"prices"}:
                raise ValueError
            paid_limit, infinity = headers["prices"]
            paid, free = table["rows"]
            if set(paid) != {"cells"} or set(free) != {"cells"}:
                raise ValueError
            (paid_cell,) = paid["cells"]
            (free_cell,) = free["cells"]
            rate = flat_micros(paid_cell, currency)
            upper = price_micros(paid_limit, currency)
            if (
                upper <= 0
                or price_micros(infinity, currency) != -1
                or flat_micros(free_cell, currency) != 0
            ):
                raise ValueError
        if rate < 0:
            raise ValueError
        return {"flat_rate": rate, "free_shipping_over": upper}
    except (ValueError, KeyError, TypeError):
        raise WriteBlocked(
            "Prisgruppen måste ha ett fast pris eller ett fast pris med en enkel gräns för fri frakt."
        ) from None


def prepare(client, account_id, target, flat_rate, free_shipping_over):
    settings = get_settings(client, account_id)
    if not isinstance(settings.get("etag"), str) or not settings["etag"]:
        raise WriteBlocked(
            "Google gav ingen versionsmarkör för de befintliga fraktinställningarna."
        )
    group = select_group(settings, target)
    before = simple_rate(group, target["currency"])
    after = before.copy()
    for key, amount in (
        ("flat_rate", flat_rate),
        ("free_shipping_over", free_shipping_over),
    ):
        if amount is not None:
            after[key] = int(Decimal(amount) * 1_000_000)
    check_rate(after)
    if before == after:
        raise WriteBlocked("Förslaget innehåller inga ändrade värden.")
    return {
        "target": {**target, "rate_group": group.get("name") or None},
        "shipping_labels": group.get("applicableShippingLabels", []),
        "before": before,
        "after": after,
        "settings_digest": digest(settings),
    }


def check_rate(rate):
    upper = rate["free_shipping_over"]
    if upper is not None and (upper <= 0 or rate["flat_rate"] <= 0):
        raise WriteBlocked(
            "En gräns för fri frakt kräver en positiv gräns och ett positivt fraktpris."
        )


def prepare_new_service(client, account_id, service):
    settings = get_settings(client, account_id)
    services = settings.get("services", [])
    etag = settings.get("etag", "")
    if not isinstance(etag, str) or (
        not etag and (services or settings.get("warehouses"))
    ):
        raise WriteBlocked(
            "Google gav ingen versionsmarkör för de befintliga fraktinställningarna."
        )
    if any(
        entry.get("serviceName", "").casefold()
        == service.service_name.casefold()
        for entry in services
    ):
        raise WriteBlocked(
            "En frakttjänst med det namnet finns redan i kontot."
        )

    rate = {
        key: int(Decimal(value) * 1_000_000) if value is not None else None
        for key, value in (
            ("flat_rate", service.flat_rate),
            ("free_shipping_over", service.free_shipping_over),
        )
    }
    check_rate(rate)
    delivery = {
        "minHandlingDays": service.min_handling_days,
        "maxHandlingDays": service.max_handling_days,
        "minTransitDays": service.min_transit_days,
        "maxTransitDays": service.max_transit_days,
    }
    if service.cutoff:
        delivery["cutoffTime"] = service.cutoff.api_payload()
    group = {"applicableShippingLabels": service.shipping_labels}
    set_rate(group, rate, service.currency)
    return {
        "operation": "create_service",
        "service": {
            "serviceName": service.service_name,
            "deliveryCountries": [service.country],
            "currencyCode": service.currency,
            "active": service.active,
            "shipmentType": "DELIVERY",
            "deliveryTime": delivery,
            "rateGroups": [group],
        },
        "after": rate,
        "existing_services_in_country": [
            {"name": entry["serviceName"], "active": entry.get("active", False)}
            for entry in services
            if service.country in entry.get("deliveryCountries", [])
            and entry.get("serviceName")
        ],
        "settings_digest": digest(settings),
    }


def price(amount, currency):
    return {"amountMicros": str(amount), "currencyCode": currency}


def replacement(client, account_id, proposal):
    settings = get_settings(client, account_id)
    if digest(settings) != proposal["settings_digest"]:
        raise WriteBlocked(
            "Fraktinställningarna har ändrats. Skapa och godkänn ett nytt förslag."
        )
    settings = deepcopy(settings)
    if proposal.get("operation") == "create_service":
        settings.setdefault("services", []).append(proposal["service"])
        settings.setdefault("etag", "")
        return settings
    target = proposal["target"]
    group = select_group(settings, target)
    set_rate(group, proposal["after"], target["currency"])
    return settings


def set_rate(group, rate, currency):
    paid = {"flatRate": price(rate["flat_rate"], currency)}
    if rate["free_shipping_over"] is None:
        group["singleValue"] = paid
    else:
        group.pop("singleValue", None)
        table = group.setdefault("mainTable", {})
        table["rowHeaders"] = {
            "prices": [
                price(rate["free_shipping_over"], currency),
                price(-1, currency),
            ]
        }
        table["rows"] = [
            {"cells": [paid]},
            {"cells": [{"flatRate": price(0, currency)}]},
        ]


def submit(client, account_id, settings):
    return merchant.request(
        client,
        "POST",
        f"{merchant.ACCOUNTS}/accounts/{account_id}/shippingSettings:insert",
        json=settings,
    )


def status(client, account_id, proposal):
    settings = get_settings(client, account_id)
    if proposal.get("operation") == "create_service":
        return created_service_status(settings, proposal)
    target = proposal["target"]
    try:
        group = select_group(settings, target)
        current = simple_rate(group, target["currency"])
    except WriteBlocked:
        return {"expected_shipping_rate_visible": False}
    return {
        "current_shipping_rate": format_rate(current, target["currency"]),
        "expected_shipping_rate_visible": (
            current == proposal["after"]
            and group.get("applicableShippingLabels", [])
            == proposal["shipping_labels"]
        ),
    }


def created_service_status(settings, proposal):
    expected = proposal["service"]
    matches = [
        service
        for service in settings.get("services", [])
        if service.get("serviceName") == expected["serviceName"]
    ]
    if len(matches) != 1:
        return {"expected_shipping_service_visible": False}
    actual = matches[0]
    dates = actual.get("deliveryTime") or {}
    groups = actual.get("rateGroups") or []
    cutoff = expected["deliveryTime"].get("cutoffTime")
    current_cutoff = dates.get("cutoffTime") or {}
    try:
        matches_rate = (
            len(groups) == 1
            and simple_rate(groups[0], expected["currencyCode"])
            == proposal["after"]
            and set(groups[0].get("applicableShippingLabels", []))
            == set(expected["rateGroups"][0]["applicableShippingLabels"])
        )
    except WriteBlocked:
        matches_rate = False
    return {
        "current_shipping_service": actual,
        "expected_shipping_service_visible": (
            matches_rate
            and actual.get("active", False) == expected["active"]
            and all(
                actual.get(key) == expected[key]
                for key in ("deliveryCountries", "currencyCode", "shipmentType")
            )
            and all(
                dates.get(key, 0) == value
                for key, value in expected["deliveryTime"].items()
                if key != "cutoffTime"
            )
            and (
                cutoff is None
                or all(
                    current_cutoff.get(key, 0) == value
                    for key, value in cutoff.items()
                )
            )
        ),
    }


def format_rate(rate, currency):
    return {
        key: price(amount, currency) if amount is not None else None
        for key, amount in rate.items()
    }


def review(proposal):
    if proposal.get("operation") == "create_service":
        service = proposal["service"]
        return {
            "operation": "create_service",
            "service_name": service["serviceName"],
            "country": service["deliveryCountries"][0],
            "currency": service["currencyCode"],
            "active": service["active"],
            "delivery_time": service["deliveryTime"],
            "shipping_labels": service["rateGroups"][0][
                "applicableShippingLabels"
            ],
            "after": format_rate(proposal["after"], service["currencyCode"]),
            "existing_services_in_country": proposal[
                "existing_services_in_country"
            ],
        }
    target = proposal["target"]
    return {
        **target,
        "shipping_labels": proposal["shipping_labels"],
        "before": format_rate(proposal["before"], target["currency"]),
        "after": format_rate(proposal["after"], target["currency"]),
    }
