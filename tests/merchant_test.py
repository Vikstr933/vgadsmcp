from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from ads_mcp import (
    merchant as api,
    merchant_sheets as sheets,
    merchant_shipping as shipping,
    merchant_sources as sources,
    merchant_workflow as workflow,
)
from ads_mcp.merchant_approval import review_html
from ads_mcp.write_policy import WriteBlocked

ACCOUNT = {"name": "accounts/42", "accountName": "Butiken <test>"}
SOURCE = {"name": "accounts/42/dataSources/67", "input": "API"}
KEY = "c3Z-U0V-c2t1LzEyMw"


@pytest.fixture
def merchant_store(monkeypatch):
    store = Mock()
    monkeypatch.setattr(workflow, "MerchantStore", lambda _: store)
    monkeypatch.setattr(
        workflow,
        "policy",
        lambda: SimpleNamespace(base_url="https://viks.test"),
    )
    monkeypatch.setattr(
        api, "session", lambda _, **kwargs: nullcontext("client")
    )
    monkeypatch.setattr(api, "get_account", lambda client, account: ACCOUNT)
    monkeypatch.setattr(api, "get_source", lambda client, name: SOURCE)
    product = {
        "base64EncodedName": f"accounts/42/products/{KEY}",
        "offerId": "sku/123",
        "dataSource": SOURCE["name"],
        "productAttributes": {"title": "Gammalt namn", "brand": "Store"},
        "productStatus": {
            "lastUpdateDate": "2026-12-01T10:00:00Z",
            "destinationStatuses": [{"disapprovedCountries": ["SE"]}],
        },
    }
    monkeypatch.setattr(api, "get_product", lambda client, name: product)

    def advance(plan_id, expected, target, *, owner, result=None):
        current = store.get.return_value
        assert current["owner"] == owner
        assert current["status"] == expected
        current["status"] = target
        if result is not None:
            current["result"] = result
        return current

    store.transition.side_effect = advance
    store.create.side_effect = lambda plan: setattr(
        store.get, "return_value", plan
    )
    return store, product


@pytest.fixture
def shipping_settings():
    return {
        "name": "accounts/42/shippingSettings",
        "etag": "reviewed-version",
        "warehouses": [{"name": "Lager", "shippingAddress": {"city": "Malmö"}}],
        "services": [
            {
                "serviceName": "Paket <SE>",
                "active": True,
                "deliveryCountries": ["SE"],
                "currencyCode": "SEK",
                "deliveryTime": {"maxTransitDays": 3},
                "minimumOrderValue": {
                    "amountMicros": "10000000",
                    "currencyCode": "SEK",
                },
                "rateGroups": [
                    {
                        "name": "Ordinarie",
                        "applicableShippingLabels": ["standard"],
                        "singleValue": {
                            "flatRate": shipping.price(59000000, "SEK")
                        },
                    },
                    {
                        "name": "Övriga",
                        "mainTable": {
                            "rowHeaders": {"postalCodeGroupNames": ["zon 1"]},
                            "rows": [{"cells": [{"noShipping": True}]}],
                        },
                    },
                ],
            },
            {"serviceName": "Norge", "deliveryCountries": ["NO"]},
        ],
    }


SHIPPING_TARGET = {
    "service_name": "Paket <SE>",
    "country": "SE",
    "currency": "SEK",
    "rate_group": "Ordinarie",
}


def new_shipping_service(**changes):
    return shipping.NewShippingService(
        **{
            "service_name": "Standardfrakt <NO>",
            "country": "NO",
            "currency": "NOK",
            "active": True,
            "flat_rate": "0",
            "min_handling_days": 0,
            "max_handling_days": 1,
            "min_transit_days": 3,
            "max_transit_days": 5,
            "cutoff": {"time": "14:00", "time_zone": "Europe/Oslo"},
            **changes,
        }
    )


