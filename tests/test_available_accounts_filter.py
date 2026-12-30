"""ACL-1319: Available accounts shows only accounts worth placing.

Решение владельца 26.09: строка отчёта с нулевым спендом не делает аккаунт
«известным». Список показывает активных (спенд за последние 30 дней книги) и
только что подключённых на этой машине; остальные — за «Show inactive»;
убранные (ACL-3601) сюда не приходят вовсе.
"""
from __future__ import annotations

import csv

import pandas as pd
import pytest

from src.web import account_links as links
from src.web import available_accounts as avail
from src.web.app import _build_account_map_view


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(links, "get_local_config_dir", lambda: str(tmp_path))
    map_path = str(tmp_path / "ad_account_map.csv")
    monkeypatch.setattr(links, "get_ad_account_map_path", lambda: map_path)
    monkeypatch.setattr("src.web.app.get_ad_account_map_path", lambda: map_path)
    monkeypatch.setattr("src.web.user_accounts.load_key", lambda: "")
    monkeypatch.setattr("src.web.user_accounts.me", lambda: "buyer@adopy.test")   # a removal belongs to a person
    yield


def _workbook(rows: list[tuple[str, str, float]]) -> pd.DataFrame:
    """(alias, date, spend) → книга с теми колонками, что читает фильтр."""
    return pd.DataFrame(
        [{"Account Alias": a, "Date": d, "$ Spend": s, "CM": "Kai Kilo",
          "Country Final": "Mexico"} for a, d, s in rows]
    )


