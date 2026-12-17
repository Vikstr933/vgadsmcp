import asyncio
import json
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, AsyncMock
import pytest
from ads_mcp import (
    connections,
    google_grant as grants,
    linkedin_auth,
    snapchat_workflow as w,
    snapchat_approval as ui,
)
from ads_mcp.write_policy import WriteBlocked

A, C, S, D, R = [str(i) * 8 + "-1111-2222-3333-444444444444" for i in range(1, 6)]


@pytest.fixture
def env(monkeypatch):
    store = Mock()

    def create(plan):
        store.get.return_value = plan

    def transition(pid, old, new, owner, result=None, **kw):
        plan = store.get.return_value
        assert (pid, owner, old) == (plan["id"], plan["owner"], plan["status"])
        plan.update(status=new, result=result or {})
        return plan

    store.create.side_effect = create
    store.transition.side_effect = transition
    monkeypatch.setattr(w, "SnapStore", lambda settings: store)
    monkeypatch.setattr(
        w,
        "policy",
        lambda: SimpleNamespace(base_url="https://test", approval_secret="x" * 32),
    )
    monkeypatch.setattr(w, "identity", lambda owner: ("token", "grant"))
    monkeypatch.setattr(
        w.api, "authorize", lambda *_: dict(id=A, currency="SEK", name="<kund>")
    )
    rows = {
        C: dict(
            id=C,
            name="Campaign",
            ad_account_id=A,
            status="ACTIVE",
            daily_budget_micro=100000000,
        ),
        S: dict(id=S, campaign_id=C, type="SNAP_ADS", status="ACTIVE"),
        R: dict(id=R, ad_account_id=A, type="SNAP_AD"),
        D: dict(id=D, ad_squad_id=S, status="ACTIVE"),
    }

    def get(token, path):
        kind, key = path.split("/")
        return {kind: [{"sub_request_status": "SUCCESS", kind[:-1]: rows[key]}]}

    monkeypatch.setattr(w.api, "get", get)
    client = Mock()
    monkeypatch.setattr(w.http.client, "HTTPSConnection", lambda *a, **kw: client)

    def respond(method, path, body, headers):
        if method == "PATCH":
            patch = json.loads(body)[0]
            key = path.split("/")[-1]
            kind = path.split("/")[-2]
            rows[key][patch["path"][1:]] = patch["value"]
        else:
            assert method == "POST"
            kind = path.split("/")[-1]
            key = D
            rows[key] = dict(id=D, **json.loads(body)[kind][0])
        res = client.getresponse.return_value
        res.status = 200
        res.read.return_value = json.dumps(
            {"request_status": "SUCCESS", **get("token", kind + "/" + key)}
        ).encode()

    client.request.side_effect = respond
    return store, rows, client


@pytest.fixture
def activation(env):
    store, rows, client = env
    rows[D].update(status="PAUSED", name="Test", creative_id=R)
    rows[S]["daily_budget_micro"] = 95000000
    return env


@pytest.mark.parametrize("parent_status", ["PAUSED", "ACTIVE"])
def test_activation(activation, parent_status):
    store, rows, client = activation
    rows[S]["status"] = parent_status
    p = w.preview_activation("me", A, D)
    assert p["fields"] == {"status": "ACTIVE"}
    assert p["paused_parents"] == (["adsquad"] if parent_status == "PAUSED" else [])
    html = ui.render_review(store.get.return_value["change"])
    assert "95 SEK per dag" in html and "100 SEK per dag" in html
    assert "Pausad → Aktiv" in html
    with pytest.raises(WriteBlocked):
        w.process("me", p["plan_id"], "execute")
    store.get.return_value["status"] = "approved"
    with pytest.raises(WriteBlocked):
        w.process("other", p["plan_id"], "execute")
    client.request.assert_not_called()
    for _ in range(2):
        assert w.process("me", p["plan_id"], "execute")["status"] == "verified"
    client.request.assert_called_once()
    assert client.request.call_args.args == ("PATCH", f"/v1/adsquads/{S}/ads/{D}")
    assert json.loads(client.request.call_args.kwargs["body"]) == [
        {"op": "replace", "path": "/status", "value": "ACTIVE"}
    ]
    assert rows[D]["status"] == "ACTIVE" and rows[S]["status"] == parent_status


