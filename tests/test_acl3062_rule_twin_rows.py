"""ACL-3062: аккаунт под правилом имён (`FacebookMKTOBFL…` = `KLD_BFL_…`) — одна строка карты, а не две с одним
кабинетом. Близнецы сводятся без потери профиля, лендингов, связей, заметок и черновиков; ничего не открывается."""
from __future__ import annotations

import asyncio
import csv
import json
from pathlib import Path

import pytest

from tests.test_acl3012_local_bulk_add import buyer  # noqa: F401 — машина байера во временной папке
from tests.test_acl3031_bulk_add_ready import A1, A2, _ready, fakes  # noqa: F401
from src.web import bulk_ready, rule_twins

HEAD = "account_name,ad_account_id,page_id,multilogin_instance,folder_id,profile_id\n"


@pytest.fixture
def machine(buyer, monkeypatch, tmp_path):  # noqa: F811
    """Карта и машинная папка во временном каталоге (и через ACL_CONFIG_DIR — для модулей, читающих его сами)."""
    from src.web import app as app_mod

    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path / "local"))
    return Path(app_mod.get_ad_account_map_path())


def _write(path: Path, *lines: str) -> None:
    path.write_text(HEAD + "".join(line + "\n" for line in lines), encoding="utf-8")


def _rows(path: Path) -> dict:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return {r["account_name"]: r for r in csv.DictReader(f)}


def test_twins_with_one_ad_account_become_one_row_keeping_profile_page_placements_landings_note(machine):
    from src.web import account_landings, account_links, account_notes

    _write(machine, f"Alpha 1,{A2},,A,f-1,p-1",
           f"KLD_BFL_021,{A1},,B,f-k,p-k",
           f"FacebookMKTOBFL021,{A1},55,A,f-w,p-w")
    account_links.link("FacebookMKTOBFL021", "country", "Peru")
    account_links.link("FacebookMKTOBFL021", "asset", "Shoes")
    account_landings.add_landing("FacebookMKTOBFL021", {"id": 7})
    account_notes.set_note("FacebookMKTOBFL021", "warm-up week")

    assert rule_twins.collapse(machine) == [("KLD_BFL_021", "FacebookMKTOBFL021")]

    rows = _rows(machine)
    assert set(rows) == {"Alpha 1", "KLD_BFL_021"}
    kept = rows["KLD_BFL_021"]
    assert (kept["ad_account_id"], kept["profile_id"], kept["folder_id"], kept["multilogin_instance"]) == \
        (A1, "p-k", "f-k", "B")                                           # своя связка профиля остаётся
    assert kept["page_id"] == "55"                                        # пустое поле взято у второй строки
    assert rows["Alpha 1"]["profile_id"] == "p-1"                          # чужая строка прежняя
    assert account_links.values_for("KLD_BFL_021", "country") == ["Peru"]
    assert account_links.values_for("KLD_BFL_021", "asset") == ["Shoes"]
    assert account_links.values_for("FacebookMKTOBFL021", "country") == []
    assert [x["id"] for x in account_landings.get_landings("KLD_BFL_021")] == [7]
    assert account_landings.get_landings("FacebookMKTOBFL021") == []
    assert account_notes.get("KLD_BFL_021") == "warm-up week"
    assert rule_twins.collapse(machine) == []                             # второй раз делать нечего


def test_the_name_builder_drafts_use_is_the_one_that_stays(machine, tmp_path):
    _write(machine, f"KLD_BFL_022,{A1},,B,f-k,p-k", f"FacebookMKTOBFL022,{A1},,A,f-w,p-w")
    (tmp_path / "local" / "builder_drafts.json").write_text(
        json.dumps({"keep": {"data": {"cards": [{"account": "FacebookMKTOBFL022"}]}}}), encoding="utf-8")
    assert rule_twins.collapse(machine) == [("FacebookMKTOBFL022", "KLD_BFL_022")]
    assert _rows(machine)["FacebookMKTOBFL022"]["profile_id"] == "p-w"


def test_pairs_that_cannot_join_without_losing_something_stay_as_they_are(machine, tmp_path):
    from src.web import account_landings

    _write(machine,
           f"KLD_BFL_031,{A1},,B,f,p-a", f"FacebookMKTOBFL031,{A2},,B,f,p-b",      # разные кабинеты
           "KLD_BFL_032,,,B,f,p-c", "FacebookMKTOBFL032,,,B,f,p-d",                # разные профили, кабинета нет
           f"KLD_BFL_033,{A1},,B,f,p-e", "FacebookMKTOBFL033,,,,,",                # лендинги у обоих имён
           "KLD_BFL_034,,,,,", "FacebookMKTOBFL034,,,,,")                          # черновики у обоих имён
    account_landings.add_landing("KLD_BFL_033", {"id": 8})
    account_landings.add_landing("FacebookMKTOBFL033", {"id": 9})
    (tmp_path / "local" / "builder_drafts.json").write_text(
        json.dumps({"keep": {"cards": ["KLD_BFL_034", "FacebookMKTOBFL034"]}}), encoding="utf-8")
    before = machine.read_text(encoding="utf-8")
    assert rule_twins.collapse(machine) == []
    assert machine.read_text(encoding="utf-8") == before


