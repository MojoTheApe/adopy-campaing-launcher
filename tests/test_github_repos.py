"""ACL-3138: one place for the project's GitHub owner/repo names.

`src/github_repos.py` holds the names; Python callers read them from there and
the standalone files (the installers, the Cloudflare workers) keep one literal
each, bound to the module by the tests below. After a rename the install script
and the release-tag gate still accept the previous name, so an old clone keeps
updating and old release tags still link valid CI runs.
"""
from __future__ import annotations

import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src import github_repos  # noqa: E402
from src.web import acl_update  # noqa: E402
from scripts import acl_update_gate as gate  # noqa: E402

# Today's values. A rename changes them on purpose (ACL-3192: MojoTheApe -> maragents).
TODAY = {
    "SOURCE": "maragents/adopy-campaing-launcher",
    "RELEASES": "MojoTheApe/acl-releases",
    "LIBRARY": "MojoTheApe/acl-lib",
    "TRACKER_ENGINE": "MojoTheApe/task-tracker",
}
NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?/[A-Za-z0-9._-]+")
# The real previous name of the source repository (ACL-3192).
FORMER = "MojoTheApe/adopy-campaing-launcher"
# A renamed owner for the "previous name" cases; not a real account.
PREVIOUS = "OldOwnerExample/adopy-campaing-launcher"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*_a, **_kw):
        raise AssertionError("ACL-3138 tests must not touch the network")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)


@pytest.fixture
def renamed(monkeypatch):
    """The project after a rename: the old name is a previous source."""
    monkeypatch.setattr(github_repos, "PREVIOUS_SOURCES", (PREVIOUS,))


def _text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


# ── 1. the module: today's values, right shape ──────────────────────────

def test_defaults_are_todays_names():
    assert {key: getattr(github_repos, key) for key in TODAY} == TODAY
    assert github_repos.PREVIOUS_SOURCES == (FORMER,)


def test_every_name_is_owner_slash_repo():
    for value in (github_repos.SOURCE, github_repos.RELEASES, github_repos.LIBRARY,
                  github_repos.TRACKER_ENGINE, *github_repos.PREVIOUS_SOURCES):
        assert NAME.fullmatch(value), value
    assert isinstance(github_repos.PREVIOUS_SOURCES, tuple)


def test_accepted_sources_is_current_first_then_previous(renamed):
    assert github_repos.accepted_sources() == (github_repos.SOURCE, PREVIOUS)


def test_python_callers_read_the_module():
    from src.analysis_agent import team_library
    from scripts import (acl_adoption, acl_batch, acl_board, acl_ci_minutes,
                         acl_complete_delivery, acl_release_check)

    assert acl_update.PROJECT_REPO == github_repos.SOURCE
    assert acl_update.RELEASES_REPO == github_repos.RELEASES
    assert gate.RELEASE_REPO == github_repos.SOURCE
    assert team_library.DEFAULT_REPO == github_repos.LIBRARY
    assert acl_adoption.REPOSITORY == github_repos.SOURCE
    assert acl_batch.REPOSITORY == github_repos.SOURCE
    assert acl_ci_minutes.DEFAULT_REPO == github_repos.SOURCE
    assert acl_complete_delivery.REPOSITORY == github_repos.SOURCE
    assert acl_release_check._REPO == github_repos.SOURCE


def test_board_url_defaults_to_the_source_and_keeps_its_override(monkeypatch):
    import importlib

    from scripts import acl_board

    try:
        monkeypatch.delenv("ACL_REPO_URL", raising=False)
        assert importlib.reload(acl_board).REPO_URL == "https://github.com/" + github_repos.SOURCE
        monkeypatch.setenv("ACL_REPO_URL", "https://git.example.com/team/acl/")
        assert importlib.reload(acl_board).REPO_URL == "https://git.example.com/team/acl"
    finally:
        monkeypatch.delenv("ACL_REPO_URL", raising=False)
        importlib.reload(acl_board)


