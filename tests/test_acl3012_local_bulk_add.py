"""ACL-3012: у каждого пользователя на Home есть «Add accounts to my map»; без ключа владельца хаб не вызывается."""
from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

from tests.test_acl2920_assign_follows_logged_as import D1, FakeHub, _post  # noqa: F401
from src.web import user_assign as ua


@pytest.fixture
def buyer(monkeypatch, tmp_path):
    """Машина байера: ключа владельца нет, хаб подменён счётчиком вызовов, конфиг — во временной папке."""
    from unittest.mock import patch

    monkeypatch.delenv("ACL_HUB_OWNER_KEY", raising=False)
    monkeypatch.setenv("ACL_HUB_URL", "https://hub.example")
    from config import paths
    from src.web import account_links

    local = tmp_path / "local"
    local.mkdir()
    monkeypatch.setattr(paths, "get_local_config_dir", lambda: str(local))
    monkeypatch.setattr(account_links, "get_local_config_dir", lambda: str(local))
    csv_path = tmp_path / "ad_account_map.csv"
    csv_path.write_text(
        "account_name,ad_account_id,page_id,multilogin_instance,folder_id,profile_id\n"
        "Alpha 1,act_" + D1 + ",77,A,f-1,p-1\n", encoding="utf-8")
    fake = FakeHub()
    real = ua.HubClient
    monkeypatch.setattr(ua, "HubClient", lambda *a, **k: real("https://hub.example", "k", fake))
    with patch("src.web.app.get_ad_account_map_path", return_value=str(csv_path)), \
            patch("src.analysis_agent.gsheet_accounts.fetch_account_rows", return_value=[{"account_label": "Sheet Only"}]):
        yield fake


def _rows():
    from src.web import app as app_mod

    with open(app_mod.get_ad_account_map_path(), encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _check(text):
    from src.web import app as app_mod

    return _post(app_mod.api_user_assign_local_preview, {"text": text})[1]["results"]


def _add(text):
    from src.web import app as app_mod

    return _post(app_mod.api_user_assign_local_add, {"text": text})[1]


def test_home_map_offers_the_local_block_only_without_the_key(monkeypatch):
    from src.web import app as app_mod

    src = (Path(app_mod.__file__).parent / "templates" / "_account_map.html").read_text(encoding="utf-8")
    assert '{% include "_user_assign_local.html" %}' in src
    monkeypatch.delenv("ACL_HUB_OWNER_KEY", raising=False)
    assert app_mod._user_assign_enabled() is False        # шаблон рисует локальный блок при `not enabled()`
    html = (Path(app_mod.__file__).parent / "templates" / "_user_assign_local.html").read_text(encoding="utf-8")
    assert "Add accounts to my map" in html and 'id="ual-check"' in html and 'id="ual-add"' in html
    monkeypatch.setenv("ACL_HUB_OWNER_KEY", "KEY")
    assert app_mod._user_assign_enabled() is True          # с ключом — прежний «Assign accounts to…»


def test_check_labels_each_line_and_writes_nothing(buyer):
    res = _check("Alpha 1, PE\nGamma 9, PE\nDelta 4, ZZ")
    assert [r["state"] for r in res] == ["found", "add", "not_found"]
    assert res[1]["country"] == "Peru"
    assert "ZZ" in res[2]["error"]                         # неизвестный код назван
    assert [r["account_name"] for r in _rows()] == ["Alpha 1"]


def test_add_writes_the_map_and_the_peru_group_with_optional_act(buyer):
    from src.web import account_links

    data = _add("Gamma 9, PE\nDelta 4, PE, act_" + "4" * 14)
    assert data["ok"] and data["added"] == ["Gamma 9", "Delta 4"]
    rows = {r["account_name"]: r for r in _rows()}
    assert rows["Gamma 9"]["country"] == "Peru" and rows["Gamma 9"]["ad_account_id"] == ""
    assert rows["Delta 4"]["country"] == "Peru" and rows["Delta 4"]["ad_account_id"].endswith("4" * 14)
    assert account_links.values_for("Gamma 9", "country") == ["Peru"]
    assert account_links.values_for("Delta 4", "country") == ["Peru"]
    assert buyer.calls == []                               # хаб не вызывался


def test_existing_accounts_stay_unchanged_and_unknown_codes_stay_not_found(buyer):
    before = _rows()[0]
    data = _add("Alpha 1, SA\nGamma 9, QQ")
    assert data["added"] == []
    assert [r["state"] for r in data["results"]] == ["found", "not_found"]
    assert 'QQ' in data["results"][1]["error"]
    assert _rows() == [before]


def test_local_mode_ignores_the_shared_list_and_part_of_a_name(buyer):
    res = _check("Sheet Only\nAlpha")
    assert [r["state"] for r in res] == ["not_found", "not_found"]
    assert all("name, PE" in r["error"] for r in res)


def test_no_hub_request_and_hub_routes_stay_closed_without_the_key(buyer):
    from src.web import app as app_mod

    _check("Gamma 9, PE")
    _add("Delta 4, PE")
    assert buyer.calls == []
    status, data = _post(app_mod.api_user_assign_send, {"buyer": "B", "user_email": "a@b.co", "text": "Gamma 9, PE"})
    assert status == 403 and buyer.calls == []


def test_add_refreshes_the_home_map_in_place_without_reload():
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    root = Path(__file__).parent
    js = root.parent / "src" / "web" / "static" / "user_assign_local.js"
    out = subprocess.run([node, str(root / "acl3012_local_add_refresh_harness.cjs"), str(js)],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and "ok" in out.stdout, out.stdout + out.stderr


def test_the_local_block_sits_before_the_campaign_managers_section():
    from src.web import app as app_mod

    src = (Path(app_mod.__file__).parent / "templates" / "_account_map.html").read_text(encoding="utf-8")
    assert src.index("_user_assign_local.html") < src.index('id="amap-cm"')


def test_the_owner_block_also_stays_before_the_campaign_managers_section():
    from src.web import app as app_mod

    src = (Path(app_mod.__file__).parent / "templates" / "_account_map.html").read_text(encoding="utf-8")
    assert src.index("_user_assign.html") < src.index('id="amap-cm"')