def test_new_shipping_service_preserves_existing_services_and_warehouses(
    monkeypatch, merchant_store, shipping_settings
):
    store, _ = merchant_store
    google = Mock(return_value=shipping_settings)
    monkeypatch.setattr(api, "request", google)
    proposal = workflow.preview_create_shipping_service(
        "member", "42", new_shipping_service(service_name="Norsk standard")
    )
    saved = store.get.return_value
    plan_id = proposal["plan_id"]
    assert proposal["shipping"]["existing_services_in_country"] == [
        {"name": "Norge", "active": False}
    ]
    assert proposal["shipping"]["after"]["flat_rate"] == shipping.price(
        0, "NOK"
    )
    browser = review_html(saved["change"])
    assert "14.00 · Europe/Oslo" in browser
    assert "oavsett datakälla" in browser
    assert "Befintliga frakttjänster i landet" in browser
    for owner in ("other", "member"):
        with pytest.raises(WriteBlocked):
            workflow.apply(owner, plan_id)
    assert [call.args[1] for call in google.call_args_list] == ["GET"]

    saved["status"] = "approved"
    assert workflow.apply("member", plan_id)["shipping_submitted"]
    expected_service = {
        "serviceName": "Norsk standard",
        "active": True,
        "deliveryCountries": ["NO"],
        "currencyCode": "NOK",
        "shipmentType": "DELIVERY",
        "deliveryTime": {
            "minHandlingDays": 0,
            "maxHandlingDays": 1,
            "minTransitDays": 3,
            "maxTransitDays": 5,
            "cutoffTime": {"hour": 14, "minute": 0, "timeZone": "Europe/Oslo"},
        },
        "rateGroups": [
            {
                "applicableShippingLabels": [],
                "singleValue": {
                    "flatRate": {"amountMicros": "0", "currencyCode": "NOK"}
                },
            }
        ],
    }
    assert len(shipping_settings["services"]) == 2
    payload = {
        **shipping_settings,
        "services": [*shipping_settings["services"], expected_service],
    }
    google.assert_called_with(
        "client",
        "POST",
        "/accounts/v1/accounts/42/shippingSettings:insert",
        json=payload,
    )
    assert workflow.apply("member", plan_id)["shipping_submitted"]
    assert [call.args[1] for call in google.call_args_list] == [
        "GET",
        "GET",
        "POST",
    ]
    assert not workflow.status("member", plan_id, True)[
        "expected_shipping_service_visible"
    ]
    google.return_value = deepcopy(payload)
    actual = google.return_value["services"][-1]
    del actual["rateGroups"][0]["singleValue"]["flatRate"]["amountMicros"]
    del actual["deliveryTime"]["cutoffTime"]["minute"]
    assert workflow.status("member", plan_id, True)[
        "expected_shipping_service_visible"
    ]
    actual["deliveryTime"]["maxTransitDays"] = 6
    assert not workflow.status("member", plan_id, True)[
        "expected_shipping_service_visible"
    ]


def test_new_shipping_service_uses_blank_etag_only_for_empty_config(
    monkeypatch, merchant_store, shipping_settings
):
    google = Mock(return_value={"name": shipping_settings["name"]})
    monkeypatch.setattr(api, "request", google)
    service = new_shipping_service(
        flat_rate="49",
        free_shipping_over="499",
        shipping_labels=["no-shopping"],
        active=False,
        cutoff=None,
    )
    proposal = shipping.prepare_new_service("client", "42", service)
    settings = shipping.replacement("client", "42", proposal)
    assert settings["etag"] == ""
    group = settings["services"][0]["rateGroups"][0]
    assert group["applicableShippingLabels"] == ["no-shopping"]
    assert shipping.simple_rate(group, "NOK") == {
        "flat_rate": 49_000_000,
        "free_shipping_over": 499_000_000,
    }
    google.return_value = {**shipping_settings, "etag": ""}
    with pytest.raises(WriteBlocked, match="versionsmarkör"):
        shipping.prepare_new_service("client", "42", service)


def test_new_shipping_service_rejects_duplicate_name_and_conflicting_changes(
    monkeypatch, merchant_store, shipping_settings
):
    store, _ = merchant_store
    google = Mock(return_value=shipping_settings)
    monkeypatch.setattr(api, "request", google)
    with pytest.raises(WriteBlocked, match="namnet finns redan"):
        workflow.preview_create_shipping_service(
            "member", "42", new_shipping_service(service_name="norge")
        )
    plan_id = workflow.preview_create_shipping_service(
        "member", "42", new_shipping_service()
    )["plan_id"]
    store.get.return_value["status"] = "approved"
    shipping_settings["etag"] = "edited-elsewhere"
    assert workflow.apply("member", plan_id)["status"] == "failed"
    assert all(call.args[1] == "GET" for call in google.call_args_list)


