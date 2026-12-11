"""ACL-3191: transfer-safe release verification.

A CI run is ours by repository id (stable across a transfer) or an accepted name.
The standalone installer literals are bound to the Python constants here; the
behaviour of ``Install ACL.bat`` is exercised in ``bootstrap_windows_harness.ps1``
(stubbed API, 301 redirect) and the gate's in ``test_github_repos.py``.
"""
from __future__ import annotations

import http.server
import json
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src import github_repos  # noqa: E402
from scripts import acl_update_gate as gate  # noqa: E402

ORG_SOURCE = "NewOrgExample/adopy-campaing-launcher"


def _bat_payload() -> str:
    text = (ROOT / "Install ACL.bat").read_text(encoding="ascii")
    return re.split(r"(?m)^# ACL_POWERSHELL_BEGIN\r?$", text, maxsplit=1)[1]


def _bat_function(name: str) -> str:
    payload = _bat_payload()
    start = re.search(rf"(?m)^function {re.escape(name)}(?![\w-])", payload).start()
    end = payload.find("\nfunction ", start + 1)
    return payload[start:] if end < 0 else payload[start:end]


def test_install_bat_repo_id_literal_equals_the_source_id():
    literal = re.search(r"(?m)^function Get-AclRepoId \{ (\d+) \}\r?$", _bat_payload())
    assert literal and int(literal.group(1)) == github_repos.SOURCE_ID


def test_install_bat_decides_runs_and_visibility_by_the_repository_rule():
    rule = _bat_function("Test-AclSourceRepository")
    assert "Get-AclRepoId" in rule and "Get-AclAcceptedRepos" in rule and "-ieq" in rule
    assert "Test-AclSourceRepository $Run.repository" in _bat_function("Test-AclCiRun")
    assert "Test-AclSourceRepository $repo.Body" in _bat_function("Get-AclCiVerdict")
    # No name-only comparison is left behind.
    for name in ("Test-AclCiRun", "Get-AclCiVerdict"):
        assert "full_name -eq" not in _bat_function(name) and "full_name -ne" not in _bat_function(name)


def test_install_bat_run_link_takes_any_owner_of_our_repository_names():
    release = _bat_function("Get-AclRelease")
    names = next(line for line in release.splitlines() if "$repoNames =" in line)
    assert "Get-AclAcceptedRepos" in names and "[regex]::Escape" in names and "-split '/'" in names
    run_link = next(line for line in release.splitlines() if "$runLink =" in line)
    assert "https://github\\.com/[A-Za-z0-9][A-Za-z0-9._-]*/(?:' + ($repoNames -join '|')" in run_link
    assert "/actions/runs/(\\d+)\\b" in run_link


def test_install_bat_follows_api_redirects_itself_within_the_api_host():
    api = _bat_function("Invoke-AclGitHubApi")
    assert "AllowAutoRedirect = $false" in api
    assert "Invoke-RestMethod" not in api
    assert "Test-AclApiHost $next $apiUri" in api
    assert "-ne $api" not in api  # culture-aware string comparison (ACL-3191 F1)
    host = _bat_function("Test-AclApiHost")
    assert "IdnHost" in host and "OrdinalIgnoreCase" in host and "UserInfo" in host and "Port" in host


def test_the_gate_link_pattern_takes_any_owner_but_only_our_repository_name():
    link = gate._run_link()
    assert link.findall(f"https://github.com/{ORG_SOURCE}/actions/runs/5") == ["5"]
    assert link.findall(f"https://github.com/{github_repos.SOURCE}/actions/runs/6") == ["6"]
    assert link.findall(f"https://github.com/{github_repos.SOURCE}-fork/actions/runs/7") == []
    assert link.findall("https://github.com/NewOrgExample/another/actions/runs/8") == []
    assert link.findall(f"https://example.com/{ORG_SOURCE}/actions/runs/9") == []


# ── the Python gate keeps its token across GitHub's transfer redirect ───────

class _Api(http.server.BaseHTTPRequestHandler):
    seen: list[tuple[str, str]] = []
    run: dict = {}
    location = f"/repositories/{github_repos.SOURCE_ID}/actions/runs/123"

    def do_GET(self):  # noqa: N802 — http.server API
        host = (self.headers.get("Host") or "").split(":")[0]
        type(self).seen.append((host + self.path, self.headers.get("Authorization", "")))
        if self.path.startswith("/repos/"):
            self.send_response(301)
            self.send_header("Location", type(self).location.replace("{port}", str(self.server.server_port)))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.headers.get("Authorization") != "Bearer test-token":
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = json.dumps(type(self).run).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def _verify_behind_redirect(monkeypatch, location: str) -> tuple[str, str]:
    sha = "c" * 40
    _Api.seen = []
    _Api.location = location
    _Api.run = {"id": 123, "repository": {"id": github_repos.SOURCE_ID, "full_name": ORG_SOURCE},
                "path": gate.CI_WORKFLOW_PATH, "head_sha": sha, "head_branch": "main",
                "event": "push", "status": "completed", "conclusion": "success"}
    server = http.server.HTTPServer(("127.0.0.1", 0), _Api)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setattr(gate, "API", f"http://127.0.0.1:{server.server_port}")
        return gate.verify_ci_run("123", sha, fetch_run=lambda run_id: gate.fetch_run(run_id, "test-token"))
    finally:
        server.shutdown()
        server.server_close()


