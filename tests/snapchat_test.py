from datetime import date
from unittest.mock import Mock, AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.requests import Request

from ads_mcp import connections, snapchat as api, snapchat_auth as auth
from ads_mcp import snapchat_workflow as workflow
from ads_mcp.tools import snapchat as tools
from ads_mcp.write_policy import WriteBlocked

ACCOUNT = "12345678-0000-0000-0000-123456789abc"
CAMPAIGN = "22222222-0000-0000-0000-123456789abc"
USER = {"owner": "user"}
DEMO = {
    "id": ACCOUNT,
    "name": "<Demo>",
    "currency": "SEK",
    "timezone": "Europe/Stockholm",
}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setenv("SNAPCHAT_MCP_CLIENT_ID", "app")
    monkeypatch.setenv("SNAPCHAT_MCP_CLIENT_SECRET", "secret")
    monkeypatch.setattr(
        auth,
        "config",
        lambda **kw: {"base_url": "https://viks.test", "encryption": "key"},
    )


def wrap(kind, value):
    return {kind + "s": [{"sub_request_status": "success", kind: value}]}


def org():
    return wrap("organization", {"contact_email": "private", "ad_accounts": [DEMO]})


def test_comparison(monkeypatch):
    call = Mock(
        side_effect=[
            org(),
            wrap("campaign", {"id": CAMPAIGN, "ad_account_id": ACCOUNT}),
            wrap(
                "total_stat",
                {
                    "id": CAMPAIGN,
                    "stats": {"impressions": 50, "swipes": 0, "spend": 1234567},
                },
            ),
            wrap(
                "total_stat", {"id": CAMPAIGN, "stats": {"impressions": 0, "swipes": 1}}
            ),
        ]
    )
    monkeypatch.setattr(api, "get", call)
    result = api.compare(
        "token", ACCOUNT, date(2025, 3, 29), date(2025, 3, 30), CAMPAIGN
    )
    assert result["previous_period"] == ["2025-03-27", "2025-03-28"]
    assert result["previous"]["spend"] == 1.234567
    assert result["change_pct"] == {"impressions": -100, "swipes": None, "spend": None}
    assert call.call_args.kwargs["start_time"] == "2025-03-29T00:00:00+01:00"
    assert call.call_args.kwargs["end_time"] == "2025-03-31T00:00:00+02:00"
    assert "private" not in repr(result)


@pytest.mark.parametrize("kind", ["campaign", "adsquad", "ad"])
@pytest.mark.parametrize(
    "stats,roas,cpa",
    [
        (
            dict(
                spend=12500000,
                conversion_purchases=2,
                conversion_purchases_value=50000000,
            ),
            4.0,
            6.25,
        ),
        (dict(spend=0, conversion_purchases=0), None, None),
        (dict(spend=1000000, conversion_purchases_value=0), 0, None),
        ({}, None, None),
    ],
)
def test_insights(monkeypatch, kind, stats, roas, cpa):
    squad = CAMPAIGN.replace("2222", "3333")
    ad = CAMPAIGN.replace("2222", "4444")
    obj = {"campaign": CAMPAIGN, "adsquad": squad, "ad": ad}[kind]
    responses = [org()]
    if kind == "ad":
        responses.append(wrap("ad", dict(id=ad, ad_squad_id=squad)))
    if kind != "campaign":
        responses.append(wrap("adsquad", dict(id=squad, campaign_id=CAMPAIGN)))
    responses.append(wrap("campaign", dict(id=CAMPAIGN, ad_account_id=ACCOUNT)))
    responses.append(
        wrap(
            "total_stat",
            dict(id=obj, stats=stats, swipe_up_attribution_window="28_DAY"),
        )
    )
    call = Mock(side_effect=responses)
    monkeypatch.setattr(api, "get", call)
    result = workflow.insights(
        "token", ACCOUNT, kind, obj, date(2025, 3, 29), date(2025, 3, 30)
    )
    assert call.call_args.args == ("token", f"{kind}s/{obj}/stats")
    assert "conversion_purchases_value" in call.call_args.kwargs["fields"]
    assert result["attribution"] == {
        "swipe_up_attribution_window": "28_DAY",
        "view_attribution_window": None,
    }
    assert result["metrics"]["purchase_roas"] == roas
    assert result["metrics"]["cost_per_purchase"] == cpa
    assert result["metrics"]["conversion_add_cart"] is None
    if roas:
        assert result["metrics"]["conversion_purchases_value"] == 50


def test_insights_rejects_other_account(monkeypatch):
    call = Mock(
        side_effect=[org(), wrap("campaign", dict(id=CAMPAIGN, ad_account_id=CAMPAIGN))]
    )
    monkeypatch.setattr(api, "get", call)
    with pytest.raises(WriteBlocked):
        workflow.insights(
            "token", ACCOUNT, "campaign", CAMPAIGN, date(2025, 3, 29), date(2025, 3, 30)
        )
    assert call.call_count == 2


def test_membership_checks(monkeypatch):
    call = Mock(side_effect=[org(), org(), {"campaigns": []}])
    monkeypatch.setattr(api, "get", call)
    with pytest.raises(WriteBlocked):
        api.campaigns("token", CAMPAIGN)
    with pytest.raises(WriteBlocked):
        api.compare("token", ACCOUNT, date(2025, 1, 1), date(2025, 1, 1), CAMPAIGN)
    assert call.call_count == 3


