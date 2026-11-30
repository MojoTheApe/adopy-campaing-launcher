"""ACL-3011: Connections dialog shows the signed-in Google account; Sign out forgets only the token."""
import json
import logging
import shutil
import subprocess
from pathlib import Path
from unittest import mock

import pytest
from fastapi.testclient import TestClient

from src.analysis_agent import connection_settings as cs

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "src" / "web" / "static" / "connections.js"
EMAIL = "buyer@example.invalid"
# Fake secret built at runtime, never a literal that looks like a real token.
SECRET = "".join(["fake", "-refresh-", "value", "-3011"])
LIB = "ghp_" + "A1" * 15  # fake, built at runtime


@pytest.fixture()
def env(tmp_path, monkeypatch):
    from config import token_vault

    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("ACL_CONNECTION_SHEET_ID", "sheet-id-not-secret")
    monkeypatch.delenv("GSHEET_OAUTH_TOKEN", raising=False)
    monkeypatch.setattr(token_vault, "available", lambda: False)
    monkeypatch.setenv("ACL_LIBRARY_TOKEN", LIB)
    (tmp_path / ".env").write_text("MY_CM_NAME=Test\n", encoding="utf-8")
    # data that Sign out must never touch
    (tmp_path / "ad_account_map.csv").write_text("account_name,ad_account_id\nA,act_1\n", encoding="utf-8")
    (tmp_path / "drafts.json").write_text('{"d": 1}', encoding="utf-8")
    return tmp_path


def _sign_in_token(tmp):
    (tmp / "token_accounts.json").write_text(json.dumps({"refresh_token": SECRET, "client_id": "x"}), encoding="utf-8")


def test_not_signed_in_without_token(env):
    assert cs.account_state() == {"signed_in": False, "email": ""}
    assert cs.account_email(lambda: pytest.fail("no Google call without a token")) == ""


def test_signed_in_email_is_fetched_once_then_cached(env):
    _sign_in_token(env)
    calls = []

    def fetch():
        calls.append(1)
        return EMAIL

    assert cs.account_state(fetch) == {"signed_in": True, "email": EMAIL}
    assert cs.account_state(lambda: pytest.fail("cached email must not call Google again")) == {
        "signed_in": True, "email": EMAIL}
    assert len(calls) == 1
    assert (env / "token_accounts_email.json").is_file()


def test_sign_out_removes_only_token_and_cached_email(env):
    _sign_in_token(env)
    cs.account_email(lambda: EMAIL)
    before = {p.name: p.read_bytes() for p in env.iterdir() if p.name not in ("token_accounts.json", "token_accounts_email.json")}
    cs.sign_out()
    assert not (env / "token_accounts.json").exists()
    assert not (env / "token_accounts_email.json").exists()
    after = {p.name: p.read_bytes() for p in env.iterdir() if not p.name.endswith("_signed_out.flag")}
    assert after == before  # drafts, account map, .env untouched
    assert cs.account_state() == {"signed_in": False, "email": ""}
    cs.sign_out()  # a second Sign out is harmless


def test_after_sign_out_check_is_not_connected_and_sign_in_works_again(env):
    _sign_in_token(env)
    with mock.patch("src.analysis_agent.bi_stats.bi_enabled", return_value=True):
        cs.sign_out()
        lines = {c["name"]: c for c in cs.check_connections()}
        assert not lines["Team library"]["ok"] and lines["Team library"]["line"] == "Team library: not connected"
        assert not lines["BI"]["ok"] and lines["BI"]["line"] == "BI: not connected"

    class Svc:
        def spreadsheets(self): return self
        def values(self): return self
        def get(self, **kw): return self
        def execute(self): return {"values": [["ACL_LIBRARY_TOKEN", LIB]]}

    cs.sign_in(service=Svc())  # the fake Google sign-in
    assert not cs._signed_out()
    assert cs.check_library()["configured"] is True  # the library line is live again


def test_endpoints_report_account_and_sign_out_without_leaking_the_token(env, caplog):
    from src.web import app as web

    _sign_in_token(env)
    cs.account_email(lambda: EMAIL)
    c = TestClient(web.app, base_url="http://localhost")
    with caplog.at_level(logging.DEBUG), \
            mock.patch.object(web, "_after_connections_change"), \
            mock.patch.object(cs, "check_all", return_value=[{"name": "x", "ok": False, "line": "x: not connected"}]):
        r1 = c.post("/api/connections/check")
        r2 = c.post("/api/connections/sign-out")
    assert r1.json()["account"] == {"signed_in": True, "email": EMAIL}
    assert r2.json()["account"] == {"signed_in": False, "email": ""}
    for text in (r1.text, r2.text, caplog.text):
        assert SECRET not in text and LIB not in text
    assert not (env / "token_accounts.json").exists()
    assert (env / "drafts.json").is_file() and (env / "ad_account_map.csv").is_file()


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_dialog_lines_and_no_secret_in_script():
    script = ("global.window=global;global.document={};eval(require('fs').readFileSync(process.argv[1],'utf8'));"
              "console.log(JSON.stringify([window.aclConnections.whoLine({signed_in:true,email:'a@b.c'}),"
              "window.aclConnections.whoLine({signed_in:false,email:''}),window.aclConnections.whoLine(null)]))")
    out = subprocess.run([shutil.which("node"), "-e", script, str(JS)], capture_output=True, text=True,
                         encoding="utf-8", timeout=30, check=True).stdout
    assert json.loads(out.strip().splitlines()[-1]) == ["Signed in as a@b.c", "Not signed in", "Not signed in"]
    src = JS.read_text(encoding="utf-8")
    assert "Switch account" in src and "Sign out" in src and "refresh_token" not in src


def test_recreated_token_clears_signed_out_state(env):
    _sign_in_token(env)
    cs.sign_out()
    assert cs._signed_out()
    _sign_in_token(env)  # another flow wrote the same token file again
    assert not cs._signed_out()
    assert cs.check_library()["configured"] is True
