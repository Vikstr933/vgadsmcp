"""Read Merchant shipping settings and edit one existing simple rate group."""

import re
from copy import deepcopy
from decimal import Decimal
from typing import Annotated

from pydantic import Field

from ads_mcp import merchant
from ads_mcp.write_policy import WriteBlocked, digest

ServiceName = Annotated[str, Field(min_length=1, max_length=250)]
Country = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
Money = Annotated[str, Field(pattern=r"^[0-9]{1,12}(\.[0-9]{1,6})?$")]


def get_settings(client, account_id):
    name = f"accounts/{account_id}/shippingSettings"
    settings = merchant.request(client, "GET", f"{merchant.ACCOUNTS}/{name}")
    if not isinstance(settings, dict) or settings.get("name") != name:
        raise WriteBlocked(
            "Google bekräftade inte kontots fraktinställningar."
        )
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
        raise WriteBlocked(
            "Frakttjänsten måste gälla enbart det valda landet."
        )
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
    if after["free_shipping_over"] is not None and (
        after["free_shipping_over"] <= 0 or after["flat_rate"] <= 0
    ):
        raise WriteBlocked(
            "En gräns för fri frakt kräver en positiv gräns och ett positivt fraktpris."
        )
    if before == after:
        raise WriteBlocked("Förslaget innehåller inga ändrade värden.")
    return {
        "target": {**target, "rate_group": group.get("name") or None},
        "shipping_labels": group.get("applicableShippingLabels", []),
        "before": before,
        "after": after,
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
    target = proposal["target"]
    group = select_group(settings, target)
    currency = target["currency"]
    after = proposal["after"]
    paid = {"flatRate": price(after["flat_rate"], currency)}
    if after["free_shipping_over"] is None:
        group["singleValue"]["flatRate"] = paid["flatRate"]
    else:
        group.pop("singleValue", None)
        table = group.setdefault("mainTable", {})
        table["rowHeaders"] = {
            "prices": [
                price(after["free_shipping_over"], currency),
                price(-1, currency),
            ]
        }
        table["rows"] = [
            {"cells": [paid]},
            {"cells": [{"flatRate": price(0, currency)}]},
        ]
    return settings


def submit(client, account_id, settings):
    return merchant.request(
        client,
        "POST",
        f"{merchant.ACCOUNTS}/accounts/{account_id}/shippingSettings:insert",
        json=settings,
    )


def status(client, account_id, proposal):
    settings = get_settings(client, account_id)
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


def format_rate(rate, currency):
    return {
        key: price(amount, currency) if amount is not None else None
        for key, amount in rate.items()
    }


def review(proposal):
    target = proposal["target"]
    return {
        **target,
        "shipping_labels": proposal["shipping_labels"],
        "before": format_rate(proposal["before"], target["currency"]),
        "after": format_rate(proposal["after"], target["currency"]),
    }
