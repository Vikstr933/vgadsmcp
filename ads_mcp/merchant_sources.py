"""Trace Merchant issues to the source that submits the product."""

import re
from urllib.parse import parse_qs, urlsplit

from ads_mcp import merchant
from ads_mcp.write_policy import WriteBlocked

SOURCE_FIELDS = (
    "name,displayName,input," "fileInput(fileInputType,fetchSettings(fetchUri))"
)


def source_url(source):
    value = (source.get("fileInput") or {}).get("fetchSettings") or {}
    try:
        url = urlsplit(value.get("fetchUri") or "")
        if url.hostname and url.scheme in {"http", "https", "sftp"}:
            return url
    except ValueError:
        pass
    return None


def sheets_target(source):
    file_type = (source.get("fileInput") or {}).get("fileInputType")
    url = source_url(source)
    if source.get("input") != "FILE" or file_type != "GOOGLE_SHEETS" or not url:
        return None
    if (
        url.scheme != "https"
        or url.netloc != "docs.google.com"
        or url.username
        or url.password
    ):
        return None
    match = re.fullmatch(
        r"/spreadsheets/d/([A-Za-z0-9_-]{10,150})(?:/[^/]*)?/?", url.path
    )
    if not match:
        return None
    gids = {
        gid
        for part in (url.query, url.fragment)
        for gid in parse_qs(part, keep_blank_values=True).get("gid", [])
    }
    if len(gids) > 1 or any(
        not re.fullmatch(r"[0-9]{1,10}", gid) for gid in gids
    ):
        return None
    return {
        "spreadsheet_id": match[1],
        "tab_id": int(gids.pop()) if gids else None,
    }


def source_view(source):
    url = source_url(source)
    host = url.hostname if url else None
    input_type = source.get("input")
    file_type = (source.get("fileInput") or {}).get("fileInputType")
    hint = (
        "multifeed"
        if (
            host == "woolytech.com"
            or (host and host.endswith(".woolytech.com"))
            or "multifeed" in (source.get("displayName") or "").casefold()
        )
        else None
    )
    sheet = sheets_target(source)
    if hint:
        repair_at = "multifeed_or_store"
    elif file_type == "GOOGLE_SHEETS":
        repair_at = "google_sheets"
    elif input_type == "FILE":
        repair_at = "original_feed_file_or_generator"
    elif input_type == "AUTOFEED":
        repair_at = "store_product_page_or_structured_data"
    elif input_type == "UI":
        repair_at = "merchant_product_editor"
    elif input_type == "API":
        repair_at = "confirm_api_feed_owner"
    else:
        repair_at = "unknown"
    return {
        "name": source.get("name"),
        "display_name": source.get("displayName"),
        "input": input_type,
        "file_input_type": file_type,
        "feed_host": host,
        "provider_hint": hint,
        "repair_at": repair_at,
        "can_preview_sheet_repair": bool(sheet),
        "can_request_refresh": input_type == "FILE"
        and file_type in {"FETCH", "GOOGLE_SHEETS"},
    }


def source_index(client, account_id):
    sources = {}
    token = None
    for _ in range(3):
        data = merchant.request(
            client,
            "GET",
            f"{merchant.SOURCES}/accounts/{account_id}/dataSources",
            params={
                "pageSize": 100,
                "pageToken": token,
                "fields": f"dataSources({SOURCE_FIELDS}),nextPageToken",
            },
        )
        for source in data.get("dataSources", []):
            name = source.get("name", "")
            if re.fullmatch(
                rf"accounts/{account_id}/dataSources/{merchant.ID}", name
            ):
                sources[name] = source_view(source)
        token = data.get("nextPageToken")
        if not token:
            break
    return sources, not token


