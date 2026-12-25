"""ACL-1581: static checks of the CI workflows (the Actions budget means they cannot run here).

- superseded PR runs are cancelled, stage/main/master pushes and manual runs never are;
- the test matrix takes its Python versions from the scope job, with a full fallback;
- the installer build/install job stops at 20 minutes and every step limit fits inside.

Concurrency expressions are evaluated by a small GitHub-expression evaluator below, so
the test checks what the YAML really says, not a copy of it.
"""
from pathlib import Path
import ast
import re

import pytest
import yaml

from scripts import acl_ci_reuse as reuse

ROOT = Path(__file__).resolve().parents[1]


def workflow(name):
    return yaml.safe_load((ROOT / ".github/workflows" / name).read_text(encoding="utf-8"))


class _Null:
    """null GitHub: ложь, и любое его свойство — тоже null."""

    def __getattr__(self, key):
        return self

    def __bool__(self):
        return False

    def __eq__(self, other):
        return isinstance(other, _Null)

    __hash__ = object.__hash__

    def __str__(self):
        return ""


NULL = _Null()


class Ctx(dict):
    """Контекст выражения: отсутствующее свойство даёт null, как в GitHub."""

    def __getattr__(self, key):
        value = self.get(key)
        if value is None:
            return NULL
        return Ctx(value) if isinstance(value, dict) else value


def _format(template, *args):
    return re.sub(r"\{(\d+)\}", lambda m: str(args[int(m[1])]), template)


def evaluate(text, github):
    """Подмножество выражений GitHub: свойства github.*, ==, &&, ||, format(), строки."""
    if not isinstance(text, str):
        return text

    def one(expr):
        expr = expr.replace("&&", " and ").replace("||", " or ")
        assert re.fullmatch(r"[\w\s.'(){},=!-]*", expr), expr
        return eval(expr, {"__builtins__": {}}, {"github": Ctx(github), "format": _format})  # noqa: S307

    parts = re.split(r"\$\{\{(.*?)\}\}", text)
    if len(parts) == 3 and parts[0] == parts[2] == "":
        return one(parts[1])
    return "".join(p if i % 2 == 0 else str(one(p)) for i, p in enumerate(parts))


def pr(number, run_id):
    return {"event_name": "pull_request", "ref": f"refs/pull/{number}/merge", "run_id": run_id,
            "event": {"pull_request": {"number": number}}}


def push(branch, run_id):
    return {"event_name": "push", "ref": f"refs/heads/{branch}", "run_id": run_id}


def dispatch(branch, run_id):
    return {"event_name": "workflow_dispatch", "ref": f"refs/heads/{branch}", "run_id": run_id}


def concurrency(name, github):
    block = workflow(name)["concurrency"]
    return evaluate(block["group"], github), evaluate(block["cancel-in-progress"], github)


def cancels(name, earlier, later):
    """Отменит ли запуск ``later`` уже идущий ``earlier`` (или ожидающий в той же группе)."""
    # В одной группе GitHub всегда снимает ожидающий запуск, а при cancel-in-progress — и идущий,
    # поэтому «не отменяет» означает разные группы.
    return concurrency(name, earlier)[0] == concurrency(name, later)[0]


ALL = ["ci.yml", "windows-installer.yml", "tracker-link.yml", "delivery-check.yml"]
PUSHED = ["ci.yml", "windows-installer.yml", "delivery-check.yml"]


@pytest.mark.parametrize("name", ALL)
def test_a_new_push_to_the_same_pr_cancels_the_superseded_run(name):
    group_a, _ = concurrency(name, pr(581, 1))
    group_b, cancel = concurrency(name, pr(581, 2))
    assert group_a == group_b and cancel is True


@pytest.mark.parametrize("name", ALL)
def test_different_prs_never_cancel_each_other(name):
    assert not cancels(name, pr(581, 1), pr(582, 2))


@pytest.mark.parametrize("name", PUSHED)
@pytest.mark.parametrize("branch", ["stage", "main", "master"])
def test_quick_successive_pushes_never_cancel_each_other(name, branch):
    # Два быстрых сквош-мерджа в stage: проверка первой задачи должна дойти до конца.
    assert not cancels(name, push(branch, 100), push(branch, 101))
    assert not cancels(name, push(branch, 100), push(branch, 102))
    _, cancel = concurrency(name, push(branch, 101))
    assert cancel is False


@pytest.mark.parametrize("name", PUSHED)
def test_manual_runs_are_never_cancelled(name):
    assert not cancels(name, dispatch("stage", 7), dispatch("stage", 8))
    assert concurrency(name, dispatch("stage", 8))[1] is False


@pytest.mark.parametrize("name", PUSHED)
def test_a_pr_run_never_cancels_a_push_run(name):
    assert not cancels(name, push("stage", 100), pr(581, 101))
    assert not cancels(name, pr(581, 100), push("stage", 101))


@pytest.mark.parametrize("name", PUSHED)
def test_push_triggers_are_the_permanent_branches(name):
    assert set(workflow(name)[True]["push"]["branches"]) == {"master", "main", "stage"}


def test_tracker_link_runs_only_on_pull_requests():
    assert set(workflow("tracker-link.yml")[True]) == {"pull_request"}