def test_shipping_approval_only_changes_selected_rate_group(
    monkeypatch, merchant_store, shipping_settings
):
    store, _ = merchant_store
    google = Mock(return_value=shipping_settings)
    monkeypatch.setattr(api, "request", google)
    preview = workflow.preview_shipping(
        "member", "42", SHIPPING_TARGET, "49.95", "499.99"
    )
    plan = store.get.return_value
    plan_id = preview["plan_id"]
    assert preview["shipping"]["before"]["flat_rate"] == shipping.price(
        59000000, "SEK"
    )
    assert "Paket &lt;SE&gt;" in review_html(plan["change"])
    assert "Fri frakt vid ordervärde över" in review_html(plan["change"])
    with pytest.raises(WriteBlocked):
        workflow.apply("other", plan_id)
    with pytest.raises(WriteBlocked):
        workflow.apply("member", plan_id)
    google.assert_called_once_with(
        "client", "GET", "/accounts/v1/accounts/42/shippingSettings"
    )

    plan["status"] = "approved"
    assert workflow.apply("member", plan_id)["shipping_submitted"]
    expected = deepcopy(shipping_settings)
    group = expected["services"][0]["rateGroups"][0]
    del group["singleValue"]
    group["mainTable"] = {
        "rowHeaders": {
            "prices": [
                shipping.price(499990000, "SEK"),
                shipping.price(-1, "SEK"),
            ]
        },
        "rows": [
            {"cells": [{"flatRate": shipping.price(49950000, "SEK")}]},
            {"cells": [{"flatRate": shipping.price(0, "SEK")}]},
        ],
    }
    google.assert_called_with(
        "client",
        "POST",
        "/accounts/v1/accounts/42/shippingSettings:insert",
        json=expected,
    )
    assert "singleValue" in shipping_settings["services"][0]["rateGroups"][0]
    assert workflow.apply("member", plan_id)["shipping_submitted"]
    assert [call.args[1] for call in google.call_args_list] == [
        "GET",
        "GET",
        "POST",
    ]
    expected["etag"] = "new-version"
    google.return_value = expected
    assert workflow.status("member", plan_id, True)[
        "expected_shipping_rate_visible"
    ]

    next_preview = workflow.preview_shipping(
        "member", "42", SHIPPING_TARGET, "39", None
    )
    assert next_preview["shipping"]["after"][
        "free_shipping_over"
    ] == shipping.price(499990000, "SEK")


def test_shipping_preview_rejects_ambiguous_and_complex_rates(
    monkeypatch, merchant_store, shipping_settings
):
    google = Mock(return_value=shipping_settings)
    monkeypatch.setattr(api, "request", google)
    for target, reason in [
        ({**SHIPPING_TARGET, "rate_group": None}, "exakt en prisgrupp"),
        ({**SHIPPING_TARGET, "rate_group": "Övriga"}, "fast pris"),
        ({**SHIPPING_TARGET, "country": "NO"}, "valda landet"),
        ({**SHIPPING_TARGET, "currency": "NOK"}, "Valutan"),
    ]:
        with pytest.raises(WriteBlocked, match=reason):
            workflow.preview_shipping("member", "42", target, "49", None)
    store, _ = merchant_store
    store.create.assert_not_called()
    assert all(call.args[1] == "GET" for call in google.call_args_list)


def test_shipping_rejects_changed_settings_before_post(
    monkeypatch, merchant_store, shipping_settings
):
    store, _ = merchant_store
    google = Mock(return_value=shipping_settings)
    monkeypatch.setattr(api, "request", google)
    plan_id = workflow.preview_shipping(
        "member", "42", SHIPPING_TARGET, "49", None
    )["plan_id"]
    store.get.return_value["status"] = "approved"
    shipping_settings["etag"] = "edited-elsewhere"
    result = workflow.apply("member", plan_id)
    assert result["status"] == "failed"
    assert "Skapa och godkänn ett nytt förslag" in result["message"]
    assert [call.args[1] for call in google.call_args_list] == ["GET", "GET"]


def preview():
    repair = api.ProductRepair(
        product_key=KEY, title="Nytt namn", brand="Store"
    )
    return workflow.preview_repairs("member", "42", [repair])


