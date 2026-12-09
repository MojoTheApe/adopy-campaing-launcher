"""ACL-3147: the Asset of the Keitaro step is pre-filled from the landing, else from the last link of the account.

Server side: ``limited_qa.asset_hint`` (the precedence), ``keitaro.asset`` on new links and the local
``GET /api/limited-qa/requests/{id}/asset-hint`` route. Placeholder assets, accounts and ``*.example`` URLs only;
no network.
"""
import json
import logging
import socket
import sys
import uuid
from pathlib import Path

import pytest
import requests
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.keitaro import client as keitaro  # noqa: E402
from src.web import account_landings, account_links  # noqa: E402
from src.web import app as web_app  # noqa: E402
from src.web import limited_qa  # noqa: E402

EMPTY = {"asset": "", "source": "", "candidates": []}
LINK = {"offer_id": 1, "offer_ids": [1], "campaign_id": 2, "alias": "AbCd1234",
        "tracking_url": "https://tkr.example.com/AbCd1234"}


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("ACL-3147 tests must not reach the network")

    monkeypatch.setattr(requests, "request", refuse)
    monkeypatch.setattr(requests.Session, "request", refuse)
    real = socket.getaddrinfo

    def dns(host, *a, **kw):
        if host in (None, "localhost", "127.0.0.1", "::1", "testserver"):
            return real(host, *a, **kw)
        raise AssertionError(f"ACL-3147 tests must not resolve {host}")

    monkeypatch.setattr(socket, "getaddrinfo", dns)


@pytest.fixture
def config(monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "dev")
    monkeypatch.setenv("ACL_LIMITED_QA_INTAKE_URL", "https://n8n.maragents.cloud/webhook/acm-dev-0123456789abcdef")
    monkeypatch.setenv("ACL_LIMITED_QA_TOKEN", "t" * 48)
    return tmp_path


def _landings(config, account, rows):
    path = config / "account_landings.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    data[account] = [{"id": n + 1, **row} for n, row in enumerate(rows)]
    path.write_text(json.dumps(data), encoding="utf-8")


