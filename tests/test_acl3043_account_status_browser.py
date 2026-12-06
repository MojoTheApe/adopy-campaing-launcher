"""ACL-3043: the Check plan card in the real builder drawer (offline Chromium).

The `/publish-plan` reply is the real `publish_api.check_plan` output for a fake Graph
account (placeholder ids, no live Meta): a restricted account shows a warning on the
`account_active` line and Publish all stays on; a closed account is an error with
Meta's reason and Publish all is off. With ACL3043_SHOTS=<folder> the card is saved as a picture.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_acl1819_preflight_browser import _fill_valid, _first, _open, _settled_name, _topic  # noqa: E402
from test_builder_duplicate_buttons import browser  # noqa: E402,F401

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.test_acl3043_account_status import StatusMeta, _check_plan  # noqa: E402


def _shot(p, name):
    out = os.environ.get("ACL3043_SHOTS")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        p.evaluate("() => { const c = document.querySelector('.cbd-pf'); if (c) c.scrollIntoView({block: 'center'}); }")
        p.wait_for_timeout(150)
        p.screenshot(path=str(Path(out) / f"{name}.png"))


def _line(p, rule):
    return p.evaluate("""(rule) => { const el = document.querySelector('.cbd-pf-line[data-rule="' + rule + '"]');
      return el ? {cls: el.className, text: el.textContent} : null; }""", rule)


def _press_check(p, reply, state):
    def make_reply():
        name = p.evaluate("() => document.querySelector('.cbd-host .cb-slot:not([hidden]) .cb-name-hidden').value")
        for res in reply["results"]:
            res["campaign_name"] = name
        return reply

    state["reply"] = make_reply
    p.locator(".cbd-pf [data-act='pf-check']").click()


@pytest.fixture
def restricted_reply(tmp_path, monkeypatch):
    out = _check_plan(tmp_path, monkeypatch, StatusMeta(row_status=3))
    assert out["account_audit"] is None and out["results"]
    return out


@pytest.fixture
def closed_reply(tmp_path, monkeypatch):
    out = _check_plan(tmp_path, monkeypatch, StatusMeta(row_status=101, disable_reason=7))
    assert out["account_audit"]["status"] == "error"
    return out


def test_restricted_account_is_a_warning_line_and_publish_all_stays_on(browser, restricted_reply):
    holder: dict = {}
    p, state = _open(browser, "api", lambda: holder["reply"]())
    try:
        _first(p)
        _fill_valid(p)
        _settled_name(p)
        _press_check(p, restricted_reply, holder)
        p.wait_for_function("document.querySelector('.cbd-pf-line[data-rule=\"account_active\"]')"
                            ".classList.contains('cbd-pf-warning')")
        line = _line(p, "account_active")
        assert "UNSETTLED" in line["text"] and "Publishing goes on" in line["text"], line
        assert _topic(p, "account")["status"] == "warning", _topic(p, "account")
        assert p.locator(".cbd-publish-all").is_enabled(), "a restricted account must not block Publish all"
        _shot(p, "acl3043-restricted-warning")
        assert not state["errors"], state["errors"]
    finally:
        state["ctx"].close()


def test_closed_account_is_an_error_with_metas_reason_and_publish_all_is_off(browser, closed_reply):
    holder: dict = {}
    p, state = _open(browser, "api", lambda: holder["reply"]())
    try:
        _first(p)
        _fill_valid(p)
        _settled_name(p)
        _press_check(p, closed_reply, holder)
        p.wait_for_function("document.querySelector('.cbd-pf-line[data-rule=\"account_active\"]')"
                            ".classList.contains('cbd-pf-error')")
        line = _line(p, "account_active")
        assert "not active" in line["text"] and "PERMANENT_CLOSE" in line["text"], line
        assert p.locator(".cbd-publish-all").is_disabled()
        _shot(p, "acl3043-closed-error")
        assert not state["errors"], state["errors"]
    finally:
        state["ctx"].close()