def test_trace_groups_products_by_source_country_issue_and_destination(
    monkeypatch, merchant_store
):
    source_name = SOURCE["name"]
    issue = {
        "code": "image_error",
        "attribute": "image_link",
        "severity": "DISAPPROVED",
        "reportingContext": "SHOPPING_ADS",
        "applicableCountries": ["SE", "SE", "NO"],
    }
    product = {
        "name": "accounts/42/products/sv~SE~sku",
        "base64EncodedName": f"accounts/42/products/{KEY}",
        "offerId": "sku",
        "dataSource": source_name,
        "productStatus": {
            "itemLevelIssues": [
                issue,
                issue,
                {**issue, "severity": "NOT_IMPACTED"},
            ]
        },
    }
    google = Mock(
        side_effect=[
            {
                "products": [
                    product,
                    {
                        **product,
                        "name": "accounts/42/products/sv~SE~archived",
                        "archived": True,
                    },
                ],
                "nextPageToken": "more",
            },
            {
                "dataSources": [
                    {
                        "name": source_name,
                        "displayName": "Sverige",
                        "input": "FILE",
                        "fileInput": {
                            "fileInputType": "FETCH",
                            "fetchSettings": {
                                "fetchUri": "https://feeds.woolytech.com/secret/path?token=abc",
                                "password": "also-secret",
                            },
                        },
                    }
                ]
            },
        ]
    )
    monkeypatch.setattr(api, "request", google)
    result = sources.trace("member", "42", "DISAPPROVED", None)
    assert result["products_scanned"] == 2
    assert result["affected_products"] == 1
    assert result["next_page_token"] == "more"
    assert {group["country"] for group in result["issue_groups"]} == {
        "SE",
        "NO",
    }
    for group in result["issue_groups"]:
        assert group["product_count"] == 1
        assert group["source"]["provider_hint"] == "multifeed"
        assert group["source"]["repair_at"] == "multifeed_or_store"
        assert "feed-editor-media" in group["multifeed_review"]["documentation"]
    assert "secret" not in repr(result)


@pytest.fixture
def sheet_source(monkeypatch, merchant_store):
    store, product = merchant_store
    current_source = {
        **SOURCE,
        "input": "FILE",
        "displayName": "Folkness SE",
        "fileInput": {
            "fileInputType": "GOOGLE_SHEETS",
            "fetchSettings": {
                "fetchUri": "https://docs.google.com/spreadsheets/d/sheetid123456/edit#gid=13"
            },
        },
    }
    merchant_request = Mock(return_value=current_source)
    monkeypatch.setattr(api, "request", merchant_request)
    monkeypatch.setattr(
        sheets, "session", lambda _: nullcontext("sheets_client")
    )
    value = {"data": "https://shop.example/old.png"}
    ids = [[product["offerId"]]]
    write = Mock()

    def request(client, method, sheet_id, suffix="", **kwargs):
        assert client == "sheets_client"
        assert sheet_id == "sheetid123456"
        if method == "POST":
            assert suffix == ":batchUpdate"
            write(kwargs["json"])
            value["data"] = kwargs["json"]["requests"][0]["findReplace"][
                "replacement"
            ]
            return {"replies": [{"findReplace": {"occurrencesChanged": 1}}]}
        return {
            "spreadsheetId": sheet_id,
            "properties": {"title": "Källblad"},
            "sheets": [
                {
                    "properties": {
                        "sheetId": 13,
                        "title": "Produkter",
                        "sheetType": "GRID",
                        "gridProperties": {"rowCount": 1000},
                    }
                }
            ],
        }

    def cells(client, spreadsheet_id, tab, cell):
        assert tab == "Produkter"
        return {
            "1:1": [["id", "image_link"]],
            "A2:A1000": ids,
            "B2": [[value["data"]]],
        }[cell]

    monkeypatch.setattr(sheets, "request", request)
    monkeypatch.setattr(sheets, "read_cells", cells)
    return store, current_source, write, value, ids


