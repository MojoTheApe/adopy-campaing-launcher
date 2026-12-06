"""ACL-3042: the Check plan line names who stopped the plan.

"Meta refused the plan" is shown only for a real Graph API error answer (with its code/subcode);
every stop made by ACL itself (PlanError, draft errors, unknown targeting, Graph stops that do not
judge the plan, our call budget, a failed check) reads "Plan check stopped". Statuses and the
Publish gate do not change. Meta and Multilogin are never touched: Graph is `FakeMeta` in memory,
the page is Node on the live template code.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.fb_api import creator as cr  # noqa: E402
from src.fb_api import plain_errors as _plain  # noqa: E402
from src.fb_api import preflight_rules as pf  # noqa: E402
from src.fb_api.creator import Outcome  # noqa: E402
from src.web.publish_api import dry_run_result  # noqa: E402
from tests.test_acl1819_preflight import _harness, _ok_input  # noqa: E402
from tests.test_acl1886_plan_check_snapshot import _check, no_network  # noqa: E402,F401
from tests.test_acl1990_partial_plan import _page_gate  # noqa: E402

META = "Meta refused the plan"
ACL = "Plan check stopped"
ACCEPTED = "Meta accepted the plan"
ACL_REFUSAL = {"origin": "acl", "code": None, "subcode": None}


def _graph_failure(code, subcode=None) -> _plain.Failure:
    details = {"stop_kind": "graph_error"}
    if code is not None:
        details["code"] = code
    if subcode is not None:
        details["subcode"] = subcode
    return _plain.Failure("unknown", "Meta did not accept it", details=details)


def _row(exc: BaseException) -> dict:
    """A dry-run row for an ACL refusal, built the way check_plan builds it (no live resolver needed)."""
    return dry_run_result(Outcome(campaign_name="C1", error=str(exc), stop_kind="plan",
                                  failure=_plain.classify(exc, kind="plan")))


def _plan_line(opts: dict) -> dict:
    shown = _harness("--lines", {"x": {"input": _ok_input(), "opts": {"backend": "api", "server": [], **opts}}})["x"]
    return {"line": next(x for x in shown["lines"] if x["rule"] == "plan_check"), "blocks": shown["blocks"]}


def _gate_line(tmp_path, reply: dict, name: str = "C1") -> tuple[dict, int]:
    out = _page_gate(tmp_path, reply, [name])
    (lines,) = out["lines"]
    return next(x for x in lines if x["rule"] == "plan_check"), out["proceeded"]


# ───────────────────────────── server: who refused ─────────────────────────────

@pytest.mark.parametrize("stop_kind", ["plan", "rate_limited", "logged_out", "checkpoint", "policy_block",
                                       "call_budget", "page_unresponsive", "page_failed", "name_taken",
                                       "unexpected", "blocked", "unknown", ""])
def test_refusal_origin_is_meta_only_for_graph_error(stop_kind):
    # A failure carrying Meta's code must not turn our own stop into a Meta refusal.
    assert _plain.refusal(stop_kind, _graph_failure(100, 1885878)) == ACL_REFUSAL
    assert _plain.refusal(stop_kind, None) == ACL_REFUSAL


def test_graph_error_is_a_meta_refusal_with_its_code():
    assert _plain.refusal("graph_error", _graph_failure(100, 1885878)) == {"origin": "meta", "code": 100,
                                                                           "subcode": 1885878}
    assert _plain.refusal("graph_error", None) == {"origin": "meta", "code": None, "subcode": None}


def test_rules_violation_is_our_refusal():
    # ACL-1805 registry stop: Meta never saw the plan.
    row = _row(cr.RulesViolation("Advantage+ audience is not allowed here", []))
    assert row["refusal"] == ACL_REFUSAL


@pytest.mark.parametrize("code, subcode, want", [
    (100, 1885878, (100, 1885878)),
    (10, None, (10, None)),
    (100, 0, (100, 0)),
    (100, True, (100, None)),
    (True, None, (None, None)),
    ("abc", "1", (None, None)),
    (None, None, (None, None)),
])
def test_code_suffix_formats(code, subcode, want):
    got = _plain.refusal("graph_error", _graph_failure(code, subcode))
    assert (got["code"], got["subcode"]) == want
    detail = _plan_line({"planError": "Ad 1: boom", "planRefusal": got})["line"]["detail"]
    suffix = {(100, 1885878): " (code 100, subcode 1885878)", (10, None): " (code 10)",
              (100, 0): " (code 100, subcode 0)", (100, None): " (code 100)"}.get(want, "")
    assert detail == "Ad 1: boom" + suffix


@pytest.mark.parametrize("refusal, suffix", [
    ({"origin": "meta", "code": "10", "subcode": 1.5}, ""),
    ({"origin": "meta", "code": True, "subcode": None}, ""),        # a bool is not a Meta code
    ({"origin": "meta", "code": None, "subcode": 1885878}, ""),     # no subcode without its code
    ({"origin": "meta", "code": 0, "subcode": None}, " (code 0)"),  # 0 is a real value
    ({"origin": "meta", "code": 0, "subcode": 0}, " (code 0, subcode 0)"),
])
def test_page_code_suffix_takes_only_integers(refusal, suffix):
    line = _plan_line({"planError": "Ad 1: boom", "planRefusal": refusal})["line"]
    assert line["label"] == META and line["detail"] == "Ad 1: boom" + suffix


def test_draft_errors_row_is_acl():
    row = dry_run_result(Outcome(campaign_name="C1", error="Tracking link is empty", stop_kind="plan"))
    assert row["refusal"] == ACL_REFUSAL


def test_clean_dry_run_row_has_no_refusal():
    assert dry_run_result(Outcome(campaign_name="C1"))["refusal"] is None


def test_denied_graph_read_reads_as_meta_refusal_on_the_page(tmp_path, monkeypatch, no_network):  # noqa: F811
    out, meta, _opened = _check(tmp_path, monkeypatch, "/campaigns")
    (res,) = out["results"]
    assert meta.posts == []
    assert res["refusal"] == {"origin": "meta", "code": 10, "subcode": None}
    # Another server error would honestly show "Plan not finished"; this draft has none.
    assert all(row["status"] != "error" for row in res["audit"]), res["audit"]
    line, proceeded = _gate_line(tmp_path, {"results": [res]}, res["campaign_name"])
    assert line["label"] == META and line["detail"].endswith("(code 10)") and line["status"] == "error"
    assert proceeded == 0


def test_targeting_unknown_reads_as_plan_check_stopped(tmp_path):
    row = _row(cr.TargetingUnresolved([{"term": "x", "state": "unknown"}]))
    assert row["refusal"] == ACL_REFUSAL
    line, proceeded = _gate_line(tmp_path, {"results": [row]})
    assert line["label"] == ACL and "press Check plan again" in line["detail"]
    assert line["status"] == "error" and proceeded == 0


def test_top_level_failure_reads_as_plan_check_stopped(tmp_path):
    line, proceeded = _gate_line(tmp_path, {"error": "Failed to build campaign drafts: x", "error_kind": "plan",
                                            "results": []})
    assert line["label"] == ACL and line["status"] == "error" and proceeded == 0


# ───────────────────────────── labels in the rules table ─────────────────────────────

def test_plan_check_text_is_exported():
    assert pf.PLAN_CHECK_TEXT == {"accepted": ACCEPTED, "meta": META, "acl": ACL}
    assert pf.export_rules()["consts"]["plan_check_text"] == pf.PLAN_CHECK_TEXT
    assert pf.load_json()["consts"]["plan_check_text"] == pf.PLAN_CHECK_TEXT
    assert all(v.isascii() for v in pf.PLAN_CHECK_TEXT.values())


# ───────────────────────────── page: label, status, gate ─────────────────────────────

def test_statuses_and_publish_gate_are_unchanged():
    acl = _plan_line({"planError": "Ad 1: boom", "planRefusal": ACL_REFUSAL})
    meta = _plan_line({"planError": "Ad 1: boom", "planRefusal": {"origin": "meta", "code": 10, "subcode": None}})
    not_checked = _plan_line({"planError": "The profile is busy", "planErrorKind": "not_checked",
                              "planRefusal": ACL_REFUSAL})
    assert (acl["line"]["label"], acl["line"]["status"], acl["blocks"]) == (ACL, "error", True)
    assert (meta["line"]["label"], meta["line"]["status"], meta["blocks"]) == (META, "error", True)
    assert not_checked["line"]["status"] == "unknown" and not_checked["line"]["retry"] is True
    assert not_checked["blocks"] is False


@pytest.mark.parametrize("refusal", [None, {}, {"origin": "x"}, "meta", [], {"origin": None}])
def test_missing_refusal_never_claims_meta(refusal):
    opts = {"planError": "Ad 1: boom"}
    if refusal is not None:
        opts["planRefusal"] = refusal
    line = _plan_line(opts)["line"]
    assert line["label"] == ACL and line["detail"] == "Ad 1: boom" and line["status"] == "error"


def test_meta_refusal_with_other_errors_stays_plan_not_finished():
    server = [{"rule": "page_ok", "status": "error", "detail": "no page", "ads": []}]
    line = _plan_line({"server": server, "planError": "Ad 1: boom",
                       "planRefusal": {"origin": "meta", "code": 10, "subcode": None}})["line"]
    assert line["label"] == "Plan not finished" and line["status"] == "unknown"
    assert line["detail"] == "fix the errors above, then check again" and "code" not in line["detail"]


def test_clean_row_without_refusal_is_accepted(tmp_path):
    # A clean row from the server cache has no `refusal` key at all.
    line = _plan_line({})["line"]
    assert line["label"] == ACCEPTED and line["status"] == "ok"
    line, proceeded = _gate_line(tmp_path, {"results": [{"campaign_name": "C1", "error": None, "audit": [],
                                                          "cached": True}]})
    assert line["label"] == ACCEPTED and proceeded == 1


def test_the_card_uses_the_shared_hit_mapping():
    # The gate harness replaces cbTree.auditLines with a stub; this pins the real card to the same mapping,
    # so a hand-copied field list without planRefusal cannot come back unnoticed.
    html = (ROOT / "src" / "web" / "templates" / "report.html").read_text(encoding="utf-8")
    start = html.index("  function auditLines(slot) {")
    body = html[start:html.index("\n  }\n", start)]
    assert "if (pfApi() && hit) Object.assign(opts, window.cbPfHitOpts(hit, pfRev(slot)));" in body
    assert "planError" not in body, "the card copies hit fields by hand again"


def test_stale_and_not_checked_keep_their_priority():
    stale = _plan_line({"stale": True, "planError": "Ad 1: boom",
                        "planRefusal": {"origin": "meta", "code": 10, "subcode": None}})["line"]
    assert stale["label"] == "Edited since the check"
    nc = _plan_line({"planError": "busy", "planErrorKind": "not_checked",
                     "planRefusal": {"origin": "meta", "code": 10, "subcode": None}})["line"]
    assert nc["label"] == "Could not check"