@pytest.mark.parametrize("activity,expected", [
    ("edited", {"tracker-link.yml"}),
    ("synchronize", set(ALL)),
])
def test_pr_metadata_feedback_does_not_restart_candidate_verification(activity, expected):
    # GitHub defaults an absent types filter to opened/synchronize/reopened:
    # https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#pull_request
    defaults = {"opened", "synchronize", "reopened"}
    triggered = set()
    for name in ALL:
        event = workflow(name)[True]["pull_request"] or {}
        if activity in event.get("types", defaults):
            triggered.add(name)
    assert triggered == expected


# --- the Python matrix ------------------------------------------------------------------------------

def test_scope_publishes_the_python_list_and_the_matrix_uses_it():
    ci = workflow("ci.yml")
    assert ci["jobs"]["scope"]["outputs"]["python"] == "${{ steps.scope.outputs.python }}"
    # ACL-1582: список версий из scope получает Linux-задание; Windows — всегда 3.13.
    test = ci["jobs"]["test-linux"]
    assert test["needs"] == "scope"
    # Имена заданий заданы явно (ACL-1582): «linux tests (<py>, <shard>)».
    assert test["name"] == "linux tests (${{ matrix.python-version }}, ${{ matrix.shard }})"
    assert list(test["strategy"]["matrix"]) == ["python-version", "shard"]
    assert test["strategy"]["matrix"]["python-version"].startswith("${{ fromJSON(needs.scope.outputs.python")
    # ACL-3097: шардов шесть (2 vCPU у приватного репозитория); число задано одним местом.
    assert test["strategy"]["matrix"]["shard"] == list(reuse.CI_LINUX_SHARDS)
    assert reuse.CI_LINUX_SHARDS == (1, 2, 3, 4, 5, 6)
    assert test["strategy"]["fail-fast"] is False
    assert ci["jobs"]["test-windows"]["strategy"]["matrix"]["python-version"] == ["3.13"]


def test_required_check_names_are_unchanged():
    assert workflow("ci.yml")["jobs"]["admission"]["name"] == "ACL verification"
    assert workflow("windows-installer.yml")["jobs"]["admission"]["name"] == "Installer verification"
    # Агрегат смотрит на итог всей матрицы каждого задания (ACL-1582: Linux и Windows).
    dumped = yaml.safe_dump(workflow("ci.yml")["jobs"]["admission"], width=1000)
    assert "LINUX_TESTS: ${{ needs.test-linux.result }}" in dumped
    assert "WINDOWS_TESTS: ${{ needs.test-windows.result }}" in dumped


def test_scope_job_runs_the_workflow_checks():
    run = workflow("ci.yml")["jobs"]["scope"]["steps"][-1]["run"]
    assert "tests/test_acl_ci_workflows.py" in run and "--noconftest" in run


# --- the installer build/install job --------------------------------------------------------------

INSTALLER_JOB = "phase-2-packaging-spike"
# p95 и максимум (с) по шагу в 91 зелёном запуске windows-installer.yml
# 2026-10-03..05 (шаги из API заданий, запуски с переиспользованием исключены).
# Только шаги с лимитом; у остальных шагов (set up job, checkout, setup python,
# тест setup, архив, upload, post) нет своего лимита, их суммарные
# значения: p95 = 884 - 787 = 97 с, максимум = 1093 - 892 = 201 с.
# ACL-3090: старый шаг «Test install, launch, repair, and uninstall» (p95 85, max 110)
# разделён на шесть фаз. Доли фаз взяты из двух зелёных логов 2026-12-06 (jobs
# 146048419928 и 146131407845: install ≈15 с, bundle ≈13 с, launcher ≈2,5 с, repair ≈15 с,
# uninstall ≈2,5 с) и отмасштабированы на старые p95/max, суммы остались 85 / 110.
# Новый always-шаг evidence: 5 / 10 с. Пять лишних стартов шагов и новый upload
# подняли «остальные» шаги на 10 / 20 с: 107 / 221. Самый тесный шаг — update-cycle:
# elapsed + limit = 1188 с из 1200, запас 12 с. Лимит задания не поднимать без новых
# замеров: сначала реальные тайминги фаз на PR-прогоне.
INSTALLER_PHASES = [
    ("Installer test 1/6: install", "Install"),
    ("Installer test 2/6: installed bundle start and stop", "Bundle"),
    ("Installer test 3/6: launcher and token protection", "Launcher"),
    ("Installer test 4/6: stop server", "StopServer"),
    ("Installer test 5/6: repair", "Repair"),
    ("Installer test 6/6: uninstall", "Uninstall"),
]
STEP_P95 = {
    "Install runtime and packager": 90,
    "Build previous isolated test package from the candidate source": 232,
    "Build onedir bundle": 78, "Test the packaged executable": 12,
    "Build per-user Windows installer": 164,
    "Installer test 1/6: install": 27,
    "Installer test 2/6: installed bundle start and stop": 23,
    "Installer test 3/6: launcher and token protection": 10,
    "Installer test 4/6: stop server": 3,
    "Installer test 5/6: repair": 17,
    "Installer test 6/6: uninstall": 5,
    "Test real package update, restart, and recovery": 126,
    "Collect installer test evidence": 5,
}
STEP_MAX = {
    "Install runtime and packager": 97,
    "Build previous isolated test package from the candidate source": 252,
    "Build onedir bundle": 104, "Test the packaged executable": 16,
    "Build per-user Windows installer": 176,
    "Installer test 1/6: install": 35,
    "Installer test 2/6: installed bundle start and stop": 30,
    "Installer test 3/6: launcher and token protection": 13,
    "Installer test 4/6: stop server": 4,
    "Installer test 5/6: repair": 22,
    "Installer test 6/6: uninstall": 6,
    "Test real package update, restart, and recovery": 137,
    "Collect installer test evidence": 10,
}
OTHER_STEPS_P95, OTHER_STEPS_MAX = 107, 221
JOB_P95, JOB_MAX = 774, 810
SUM_STEP_P95 = sum(STEP_P95.values()) + OTHER_STEPS_P95  # 899


