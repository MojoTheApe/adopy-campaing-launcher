"""ACL-3512: the Home Total and "You vs Others" agree when an FTD arrives in a country without spend."""
from __future__ import annotations

import pandas as pd
import pytest

from src.analysis_agent.country_workbench import build_cube, home_you_vs_others, you_vs_others
from src.analysis_agent.morning_report import _my_cm_totals, build_cm_comparison
from src.web import account_links as links
from src.web.app import _build_account_map_view, templates

ME = "Test Buyer"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(links, "get_local_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(links, "get_ad_account_map_path", lambda: str(tmp_path / "nope.csv"))
    monkeypatch.setattr("src.web.app.get_ad_account_map_path", lambda: str(tmp_path / "nope.csv"))


def _report(rows: list[tuple]) -> dict:
    df = pd.DataFrame([{
        "Country Final": country, "CM": cm, "Offer": "Asset", "Account Alias": "Acc", "Adset Name": "S",
        "Device": "All", "Age": "35", "Interest": "Day", "Ad Title": "Image1", "Variant": "LP",
        "$ Spend": spend, "# Leads": leads, "# FTDs": ftds, "$ Net": 0.0,
    } for country, cm, spend, leads, ftds in rows])
    countries = []
    for name in df["Country Final"].unique():
        totals = _my_cm_totals(build_cm_comparison(df, name, ME))
        countries.append({
            "country": name, "my_totals": totals, "my_spend": totals["spend"], "account_rows": [],
            "workbench": {"slices": {"": {"compare": you_vs_others(build_cube(df, name), ME)}}},
        })
    return {"countries": countries, "my_cm": ME}


ROWS = [("Kuwait", ME, 100.0, 10, 2), ("Kuwait", "Other", 50.0, 5, 1),
        ("Chile", ME, 0.0, 0, 1),                      # a late FTD, the ads are already off
        ("Peru", ME, 0.0, 3, 0),                       # leads only
        ("Spain", "Other", 70.0, 7, 1), ("Italy", ME, 0.0, 0, 0)]


def test_total_and_tiles_agree():
    report = _report(ROWS)
    total = _build_account_map_view(report)["totals"]
    you = home_you_vs_others(report["countries"], ME)["you"]
    assert (total["spend"], total["leads"], total["deposits"]) == (100.0, 13, 3)
    assert (you["spend"], you["leads"], you["ftds"]) == (100.0, 13, 3)


def test_only_countries_with_own_results_are_added():
    view = _build_account_map_view(_report(ROWS))
    shown = {c["country"]: c.get("no_spend") for c in view["countries"]}
    assert shown == {"Kuwait": False, "Chile": True, "Peru": True}


@pytest.mark.parametrize("name", ["_home_accounts.html", "_account_map.html"])
def test_the_note_does_not_speak_of_money(name):
    source = templates.env.loader.get_source(templates.env, name)[0]
    note = source.index("has leads or FTDs for this period but no spend")
    assert source.rindex("mc.no_spend", 0, note) > 0
    assert note < source.index("has source money for this period")