def test_repair_updates_verified_sheet_cell_once_after_owner_approval(
    sheet_source,
):
    store, _, write, value, _ = sheet_source
    new = "https://shop.example/new.png"
    proposal = workflow.preview_sheet_repair(
        "member", "42", KEY, "image_link", new
    )
    plan_id = proposal["plan_id"]
    plan = store.get.return_value
    assert proposal["sheet_repair"]["cell"] == "B2"
    assert "Källblad" in review_html(plan["change"])
    with pytest.raises(WriteBlocked):
        workflow.apply("someone_else", plan_id)
    with pytest.raises(WriteBlocked):
        workflow.apply("member", plan_id)
    write.assert_not_called()
    plan["status"] = "approved"
    receipt = workflow.apply("member", plan_id)
    assert receipt["status"] == "applied"
    assert receipt["expected_source_value_visible"]
    write.assert_called_once_with(
        {
            "requests": [
                {
                    "findReplace": {
                        "find": "https://shop.example/old.png",
                        "replacement": new,
                        "matchCase": True,
                        "matchEntireCell": True,
                        "includeFormulas": False,
                        "range": {
                            "sheetId": 13,
                            "startRowIndex": 1,
                            "endRowIndex": 2,
                            "startColumnIndex": 1,
                            "endColumnIndex": 2,
                        },
                    }
                }
            ]
        }
    )
    assert workflow.apply("member", plan_id)["status"] == "applied"
    write.assert_called_once()
    assert workflow.status("member", plan_id, True)["data_source_id"] == "67"
    assert value["data"] == new


def test_missing_sheets_consent_resumes_same_approval(
    monkeypatch, sheet_source
):
    from ads_mcp import connections, linkedin_auth

    store, _, write, _, _ = sheet_source
    valid_session = sheets.session
    ticket_store = Mock()
    ticket = "t" * 43
    ticket_store.issue.return_value = ticket
    monkeypatch.setattr(linkedin_auth, "connection_store", lambda: ticket_store)
    monkeypatch.setenv(
        "GOOGLE_ADS_MCP_OAUTH_CLIENT_SECRET", "test-sheet-crypto"
    )
    save = Mock()
    monkeypatch.setattr(connections.google_grant, "save", save)

    def requires_consent(_):
        raise sheets.ConsentRequired("grant missing")

    monkeypatch.setattr(sheets, "session", requires_consent)
    new_image = "https://shop.example/consent.png"
    result = workflow.preview_sheet_repair(
        "member", "42", KEY, "image_link", new_image
    )
    assert result["status"] == "google_consent_required"
    assert (
        result["consent_url"]
        == f"https://viks.test{sheets.CONSENT_PATH}/{ticket}"
    )
    kind, record = ticket_store.issue.call_args.args
    assert kind == sheets.CONSENT_TICKET and record["owner"] == "member"
    assert new_image not in repr(record)
    store.create.assert_not_called()
    write.assert_not_called()

    ticket_store.peek.return_value = ticket_store.consume.return_value = record
    with pytest.raises(WriteBlocked):
        workflow.finish_sheet_consent("other", ticket, {})
    ticket_store.consume.assert_not_called()
    token = {"access_token": "mock"}
    monkeypatch.setattr(sheets, "session", valid_session)
    proposal = workflow.finish_sheet_consent("member", ticket, token)
    assert proposal["plan_id"] == result["plan_id"]
    assert proposal["status"] == "pending_approval"
    assert proposal["sheet_repair"]["after"] == new_image
    save.assert_called_once_with(
        "member", token, connections.google_grant.MERCHANT_SHEETS
    )
    write.assert_not_called()


@pytest.mark.parametrize("changed", ["source", "cell", "duplicate_id"])
def test_sheet_repair_rechecks_source_and_cell_before_write(
    sheet_source, changed
):
    store, source, write, value, ids = sheet_source
    plan_id = workflow.preview_sheet_repair(
        "member", "42", KEY, "image_link", "https://shop.example/new.png"
    )["plan_id"]
    store.get.return_value["status"] = "approved"
    if changed == "source":
        source["fileInput"]["fetchSettings"][
            "fetchUri"
        ] = "https://docs.google.com/spreadsheets/d/another-sheet-id/edit"
    if changed == "cell":
        value["data"] = "https://shop.example/concurrent.png"
    if changed == "duplicate_id":
        ids.append(ids[0])
    assert workflow.apply("member", plan_id)["status"] == "failed"
    write.assert_not_called()