def installer_job():
    return workflow("windows-installer.yml")["jobs"][INSTALLER_JOB]


def test_installer_build_job_times_out_at_20_minutes():
    job = installer_job()
    assert job["name"] == "Build, install, repair, and uninstall"
    assert job["timeout-minutes"] == 20


def test_data_is_consistent():
    assert SUM_STEP_P95 == 899
    assert sum(STEP_MAX.values()) + OTHER_STEPS_MAX == 1123
    phases = [name for name, _ in INSTALLER_PHASES]
    # The six phases replace the old single step with the same totals (p95 85 s, max 110 s).
    assert sum(STEP_P95[name] for name in phases) == 85
    assert sum(STEP_MAX[name] for name in phases) == 110


def test_job_limit_has_headroom_over_measured_p95():
    limit = installer_job()["timeout-minutes"] * 60
    assert limit >= 1.3 * SUM_STEP_P95
    assert limit >= 1.5 * JOB_P95
    assert limit > JOB_MAX


def test_every_step_limit_has_headroom_and_fits_inside_the_job_limit():
    """Каждый лимит шага не меньше 1.5x его p95, и зависший шаг падает по своему
    лимиту раньше лимита задания (p95 всех шагов до него плюс его лимит)."""
    steps = installer_job()["steps"]
    assert {s["name"] for s in steps if "timeout-minutes" in s} == set(STEP_P95)
    limit = installer_job()["timeout-minutes"] * 60
    elapsed = OTHER_STEPS_P95
    for step in steps:
        minutes = step.get("timeout-minutes")
        if minutes is None:
            continue
        assert minutes * 60 >= 1.5 * STEP_P95[step["name"]], step["name"]
        assert minutes * 60 >= 1.25 * STEP_MAX[step["name"]], step["name"]
        assert elapsed + minutes * 60 <= limit, step["name"]
        elapsed += STEP_P95[step["name"]]
    for step in steps:
        if step.get("shell") == "pwsh" and step["name"] != "Create downloadable archive":  # linux-ok: reads YAML, runs nothing
            assert "timeout-minutes" in step, step["name"]


def wait_timeouts(source):
    """Все .wait(...)-таймауты файла: ключом или позицией; имена — модульные int-константы.

    Всё, что не литерал int и не разрешимая константа, — ошибка (AssertionError)."""
    tree = ast.parse(source)
    constants = {}
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                and isinstance(node.value, ast.Constant) and type(node.value.value) is int):
            constants[node.targets[0].id] = node.value.value
    found = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "wait"):
            continue
        keyword = [k.value for k in node.keywords if k.arg == "timeout"]
        value = keyword[0] if keyword else node.args[0] if node.args else None
        if value is None:
            continue  # wait() без таймаута не используется; ниже проверим, что таймауты найдены
        if isinstance(value, ast.Constant) and type(value.value) is int:
            found.append(value.value)
        elif isinstance(value, ast.Name) and value.id in constants:
            found.append(constants[value.id])
        else:
            raise AssertionError(f"wait timeout at line {node.lineno} is not an int literal or module constant")
    return found, constants


@pytest.mark.parametrize("snippet,expected", [
    ("helper.wait(timeout=900)", [900]),
    ("helper.wait(timeout = 900)", [900]),
    ("helper.wait(900)", [900]),
    ("X = 700\nhelper.wait(timeout=X)\nhelper.wait(X)", [700, 700]),
])
def test_wait_timeouts_reader_sees_every_spelling(snippet, expected):
    assert wait_timeouts(snippet)[0] == expected


@pytest.mark.parametrize("snippet", [
    "helper.wait(timeout=UNKNOWN)", "helper.wait(timeout=2 * 450)", "helper.wait(900.0)", "helper.wait(timeout=t)",
])
def test_wait_timeouts_reader_rejects_unreadable_values(snippet):
    with pytest.raises(AssertionError):
        wait_timeouts(snippet)


