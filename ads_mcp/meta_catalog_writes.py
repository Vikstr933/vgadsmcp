"""Approve a text correction on a product managed directly in Meta."""

from typing import Annotated, Literal

from pydantic import Field

from ads_mcp import meta_catalog
from ads_mcp.write_policy import WriteBlocked

OPERATION = "catalog_product"
ProductField = Literal["name", "description", "brand"]
ProductValue = Annotated[str, Field(min_length=1, max_length=5000)]


def require_scope(conn):
    statuses = meta_catalog.scope_statuses(conn, ("catalog_management",))
    if statuses["catalog_management"] != "granted":
        raise WriteBlocked(
            "Meta bekräftade inte catalog_management. Kontrollera Viks Meta-inloggning och anslut sedan på nytt."
        )


def snapshot(conn, catalog_id, product_id, field):
    product = meta_catalog.catalog_product(conn, catalog_id, product_id, extra=(field,))
    catalog = meta_catalog.graph_read(
        conn, object_id=catalog_id, params={"fields": "id,name,feed_count"}
    )
    target = meta_catalog.identity(catalog, catalog_id)
    if (
        "feed" in product
        or product.get("feed_unresolved")
        or type(catalog.get("feed_count")) is not int
        or catalog["feed_count"] != 0
    ):
        raise WriteBlocked(
            "Kontrollera produktens källa. Kataloger med flöden eller okänd källa hanteras vid källan."
        )
    retailer_id = product.get("retailer_id")
    if not isinstance(retailer_id, str) or not retailer_id or retailer_id.casefold().startswith("shopify_"):
        raise WriteBlocked("Produkten behöver kontrolleras och ändras vid källan.")
    return {
        "catalog": target,
        "product_id": product_id,
        "name": product.get("name", ""),
        "retailer_id": retailer_id,
        "value": product.get(field),
    }


def preview(owner, catalog_id, product_id, field, value):
    from ads_mcp import meta_workflow

    settings = meta_workflow.policy()
    conn = meta_catalog.connection(owner)
    require_scope(conn)
    checked = snapshot(conn, catalog_id, product_id, field)
    value = value.strip()
    if not value or len(value) > {"name": 150, "brand": 100, "description": 5000}[field]:
        raise WriteBlocked("Ange ett giltigt textvärde för produktfältet.")
    if checked["value"] == value:
        raise WriteBlocked("Produkten har redan detta värde.")
    return meta_workflow.save_plan(settings, owner, {
        "operation": OPERATION,
        "customer_id": f"catalog-{catalog_id}",
        "catalog_id": catalog_id,
        "connection_id": conn.connection_id,
        "level": "catalog_product",
        "object": {"id": product_id, "name": checked["name"], "level": "catalog_product"},
        "baseline": checked,
        "field": field,
        "before": checked["value"],
        "after": value,
    })


def review(change):
    before = change["baseline"]
    return {
        "operation": OPERATION,
        "catalog": before["catalog"],
        "object": change["object"],
        "retailer_id": before["retailer_id"],
        "field": change["field"],
        "before": change["before"],
        "after": change["after"],
        "source_confirmation_required": True,
    }


def verify(conn, change):
    result = snapshot(conn, change["catalog_id"], change["object"]["id"], change["field"])
    differences = [
        {"field": key, "expected": expected, "actual": result[key]}
        for key, expected in {
            "value": change["after"], "retailer_id": change["baseline"]["retailer_id"],
        }.items()
        if result[key] != expected
    ]
    return {
        "entity_id": result["product_id"],
        "matches_approved_value": not differences,
        **({"verification_differences": differences} if differences else {}),
    }


def apply(conn, change, send):
    require_scope(conn)
    current = snapshot(conn, change["catalog_id"], change["object"]["id"], change["field"])
    if current != change["baseline"]:
        raise WriteBlocked("Produkten eller katalogen har ändrats. Granska ett nytt förslag.")
    # Product Item updates may return the item or a provider acknowledgement.
    # Only the subsequent read of the same product determines success.
    send("update_catalog_product", object_id=current["product_id"], data={change["field"]: change["after"]})
    return verify(conn, change)
