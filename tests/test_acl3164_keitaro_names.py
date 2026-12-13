"""ACL-3164 (T1): the Keitaro manager table holds no names; names come only from the machine BI manager map.

Generic names only (``tests/conftest.py`` ``GENERIC_CM_NAMES``); the map is written into the per-test
config folder. Without a map every reader degrades to codes, never to an exception.
"""
from __future__ import annotations

import pytest

from src.keitaro import client as keitaro
from tests.conftest import GENERIC_CM_NAMES, write_cm_map

CODES = ("1005", "1107", "1108", "1109", "1003", "4006", "1101", "2101", "2102", "1104")


def test_the_table_has_no_names():
    assert set(keitaro.MANAGERS) == set(CODES)
    assert all("name" not in row for row in keitaro.MANAGERS.values())


def test_names_come_from_the_map(generic_cm_map):
    rows = keitaro.managers()
    assert [r["id"] for r in rows] == sorted(CODES, key=lambda c: (GENERIC_CM_NAMES[c].casefold(), c))
    assert all(r["name"] == GENERIC_CM_NAMES[r["id"]] for r in rows)
    assert keitaro.manager("1005")["name"] == "Alex Alpha"
    assert keitaro.manager_name("1107") == "Blake Bravo"


def test_without_a_map_every_code_still_works():
    rows = keitaro.managers()
    assert [r["id"] for r in rows] == sorted(CODES)
    assert all(r["name"] == "" and r["team"] for r in rows)
    assert keitaro.manager("1005")["name"] == "" and keitaro.manager("1005")["initials"]
    assert keitaro.code_for("1005") == "1005"
    assert keitaro.code_for("Alex Alpha") == "" and keitaro.code_for("alex.alpha") == ""


@pytest.mark.parametrize("cell", ['{"_example": true, "codes": {"1005": "Alex Alpha"}}', "{not json", "[]"])
def test_a_broken_or_example_map_is_no_map(cell):
    from pathlib import Path

    from config import paths

    target = Path(paths.get_bi_cm_map_path())
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(cell, encoding="utf-8")
    assert [r["name"] for r in keitaro.managers()] == [""] * len(CODES)
    assert keitaro.manager("1005")["name"] == "" and keitaro.code_for("Alex Alpha") == ""


def test_a_map_loader_that_raises_never_breaks_the_readers(monkeypatch, generic_cm_map):
    from src.analysis_agent import cm_map

    def boom(*a, **k):
        raise RuntimeError("map exploded")

    monkeypatch.setattr(cm_map, "load_cm_map", boom)
    assert keitaro.manager_name("1005") == ""
    assert len(keitaro.managers()) == len(CODES)
    assert keitaro.manager("1005")["id"] == "1005" and keitaro.code_for("Alex Alpha") == ""


def test_managers_reads_the_map_once_per_call(monkeypatch, generic_cm_map):
    from src.analysis_agent import cm_map

    calls = []
    real = cm_map.load_cm_map
    monkeypatch.setattr(cm_map, "load_cm_map", lambda *a, **k: calls.append(1) or real(*a, **k))
    keitaro.managers()
    assert len(calls) == 1


def test_names_and_backend_ids_resolve_to_codes_with_the_map(generic_cm_map):
    assert keitaro.code_for("Alex Alpha") == "1005"
    assert keitaro.code_for("  alex   ALPHA ") == "1005"
    assert keitaro.code_for("alex.alpha") == "1005"
    assert keitaro.code_for("Nobody Here") == ""


def test_a_mapped_code_without_keitaro_setup_is_still_refused(generic_cm_map):
    assert GENERIC_CM_NAMES["1106"] == "Kai Kilo"
    with pytest.raises(keitaro.ValidationError, match="no Keitaro setup"):
        keitaro.manager("Kai Kilo")
    with pytest.raises(keitaro.ValidationError, match="no Keitaro setup"):
        keitaro.manager("1106")


@pytest.mark.parametrize("code, expected", [
    ("1005", "Facebook_DD_LATAM - Global - FacebookAcct - All Brands - ES - Brand - CO - All"),
    ("1003", "Facebook_GZ_LATAM - Global - FacebookAcct - All Brands - ES - Brand - CO - All"),
    ("1101", "Facebook_DR_LATAM - Global - FacebookAcct - All Brands - ES - Brand - CO - All"),
    ("2101", "Facebook_JO_GCC - Global - FacebookAcct - All Brands - ES - Brand - CO - All"),
])
def test_offer_name_is_the_same_with_and_without_the_map(code, expected):
    region = "GCC" if code == "2101" else "LATAM"
    without = keitaro.offer_name(code, region, "Acct", "ES", "Brand", "CO")
    write_cm_map(GENERIC_CM_NAMES)
    assert keitaro.offer_name(code, region, "Acct", "ES", "Brand", "CO") == without == expected


def test_a_name_without_a_map_says_the_map_is_missing():
    """review F2: without a map a name cannot be matched; the message says so instead of "no Keitaro setup"."""
    with pytest.raises(keitaro.ValidationError, match="without the BI manager map"):
        keitaro.manager("Alex Alpha")
    assert keitaro.manager("1005")["id"] == "1005"  # a code still works
    with pytest.raises(keitaro.ValidationError, match="no Keitaro setup"):
        keitaro.manager("")


def test_with_a_map_an_unknown_name_has_no_keitaro_setup(generic_cm_map):
    with pytest.raises(keitaro.ValidationError, match="no Keitaro setup"):
        keitaro.manager("Nobody Here")


def test_codes_without_a_name_come_after_named_ones():
    write_cm_map({"1107": "Blake Bravo", "1005": "Alex Alpha"})
    rows = keitaro.managers()
    assert [r["id"] for r in rows][:2] == ["1005", "1107"]
    rest = [r["id"] for r in rows][2:]
    assert rest == sorted(rest) and all(r["name"] == "" for r in rows[2:])


def test_map_names_are_matched_with_spaces_normalised():
    write_cm_map({"1005": "Alex  Alpha "})
    assert keitaro.code_for("Alex Alpha") == "1005"
    assert keitaro.code_for("alex.alpha") == "1005"
    assert keitaro.manager_name(" 1005 ").split() == ["Alex", "Alpha"]
    assert keitaro.manager_name(None) == ""
