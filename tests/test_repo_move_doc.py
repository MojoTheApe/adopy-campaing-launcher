"""ACL-3176: the repository-move runbook is saved in docs and matches the code.

The move-day checklist in its order, who/expected/stop for every step, the
rollback table, the per-PC checks, the settings the workflows really need, the
update-token ownership and the CI-minutes decision with its pricing date.
"""
from __future__ import annotations

import re
from pathlib import Path

from src import github_repos

ROOT = Path(__file__).resolve().parents[1]
DOC = ROOT / "docs/runtime/REPO_MOVE.md"


def _text() -> str:
    return DOC.read_text(encoding="utf-8")


def _flat(text: str) -> str:
    return " ".join(text.split())


def _section(title: str) -> str:
    text = _text()
    start = re.search(rf"(?m)^## {re.escape(title)}\s*$", text)
    assert start, f"missing section: {title}"
    rest = text[start.end():]
    end = re.search(r"(?m)^## ", rest)
    return rest[:end.start()] if end else rest


def _steps() -> list[tuple[int, str]]:
    parts = re.split(r"(?m)^(\d+)\. ", _section("Move checklist"))
    return [(int(n), body) for n, body in zip(parts[1::2], parts[2::2])]


def test_the_runbook_is_linked_from_the_runtime_delivery_guide():
    assert DOC.is_file()
    assert "REPO_MOVE.md" in (ROOT / "docs/runtime/DELIVERY.md").read_text(encoding="utf-8")


def test_the_move_checklist_has_its_steps_in_order():
    steps = _steps()
    assert [n for n, _ in steps] == list(range(1, len(steps) + 1))
    titles = [body.splitlines()[0] for _, body in steps]
    milestones = [
        "Freeze", "Reserve maintenance", "Last backup", "Mirror off",
        "Transfer the Source", "Check the Source", "Transfer Releases",
        "Check Releases", "New tokens", "switch PR", "Test one task", "bridge release",
    ]
    positions = [next((i for i, t in enumerate(titles) if word in t), -1) for word in milestones]
    assert -1 not in positions, dict(zip(milestones, positions))
    assert positions == sorted(set(positions)), dict(zip(milestones, positions))


def test_every_step_says_who_what_result_and_when_to_stop():
    for number, body in _steps():
        for field in ("Who:", "Do:", "Expected:", "Stop:"):
            assert f"- {field}" in body, (number, field)


def test_the_prerequisites_are_listed_before_the_day():
    before = _section("Before the day")
    for gate in ("TT-282", "ACL-3202", "ACL-3203", "ACL-3191", "ACL-3192",
                 "rehearsal", "ACL_RELEASE_SIGNING_KEY", "one day"):
        assert gate in _flat(before), gate


def test_the_rollback_is_a_table_that_covers_every_stage():
    rows = [line for line in _section("Rollback").splitlines() if line.startswith("|")]
    stages = " ".join(row.split("|")[1] for row in rows[2:])
    for stage in ("Steps 1 to 4", "Steps 5 to 7", "Steps 8 and 9", "Step 10",
                  "Steps 11 to 13", "Step 14"):
        assert stage in stages, stage


def test_the_retired_name_risk_is_stated_with_its_numbers_and_date():
    risk = _flat(_section("Known risk: the old Source name may be retired").replace("**", ""))
    for fact in ("100 or more clones", "25 December 2026", "30,700", "87,000", "| 12 |",
                 "may retire", "cannot be used to create a repository",
                 "does not say whether a transfer back", "creates a repository or a fork",
                 "go / no-go point is right before step 5", "go forward"):
        assert fact in risk, fact


def test_the_move_does_not_wait_for_support_and_a_backup_is_made_first():
    before = _flat(_section("Before the day"))
    assert "GitHub Support" not in before
    risk = _flat(_section("Known risk: the old Source name may be retired").replace("**", ""))
    assert "move without it" in risk and "as if there is no way back" in risk
    steps = {body.splitlines()[0].split(".")[0].strip("* "): (n, _flat(body)) for n, body in _steps()}
    backup_number, backup = steps["Last backup and counts"]
    transfer_number, transfer = steps["Transfer the Source"]
    for item in ("full mirror clone", "Export Issues and pull requests", "release files"):
        assert item in backup, item
    assert backup_number < transfer_number and "go / no-go point" in transfer.replace("**", "")