def test_update_step_outlives_the_update_cycle_script_wait():
    """test_update_cycle.py ждёт helper до N с и чистит в finally. Шаг должен вместить
    работу до ожидания (макс. зелёный шаг), stop-server (30 с), ожидание и очистку (30 с)."""
    source = (ROOT / "packaging/windows/test_update_cycle.py").read_text(encoding="utf-8")
    waits, constants = wait_timeouts(source)
    assert constants.get("HELPER_WAIT_SECONDS") in waits, "the long wait must use HELPER_WAIT_SECONDS"
    name = "Test real package update, restart, and recovery"
    step = next(s for s in installer_job()["steps"] if s["name"] == name)
    limit_s = step["timeout-minutes"] * 60
    assert limit_s >= STEP_MAX[name] + max(waits) + 60


# --- ACL-1649: no automatic whole-workflow retries ----------------------------------------------------

import re  # noqa: E402

RETRY = re.compile(r"gh\s+run\s+rerun|nick-fields/retry|retry-action|run_attempt\s*<|rerun", re.I)


@pytest.mark.parametrize("name", ["ci.yml", "windows-installer.yml", "release.yml", "tracker-link.yml", "delivery-check.yml",
                                  "verify-published-tag.yml"])
def test_no_workflow_reruns_or_retries_itself(name):
    text = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
    assert not RETRY.search(text), name
    assert "workflow_run" not in workflow(name)[True]          # verification never reruns itself; authorized delivery has its own guarded workflow


def test_the_scope_job_runs_the_chain_tests_too():
    run = workflow("ci.yml")["jobs"]["scope"]["steps"][-1]["run"]
    assert "tests/test_acl_ci_chain.py" in run and "tests/test_acl_ci_minutes.py" in run


def test_delivery_continuation_keeps_product_checkout_and_current_receipt_writer():
    jobs = workflow('complete-delivery.yml')['jobs']
    checkout = lambda name: next(s['with']['ref'] for s in jobs[name]['steps']
                                 if s.get('uses') == 'actions/checkout@v4')
    assert checkout('resolve') == checkout('record') == checkout('resume-receipt') == 'main'
    assert checkout('verify') == '${{ needs.resolve.outputs.merge_sha }}'
    resolve = next(s['run'] for s in jobs['resolve']['steps'] if s.get('id') == 'request')
    assert 'ci-source --repository "$SOURCE_REPO" --ci-run "$CI_RUN" --event-sha "$EVENT_SHA"' in resolve
    assert 'sha=$(git rev-parse HEAD)' not in resolve
    assert 'resolve --repository "$SOURCE_REPO" --merge-sha "$sha" --ci-run "$CI_RUN"' in resolve
    assert jobs['publish']['uses'] == './.github/workflows/release.yml'


# --- ACL-3090: the installer test runs as separate bounded phases with kept evidence -----------------

WINDOWS = ROOT / "packaging/windows"
PHASE_TIMEOUTS = {
    "Install": ["InstallTimeoutSeconds"],
    "Bundle": ["ConsoleCheckTimeoutSeconds"],
    "Launcher": ["LauncherTimeoutSeconds", "SecondLaunchTimeoutSeconds"],
    "StopServer": ["StopServerTimeoutSeconds"],
    "Repair": ["RepairTimeoutSeconds"],
    "Uninstall": ["UninstallTimeoutSeconds"],
}
# A timed-out call prints diagnostics (at most 60 s) and kills its tree (at most 10 s)
# before it throws. Then the cleanup runs past the deadline: the dashboard of
# test_bundle.ps1 gets 1 s to stop, a tree kill (10 s) and 2 s to exit, and the phase
# watchdog 5 s. The step limit must leave room for all of it.
DIAGNOSTICS_BUDGET_SECONDS = 60
TREE_KILL_SECONDS = 10
CLEANUP_SECONDS = 1 + TREE_KILL_SECONDS + 2 + 5
TIMEOUT_REPORT_SECONDS = DIAGNOSTICS_BUDGET_SECONDS + TREE_KILL_SECONDS + CLEANUP_SECONDS  # 88
# Not counted anywhere else: pwsh start, dot-sourcing, the watchdog start, rounding.
START_MARGIN_SECONDS = 20
PHASE_RUN = './packaging/windows/test_installer.ps1 -Version "$env:ACL_PACKAGE_VERSION" -Phase {}'  # linux-ok: reads workflow/script text, runs nothing
EVIDENCE_STEP = "Collect installer test evidence"
EVIDENCE_UPLOAD = "Keep installer test evidence even after failure"


def script_timeouts(name):
    text = (WINDOWS / name).read_text(encoding="utf-8")
    return {key: int(value) for key, value in re.findall(r"^\$(\w+TimeoutSeconds)\s*=\s*(\d+)\s*$", text, re.M)}


def step_named(steps, name):
    matches = [s for s in steps if s.get("name") == name]
    assert len(matches) == 1, name
    return matches[0]


def test_installer_phases_are_separate_timed_steps_in_order():
    steps = installer_job()["steps"]
    names = [s["name"] for s in steps]
    assert "Test install, launch, repair, and uninstall" not in names
    first = names.index(INSTALLER_PHASES[0][0])
    assert names[first:first + len(INSTALLER_PHASES)] == [name for name, _ in INSTALLER_PHASES]
    assert names[first - 1] == "Build per-user Windows installer"
    assert names[first + len(INSTALLER_PHASES)] == "Test real package update, restart, and recovery"
    for name, phase in INSTALLER_PHASES:
        step = step_named(steps, name)
        assert step["shell"] == "pwsh"  # linux-ok: reads workflow/script text, runs nothing
        assert step["run"].strip() == PHASE_RUN.format(phase)
        assert "if" not in step, name  # a failed phase skips the later ones


