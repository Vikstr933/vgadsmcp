from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from ads_mcp import (
    merchant as api,
    merchant_shipping as shipping,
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
        "warehouses": [
            {"name": "Lager", "shippingAddress": {"city": "Malmö"}}
        ],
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


def test_stale_product_and_file_source_are_blocked(
    monkeypatch, merchant_store
):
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
        client.post(
            url, data={"csrf": "bad", "confirm": "Godkänn"}
        ).status_code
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
