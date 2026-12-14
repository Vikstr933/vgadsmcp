"""Read Meta businesses, catalogs and feed imports with the member's grant."""

import json
import re
from dataclasses import replace
from urllib.parse import urlsplit

from ads_mcp import meta_ad_creatives, meta_images, meta_reporting
from ads_mcp.write_policy import WriteBlocked

BUSINESS = ("id", "name")
CATALOG = ("id", "name", "vertical", "product_count", "feed_count")
FEED = ("id", "name", "feed_type", "country", "default_currency", "product_count")
PRODUCT_SET = ("id", "name", "product_count")
PRODUCT = ("id", "retailer_id", "name", "availability", "review_status")
UPLOAD = (
    "id", "start_time", "end_time", "input_method", "num_detected_items",
    "num_invalid_items", "num_persisted_items", "num_deleted_items",
    "error_count", "warning_count",
)
UPLOAD_ERROR = ("id", "error_type", "severity", "total_count")
UPLOAD_ERROR_DETAILS = (*UPLOAD_ERROR, "summary", "description")
ERROR_SAMPLE = ("retailer_id", "row_number")
FEED_SOURCE_FIELDS = (
    "id,name,latest_upload{id},country,default_currency,ingestion_source_type,"
    "configuration_source_name,schedule{interval,interval_count,url}"
)
RELATIONS = {"owned": "/owned_product_catalogs", "shared": "/client_product_catalogs"}
RESOURCES = {
    "feeds": ("/product_feeds", FEED),
    "product_sets": ("/product_sets", PRODUCT_SET),
    "products": ("/products", PRODUCT),
}
META_ID = re.compile(meta_images.ACCOUNT_ID)


def connection(owner, account_id=""):
    conn = meta_images.personal_connection(owner, account_id)
    if conn is None:
        raise WriteBlocked("Anslut ditt eget Meta-konto under Min översikt i Viks.")
    return conn


def graph_read(conn, edge="", *, object_id=None, params):
    try:
        return meta_images.graph(conn, "GET", edge, object_id=object_id, params=params)
    except meta_images.MetaRejected as exc:
        if exc.code == 190:
            raise WriteBlocked("Förnya Meta-inloggningen under Min översikt i Viks.") from None
        if exc.code in {10, 200}:
            raise meta_images.MetaRejected(
                "Meta nekade åtkomst. Kontrollera din roll för företagsportföljen eller katalogen "
                "samt business_management och catalog_management i Viks Meta-inloggning.",
                code=exc.code,
                diagnostics=exc.diagnostics,
            ) from None
        raise


def with_supported_fields(operation, preferred, basic):
    try:
        return operation(preferred), False
    except meta_images.MetaRejected as exc:
        if exc.code != 100 or preferred == basic:
            raise
        return operation(basic), True


def scalar_fields(row, fields):
    result = {}
    for key in fields:
        value = row.get(key)
        if isinstance(value, str):
            result[key] = value[:400]
        elif type(value) is int:
            result[key] = value
    return result


def numeric_object_id(row):
    identifier = row.get("id")
    if type(identifier) in (int, str) and META_ID.fullmatch(str(identifier)):
        return str(identifier)
    raise WriteBlocked("Meta returnerade ett ogiltigt objekt-ID.")


def identity(row, expected_id):
    if numeric_object_id(row) != expected_id:
        raise WriteBlocked("Meta bekräftade inte det valda objektet.")
    return {"id": expected_id, **scalar_fields(row, ("name",))}


def edge_rows(data, limit):
    rows = data.get("data")
    if not isinstance(rows, list) or len(rows) > limit or any(
        not isinstance(row, dict) for row in rows
    ):
        raise WriteBlocked("Meta returnerade ingen giltig resultatsida.")
    return rows


def read_page(conn, object_id, edge, fields, limit, cursor, *, basic=None, require_numeric_id=True):
    def fetch(projection):
        return graph_read(
            conn, edge, object_id=object_id,
            params={"fields": ",".join(projection), **meta_reporting.paging_params(limit, cursor)},
        )

    data, reduced = with_supported_fields(fetch, fields, basic or fields)
    items = []
    for row in edge_rows(data, limit):
        item = scalar_fields(row, fields)
        if require_numeric_id:
            item["id"] = numeric_object_id(row)
        items.append(item)
    return {
        "items": items,
        "next_cursor": meta_reporting.next_cursor(data),
        **({"field_projection": "basic"} if reduced else {}),
    }