def test_installer_evidence_is_uploaded_even_after_failure():
    steps = installer_job()["steps"]
    names = [s["name"] for s in steps]
    collect, upload = step_named(steps, EVIDENCE_STEP), step_named(steps, EVIDENCE_UPLOAD)
    assert names.index(EVIDENCE_STEP) == names.index("Test real package update, restart, and recovery") + 1
    assert names.index(EVIDENCE_UPLOAD) == names.index(EVIDENCE_STEP) + 1
    assert names.index(EVIDENCE_UPLOAD) < names.index("Keep update and recovery evidence even after failure")
    assert collect["if"] == "always()" and upload["if"] == "always()"
    assert collect["shell"] == "pwsh" and collect["timeout-minutes"] == 2  # linux-ok: reads workflow/script text, runs nothing
    assert collect["run"].strip() == "./packaging/windows/installer_test_evidence.ps1"  # linux-ok: reads workflow/script text, runs nothing
    assert upload["uses"] == "actions/upload-artifact@v4"
    # A re-run attempt uploads under its own name instead of clashing with the first one.
    assert upload["with"]["name"] == "ACL-installer-test-logs-${{ github.run_number }}-${{ github.run_attempt }}"
    assert upload["with"]["path"] == "packaging/windows/.artifacts/installer-test-logs/"
    assert upload["with"]["if-no-files-found"] == "warn"


def test_step_limits_cover_script_timeouts():
    timeouts = script_timeouts("test_installer.ps1")  # linux-ok: reads workflow/script text, runs nothing
    assert set(timeouts) == {key for keys in PHASE_TIMEOUTS.values() for key in keys}
    steps = installer_job()["steps"]
    for name, phase in INSTALLER_PHASES:
        longest = max(timeouts[key] for key in PHASE_TIMEOUTS[phase])
        assert step_named(steps, name)["timeout-minutes"] * 60 >= longest + TIMEOUT_REPORT_SECONDS, name
    # test_bundle.ps1 runs alone in «Test the packaged executable» and inside the Bundle phase.
    bundle = script_timeouts("test_bundle.ps1")  # linux-ok: reads workflow/script text, runs nothing
    assert set(bundle) == {"CheckTimeoutSeconds", "StopTimeoutSeconds"}
    for steps_of in (steps, release_steps()):
        limit = step_named(steps_of, "Test the packaged executable")["timeout-minutes"] * 60
        assert limit >= bundle["CheckTimeoutSeconds"] + TIMEOUT_REPORT_SECONDS
    assert step_named(steps, INSTALLER_PHASES[1][0])["timeout-minutes"] * 60 >= (
        bundle["CheckTimeoutSeconds"] + TIMEOUT_REPORT_SECONDS)


def test_phase_budgets_stop_every_call_before_the_step_limit():
    """However many bounded calls a phase makes, they stop at its budget, and the budget
    leaves the timeout report room inside the step limit."""
    text = (WINDOWS / "test_installer.ps1").read_text(encoding="utf-8")  # linux-ok: reads script text, runs nothing
    block = re.search(r"\$PhaseBudgetSeconds = @\{(.*?)\}", text, re.S).group(1)
    budgets = {key: int(value) for key, value in re.findall(r"(\w+) = (\d+)", block)}
    assert set(budgets) == {phase for _, phase in INSTALLER_PHASES}
    steps = installer_job()["steps"]
    for name, phase in INSTALLER_PHASES:
        limit = step_named(steps, name)["timeout-minutes"] * 60
        assert budgets[phase] + TIMEOUT_REPORT_SECONDS + START_MARGIN_SECONDS <= limit, name
        assert budgets[phase] >= 2 * STEP_MAX[name], name  # a normal slow run is never cut
    assert "Set-InstallerTestDeadline $PhaseBudgetSeconds[$Name]" in text
    bundle = (WINDOWS / "test_bundle.ps1").read_text(encoding="utf-8")  # linux-ok: reads script text, runs nothing
    standalone = int(re.search(r"^\$StandaloneBudgetSeconds = (\d+)", bundle, re.M).group(1))
    for steps_of in (steps, release_steps()):
        limit = step_named(steps_of, "Test the packaged executable")["timeout-minutes"] * 60
        assert standalone + TIMEOUT_REPORT_SECONDS + START_MARGIN_SECONDS <= limit
    assert standalone >= 2 * STEP_MAX["Test the packaged executable"]