def _map(tmp_path, names: list[str]) -> None:
    with open(tmp_path / "ad_account_map.csv", "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["account_name", "ad_account_id", "profile_id"])
        w.writeheader()
        for n in names:
            w.writerow({"account_name": n, "ad_account_id": "act_1", "profile_id": "p-" + n})


def _report(labels: list[str]) -> dict:
    return {"countries": [{
        "country": "Mexico",
        "account_rows": [{"account_label": l, "account_excel": {}} for l in labels],
    }]}


# ── окно активности ─────────────────────────────────────────────────────

def test_zero_spend_rows_do_not_make_an_account_active():
    df = _workbook([
        ("FacebookZero", "2026-09-20", 0.0),
        ("FacebookZero", "2026-09-21", 0.0),
        ("FacebookLive", "2026-09-21", 12.5),
    ])
    act = avail.workbook_activity(df)
    assert act.recent == {"facebooklive": 12.5}
    assert "facebookzero" not in act.ever


def test_the_window_is_thirty_days_back_from_the_workbooks_last_date():
    """Меряется от последнего дня книги, а не от сегодня: отставшая книга не
    должна гасить работающие аккаунты."""
    df = _workbook([
        ("FacebookEdge", "2026-08-25", 5.0),   # last-29 → в окне
        ("FacebookOld", "2026-08-24", 5.0),    # last-30 → уже нет
        ("FacebookLast", "2026-09-23", 1.0),
    ])
    act = avail.workbook_activity(df)
    assert (act.window_from, act.window_to) == ("2026-08-25", "2026-09-23")
    assert set(act.recent) == {"facebookedge", "facebooklast"}
    assert "facebookold" in act.ever


def test_no_workbook_means_no_filter():
    assert avail.workbook_activity(None) is None
    assert avail.workbook_activity(pd.DataFrame({"Account Alias": ["X"]})) is None
    out = avail.split_available(["A", "B"], connected=[], placed=[], activity=None)
    assert [r["account"] for r in out["shown"]] == ["A", "B"]


# ── раскладка ───────────────────────────────────────────────────────────

def _act():
    return avail.workbook_activity(_workbook([
        ("FacebookDQ500", "2026-09-20", 47.8),      # активный
        ("FacebookUL216", "2026-09-20", 0.0),       # в книге, спенда нет
        ("FacebookElf87", "2026-07-01", 30.0),      # тратил, но давно
        ("FacebookElf87", "2026-09-23", 0.0),
        ("FacebookMKTOBFLX84", "2026-09-22", 9.0),  # книжное имя KLD_BFL_X84
    ]))


def test_sheet_labels_are_matched_by_their_first_token():
    out = avail.split_available(
        ["FacebookDQ500 EC Ait", "FacebookUL216 CL", "FacebookElf87 MX"],
        connected=[], placed=[], activity=_act(),
    )
    assert [(r["account"], r["status"]) for r in out["shown"]] == [("FacebookDQ500 EC Ait", "active")]
    assert [r["account"] for r in out["inactive"]] == ["FacebookUL216 CL", "FacebookElf87 MX"]


def test_a_just_connected_account_is_shown_until_it_has_ever_spent():
    """Подключённый на машине и ни разу не тративший — «новый», его надо
    видеть, чтобы разместить. Тративший когда-то, но не в окне, — неактивен."""
    out = avail.split_available(
        ["KLD_BFL_NEW1", "FacebookElf87", "KLD_BFL_X84"],
        connected=["KLD_BFL_NEW1", "FacebookElf87", "KLD_BFL_X84"],
        placed=[], activity=_act(),
    )
    status = {r["account"]: r["status"] for r in out["shown"] + out["inactive"]}
    assert status == {"KLD_BFL_NEW1": "new", "FacebookElf87": "inactive", "KLD_BFL_X84": "active"}


def test_tail_guessing_is_only_for_connected_accounts():
    """Подпись из отчёта книжная — угадать ей чужой спенд по хвосту нельзя."""
    out = avail.split_available(["FacebookZZZX84"], connected=[], placed=[], activity=_act())
    assert out["shown"] == [] and [r["account"] for r in out["inactive"]] == ["FacebookZZZX84"]


def test_the_same_account_placed_under_another_label_is_placed():
    out = avail.split_available(
        ["FacebookDQ500 EC"], connected=[], placed=["FacebookDQ500 - Juzy"],
        activity=_act(),
    )
    assert out == {"shown": [], "inactive": []}


def test_accounts_that_share_only_the_first_word_are_two_accounts():
    """ACL-3526: «KLD B88» в стране не прячет «KLD B91»."""
    out = avail.split_available(["KLD B88 CO", "KLD B91"], connected=[], placed=["KLD B88"], activity=None)
    assert [r["account"] for r in out["shown"]] == ["KLD B91"]


# ── вид карты целиком ───────────────────────────────────────────────────

def test_the_view_narrows_only_the_available_list(tmp_path):
    _map(tmp_path, ["KLD_BFL_NEW1", "FacebookPlaced", "FacebookDQ500", "FacebookUL216"])
    links.link("FacebookPlaced", "country", "Mexico")
    df = _workbook([
        ("FacebookDQ500", "2026-09-20", 47.8),
        ("FacebookUL216", "2026-07-01", 30.0),
        ("FacebookPlaced", "2026-09-20", 0.0),
    ])
    report = _report(["FacebookSheet MX", "FacebookPlaced"])
    view = _build_account_map_view(report, df, span="all")

    assert [r["account"] for r in view["available"]] == ["FacebookDQ500", "KLD_BFL_NEW1"]
    assert [r["account"] for r in view["available_inactive"]] == ["FacebookUL216"]
    # Выпадающий список привязки и карточка страны — как были.
    assert set(view["all_accounts"]) == {
        "FacebookDQ500", "FacebookUL216", "FacebookPlaced", "FacebookSheet MX", "KLD_BFL_NEW1"}
    mexico = [c for c in view["countries"] if c["country"] == "Mexico"][0]
    assert [r["account"] for r in mexico["rows"]] == ["FacebookPlaced"]
    assert view["activity_window"] == {"from": "2026-08-22", "to": "2026-09-20", "days": 30}

    from src.web import user_accounts

    user_accounts.remove_accounts(["KLD_BFL_NEW1"])
    view = _build_account_map_view(report, df, span="all")
    assert [r["account"] for r in view["available"]] == ["FacebookDQ500"]
    assert "available_hidden" not in view
