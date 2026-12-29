"""ACL-3279: the long-line note names the field the user sees, not the position among filled texts."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_acl1819_preflight import _ad, _harness, _with, pf  # noqa: E402
from test_acl3080_typed_texts_browser import _backend, _fill, _row, _type_mode  # noqa: E402
from test_builder_duplicate_buttons import _open_first, browser, page  # noqa: E402,F401

LONG_BODY, LONG_HEAD = "y" * 126, "x" * 41

# `bodies`/`headlines` hold the texts that go to Meta; `*_fields` hold one entry per field, blank ones included.
CASES = {
    "primary_3": (_with(ads=_ad(0, body="a", bodies=["a", LONG_BODY], body_fields=["a", "", LONG_BODY, "", ""])),
                  "primary_len", "Ad 1: primary text 3"),
    "headline_3": (_with(ads=_ad(0, headline="H", headlines=["H", LONG_HEAD],
                                 headline_fields=["H", "", LONG_HEAD, "", ""])),
                   "headline_len", "Ad 1: headline 3"),
    "only_field_2": (_with(ads=_ad(0, body=LONG_BODY, bodies=[LONG_BODY], body_fields=["", LONG_BODY, "", "", ""])),
                     "primary_len", "Ad 1: primary text 2"),
    "all_blank": (_with(ads=_ad(0, body="", bodies=[], body_fields=["", "", "", "", ""])), "primary_len", ""),
}


def test_python_and_page_name_the_field_position():
    js = _harness("--evaluate", {name: case[0] for name, case in CASES.items()})
    for name, (inp, rule, detail) in CASES.items():
        python = pf.evaluate_client(inp)
        assert js[name] == python, name
        assert next(v for v in python if v["rule"] == rule)["detail"] == detail, name


def _notes(p) -> dict:
    """The real page's Check plan input, read by both rule engines (the offline page carries no rule table)."""
    inp = p.evaluate("() => cbAuditInput(document.querySelector('.cbd-host .cb-slot:not([hidden])'))")
    python = pf.evaluate_client(inp)
    assert _harness("--evaluate", {"card": inp})["card"] == python
    by = {v["rule"]: v["detail"] for v in python}
    return {"primary": by["primary_len"], "headline": by["headline_len"], "ad": inp["ad_sets"][0]["ads"][0]}


def test_typed_fields_1_and_3_keep_their_numbers(page):
    _open_first(page, "ad")
    _backend(page, "api")
    row = _row(page)
    _type_mode(row)
    for kind, long_text in (("body", LONG_BODY), ("head", LONG_HEAD)):
        _fill(row, kind, 1, "short")
        _fill(row, kind, 2, "")
        _fill(row, kind, 3, long_text)

    got = _notes(page)

    assert got["primary"] == "Ad 1: primary text 3"
    assert got["headline"] == "Ad 1: headline 3"
    # The lists the other rules read stay as before: filled texts only.
    assert got["ad"]["bodies"] == ["short", LONG_BODY]
    assert got["ad"]["headlines"] == ["short", LONG_HEAD]


def test_library_fields_1_and_3_keep_their_numbers(page):
    _open_first(page, "ad")
    row = _row(page)
    page.evaluate("""([body, head]) => {
      window.cbAdLibraryEntry = name => name === 'Long' ? {body: body, headline: head} : {body: 'b', headline: 'h'};
    }""", [LONG_BODY, LONG_HEAD])
    row.evaluate("""r => {
      r.querySelector('input[name$="_copy"]').value = 'Short';
      r.querySelector('input[name$="_copy2"]').value = '';
      r.querySelector('input[name$="_copy3"]').value = 'Long';
    }""")

    got = _notes(page)

    assert got["primary"] == "Ad 1: primary text 3"
    assert got["headline"] == "Ad 1: headline 3"
    assert got["ad"]["bodies"] == ["b", LONG_BODY]