def test_timeout_report_costs_match_the_helper():
    """The report costs counted above are the helper's real limits."""
    common = (WINDOWS / "installer_test_common.ps1").read_text(encoding="utf-8")  # linux-ok: reads script text, runs nothing
    diagnostics = braced_block(common, "function Write-InstallerDiagnostics")
    assert f"[int]$BudgetSeconds = {DIAGNOSTICS_BUDGET_SECONDS}" in diagnostics
    assert f"[int]$WaitSeconds = {TREE_KILL_SECONDS}" in braced_block(common, "function Stop-ProcessTree")
    # A section starts only when its timeout plus its kill (5 s Kill wait and a tree
    # kill) still fit the budget, so a hung last section cannot overrun it.
    assert re.search(r"^\$SectionKillSeconds = (\d+)$", common, re.M).group(1) == str(5 + TREE_KILL_SECONDS)
    assert "$Section.WaitForExit(5000)" in braced_block(common, "function Invoke-DiagnosticSection")
    assert "$Left = [int][Math]::Floor($BudgetSeconds - $Clock.Elapsed.TotalSeconds) - $SectionKillSeconds" in diagnostics
    assert "-TimeoutSeconds ([int][Math]::Min(15, $Left))" in diagnostics
    bounded = braced_block(common, "function Invoke-BoundedProcess")
    assert "Write-InstallerDiagnostics -Reason" in bounded and "-BudgetSeconds" not in bounded
    assert "Stop-ProcessTree -ProcessId $Process.Id\n" in bounded  # the default 10 s wait
    # The deadline is read before the start: a bad value fails before anything runs.
    assert bounded.index("$Wait = Get-BoundedTimeoutSeconds $TimeoutSeconds") < bounded.index("Start-Process @Start")
    bundle = (WINDOWS / "test_bundle.ps1").read_text(encoding="utf-8")  # linux-ok: reads script text, runs nothing
    cleanup = bundle[bundle.index("finally {"):]
    assert "$StopSeconds = Get-BoundedTimeoutSeconds $StopTimeoutSeconds" in cleanup
    assert "Stop-ProcessTree -ProcessId $Process.Id\n            [void]$Process.WaitForExit(2000)" in cleanup
    watchdog = braced_block(common, "function Stop-InstallerWatchdog")
    assert "WaitForExit(5000)" in watchdog


@pytest.mark.parametrize("name", ["test_installer.ps1", "test_bundle.ps1"])  # linux-ok: reads script text, runs nothing
def test_loops_and_rest_calls_stop_at_the_deadline(name):
    """Waits outside Invoke-BoundedProcess are clamped to the phase deadline too."""
    text = (WINDOWS / name).read_text(encoding="utf-8")
    clamped = set(re.findall(r"^\s*\$(\w+) = Get-BoundedTimeoutSeconds\b", text, re.M))
    for value in re.findall(r"-TimeoutSec (\S+)", text):
        # The one exception: a 2 s health probe inside the clamped health loop.
        assert value == "(Get-BoundedTimeoutSeconds" or (name == "test_bundle.ps1" and value == "2"), value  # linux-ok: reads script text, runs nothing
    if name == "test_bundle.ps1":  # linux-ok: reads script text, runs nothing
        assert text.count("-TimeoutSec 2") == 1
        loop = text[text.index("$Deadline = (Get-Date).AddSeconds($HealthSeconds)"):text.index("if (-not $Healthy)")]
        assert "-TimeoutSec 2" in loop and "} while ((Get-Date) -lt $Deadline)" in loop
    seconds = re.findall(r"\.AddSeconds\((.*)\)\s*$", text, re.M)
    assert seconds, name
    for value in seconds:
        assert value.startswith("(Get-BoundedTimeoutSeconds ") or value.lstrip("$") in clamped, value
    for value in re.findall(r"\.WaitForExit\(([^)]*)\)", text):
        assert value == "2000" or re.fullmatch(r"\$(\w+) \* 1000", value).group(1) in clamped, value
    # Counted loops with their own fixed limit were the old way of waiting; they ignore the deadline.
    assert not re.search(r"for \(\$\w+ = 0; \$\w+ -lt \d+ -and", text)


def test_phase_deadlines_are_set_only_where_they_belong():
    text = (WINDOWS / "test_installer.ps1").read_text(encoding="utf-8")  # linux-ok: reads script text, runs nothing
    assert re.findall(r"Set-InstallerTestDeadline (\S+)", text) == ["$PhaseBudgetSeconds[$Name]", "0"]
    phase = braced_block(text, "function Invoke-Phase(")
    assert phase.index("Set-InstallerTestDeadline $PhaseBudgetSeconds[$Name]") < phase.index("try {")
    assert "Set-InstallerTestDeadline 0" in braced_block(phase, "finally")
    bundle = (WINDOWS / "test_bundle.ps1").read_text(encoding="utf-8")  # linux-ok: reads script text, runs nothing
    # Inside the Bundle phase the phase deadline rules; only a standalone run sets its own.
    assert re.findall(r"^(.*)Set-InstallerTestDeadline (\S+)", bundle, re.M) == [
        ("if ($OwnDeadline) { ", "$StandaloneBudgetSeconds"), ("    if ($OwnDeadline) { ", "0")]
    assert "$OwnDeadline = -not $env:ACL_INSTALLER_TEST_DEADLINE" in bundle