def test_the_switch_can_run_because_maintenance_ends_first_and_the_route_is_rehearsed():
    # The tracker refuses a new review, intake and batch while maintenance is held.
    switch = _flat(next(body for _, body in _steps() if "switch PR" in body.splitlines()[0]))
    order = [switch.index(word) for word in
             ("`maintenance resume`", "hand it off", "Intake, batch", "After the merge", "redeploy the")]
    assert order == sorted(order)
    # A delivery started here would block the next batch; an early write would rename the state.
    assert "**without** `--deliver`" in switch and "OLD configuration" in switch
    # Another merge, intake or batch makes the tracker refuse the bridge release request.
    test_task, bridge = (_flat(body) for _, body in _steps()[-2:])
    assert "Keep the freeze" in test_task
    assert bridge.index("`batch request-delivery`") < bridge.index("the freeze is over")
    before = _flat(_section("Before the day").replace("**", ""))
    assert "whole route of step 11 passed" in before and 'answer at step 5 is "no go"' in before


def test_the_release_request_runs_under_an_account_that_may_make_it():
    # ACL-3548: the tracker refuses batch request-delivery to a write-only account.
    before = _flat(_section("Before the day").replace("**", ""))
    assert "`batch request-delivery` needs a GitHub account with maintain or admin" in before
    bridge = _flat(next(body for _, body in _steps() if "bridge release" in body.splitlines()[0]))
    assert "needs maintain or admin permission on the Source under NEW" in bridge


def test_going_forward_is_the_main_rollback_after_the_source_moves():
    rollback = _section("Rollback")
    assert "main way is forward" in _flat(rollback.replace("**", ""))
    assert "may not be possible" in _flat(rollback)
    header = next(line for line in rollback.splitlines() if line.startswith("|"))
    assert header.index("go forward") < header.index("transfer back")


def test_each_kind_of_pc_has_a_check():
    checks = _section("Per-PC checks")
    for kind in ("Packaged install", "Source install", "Developer PC", "Web host"):
        assert f"### {kind}" in checks


def test_every_secret_the_workflows_use_is_compared_after_the_move():
    used = set()
    for workflow in (ROOT / ".github/workflows").glob("*.yml"):
        used |= set(re.findall(r"secrets\.([A-Z][A-Z0-9_]+)", workflow.read_text(encoding="utf-8")))
    used.discard("GITHUB_TOKEN")
    settings = _section("Settings to compare")
    assert used and not [name for name in used if f"`{name}`" not in settings]
    assert "`ACL_RELEASES_REPO`" in settings and "workflow_job" in settings


def test_both_wave_one_repositories_and_the_later_ones_are_named():
    text = _text()
    for name in (github_repos.SOURCE, github_repos.RELEASES, github_repos.LIBRARY,
                 github_repos.TRACKER_ENGINE):
        assert f"`{name.split('/')[1]}`" in text, name
    assert "252 releases and 1000 files" in _flat(text)
    assert "at least 90 days" in _flat(text.replace("**", ""))


def test_the_target_is_a_personal_account_and_releases_stay_public():
    flat = _flat(_text().replace("**", ""))
    assert "personal GitHub account of the company. It is not an organization" in flat
    assert "Source and Releases stay public" in flat
    assert not re.search(r"\bORG\b", flat)  # linux-ok: a regular expression, not a path
    # The reason Releases must stay public: the updater drops its token on a redirect.
    updater = (ROOT / "src/web/release_updates.py").read_text(encoding="utf-8")
    assert "a redirect to storage is followed WITHOUT the token" in updater
    assert "without its token" in flat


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


def test_the_runbook_names_accounts_only_as_old_and_new():
    text = _text()
    assert "OLD" in text and "NEW" in text
    # Account logins stay out of the runbook; it describes roles, not people.
    assert github_repos.SOURCE.split("/")[0].lower() not in text.lower()
    assert not re.search(r"(?<!docs\.)github\.com/(?!NEW/|OLD/)[A-Za-z0-9-]+/", text)
