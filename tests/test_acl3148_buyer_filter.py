"""ACL-3148: each LP duplication request carries its Keitaro buyer (code and name) for the "Show" filter.

Server side: ``limited_qa.buyer_code`` / ``with_buyers`` and the list route. Manager codes only, no names in
fixtures; no network.
"""
import logging
import socket
import sys
import threading
import uuid
from pathlib import Path

import pytest
import requests
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.keitaro import client as keitaro  # noqa: E402
from src.web import app as web_app  # noqa: E402
from src.web import limited_qa  # noqa: E402
from tests.conftest import GENERIC_CM_NAMES, write_cm_map

# ACL-3164: names come from the generic BI manager map of tests/conftest.py.
pytestmark = pytest.mark.usefixtures("generic_cm_map")

LINK = {"offer_id": 1, "campaign_id": 2, "alias": "AbCd1234", "tracking_url": "https://tkr.example.com/AbCd1234",
        "name": "Campaign name"}


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("ACL-3148 tests must not reach the network")

    monkeypatch.setattr(requests, "request", refuse)
    monkeypatch.setattr(requests.Session, "request", refuse)
    real = socket.getaddrinfo

    def dns(host, *a, **kw):
        if host in (None, "localhost", "127.0.0.1", "::1", "testserver"):
            return real(host, *a, **kw)
        raise AssertionError(f"ACL-3148 tests must not resolve {host}")

    monkeypatch.setattr(socket, "getaddrinfo", dns)


@pytest.fixture
def config(monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    write_cm_map(GENERIC_CM_NAMES)  # ACL-3164: the map lives in the per-test config folder
    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "dev")
    monkeypatch.setenv("ACL_LIMITED_QA_INTAKE_URL", "https://n8n.maragents.cloud/webhook/acm-dev-0123456789abcdef")
    monkeypatch.setenv("ACL_LIMITED_QA_TOKEN", "t" * 48)
    return tmp_path


def _name(code):
    return GENERIC_CM_NAMES[code]


def test_buyer_code_prefers_the_link_manager():
    record = {"requester_id": "1005", "keitaro": {**LINK, "requester_id": "1101"}}
    assert limited_qa.buyer_code(record) == "1101"


def test_buyer_code_falls_back_to_the_request_requester():
    assert limited_qa.buyer_code({"requester_id": "1005"}) == "1005"
    # the page sends the stats name of the Campaign Manager: it is mapped too
    assert limited_qa.buyer_code({"requester_id": _name("1005")}) == "1005"
    # a link without a known manager (older link) uses the request's requester
    assert limited_qa.buyer_code({"requester_id": "1005", "keitaro": {**LINK, "requester_id": "9999"}}) == "1005"
    assert limited_qa.buyer_code({"requester_id": "1005", "keitaro": {**LINK}}) == "1005"


@pytest.mark.parametrize("record", [
    {"requester_id": "Somebody Else"}, {"requester_id": None}, {}, {"requester_id": "1005x", "keitaro": "x"},
    {"requester_id": ["1005"]}, None, "row",
])
def test_buyer_code_unknown_is_empty(record):
    assert limited_qa.buyer_code(record) == ""


def test_buyer_code_non_dict_keitaro_still_uses_the_requester():
    assert limited_qa.buyer_code({"requester_id": "1005", "keitaro": ["x"]}) == "1005"


def test_with_buyers_adds_code_and_name_and_maps_each_requester_once(monkeypatch):
    calls = []
    real = keitaro.code_for
    monkeypatch.setattr(keitaro, "code_for", lambda who: calls.append(who) or real(who))
    rows = [{"request_id": "a", "requester_id": "1005"}, {"request_id": "b", "requester_id": "1005"},
            {"request_id": "c", "requester_id": "Somebody Else"},
            {"request_id": "d", "requester_id": "1005", "keitaro": {**LINK, "requester_id": "1101"}}]
    out = limited_qa.with_buyers(rows)
    assert [(r["request_id"], r["buyer_code"]) for r in out] == [("a", "1005"), ("b", "1005"), ("c", ""),
                                                                  ("d", "1101")]
    assert [r["buyer_name"] for r in out] == [_name("1005"), _name("1005"), "", _name("1101")]
    assert sorted(calls) == ["1005", "Somebody Else"]
    assert "buyer_code" not in rows[0]  # the stored rows are not changed


