# -*- coding: utf-8 -*-
"""ACL-3178: accounts removed from the Builder of one country ("hidden in Builder").

Server side: the per-buyer store, the filter on both Builder render paths, the API,
«link again → visible again», and that nothing outside the Builder (account map,
account links, Accounts tab, LQA history, Meta) changes. Browser part:
test_acl3178_bulk_delete_browser.py.
"""
from __future__ import annotations

import asyncio
import json
import socket
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.web import app as web  # noqa: E402
from src.web import builder_hidden as bh  # noqa: E402

BUYER = "Test Buyer"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """No test here may reach the network: Meta, Keitaro or anything else."""
    real_connect = socket.socket.connect

    def refuse(*a, **k):
        raise AssertionError("network access attempted in an ACL-3178 test")

    def loopback_only(self, address, *a, **k):
        # asyncio's Windows event loop wires itself with a loopback socket pair.
        host = address[0] if isinstance(address, tuple) else ""
        if host not in ("127.0.0.1", "::1", "localhost"):
            refuse()
        return real_connect(self, address, *a, **k)

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


@pytest.fixture(autouse=True)
def _local_dir(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("ACL_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("META_AD_ACCOUNT_MAP_PATH", str(cfg / "ad_account_map.csv"))
    from src.web import buyer

    token = buyer._RENDER_CM.set(BUYER)
    yield cfg
    buyer._RENDER_CM.reset(token)


# ── the store ────────────────────────────────────────────────────────────

def test_hide_unhide_roundtrip():
    assert bh.hide(BUYER, "Mexico", ["KLD_TST_901", "KLD_TST_902"]) == ["KLD_TST_901", "KLD_TST_902"]
    assert bh.hide(BUYER, "Mexico", ["KLD_TST_901"]) == []  # already hidden
    assert bh.labels_in(BUYER, "Mexico") == ["KLD_TST_901", "KLD_TST_902"]
    assert bh.is_hidden(BUYER, "Mexico", "KLD_TST_901")
    assert bh.unhide(BUYER, "Mexico", ["KLD_TST_901"]) == ["KLD_TST_901"]
    assert bh.unhide(BUYER, "Mexico", ["KLD_TST_901"]) == []
    assert bh.labels_in(BUYER, "Mexico") == ["KLD_TST_902"]
    assert not bh.is_hidden(BUYER, "Mexico", "KLD_TST_901")
    assert not bh.is_hidden(BUYER, "Chile", "KLD_TST_902"), "hidden in one country only"


def test_keys_forgive_case_spaces_and_country_code(monkeypatch):
    from src.analysis_agent import account_names

    # An explicit ACL-3075 rule: FacebookMKTOTST<n> is KLD_TST_<n>.
    monkeypatch.setattr(account_names, "_snapshot", lambda: [["FacebookMKTOTST", "KLD_TST_"]])
    bh.hide(BUYER, "Saudi Arabia", ["  kld_tst_034 "])
    assert bh.is_hidden(BUYER, "SA", "KLD_TST_034")
    assert bh.is_hidden(BUYER, "saudi  arabia", "FacebookMKTOTST034")
    assert bh.labels_in(BUYER, "sa") == ["kld_tst_034"]
    # An unknown country name is not guessed into a 2-letter code.
    bh.hide(BUYER, "Narnia", ["KLD_TST_1"])
    assert not bh.is_hidden(BUYER, "NA", "KLD_TST_1")
    assert bh.is_hidden(BUYER, "narnia", "KLD_TST_1")


def test_other_buyer_unaffected():
    bh.hide(BUYER, "Mexico", ["KLD_TST_901"])
    assert not bh.is_hidden("Other Buyer", "Mexico", "KLD_TST_901")
    assert bh.labels_in("Other Buyer", "Mexico") == []


def test_corrupt_file_reads_empty(_local_dir):
    path = Path(_local_dir) / "builder_hidden_accounts.json"
    for junk in ("{not json", "[1,2]", '{"v":1,"buyers":[]}', '{"v":1,"buyers":{"x":["a|b"]}}'):
        path.write_text(junk, encoding="utf-8")
        assert bh.load(BUYER) == set() and bh.labels_in(BUYER, "Mexico") == []
    # A broken file is replaced on the next hide, not left blocking it.
    assert bh.hide(BUYER, "Mexico", ["KLD_TST_901"]) == ["KLD_TST_901"]
    assert bh.is_hidden(BUYER, "Mexico", "KLD_TST_901")


# ── the Builder render paths ─────────────────────────────────────────────

def _report():
    from test_web_drill import _MOCK_REPORT

    base = _MOCK_REPORT["countries"][0]
    return {**_MOCK_REPORT, "countries": [
        {**base, "country": "Mexico", "close_recs": {},
         "open_recs": {"KLD_TST_901": [], "KLD_TST_902": []}},
        {**base, "country": "Chile", "close_recs": {}, "open_recs": {"KLD_TST_901": []}},
    ]}


def _serve(monkeypatch, rep):
    monkeypatch.setattr(web, "get_cached_report", lambda: (rep, None, []))
    monkeypatch.setattr(web, "resolve_period", lambda df, a, b, c: (a, b))
    monkeypatch.setattr(web, "report_for_period", lambda r, df, a, b: r)
    monkeypatch.setattr(web, "_build_account_preflight", lambda labels: {})
    monkeypatch.setattr(web, "_load_draft_status", lambda: {})


def _panel(country):
    r = asyncio.run(web.builder_panel_fragment(MagicMock(), country=country))
    return r.status_code, r.body.decode("utf-8")


def _rows(html):
    import re

    return sorted(set(re.findall(r'class="cb-acc-row[^"]*" data-acc-label="([^"]*)"', html)))


def test_builder_panel_omits_hidden_account(monkeypatch):
    from src.web import account_links

    rep = _report()
    _serve(monkeypatch, rep)
    account_links.link("KLD_TST_950", "country", "Mexico", buyer=BUYER)  # from account links, not the workbook
    status, body = _panel("mexico")
    assert status == 200 and _rows(body) == ["KLD_TST_901", "KLD_TST_902", "KLD_TST_950"]

    bh.hide(BUYER, "Mexico", ["KLD_TST_901", "KLD_TST_950"])
    status, body = _panel("mexico")
    assert status == 200 and _rows(body) == ["KLD_TST_902"], "a workbook or linked account came back"
    # Hidden in Mexico only: Chile keeps the same account.
    assert _rows(_panel("chile")[1]) == ["KLD_TST_901"]


def test_cached_report_not_mutated(monkeypatch):
    rep = _report()
    _serve(monkeypatch, rep)
    bh.hide(BUYER, "Mexico", ["KLD_TST_901"])
    _panel("mexico")
    assert set(rep["countries"][0]["open_recs"]) == {"KLD_TST_901", "KLD_TST_902"}
    bh.unhide(BUYER, "Mexico", ["KLD_TST_901"])
    assert "KLD_TST_901" in _rows(_panel("mexico")[1]), "the cached report lost the account"


def test_filter_keeps_country_overview_and_survives_broken_store(monkeypatch, _local_dir):
    rep = _report()
    rep["countries"][0]["account_rows"] = [{"account_label": "KLD_TST_901"}]
    bh.hide(BUYER, "Mexico", ["KLD_TST_901"])
    assert web._drop_builder_hidden_rows(rep) == 1
    assert list(rep["countries"][0]["open_recs"]) == ["KLD_TST_902"]
    assert rep["countries"][0]["account_rows"] == [{"account_label": "KLD_TST_901"}]

    def boom(*a, **k):
        raise RuntimeError("store broken")

    monkeypatch.setattr(bh, "load", boom)
    rep = _report()
    assert web._drop_builder_hidden_rows(rep) == 0 and len(rep["countries"][0]["open_recs"]) == 2


def test_settings_key_changes_with_the_list():
    before = web._store_settings_key()
    bh.hide(BUYER, "Mexico", ["KLD_TST_901"])
    after = web._store_settings_key()
    assert before["hidden"] != after["hidden"], "a cached Builder render would keep the hidden account"


# ── the API ──────────────────────────────────────────────────────────────

class _Req:
    def __init__(self, body):
        self._body = body

    async def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def _post(body):
    r = asyncio.run(web.api_builder_hidden_edit(_Req(body)))
    return r.status_code, json.loads(r.body)


def _get(country):
    r = asyncio.run(web.api_builder_hidden_list(country=country))
    return r.status_code, json.loads(r.body)


def test_api_hide_list_unhide():
    assert _post({"action": "hide", "country": "Mexico", "accounts": ["KLD_TST_901"]}) == (
        200, {"ok": True, "action": "hide", "changed": ["KLD_TST_901"]})
    assert _get("Mexico") == (200, {"ok": True, "country": "Mexico", "accounts": ["KLD_TST_901"]})
    assert _get("MX")[1]["accounts"] == ["KLD_TST_901"]
    assert _post({"action": "unhide", "country": "Mexico", "accounts": ["KLD_TST_901"]})[1]["changed"] == [
        "KLD_TST_901"]
    assert _get("Mexico")[1]["accounts"] == []


@pytest.mark.parametrize("body", [
    ValueError("not json"), [], {"action": "drop", "country": "Mexico", "accounts": ["a"]},
    {"action": "hide", "country": " ", "accounts": ["a"]},
    {"action": "hide", "country": "Mexico", "accounts": "a"},
    {"action": "hide", "country": "Mexico", "accounts": []},
    {"action": "hide", "country": "Mexico", "accounts": ["a", " "]},
    {"action": "hide", "country": "Mexico", "accounts": [f"KLD_TST_{i}" for i in range(201)]},
])
def test_api_validation(body, _local_dir):
    status, out = _post(body)
    assert status == 400 and out["ok"] is False and out["error"]
    assert not (Path(_local_dir) / "builder_hidden_accounts.json").exists()


def test_api_get_needs_country():
    assert _get(" ")[0] == 400


def test_api_save_failure_is_named(monkeypatch):
    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(bh, "hide", boom)
    status, out = _post({"action": "hide", "country": "Mexico", "accounts": ["KLD_TST_901"]})
    assert status == 500 and "builder's hidden accounts" in out["error"]


# ── link again → visible again; nothing else changes ─────────────────────

def _link(account, country):
    r = asyncio.run(web.account_links_edit(_Req(
        {"action": "link", "kind": "country", "value": country, "account": account})))
    return json.loads(r.body)


def test_link_unhides(monkeypatch):
    rep = _report()
    _serve(monkeypatch, rep)
    bh.hide(BUYER, "Mexico", ["KLD_TST_901"])
    assert "KLD_TST_901" not in _rows(_panel("mexico")[1])
    out = _link("KLD_TST_901", "MX")
    assert out == {"ok": True, "changed": True}, "«Add» must not answer «nothing changed»"
    assert "KLD_TST_901" in _rows(_panel("mexico")[1])
    # Already linked and not hidden: still the old answer.
    assert _link("KLD_TST_901", "MX") == {"ok": True, "changed": False}


def _snapshot(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*")
            if p.is_file() and not p.name.startswith("builder_hidden_accounts")}


def test_account_map_and_accounts_tab_unchanged(_local_dir):
    from src.web import account_links, hidden_accounts

    cfg = Path(_local_dir)
    (cfg / "ad_account_map.csv").write_text("account_name,ad_account_id\nKLD_TST_901,act_1000000001\n",
                                            encoding="utf-8")
    account_links.link("KLD_TST_901", "country", "Mexico", buyer=BUYER)
    (cfg / "lqa_history.json").write_text('{"KLD_TST_901": ["tkr.example.com"]}', encoding="utf-8")
    before = _snapshot(cfg)
    links_before = account_links.load()

    _post({"action": "hide", "country": "Mexico", "accounts": ["KLD_TST_901"]})
    _post({"action": "unhide", "country": "Mexico", "accounts": ["KLD_TST_901"]})
    _post({"action": "hide", "country": "Mexico", "accounts": ["KLD_TST_901"]})

    assert _snapshot(cfg) == before, "hiding in the Builder wrote outside its own file"
    assert account_links.load() == links_before
    assert hidden_accounts.load() == set()
    assert "KLD_TST_901" in account_links.accounts_for("country", "Mexico")


def test_no_meta_call(monkeypatch):
    import requests

    def no_meta(*a, **k):
        raise AssertionError("Meta/HTTP called from the Builder hide path")

    monkeypatch.setattr(requests.Session, "request", no_meta)
    import src.fb_api as fb_api

    for name in dir(fb_api):
        obj = getattr(fb_api, name)
        if isinstance(obj, type) and "client" in name.lower():
            monkeypatch.setattr(fb_api, name, no_meta)
    _serve(monkeypatch, _report())
    assert _post({"action": "hide", "country": "Mexico", "accounts": ["KLD_TST_901"]})[0] == 200
    assert _get("Mexico")[0] == 200
    assert _panel("mexico")[0] == 200
    assert _post({"action": "unhide", "country": "Mexico", "accounts": ["KLD_TST_901"]})[0] == 200


# ── review round: the page render path, broken files, link warning ───────

def test_page_render_path_omits_hidden_account(monkeypatch):
    """`_render_report` (the page itself), not only `/builder-panel`; a second render after hide."""
    rep = _report()
    monkeypatch.setattr(web, "get_cached_report", lambda: (rep, None, []))
    monkeypatch.setattr(web, "_load_ref_options", lambda: {})
    monkeypatch.setattr(web, "_load_draft_status", lambda: {})
    monkeypatch.setattr(web, "_build_account_map_view", lambda *a: {})
    monkeypatch.setattr(web, "_build_goals_view", lambda *a: {})
    monkeypatch.setattr(web, "_installed_release", lambda: {})
    monkeypatch.setattr(web, "resolve_period", lambda df, a, b, c: (a, b))
    monkeypatch.setattr(web, "report_for_period", lambda r, df, a, b: r)

    def recs(resp):
        return {c["country"]: sorted(c["open_recs"]) for c in resp.context["report"]["countries"]}

    first = web._render_report(MagicMock())
    assert recs(first)["Mexico"] == ["KLD_TST_901", "KLD_TST_902"]
    bh.hide(BUYER, "Mexico", ["KLD_TST_901"])
    second = web._render_report(MagicMock())
    assert recs(second) == {"Mexico": ["KLD_TST_902"], "Chile": ["KLD_TST_901"]}
    assert sorted(rep["countries"][0]["open_recs"]) == ["KLD_TST_901", "KLD_TST_902"], "cached report mutated"


def test_broken_file_is_kept_before_it_is_replaced(_local_dir, caplog):
    path = Path(_local_dir) / "builder_hidden_accounts.json"
    path.write_text("{broken", encoding="utf-8")
    with caplog.at_level("WARNING"):
        assert bh.load(BUYER) == set()
    assert "unreadable" in caplog.text
    bh.hide(BUYER, "Mexico", ["KLD_TST_901"])
    copies = list(Path(_local_dir).glob("builder_hidden_accounts.json.bad-*"))
    assert len(copies) == 1 and copies[0].read_text(encoding="utf-8") == "{broken"
    bh.hide(BUYER, "Mexico", ["KLD_TST_902"])   # a good file is not copied again
    assert len(list(Path(_local_dir).glob("builder_hidden_accounts.json.bad-*"))) == 1


def test_filter_error_is_logged_and_shows_everything(monkeypatch, caplog):
    bh.hide(BUYER, "Mexico", ["KLD_TST_901"])

    def boom(*a, **k):
        raise RuntimeError("key rule broken")

    monkeypatch.setattr(bh, "is_hidden", boom)
    rep = _report()
    with caplog.at_level("ERROR"):
        assert web._drop_builder_hidden_rows(rep) == 0
    assert "builder hidden list not applied" in caplog.text
    assert sorted(rep["countries"][0]["open_recs"]) == ["KLD_TST_901", "KLD_TST_902"]


def test_link_still_succeeds_when_unhide_fails(monkeypatch):
    from src.web import account_links

    bh.hide(BUYER, "Mexico", ["KLD_TST_901"])

    def boom(*a, **k):
        raise TimeoutError("lock busy")

    monkeypatch.setattr(bh, "unhide", boom)
    out = _link("KLD_TST_901", "Mexico")
    assert out["ok"] is True and out["changed"] is True and "still hidden in the builder" in out["warning"]
    assert "KLD_TST_901" in account_links.accounts_for("country", "Mexico")
