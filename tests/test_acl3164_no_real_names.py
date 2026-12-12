"""ACL-3164 (D6): no real employee name or DEV backend id comes back into the tracked files.

The name list is built at run time and never written anywhere: the optional env ``ACL_NAME_GUARD_LIST``
(newline-separated) plus git history — the BI map before git deleted it (ACL-3162), and the Keitaro
``MANAGERS`` names and the Limited QA ``REQUESTER_IDS`` table before ACL-3164 removed them. A failure
lists ``path:line`` and the line with each name masked as ``<NAME>``; it never prints a name.

Without names (a shallow clone, rewritten history, no git) the name scan is skipped; the structural
checks below run anyway.
"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

#: Tracked paths that are not scanned, each with why.
SCAN_EXCLUDE = (
    "analysis_agent/",  # old reports at the repo root, never shipped; deleted or moved with ACL-3138 (Q2)
)
BINARY_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".icns", ".webp", ".bmp", ".pdf", ".zip", ".gz", ".7z", ".exe",
    ".dll", ".pyd", ".so", ".whl", ".xlsx", ".xls", ".docx", ".pptx", ".woff", ".woff2", ".ttf", ".otf",
    ".mp4", ".mp3", ".wav", ".db", ".sqlite", ".pkl", ".parquet", ".bin",
})
GIT_TIMEOUT = 20
MAX_HISTORY_COMMITS = 20
_MANAGERS_FILE = "src/keitaro/client.py"
_REQUESTERS_FILE = "src/web/limited_qa.py"
_BI_MAP_FILE = "config/bi_cm_map.json"


# ── the name list (run time only) ────────────────────────────────────────────────────────────


def _git(repo: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, timeout=GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None


def _commits_touching(repo: Path, needle: str, path: str) -> list[str]:
    out = _git(repo, "log", f"-{MAX_HISTORY_COMMITS}", "--format=%H", f"-S{needle}", "--", path) or ""
    return [c for c in out.split() if re.fullmatch(r"[0-9a-f]{7,64}", c)]


def _literal(source: str, name: str):
    """The literal value assigned to module-level ``name`` (plain or annotated), or None."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    for node in tree.body:
        target = node.target if isinstance(node, ast.AnnAssign) else (
            node.targets[0] if isinstance(node, ast.Assign) and len(node.targets) == 1 else None)
        if isinstance(target, ast.Name) and target.id == name and node.value is not None:
            try:
                return ast.literal_eval(node.value)
            except (ValueError, SyntaxError, TypeError):
                return None
    return None


def _table_before_removal(repo: Path, needle: str, path: str, name: str, has_names):
    """The ``name`` literal in the parent of the newest commit (of a few) that changed ``needle`` and whose
    table still held names (``has_names``). A later commit that only adds or drops another ``needle``
    elsewhere in the file has a parent without names and is passed over, not taken (review item 1)."""
    for commit in _commits_touching(repo, needle, path):
        source = _git(repo, "show", f"{commit}^:{path}")
        value = _literal(source, name) if source else None
        if value and has_names(value):
            return value
    return None


def _managers_have_names(value) -> bool:
    return isinstance(value, dict) and any(isinstance(r, dict) and r.get("name") for r in value.values())


def _requesters_have_names(value) -> bool:
    return isinstance(value, dict) and bool(value)


def history_names(repo: Path) -> set[str]:
    """Names and backend ids as they were in git before ACL-3162 / ACL-3164 removed them; may be empty."""
    found: set[str] = set()
    if not (repo / ".git").exists():
        return found
    from config import paths

    raw = paths._bi_cm_map_git_source(repo)  # ACL-3162: the map before git deleted it
    for name in (paths.parse_bi_cm_map(raw) or {}).values() if raw else ():
        found.add(name)
    managers = _table_before_removal(repo, '"name": ', _MANAGERS_FILE, "MANAGERS", _managers_have_names)
    if isinstance(managers, dict):
        found.update(str(row["name"]) for row in managers.values() if isinstance(row, dict) and row.get("name"))
    requesters = _table_before_removal(repo, "REQUESTER_IDS = {", _REQUESTERS_FILE, "REQUESTER_IDS",
                                       _requesters_have_names)
    if isinstance(requesters, dict):
        found.update(str(k) for k in requesters)
        found.update(str(v) for v in requesters.values())
    return {" ".join(n.split()) for n in found if len(" ".join(n.split())) >= 5}


