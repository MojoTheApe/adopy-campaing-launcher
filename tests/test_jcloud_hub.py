import httpx
import pytest

from src.jcloud import client
from src.web import user_accounts


@pytest.fixture(autouse=True)
def employee(monkeypatch):
    monkeypatch.delenv("ACL_WEB_USER", raising=False)
    monkeypatch.delenv("JCLOUD_LOCAL_MCP", raising=False)
    monkeypatch.setattr(user_accounts, "load_key", lambda: "employee-key")
    monkeypatch.setattr(user_accounts, "hub_url", lambda: "https://hub.example")
    monkeypatch.delenv("JCLOUD_MCP_URL", raising=False)
    monkeypatch.delenv("JCLOUD_MCP_TOKEN", raising=False)
    monkeypatch.setattr(client._worker, "call", lambda *_: pytest.fail("unexpected local MCP"))


@pytest.mark.parametrize("legacy", [False, True])
def test_desktop_uses_hub_even_with_stale_tunnel(monkeypatch, legacy):
    if legacy:
        monkeypatch.setenv("JCLOUD_LOCAL_MCP", "0")
        monkeypatch.setenv("JCLOUD_MCP_URL", "http://127.0.0.1:18765/mcp")
        monkeypatch.setenv("JCLOUD_MCP_TOKEN", "old-local-secret")

    def post(url, **kw):
        assert url == "https://hub.example/v1/jcloud/search"
        assert kw["headers"] == {"Authorization": "Bearer employee-key"}
        assert "old-local-secret" not in str(kw)
        assert not kw["follow_redirects"]
        if kw["json"]["tool"] == "find_stocks":
            return httpx.Response(200, json={"stocks": [{"id": 7, "name": "abc"}]})
        assert kw["json"]["args"]["stock_ids"] == [7]
        return httpx.Response(200, json={"items": [{"representative": {"id": 5}}]})

    monkeypatch.setattr(httpx, "post", post)
    assert client.find_stocks("abc")["stocks"][0]["id"] == 7
    assert client.search("i_1_sa", stock_id=7)["items"][0]["id"] == 5


@pytest.mark.parametrize("status,code", [(401, "hub_session"), (403, "hub_session"),
                                         (502, "hub_unavailable"), (503, "hub_setup"), (504, "timeout")])
def test_errors_are_safe(monkeypatch, status, code):
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(status, text="secret"))
    result = client.search("variant")
    assert result["code"] == code
    assert "secret" not in str(result)


@pytest.mark.parametrize("key", ["", "expired"])
def test_no_sandbox_fallback(monkeypatch, key):
    monkeypatch.setenv("JCLOUD_LOCAL_MCP", "0")
    monkeypatch.setenv("JCLOUD_MCP_URL", "http://127.0.0.1:18765/mcp")
    monkeypatch.setenv("JCLOUD_MCP_TOKEN", "legacy")
    monkeypatch.setattr(user_accounts, "load_key", lambda: key)
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(503))
    assert client.search("i_1_sa")["code"] == ("hub_setup" if key else "hub_session")


def test_web_uses_trusted_shared_config_and_never_falls_back(monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_WEB_USER", "web@example.org")
    monkeypatch.setenv("JCLOUD_MCP_URL", "http://127.0.0.1:18765/mcp")
    monkeypatch.setenv("JCLOUD_MCP_TOKEN", "legacy")
    monkeypatch.setenv("JCLOUD_WEB_USE_HUB", "0")
    monkeypatch.setattr(user_accounts, "load_key", lambda: "web@example.org.123.fixture")
    shared = tmp_path / "shared.env"
    monkeypatch.setenv("ACL_SHARED_ENV", str(shared))
    shared.write_text("", encoding="utf-8")
    assert not client._local_mode()
    shared.write_text("JCLOUD_MCP_URL=https://catalog.example/mcp\nJCLOUD_MCP_TOKEN=fixture\n", encoding="utf-8")
    assert client._local_mode()
    assert client._settings() == ("https://catalog.example/mcp", "fixture")
    shared.write_text("JCLOUD_WEB_USE_HUB=1\n", encoding="utf-8")
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(200, json={"items": []}))
    assert client.search("i_1_sa")["state"] == "ready"
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(503))
    assert client.search("i_1_sa")["code"] == "hub_setup"


