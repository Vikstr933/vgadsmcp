"""Read Meta businesses, catalogs and feed imports with the member's grant."""

import re
from dataclasses import replace

from ads_mcp import meta_images, meta_reporting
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
            raise WriteBlocked(
                "Meta nekade åtkomst. Kontrollera din roll för företagsportföljen eller katalogen "
                "samt business_management och catalog_management i Viks Meta-inloggning."
            ) from None
        raise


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


def read_page(conn, object_id, edge, fields, limit, cursor, *, require_numeric_id=True):
    data = graph_read(
        conn,
        edge,
        object_id=object_id,
        params={"fields": ",".join(fields), **meta_reporting.paging_params(limit, cursor)},
    )
    rows = data.get("data")
    if not isinstance(rows, list) or len(rows) > limit or any(
        not isinstance(row, dict) for row in rows
    ):
        raise WriteBlocked("Meta returnerade ingen giltig resultatsida.")
    items = []
    for row in rows:
        item = scalar_fields(row, fields)
        if require_numeric_id:
            item["id"] = numeric_object_id(row)
        items.append(item)
    return {"items": items, "next_cursor": meta_reporting.next_cursor(data)}


def list_businesses(owner, limit, cursor):
    return read_page(connection(owner), None, "/businesses", BUSINESS, limit, cursor)


def list_catalogs(owner, business_id, account_id, relationship, limit, cursor):
    if bool(business_id) == bool(account_id):
        raise WriteBlocked("Ange exakt ett företags-ID eller annonskonto-ID.")
    conn = connection(owner, account_id or "")
    account = None
    if account_id:
        data = graph_read(conn, params={"fields": "id,account_id,name,business{id,name}"})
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
        portfolio = graph_read(conn, object_id=business_id, params={"fields": "id,name"})
        business = identity(portfolio, business_id)

    return {
        "business": business,
        "account": account,
        "relationship": relationship,
        **read_page(conn, business_id, RELATIONS[relationship], CATALOG, limit, cursor),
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
    catalog = graph_read(conn, object_id=catalog_id, params={"fields": "id,name"})
    resolved = identity(catalog, catalog_id)
    edge, fields = RESOURCES[kind]
    return {
        "catalog": resolved,
        "kind": kind,
        **read_page(conn, catalog_id, edge, fields, limit, cursor),
    }


def list_feed_uploads(owner, feed_id, limit, cursor):
    conn = connection(owner)
    feed = graph_read(
        conn, object_id=feed_id, params={"fields": "id,name,latest_upload{id}"}
    )
    resolved = identity(feed, feed_id)
    latest = feed.get("latest_upload")
    latest_id = numeric_object_id(latest) if isinstance(latest, dict) and latest.get("id") else None
    return {
        "feed": resolved,
        "latest_upload_id": latest_id,
        **read_page(conn, feed_id, "/uploads", UPLOAD, limit, cursor),
    }


def list_upload_errors(owner, upload_id, limit, cursor):
    conn = connection(owner)
    return {
        "upload_id": upload_id,
        **read_page(
            conn, upload_id, "/errors", UPLOAD_ERROR, limit, cursor,
            require_numeric_id=False,
        ),
    }