def guard_names(repo: Path = ROOT) -> set[str]:
    env = {" ".join(line.split()) for line in os.environ.get("ACL_NAME_GUARD_LIST", "").splitlines()}
    return {n for n in env if len(n) >= 5} | history_names(repo)


#: Between the parts of a name: spaces, ``.``, ``_``, or a URL-encoded space (``%20``, ``+``).
NAME_SEP = r"(?:[\s._+]|%20)+"


def name_pattern(names: set[str]) -> re.Pattern | None:
    """Each name as whole words, case-insensitive, with any run of :data:`NAME_SEP` between parts."""
    parts = sorted({tuple(p for p in re.split(NAME_SEP, n) if p) for n in names}, key=len, reverse=True)
    alternatives = [NAME_SEP.join(re.escape(p) for p in words) for words in parts if words]
    if not alternatives:
        return None
    return re.compile(r"(?<![\w])(?:" + "|".join(alternatives) + r")(?![\w])", re.IGNORECASE)


# ── the scan ─────────────────────────────────────────────────────────────────────────────────


def tracked_files(repo: Path) -> list[str]:
    out = _git(repo, "ls-files", "-z")
    return [p for p in (out or "").split("\0") if p and not p.startswith(SCAN_EXCLUDE)]


def scan(repo: Path, pattern: re.Pattern) -> list[str]:
    """``path:line: masked line`` for every hit; the masked text never contains a name."""
    hits: list[str] = []
    for rel in tracked_files(repo):
        if Path(rel).suffix.lower() in BINARY_SUFFIXES:
            continue
        try:
            data = (repo / rel).read_bytes()
        except OSError:
            continue
        if b"\0" in data[:8192]:
            continue
        for number, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            if pattern.search(line):
                masked = pattern.sub("<NAME>", line).strip()
                hits.append(f"{rel}:{number}: {masked[:160]}")
    return hits


def test_no_real_name_or_backend_id_in_tracked_files():
    names = guard_names()
    pattern = name_pattern(names)
    if pattern is None:
        pytest.skip("no name list (no ACL_NAME_GUARD_LIST and no git history); structural checks still run")
    hits = scan(ROOT, pattern)
    assert not hits, (f"{len(hits)} line(s) hold a real employee name or backend id (masked as <NAME>); "
                      "use the generic names of tests/conftest.py:\n" + "\n".join(hits[:200]))


# ── structural checks (no names needed) ──────────────────────────────────────────────────────


def test_keitaro_table_has_no_names():
    from src.keitaro import client as keitaro

    assert all("name" not in row for row in keitaro.MANAGERS.values())


def test_limited_qa_has_no_requester_table():
    from src.web import limited_qa

    assert not hasattr(limited_qa, "REQUESTER_IDS")


def test_the_bi_map_is_not_tracked():
    tracked = _git(ROOT, "ls-files", "--", _BI_MAP_FILE)
    if tracked is None:
        pytest.skip("no git")
    assert tracked.strip() == ""


def test_morning_report_has_no_fixed_person(monkeypatch):
    from src.analysis_agent import morning_service

    monkeypatch.delenv("MY_CM_NAME", raising=False)
    # compared outside the assert, so a failure never shows the old default person
    empty = morning_service._resolve_my_cm(None) == "" and morning_service._resolve_my_cm("  ") == ""
    assert empty, "with no my_cm and no MY_CM_NAME the morning report must not pick a fixed person"


@pytest.mark.parametrize("rel, generic", [
    ("packaging/windows/setup_wizard.py", "Ask your team lead for the guide link."),
    ("src/analysis_agent/morning_markdown.py", "My accounts"),
    ("src/web/templates/report.html", "My Goals"),
])
def test_the_name_part_spots_hold_their_generic_text(rel, generic):
    """§7a.4: these spots held a first name only, which the full-name scan does not catch."""
    assert generic in (ROOT / rel).read_text(encoding="utf-8")