def scope_statuses(conn, names):
    data = graph_read(conn, "/permissions", params={"limit": 100})
    rows = edge_rows(data, 100)
    statuses = {}
    for name in names:
        found = [row.get("status") for row in rows if row.get("permission") == name]
        statuses[name] = (
            found[0] if len(found) == 1 and found[0] in {"granted", "declined", "expired"}
            else "not_reported"
        )
    return statuses


def check_access(owner, catalog_id=None):
    conn = connection(owner)
    result = {
        "scopes": scope_statuses(conn, ("business_management", "catalog_management")),
    }
    if catalog_id:
        result["catalog_id"] = catalog_id
        for kind in RESOURCES:
            try:
                page = catalog_resources(conn, catalog_id, kind, 1, None)
            except meta_images.MetaRejected as exc:
                result[kind] = unavailable(exc)
            else:
                result[kind] = {
                    "status": "read",
                    "field_projection": page.get("field_projection", "detailed"),
                }
    return result


def list_businesses(owner, limit, cursor):
    return read_page(connection(owner), None, "/businesses", BUSINESS, limit, cursor)


def list_catalogs(owner, business_id, account_id, relationship, limit, cursor):
    if bool(business_id) == bool(account_id):
        raise WriteBlocked("Ange exakt ett företags-ID eller annonskonto-ID.")
    conn = connection(owner, account_id or "")
    account = None
    if account_id:
        data, _ = with_supported_fields(
            lambda projection: graph_read(conn, params={"fields": projection}),
            "id,account_id,name,business{id,name}",
            "id,account_id,name,business",
        )
        account = meta_images.account_details(data, account_id)
        portfolio = data.get("business")
        if not isinstance(portfolio, dict):
            raise WriteBlocked(
                "Meta visade ingen ägande företagsportfölj för annonskontot. "
                "Ange företagsportföljens ID om du känner till det."
            )
        business_id = numeric_object_id(portfolio)
        business = identity(portfolio, business_id)
        conn = replace(conn, account_id="")
    else:
        business = {"id": business_id}

    return {
        "business": business,
        "account": account,
        "relationship": relationship,
        **read_page(conn, business_id, RELATIONS[relationship], CATALOG, limit, cursor, basic=BUSINESS),
    }


def promoted_catalog_references(entity):
    promoted = entity.get("promoted_object")
    if not isinstance(promoted, dict):
        return {"reported": False}
    references = {"reported": True}
    for key in ("product_catalog_id", "product_set_id", "boosted_product_set_id"):
        if promoted.get(key) is not None:
            references[key] = numeric_object_id({"id": promoted[key]})
    return references


def ad_set_catalog(owner, account_id, ad_set_id):
    conn = meta_reporting.personal(owner, account_id)
    ad_set = meta_reporting.entity(conn, "adset", ad_set_id, extra_fields="promoted_object")
    campaign_id = numeric_object_id({"id": ad_set.get("campaign_id")})
    campaign = meta_reporting.entity(conn, "campaign", campaign_id, extra_fields="promoted_object")
    return {
        "account_id": account_id,
        "campaign_id": campaign_id,
        "ad_set_id": ad_set_id,
        "campaign": promoted_catalog_references(campaign),
        "ad_set": promoted_catalog_references(ad_set),
    }


def list_catalog_resources(owner, catalog_id, kind, limit, cursor):
    conn = connection(owner)
    return catalog_resources(conn, catalog_id, kind, limit, cursor)


def catalog_resources(conn, catalog_id, kind, limit, cursor):
    edge, fields = RESOURCES[kind]
    # The edge already scopes results to this exact catalog. A separate catalog
    # node lookup may require wider business metadata permissions than the edge.
    basic = ("id", "retailer_id") if kind == "products" else ("id", "name")
    return {
        "catalog": {"id": catalog_id},
        "kind": kind,
        **read_page(conn, catalog_id, edge, fields, limit, cursor, basic=basic),
    }


def unavailable(exc):
    if exc.code not in {10, 100, 200}:
        raise exc
    return {"status": "unavailable", "meta_code": exc.code, **exc.diagnostics}


