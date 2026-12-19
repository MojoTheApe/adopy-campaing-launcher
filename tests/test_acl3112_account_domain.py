"""ACL-3112 [Q1-A, Q2]: the Target root domain falls back to the account's last successful target (no network).

Accounts and domains are made up (*.example); the history file lives in a temporary config folder.
"""
import asyncio
import json
import socket
import sys
import uuid
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from src.web import app as web_app  # noqa: E402
from src.web import limited_qa  # noqa: E402


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("ACL-3112 tests must not reach the network")

    monkeypatch.setattr(requests, "request", refuse)
    monkeypatch.setattr(requests.Session, "request", refuse)
    real = socket.getaddrinfo

    def dns(host, *a, **kw):
        if host in (None, "localhost", "127.0.0.1", "::1"):
            return real(host, *a, **kw)
        raise AssertionError(f"ACL-3112 tests must not resolve {host}")

    monkeypatch.setattr(socket, "getaddrinfo", dns)


@pytest.fixture
def cfg(monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(web_app, "get_ad_account_map_path", lambda: str(tmp_path / "no-map.csv"))
    monkeypatch.setattr(web_app, "_get_upload_ref_cached", lambda: {})
    return tmp_path


def _row(account, target, status="succeeded", created="2026-12-08T10:00:00+00:00"):
    return {"request_id": str(uuid.uuid4()), "status": status, "facebook_account": account,
            "target_domain": target, "created_at": created, "country": "Chile", "result_urls": []}


def _history(cfg, rows):
    """Write the history file the way the store does (its own path), bypassing the lock."""
    path = limited_qa._history_path()
    path.write_text(json.dumps({"requests": rows}), encoding="utf-8")
    return path


# ── limited_qa.last_targets ──

def test_last_targets_takes_newest_successful_per_account(cfg):
    _history(cfg, [
        _row("Doc1", "old.example", created="2026-12-01T10:00:00+00:00"),
        _row("Doc1", "typo.example", status="failed", created="2026-12-08T10:00:00+00:00"),
        _row("Doc1", "good.example", created="2026-12-05T10:00:00+00:00"),
        _row("Doc2", "mixed.example", status="mixed"),
        _row("Doc3", "unknown.example", status="unknown"),
        _row("Doc4", "running.example", status="running"),
        _row("Doc5", "accepted.example", status="accepted"),
        _row("Doc6", "", status="succeeded"),
    ])
    targets = limited_qa.last_targets()
    assert targets[limited_qa.history_account_key("Doc1")] == "good.example"
    assert targets[limited_qa.history_account_key("Doc2")] == "mixed.example"
    for other in ("Doc3", "Doc4", "Doc5", "Doc6"):
        assert limited_qa.history_account_key(other) not in targets


def test_last_targets_reads_without_lock(cfg, monkeypatch):
    _history(cfg, [_row("Doc1", "good.example")])

    def boom(*a, **kw):
        raise AssertionError("the render path must not take the machine lock")

    monkeypatch.setattr(limited_qa, "machine_file_lock", boom)
    assert limited_qa.last_targets() == {limited_qa.history_account_key("Doc1"): "good.example"}


@pytest.mark.parametrize("payload", [
    "{broken", json.dumps({"requests": 5}), json.dumps([1, 2]), json.dumps({"requests": [1, "x", None]}),
    json.dumps({"requests": [{"request_id": "not-a-uuid", "status": "succeeded", "facebook_account": "Doc1",
                              "target_domain": "x.example"}]}),
])
def test_last_targets_never_raises(cfg, payload):
    limited_qa._history_path().write_text(payload, encoding="utf-8")
    assert limited_qa.last_targets() == {}


def test_last_targets_skips_bad_rows_and_keeps_good_ones(cfg):
    good = _row("Doc1", "good.example")
    _history(cfg, [{**_row("x" * 300, "long.example")}, {**_row(None, "none.example")},
                   {**_row("Doc2", None)}, {**_row("Doc3", 5)}, {**_row("Doc4", "a.example"), "created_at": None},
                   good])
    targets = limited_qa.last_targets()
    assert targets[limited_qa.history_account_key("Doc1")] == "good.example"
    assert targets[limited_qa.history_account_key("Doc4")] == "a.example"
    assert len(targets) == 2


def test_last_targets_permission_error_returns_empty(cfg, monkeypatch):
    _history(cfg, [_row("Doc1", "good.example")])

    def denied(*a, **kw):
        raise PermissionError("sharing violation")

    monkeypatch.setattr(Path, "read_text", denied)
    assert limited_qa.last_targets() == {}


def test_last_targets_survives_an_unexpected_error(cfg, monkeypatch):
    monkeypatch.setattr(limited_qa, "_load_unlocked", lambda **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    assert limited_qa.last_targets() == {}


@pytest.mark.parametrize("payload", ["{broken", json.dumps({"requests": 5})])
def test_a_broken_history_is_logged_not_silent(cfg, payload, caplog, monkeypatch):
    """Review: a corrupt history turns the fallback off for everyone; the log must say why."""
    monkeypatch.setattr(limited_qa, "_HISTORY_WARNED", None)
    limited_qa._history_path().write_text(payload, encoding="utf-8")
    with caplog.at_level("WARNING", logger=limited_qa._LOG.name):
        assert limited_qa.last_targets() == {}
    assert any("ACL-3112" in r.getMessage() for r in caplog.records)


def test_a_broken_history_is_logged_once_per_file_state(cfg, caplog, monkeypatch):
    """Review N2: every builder render reads the history; one warning per broken file, again when it changes."""
    monkeypatch.setattr(limited_qa, "_HISTORY_WARNED", None)
    path = limited_qa._history_path()
    path.write_text("{broken", encoding="utf-8")
    with caplog.at_level("WARNING", logger=limited_qa._LOG.name):
        for _ in range(3):
            assert limited_qa.last_targets() == {}
        assert len([r for r in caplog.records if "ACL-3112" in r.getMessage()]) == 1
        path.write_text("{broken differently", encoding="utf-8")
        assert limited_qa.last_targets() == {}
        assert len([r for r in caplog.records if "ACL-3112" in r.getMessage()]) == 2


def test_a_missing_history_is_not_logged(cfg, caplog):
    with caplog.at_level("WARNING", logger=limited_qa._LOG.name):
        assert limited_qa.last_targets() == {}
    assert not caplog.records


def test_other_history_readers_stay_quiet(cfg, caplog):
    limited_qa._history_path().write_text("{broken", encoding="utf-8")
    with caplog.at_level("WARNING", logger=limited_qa._LOG.name):
        assert limited_qa._load_unlocked() == []
    assert not caplog.records


def test_last_targets_normalizes_the_target(cfg):
    _history(cfg, [_row("Doc1", "  Hist.EXAMPLE ", created="2026-12-08T10:00:00+00:00"),
                   _row("Doc1", "older.example", created="2026-12-01T10:00:00+00:00"),
                   _row("Doc2", "   ")])
    targets = limited_qa.last_targets()
    assert targets == {limited_qa.history_account_key("Doc1"): "hist.example"}


def test_history_key_logs_an_unexpected_error(monkeypatch, caplog):
    monkeypatch.setattr(limited_qa, "n8n_account_name", lambda v: (_ for _ in ()).throw(AttributeError("refactor")))
    with caplog.at_level("WARNING", logger=limited_qa._LOG.name):
        assert limited_qa.history_account_key("Doc1") == ""
    assert any("ACL-3112" in r.getMessage() for r in caplog.records)


def test_history_key_joins_alias_names_and_keeps_numbered_accounts_apart():
    """B1: one key for both names of a rule account; "Main 2" never gets "Main"'s domain."""
    key = limited_qa.history_account_key
    assert key("FacebookMKTOBFM034") == key("KLD_BFM_034") == key("MKTOBFM034")
    assert key("FacebookDoc1 - X") == key("Doc1 - X")
    assert key("Main 2") != key("Main")
    # One BI account in several countries is one Facebook account: it shares its domain (ACL-3100 names).
    assert key("KLD_BFM_080 Chile") == key("KLD_BFM_080 Peru") == key("MKTOBFM080")
    assert key("") == key(None) == key("x" * 300) == ""


# ── app._build_account_preflight ──

def _info(monkeypatch, domains):
    import src.upload_agent.build_upload_excel as bue

    monkeypatch.setattr(bue, "get_account_info",
                        lambda ref, label, account_map=None: {"domain": domains.get(label, "")})


@pytest.mark.parametrize("saved, mapped, expected", [
    ("saved.example", "map.example", ("saved.example", "saved")),
    ("", "map.example", ("map.example", "map")),
    ("", "", ("hist.example", "history")),
])
def test_preflight_domain_order_saved_then_map_then_history(cfg, monkeypatch, saved, mapped, expected):
    from src.web import account_landings

    _history(cfg, [_row("Doc1", "hist.example")])
    if saved:
        assert account_landings.set_domain("Doc1", saved)["ok"]
    _info(monkeypatch, {"Doc1": mapped})
    pf = web_app._build_account_preflight(["Doc1"])["Doc1"]
    assert (pf["domain"], pf["domain_source"]) == expected


def test_preflight_without_any_domain_has_empty_source(cfg, monkeypatch):
    _info(monkeypatch, {})
    pf = web_app._build_account_preflight(["Doc9"])["Doc9"]
    assert (pf["domain"], pf["domain_source"]) == ("", "")


def test_preflight_history_matches_facebook_prefix_and_alias(cfg, monkeypatch):
    _history(cfg, [_row("Doc1 - X", "one.example"), _row("KLD_BFM_034", "bfm.example"), _row("Main", "main.example")])
    _info(monkeypatch, {})
    pf = web_app._build_account_preflight(["FacebookDoc1 - X", "FacebookMKTOBFM034", "Main 2", "Main"])
    assert pf["FacebookDoc1 - X"]["domain"] == "one.example"
    assert pf["FacebookMKTOBFM034"]["domain"] == "bfm.example"
    assert pf["Main 2"]["domain"] == "" and pf["Main 2"]["domain_source"] == ""
    assert pf["Main"]["domain"] == "main.example"
    for label in ("FacebookDoc1 - X", "FacebookMKTOBFM034", "Main"):  # review N4
        assert pf[label]["domain_source"] == "history", label


def test_history_is_read_once_per_preflight_build(cfg, monkeypatch):
    calls = []
    monkeypatch.setattr(limited_qa, "last_targets", lambda: calls.append(1) or {})
    _info(monkeypatch, {})
    web_app._build_account_preflight(["Doc1", "Doc2", "Doc3"])
    assert calls == [1]


def test_preflight_survives_history_failure(cfg, monkeypatch):
    """R1: a broken history only drops the fallback; the builder fragment still renders (200)."""
    from test_acl2672_lazy_builder import _report

    monkeypatch.setattr(limited_qa, "last_targets", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    _info(monkeypatch, {"KLD_Chi_0": "map.example"})
    pf = web_app._build_account_preflight(["KLD_Chi_0", "KLD_Chi_1"])
    assert pf["KLD_Chi_0"]["domain"] == "map.example" and pf["KLD_Chi_1"]["domain"] == ""

    rep = _report(["Chile"], 2)
    monkeypatch.setattr(web_app, "get_cached_report", lambda: (rep, None, []))
    monkeypatch.setattr(web_app, "resolve_period", lambda df, a, b, c: (a, b))
    monkeypatch.setattr(web_app, "report_for_period", lambda r, df, a, b: r)
    monkeypatch.setattr(web_app, "_add_linked_accounts_to_builder", lambda r: None)
    monkeypatch.setattr(web_app, "_drop_other_buyers_builder_rows", lambda r: None)
    monkeypatch.setattr(web_app, "_load_draft_status", lambda: {})
    response = asyncio.run(web_app.builder_panel_fragment(MagicMock(), country="chile"))
    body = response.body.decode("utf-8")
    assert response.status_code == 200
    assert 'data-landings-domain="map.example"' in body and 'data-landings-domain-source="map"' in body


def test_template_renders_history_source(cfg, monkeypatch):
    _history(cfg, [_row("KLD_Chi_0", "hist.example")])
    _info(monkeypatch, {})
    from test_acl2672_lazy_builder import _report

    rep = _report(["Chile"], 1)
    chile = rep["countries"][0]
    html = web_app._render_builder_panel(chile, report=rep, compare=None,
                                         account_preflight=web_app._build_account_preflight(["KLD_Chi_0"]),
                                         draft_status={})
    assert 'data-landings-domain="hist.example"' in html
    assert 'data-landings-domain-source="history"' in html


def test_jira_meta_id_prefill_requires_confirmed_workbook_identity(cfg, monkeypatch):
    meta_id = "1234567890123456"
    monkeypatch.setattr(web_app, "_get_upload_ref_cached", lambda: {
        "accounts": {"Exact Buyer Account": {"ad_account_id": meta_id}},
    })
    preflight = web_app._build_account_preflight(["Exact Buyer Account", "Buyer Account"])
    assert preflight["Exact Buyer Account"]["meta_account_id"] == meta_id
    assert preflight["Buyer Account"]["prefill"]["ad_account_id"] == meta_id
    assert preflight["Buyer Account"]["meta_account_id"] == ""