def _map(config, *pairs):
    lines = ["account_name,kind,value"] + [f"{account},asset,{value}" for account, value in pairs]
    (config / "account_links.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _row(account="Demo", created="2026-12-02T10:00:00+00:00", keitaro_link=None, **changes):
    row = {"request_id": str(uuid.uuid4()), "status": "succeeded", "result_urls": ["https://root.example/a"],
           "source_urls": ["https://lp.example/a"], "target_domain": "root.example", "country": "Chile",
           "facebook_account": account, "requester_id": "Dan Dicker", "created_at": created}
    if keitaro_link is not None:
        row["keitaro"] = keitaro_link
    row.update(changes)
    return limited_qa.save_request(row)


def _link(asset=None, name=None):
    link = {**LINK, "name": name or "Facebook_DD_LATAM - Global - FacebookDemo - All Brands - ES - Other - CL - All"}
    if asset is not None:
        link["asset"] = asset
    return link


# ── precedence ────────────────────────────────────────────────────────────────────────────────


def test_landing_asset_of_the_used_landing_wins(config):
    _landings(config, "Demo", [{"url": "https://lp.example/a", "asset": "AssetOne"},
                               {"url": "https://lp.example/b", "asset": "AssetTwo"}])
    record = _row(source_urls=["https://lp.example/b"])
    assert limited_qa.asset_hint(record) == {"asset": "AssetTwo", "source": "landing", "candidates": ["AssetTwo"]}


def test_no_url_match_falls_back_to_all_account_landings(config):
    _landings(config, "Demo", [{"url": "https://lp.example/a", "asset": "AssetOne"},
                               {"url": "https://lp.example/b", "asset": ""}])
    record = _row(source_urls=["https://lp.example/c"])
    hint = limited_qa.asset_hint(record)
    assert (hint["asset"], hint["source"]) == ("AssetOne", "landing")


def test_different_landing_assets_prefill_nothing(config):
    _landings(config, "Demo", [{"url": "https://lp.example/a", "asset": "AssetOne"},
                               {"url": "https://lp.example/b", "asset": "AssetTwo"},
                               {"url": "https://lp.example/c", "asset": " assetone "}])
    record = _row(source_urls=["https://lp.example/a", "https://lp.example/b", "https://lp.example/c"])
    hint = limited_qa.asset_hint(record)
    assert hint["asset"] == "" and hint["source"] == "landings_differ"
    assert hint["candidates"] == ["AssetOne", "AssetTwo"]
    assert hint["differ"] == ["AssetOne", "AssetTwo"]


def test_the_same_asset_in_another_case_and_spacing_is_one_value(config):
    _landings(config, "Demo", [{"url": "https://lp.example/a", "asset": "Asset  One"},
                               {"url": "https://lp.example/b", "asset": "asset one"}])
    record = _row(source_urls=["https://lp.example/a", "https://lp.example/b"])
    assert limited_qa.asset_hint(record) == {"asset": "Asset One", "source": "landing", "candidates": ["Asset One"]}


def test_landing_beats_last_used(config):
    _landings(config, "Demo", [{"url": "https://lp.example/a", "asset": "AssetOne"}])
    _row(keitaro_link=_link(asset="AssetTwo"), created="2026-12-01T10:00:00+00:00")
    record = _row()
    hint = limited_qa.asset_hint(record)
    assert (hint["asset"], hint["source"]) == ("AssetOne", "landing")
    assert hint["candidates"] == ["AssetOne", "AssetTwo"]


def test_last_used_for_the_same_account(config):
    _row(account="Demo", keitaro_link=_link(asset="AssetOne"), created="2026-12-01T10:00:00+00:00")
    _row(account="Demo", keitaro_link=_link(asset="AssetTwo"), created="2026-12-02T10:00:00+00:00")
    _row(account="Other", keitaro_link=_link(asset="AssetThree"), created="2026-12-03T10:00:00+00:00")
    _row(account="Demo", created="2026-12-04T10:00:00+00:00")  # newer, but without a link
    record = _row(account="FacebookDemo", created="2026-12-05T10:00:00+00:00")  # the builder label
    assert limited_qa.asset_hint(record) == {"asset": "AssetTwo", "source": "last_used",
                                             "candidates": ["AssetTwo"]}


def test_last_used_reads_legacy_names(config):
    legacy = "Facebook_DD_LATAM - Global - FacebookDemo - All Brands - ES - Asset Two - CO - All"
    _row(keitaro_link={k: v for k, v in _link(name=legacy).items() if k != "asset"},
         created="2026-12-01T10:00:00+00:00")
    _row(keitaro_link=_link(name="Something typed by hand"), created="2026-12-02T10:00:00+00:00")
    record = _row(created="2026-12-03T10:00:00+00:00")
    assert limited_qa.asset_hint(record)["asset"] == "Asset Two"
    assert limited_qa.asset_hint(record)["source"] == "last_used"


@pytest.mark.parametrize("name, asset", [
    ("Facebook_DD_LATAM - Global - FacebookDemo - All Brands - ES - Asset Two - CO - All", "Asset Two"),
    ("Facebook_YAB_GCC - Global - FacebookMKTO_1 - All Brands - AR - Asset - Two - AE - All", "Asset - Two"),
    ("Facebook_DD_LATAM - Global - Facebook Demo - All Brands - ES - X - CO - All", ""),
    ("Facebook_DD_LATAM - Global - FacebookDemo - All Brands - ES -  - CO - All", ""),
    ("Facebook_DD_LATAM - Global - FacebookDemo - All Brands - ES - X - CO - All (copy)", ""),  # review F3: anchored
    ("", ""),
    (None, ""),
    (5, ""),
])
def test_asset_from_name(name, asset):
    assert limited_qa.asset_from_name(name) == asset


def test_account_map_asset_is_only_a_candidate(config):
    _map(config, ("Demo", "AssetMap"), ("Other", "AssetElse"))
    record = _row()
    assert limited_qa.asset_hint(record) == {"asset": "", "source": "", "candidates": ["AssetMap"]}


def test_candidates_are_landing_then_last_used_then_map_at_most_ten(config):
    _landings(config, "Demo", [{"url": f"https://lp.example/{n}", "asset": f"Asset{n}"} for n in range(8)])
    _row(keitaro_link=_link(asset="AssetLast"), created="2026-12-01T10:00:00+00:00")
    _map(config, ("Demo", "asset0"), ("Demo", "AssetMap1"), ("Demo", "AssetMap2"))
    hint = limited_qa.asset_hint(_row(source_urls=[f"https://lp.example/{n}" for n in range(8)]))
    assert hint["source"] == "landings_differ"
    assert hint["candidates"] == [f"Asset{n}" for n in range(8)] + ["AssetLast", "AssetMap1"]


def test_nothing_known_gives_empty(config):
    assert limited_qa.asset_hint(_row()) == EMPTY


def test_invalid_landing_urls_are_skipped(config):
    _landings(config, "Demo", [{"url": "not a url", "asset": "AssetBad"},
                               {"url": "https://lp.example/a", "asset": "AssetOne"}])
    record = _row(source_urls=["https://lp.example/a", "javascript:alert(1)"])
    assert limited_qa.asset_hint(record)["asset"] == "AssetOne"


@pytest.mark.parametrize("broken, expected", [
    ("landings", {"asset": "AssetLast", "source": "last_used", "candidates": ["AssetLast", "AssetMap"]}),
    ("history", {"asset": "AssetOne", "source": "landing", "candidates": ["AssetOne", "AssetMap"]}),
    ("map", {"asset": "AssetOne", "source": "landing", "candidates": ["AssetOne", "AssetLast"]}),
])
def test_hint_never_raises(config, monkeypatch, caplog, broken, expected):
    _landings(config, "Demo", [{"url": "https://lp.example/a", "asset": "AssetOne"}])
    _row(keitaro_link=_link(asset="AssetLast"), created="2026-12-01T10:00:00+00:00")
    _map(config, ("Demo", "AssetMap"))
    record = _row()

    def boom(*a, **kw):
        raise OSError("locked")

    target = {"landings": (account_landings, "get_landings"), "history": (limited_qa, "_load_unlocked"),
              "map": (account_links, "values_for")}[broken]
    monkeypatch.setattr(*target, boom)
    with caplog.at_level(logging.WARNING, logger=limited_qa.__name__):
        assert limited_qa.asset_hint(record) == expected
    assert "ACL-3147: asset hint failed" in caplog.text


@pytest.mark.parametrize("record", [None, [], "x", {"facebook_account": None, "source_urls": 5},
                                    {"facebook_account": ["Demo"], "source_urls": [None, 1]}])
def test_hint_of_an_odd_record_is_empty(config, record):
    _landings(config, "Demo", [{"url": "https://lp.example/a", "asset": "AssetOne"}])
    assert limited_qa.asset_hint(record) == EMPTY


def test_broken_landings_file_gives_the_next_source(config):
    (config / "account_landings.json").write_text("{not json", encoding="utf-8")
    _row(keitaro_link=_link(asset="AssetLast"), created="2026-12-01T10:00:00+00:00")
    assert limited_qa.asset_hint(_row())["asset"] == "AssetLast"


# ── the link stores its asset ─────────────────────────────────────────────────────────────────


def test_new_link_stores_the_asset(config, monkeypatch):
    monkeypatch.setattr(keitaro, "create_tracking_link", lambda *a: dict(LINK))
    record = _row(account="Doc533")
    done = limited_qa.create_tracking_link(record["request_id"], "  Asset   Two ", "230")
    assert done["keitaro"]["asset"] == "Asset Two"
    assert " - Asset Two - " in done["keitaro"]["name"]
    assert limited_qa.get_request(record["request_id"])["keitaro"]["asset"] == "Asset Two"
    # the next request of this account gets it as "last used"
    hint = limited_qa.asset_hint(_row(account="Doc533", created="2026-12-03T10:00:00+00:00"))
    assert (hint["asset"], hint["source"]) == ("Asset Two", "last_used")


# ── the route ─────────────────────────────────────────────────────────────────────────────────


def test_asset_hint_route(config, monkeypatch):
    _landings(config, "Demo", [{"url": "https://lp.example/a", "asset": "AssetOne"}])
    record = _row()
    pooled = []
    real_pool = web_app._in_lqa_pool

    async def spy(fn, /, *args):
        pooled.append(getattr(fn, "__name__", repr(fn)))
        return await real_pool(fn, *args)

    monkeypatch.setattr(web_app, "_in_lqa_pool", spy)
    client = TestClient(web_app.app, base_url="http://127.0.0.1")
    url = f"/api/limited-qa/requests/{record['request_id']}/asset-hint"
    reply = client.get(url)
    assert reply.status_code == 200
    assert reply.json() == {"asset": "AssetOne", "source": "landing", "candidates": ["AssetOne"]}
    assert pooled == ["get_request", "asset_hint"]
    assert client.get("/api/limited-qa/requests/not-an-id/asset-hint").status_code == 400
    missing = client.get(f"/api/limited-qa/requests/{uuid.uuid4()}/asset-hint")
    assert missing.status_code == 404 and missing.json() == {"error": "Request not found."}
    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "prod")
    assert client.get(url).status_code == 503