@pytest.mark.parametrize("value", ["", '=IMAGE("https://example.test/")'])
def test_sheet_repair_protects_empty_cells_and_formulas(sheet_source, value):
    store, _, write, current, _ = sheet_source
    current["data"] = value
    with pytest.raises(WriteBlocked, match="manuell rättelse"):
        workflow.preview_sheet_repair(
            "member", "42", KEY, "image_link", "https://shop.example/new.png"
        )
    store.create.assert_not_called()
    write.assert_not_called()


def test_repairs_require_owner_and_approval_then_patch_only_reviewed_fields(
    monkeypatch, merchant_store
):
    store, product = merchant_store
    patch_request = Mock(return_value={})
    monkeypatch.setattr(api, "request", patch_request)

    proposal = preview()
    plan = store.get.return_value
    plan_id = proposal["plan_id"]
    assert (
        proposal["approval_url"]
        == f"https://viks.test/merchant/approvals/{plan_id}"
    )
    assert proposal["repairs"][0]["before"] == {"title": "Gammalt namn"}
    assert proposal["repairs"][0]["after"] == {"title": "Nytt namn"}
    assert "Butiken &lt;test&gt;" in review_html(plan["change"])
    with pytest.raises(WriteBlocked):
        workflow.apply("someone_else", plan_id)
    with pytest.raises(WriteBlocked):
        workflow.apply("member", plan_id)
    patch_request.assert_not_called()

    plan["status"] = "approved"
    assert workflow.apply("member", plan_id)["status"] == "applied"
    patch_request.assert_called_once_with(
        "client",
        "PATCH",
        f"/products/v1/accounts/42/productInputs/{KEY}",
        params={
            "dataSource": SOURCE["name"],
            "updateMask": "productAttributes.title",
        },
        json={
            "name": f"accounts/42/productInputs/{KEY}",
            "productAttributes": {"title": "Nytt namn"},
        },
    )
    assert workflow.apply("member", plan_id)["submitted"] == [KEY]
    assert patch_request.call_count == 1
    assert not workflow.status("member", plan_id, True)["products"][0][
        "expected_fields_visible"
    ]
    product["productAttributes"]["title"] = "Nytt namn"
    after = workflow.status("member", plan_id, True)["products"][0]
    assert (
        after["expected_fields_visible"] and not after["google_status_updated"]
    )
    assert after["status"]["destinationStatuses"][0][
        "disapprovedCountries"
    ] == ["SE"]


def test_stale_product_and_file_source_are_blocked(monkeypatch, merchant_store):
    store, product = merchant_store
    outgoing = Mock()
    monkeypatch.setattr(api, "request", outgoing)
    plan_id = preview()["plan_id"]
    store.get.return_value["status"] = "approved"
    product["productAttributes"]["title"] = "Uppdaterat i butiken"
    assert workflow.apply("member", plan_id)["status"] == "failed"
    outgoing.assert_not_called()
    monkeypatch.setattr(
        api, "get_source", lambda *_: {**SOURCE, "input": "FILE"}
    )
    with pytest.raises(WriteBlocked, match="originalflödet"):
        preview()


def test_fetch_requires_approval_and_reports_observed_upload(
    monkeypatch, merchant_store
):
    store, _ = merchant_store
    monkeypatch.setattr(
        api,
        "get_source",
        lambda *_: {
            **SOURCE,
            "input": "FILE",
            "fileInput": {"fileInputType": "FETCH"},
        },
    )
    status = Mock(return_value={"uploadTime": "2026-12-01T10:00:00Z"})
    monkeypatch.setattr(api, "upload_status", status)
    outgoing = Mock(return_value={})
    monkeypatch.setattr(api, "request", outgoing)

    plan_id = workflow.preview_fetch("member", "42", "67")["plan_id"]
    outgoing.assert_not_called()
    store.get.return_value["status"] = "approved"
    assert workflow.apply("member", plan_id)["feed_requested"]
    outgoing.assert_called_once_with(
        "client", "POST", "/datasources/v1/accounts/42/dataSources/67:fetch"
    )
    assert not workflow.status("member", plan_id, True)["new_upload_observed"]
    status.return_value = {
        "uploadTime": "2026-12-01T11:00:00Z",
        "processingState": "FAILED",
    }
    result = workflow.status("member", plan_id, True)
    assert result["new_upload_observed"]
    assert result["latest_upload"]["processingState"] == "FAILED"


