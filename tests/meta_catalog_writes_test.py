"""Guard Meta catalog changes and paused catalog-ad creation."""

from unittest.mock import patch

import pytest

from ads_mcp import meta_ad_editor, meta_approval, meta_catalog, meta_catalog_writes
from ads_mcp import meta_images, meta_workflow
from ads_mcp.write_policy import WriteBlocked


def test_catalog_product_rejects_external_sources():
    conn = meta_images.Connection("", "token", "personal:member")
    product = {"retailer_id": "sku", "name": "Old", "feed": {"id": "45"}}
    with (
        patch.object(meta_catalog, "catalog_product", return_value=product),
        patch.object(meta_catalog, "graph_read", return_value={"id": "20", "feed_count": 1}),
    ):
        with pytest.raises(WriteBlocked, match="vid källan"):
            meta_catalog_writes.snapshot(conn, "20", "30", "name")


def test_catalog_product_plan_uses_exact_existing_item_and_readback():
    conn = meta_images.Connection("", "token", "personal:member")
    baseline = {
        "catalog": {"id": "20", "name": "Store"}, "product_id": "30",
        "name": "Old", "retailer_id": "SKU", "value": "Old",
    }
    with (
        patch.object(meta_workflow, "policy"),
        patch.object(meta_workflow, "save_plan") as save,
        patch.object(meta_catalog, "connection", return_value=conn),
        patch.object(meta_catalog_writes, "require_scope"),
        patch.object(meta_catalog_writes, "snapshot", side_effect=[baseline, baseline, {**baseline, "value": "New"}]),
        patch.object(meta_images, "graph") as graph,
    ):
        meta_catalog_writes.preview("member", "20", "30", "name", "New")
        change = save.call_args.args[-1]
        assert change["baseline"] == baseline
        assert change["customer_id"] == "catalog-20"
        assert "Rätta produkt" in meta_approval.render_review(change)
        assert meta_workflow.review(change)["source_confirmation_required"]
        graph.assert_not_called()
        result = meta_catalog_writes.apply(conn, change, graph)
        graph.assert_called_once_with("update_catalog_product", object_id="30", data={"name": "New"})
        assert result["matches_approved_value"]

    with (
        patch.object(meta_catalog_writes, "require_scope"),
        patch.object(meta_catalog_writes, "snapshot", return_value={**baseline, "value": "Changed"}),
        patch.object(meta_images, "graph") as graph,
    ):
        with pytest.raises(WriteBlocked, match="har ändrats"):
            meta_catalog_writes.apply(conn, change, graph)
        graph.assert_not_called()


def test_catalog_ad_plan_keeps_explicit_product_set_and_paused_delivery():
    conn = meta_images.Connection("11", "token", "personal:member")
    account = {"id": "11", "name": "Store", "currency": "NOK"}
    details = {
        "ad_id": "12", "ad_set_id": "13", "creative_id": "14",
        "creative": {"product_set_id": "15"}, "ad_set": {},
        "campaign": {"product_catalog_id": "16"},
    }
    ad_set = {"id": "13", "name": "Shop", "configured_status": "ACTIVE"}
    creative = {"id": "14", "product_set_id": "15"}
    with (
        patch.object(meta_ad_editor, "context", return_value=(None, conn, account)),
        patch.object(meta_catalog, "ad_catalog_context", return_value=details),
        patch.object(meta_catalog, "product_set", return_value={"id": "15", "catalog": {"id": "16"}}),
        patch.object(meta_ad_editor, "scope", return_value=ad_set),
        patch.object(meta_ad_editor.creatives, "read", return_value=creative),
        patch.object(meta_ad_editor.creatives, "images", return_value=[]),
        patch.object(meta_workflow, "save_plan") as save,
    ):
        meta_ad_editor.preview_catalog_ad("member", "11", "12", "16", "15", "New ad")
        change = save.call_args.args[-1]
        assert change["operation"] == "create"
        assert change["after"] == {
            "name": "New ad", "adset_id": "13", "status": "PAUSED",
            "creative": {"creative_id": "14"},
        }
        assert change["catalog_source"]["product_set"]["catalog"]["id"] == "16"
        with pytest.raises(WriteBlocked):
            meta_ad_editor.preview_catalog_ad("member", "11", "12", "16", "17", "Wrong set")
        save.assert_called_once()
