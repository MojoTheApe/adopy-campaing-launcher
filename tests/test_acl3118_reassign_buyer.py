"""ACL-3118: an account tagged to another buyer is named on connect and moved only on request."""
from __future__ import annotations

import asyncio
import csv
import json
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest

from src.web import account_buyer
from src.web.app import app
from tests.test_per_buyer_account_map import _patch, _select, _write_map, env  # noqa: F401

HEAD = ["account_name", "ad_account_id", "profile_id", "country", "proxy_host", "tracking_link", "buyer"]
ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "src" / "web" / "templates" / "report.html"


def _read_map(path):
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _row(name, buyer=""):
    return {"account_name": name, "ad_account_id": "act_1", "profile_id": "p-1", "country": "Colombia",
            "proxy_host": "h", "tracking_link": "https://example.test/x", "buyer": buyer}


def _move(name, buyer):
    async def go():
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
            r = await c.post("/api/account-buyer", json={"account_name": name, "buyer": buyer})
            return r.status_code, r.json()
    return asyncio.run(go())


def test_connecting_another_buyers_row_names_the_owner_and_does_not_retag(env):
    _write_map(env, [_row("KLD_BFM_074", "1109")], HEAD)
    _select("1101")

    answer = json.loads(_patch({"account_name": "KLD_BFM_074", "profile_id": "p-2"}).body)

    assert answer["ok"] and answer["other_owner"] == "1109" and answer["selected"] == "1101"
    assert _read_map(env)[0]["buyer"] == "1109"


def test_connecting_own_row_or_a_new_one_says_nothing(env):
    _write_map(env, [_row("KLD_BFM_074", "1101")], HEAD)
    _select("1101")

    for name in ("KLD_BFM_074", "Fresh1"):
        answer = json.loads(_patch({"account_name": name, "profile_id": "p-2"}).body)
        assert answer["ok"] and "other_owner" not in answer


def test_default_buyers_row_connected_by_someone_else_names_the_default(env):
    _write_map(env, [_row("KLD_BFM_074")], HEAD)
    _select("1101")

    answer = json.loads(_patch({"account_name": "KLD_BFM_074"}).body)

    assert answer["other_owner"] == "Owner"


@pytest.mark.parametrize("asked", ["KLD_BFM_074", "FacebookMKTOBFM074"])
def test_move_changes_only_the_buyer_and_the_picker_follows(env, asked):
    before_rows = [_row("KLD_BFM_074", "1109"), _row("Other1", "1109")]
    _write_map(env, before_rows, HEAD)
    assert account_buyer.is_visible(asked, "1109") and not account_buyer.is_visible(asked, "1101")

    status, body = _move(asked, "1101")

    assert status == 200 and body == {"ok": True, "account_name": "KLD_BFM_074"}
    assert _read_map(env) == [dict(before_rows[0], buyer="1101"), before_rows[1]]
    assert account_buyer.is_visible(asked, "1101")
    assert not account_buyer.is_visible(asked, "1109") and not account_buyer.is_visible(asked, "Owner")


def test_move_to_the_default_buyer_clears_the_tag(env):
    _write_map(env, [_row("KLD_BFM_074", "1109")], HEAD)

    status, _ = _move("KLD_BFM_074", "Owner")

    assert status == 200 and _read_map(env)[0]["buyer"] == ""


def test_move_adds_the_column_to_an_old_map(env):
    _write_map(env, [{"account_name": "A1", "ad_account_id": "act_1", "profile_id": "p"}])

    assert _move("A1", "1101")[0] == 200
    assert _read_map(env) == [{"account_name": "A1", "ad_account_id": "act_1", "profile_id": "p", "buyer": "1101"}]


def test_move_refuses_an_unknown_account_and_an_empty_buyer(env):
    _write_map(env, [_row("KLD_BFM_074", "1109")], HEAD)

    assert _move("Nobody", "1101")[0] == 404
    assert _move("KLD_BFM_074", " ")[0] == 400
    assert _read_map(env)[0]["buyer"] == "1109"


def test_move_is_not_available_in_web(env, monkeypatch):
    _write_map(env, [_row("KLD_BFM_074", "1109")], HEAD)
    monkeypatch.setattr("src.web.web_child.is_web_child", lambda: True)

    status, body = _move("KLD_BFM_074", "1101")

    assert status == 409 and not body["ok"]
    assert _read_map(env)[0]["buyer"] == "1109"


def test_accounts_page_lists_the_buyers_to_move_to(env, monkeypatch):
    import pandas as pd

    _write_map(env, [_row("A1", "1101")], HEAD)
    _select("1101")
    monkeypatch.setattr("src.analysis_agent.gsheet_accounts.fetch_account_rows",
                        lambda *a, **k: [{"account_label": "SheetOnly"}])
    monkeypatch.setattr("src.fb_ads_rpa.mlx_profiles.open_profiles_detailed", lambda: [])
    df = pd.DataFrame([{"Account Alias": "Z", "CM": "1109"}])
    monkeypatch.setattr("src.web.app.get_cached_report", lambda *a, **k: ({}, df, []))

    async def go():
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
            return (await c.get("/api/accounts-overview")).json()

    data = asyncio.run(go())

    assert data["ok"], data
    assert data["buyers"] == ["1101", "1109", "Owner"] and data["selected_buyer"] == "1101"
    movable = {a["label"]: a["buyer_movable"] for a in data["accounts"]}
    assert movable == {"A1": True, "SheetOnly": False}


def _js_function(name: str) -> str:
    text = TEMPLATE.read_text(encoding="utf-8")
    start = text.index(f"async function {name}(")
    return text[start:text.index("\n}\n", start) + 3]


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
@pytest.mark.parametrize("agreed, posts", [
    (False, []),
    (True, [["/api/account-buyer", {"account_name": "A1", "buyer": "1101"}]]),
])
def test_the_connect_prompt_moves_only_on_an_explicit_yes(tmp_path, agreed, posts):
    script = tmp_path / "offer.cjs"
    script.write_text(
        "const seen = {posts: []};\n"
        "async function aclConfirm(text, o) { seen.text = text; seen.ok = o.okLabel; return "
        f"{json.dumps(agreed)}; }}\n"
        "async function aclAlert() {}\n"
        "async function fetch(url, o) { seen.posts.push([url, JSON.parse(o.body)]);"
        " return {json: async () => ({ok: true})}; }\n"
        + _js_function("amapMoveBuyer") + _js_function("amapOfferBuyerMove")
        + "amapOfferBuyerMove({saved: 'A1', other_owner: '1109', selected: '1101'})"
        ".then(() => console.log(JSON.stringify(seen)));\n",
        encoding="utf-8")

    out = subprocess.run(["node", str(script)], capture_output=True, text=True, encoding="utf-8", check=True)

    seen = json.loads(out.stdout)
    assert "1109" in seen["text"] and seen["ok"] == "Move to 1101"
    assert seen["posts"] == posts


def test_every_connect_flow_offers_the_move():
    text = TEMPLATE.read_text(encoding="utf-8")
    assert text.count("await amapOfferBuyerMove(") == 3