def test_the_gate_follows_a_redirect_off_the_api_host_never(monkeypatch):
    verdict, why = _verify_behind_redirect(
        monkeypatch, f"http://localhost:{{port}}/repositories/{github_repos.SOURCE_ID}/actions/runs/123")
    assert verdict == gate.UNVERIFIED, why
    # The token reached only the API host; the other host's answer was not used.
    assert _Api.seen[0] == (f"127.0.0.1/repos/{gate.RELEASE_REPO}/actions/runs/123", "Bearer test-token")
    off_host = [(where, auth) for where, auth in _Api.seen if not where.startswith("127.0.0.1/")]
    assert off_host and all(auth == "" for _, auth in off_host), _Api.seen


def _serve(handler: type[http.server.BaseHTTPRequestHandler]) -> http.server.HTTPServer:
    server = http.server.HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.mark.parametrize("foreign_status", [200, 404])
def test_an_answer_from_another_host_is_never_used(monkeypatch, foreign_status):
    """F2: the API redirects the run lookup to another host (another port here).

    A 200 there carries a perfect run and checks no token; a 404 there would turn
    into "not a real run" because the API itself shows the repository. Either way
    the other host's answer is not ours: unverified, and it never sees the token.
    """
    sha = "d" * 40
    run = {"id": 123, "repository": {"id": github_repos.SOURCE_ID, "full_name": ORG_SOURCE},
           "path": gate.CI_WORKFLOW_PATH, "head_sha": sha, "head_branch": "main",
           "event": "push", "status": "completed", "conclusion": "success"}
    seen: list[tuple[str, str, str]] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 — http.server API
            port = self.server.server_port
            seen.append((str(port), self.path, self.headers.get("Authorization", "")))
            if port == foreign.server_port:
                status, payload = foreign_status, (run if foreign_status == 200 else {"message": "Not Found"})
            elif self.path.endswith("/actions/runs/123"):
                self.send_response(301)
                self.send_header("Location", f"http://127.0.0.1:{foreign.server_port}/runs/123")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            else:  # the repository itself is visible to this token on the API host
                status, payload = 200, {"id": github_repos.SOURCE_ID, "full_name": ORG_SOURCE}
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    api, foreign = _serve(Handler), _serve(Handler)
    try:
        monkeypatch.setattr(gate, "API", f"http://127.0.0.1:{api.server_port}")
        verdict, why = gate.verify_ci_run("123", sha, fetch_run=lambda run_id: gate.fetch_run(run_id, "test-token"))
    finally:
        for server in (api, foreign):
            server.shutdown()
            server.server_close()
    assert verdict == gate.UNVERIFIED, why
    assert "URLError" in why, why  # only the exception name leaves the gate
    on_foreign = [entry for entry in seen if entry[0] == str(foreign.server_port)]
    assert on_foreign and all(auth == "" for _, _, auth in on_foreign), seen
    assert seen[0] == (str(api.server_port), f"/repos/{gate.RELEASE_REPO}/actions/runs/123", "Bearer test-token")


def test_the_gate_verifies_a_run_behind_the_transfer_redirect_with_its_token(monkeypatch):
    verdict, why = _verify_behind_redirect(
        monkeypatch, f"/repositories/{github_repos.SOURCE_ID}/actions/runs/123")
    assert (verdict, why) == (gate.VERIFIED, "")
    moved = f"127.0.0.1/repositories/{github_repos.SOURCE_ID}/actions/runs/123"
    # urllib follows the redirect without the token (the stub answers 401); the gate
    # then asks the new address itself, with the token, on the same API host.
    assert _Api.seen[0] == (f"127.0.0.1/repos/{gate.RELEASE_REPO}/actions/runs/123", "Bearer test-token")
    assert _Api.seen[-1] == (moved, "Bearer test-token")
    assert all(where.startswith("127.0.0.1/") for where, _ in _Api.seen)


# ── Install ACL.command does no API check: accepted names only ──────────────

_BASH = shutil.which("bash")


@pytest.mark.skipif(not _BASH or not shutil.which("git"), reason="bash and git run the macOS installer's own lines")
@pytest.mark.parametrize("owner,picked", [
    (github_repos.SOURCE, True),
    (ORG_SOURCE, False),
    ("ThirdOwnerExample/adopy-campaing-launcher", False),
])
def test_install_command_takes_only_accepted_names_without_an_api_check(tmp_path, owner, picked):
    import os
    env = {**os.environ, "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    run = dict(cwd=tmp_path, check=True, capture_output=True, text=True, env=env)
    subprocess.run(["git", "init", "-q"], **run)
    subprocess.run(["git", "commit", "--allow-empty", "-q", "-m", "released"], **run)
    sha = subprocess.run(["git", "rev-parse", "HEAD"], **run).stdout.strip()
    subprocess.run(["git", "tag", "-a", "acl-release-1", "-m",
                    f"CI success https://github.com/{owner}/actions/runs/123"], **run)
    text = (ROOT / "Install ACL.command").read_text(encoding="utf-8")
    names = text[text.index('REPO_NAME="'):text.index('TARGET="$HOME/Documents/ACL"\n')]
    start = text.index("pick_release() {")
    function = text[start:text.index("\n}\n", start) + 3]
    script = names + function + f'pick_release "{tmp_path.as_posix()}" "{sha}" "$ACCEPTED_REPOS_RE"\n'
    result = subprocess.run([_BASH, "-s"], input=script, capture_output=True, text=True)
    assert (result.returncode == 0 and result.stdout.split() == ["acl-release-1", sha]) is picked, result
