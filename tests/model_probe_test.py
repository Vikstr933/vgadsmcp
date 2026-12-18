from types import SimpleNamespace

from ads_mcp import model_probe


def test_reads_only_explicit_claude_id():
    meta = {"client_model": "claude-opus-5-5", "traceId": "private"}
    assert model_probe.inspect_model(meta, {}) == {
        "model_id": "claude-opus-5-5", "source": "mcp_metadata", "ambiguous": False
    }
    assert model_probe.inspect_model(None, {"x-claude-model": "claude-sonnet-5-5"})["model_id"] == "claude-sonnet-5-5"
    assert model_probe.inspect_model(meta, {"x-claude-model": "claude-sonnet-5-5"})["ambiguous"]
    assert model_probe.inspect_model(None, {"user-agent": "Claude/5.5"})["model_id"] is None
    assert model_probe.inspect_model({"client_model": "claude-sonnet-5-5 and more"}, {})["model_id"] is None


def test_status_probe_requires_verified_admin(monkeypatch):
    monkeypatch.setattr(model_probe, "get_access_token", lambda: None)
    assert model_probe.admin_model_probe() is None
    token = SimpleNamespace(claims={"sub": "uid", "email": "member@example.test", "email_verified": True})
    monkeypatch.setattr(model_probe, "get_access_token", lambda: token)
    assert model_probe.admin_model_probe() is None
    monkeypatch.setattr(model_probe, "is_admin", lambda _: True)
    monkeypatch.setattr(model_probe, "get_context", lambda: SimpleNamespace(
        request_context=SimpleNamespace(meta={"client_model": "claude-opus-5-5"})
    ))
    monkeypatch.setattr(model_probe, "get_http_headers", lambda: {"authorization": "discard"})
    assert model_probe.admin_model_probe()["model_id"] == "claude-opus-5-5"