def test_a_leftover_dashboard_never_passes():
    bundle = (WINDOWS / "test_bundle.ps1").read_text(encoding="utf-8")  # linux-ok: reads script text, runs nothing
    # A dashboard from an earlier run would answer /health for this one.
    assert bundle.index("if (Test-LocalPortListening $Port) {") < bundle.index("$Process = Start-Process")
    assert re.search(r"if \(Test-LocalPortListening \$Port\) \{\s*throw ", bundle)
    # One that survives the stop and the tree kill fails the run, after the cleanup.
    finally_block = braced_block(bundle, "finally")
    assert "$StillRunning = -not $Process.HasExited" in finally_block
    assert "throw" not in finally_block
    tail = bundle[bundle.index(finally_block) + len(finally_block):]
    assert re.fullmatch(r"\s*if \(\$StillRunning\) \{\s*throw \"ACL dashboard \(process \$\(\$Process\.Id\)\) or its port "
                        r"\$Port is still in use after stop and tree kill\.\"\s*\}\s*", tail)
    # A child that kept the port counts as a survivor too.
    assert "elseif (Test-LocalPortListening $Port) {\n            $StillRunning = $true" in finally_block.replace("\r\n", "\n")
    installer = (WINDOWS / "test_installer.ps1").read_text(encoding="utf-8")  # linux-ok: reads script text, runs nothing
    stop = braced_block(installer, "function Invoke-StopServerPhase")
    assert "while (Test-LocalPortListening 9090) {" in stop and "throw " in stop


def test_every_phase_has_its_function_in_order():
    text = (WINDOWS / "test_installer.ps1").read_text(encoding="utf-8")  # linux-ok: reads script text, runs nothing
    order = re.search(r"^\$Phases = @\((.*?)\)", text, re.M).group(1)
    assert re.findall(r'"(\w+)"', order) == [phase for _, phase in INSTALLER_PHASES]
    for _, phase in INSTALLER_PHASES:
        assert f"function Invoke-{phase}Phase {{" in text, phase

@pytest.mark.parametrize("name", ["test_installer.ps1", "test_bundle.ps1"])  # linux-ok: reads workflow/script text, runs nothing
def test_installer_scripts_have_no_unbounded_waits(name):
    text = (WINDOWS / name).read_text(encoding="utf-8")
    assert not re.search(r"-Wait\b", text)  # linux-ok: reads workflow/script text, runs nothing
    assert not re.search(r"WaitForExit\(\s*\)", text)
    assert not re.search(r"&\s*\$(ConsoleExecutable|GuiExecutable|Executable|Encoders|Uninstaller|InstallerPath)", text)
    assert ". (Join-Path $PSScriptRoot \"installer_test_common.ps1\")" in text  # linux-ok: reads workflow/script text, runs nothing


def test_installer_test_phases_and_offline_update_channel():
    text = (WINDOWS / "test_installer.ps1").read_text(encoding="utf-8")  # linux-ok: reads workflow/script text, runs nothing
    assert re.search(r"\[ValidateSet\(\s*\"Install\",\s*\"Bundle\",\s*\"Launcher\",\s*\"StopServer\",\s*\"Repair\","
                     r"\s*\"Uninstall\",\s*\"All\"\s*\)\]\s*\[string\]\$Phase\s*=\s*\"All\"", text)
    # As in test_bundle.ps1: whitespace overrides a release build's embedded update channel.
    assert '$env:ACL_RELEASES_REPO = " "' in text and '$env:ACL_UPDATE_TOKEN = " "' in text


def braced_block(text, head):
    """The text of the {...} block that follows ``head``."""
    start = text.index("{", text.index(head))
    depth = 0
    for index in range(start, len(text)):
        depth += {"{": 1, "}": -1}.get(text[index], 0)
        if depth == 0:
            return text[start:index + 1]
    raise AssertionError(f"unclosed block after {head}")


def test_evidence_copies_only_logs():
    text = (WINDOWS / "installer_test_evidence.ps1").read_text(encoding="utf-8")  # linux-ok: reads workflow/script text, runs nothing
    copies = re.findall(r"Copy-Item\b[^\n]*", text)
    assert len(copies) == 1
    assert '$MachineLogs = Join-Path $env:LOCALAPPDATA "ACL\\logs"' in text  # linux-ok: reads workflow/script text, runs nothing
    assert "-Path (Join-Path $MachineLogs" in copies[0]
    # The copy happens only where the build has no update token (the PR installer workflow).
    assert copies[0] in braced_block(text, 'if ($env:ACL_EVIDENCE_COPY_MACHINE_LOGS -eq "1")')
    for forbidden in ("_internal", ".build", "Programs\\ACL\\versions", "Programs/ACL/versions", "Get-ChildItem env:",  # linux-ok: reads workflow/script text, runs nothing
                      "Get-ChildItem Env:", "dir env:"):
        assert forbidden not in text, forbidden
    common = (WINDOWS / "installer_test_common.ps1").read_text(encoding="utf-8")  # linux-ok: reads workflow/script text, runs nothing
    assert "Get-ChildItem env:" not in common and "Get-ChildItem Env:" not in common
    assert "Environment" not in re.sub(r"\[Environment\]::(GetFolderPath|ProcessorCount)", "", common)


