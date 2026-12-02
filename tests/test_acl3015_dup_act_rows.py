"""ACL-3015: один номер рекламного кабинета может стоять в нескольких строках карты."""
import csv
import json

import pytest

from tests.test_account_map_patch import _patch_request, _read_rows
from unittest.mock import patch

ACT = "9" * 15            # номер собираем в тесте: сканер секретов не любит длинные цифры в коде


def _write(path, rows):
    cols = ["account_name", "ad_account_id", "profile_id", "folder_id", "country", "tracking_link"]
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in cols})


@pytest.fixture
def csv_path(tmp_path):
    p = tmp_path / "ad_account_map.csv"
    with patch("src.web.app.get_ad_account_map_path", return_value=str(p)):
        yield p


def patch_row(body):
    return json.loads(_patch_request(body))


def test_the_same_number_can_be_saved_into_a_second_row(csv_path):
    _write(csv_path, [{"account_name": "Doc351 - Old", "ad_account_id": "act_" + ACT, "profile_id": "p-old"}])
    out = patch_row({"account_name": "Doc351", "ad_account_id": "act_" + ACT, "profile_id": "p-new"})
    assert out["ok"] is True
    rows = {r["account_name"]: r for r in _read_rows(csv_path)}
    assert rows["Doc351"]["ad_account_id"] == "act_" + ACT and rows["Doc351 - Old"]["ad_account_id"] == "act_" + ACT
    assert rows["Doc351"]["profile_id"] == "p-new" and rows["Doc351 - Old"]["profile_id"] == "p-old"


def test_a_link_to_ads_manager_with_a_shared_number_is_accepted(csv_path):
    _write(csv_path, [{"account_name": "First", "ad_account_id": "act_" + ACT}])
    out = patch_row({"account_name": "Second", "ad_account_id": "https://adsmanager.facebook.com/adsmanager/manage/campaigns?act=" + ACT})
    assert out["ok"] is True
    assert {r["ad_account_id"] for r in _read_rows(csv_path)} == {"act_" + ACT}


def test_an_unreadable_number_is_still_refused(csv_path):
    _write(csv_path, [{"account_name": "First", "ad_account_id": "act_" + ACT}])
    for bad in ("not a number", "act_", "##"):
        out = patch_row({"account_name": "Second", "ad_account_id": bad})
        assert out["ok"] is False and "Could not read the ad_account_id" in out["error"]
    assert [r["account_name"] for r in _read_rows(csv_path)] == ["First"]


def test_editing_a_row_with_a_shared_number_keeps_its_other_columns(csv_path):
    _write(csv_path, [{"account_name": "One", "ad_account_id": "act_" + ACT, "folder_id": "f1", "country": "PE",
                       "tracking_link": "https://t.example/x"},
                      {"account_name": "Two", "ad_account_id": "act_" + ACT, "folder_id": "f2", "country": "CL"}])
    assert patch_row({"account_name": "Two", "profile_id": "p2"})["ok"]
    assert patch_row({"account_name": "One", "ad_account_id": "act_" + ACT})["ok"]       # то же значение в своей строке
    rows = {r["account_name"]: r for r in _read_rows(csv_path)}
    assert rows["One"]["tracking_link"] == "https://t.example/x" and rows["One"]["folder_id"] == "f1"
    assert rows["Two"]["profile_id"] == "p2" and rows["Two"]["country"] == "CL"
    assert len(rows) == 2


def test_the_error_text_about_another_row_is_gone():
    from pathlib import Path

    src = (Path(__file__).resolve().parent.parent / "src" / "web" / "app.py").read_text(encoding="utf-8")
    assert "is already linked to" not in src


def test_assign_by_name_works_for_each_row_sharing_a_number():
    from types import SimpleNamespace
    from src.web import user_assign as ua

    amap = {n: SimpleNamespace(ad_account_id="act_" + ACT, profile_id="p", page_id="", folder_id="", multilogin_instance="A")
            for n in ("Doc351", "Doc351 - Old")}
    norm = lambda t: "act_" + "".join(ch for ch in t if ch.isdigit())
    res = ua.resolve_lines(["Doc351", "Doc351 - Old"], amap, normalise=norm)
    assert [r["state"] for r in res] == ["found", "found"]
    (by_number,) = ua.resolve_lines(["act_" + ACT], amap, normalise=norm)
    assert by_number["state"] == "ambiguous" and by_number["candidates"] == ["Doc351", "Doc351 - Old"]
