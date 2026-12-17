"""ACL-3176: the repository-move runbook is saved in docs and keeps its shape.

A light structure check only: the move checklist in its exact order, the
rollback table, the per-PC checks, the update-token ownership and the CI-minutes
decision with its pricing date. Owner answers still pending stay marked.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs/runtime/REPO_MOVE.md"


def _text() -> str:
    return DOC.read_text(encoding="utf-8")


def _section(title: str) -> str:
    text = _text()
    start = re.search(rf"(?m)^## {re.escape(title)}\s*$", text)
    assert start, f"missing section: {title}"
    rest = text[start.end():]
    end = re.search(r"(?m)^## ", rest)
    return rest[:end.start()] if end else rest


def test_the_runbook_is_linked_from_the_runtime_delivery_guide():
    assert DOC.is_file()
    assert "REPO_MOVE.md" in (ROOT / "docs/runtime/DELIVERY.md").read_text(encoding="utf-8")


def test_the_move_checklist_has_its_steps_in_order():
    steps = [int(n) for n in re.findall(r"(?m)^(\d+)\. ", _section("Move checklist"))]
    assert steps == list(range(1, len(steps) + 1)) and len(steps) >= 8
    order = _section("Move checklist")
    # The gates come before the transfer; private comes last.
    milestones = ["#2171", "ACL-3191", "Quiet window", "Transfer", "flip", "Private"]
    positions = [order.find(word) for word in milestones]
    assert all(p >= 0 for p in positions), dict(zip(milestones, positions))
    assert positions == sorted(positions), dict(zip(milestones, positions))


def test_the_rollback_is_a_table():
    rows = [line for line in _section("Rollback").splitlines() if line.startswith("|")]
    assert len(rows) >= 5  # header, separator and at least three cases


def test_each_kind_of_pc_has_a_check():
    checks = _section("Per-PC checks")
    for kind in ("Packaged install", "Source install", "Developer PC"):
        assert f"### {kind}" in checks


def test_the_update_token_ownership_is_documented():
    token = _section("Update-token ownership")
    for fact in ("ACL_UPDATE_TOKEN", "issued by", "expiry", "acl-releases", "revoke"):
        assert fact.lower() in token.lower(), fact
    assert "to confirm" in token


def test_the_ci_minutes_decision_names_its_pricing_date_and_option():
    ci = _section("CI-minutes decision")
    assert "2026-12-09" in ci
    assert re.search(r"\$0\.006", ci) and re.search(r"\$0\.010", ci)
    assert "Option A" in ci and "75%" in ci
    assert "to confirm" in ci


def test_the_runbook_names_accounts_only_as_old_and_org():
    text = _text()
    assert "OLD" in text and "ORG" in text
    # Account logins stay out of the runbook; it describes roles, not people.
    assert not re.search(r"github\.com/(?!ORG/|OLD/)[A-Za-z0-9-]+/", text)