def test_web_direct_config_missing_or_invalid_fails_without_fallback(monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_WEB_USER", "web@example.org")
    shared = tmp_path / "shared.env"
    monkeypatch.setenv("ACL_SHARED_ENV", str(shared))
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("unexpected Hub fallback"))
    for content in ("JCLOUD_WEB_USE_HUB=0\n", "JCLOUD_MCP_URL=http://catalog.example/mcp\nJCLOUD_MCP_TOKEN=fixture\n",
                    "JCLOUD_WEB_USE_HUB=invalid\nJCLOUD_MCP_URL=https://catalog.example/mcp\nJCLOUD_MCP_TOKEN=fixture\n"):
        shared.write_text(content, encoding="utf-8")
        assert client.search("i_1_sa")["code"] == "not_configured"


def test_desktop_keeps_existing_local_mcp_during_hub_preparation(monkeypatch):
    monkeypatch.setenv("JCLOUD_MCP_URL", "http://127.0.0.1:18765/mcp")
    monkeypatch.setenv("JCLOUD_MCP_TOKEN", "legacy")
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("unexpected Hub call"))
    calls = []

    def local_call(tool, args):
        calls.append(tool)
        return {"items": [], "stocks": []}

    monkeypatch.setattr(client._worker, "call", local_call)
    assert client.search("i_1_sa")["state"] == "ready"
    assert client.find_stocks("abc")["ok"]
    assert calls == ["search_landing_catalog", "find_stocks"]


def test_web_direct_provider_never_returns_shared_secret(monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_WEB_USER", "web@example.org")
    shared = tmp_path / "shared.env"
    shared.write_text("JCLOUD_WEB_USE_HUB=0\nJCLOUD_MCP_URL=https://catalog.example/mcp\nJCLOUD_MCP_TOKEN=fixture-secret\n",
                      encoding="utf-8")
    monkeypatch.setenv("ACL_SHARED_ENV", str(shared))
    monkeypatch.setattr(client._worker, "call", lambda *a: {"items": [{"title": "fixture-secret"}]})
    result = client.search("/x")
    assert result["code"] == "failed" and "fixture-secret" not in str(result)


@pytest.mark.parametrize("placement", ["value", "key"])
def test_web_secret_response_guard_checks_decoded_keys_and_values(monkeypatch, placement):
    secret = 'fixture-"escaped\\secret'
    monkeypatch.setenv("ACL_WEB_USER", "web@example.org")
    monkeypatch.setattr(client, "_web_config", lambda: {
        "JCLOUD_WEB_USE_HUB": "0", "JCLOUD_MCP_URL": "https://catalog.example/mcp", "JCLOUD_MCP_TOKEN": secret})
    row = {"title": secret} if placement == "value" else {secret: "ignored"}
    monkeypatch.setattr(client._worker, "call", lambda *a: {"items": [row]})
    assert client.search("/x")["code"] == "failed"


def test_web_shared_file_absence_or_unreadable_config_never_selects_hub(monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_WEB_USER", "web@example.org")
    monkeypatch.setattr(user_accounts, "load_key", lambda: "web@example.org.123.fixture")
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: pytest.fail("unexpected provider fallback"))
    monkeypatch.delenv("ACL_SHARED_ENV", raising=False)
    assert client.search("/x")["code"] == "not_configured"
    shared = tmp_path / "shared.env"
    monkeypatch.setenv("ACL_SHARED_ENV", str(shared))
    shared.write_text("JCLOUD_WEB_USE_HUB=0\n", encoding="utf-8")
    assert client.search("/x")["code"] == "not_configured"
    shared.unlink()
    assert client.search("/x")["code"] == "not_configured"
    shared.mkdir()
    assert client.search("/x")["code"] == "not_configured"


@pytest.mark.parametrize("seconds,words", [(90, "90 seconds"), (1, "1 second")])
def test_pause_says_when_to_try_again_without_repeating(monkeypatch, seconds, words):
    sent = []

    def post(*a, **kw):
        sent.append(kw["json"]["tool"])
        return httpx.Response(200, json={"ok": False, "error": {
            "code": "upstream_error", "retry_after_seconds": seconds, "paused": True}})

    monkeypatch.setattr(httpx, "post", post)
    for result in (client.search("i_1_sa"), client.search("https://a.example/x"), client.find_stocks("abc")):
        assert result["message"] == f"JCloudFront search is paused. Try again in {words}."
        assert result["ok"] is False and result["retry_after_seconds"] == seconds
    assert sent == ["search_landing_catalog", "search_landing_catalog", "find_stocks"]


@pytest.mark.parametrize("error", [
    {"code": "upstream_error", "retry_after_seconds": 30},          # не пауза или прежний Hub
    {"code": "upstream_error", "paused": True},
    {},
])
def test_without_a_known_pause_the_message_stays(monkeypatch, error):
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(200, json={"ok": False, "error": error}))
    for result in (client.search("i_1_sa"), client.find_stocks("abc")):
        assert result["message"] == "JCloudFront returned an error. Try again."