def issue_groups(products, severity):
    groups = {}
    affected = set()
    for product in products:
        if product.get("archived"):
            continue
        view = merchant.product_view(product)
        identity = (
            product.get("name")
            or view["product_key"]
            or (view["offer_id"], view["feed_label"], view["language"])
        )
        for issue in view["status"].get("itemLevelIssues", []):
            if severity and issue.get("severity") != severity:
                continue
            for country in set(issue.get("applicableCountries") or [None]):
                key = (
                    view["data_source"],
                    issue.get("code"),
                    country,
                    issue.get("reportingContext"),
                    issue.get("attribute"),
                    issue.get("severity"),
                    issue.get("resolution"),
                )
                group = groups.setdefault(
                    key,
                    {
                        "data_source": key[0],
                        "issue_code": key[1],
                        "country": key[2],
                        "destination": key[3],
                        "attribute": key[4],
                        "severity": key[5],
                        "resolution": key[6],
                        "description": issue.get("description"),
                        "documentation": issue.get("documentation"),
                        "examples": [],
                        "identities": set(),
                    },
                )
                if identity in group["identities"]:
                    continue
                affected.add(identity)
                group["identities"].add(identity)
                if len(group["examples"]) < 3:
                    group["examples"].append(
                        {
                            key: view[key]
                            for key in (
                                "product_key",
                                "offer_id",
                                "feed_label",
                                "language",
                            )
                        }
                    )
    for group in groups.values():
        group["product_count"] = len(group.pop("identities"))
    return sorted(
        groups.values(),
        key=lambda group: (
            -group["product_count"],
            group["data_source"] or "",
            group["issue_code"] or "",
            group["country"] or "",
            group["destination"] or "",
            group["attribute"] or "",
        ),
    ), len(affected)


def multifeed_review(attribute):
    if attribute in {
        "image_link",
        "imageLink",
        "additional_image_link",
        "additionalImageLinks",
    }:
        return {
            "check": "Jämför produktvariantens bildval med flödets Media-inställning och förhandsvisa den berörda produkten.",
            "documentation": "https://docs.woolytech.com/en/articles/190-feed-editor-media",
        }
    if attribute in {"price", "sale_price", "salePrice"}:
        return {
            "check": "Jämför pris och valuta i flödets förhandsvisning, produktens marknad och butikens strukturerade produktdata.",
            "documentation": "https://docs.woolytech.com/en/articles/15-i-have-insufficient-match-of-microdata-price-information-error-message-from-google",
        }
    return {
        "check": "Öppna flödesredigeraren och förhandsvisa samma variant för att jämföra dess indata, fältmappning och eventuella variantregler.",
        "documentation": "https://docs.woolytech.com/en/articles/33-general-information",
    }


def trace(owner, account_id, severity, page_token):
    with merchant.session(owner, read_only=True) as client:
        page = merchant.request(
            client,
            "GET",
            f"{merchant.PRODUCTS}/accounts/{account_id}/products",
            params={
                "pageSize": 250,
                "pageToken": page_token,
                "fields": "products(name,base64EncodedName,offerId,contentLanguage,feedLabel,dataSource,archived,productStatus(itemLevelIssues)),nextPageToken",
            },
        )
        products = page.get("products", [])
        groups, affected = issue_groups(products, severity)
        source_error = None
        try:
            sources, sources_complete = (
                source_index(client, account_id) if groups else ({}, True)
            )
        except WriteBlocked as exc:
            sources, sources_complete = {}, False
            source_error = str(exc)
    for group in groups[:40]:
        source = sources.get(group["data_source"])
        group["source"] = source
        if source and source["provider_hint"] == "multifeed":
            group["multifeed_review"] = multifeed_review(group["attribute"])
    return {
        "account_id": account_id,
        "products_scanned": len(products),
        "affected_products": affected,
        "issue_groups": groups[:40],
        "omitted_issue_groups": max(0, len(groups) - 40),
        "source_lookup_complete": sources_complete,
        "source_lookup_error": source_error,
        "next_page_token": page.get("nextPageToken"),
    }


def bound_sheet(client, account_id, product_key):
    name = merchant.product_path(account_id, product_key)
    product = merchant.get_product(client, name)
    source_name = product.get("dataSource") or ""
    if (
        product.get("base64EncodedName") != name
        or product.get("archived")
        or not product.get("offerId")
        or not re.fullmatch(
            rf"accounts/{account_id}/dataSources/{merchant.ID}", source_name
        )
    ):
        raise WriteBlocked(
            "Produkten och dess aktiva primärkälla kunde inte bekräftas."
        )
    source = merchant.request(
        client,
        "GET",
        f"{merchant.SOURCES}/{source_name}",
        params={"fields": SOURCE_FIELDS},
    )
    target = sheets_target(source)
    if source.get("name") != source_name or not target:
        raise WriteBlocked(
            "Merchant Center visar inget verifierbart Google-kalkylblad som primärkälla för produkten."
        )
    return {
        **target,
        "source_name": source_name,
        "source_display_name": source.get("displayName"),
        "product_key": product_key,
        "offer_id": product["offerId"],
        "feed_label": product.get("feedLabel"),
        "language": product.get("contentLanguage"),
    }
