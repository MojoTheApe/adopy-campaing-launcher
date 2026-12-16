"""ACL-3123: the "Meta may cut the text" notes (125 for primary texts, 40 for headlines) look at every
text line of an ad and name the line. They stay grey notes (warning), never a Publish block.

Also: a description over 255 characters on line 3 is a plan problem on the server.
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from src.fb_api import creator as cr  # noqa: E402
from src.fb_api import preflight_rules as pf  # noqa: E402
from tests.test_acl1819_preflight import _harness, _ok_input  # noqa: E402
from tests.test_acl3080_typed_texts import _draft, _make_typed  # noqa: E402

TPL = ROOT / "src" / "web" / "templates" / "report.html"


def _ads(*over):
    ads = copy.deepcopy(_ok_input()["ads"])
    for i, o in enumerate(over):
        ads[i].update(o)
    return {**_ok_input(), "ads": ads}


def _verdict(inp, rule):
    return next(v for v in pf.evaluate_client(inp) if v["rule"] == rule)


def test_detail_names_the_line_numbers():
    v = _verdict(_ads({"bodies": ["a", "b", "y" * 126]}), "primary_len")
    assert (v["status"], v["detail"], v["ads"]) == ("warning", "Ad 1: primary text 3", [1])
    inp = _ads({"bodies": ["a", "y" * 126, "c", "y" * 200]}, {"body": "y" * 130})
    v = _verdict(inp, "primary_len")
    assert (v["detail"], v["ads"]) == ("Ad 1: primary text 2, 4; Ad 2", [1, 2])
    v = _verdict(_ads({"bodies": ["y" * 126, "b", "y" * 126]}, {"body": "y" * 126}), "primary_len")
    assert (v["detail"], v["ads"]) == ("Ad 1: primary text 1, 3; Ad 2", [1, 2])
    v = _verdict(_ads({"headlines": ["H", "x" * 41, "x" * 50]}), "headline_len")
    assert (v["detail"], v["ads"]) == ("Ad 1: headline 2, 3", [1])


def test_old_single_line_detail_is_unchanged():
    """An input without lists (old callers, tests) and line 1 alone keep the old "Ad N" detail."""
    v = _verdict(_ads({}, {"body": "y" * 126}), "primary_len")
    assert (v["status"], v["detail"], v["ads"]) == ("warning", "Ad 2", [2])
    v = _verdict(_ads({"body": "y" * 126}, {"body": "y" * 126}), "primary_len")
    assert (v["detail"], v["ads"]) == ("Ad 1, 2", [1, 2])
    v = _verdict(_ads({"headline": "x" * 41}), "headline_len")
    assert (v["detail"], v["ads"]) == ("Ad 1", [1])


def test_notes_never_block():
    inp = _ads({"bodies": ["y" * 500] * 5, "headlines": ["x" * 255] * 5})
    for rid in ("primary_len", "headline_len"):
        assert pf.RULE_BY_ID[rid]["severity"] == pf.WARNING
        assert _verdict(inp, rid)["status"] == "warning"
    js = _harness("--evaluate", {"long": inp})["long"]
    assert {v["rule"]: v["status"] for v in js if v["rule"] in ("primary_len", "headline_len")} == {
        "primary_len": "warning", "headline_len": "warning"}
    src = TPL.read_text(encoding="utf-8")
    info = src[src.index("var CB_INFO_RULES = {"):].split("}", 1)[0]
    assert "primary_len: 1" in info and "headline_len: 1" in info


def test_library_ad_text_3_over_125_gets_a_note():
    """Owner Q1a: a library ad's texts 2-5 go to Meta too, so they get the note as well."""
    inp = _ads({"typed": False, "bodies": ["Body text", "", "y" * 126], "body": "Body text"})
    v = _verdict(inp, "primary_len")
    assert (v["status"], v["detail"]) == ("warning", "Ad 1: primary text 3")


def test_typed_lines_2_to_5_on_the_page():
    inp = _ads({"typed": True, "bodies": ["a", "y" * 126, "c", "d", "y" * 300], "body": "a",
                "headlines": ["H", "h2", "h3", "h4", "x" * 41], "headline": "H"})
    js = {v["rule"]: v for v in _harness("--evaluate", {"typed": inp})["typed"]}
    assert js["primary_len"]["detail"] == "Ad 1: primary text 2, 5"
    assert js["headline_len"]["detail"] == "Ad 1: headline 5"
    assert [js[r] for r in ("primary_len", "headline_len")] == [_verdict(inp, r) for r in ("primary_len", "headline_len")]


def test_description_over_255_on_line_3_is_a_plan_problem(tmp_path):
    d = _draft(tmp_path, ads=1)
    _make_typed(d.ad_sets[0].ads[0], bodies=["B"], headlines=["H"], descriptions=["d", "d2", "x" * 256])
    with pytest.raises(cr.PlanError) as exc:
        cr.plan_from_draft(d)
    assert "description 3 is 256 characters long, the limit is 255" in str(exc.value)