def ad_catalog_context(conn, ad_id):
    ad = meta_reporting.entity(conn, "ad", ad_id, extra_fields="creative")
    creative_id = meta_ad_creatives.creative_id(ad)
    creative, reduced = with_supported_fields(
        lambda projection: graph_read(conn, object_id=creative_id, params={"fields": projection}),
        "id,account_id,product_set_id",
        "id,account_id",
    )
    if str(creative.get("account_id")) != conn.account_id or numeric_object_id(creative) != creative_id:
        raise WriteBlocked("Meta bekräftade inte att annonsmaterialet tillhör kontot.")
    ad_set_id = numeric_object_id({"id": ad["adset_id"]})
    campaign_id = numeric_object_id({"id": ad["campaign_id"]})
    ad_set = meta_reporting.entity(conn, "adset", ad_set_id, extra_fields="promoted_object")
    campaign = meta_reporting.entity(conn, "campaign", campaign_id, extra_fields="promoted_object")
    if str(ad_set["campaign_id"]) != campaign_id:
        raise WriteBlocked("Annonsen och annonsuppsättningen pekar på olika kampanjer.")
    return {
        "account_id": conn.account_id,
        "ad_id": ad_id,
        "creative_id": creative_id,
        "ad_set_id": ad_set_id,
        "campaign_id": campaign_id,
        "creative": (
            {"reported": False, "field_projection": "basic"} if reduced
            else promoted_catalog_references({"promoted_object": creative})
        ),
        "ad_set": promoted_catalog_references(ad_set),
        "campaign": promoted_catalog_references(campaign),
    }


def product_set(conn, product_set_id):
    data = graph_read(
        conn, object_id=product_set_id, params={"fields": "id,name,product_catalog{id,name}"}
    )
    result = identity(data, product_set_id)
    parent = data.get("product_catalog")
    if isinstance(parent, dict):
        result["catalog"] = identity(parent, numeric_object_id(parent))
    return result


def sampled_product_feeds(conn, product_set_id):
    limit = 10
    try:
        data = graph_read(
            conn, "/products", object_id=product_set_id,
            params={"fields": "id,product_feed{id,name}", "limit": limit},
        )
    except meta_images.MetaRejected as exc:
        return unavailable(exc)
    rows = edge_rows(data, limit)
    feeds = {}
    for row in rows:
        feed = row.get("product_feed")
        if isinstance(feed, dict) and feed.get("id"):
            identifier = numeric_object_id(feed)
            feeds[identifier] = identity(feed, identifier)
    return {"status": "sample", "items": list(feeds.values()), "sampled_products": len(rows)}


def trace_ad(owner, account_id, ad_id):
    conn = meta_reporting.personal(owner, account_id)
    result = ad_catalog_context(conn, ad_id)
    creative, ad_set, campaign = (result[key] for key in ("creative", "ad_set", "campaign"))
    chosen_set = (
        creative.get("product_set_id") or ad_set.get("product_set_id")
        or campaign.get("product_set_id")
    )
    result["product_set_id"] = chosen_set
    catalog_ids = {
        source["product_catalog_id"]
        for source in (creative, ad_set, campaign) if "product_catalog_id" in source
    }
    if chosen_set:
        try:
            resolved = product_set(conn, chosen_set)
        except meta_images.MetaRejected as exc:
            result["product_set_lookup"] = unavailable(exc)
        else:
            result["product_set_lookup"] = {"status": "read", **resolved}
            if "catalog" in resolved:
                catalog_ids.add(resolved["catalog"]["id"])
    if len(catalog_ids) > 1:
        return {**result, "catalog_status": "conflict", "catalog_ids": sorted(catalog_ids)}
    if catalog_ids:
        catalog_id = next(iter(catalog_ids))
        result["catalog_id"] = catalog_id
        try:
            result["feed_lookup"] = {
                "status": "catalog",
                **catalog_resources(conn, catalog_id, "feeds", 25, None),
            }
        except meta_images.MetaRejected as exc:
            result["feed_lookup"] = unavailable(exc)
        else:
            if result["feed_lookup"]["items"]:
                return result
    if chosen_set:
        result["product_feed_sample"] = sampled_product_feeds(conn, chosen_set)
    return result


def feed_source(feed):
    details = scalar_fields(feed, ("country", "default_currency", "ingestion_source_type", "configuration_source_name"))
    schedule = feed.get("schedule")
    if isinstance(schedule, dict):
        details.update(scalar_fields(schedule, ("interval", "interval_count")))
        raw_url = schedule.get("url")
        if isinstance(raw_url, str):
            try:
                url = urlsplit(raw_url)
                if url.scheme in {"http", "https"} and url.hostname:
                    details["fetch_host"] = url.hostname
            except ValueError:
                pass
    return details