def test_paging_and_failure(monkeypatch):
    call = Mock(
        side_effect=[
            {
                **org(),
                "paging": {
                    "next_link": "https://adsapi.snapchat.com/v1/me/organizations?cursor=abc"
                },
            },
            org(),
        ]
    )
    monkeypatch.setattr(api, "get", call)
    assert len(api.accounts("token")) == 1
    assert call.call_args.kwargs["cursor"] == "abc"
    for response in [
        {
            **org(),
            "paging": {
                "next_link": "https://example.com/v1/me/organizations?cursor=abc"
            },
        },
        {"organizations": [{"sub_request_status": "FAIL"}]},
    ]:
        monkeypatch.setattr(api, "get", Mock(return_value=response))
        with pytest.raises(WriteBlocked):
            api.accounts("token")


def test_read_boundary(monkeypatch):
    client = Mock()
    monkeypatch.setattr(api.http.client, "HTTPSConnection", lambda *a, **kw: client)
    response = client.getresponse.return_value
    response.status = 403
    response.read.return_value = b'{"message":"secret"}'
    with pytest.raises(WriteBlocked) as exc:
        api.accounts("token")
    assert "secret" not in str(exc.value)
    assert client.request.call_args.args[0] == "GET"
    with pytest.raises(WriteBlocked):
        api.get("token", "me/delete")
    assert client.request.call_count == 1


@pytest.mark.anyio
async def test_login(monkeypatch):
    store = Mock()
    store.issue.return_value = "nonce"
    monkeypatch.setattr(auth, "connection_store", lambda: store)
    monkeypatch.setattr(auth, "browser_user", AsyncMock(return_value=(USER, None)))
    finish = Mock()
    monkeypatch.setattr(auth, "finish", finish)
    headers = [(b"cookie", f"{connections.SESSION}=browser".encode())]
    assert (
        await auth.connect(Request({"type": "http", "headers": headers}))
    ).status_code == 403
    headers.append((b"origin", b"https://viks.test"))
    result = await auth.connect(Request({"type": "http", "headers": headers}))
    url = urlsplit(result.headers["location"])
    assert url.hostname == "accounts.snapchat.com"
    assert parse_qs(url.query) == {
        "state": ["nonce"],
        "redirect_uri": ["https://viks.test/snapchat/callback"],
        "client_id": ["app"],
        "response_type": ["code"],
        "scope": [auth.SCOPE],
    }
    request = Request(
        {"type": "http", "headers": headers, "query_string": b"code=abc&state=nonce"}
    )
    store.consume.return_value = {"owner": "other", "app_id": "app"}
    assert (await auth.callback(request)).status_code == 400
    finish.assert_not_called()
    store.consume.return_value = store.issue.call_args.args[1]
    result = await auth.callback(request)
    assert result.headers["location"] == "/mitt-konto#snapchat-konton"
    finish.assert_called_once_with("user", "abc")
    store.consume.assert_called_with("nonce", auth.KIND, "browser")


def test_renewal_and_disconnect(monkeypatch):
    from datetime import datetime, timezone

    doc = Mock()
    doc.get.return_value.update_time = datetime.now(timezone.utc)
    monkeypatch.setattr(auth, "document", lambda owner: doc)
    monkeypatch.setattr(api, "accounts", lambda _: [DEMO])
    exchange = Mock(
        side_effect=[
            dict(token="firsttoken", refresh="refreshtoken", expires=0),
            dict(token="secondtoken", refresh="secondrefresh", expires=9999999999),
        ]
    )
    monkeypatch.setattr(auth, "exchange", exchange)
    auth.finish("user", "code")
    record = doc.set.call_args.args[0]
    assert "firsttoken" not in repr(record) and "refreshtoken" not in repr(record)
    doc.get.return_value.to_dict.return_value = record
    with pytest.raises(WriteBlocked):
        auth.personal("other")
    assert auth.personal("user") == "secondtoken"
    assert doc.update.call_args.kwargs["option"] is not None
    doc.get.return_value.to_dict.return_value = None
    with pytest.raises(WriteBlocked):
        auth.personal("user")


def test_card(monkeypatch):
    monkeypatch.setattr(auth, "grant", lambda _: "token")
    monkeypatch.setattr(api, "accounts", lambda _: [DEMO])
    card = connections.snapchat_card(USER)
    assert (
        "&lt;Demo&gt;" in card
        and "/snapchat/koppla-bort" in card
        and "skrivbehörighet" in card
    )


@pytest.mark.anyio
async def test_tools_separate_reads_from_approved_changes():
    items = await tools.server.list_tools()
    assert {t.name for t in items if t.annotations.read_only_hint} == {
        "list_accounts",
        "list_campaigns",
        "compare_delivery",
        "insights",
        "upload_ticket",
        "upload_status",
        "list_objects",
        "plan_status",
    }
    assert {"list_objects", "plan_status"} <= {t.name for t in items}
    assert {
        t.name
        for t in items
        if t.annotations.destructive_hint and not t.annotations.read_only_hint
    } == {"execute_plan"}


def test_dashboard_supports_meta_and_snapchat_together():
    page = connections.page("", meta_login=True, product_folder=True)
    policy = page.headers["Content-Security-Policy"]
    assert "https://accounts.snapchat.com" in policy
    assert "https://www.facebook.com" in policy