def test_machine_logs_are_copied_only_by_the_pr_installer_workflow():
    assert installer_job()["env"]["ACL_EVIDENCE_COPY_MACHINE_LOGS"] == "1"
    assert "ACL_EVIDENCE_COPY_MACHINE_LOGS" not in (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")


# --- ACL-3090: release.yml runs the same phases, with a fallback for tags made before them ----------

LEGACY_STEP = "Installer test (tag before ACL-3090): install, launch, repair, and uninstall"
DETECT_STEP = "Detect installer test layout"


def release_steps():
    return workflow("release.yml")["jobs"]["publish"]["steps"]


def test_release_installer_phases_match_the_installer_workflow():
    release, installer = release_steps(), installer_job()["steps"]
    names = [s["name"] for s in release]
    assert "Test install, launch, repair, and uninstall" not in names
    start = names.index(DETECT_STEP)
    assert names[start - 1] == "Build per-user Windows installer"
    assert names[start + 1:start + 1 + len(INSTALLER_PHASES)] == [name for name, _ in INSTALLER_PHASES]
    assert names[start + 1 + len(INSTALLER_PHASES)] == LEGACY_STEP
    assert names[start + 2 + len(INSTALLER_PHASES)] == "Describe the release"
    for name, _ in INSTALLER_PHASES:
        ours, theirs = step_named(release, name), step_named(installer, name)
        for key in ("run", "shell", "timeout-minutes"):
            assert ours[key] == theirs[key], (name, key)
    assert step_named(release, "Test the packaged executable")["timeout-minutes"] == 3


def test_release_falls_back_for_tags_without_phases():
    release = release_steps()
    detect = step_named(release, DETECT_STEP)
    assert detect["shell"] == "pwsh" and detect["timeout-minutes"] == 1  # linux-ok: reads workflow/script text, runs nothing
    assert "Get-Command ./packaging/windows/test_installer.ps1 -ErrorAction Stop" in detect["run"]  # linux-ok: reads workflow/script text, runs nothing
    assert ".Parameters.ContainsKey('Phase')" in detect["run"]
    # A failed detection is visible (a warning) and falls back to the whole test.
    catch = next(line for line in detect["run"].splitlines() if line.strip().startswith("catch {"))
    assert 'Write-Host "::warning::' in catch and catch.rstrip().endswith("$phased = $false }")
    assert "Installer test runs as separate phases: $phased" in detect["run"]
    assert '"ACL_INSTALLER_TEST_PHASES=$($phased.ToString().ToLower())" | Out-File -Append $env:GITHUB_ENV' in detect["run"]
    for name, _ in INSTALLER_PHASES:
        assert step_named(release, name)["if"] == "env.ACL_INSTALLER_TEST_PHASES == 'true'", name
    legacy = step_named(release, LEGACY_STEP)
    assert legacy["if"] == "env.ACL_INSTALLER_TEST_PHASES != 'true'"
    assert legacy["timeout-minutes"] == 10 and legacy["shell"] == "pwsh"  # linux-ok: reads workflow/script text, runs nothing
    assert legacy["run"].strip() == './packaging/windows/test_installer.ps1 -Version "$env:ACL_PACKAGE_VERSION"'  # linux-ok: reads workflow/script text, runs nothing
    evidence = step_named(release, EVIDENCE_STEP)
    assert evidence["if"] == "always()" and evidence["timeout-minutes"] == 2 and evidence["shell"] == "pwsh"  # linux-ok: reads workflow/script text, runs nothing
    assert "if (Test-Path ./packaging/windows/installer_test_evidence.ps1)" in evidence["run"]  # linux-ok: reads workflow/script text, runs nothing
    assert "./packaging/windows/installer_test_evidence.ps1" in evidence["run"]  # linux-ok: reads workflow/script text, runs nothing


def test_release_keeps_installer_logs_after_failure():
    release = release_steps()
    names = [s["name"] for s in release]
    assert names.index(EVIDENCE_STEP) == names.index("Keep test logs") - 1
    keep = step_named(release, "Keep test logs")
    assert keep["if"] == "always()"
    assert "packaging/windows/.artifacts/installer-test-logs/" in keep["with"]["path"]
    assert keep["with"]["name"] == "acl-release-logs-${{ github.run_number }}"


# --- ACL-3194: full history without old file contents ------------------------------------------------

@pytest.mark.parametrize("name,minimum", [("ci.yml", 5), ("windows-installer.yml", 3)])
def test_every_full_history_checkout_is_blobless(name, minimum):
    # fetch-depth 0 keeps commits and tags (flow_version, merge-base); blob:none skips old file
    # contents, which git fetches on demand. It saves 1-2 min of checkout per job (ACL-3194).
    # Every checkout in these workflows needs history, so a shallow one is a regression too.
    checkouts = [(job_id, step) for job_id, job in workflow(name)["jobs"].items()
                 for step in job.get("steps", [])
                 if str(step.get("uses", "")).startswith("actions/checkout@")]
    assert len(checkouts) >= minimum, f"{name}: only {len(checkouts)} checkouts found"
    for job_id, step in checkouts:
        options = step.get("with") or {}
        assert options.get("fetch-depth") == 0, f"{name}:{job_id} checkout lost full history"
        assert options.get("filter") == "blob:none", f"{name}:{job_id} checkout is not blobless"