@pytest.mark.parametrize(
    "key,field,value",
    [
        (D, "status", "ACTIVE"),
        (S, "daily_budget_micro", None),
        (R, "ad_account_id", C),
        (C, "ad_account_id", S),
        (D, "creative_id", None),
        (S, "status", "DELETED"),
        (C, "end_time", "2020-01-01T00:00:00Z"),
        (R, "review_status", "REJECTED"),
    ],
)
def test_block_unsafe_activation(activation, key, field, value):
    store, rows, client = activation
    rows[key][field] = value
    with pytest.raises(WriteBlocked):
        w.preview_activation("me", A, D)
    store.create.assert_not_called()
    client.request.assert_not_called()


@pytest.mark.parametrize(
    "key,field,value",
    [
        (C, "status", "PAUSED"),
        (S, "daily_budget_micro", 155000000),
        (R, "headline", "Changed copy"),
        (S, "targeting", {"geos": []}),
        (D, "status", "ACTIVE"),
    ],
)
def test_activation_drift(activation, key, field, value):
    store, rows, client = activation
    pid = w.preview_activation("me", A, D)["plan_id"]
    store.get.return_value["status"] = "approved"
    rows[key][field] = value
    assert w.process("me", pid, "execute")["status"] == "failed"
    client.request.assert_not_called()


def test_activation_reconcile(activation):
    store, rows, client = activation
    pid = w.preview_activation("me", A, D)["plan_id"]
    store.get.return_value["status"] = "approved"
    client.request.side_effect = TimeoutError
    assert w.process("me", pid, "execute")["status"] == "unknown"
    rows[D]["status"] = "ACTIVE"
    rows[R]["headline"] = "Changed copy"
    with pytest.raises(WriteBlocked):
        w.process("me", pid, "reconcile")
    del rows[R]["headline"]
    assert w.process("me", pid, "reconcile")["status"] == "verified"
    client.request.assert_called_once()


@pytest.mark.parametrize(
    "kind,key,parent",
    [
        ("campaign", C, f"adaccounts/{A}/campaigns"),
        ("adsquad", S, f"campaigns/{C}/adsquads"),
    ],
)
@pytest.mark.parametrize("drift", [False, True])
def test_parent_activation(monkeypatch, activation, kind, key, parent, drift):
    store, rows, client = activation
    rows[key]["status"] = "PAUSED"
    rows[D]["status"] = "ACTIVE"

    def pages(token, path, child):
        assert path in (f"campaigns/{C}/adsquads", f"adsquads/{S}/ads")
        yield dict(rows[S if child == "adsquad" else D])

    monkeypatch.setattr(w.api, "pages", pages)
    p = w.preview_activation("me", A, key, kind)
    assert p["affected_ads"] == [dict(id=D, name="Test", ad_squad_id=S)]
    assert p["paused_parents"] == []
    assert "Berörda aktiva annonser (1)" in ui.render_review(
        store.get.return_value["change"]
    )
    store.get.return_value["status"] = "approved"
    if drift:
        rows[D]["status"] = "PAUSED"
        assert w.process("me", p["plan_id"], "execute")["status"] == "failed"
        client.request.assert_not_called()
        return
    assert w.process("me", p["plan_id"], "execute")["status"] == "verified"
    client.request.assert_called_once()
    assert client.request.call_args.args == ("PATCH", f"/v1/{parent}/{key}")


def test_campaign_with_paused_squad(monkeypatch, activation):
    store, rows, client = activation
    rows[C]["status"] = rows[S]["status"] = "PAUSED"
    pages = Mock(return_value=[rows[S]])
    monkeypatch.setattr(w.api, "pages", pages)
    p = w.preview_activation("me", A, C, "campaign")
    assert p["affected_ads"] == []
    pages.assert_called_once_with("token", f"campaigns/{C}/adsquads", "adsquad")
    rows[S]["status"] = "ACTIVE"
    store.get.return_value["status"] = "approved"
    assert w.process("me", p["plan_id"], "execute")["status"] == "failed"
    client.request.assert_not_called()


