"""ACL-3124 Task 6: bare Keitaro links saved on this machine are repaired once at start-up, with a backup.

Only temp folders: the autouse ACL_CONFIG_DIR of tests/conftest.py plus explicit monkeypatches. No network.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import socket
from datetime import datetime
from pathlib import Path

import pytest

from src.keitaro import fb_query as fq
from src.web import limited_qa
from src.web import tracking_link_repair as tlr

NOW = datetime(2026, 12, 9, 10, 15, 30)
STAMP = "20261209-101530"
BARE = "https://tkr.example.com/AbC123"
FULL = f"{BARE}?{fq.FB_QUERY}"
LEGACY = "https://tkr.example.com/Leg456/"
OTHER = "https://example.invalid/l?x=1"
_LOOPBACK = ("127.0.0.1", "::1", "localhost")


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """No network or DNS; loopback only (the Windows asyncio loop opens a local socket pair)."""
    real_getaddrinfo, real_connect = socket.getaddrinfo, socket.socket.connect

    def getaddrinfo(host, *a, **kw):
        if host not in _LOOPBACK:
            raise AssertionError("ACL-3124 tests must not reach the network")
        return real_getaddrinfo(host, *a, **kw)

    def connect(self, address):
        if not (isinstance(address, tuple) and address[0] in _LOOPBACK):
            raise AssertionError("ACL-3124 tests must not reach the network")
        return real_connect(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", connect)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    """The machine folder: map and Generate store live here."""
    folder = tmp_path / "acl"
    folder.mkdir()
    monkeypatch.setenv("ACL_CONFIG_DIR", str(folder))
    monkeypatch.setenv("META_AD_ACCOUNT_MAP_PATH", str(folder / "ad_account_map.csv"))
    return folder


HEADER = ["account_name", "ad_account_id", "buyer", "tracking_link", "link", "tracking_link_set", "note"]
ROWS = [
    ["Acc A", "act_1234567890", "Buyer 1", BARE, "", "1", "x, \"quoted\""],
    ["Acc B", "act_1234567890", "", FULL, "", "1", ""],
    ["Acc C", "act_1234567890", "Buyer 2", OTHER, "", "1", ""],
    ["Acc D", "act_1234567890", "", "", LEGACY, "", "keep"],
]


def _write_map(path: Path) -> bytes:
    stream = io.StringIO(newline="")
    w = csv.writer(stream, lineterminator="\r\n")
    w.writerow(HEADER)
    w.writerows(ROWS)
    data = b"\xef\xbb\xbf" + stream.getvalue().encode("utf-8")
    path.write_bytes(data)
    return data


def _read_map(path: Path) -> tuple[list[str], list[dict]]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
        return list(reader.fieldnames or []), rows


def _backups(folder: Path, name: str) -> list[Path]:
    return sorted(folder.glob(f"{name}.acl3124-*.bak"))


# ───────────────────────── account map ─────────────────────────

def test_the_map_gets_full_keitaro_links_and_a_backup_of_the_original(cfg):
    path = cfg / "ad_account_map.csv"
    original = _write_map(path)
    assert tlr.repair_account_map(path, NOW) == 2
    header, rows = _read_map(path)
    assert header == HEADER
    assert [r["tracking_link"] for r in rows] == [FULL, FULL, OTHER, ""]
    assert [r["link"] for r in rows] == ["", "", "", LEGACY + "?" + fq.FB_QUERY]
    expected = [dict(zip(HEADER, r)) for r in ROWS]
    for got, want in zip(rows, expected):
        assert {k: v for k, v in got.items() if k not in ("tracking_link", "link")} == \
               {k: v for k, v in want.items() if k not in ("tracking_link", "link")}
    [bak] = _backups(cfg, "ad_account_map.csv")
    assert bak.name == f"ad_account_map.csv.acl3124-{STAMP}.bak"
    assert bak.read_bytes() == original


def test_a_second_run_writes_nothing_and_makes_no_backup(cfg):
    path = cfg / "ad_account_map.csv"
    _write_map(path)
    tlr.repair_account_map(path, NOW)
    after = path.read_bytes()
    mtime = path.stat().st_mtime_ns
    assert tlr.repair_account_map(path, datetime(2026, 12, 9, 11, 0, 0)) == 0
    assert path.read_bytes() == after and path.stat().st_mtime_ns == mtime
    assert len(_backups(cfg, "ad_account_map.csv")) == 1


def test_a_map_without_keitaro_links_is_not_touched(cfg):
    path = cfg / "ad_account_map.csv"
    path.write_bytes(b"account_name,tracking_link\r\nAcc C," + OTHER.encode() + b"\r\n")
    before = path.read_bytes()
    assert tlr.repair_account_map(path, NOW) == 0
    assert path.read_bytes() == before and not _backups(cfg, "ad_account_map.csv")


def test_no_backup_means_no_write(cfg, monkeypatch):
    path = cfg / "ad_account_map.csv"
    original = _write_map(path)

    def refuse(*a, **kw):
        raise OSError("disk full")
    monkeypatch.setattr(tlr, "_backup", refuse)
    with pytest.raises(OSError):
        tlr.repair_account_map(path, NOW)
    assert path.read_bytes() == original


def test_a_map_inside_the_repository_is_never_rewritten(monkeypatch, caplog):
    repo_map = tlr._REPO_ROOT / "config" / "ad_account_map.csv"
    called = []
    monkeypatch.setattr(tlr, "_write_map", lambda *a: called.append(a))
    monkeypatch.setattr(tlr, "_backup", lambda *a: called.append(a))
    with caplog.at_level(logging.INFO, logger=tlr.__name__):
        assert tlr.repair_account_map(repo_map, NOW) == 0
    assert called == []
    assert any("ACL-3124" in r.getMessage() and "repository" in r.getMessage() for r in caplog.records)


def test_a_missing_map_is_fine(cfg):
    assert tlr.repair_account_map(cfg / "ad_account_map.csv", NOW) == 0


# ───────────────────────── Generate records ─────────────────────────

def _store(cfg: Path, rows) -> Path:
    path = cfg / "limited_qa_requests_dev.json"
    path.write_text(json.dumps({"version": 1, "requests": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


REC = [
    {"request_id": "not-a-uuid-row-kept", "created_at": "2026-12-01", "keitaro": {"tracking_url": BARE, "alias": "AbC123"}},
    {"request_id": "550e8400-e29b-41d4-a716-446655440000", "created_at": "2026-12-02",
     "keitaro": {"tracking_url": FULL, "alias": "AbC123"}},
    {"request_id": "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d", "created_at": "2026-12-03", "status": "done"},
    {"request_id": "1b9d6bcd-bbfd-4b2d-9b5d-ab8dfbbd4bed", "created_at": "2026-12-04",
     "keitaro": {"tracking_url": "https://t.example/AbCd1234", "name": "x"}},
]


def test_generate_records_get_the_full_link_and_a_backup(cfg):
    path = _store(cfg, REC)
    original = path.read_bytes()
    assert limited_qa.repair_tracking_urls(lambda p: tlr._backup(p, NOW)) == 1
    rows = json.loads(path.read_text(encoding="utf-8"))["requests"]
    assert [r.get("request_id") for r in rows] == [r["request_id"] for r in REC]      # order and count kept
    assert rows[0]["keitaro"] == {"tracking_url": FULL, "alias": "AbC123"}
    assert rows[1:] == REC[1:]
    [bak] = _backups(cfg, "limited_qa_requests_dev.json")
    assert bak.name == f"limited_qa_requests_dev.json.acl3124-{STAMP}.bak" and bak.read_bytes() == original
    # second run: nothing to do
    after = path.read_bytes()
    assert limited_qa.repair_tracking_urls(lambda p: tlr._backup(p, NOW)) == 0
    assert path.read_bytes() == after and len(_backups(cfg, "limited_qa_requests_dev.json")) == 1


@pytest.mark.parametrize("text", ["{not json", '{"version": 1, "requests": 5}', "[]"])
def test_a_malformed_store_is_left_alone_with_a_warning(cfg, caplog, text):
    path = cfg / "limited_qa_requests_dev.json"
    path.write_text(text, encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert limited_qa.repair_tracking_urls(lambda p: pytest.fail("no backup for a malformed store")) == 0
    assert path.read_text(encoding="utf-8") == text
    assert any("ACL-3124" in r.getMessage() for r in caplog.records)


def test_a_missing_store_is_fine(cfg):
    assert limited_qa.repair_tracking_urls(lambda p: pytest.fail("nothing to back up")) == 0


# ───────────────────────── run_once and start-up ─────────────────────────

def test_run_once_repairs_both_files_and_logs_counts_only(cfg, caplog):
    _write_map(cfg / "ad_account_map.csv")
    _store(cfg, REC)
    (cfg / "builder_drafts.json").write_text(json.dumps({"link": BARE}), encoding="utf-8")
    (cfg / "other.csv").write_text("tracking_link," + BARE + ",", encoding="utf-8")
    untouched = {p.name: p.read_bytes() for p in cfg.iterdir() if p.name in ("builder_drafts.json", "other.csv")}
    with caplog.at_level(logging.INFO):
        assert tlr.run_once(NOW) == {"map": 2, "generate": 1}
    text = " ".join(r.getMessage() for r in caplog.records if "ACL-3124" in r.getMessage())
    assert "ACL-3124: repaired 2 map link(s), 1 Generate record(s)" in text
    for secret in ("tkr.example.com", "Acc A", "Buyer 1", "act_1234567890", "AbC123"):
        assert secret not in " ".join(r.getMessage() for r in caplog.records), secret
    assert tlr.run_once(NOW) == {"map": 0, "generate": 0}
    # review N5: only the map and the Generate store (plus their backups) are touched
    assert {p.name: p.read_bytes() for p in cfg.iterdir() if p.name in untouched} == untouched
    assert sorted(p.name for p in cfg.iterdir() if p.name not in untouched and not p.name.endswith(".lock")) == [
        "ad_account_map.csv", f"ad_account_map.csv.acl3124-{STAMP}.bak", "limited_qa_requests_dev.json",
        f"limited_qa_requests_dev.json.acl3124-{STAMP}.bak"]


def test_run_once_survives_a_broken_map_and_still_repairs_the_store(cfg, monkeypatch, caplog):
    (cfg / "ad_account_map.csv").write_bytes(b"\xff\xfe\x00broken")
    _store(cfg, REC)
    with caplog.at_level(logging.WARNING):
        assert tlr.run_once(NOW) == {"map": 0, "generate": 1}
    assert (cfg / "ad_account_map.csv").read_bytes() == b"\xff\xfe\x00broken"
    assert any("ACL-3124" in r.getMessage() for r in caplog.records)


def _startup(monkeypatch, repair):
    from src.analysis_agent import account_refresh, campaign_inventory
    from src.web import app as web

    order: list[str] = []

    class Queue:
        def start(self):
            order.append("refresh")

    async def heal():
        order.append("heal")

    monkeypatch.setattr(tlr, "run_once", lambda *a, **kw: (order.append("repair"), repair())[1])
    monkeypatch.setattr(web, "_warm_control_paths", lambda: order.append("warm"))
    monkeypatch.setattr(campaign_inventory, "backend_ready", lambda: True)
    monkeypatch.setattr(account_refresh, "queue", lambda: Queue())
    monkeypatch.setattr(web, "_heal_rule_profiles_once", heal)
    monkeypatch.setattr(web.threading, "Thread", lambda *a, **kw: type("T", (), {"start": lambda self: None})())

    async def run():
        await web._warm_on_startup()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
    asyncio.run(run())
    return order


def test_start_up_repairs_first(monkeypatch):
    order = _startup(monkeypatch, lambda: {"map": 0, "generate": 0})
    assert order[0] == "repair"
    assert order.index("repair") < order.index("refresh") < order.index("heal")


def test_start_up_goes_on_when_the_repair_fails(monkeypatch, caplog):
    def boom():
        raise RuntimeError("repair broke")
    with caplog.at_level(logging.WARNING):
        order = _startup(monkeypatch, boom)
    assert order[0] == "repair" and "refresh" in order and "heal" in order
    assert any("ACL-3124" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("data", [
    b"account_name,tracking_link\r\nAcc A," + BARE.encode() + b",surplus\r\n",           # a row longer than the header
    b"account_name,tracking_link,tracking_link\r\nAcc A," + BARE.encode() + b",x\r\n",    # a repeated column name
])
def test_a_map_that_would_lose_cells_is_left_alone(cfg, caplog, data):
    path = cfg / "ad_account_map.csv"
    path.write_bytes(data)
    with caplog.at_level(logging.WARNING):
        assert tlr.repair_account_map(path, NOW) == 0
    assert path.read_bytes() == data and not _backups(cfg, "ad_account_map.csv")
    assert any("ACL-3124" in r.getMessage() for r in caplog.records)


def test_the_generate_store_lock_is_not_waited_on_for_long(cfg, monkeypatch):
    """Review: a lock held by another ACL process must not hold up the dashboard start."""
    from contextlib import contextmanager

    seen = []

    @contextmanager
    def lock(path, timeout=None):
        seen.append(timeout)
        raise TimeoutError("held")
        yield
    monkeypatch.setattr(limited_qa, "machine_file_lock", lock)
    _store(cfg, REC)
    assert tlr.run_once(NOW) == {"map": 0, "generate": 0}
    assert seen and seen[0] is not None and seen[0] <= 5


def test_a_failed_write_after_the_backup_names_the_backup(cfg, monkeypatch, caplog):
    path = cfg / "ad_account_map.csv"
    _write_map(path)

    def broken(*a):
        raise PermissionError(13, "Access is denied")
    monkeypatch.setattr(tlr, "_write_map", broken)
    with caplog.at_level(logging.WARNING):
        tlr.run_once(NOW)
    text = " ".join(r.getMessage() for r in caplog.records)
    assert f"ad_account_map.csv.acl3124-{STAMP}.bak" in text and "Access is denied" in text
    assert "tkr.example.com" not in text and "Acc A" not in text