@pytest.mark.parametrize("script,name", [
    ("acl_complete_delivery.py", "REPOSITORY"),
    ("acl_release_check.py", "_REPO"), ("acl_update_gate.py", "RELEASE_REPO"), ("acl_board.py", "REPO_URL"),
])
def test_scripts_find_the_module_when_run_directly(tmp_path, script, name):
    # Workflows run `python scripts/<x>.py`: only the scripts dir is on sys.path,
    # not the repository root. The script's own path setup must find src/.
    path = ROOT / "scripts" / script
    probe = (f"import runpy, sys\nsys.path[:] = [p for p in sys.path if p not in ('', {str(ROOT)!r})]\n"
             f"sys.path.insert(0, {str(path.parent)!r})\n"
             f"print(runpy.run_path({str(path)!r}, run_name='probe')[{name!r}])\n")
    env = {k: v for k, v in __import__("os").environ.items() if k not in ("PYTHONPATH", "ACL_REPO_URL")}
    result = subprocess.run([sys.executable, "-s", "-c", probe], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().endswith(github_repos.SOURCE)


def test_process_settings_name_the_same_source():
    # Read by the tracker CI gate and delivery: a rename must change them together.
    import json

    config = json.loads((ROOT / "tracker/config.json").read_text(encoding="utf-8"))
    delivery = json.loads((ROOT / "delivery.json").read_text(encoding="utf-8"))
    assert config["project"]["repository"] == github_repos.SOURCE
    assert delivery["project"]["repository"] == "https://github.com/" + github_repos.SOURCE


@pytest.mark.parametrize("setting,expected", [
    ("", TODAY["LIBRARY"]), ("   ", TODAY["LIBRARY"]), ("TeamExample/lib", "TeamExample/lib")])
def test_library_setting_keeps_its_precedence(monkeypatch, setting, expected):
    from src.analysis_agent import team_library

    monkeypatch.setattr(team_library, "_backend_override", None)
    monkeypatch.setenv("ACL_LIBRARY_REPO", setting)
    monkeypatch.setenv("ACL_LIBRARY_TOKEN", "test-token")
    monkeypatch.delenv("ACL_LIBRARY_BRANCH", raising=False)
    assert team_library.backend().repo == expected


# ── 3. the release badge finds the project remote by exact name ─────────

def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    _git(tmp_path, "init", "-q")
    monkeypatch.setattr(acl_update, "_ROOT", tmp_path)
    return tmp_path


def _remote_for(checkout: Path, url: str) -> str:
    _git(checkout, "remote", "add", "work", url)
    return acl_update._project_remote()


@pytest.mark.parametrize("name", [TODAY["SOURCE"], PREVIOUS])
@pytest.mark.parametrize("form", [
    "https://github.com/{}", "https://github.com/{}.git", "https://github.com/{}/",
    "git@github.com:{}", "git@github.com:{}.git", "ssh://git@github.com/{}.git",
    "https://someone@github.com/{}.git", "ssh://git@ssh.github.com:443/{}.git", "ssh://git@github.com:22/{}",
])
def test_current_and_previous_names_are_the_project_remote(renamed, checkout, name, form):
    assert _remote_for(checkout, form.format(name)) == "work"


def test_the_remote_match_ignores_case(checkout):
    assert _remote_for(checkout, "https://github.com/" + TODAY["SOURCE"].upper() + ".git") == "work"


@pytest.mark.parametrize("url", [
    "https://github.com/x" + TODAY["SOURCE"],              # another owner whose name ends the same
    "https://github.com/x" + TODAY["SOURCE"] + ".git",
    "git@github.com:x" + TODAY["SOURCE"] + ".git",
    "https://git.example.com/" + TODAY["SOURCE"] + ".git",  # not GitHub
    "https://github.com/" + TODAY["SOURCE"] + "-fork.git",
    "https://someone@git.example.com/" + TODAY["SOURCE"] + ".git",
    "https://github.com.example.com/" + TODAY["SOURCE"] + ".git",
    "https://github.com/ThirdOwnerExample/adopy-campaing-launcher.git",
    "https://github.com/x" + FORMER + ".git",
    "https://github.com/" + FORMER + "-fork.git",
    "https://git.example.com/" + FORMER + ".git",
])
def test_other_repositories_are_not_the_project_remote(renamed, checkout, url):
    assert _remote_for(checkout, url) == ""


@pytest.mark.parametrize("url", ["https://github.com/{}.git", "https://github.com/{}", "git@github.com:{}.git"])
def test_a_clone_made_before_the_transfer_is_still_the_project(checkout, url):
    # ACL-3192, no patched names: an origin that was never re-pointed.
    assert _remote_for(checkout, url.format(FORMER)) == "work"


def test_without_a_rename_the_previous_name_is_not_accepted(checkout):
    assert _remote_for(checkout, "https://github.com/" + PREVIOUS + ".git") == ""


# ── 3b. release tags made under the previous name still link CI runs ───

CANDIDATE = "b" * 40


def _annotation(body: str) -> str:
    return f"object {CANDIDATE}\ntype commit\ntag acl-release-2026-09-01\n\n{body}\n"


def _gate_with(monkeypatch, annotation: str, repository: dict | None = None) -> list[str]:
    repository = {"full_name": gate.RELEASE_REPO} if repository is None else repository

    def fake_out(*args):
        if args[:2] == ("rev-parse", f"{gate.STABLE_REF}^{{commit}}"):
            return CANDIDATE
        if args[:2] == ("rev-parse", "HEAD"):
            return "a" * 40
        if args[:2] == ("tag", "--points-at"):
            return "acl-release-2026-09-01"
        if args[:2] == ("cat-file", "-t"):
            return "tag"
        if args[:2] == ("cat-file", "-p"):
            return annotation
        return ""

    asked: list[str] = []

    def fake_fetch(run_id):
        asked.append(run_id)
        return {"id": int(run_id), "repository": repository,
                "path": gate.CI_WORKFLOW_PATH, "head_sha": CANDIDATE, "head_branch": "main",
                "event": "push", "status": "completed", "conclusion": "success"}

    monkeypatch.setattr(gate, "_out", fake_out)
    monkeypatch.setattr(gate, "_run", lambda *a: subprocess.CompletedProcess(a, 0, "", ""))
    monkeypatch.setattr(gate, "fetch_run", fake_fetch)
    monkeypatch.setattr(gate, "report_unverified", lambda *a: None)
    return asked


def test_a_tag_linking_a_run_under_the_previous_name_is_verified(renamed, monkeypatch):
    asked = _gate_with(monkeypatch, _annotation(
        f"CI success https://github.com/{PREVIOUS}/actions/runs/12345"))
    ok, detail = gate.validate_candidate("origin/main")
    assert ok is True, detail
    assert asked == ["12345"]


@pytest.mark.parametrize("answer,verified", [
    ({"id": 1346243985, "full_name": TODAY["SOURCE"]}, True),  # GitHub's answer after the transfer
    ({"id": 999, "full_name": "ThirdOwnerExample/adopy-campaing-launcher"}, False),
])
def test_a_tag_made_before_the_transfer_still_verifies(monkeypatch, answer, verified):
    # ACL-3192, no patched names: the tag links the run under the old owner.
    asked = _gate_with(monkeypatch, _annotation(
        f"CI success https://github.com/{FORMER}/actions/runs/12345"), answer)
    ok, detail = gate.validate_candidate("origin/main")
    assert ok is verified and asked == ["12345"], detail


def test_a_tag_linking_the_current_name_is_verified(renamed, monkeypatch):
    asked = _gate_with(monkeypatch, _annotation(
        f"CI success https://github.com/{gate.RELEASE_REPO}/actions/runs/777"))
    ok, detail = gate.validate_candidate("origin/main")
    assert ok is True, detail
    assert asked == ["777"]


@pytest.mark.parametrize("link", [
    "https://github.com/ThirdOwnerExample/another-repository/actions/runs/12345",
    "https://github.com/" + TODAY["SOURCE"] + "-fork/actions/runs/12345",
])
def test_a_tag_linking_another_repository_name_is_not_asked_about(renamed, monkeypatch, link):
    asked = _gate_with(monkeypatch, _annotation(f"CI success {link}"))
    ok, detail = gate.validate_candidate("origin/main")
    assert ok is False
    assert asked == []
    assert "another repository's CI run" in detail


# ACL-3191 (G1): after a transfer new tags link runs under the new owner, which a
# clone without the flip does not know yet. Any owner of the same repository name is
# looked up; the API answer decides by repository id or an accepted name.
ORG_SOURCE = "NewOrgExample/adopy-campaing-launcher"
OURS_MOVED = {"id": 1346243985, "full_name": ORG_SOURCE}


@pytest.mark.parametrize("owner", ["NewOrgExample", "ThirdOwnerExample", "x" + TODAY["SOURCE"].split("/")[0]])
def test_a_tag_linking_any_owner_of_our_repository_name_is_asked_and_our_id_verifies(monkeypatch, owner):
    asked = _gate_with(monkeypatch, _annotation(
        f"CI success https://github.com/{owner}/adopy-campaing-launcher/actions/runs/12345"), OURS_MOVED)
    ok, detail = gate.validate_candidate("origin/main")
    assert ok is True, detail
    assert asked == ["12345"]


@pytest.mark.parametrize("repository", [
    {"id": 999, "full_name": ORG_SOURCE},
    {"id": 999, "full_name": "ThirdOwnerExample/adopy-campaing-launcher"},
    {"full_name": "ThirdOwnerExample/adopy-campaing-launcher"},
])
def test_a_run_of_another_repository_under_any_owner_is_rejected(monkeypatch, repository):
    asked = _gate_with(monkeypatch, _annotation(
        f"CI success https://github.com/{ORG_SOURCE}/actions/runs/12345"), repository)
    ok, detail = gate.validate_candidate("origin/main")
    assert ok is False and asked == ["12345"]
    assert "does not belong to the ACL source repository" in detail


def test_without_a_rename_a_previous_owner_link_is_asked_and_the_api_decides(monkeypatch):
    asked = _gate_with(monkeypatch, _annotation(
        f"CI success https://github.com/{PREVIOUS}/actions/runs/12345"))
    ok, detail = gate.validate_candidate("origin/main")
    assert ok is True and asked == ["12345"], detail


# ACL-3191: identity by repository id, names as accepted aliases.
@pytest.mark.parametrize("repository,ours", [
    ({"id": 1346243985, "full_name": ORG_SOURCE}, True),  # moved: id decides
    ({"full_name": TODAY["SOURCE"]}, True),  # no id: an accepted name
    ({"id": 1346243985, "full_name": TODAY["SOURCE"].upper()}, True),
    ({"id": 999, "full_name": TODAY["SOURCE"].lower()}, True),  # today's runs: our name
    ({"id": 999, "full_name": ORG_SOURCE}, False),
    ({"id": "1346243985", "full_name": ORG_SOURCE}, False),  # the API's id is a number
    ({"id": True, "full_name": ORG_SOURCE}, False),
    ({"full_name": "x" + TODAY["SOURCE"]}, False),
    ({"full_name": TODAY["SOURCE"] + "-fork"}, False),
    ({}, False),
])
def test_a_repository_is_ours_by_id_or_an_accepted_name(repository, ours):
    assert github_repos.is_source(repository) is ours
    run = {"id": 7, "repository": repository, "path": gate.CI_WORKFLOW_PATH, "head_sha": CANDIDATE,
           "head_branch": "main", "event": "push", "status": "completed", "conclusion": "success"}
    assert (gate.ci_run_problem(run, "7", CANDIDATE) == "") is ours


def test_a_previous_name_is_ours_only_after_a_rename(monkeypatch):
    assert not github_repos.is_source({"id": 999, "full_name": PREVIOUS})
    monkeypatch.setattr(github_repos, "PREVIOUS_SOURCES", (PREVIOUS,))
    assert github_repos.is_source({"id": 999, "full_name": PREVIOUS.lower()})


@pytest.mark.parametrize("answer,visible", [
    ({"id": 1346243985, "full_name": ORG_SOURCE}, True),
    ({"full_name": TODAY["SOURCE"]}, True),
    ({"id": 999, "full_name": ORG_SOURCE}, False),
    (["not", "a", "repository"], False),
])
def test_the_visibility_check_uses_the_same_rule(monkeypatch, answer, visible):
    monkeypatch.setattr(gate, "_api_get", lambda path, token: answer)
    assert gate._repo_visible("token") is visible


def test_the_source_id_is_the_repository_that_never_changes_on_a_transfer():
    assert github_repos.SOURCE_ID == 1346243985


def test_a_run_link_in_another_letter_case_is_verified(monkeypatch):
    # GitHub names are case-insensitive; the tag text may differ in case (R1210A T5).
    asked = _gate_with(monkeypatch, _annotation(
        f"CI success https://GitHub.com/{TODAY['SOURCE'].upper()}/actions/runs/1"))
    ok, detail = gate.validate_candidate("origin/main")
    assert ok is True, detail
    assert asked == ["1"]


# ACL-3176 (R1210A note): the stored Git credential is asked for every accepted
# name, the current one first; the first non-empty answer wins. With GCM's default
# useHttpPath=false the path is ignored and the first question already answers.
def _credential_answers(monkeypatch, answers: dict[str, str]) -> list[str]:
    asked: list[str] = []

    def fake_run(cmd, **kwargs):
        path = next(line[len("path="):] for line in kwargs["input"].splitlines() if line.startswith("path="))
        asked.append(path)
        token = answers.get(path, "")
        return subprocess.CompletedProcess(cmd, 0 if token else 128,
                                           f"protocol=https\nhost=github.com\npassword={token}\n" if token else "", "")

    monkeypatch.setattr(gate.subprocess, "run", fake_run)
    return asked


def test_the_credential_is_asked_for_the_current_name_first(renamed, monkeypatch):
    asked = _credential_answers(monkeypatch, {f"{TODAY['SOURCE']}.git": "current", f"{PREVIOUS}.git": "previous"})
    assert gate._git_credential_token() == "current"
    assert asked == [f"{TODAY['SOURCE']}.git"]


def test_a_credential_stored_for_a_previous_name_is_used_after_a_rename(renamed, monkeypatch):
    asked = _credential_answers(monkeypatch, {f"{PREVIOUS}.git": "previous"})
    assert gate._git_credential_token() == "previous"
    assert asked == [f"{TODAY['SOURCE']}.git", f"{PREVIOUS}.git"]


def test_without_a_rename_only_the_current_name_is_asked(monkeypatch):
    monkeypatch.setattr(github_repos, "PREVIOUS_SOURCES", ())
    asked = _credential_answers(monkeypatch, {f"{PREVIOUS}.git": "previous"})
    assert gate._git_credential_token() == ""
    assert asked == [f"{TODAY['SOURCE']}.git"]


# A previous name with dots: each dot must match only a dot (R1210A T4).
DOTTED = "Old.Owner/a.b"


@pytest.fixture
def dotted(monkeypatch):
    monkeypatch.setattr(github_repos, "PREVIOUS_SOURCES", (DOTTED,))


def test_a_dotted_previous_name_is_matched_literally_in_the_remote(dotted, checkout):
    assert _remote_for(checkout, "https://github.com/" + DOTTED + ".git") == "work"
    _git(checkout, "remote", "set-url", "work", "https://github.com/OldXOwner/aXb.git")
    assert acl_update._project_remote() == ""


def test_a_dotted_previous_name_is_matched_literally_in_run_links(dotted, monkeypatch):
    asked = _gate_with(monkeypatch, _annotation(
        "CI success https://github.com/OldXOwner/aXb/actions/runs/12345"))
    ok, _detail = gate.validate_candidate("origin/main")
    assert ok is False and asked == []
    asked = _gate_with(monkeypatch, _annotation(
        f"CI success https://github.com/{DOTTED}/actions/runs/12345"))
    ok, detail = gate.validate_candidate("origin/main")
    assert ok is True and asked == ["12345"], detail


# ── 5. the standalone installers carry one bound literal each ───────────

_OWNER_REPO = re.compile(r"[A-Za-z0-9-]+/(?:adopy-campaing-launcher|acl-releases|acl-lib)\b")


def _bat_payload() -> str:
    text = (ROOT / "Install ACL.bat").read_text(encoding="ascii")
    return re.split(r"(?m)^# ACL_POWERSHELL_BEGIN\r?$", text, maxsplit=1)[1]


def _bat_function(payload: str, name: str) -> str:
    start = re.search(rf"(?m)^function {re.escape(name)}(?![\w-])", payload).start()
    end = payload.find("\nfunction ", start + 1)
    return payload[start:] if end < 0 else payload[start:end]


def test_install_bat_has_one_repo_literal_equal_to_the_source():
    payload = _bat_payload()
    assert re.search(r"(?m)^function Get-AclRepoName \{ '([^']+)' \}\r?$", payload).group(1) \
        == github_repos.SOURCE
    names = _OWNER_REPO.findall(payload)
    # The current name once; previous names once each in Get-AclAcceptedRepos.
    assert sorted(names) == sorted([github_repos.SOURCE, *github_repos.PREVIOUS_SOURCES])


def test_install_bat_accepts_exactly_the_accepted_sources():
    accepted = _bat_function(_bat_payload(), "Get-AclAcceptedRepos")
    body = re.search(r"\{\s*@\((.*)\)\s*\}", accepted, re.S).group(1)
    items = [part.strip() for part in body.split(",") if part.strip()]
    assert items[0] == "(Get-AclRepoName)"
    assert tuple(item.strip("'") for item in items[1:]) == github_repos.PREVIOUS_SOURCES
    assert all(item.startswith("'") and item.endswith("'") for item in items[1:])


def test_install_bat_builds_clone_url_origin_check_and_run_link_from_those_names():
    payload = _bat_payload()
    install = _bat_function(payload, "Install-Acl")
    assert "$repo = 'https://github.com/' + (Get-AclRepoName) + '.git'" in install
    origin = install[install.index("remote', 'get-url', 'origin'"):]
    origin = origin[:origin.index("refusing to update it")]
    assert "if (!(Test-AclOrigin $remote))" in origin
    check = _bat_function(payload, "Test-AclOrigin")
    assert "foreach ($name in (Get-AclAcceptedRepos))" in check
    assert "[regex]::Escape($name)" in check
    release = _bat_function(payload, "Get-AclRelease")
    # ACL-3191: the run link takes the accepted names' repository part under any
    # owner (bound in detail in test_transfer_safe_runs.py).
    names = next(line for line in release.splitlines() if "$repoNames =" in line)
    assert "Get-AclAcceptedRepos" in names and "[regex]::Escape" in names
    run_link = next(line for line in release.splitlines() if "$runLink =" in line)
    assert "$repoNames" in run_link and "/actions/runs/(\\d+)\\b" in run_link


def test_install_command_has_one_repo_literal_equal_to_the_source():
    text = _text("Install ACL.command")
    assert re.search(r'(?m)^REPO_NAME="([^"]+)"$', text).group(1) == github_repos.SOURCE
    previous = re.search(r'(?m)^PREVIOUS_REPO_NAMES="([^"]*)"$', text).group(1)
    assert tuple(previous.split()) == github_repos.PREVIOUS_SOURCES
    assert sorted(_OWNER_REPO.findall(text)) == sorted([github_repos.SOURCE, *github_repos.PREVIOUS_SOURCES])
    assert 'REPO_URL="https://github.com/${REPO_NAME}.git"' in text
    assert 'for NAME in $REPO_NAME $PREVIOUS_REPO_NAMES; do' in text
    assert 'pick_release "$CHECKOUT" "$MAIN_SHA" "$ACCEPTED_REPOS_RE"' in text


_BASH = shutil.which("bash")


def _command_names(previous: str | None) -> str:
    """The .command's name block, with PREVIOUS_REPO_NAMES set to `previous` (None: as shipped)."""
    text = _text("Install ACL.command")
    start = text.index('REPO_NAME="')
    end = text.index('TARGET="$HOME/Documents/ACL"\n')
    block = text[start:end]
    shipped = f'PREVIOUS_REPO_NAMES="{" ".join(github_repos.PREVIOUS_SOURCES)}"\n'
    assert shipped in block
    return block if previous is None else block.replace(shipped, f'PREVIOUS_REPO_NAMES="{previous}"\n')


def _command_origin_ok(remote: str, previous: str | None = "") -> bool:
    text = _text("Install ACL.command")
    start = text.index("    OURS=0\n")
    end = text.index("\n", text.index('[ "$OURS" = "1" ] || fail')) + 1
    script = ("fail() { exit 1; }\n" + _command_names(previous)
              + f"REMOTE='{remote}'\n" + text[start:end] + "exit 0\n")
    return subprocess.run([_BASH, "-s"], input=script, capture_output=True, text=True).returncode == 0


needs_bash = pytest.mark.skipif(not _BASH, reason="bash runs the macOS installer's own lines")


@needs_bash
@pytest.mark.parametrize("remote", ["https://github.com/{}", "https://github.com/{}.git",
                                    "git@github.com:{}", "git@github.com:{}.git"])
def test_install_command_origin_accepts_current_and_previous_names(remote):
    assert _command_origin_ok(remote.format(TODAY["SOURCE"]))
    assert not _command_origin_ok(remote.format(PREVIOUS))
    assert _command_origin_ok(remote.format(PREVIOUS), previous=PREVIOUS)
    assert not _command_origin_ok(remote.format("x" + TODAY["SOURCE"]), previous=PREVIOUS)
    assert not _command_origin_ok(remote.format("ThirdOwnerExample/adopy-campaing-launcher"), previous=PREVIOUS)
    assert not _command_origin_ok(remote.format(TODAY["SOURCE"] + "-fork"), previous=PREVIOUS)


@needs_bash
@pytest.mark.parametrize("remote", ["https://github.com/{}.git", "git@github.com:{}.git"])
def test_the_shipped_install_command_updates_a_clone_made_before_the_transfer(remote):
    # ACL-3192: the file exactly as shipped.
    assert _command_origin_ok(remote.format(FORMER), previous=None)
    assert _command_origin_ok(remote.format(TODAY["SOURCE"]), previous=None)
    for other in ("ThirdOwnerExample/adopy-campaing-launcher", "x" + FORMER, FORMER + "-fork"):
        assert not _command_origin_ok(remote.format(other), previous=None)


@needs_bash
@pytest.mark.parametrize("remote", ["https://github.com/{}", "https://github.com/{}.git",
                                    "git@github.com:{}", "git@github.com:{}.git"])
def test_install_command_origin_ignores_letter_case(remote):
    # ACL-3191 (N1 of the ACL-3176 review): GitHub treats names case-insensitively,
    # and the move runbook says the .command does too.
    assert _command_origin_ok(remote.format(TODAY["SOURCE"].upper()))
    assert _command_origin_ok(remote.format(TODAY["SOURCE"].lower()))
    assert _command_origin_ok(remote.format(PREVIOUS.swapcase()), previous=PREVIOUS)
    assert _command_origin_ok(remote.upper().format(TODAY["SOURCE"]))
    assert not _command_origin_ok(remote.format(TODAY["SOURCE"].upper() + "-FORK"), previous=PREVIOUS)
    assert not _command_origin_ok(remote.format(PREVIOUS.upper()))


@needs_bash
@pytest.mark.parametrize("previous,expected", [
    ("", f"({TODAY['SOURCE']})"),
    (PREVIOUS, f"({TODAY['SOURCE']}|{PREVIOUS})"),
    ("Old.Owner/a.b", f"({TODAY['SOURCE']}|Old" + "\\" + ".Owner/a" + "\\" + ".b)"),  # linux-ok: ERE escapes
])
@pytest.mark.parametrize("compat", [None, "32"], ids=["bash", "bash-3.2-compat"])
def test_install_command_run_link_pattern_covers_accepted_names(previous, expected, compat):
    import os
    env = {k: v for k, v in os.environ.items() if k != "BASH_COMPAT"}
    if compat:
        env["BASH_COMPAT"] = compat
    script = _command_names(previous) + 'printf "%s" "$ACCEPTED_REPOS_RE"\n'
    got = subprocess.run([_BASH, "-s"], input=script, capture_output=True, text=True, check=True, env=env).stdout
    assert got == expected


def test_install_command_escapes_dots_without_pattern_substitution():
    # ACL-3176 (R1210A N1): macOS ships bash 3.2, where a double-quoted
    # ${VAR//./\\.} keeps both backslashes (no quote removal in the replacement),
    # so a dotted name would need "\\." in the tag. A sed pipe is the same on 3.2 and 5.
    block = _command_names("")
    assert "${ACCEPTED_REPOS_RE//" not in block
    assert "sed 's/\\./\\\\./g'" in block


@needs_bash
@pytest.mark.skipif(not shutil.which("git"), reason="git is needed for release tags")
@pytest.mark.parametrize("owner,previous,picked", [
    (TODAY["SOURCE"], "", True),
    (PREVIOUS, "", False),
    (PREVIOUS, PREVIOUS, True),
    ("x" + TODAY["SOURCE"], PREVIOUS, False),
    (FORMER, None, True),  # ACL-3192: as shipped, a tag made before the transfer
    ("ThirdOwnerExample/adopy-campaing-launcher", None, False),
])
def test_install_command_picks_a_release_linking_an_accepted_name(tmp_path, owner, previous, picked):
    _git(tmp_path, "init", "-q")
    env = {"GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    import os
    run = dict(cwd=tmp_path, check=True, capture_output=True, text=True, env={**os.environ, **env})
    subprocess.run(["git", "commit", "--allow-empty", "-q", "-m", "released"], **run)
    sha = subprocess.run(["git", "rev-parse", "HEAD"], **run).stdout.strip()
    subprocess.run(["git", "tag", "-a", "acl-release-1", "-m",
                    f"CI success https://github.com/{owner}/actions/runs/123"], **run)
    text = _text("Install ACL.command")
    start = text.index("pick_release() {")
    function = text[start:text.index("\n}\n", start) + 3]
    script = (_command_names(previous) + function
              + f'pick_release "{tmp_path.as_posix()}" "{sha}" "$ACCEPTED_REPOS_RE"\n')
    result = subprocess.run([_BASH, "-s"], input=script, capture_output=True, text=True)
    assert (result.returncode == 0 and result.stdout.split() == ["acl-release-1", sha]) is picked, result


# ── 6. the Cloudflare workers' library default ──────────────────────────

@pytest.mark.parametrize("path,pattern", [
    ("deploy/acl-hub/src/auth.js", r'(?m)^const DEFAULT_REPO = "([^"]+)";'),
    ("deploy/event-log/worker.js", r'(?m)^const DEFAULT_REPO = "([^"]+)";'),
    ("deploy/acl-hub/wrangler.toml", r'(?m)^LIBRARY_REPO = "([^"]+)"'),
    ("deploy/event-log/wrangler.toml", r'(?m)^LIBRARY_REPO = "([^"]+)"'),
])
def test_worker_library_defaults_equal_the_library(path, pattern):
    assert re.search(pattern, _text(path)).group(1) == github_repos.LIBRARY


# ── 7. guard: no new hard-coded owner/repo path ─────────────────────────

GUARD = re.compile(r"\b[A-Za-z0-9-]+/(?:adopy-campaing-launcher|acl-releases|acl-lib)\b")
ROOT_LAUNCHERS = re.compile(
    r"(Install ACL\.bat|Install ACL\.command|install_acl\.[^/]+|start_dashboard\.[^/]+|enable_stable_updates\.bat)")
# Files allowed to name a repository, each with its reason.
ALLOWED = {
    "src/github_repos.py": "the config point itself",
    "scripts/acl_adoption.py": "copied and run without src/ by tests; bound to SOURCE above",
    "scripts/acl_ci_minutes.py": "standalone adapter (privacy boundary); bound to SOURCE above",
    "Install ACL.bat": "standalone bootstrap; literal bound by the tests above",
    "Install ACL.command": "standalone bootstrap; literal bound by the tests above",
    "deploy/acl-hub/src/auth.js": "Cloudflare worker default; bound to LIBRARY above",
    "deploy/event-log/worker.js": "Cloudflare worker default; bound to LIBRARY above",
    "deploy/acl-hub/wrangler.toml": "Cloudflare deploy setting; bound to LIBRARY above",
    "deploy/event-log/wrangler.toml": "Cloudflare deploy setting; bound to LIBRARY above",
}


def _in_scope(path: str) -> bool:
    if path.startswith(("src/", "scripts/", ".github/workflows/")):
        return True
    if path.startswith("packaging/"):
        return "/tests/" not in "/" + path
    if path.startswith("deploy/"):
        return not path.endswith(".md") and "/test/" not in "/" + path
    return ROOT_LAUNCHERS.fullmatch(path) is not None


def _hard_coded(files: dict[str, str]) -> list[str]:
    return sorted(f"{path}: {match}" for path, text in files.items()
                  if _in_scope(path) and path not in ALLOWED for match in GUARD.findall(text))


def _tracked() -> dict[str, str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True).stdout
    files = {}
    for raw in out.split(b"\0"):
        path = raw.decode("utf-8")
        if not path or not _in_scope(path) or not (ROOT / path).is_file():
            continue
        data = (ROOT / path).read_bytes()
        if b"\0" in data[:8192]:
            continue
        files[path] = data.decode("utf-8", errors="replace")
    return files


def test_no_hard_coded_owner_repo_outside_the_config_point():
    assert _hard_coded(_tracked()) == []


def test_every_allowlisted_file_still_names_a_repository():
    stale = [path for path in ALLOWED
             if not (ROOT / path).is_file() or not GUARD.search((ROOT / path).read_text(encoding="utf-8"))]
    assert stale == []


@pytest.mark.parametrize("path", ["src/web/x.py", "scripts/acl_x.py", "packaging/windows/x.ps1",  # linux-ok: path data
                                  ".github/workflows/x.yml", "deploy/acl-hub/src/x.js", "install_acl.sh"])
@pytest.mark.parametrize("literal", ["SomeOwner/acl-releases", "SomeOwner/acl-lib",
                                     "SomeOwner/adopy-campaing-launcher"])
def test_the_guard_catches_a_new_literal(path, literal):
    files = {**_tracked(), path: f'REPO = "{literal}"\n'}
    assert _hard_coded(files) == [f"{path}: {literal}"]


@pytest.mark.parametrize("path", ["docs/x.md", "deploy/event-log/README.md", "tests/test_x.py",
                                  "packaging/windows/tests/x.py"])
def test_the_guard_leaves_history_and_tests_alone(path):
    assert _hard_coded({path: "SomeOwner/acl-releases"}) == []