def test_with_buyers_never_raises(monkeypatch, caplog):
    def boom(who):
        raise RuntimeError("broken map")

    monkeypatch.setattr(keitaro, "code_for", boom)
    rows = [{"request_id": "a", "requester_id": "1005"}, "not a row"]
    with caplog.at_level(logging.WARNING, logger=limited_qa.__name__):
        out = limited_qa.with_buyers(rows)
    assert out[0]["buyer_code"] == "" and out[0]["buyer_name"] == "" and out[0]["request_id"] == "a"
    assert out[1] == "not a row"
    assert "ACL-3148" in caplog.text


def test_public_rows_carry_buyer_and_survive_errors(config, monkeypatch):
    rid = str(uuid.uuid4())
    limited_qa.save_request({"request_id": rid, "status": "succeeded", "result_urls": ["https://root.example/a"],
                             "target_domain": "root.example", "country": "Chile", "facebook_account": "Demo",
                             "requester_id": "1005", "created_at": "2026-12-09T10:00:00+00:00",
                             "keitaro": {**LINK, "requester_id": "1101"}})
    client = TestClient(web_app.app, base_url="http://127.0.0.1")
    row = client.get("/api/limited-qa/requests").json()["requests"][0]
    assert (row["buyer_code"], row["buyer_name"]) == ("1101", _name("1101"))
    assert row["keitaro"]["tracking_url"] == LINK["tracking_url"]

    def boom(record):
        raise RuntimeError("broken")

    monkeypatch.setattr(limited_qa, "buyer_code", boom)
    reply = client.get("/api/limited-qa/requests")
    assert reply.status_code == 200
    row = reply.json()["requests"][0]
    assert row["request_id"] == rid and row["keitaro"]["tracking_url"] == LINK["tracking_url"]
    assert (row["buyer_code"], row["buyer_name"]) == ("", "")


def test_list_route_maps_buyers_inside_the_pool(config, monkeypatch):
    limited_qa.save_request({"request_id": str(uuid.uuid4()), "status": "failed", "target_domain": "root.example",
                             "country": "Chile", "facebook_account": "Demo", "requester_id": "1005",
                             "created_at": "2026-12-09T10:00:00+00:00"})
    pooled, loop_threads = [], []
    real_pool = web_app._in_lqa_pool

    async def spy(fn, /, *args):
        pooled.append(fn)
        loop_threads.append(threading.get_ident())  # the event loop's thread
        return await real_pool(fn, *args)

    called, threads = [], []
    real_with = limited_qa.with_buyers

    def with_buyers(rows):
        called.append(len(rows))
        threads.append(threading.get_ident())
        return real_with(rows)

    monkeypatch.setattr(limited_qa, "with_buyers", with_buyers)
    monkeypatch.setattr(web_app, "_in_lqa_pool", spy)
    client = TestClient(web_app.app, base_url="http://127.0.0.1")
    rows = client.get("/api/limited-qa/requests").json()["requests"]
    assert rows[0]["buyer_code"] == "1005"
    assert called == [1] and len(pooled) == 1
    # review F3 (B10): the buyer mapping reads files, so it runs in the pool, never on the event loop
    assert threads[0] not in loop_threads


def test_a_broken_name_map_logs_its_traceback_once(monkeypatch, caplog):
    monkeypatch.setattr(limited_qa, "_BUYER_WARNED", set())
    monkeypatch.setattr(keitaro, "code_for", lambda who: (_ for _ in ()).throw(ValueError("bad map")))
    with caplog.at_level(logging.WARNING, logger=limited_qa.__name__):
        limited_qa.with_buyers([{"request_id": "a", "requester_id": "x"}])
        limited_qa.with_buyers([{"request_id": "b", "requester_id": "y"}])
    records = [r for r in caplog.records if "ACL-3148" in r.getMessage()]
    assert len(records) == 2 and records[0].exc_info and not records[1].exc_info
    assert "ValueError" in records[1].getMessage()


def test_buyer_code_itself_never_raises(monkeypatch, caplog):
    """Review F4 (R4): buyer_code on its own swallows a broken name map and logs it."""
    monkeypatch.setattr(limited_qa, "_BUYER_WARNED", set())
    monkeypatch.setattr(keitaro, "code_for", lambda who: (_ for _ in ()).throw(ValueError("bad map")))
    with caplog.at_level(logging.WARNING, logger=limited_qa.__name__):
        assert limited_qa.buyer_code({"request_id": "a", "requester_id": "x"}) == ""
    assert any("ACL-3148" in r.getMessage() for r in caplog.records)