def test_names_outside_the_rules_are_never_joined(machine):
    _write(machine, f"Gamma 9,{A1},,A,f,p-g", f"gamma 9 PE,{A1},,A,f,p-g", f"KLD_BFL_041,{A1},,A,f,p-g")
    assert rule_twins.twins(_rows(machine).values()) == []
    assert rule_twins.collapse(machine) == []
    assert len(_rows(machine)) == 3


def _with_twin(fakes, monkeypatch):  # noqa: F811
    """Подделки ACL-3031 плюс настоящее сведение близнецов, как в _bulk_ready_steps."""
    from src.web import app as app_mod

    def steps():
        s = fakes.steps()
        s.twin = app_mod._bulk_ready_twin
        return s

    monkeypatch.setattr(app_mod, "_bulk_ready_steps", steps)


def test_production_steps_join_twins():
    from src.web import app as app_mod

    assert app_mod._bulk_ready_steps().twin is app_mod._bulk_ready_twin


def test_bulk_ready_of_a_workbook_name_joins_the_existing_row_without_opening_anything(machine, fakes,  # noqa: F811
                                                                                      monkeypatch):
    _with_twin(fakes, monkeypatch)
    _write(machine, f"KLD_BFL_J33,{A1},,B,f-33,p-33", "FacebookMKTOBFLJ33,,,,,")
    d = _ready("FacebookMKTOBFLJ33")
    assert d["ok"] and d["same_as"] == "KLD_BFL_J33"
    assert d["readiness"]["ready"] and d["readiness"]["act"] == A1
    assert set(_rows(machine)) == {"KLD_BFL_J33"}
    assert fakes.opens == [] and fakes.searched == [] and fakes.lists == []


def test_bulk_ready_of_a_name_without_a_twin_is_unchanged(machine, fakes, monkeypatch):  # noqa: F811
    _with_twin(fakes, monkeypatch)
    _write(machine, "FacebookMKTOBFLJ35,,,,,")
    fakes.catalog = [{"profile_id": "p-35", "folder_id": "f-35", "instance": "B", "name": "KLD_BFL_J35"}]
    d = _ready("FacebookMKTOBFLJ35")
    assert "same_as" not in d and d["profile"]["state"] == "ok"
    assert _rows(machine)["FacebookMKTOBFLJ35"]["profile_id"] == "p-35"


def test_heal_gives_no_profile_to_a_row_whose_twin_is_in_the_map():
    searched: list[str] = []

    def search(text):
        searched.append(text)
        return [{"profile_id": "p-36", "name": "KLD_BFL_J36"}], ""

    async def patch(name, fields):
        raise AssertionError("a twin row must not get a profile")

    def never(*_a):
        raise AssertionError("heal must not open profiles or read Meta")

    steps = bulk_ready.Steps(search=search, patch=patch, open_profile=never, read_default=never, list_accounts=never)
    rows = [{"account_name": "FacebookMKTOBFLJ36", "profile_id": ""}, {"account_name": "KLD_BFL_J36", "profile_id": ""}]
    assert asyncio.run(bulk_ready.heal_rule_profiles(rows, steps)) == {}
    assert searched == []


def test_startup_joins_twins_before_the_profile_heal(machine, monkeypatch):
    from src.web import app as app_mod

    _write(machine, f"KLD_BFL_J37,{A1},,B,f-37,p-37", f"FacebookMKTOBFLJ37,{A1},,B,f-37,p-37")

    def never(*_a):
        raise AssertionError("startup must not open profiles or read Meta")

    steps = bulk_ready.Steps(search=lambda t: ([], ""), patch=app_mod._bulk_ready_patch, open_profile=never,
                             read_default=never, list_accounts=never)
    monkeypatch.setattr(app_mod, "_bulk_ready_steps", lambda: steps)
    asyncio.run(app_mod._heal_rule_profiles_once())
    assert set(_rows(machine)) == {"KLD_BFL_J37"}


def test_hiding_one_name_does_not_hide_its_twin(machine):
    from src.web import hidden_accounts

    hidden_accounts.set_hidden("FacebookMKTOBFL021", True)
    assert hidden_accounts.is_hidden("FacebookMKTOBFL021")
    assert not hidden_accounts.is_hidden("KLD_BFL_021")