def test_repair_rejects_bad_gtin_and_serializes_false_and_price():
    with pytest.raises(ValidationError):
        api.ProductRepair(product_key=KEY, gtins=["9780007350897"])
    assert api.ProductRepair(
        product_key=KEY,
        identifier_exists=False,
        price={"amount_micros": 12500000, "currency_code": "SEK"},
    ).attributes() == {
        "identifierExists": False,
        "price": {"amountMicros": "12500000", "currencyCode": "SEK"},
    }


def test_browser_approval_requires_member_and_exact_proof(
    monkeypatch, merchant_store
):
    import re
    from starlette.applications import Starlette
    from starlette.routing import Route
    from starlette.testclient import TestClient
    from ads_mcp import membership, merchant_approval

    store, _ = merchant_store
    settings = SimpleNamespace(
        base_url="https://viks.test", approval_secret="x" * 40
    )
    monkeypatch.setattr(workflow, "policy", lambda: settings)

    async def signed_in(request):
        return request.headers.get("x-member", "member"), None

    monkeypatch.setattr(merchant_approval, "browser_identity", signed_in)
    monkeypatch.setattr(
        membership, "config", lambda **_: {"base_url": "https://viks.test"}
    )
    app = Starlette(
        routes=[
            Route(
                "/merchant/approvals/{plan_id}",
                merchant_approval.approval_page,
                methods=["GET", "POST"],
            ),
        ]
    )
    client = TestClient(
        app,
        base_url="https://viks.test",
        headers={"origin": "https://viks.test"},
    )
    url = "/merchant/approvals/" + preview()["plan_id"]
    assert client.get(url, headers={"x-member": "other"}).status_code == 409
    rendered = client.get(url)
    assert rendered.status_code == 200 and "Gammalt namn" in rendered.text
    csrf = re.search(r'name="csrf" value="([a-f0-9]+)"', rendered.text)[1]
    assert (
        client.post(url, data={"csrf": "bad", "confirm": "Godkänn"}).status_code
        == 409
    )
    assert (
        client.post(url, data={"csrf": csrf, "confirm": "Godkänn"}).status_code
        == 200
    )
    assert store.get.return_value["status"] == "approved"
    assert (
        client.post(url, data={"csrf": csrf, "confirm": "Godkänn"}).status_code
        == 409
    )


def test_merchant_registration_error_extracts_project_without_echoing_raw_google_text():
    import httpx

    response = httpx.Response(
        401,
        json={
            "error": {
                "message": "GCP project with id example-viks and number 123456789 is not registered with the merchant account. PRIVATE",
                "status": "UNAUTHENTICATED",
            }
        },
    )
    result = api.MerchantError(response).diagnostic()
    assert result["reason"] == "GCP_NOT_REGISTERED"
    assert "example-viks (123456789)" in result["message"]
    assert "PRIVATE" not in result["message"]


def test_read_only_probe_distinguishes_confirmed_registration(monkeypatch):
    import httpx

    rejected = api.MerchantError(
        httpx.Response(401, json={"error": {"status": "UNAUTHENTICATED"}})
    )

    def open_session(owner, *, read_only):
        assert owner == "member" and read_only
        return nullcontext("client")

    monkeypatch.setattr(api, "session", open_session)
    monkeypatch.setattr(api, "list_accounts", Mock(side_effect=rejected))
    registration = Mock(return_value={"name": "accounts/99"})
    monkeypatch.setattr(api, "request", registration)
    result = api.check_connection("member")
    assert result["registration"] == "verified"
    assert "accounts/99" not in str(result)
    registration.assert_called_once_with(
        "client", "GET", "/accounts/v1/accounts:getAccountForGcpRegistration"
    )


def test_merchant_error_distinguishes_missing_developer_contact_from_oauth_error():
    import httpx

    response = httpx.Response(
        401,
        json={
            "error": {
                "details": [
                    {
                        "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                        "reason": "GCP_NOT_REGISTERED_NO_CONTACT",
                    }
                ]
            }
        },
    )
    assert "aktiv API-utvecklare" in str(api.MerchantError(response))
    expired = httpx.Response(
        401, headers={"WWW-Authenticate": 'Bearer error="invalid_token"'}
    )
    assert api.MerchantError(expired).reason == "INVALID_TOKEN"