def list_feed_uploads(owner, feed_id, limit, cursor):
    return feed_uploads(connection(owner), feed_id, limit, cursor)


def feed_uploads(conn, feed_id, limit, cursor):
    def fetch(fields):
        return graph_read(conn, object_id=feed_id, params={"fields": fields})

    try:
        feed, reduced = with_supported_fields(
            fetch, FEED_SOURCE_FIELDS, FEED_SOURCE_FIELDS.replace(",interval_count", "")
        )
        projection = "detailed_without_interval_count" if reduced else "detailed"
    except meta_images.MetaRejected as exc:
        if exc.code != 100:
            raise
        feed = fetch("id,name,latest_upload{id}")
        projection = "basic"
    resolved = identity(feed, feed_id)
    latest = feed.get("latest_upload")
    latest_id = numeric_object_id(latest) if isinstance(latest, dict) and latest.get("id") else None
    return {
        "feed": resolved,
        "source": feed_source(feed),
        "source_projection": projection,
        "latest_upload_id": latest_id,
        **read_page(conn, feed_id, "/uploads", UPLOAD, limit, cursor, basic=("id", "start_time", "end_time")),
    }


def list_upload_errors(owner, upload_id, limit, cursor):
    return upload_errors(connection(owner), upload_id, limit, cursor)


def upload_errors(conn, upload_id, limit, cursor):
    result = read_page(
        conn, upload_id, "/errors", UPLOAD_ERROR_DETAILS, limit, cursor,
        basic=UPLOAD_ERROR, require_numeric_id=False,
    )
    for item in result["items"]:
        for field in ("summary", "description"):
            text = item.get(field)
            if not isinstance(text, str) or re.search(
                r"://|(?:access[_ -]?token|password|signature|secret)\s*[:=]",
                text,
                re.IGNORECASE,
            ):
                item.pop(field, None)
    return {"upload_id": upload_id, **result}


def list_error_samples(owner, error_id, limit, cursor):
    conn = connection(owner)
    return {
        "error_id": error_id,
        **read_page(
            conn, error_id, "/samples", ERROR_SAMPLE, limit, cursor,
            require_numeric_id=False,
        ),
    }


def find_product(owner, catalog_id, retailer_id, limit, cursor):
    conn = connection(owner)

    def fetch(fields):
        return graph_read(
            conn, "/products", object_id=catalog_id,
            params={
                "fields": ",".join(fields),
                "filter": json.dumps({"retailer_id": {"eq": retailer_id}}),
                **meta_reporting.paging_params(limit, cursor),
            },
        )

    data, reduced = with_supported_fields(fetch, PRODUCT, ("id", "retailer_id"))
    items = []
    for row in edge_rows(data, limit):
        if row.get("retailer_id") != retailer_id:
            raise WriteBlocked("Meta bekräftade inte att SKU-filtret användes.")
        items.append({**scalar_fields(row, PRODUCT), "id": numeric_object_id(row)})
    return {
        "catalog_id": catalog_id,
        "retailer_id": retailer_id,
        "items": items,
        "next_cursor": meta_reporting.next_cursor(data),
        **({"field_projection": "basic"} if reduced else {}),
    }


def inspect_product(owner, catalog_id, product_id):
    conn = connection(owner)
    return catalog_product(conn, catalog_id, product_id)


def catalog_product(conn, catalog_id, product_id, *, extra=()):
    specs = tuple(dict.fromkeys((*PRODUCT, "product_catalog{id,name}", "product_feed{id,name}", *extra)))
    row = graph_read(conn, object_id=product_id, params={"fields": ",".join(specs)})
    identity(row, product_id)
    parent = row.get("product_catalog")
    if not isinstance(parent, dict) or numeric_object_id(parent) != catalog_id:
        raise WriteBlocked("Meta bekräftade inte att produkten tillhör den valda katalogen.")
    result = {
        **scalar_fields(row, (*PRODUCT, *extra)),
        "id": product_id,
        "catalog": identity(parent, catalog_id),
    }
    feed = row.get("product_feed")
    if isinstance(feed, dict) and feed.get("id"):
        result["feed"] = identity(feed, numeric_object_id(feed))
    elif feed:
        result["feed_unresolved"] = True
    return result
