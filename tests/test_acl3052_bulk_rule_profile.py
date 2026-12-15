"""ACL-3052: аккаунт из «Add accounts to my map» под книжным именем (`FacebookMKTOBFL…`) находит свой профиль
Multilogin `KLD_BFL_…` по правилу имён; старые такие строки без профиля получают его один раз при старте."""
from __future__ import annotations

import asyncio
import csv

from tests.test_acl3012_local_bulk_add import _check, buyer  # noqa: F401 — та же машина байера во временной папке
from tests.test_acl3031_bulk_add_ready import _add, _ready, _row, fakes  # noqa: F401
from src.web import bulk_ready


def test_bulk_added_workbook_name_links_the_rule_named_profile(fakes):  # noqa: F811
    fakes.catalog = [{"profile_id": "p-j33", "folder_id": "f-33", "instance": "B", "name": "KLD_BFL_J33"},
                     {"profile_id": "p-j330", "folder_id": "", "instance": "B", "name": "KLD_BFL_J330"}]
    _add("FacebookMKTOBFLJ33, SA")
    d = _ready("FacebookMKTOBFLJ33")
    assert d["profile"]["state"] == "ok" and d["profile"]["name"] == "KLD_BFL_J33"
    row = _row("FacebookMKTOBFLJ33")
    assert (row["profile_id"], row["folder_id"], row["multilogin_instance"]) == ("p-j33", "f-33", "B")
    assert fakes.searched == ["FacebookMKTOBFLJ33", "KLD_BFL_J33"]   # имя и его вариант под другим префиксом


def test_no_rule_profile_names_both_spellings_on_the_line(fakes):  # noqa: F811
    _add("FacebookMKTOBFLJ34, SA")
    d = _ready("FacebookMKTOBFLJ34")
    assert d["profile"]["state"] == "none"
    assert "FacebookMKTOBFLJ34" in d["profile"]["error"] and "KLD_BFL_J34" in d["profile"]["error"]


def test_a_name_outside_the_rules_still_needs_the_exact_profile_name(fakes):  # noqa: F811
    fakes.catalog = [{"profile_id": "p-x", "name": "KLD_BFL_J33"}, {"profile_id": "p-g", "name": "Gamma 99"}]
    _add("Gamma 9, PE")
    d = _ready("Gamma 9")
    assert d["profile"]["state"] == "none" and fakes.searched == ["Gamma 9"]


def test_workbook_name_of_an_account_already_in_the_map_is_found_not_added_twice(buyer):  # noqa: F811
    from src.web import app as app_mod

    with open(app_mod.get_ad_account_map_path(), "a", encoding="utf-8", newline="") as f:
        f.write("KLD_BFL_J33,,,B,f-33,p-j33\n")
    d = _add("FacebookMKTOBFLJ33, SA")
    r = d["results"][0]
    assert r["state"] == "found" and r["account_name"] == "KLD_BFL_J33" and d["added"] == []
    with open(app_mod.get_ad_account_map_path(), encoding="utf-8-sig", newline="") as f:
        names = [row["account_name"] for row in csv.DictReader(f)]
    assert "FacebookMKTOBFLJ33" not in names


def test_both_new_kld_spellings_in_one_bulk_add_are_sent_once(buyer, monkeypatch):  # noqa: F811
    from src.web import user_accounts

    requests = []
    first = "FacebookMKTOBFLJ33"
    text = f"{first}, SA\nkld_bfl_j33, SA\nKLD_BFM_J33, SA\nKLD_BFL_J330, SA"

    def add_to_hub(rows):
        requests.append(rows)
        return {"status": "ok", "results": {
            user_accounts._name_key(row["account_name"]): {"status": "added"} for row in rows
        }}

    monkeypatch.setattr(user_accounts, "add_to_hub", add_to_hub)
    preview = _check(text)
    assert [row["state"] for row in preview] == ["add", "duplicate", "add", "add"]
    assert preview[1]["duplicate_of"] == f"{first}, SA"
    result = _add(text)
    assert [row["state"] for row in result["results"]] == ["add", "duplicate", "add", "add"]
    assert result["added"] == [first, "KLD_BFM_J33", "KLD_BFL_J330"]
    assert [[row["account_name"] for row in batch] for batch in requests] == [result["added"]]


class _Heal:
    def __init__(self, catalog):
        self.catalog, self.searched, self.patched = catalog, [], {}

    def steps(self):
        def search(text):
            self.searched.append(text)
            return [p for p in self.catalog if text.casefold() in p["name"].casefold()], ""

        async def patch(name, fields):
            self.patched[name] = fields
            return True, ""

        def never(*_a):
            raise AssertionError("heal must not open profiles or read Meta")

        return bulk_ready.Steps(search=search, patch=patch, open_profile=never, read_default=never,
                                list_accounts=never)