# ── the guard itself, on throwaway repos ─────────────────────────────────────────────────────


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (("init", "-q"), ("config", "user.email", "t@example.invalid"), ("config", "user.name", "T"),
                 ("config", "commit.gpgsign", "false")):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    return repo


def _commit(repo: Path, files: dict, message: str, remove: tuple = ()) -> None:
    for rel, text in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", rel], check=True, capture_output=True)
    for rel in remove:
        subprocess.run(["git", "-C", str(repo), "rm", "-q", rel], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", message], check=True, capture_output=True)


FAKE = {"Zed Zulu", "Yan Yankee", "Xia Xray", "yan.yankee"}


def test_history_finds_each_removed_table_in_separate_commits(tmp_path):
    repo = _repo(tmp_path)
    _commit(repo, {
        _BI_MAP_FILE: json.dumps({"codes": {"9001": "Xia Xray"}}),
        _MANAGERS_FILE: 'MANAGERS: dict = {\n    "9002": {"name": "Zed Zulu", "initials": "ZZ"},\n}\n'
                        'PARAMS = {"a": {"name": "utm_source"}}\n',
        _REQUESTERS_FILE: 'REQUESTER_IDS = {\n    "Yan Yankee": "yan.yankee",\n}\n',
    }, "tables")
    _commit(repo, {}, "map out", remove=(_BI_MAP_FILE,))
    _commit(repo, {_MANAGERS_FILE: 'MANAGERS: dict = {\n    "9002": {"initials": "ZZ"},\n}\n'
                                   'PARAMS = {"a": {"name": "utm_source"}}\n'}, "T1")
    _commit(repo, {_REQUESTERS_FILE: "def dev_requesters():\n    return {}\n"}, "T2")
    _commit(repo, {_MANAGERS_FILE: 'MANAGERS: dict = {\n    "9002": {"initials": "ZZ"},\n}\n'
                                   'PARAMS = {"a": {"name": "utm_medium"}}\n'}, "later edit")
    assert history_names(repo) == FAKE
    # a later commit adds another "name": key elsewhere: the removal commit must still be found
    _commit(repo, {_MANAGERS_FILE: 'MANAGERS: dict = {\n    "9002": {"initials": "ZZ"},\n}\n'
                                   'PARAMS = {"a": {"name": "utm_medium"}}\nROWS = [{"name": 1}]\n'}, "new rows")
    _commit(repo, {_REQUESTERS_FILE: "def dev_requesters():\n    return {}\nREQUESTER_IDS = {}\n"}, "empty table")
    assert history_names(repo) == FAKE


def test_a_planted_name_fails_the_scan_with_a_masked_line(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    _commit(repo, {"src/a.py": "x = 1\nowner = 'zed  ZULU'  # planted\n", "src/b.py": "who = 'zed_zulu'\n",
                   "src/d.js": "get('/api?manager=Zed%20Zulu&x=1')\n",
                   "analysis_agent/old.md": "Zed Zulu\n", "src/c.py": "zedzulu = 'Zed Zuluvian'\n"}, "plant")
    monkeypatch.setenv("ACL_NAME_GUARD_LIST", "Zed Zulu\n\n")
    pattern = name_pattern(guard_names(repo))
    hits = scan(repo, pattern)
    assert hits == ["src/a.py:2: owner = '<NAME>'  # planted", "src/b.py:1: who = '<NAME>'",
                    "src/d.js:1: get('/api?manager=<NAME>&x=1')"]
    assert all("zed" not in h.lower() and "zulu" not in h.lower() for h in hits)


def test_no_names_means_no_pattern(tmp_path, monkeypatch):
    monkeypatch.delenv("ACL_NAME_GUARD_LIST", raising=False)
    assert history_names(tmp_path) == set()  # not a git repo: no exception
    assert name_pattern(set()) is None
    shallow = _repo(tmp_path)
    _commit(shallow, {"src/a.py": "x = 1\n"}, "only")
    assert guard_names(shallow) == set()
