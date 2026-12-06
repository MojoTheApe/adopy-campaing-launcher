"""ACL-3043: Check plan and Publish all give one ad-account-status verdict.

Owner decision 2026-11-16 (ACL-2668 item 19) and 2026-12-06 (Q1, Q2):
* disabled / closed (account_status 2, 100, 101, 202) blocks, with Meta's reason;
* restricted / under review (3, 7, 8, 9) is a warning on that account only;
* an unknown or missing status is a warning in Check plan, silent in Publish all.

No live Meta and no real accounts: Graph is an in-memory fake with placeholder ids.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.fb_api import creator as cr  # noqa: E402
from src.fb_api import graph as g  # noqa: E402
from src.fb_api import preflight_rules as pf  # noqa: E402
from tests.test_acl1761_api_create import ACT, FakeMeta, _draft, _run  # noqa: E402
from tests.test_acl1761_plan_check import _read_session  # noqa: E402
from tests.test_acl1819_preflight import AuditMeta, _vertical  # noqa: E402

BLOCKED = (2, 100, 101, 202)
ALL_CODES = (1, 2, 3, 7, 8, 9, 100, 101, 202, 201, None)
_GRAPH_FAILURE = {"error": {"code": 100, "type": "OAuthException", "message": "(#100) Invalid parameter"}}


# ───────────────────────── Task 1: one shared table ─────────────────────────

def test_verdict_per_status_word():
    from src.fb_api import account_status as st

    assert st.verdict("clear") == st.OK == "ok"
    assert st.verdict("restricted") == st.verdict("review") == st.NOTE == "note"
    assert st.verdict("disabled") == st.BLOCK == "block"
    assert st.verdict("unknown") == st.verdict("") == st.verdict("weird") == st.UNKNOWN == "unknown"


@pytest.mark.parametrize("code,cls", [(1, "ok"), (2, "block"), (3, "note"), (7, "note"), (8, "note"), (9, "note"),
                                      (100, "block"), (101, "block"), (202, "block"), (201, "unknown"),
                                      (None, "unknown"), ("3", "note"), ("101", "block")])
def test_every_meta_code_has_one_class(code, cls):
    from src.fb_api import account_status as st

    assert st.verdict(st.map_status(code)[0]) == cls


def test_account_spend_api_reexports_the_shared_table():
    from src.analysis_agent import account_spend_api as api
    from src.fb_api import account_status as st

    assert api.map_status is st.map_status
    assert api.status_from_account is st.status_from_account
    assert api._STATUS_MAP is st.STATUS_MAP
    assert api._DISABLE_REASONS is st.DISABLE_REASONS
    assert api._as_int is st.as_int
    assert api.status_from_account({"account_status": 2, "disable_reason": 1})[3] == "ADS_INTEGRITY_POLICY"


def test_the_shared_module_is_pure():
    """No app imports: Publish all and the creator both load it without side effects."""
    src = (ROOT / "src" / "fb_api" / "account_status.py").read_text(encoding="utf-8")
    assert "import src." not in src and "from src" not in src


# ───────────────────────── Task 2: creator uses the same verdict ─────────────────────────

class StatusMeta(AuditMeta):
    """AuditMeta whose `/me/adaccounts` row and `/act_X` read carry settable status fields."""

    _MISSING = object()

    def __init__(self, row_status=1, act_status=_MISSING, disable_reason=None, act_error=False,
                 rows_error=False, **kw):
        super().__init__(**kw)
        self.row_status = row_status
        self.act_status = row_status if act_status is StatusMeta._MISSING else act_status
        self.disable_reason, self.act_error, self.rows_error = disable_reason, act_error, rows_error

    def _get(self, path, params):
        if path == "/me/adaccounts":
            if self.rows_error:
                return _GRAPH_FAILURE
            row = {"account_id": ACT[4:]}
            if self.row_status is not None:
                row["account_status"] = self.row_status
            return {"data": [row]}
        if path.strip("/").split("/") == [ACT]:
            if self.act_error:
                return _GRAPH_FAILURE
            body = {"account_id": ACT[4:], "currency": self.currency}
            if self.act_status is not None:
                body["account_status"] = self.act_status
            if self.disable_reason is not None:
                body["disable_reason"] = self.disable_reason
            return body
        return super()._get(path, params)


def _client(meta):
    from src.fb_api import facts_cache

    facts_cache.default().clear()
    return g.GraphClient(meta, allow_writes=False, sleep=lambda s: None, min_interval_s=0.0, max_calls=60)


def _creator_blocks(code) -> bool:
    try:
        cr.preflight_account(_client(StatusMeta(row_status=code)), ACT)
    except cr.PlanError as exc:
        assert exc.key == "account_blocked", str(exc)
        return True
    return False


def _publish_all_blocks(code) -> bool:
    from src.fb_api import account_status as st
    from src.web import publish_preflight as pp

    kind, text = st.map_status(code)
    v = pp.classify("Test", entry=SimpleNamespace(profile_id="p1"), token=None, signals=[],
                    status={"status": kind, "status_text": text, "at": datetime.now(timezone.utc).isoformat()})
    return not v.ready


@pytest.mark.parametrize("code", ALL_CODES)
def test_both_paths_give_the_same_verdict_for_every_status(code):
    creator_blocks = _creator_blocks(code)
    assert creator_blocks == _publish_all_blocks(code)
    assert creator_blocks == (code in BLOCKED)


def _check_plan(tmp_path, monkeypatch, meta, ads=1):
    from src.web import publish_api

    d = _draft(tmp_path, ads=ads)
    _vertical(d)
    monkeypatch.setattr(publish_api, "build_drafts", lambda slots, **kw: [d])
    _read_session(monkeypatch, meta)
    return publish_api.check_plan([{"name": "x"}], account_label="Test", country="MX")


@pytest.mark.parametrize("code,word", [(3, "UNSETTLED"), (9, "IN_GRACE_PERIOD"), (7, "PENDING_RISK_REVIEW"),
                                       (8, "PENDING_SETTLEMENT")])
def test_check_plan_restricted_account_is_a_warning_and_publish_is_not_blocked(tmp_path, monkeypatch, code, word):
    meta = StatusMeta(row_status=code)
    out = _check_plan(tmp_path, monkeypatch, meta)
    assert out["account_audit"] is None
    (res,) = out["results"]
    row = {v["rule"]: v for v in res["audit"]}["account_active"]
    assert row["status"] == "warning" and word in row["detail"]
    assert "Publishing goes on" in row["detail"]
    assert not pf.blocks(res["audit"])
    assert meta.posts == []


def test_check_plan_closed_account_is_an_error_with_metas_reason(tmp_path, monkeypatch):
    meta = StatusMeta(row_status=101, disable_reason=7)
    out = _check_plan(tmp_path, monkeypatch, meta)
    audit = out["account_audit"]
    assert audit["rule"] == "account_active" and audit["status"] == "error"
    assert "not active" in audit["detail"]
    assert "CLOSED, reason PERMANENT_CLOSE" in audit["detail"]
    assert out["results"] == [] and meta.posts == []


def test_closed_text_still_classifies_as_account_blocked():
    from src.fb_api import plain_errors

    with pytest.raises(cr.PlanError) as info:
        cr.preflight_account(_client(StatusMeta(row_status=101, disable_reason=7)), ACT)
    exc = info.value
    assert "The ad account is not active" in str(exc)
    assert plain_errors.classify(exc).key == "account_blocked"
    # The text alone (no key, as a stored message comes back) still sniffs as account_blocked.
    assert plain_errors.classify(cr.PlanError(str(exc))).key == "account_blocked"


def test_blocked_account_whose_account_read_fails_still_blocks_with_the_row_text():
    with pytest.raises(cr.PlanError) as info:
        cr.preflight_account(_client(StatusMeta(row_status=2, act_error=True)), ACT)
    assert info.value.key == "account_blocked"
    assert "The ad account is not active" in str(info.value)
    assert "Ad account is disabled" in str(info.value)


def test_a_graph_stop_on_the_account_read_of_a_blocked_row_keeps_its_halt():
    """Plan R5: only GraphError falls back to the row text; a Graph stop (policy block, rate limit) stays a stop."""
    class Stopping(StatusMeta):
        def _get(self, path, params):
            if path.strip("/").split("/") == [ACT]:
                return {"error": {"code": 368, "error_subcode": 1404163, "type": "OAuthException",
                                  "message": "(#368) The action attempted has been deemed abusive"}}
            return super()._get(path, params)

    with pytest.raises(g.GraphStop):
        cr.preflight_account(_client(Stopping(row_status=2)), ACT)


def test_a_failed_account_read_on_an_active_row_is_still_a_graph_error():
    with pytest.raises(g.GraphError):
        cr.preflight_account(_client(StatusMeta(row_status=1, act_error=True)), ACT)


def test_a_restricted_row_with_a_failed_account_read_is_still_a_graph_error():
    with pytest.raises(g.GraphError):
        cr.preflight_account(_client(StatusMeta(row_status=3, act_error=True)), ACT)


def test_fresher_account_read_wins():
    with pytest.raises(cr.PlanError) as info:
        cr.preflight_account(_client(StatusMeta(row_status=1, act_status=2, disable_reason=1)), ACT)
    assert info.value.key == "account_blocked" and "ADS_INTEGRITY_POLICY" in str(info.value)
    facts = cr.preflight_account(_client(StatusMeta(row_status=2, act_status=1)), ACT)
    assert facts.status_note == ""


def test_row_status_is_used_when_the_account_read_has_none():
    with pytest.raises(cr.PlanError) as info:
        cr.preflight_account(_client(StatusMeta(row_status=2, act_status=None)), ACT)
    assert info.value.key == "account_blocked"
    facts = cr.preflight_account(_client(StatusMeta(row_status=3, act_status=None)), ACT)
    assert "UNSETTLED" in facts.status_note


def test_a_different_account_answer_is_still_refused_before_the_status():
    class Other(StatusMeta):
        def _get(self, path, params):
            body = super()._get(path, params)
            if path.strip("/").split("/") == [ACT]:
                body = dict(body, account_id="999")
            return body

    with pytest.raises(cr.PlanError) as info:
        cr.preflight_account(_client(Other(row_status=1, act_status=2)), ACT)
    assert "different ad account" in str(info.value)


def test_status_codes_may_be_strings():
    facts = cr.preflight_account(_client(StatusMeta(row_status="3", act_status="3")), ACT)
    assert "UNSETTLED" in facts.status_note
    with pytest.raises(cr.PlanError):
        cr.preflight_account(_client(StatusMeta(row_status="1", act_status="101")), ACT)


def test_active_account_has_no_note():
    facts = cr.preflight_account(_client(StatusMeta(row_status=1)), ACT)
    assert facts.status_note == ""


def test_unknown_or_missing_status_is_a_warning():
    facts = cr.preflight_account(_client(StatusMeta(row_status=201)), ACT)
    assert "unrecognised account_status 201" in facts.status_note
    assert facts.status_note.endswith("Publishing goes on; Meta refuses by itself if it cannot publish")
    facts = cr.preflight_account(_client(StatusMeta(row_status=None, act_status=None)), ACT)
    assert facts.status_note.startswith("Meta did not return the ad account status")


def test_check_plan_unknown_status_is_a_warning(tmp_path, monkeypatch):
    out = _check_plan(tmp_path, monkeypatch, StatusMeta(row_status=201))
    assert out["account_audit"] is None
    (res,) = out["results"]
    row = {v["rule"]: v for v in res["audit"]}["account_active"]
    assert row["status"] == "warning" and "201" in row["detail"]
    assert not pf.blocks(res["audit"])


def test_publish_all_stays_silent_on_an_unknown_status():
    from src.web import publish_preflight as pp

    for status in ({"status": "unknown", "status_text": "Meta API returned an unrecognised account_status 201"},
                   {"status": "", "status_text": ""}):
        v = pp.classify("Test", entry=SimpleNamespace(profile_id="p1"), token=None, signals=[],
                        status=dict(status, at=datetime.now(timezone.utc).isoformat()))
        assert v.ready and v.notes == []


def test_restricted_account_with_several_campaigns_warns_on_each(tmp_path, monkeypatch):
    from src.web import publish_api

    d1, d2 = _draft(tmp_path, ads=1), _draft(tmp_path, ads=1)
    d2.name = "MX Leads 2"
    for d in (d1, d2):
        _vertical(d)
    monkeypatch.setattr(publish_api, "build_drafts", lambda slots, **kw: [d1, d2])
    _read_session(monkeypatch, StatusMeta(row_status=9))
    out = publish_api.check_plan([{"name": "x"}, {"name": "y"}], account_label="Test", country="MX")
    assert out["account_audit"] is None and len(out["results"]) == 2
    for res in out["results"]:
        assert {v["rule"]: v for v in res["audit"]}["account_active"]["status"] == "warning"
        assert not pf.blocks(res["audit"])


class _NoNote:
    """Facts object without `status_note` (older fakes, e.g. SimpleNamespace in warm-session tests)."""

    def __init__(self, facts):
        self._facts = facts

    def __getattr__(self, name):
        if name == "status_note":
            raise AttributeError(name)
        return getattr(self._facts, name)


def test_server_verdicts_without_status_note_is_ok(tmp_path):
    d = _draft(tmp_path, ads=1)
    _vertical(d)
    meta = StatusMeta(row_status=1)
    client = _client(meta)
    facts = cr.preflight_account(client, ACT)
    creator = cr.CampaignCreator(client, _NoNote(facts), cr.TargetingResolver(client), sleep=lambda s: None)
    rows = {v["rule"]: v for v in pf.server_verdicts(creator, cr.plan_from_draft(d))}
    assert rows["account_active"]["status"] == "ok"


class RestrictedRunMeta(FakeMeta):
    def _get(self, path, params):
        if path == "/me/adaccounts":
            return {"data": [{"account_id": ACT[4:], "account_status": 3}]}
        body = super()._get(path, params)
        if path.strip("/").split("/") == [ACT]:
            body = dict(body, account_status=3)
        return body


def test_publish_run_carries_the_status_note(tmp_path):
    meta = RestrictedRunMeta()
    out, _client_ = _run(meta, _draft(tmp_path, ads=1))
    assert out.error == "", out.error
    assert any(w.startswith("Ad account: Ad account is restricted") for w in out.warnings), out.warnings
    camps = [p for path, p in meta.posts if path.endswith("/campaigns")]
    assert camps and all(p["status"] == "PAUSED" for p in camps)


def test_check_plan_graph_failure_on_adaccounts_is_not_checked(tmp_path, monkeypatch):
    meta = StatusMeta(rows_error=True)
    out = _check_plan(tmp_path, monkeypatch, meta)
    assert out["error_kind"] == "not_checked"
    assert out["account_audit"] is None
    assert not any(pf.blocks(r.get("audit") or []) for r in out["results"])
    assert meta.posts == []


# ───────────────────────── publish job (ApiPublisher) and stale review ─────────────────────────

def _open_job(meta, monkeypatch):
    from src.fb_api import facts_cache
    from src.web import publish_api

    facts_cache.default().clear()
    monkeypatch.setenv(publish_api.MIN_INTERVAL_ENV, "0.5")
    monkeypatch.setattr(g.time, "sleep", lambda s: None, raising=False)
    pub = publish_api.ApiPublisher()
    pub.act = ACT
    pub._finish_open("Test", meta)
    return pub


def test_publish_job_stops_on_a_closed_account_with_metas_reason(monkeypatch):
    from src.web import publish_api

    meta = StatusMeta(row_status=101, disable_reason=7)
    with pytest.raises(publish_api.ApiPublishError) as info:
        _open_job(meta, monkeypatch)
    assert "The ad account is not active" in str(info.value) and "PERMANENT_CLOSE" in str(info.value)
    assert meta.posts == []


def test_publish_job_on_a_restricted_account_opens_and_its_result_carries_the_warning(tmp_path, monkeypatch):
    meta = StatusMeta(row_status=3)
    pub = _open_job(meta, monkeypatch)
    assert "UNSETTLED" in pub._facts.status_note
    res = pub.publish_draft(_draft(tmp_path, ads=1))
    assert res["success"] is True, res.get("error")
    notes = [w for w in res["warnings"] if w.startswith("Ad account: ")]
    assert len(notes) == 1 and "UNSETTLED" in notes[0], res["warnings"]
    camps = [prm for path, prm in meta.posts if path.endswith("/campaigns")]
    assert camps and all(prm["status"] == "PAUSED" for prm in camps)


@pytest.mark.parametrize("account_id", ["999", ""])
def test_closed_row_with_a_wrong_or_empty_account_answer_still_blocks_as_account_blocked(account_id):
    class Other(StatusMeta):
        def _get(self, path, params):
            body = super()._get(path, params)
            if path.strip("/").split("/") == [ACT]:
                body = dict(body, account_id=account_id)
            return body

    from src.fb_api import plain_errors

    with pytest.raises(cr.PlanError) as info:
        cr.preflight_account(_client(Other(row_status=2, act_status=1)), ACT)
    assert info.value.key == "account_blocked"
    assert "The ad account is not active" in str(info.value) and "Ad account is disabled" in str(info.value)
    assert plain_errors.classify(info.value).key == "account_blocked"


@pytest.mark.parametrize("stale", [{"stale": "yes", "at": "NOW"}, {"at": "OLD"}])
def test_a_stale_review_status_is_still_the_plain_review_note(stale):
    from datetime import timedelta

    from src.web import publish_preflight as pp

    now = datetime.now(timezone.utc)
    at = (now - timedelta(hours=30)) if stale["at"] == "OLD" else now
    status = dict(stale, status="review", status_text="Ad account is under review", at=at.isoformat())
    v = pp.classify("Test", entry=SimpleNamespace(profile_id="p1"), token=None, signals=[], status=status, now=now)
    assert v.ready and [r.code for r in v.notes] == [pp.REVIEW]
    assert not v.notes[0].message.startswith("was review")