def test_browser_bound_budget(env, monkeypatch):
    store, rows, client = env
    proposal = w.preview(
        "me", A, "campaign", "budget", C, amount="149.50", currency="SEK"
    )
    pid = proposal["plan_id"]
    assert proposal["approval_url"].endswith("/snapchat/approvals/" + pid)
    for user in ("me", "other"):
        with pytest.raises(WriteBlocked):
            w.process(user, pid, "execute")
    monkeypatch.setattr(ui, "browser_identity", AsyncMock(return_value=("me", None)))
    req = SimpleNamespace(path_params={"plan_id": pid}, method="GET")
    html = asyncio.run(ui.approval_page(req)).body.decode()
    assert "&lt;kund&gt;" in html and "149.5 SEK" in html
    req.method = "POST"
    fields = {"csrf": ["wrong"], "confirm": ["Godkänn"]}
    monkeypatch.setattr(ui, "posted", AsyncMock(return_value=fields))
    assert asyncio.run(ui.approval_page(req)).status_code == 409
    fields["csrf"] = [ui.csrf_token(store.get.return_value, "x" * 32)]
    assert asyncio.run(ui.approval_page(req)).status_code == 200
    client.request.assert_not_called()
    for _ in range(2):
        assert w.process("me", pid, "execute")["status"] == "verified"
    client.request.assert_called_once()
    assert client.request.call_args.args == (
        "PATCH",
        f"/v1/adaccounts/{A}/campaigns/{C}",
    )
    assert rows[C]["daily_budget_micro"] == 149500000


@pytest.mark.parametrize("kind,key", [("campaign", C), ("adsquad", S), ("ad", D)])
def test_pause(env, kind, key):
    store, rows, client = env
    pid = w.preview("me", A, kind, "pause", key)["plan_id"]
    store.get.return_value["status"] = "approved"
    assert w.process("me", pid, "execute")["status"] == "verified"
    assert rows[key]["status"] == "PAUSED"


@pytest.mark.parametrize("kind", ["ad", "campaign"])
def test_create_paused(env, kind):
    store, rows, client = env
    kwargs = (
        dict(target=S, creative=R)
        if kind == "ad"
        else dict(start=datetime.now(timezone.utc) + timedelta(days=1))
    )
    pid = w.preview("me", A, kind, "create", name="Ny", **kwargs)["plan_id"]
    store.get.return_value["status"] = "approved"
    assert w.process("me", pid, "execute")["status"] == "verified"
    assert rows[D]["status"] == "PAUSED"
    assert client.request.call_args.args[0] == "POST"


def traffic_inputs(rows):
    start = datetime.now(timezone.utc) + timedelta(days=2)
    rows[C].pop("daily_budget_micro")
    rows[C].update(
        buy_model="AUCTION",
        objective_v2_properties={"objective_v2_type": "TRAFFIC"},
        start_time=(start - timedelta(days=1)).isoformat(),
    )
    return dict(
        name="Webb",
        country="SE",
        amount="123.50",
        currency="SEK",
        start=start,
        end=start + timedelta(days=3),
    )


def test_traffic_chain(env):
    store, rows, client = env
    inputs = traffic_inputs(rows)
    campaign = w.preview(
        "me",
        A,
        "campaign",
        "create",
        name="Test",
        start=inputs["start"],
        objective="TRAFFIC",
    )
    assert (
        campaign["fields"]["objective_v2_properties"]["objective_v2_type"] == "TRAFFIC"
    )
    p = w.preview("me", A, "adsquad", "create", C, **inputs)
    plan = store.get.return_value
    assert "123.5 SEK" in ui.render_review(plan["change"])
    with pytest.raises(WriteBlocked):
        w.process("me", p["plan_id"], "execute")
    client.request.assert_not_called()
    plan.update(status="approved")
    assert w.process("me", p["plan_id"], "execute")["status"] == "verified"
    assert client.request.call_args.args == ("POST", f"/v1/campaigns/{C}/adsquads")
    assert rows[D]["status"] == "PAUSED"
    assert rows[D]["daily_budget_micro"] == 123500000
    assert rows[D]["targeting"]["geos"] == [{"country_code": "se"}]
    rows[D]["targeting"]["geos"][0]["country_code"] = "no"
    assert not w.matches("token", plan["change"], D)
    with pytest.raises(WriteBlocked):
        w.preview("me", A, "ad", "create", S, name="Test", creative=R)
    rows[R]["type"] = "WEB_VIEW"
    ad = w.preview("me", A, "ad", "create", S, name="Test", creative=R)
    assert ad["fields"]["type"] == "REMOTE_WEBPAGE"
    assert ad["fields"]["status"] == "PAUSED"