def test_asset_hint_route_never_500s_on_a_locked_history(config, monkeypatch, caplog):
    record = _row()

    def locked(*a, **kw):
        raise TimeoutError("machine lock busy")

    monkeypatch.setattr(limited_qa, "get_request", locked)
    client = TestClient(web_app.app, base_url="http://127.0.0.1")
    with caplog.at_level(logging.WARNING):
        reply = client.get(f"/api/limited-qa/requests/{record['request_id']}/asset-hint")
    assert reply.status_code == 200 and reply.json() == EMPTY
    assert "ACL-3147" in caplog.text


def test_a_landing_url_with_a_bad_port_does_not_hide_the_others(config):
    """Review F2: ``http://h:99999`` raises a plain ValueError in urlsplit().port."""
    _landings(config, "Demo", [{"url": "http://lp.example:99999/x", "asset": "AssetBad"},
                               {"url": "https://lp.example/a", "asset": "AssetOne"}])
    record = _row(source_urls=["https://lp.example/a"])
    assert limited_qa.asset_hint(record)["asset"] == "AssetOne"


def test_used_landing_is_matched_by_its_normalized_url(config):
    """A fragment or spaces do not break the match (a plain string compare would fall back to all landings)."""
    _landings(config, "Demo", [{"url": "https://lp.example/a", "asset": "AssetOne"},
                               {"url": "https://lp.example/b#top", "asset": "AssetTwo"}])
    record = _row(source_urls=[" https://lp.example/b "])
    assert limited_qa.asset_hint(record) == {"asset": "AssetTwo", "source": "landing", "candidates": ["AssetTwo"]}
