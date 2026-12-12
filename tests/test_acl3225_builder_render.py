"""ACL-3225 (T5): each builder country block renders the link of its own country.

Renders report.html the way the app does; made-up account and example links.
"""
from __future__ import annotations

import copy
import re
from unittest.mock import MagicMock

from src.web.app import _enrich_country_overview, mlx_instance_labels, templates
from tests.test_web_build_upload import _minimal_report

LEGACY, LA, LB = "https://legacy.example/l", "https://mx.example/l", "https://de.example/l"


def _render(pf: dict, countries=("Mexico", "Germany")) -> str:
    base = _minimal_report()
    report = {**base, "countries": []}
    for name in countries:
        c = copy.deepcopy(base["countries"][0])
        c["country"] = name
        c["open_recs"] = {"Acct One": c["open_recs"]["MX-acc-1"]}
        report["countries"].append(c)
    _enrich_country_overview(report)
    return templates.env.get_template("report.html").render(
        mlx_labels=mlx_instance_labels(), request=MagicMock(), report=report, warnings=[], built_at="2026-12-12",
        upload_errors={}, account_preflight={"Acct One": pf}, account_preflight_json={"Acct One": pf},
        ref_options={}, ref_options_json={}, account_alias_map_json={}, draft_status={})


def _blocks(html: str) -> list[dict]:
    out = []
    for form in re.finditer(r'<form class="open-account-form".*?</form>', html, re.S):
        text = form.group(0)
        key = re.search(r'data-country-key="([^"]*)"', text).group(1)
        value = re.search(r'name="tracking_link"[^>]*?value="([^"]*)"', text, re.S)
        badge = re.search(r'class="[^"]*cb-link-status-badge"[^>]*>([^<]*)<', text)
        landings = re.search(r'data-landings-country-key="([^"]*)"', text)
        out.append({"key": key, "value": value.group(1) if value else None,
                    "badge": badge.group(1).strip() if badge else "", "landings": landings.group(1) if landings else None,
                    "needs_setup": "needs setup" in text})
    return out


PF = {"link": LEGACY, "link_status": "tracking", "account_link_status": "tracking",
      "missing_map_fields": [], "has_map_entry": True}


def test_builder_blocks_render_their_own_country_link():
    pf = {**PF, "links": {"MX": LA, "DE": LB}, "links_status": {"MX": "tracking", "DE": "tracking"}}
    blocks = _blocks(_render(pf))
    assert [(b["key"], b["value"], b["landings"]) for b in blocks] == [("MX", LA, "MX"), ("DE", LB, "DE")]
    assert all(b["badge"] == "✓ Saved tracking link" and not b["needs_setup"] for b in blocks)


def test_builder_without_country_links_renders_legacy_link_everywhere():
    blocks = _blocks(_render(dict(PF)))
    assert [(b["key"], b["value"]) for b in blocks] == [("MX", LEGACY), ("DE", LEGACY)]
    assert all(b["badge"] == "✓ Saved tracking link" for b in blocks)


def test_third_country_shows_shared_badge():
    pf = {**PF, "links": {"MX": LA}, "links_status": {"MX": "tracking"}}
    mx, fr = _blocks(_render(pf, ("Mexico", "France")))
    assert (mx["value"], mx["badge"]) == (LA, "✓ Saved tracking link")
    assert fr["value"] == LEGACY and fr["badge"].startswith("⚠ Account link (shared by countries")
    assert not fr["needs_setup"]


def test_country_link_only_account_needs_setup_in_other_countries():
    pf = {"link": "", "link_status": "tracking", "account_link_status": "empty", "missing_map_fields": [],
          "links": {"DE": LB}, "links_status": {"DE": "tracking"}}
    mx, de = _blocks(_render(pf))
    assert (de["value"], de["needs_setup"]) == (LB, False)
    assert mx["value"] == "" and mx["badge"] == "Missing" and mx["needs_setup"]


def test_cleared_country_link_is_missing_not_the_account_link():
    pf = {**PF, "links": {"MX": ""}, "links_status": {"MX": "empty"}}
    mx, de = _blocks(_render(pf))
    assert mx["value"] == "" and mx["badge"] == "Missing"
    assert de["value"] == LEGACY


def test_missing_preflight_does_not_break_the_page():
    blocks = _blocks(_render({}))
    assert [b["key"] for b in blocks] == ["MX", "DE"] and all(b["value"] == "" for b in blocks)


def test_unreadable_country_links_are_said_on_every_block():
    """Review S1: with the tracking_links cell unreadable every block uses the account link; it says so
    instead of a plain "✓ Saved tracking link"."""
    html = _render({**PF, "links": {}, "links_status": {}, "links_unreadable": True})
    forms = re.findall(r'<form class="open-account-form".*?</form>', html, re.S)
    assert len(forms) == 2
    assert all("data-links-unreadable" in f and "cannot be read" in f for f in forms)
    assert [(b["key"], b["value"]) for b in _blocks(html)] == [("MX", LEGACY), ("DE", LEGACY)]


def test_readable_country_links_show_no_unreadable_warning():
    assert "data-links-unreadable" not in _render({**PF, "links": {"MX": LA}, "links_status": {"MX": "tracking"},
                                                   "links_unreadable": False})