def test_heal_links_only_rule_rows_without_a_profile_and_a_single_free_match():
    rows = [
        {"account_name": "FacebookMKTOBFLJ33", "profile_id": ""},          # → свой KLD_BFL_J33
        {"account_name": "FacebookMKTOBFLJ34", "profile_id": ""},          # два профиля J34 — не угадываем
        {"account_name": "FacebookMKTOBFLJ36", "profile_id": ""},          # его профиль уже у другой строки
        {"account_name": "KLD_BFL_J36", "profile_id": "p-j36"},
        {"account_name": "KLD_BFL_J35", "profile_id": "p-old"},            # профиль есть — не трогаем
        {"account_name": "Gamma 9", "profile_id": ""},                     # вне правил — не трогаем
    ]
    heal = _Heal([
        {"profile_id": "p-j33", "folder_id": "f", "instance": "B", "name": "KLD_BFL_J33"},
        {"profile_id": "p-j34a", "name": "KLD_BFL_J34"}, {"profile_id": "p-j34b", "name": "kld_bfl_j34"},
        {"profile_id": "p-j35", "name": "KLD_BFL_J35"}, {"profile_id": "p-j36", "name": "KLD_BFL_J36"},
        {"profile_id": "p-g9", "name": "Gamma 9"},
    ])
    linked = asyncio.run(bulk_ready.heal_rule_profiles(rows, heal.steps()))
    assert linked == {"FacebookMKTOBFLJ33": "p-j33"}
    assert heal.patched == {"FacebookMKTOBFLJ33": {"profile_id": "p-j33", "folder_id": "f",
                                                   "multilogin_instance": "B"}}
    assert sorted(heal.searched) == ["FacebookMKTOBFL", "KLD_BFL_"]     # один поиск на префикс, не на аккаунт


def test_heal_binds_nothing_when_the_catalog_search_did_not_finish():
    heal = _Heal([{"profile_id": "p-j33", "name": "KLD_BFL_J33"}])
    steps = heal.steps()
    real = steps.search
    steps.search = lambda text: (real(text)[0], "B: HTTP 500" if text == "KLD_BFL_" else "")
    rows = [{"account_name": "FacebookMKTOBFLJ33", "profile_id": ""}]
    assert asyncio.run(bulk_ready.heal_rule_profiles(rows, steps)) == {}
    assert heal.patched == {}


def test_bulk_add_does_not_bind_alone_when_the_catalog_search_did_not_finish(fakes, monkeypatch):  # noqa: F811
    fakes.catalog = [{"profile_id": "p-j33", "folder_id": "", "instance": "A", "name": "KLD_BFL_J33"}]
    steps = fakes.steps()
    real = steps.search
    steps.search = lambda text: (real(text)[0], "B: HTTP 500")
    from src.web import app as app_mod

    monkeypatch.setattr(app_mod, "_bulk_ready_steps", lambda: steps)
    _add("FacebookMKTOBFLJ33, SA")
    d = _ready("FacebookMKTOBFLJ33")
    assert d["profile"]["state"] == "several" and "HTTP 500" in d["profile"]["error"]
    assert _row("FacebookMKTOBFLJ33")["profile_id"] == ""
    d = _ready("FacebookMKTOBFLJ33", {"profile_id": "p-j33"})           # выбор человека привязывает
    assert d["profile"]["state"] == "ok" and _row("FacebookMKTOBFLJ33")["profile_id"] == "p-j33"


def test_heal_does_nothing_without_rule_rows_missing_a_profile():
    heal = _Heal([])
    rows = [{"account_name": "Gamma 9", "profile_id": ""}, {"account_name": "KLD_BFL_J35", "profile_id": "p"}]
    assert asyncio.run(bulk_ready.heal_rule_profiles(rows, heal.steps())) == {}
    assert heal.searched == []


def test_startup_heal_writes_the_profile_into_this_machines_map(buyer, monkeypatch):  # noqa: F811
    from src.web import app as app_mod

    with open(app_mod.get_ad_account_map_path(), "a", encoding="utf-8", newline="") as f:
        f.write("FacebookMKTOBFLJ33,,,,,\n")
    heal = _Heal([{"profile_id": "p-j33", "folder_id": "f-33", "instance": "B", "name": "KLD_BFL_J33"}])
    steps = heal.steps()
    steps.patch = app_mod._bulk_ready_patch
    monkeypatch.setattr(app_mod, "_bulk_ready_steps", lambda: steps)
    asyncio.run(app_mod._heal_rule_profiles_once())
    with open(app_mod.get_ad_account_map_path(), encoding="utf-8-sig", newline="") as f:
        rows = {r["account_name"]: r for r in csv.DictReader(f)}
    assert (rows["FacebookMKTOBFLJ33"]["profile_id"], rows["FacebookMKTOBFLJ33"]["multilogin_instance"]) == \
        ("p-j33", "B")
    assert rows["Alpha 1"]["profile_id"] == "p-1"                    # чужая строка прежняя