def test_traffic_guards(env):
    store, rows, client = env
    inputs = traffic_inputs(rows)
    for bad in (
        dict(currency="EUR"),
        dict(amount="0"),
        dict(country="SWE"),
        dict(min_age=16),
        dict(end=inputs["start"]),
    ):
        with pytest.raises(WriteBlocked):
            w.preview("me", A, "adsquad", "create", C, **(inputs | bad))
    pid = w.preview("me", A, "adsquad", "create", C, **inputs)["plan_id"]
    store.get.return_value.update(status="approved")
    rows[C]["daily_budget_micro"] = 100000000
    assert w.process("me", pid, "execute")["status"] == "failed"
    with pytest.raises(WriteBlocked):
        w.preview("me", A, "adsquad", "create", C, **inputs)
    client.request.assert_not_called()


def test_no_replay_after_timeout(env):
    store, rows, client = env
    pid = w.preview("me", A, "ad", "pause", D)["plan_id"]
    store.get.return_value["status"] = "approved"
    client.request.side_effect = TimeoutError
    for _ in range(2):
        assert w.process("me", pid, "execute")["status"] == "unknown"
    rows[D]["status"] = "PAUSED"
    assert w.process("me", pid, "reconcile")["status"] == "verified"
    client.request.assert_called_once()


def test_preconditions(env):
    store, rows, client = env
    for amount, currency in [("1.234", "SEK"), ("0", "SEK"), ("42", "EUR")]:
        with pytest.raises(WriteBlocked):
            w.preview(
                "me", A, "campaign", "budget", C, amount=amount, currency=currency
            )
    rows[R]["ad_account_id"] = C
    with pytest.raises(WriteBlocked):
        w.preview("me", A, "ad", "create", S, name="Ny", creative=R)
    pid = w.preview("me", A, "campaign", "pause", C)["plan_id"]
    plan = store.get.return_value
    plan.update(status="approved", expires_at=1)
    with pytest.raises(WriteBlocked):
        w.process("me", pid, "execute")
    plan["expires_at"] = w.time.time() + 100
    rows[C]["daily_budget_micro"] = 90000000
    assert w.process("me", pid, "execute")["status"] == "failed"
    client.request.assert_not_called()


def test_gtm_combined_consent(monkeypatch):
    store = Mock()
    monkeypatch.setattr(linkedin_auth, "connection_store", lambda: store)
    monkeypatch.setattr(connections, "crypto", Mock())
    refs = Mock()
    monkeypatch.setattr(grants, "grant_ref", refs)
    data = dict(
        access_token="a", refresh_token="b", scope=grants.GTM_READ, expires_in=3600
    )
    with pytest.raises(WriteBlocked):
        grants.save("me", data, grants.GTM_READ)
    refs.assert_not_called()
    data["scope"] += " " + grants.GTM_EDIT
    grants.save("me", data, grants.GTM_READ)
    assert [c.args for c in refs.call_args_list] == [
        ("me", grants.GTM_READ),
        ("me", grants.GTM_EDIT),
    ]
    store.client.batch.return_value.commit.assert_called_once()
    refs.return_value.get.return_value.exists = True
    assert "Utkast aktiverade" not in connections.gtm_card("me")
    refs.return_value.get.return_value.exists = False
    html = connections.gtm_card("me")
    assert "kanal=gtm_edit" not in html and "kanal=gtm" in html
