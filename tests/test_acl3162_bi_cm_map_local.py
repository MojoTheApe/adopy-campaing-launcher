"""ACL-3162: the BI manager map lives only in the machine's ACL config folder.

The repo and the installer carry a generic example only. Existing installs keep
their map through a one-time copy (old checkout file, git history on a source
install, older packaged version folders). New PCs get it from the team connection
sheet. A missing or broken map degrades like an empty map and never crashes.

Fake codes and fake names only. No network, no real %LOCALAPPDATA%.
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from config import config_unify, paths
from scripts.acl_ci_scope import is_bundled
from src.analysis_agent import bi_archive, bi_stats, cm_map, morning_service
from src.keitaro import client as keitaro

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_NAME = re.compile(r"^Example Manager [A-Z]$")
FAKE = {"9001": "Example Manager A", "9002": "Example Manager B"}
OTHER = {"9001": "Fake Person One"}


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("ACL-3162 tests must not reach the network")

    real = socket.getaddrinfo

    def dns(host, *a, **kw):
        if host in (None, "localhost", "127.0.0.1", "::1"):
            return real(host, *a, **kw)
        raise AssertionError(f"ACL-3162 tests must not resolve {host}")

    monkeypatch.setattr(socket, "getaddrinfo", dns)
    monkeypatch.setattr(socket.socket, "connect", refuse)


def _write_map(path: Path, codes: dict, **extra) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"_comment": "test", **extra, "codes": codes}), encoding="utf-8")
    return path


def _local() -> Path:
    return Path(paths.get_bi_cm_map_path())


# ── R8: the repo and the bundle carry no real map ──────────────────────────


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def test_real_map_is_not_tracked_and_is_gitignored():
    if _git("rev-parse", "--git-dir").returncode != 0:
        pytest.skip("not a git checkout")
    assert _git("ls-files", "config/bi_cm_map.json").stdout.strip() == ""
    assert _git("check-ignore", "-q", "config/bi_cm_map.json").returncode == 0
    assert _git("ls-files", "config/bi_cm_map.example.json").stdout.strip() == "config/bi_cm_map.example.json"


def _manager_map_problems(path: Path) -> list[str]:
    """A tracked JSON with a code→name `codes` object must be a marked example with example names."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return []
    codes = data.get("codes") if isinstance(data, dict) else None
    if not isinstance(codes, dict) or not any(str(k).isdigit() for k in codes):
        return []
    problems = [] if data.get("_example") is True else [f"{path.name}: no _example flag"]
    problems += [f"{path.name}: {k} is not an example name" for k, v in codes.items() if not EXAMPLE_NAME.match(str(v))]
    return problems


def test_tracked_config_has_only_example_manager_names(tmp_path):
    if _git("rev-parse", "--git-dir").returncode != 0:
        pytest.skip("not a git checkout")
    tracked = [ROOT / p for p in _git("ls-files", "config").stdout.splitlines() if p.endswith(".json")]
    assert ROOT / "config/bi_cm_map.example.json" in tracked
    problems = [p for path in tracked for p in _manager_map_problems(path)]
    assert problems == []
    example = json.loads((ROOT / "config/bi_cm_map.example.json").read_text(encoding="utf-8"))
    assert example["_example"] is True and example["codes"]
    # The guard catches a person's name and a missing example flag.
    bad = _write_map(tmp_path / "bad.json", {**FAKE, "9003": "Jane Roe"}, _example=True)
    assert _manager_map_problems(bad) == ["bad.json: 9003 is not an example name"]
    unmarked = _write_map(tmp_path / "unmarked.json", FAKE)
    assert _manager_map_problems(unmarked) == ["unmarked.json: no _example flag"]


def test_map_is_not_bundled():
    spec = (ROOT / "packaging/windows/acl_windows.spec").read_text(encoding="utf-8")
    assert "bi_cm_map" not in spec
    assert not is_bundled("config/bi_cm_map.json")
    assert not is_bundled("config/bi_cm_map.example.json")
    bundle_check = (ROOT / "packaging/windows/test_bundle.ps1").read_text(encoding="utf-8")  # linux-ok: reads the packaging script as data; does not execute PowerShell
    assert '"_internal/config/bi_cm_map.json"' in bundle_check
    assert 'throw "config/bi_cm_map.json must not ship in the bundle."' in bundle_check
    assert "is missing from the bundle" not in bundle_check.split("bi_cm_map", 1)[1].split("\n", 3)[0]


# ── D1/D4: the loader reads the machine file only ──────────────────────────


def test_map_path_is_in_the_machine_config_folder():
    assert Path(paths.get_bi_cm_map_path()) == Path(paths.get_local_config_dir()) / "bi_cm_map.json"
    assert not hasattr(bi_stats, "CM_MAP_PATH")
    assert not hasattr(keitaro, "_BI_CM_MAP")


@pytest.mark.parametrize("text", [None, "{", "[]", '{"codes": {}}', '{"codes": []}', '"x"',
                                  '{"_example": true, "codes": {"1": "A B"}}', '{"codes": {"9001": ""}}'])
def test_load_cm_map_missing_bad_empty_example_return_empty(text):
    if text is not None:
        _local().parent.mkdir(parents=True, exist_ok=True)
        _local().write_text(text, encoding="utf-8")
    assert cm_map.load_cm_map() == {}
    assert bi_stats.load_cm_map() == {}
    assert cm_map.read_bi_cm_map_file(_local()) is None


def test_load_cm_map_reads_the_local_file_and_an_explicit_path(tmp_path):
    _write_map(_local(), FAKE)
    assert bi_stats.load_cm_map() == FAKE
    other = _write_map(tmp_path / "other.json", OTHER)
    assert bi_stats.load_cm_map(other) == OTHER
    assert bi_stats.load_cm_map is cm_map.load_cm_map


def test_local_map_is_read_per_call():
    _write_map(_local(), FAKE)
    assert cm_map.load_cm_map()["9001"] == "Example Manager A"
    _write_map(_local(), OTHER)
    assert cm_map.load_cm_map() == OTHER


def test_repo_example_is_never_read_as_data(monkeypatch):
    # Even a developer's checkout copy (gitignored) is not read: only the machine file counts.
    monkeypatch.setattr(paths, "BI_CM_MAP_LEGACY", str(_write_map(Path(paths.get_local_config_dir()) / "x" / "legacy.json", FAKE)))
    assert cm_map.load_cm_map() == {}


RAW_COLS = ["CM_ID", *bi_stats.COLUMN_MAP]


def _raw(codes):
    return pd.DataFrame([[c, date(2026, 10, 18), "FakeAlias1", "XX_Fake_Adset", "Image 1", "Offer",
                          "Chile", "1_es", 5, 1, Decimal("12.50"), Decimal("200.00")] for c in codes], columns=RAW_COLS)


def test_bi_rows_without_map_degrade_like_today(monkeypatch):
    monkeypatch.delenv("BI_STATS_ALL_CMS", raising=False)  # conftest keeps all CMs by default
    raw = _raw(["9001", "9002", "9999"])
    df = bi_stats.to_workbook_frame(raw, cm_map.load_cm_map())
    assert len(df) == 0 and df.attrs["unmapped_cm_rows"] == 3
    monkeypatch.setenv("BI_STATS_ALL_CMS", "1")
    df = bi_stats.to_workbook_frame(raw, cm_map.load_cm_map(), keep_unmapped=bi_stats.keep_all_cms())
    assert list(df["CM"]) == ["CM 9001", "CM 9002", "CM 9999"]
    monkeypatch.delenv("BI_STATS_ALL_CMS")
    _write_map(_local(), FAKE)
    df = bi_stats.to_workbook_frame(raw, bi_stats.load_cm_map())
    assert list(df["CM"]) == ["Example Manager A", "Example Manager B"]


def test_archive_keeps_cm_id_rows_without_map(monkeypatch):
    monkeypatch.delenv("BI_STATS_ALL_CMS", raising=False)  # conftest keeps all CMs by default
    window = bi_stats.normalize(_raw(["9001", "9002"]))
    bi_archive.ingest_bi_window(window)
    stored = bi_archive.read_archive()
    assert len(stored) == 2 and sorted(stored["CM_ID"]) == ["9001", "9002"]
    notes: list = []
    assert len(morning_service._archive_rows(stored, notes)) == 0
    assert notes  # the unmapped-rows note, as today
    assert len(bi_archive.read_archive()) == 2  # nothing rewritten
    _write_map(_local(), FAKE)
    rows = morning_service._archive_rows(bi_archive.read_archive(), [])
    assert sorted(rows["CM"]) == ["Example Manager A", "Example Manager B"]


def test_keitaro_code_for_reads_names_only_from_the_map(monkeypatch):
    """ACL-3164: ``MANAGERS`` holds no names, so without a map a name gives no Keitaro code."""
    code = next(iter(keitaro.MANAGERS))
    assert not _local().exists()
    assert keitaro.code_for("Example Manager C") == ""
    assert keitaro.code_for(code) == code  # a code still resolves without a map
    _write_map(_local(), FAKE)
    assert keitaro.code_for("Example Manager A") == ""  # a BI-only code has no Keitaro setup
    # The map comes first: a map name that points at a Keitaro code resolves to it.
    _write_map(_local(), {code: "Example Manager C"})
    assert keitaro.code_for("Example Manager C") == code

    def broken(path=None):
        raise RuntimeError("loader failed")

    monkeypatch.setattr(cm_map, "load_cm_map", broken)
    assert keitaro.code_for(code) == code
    assert keitaro.code_for("Example Manager C") == ""


def test_keitaro_client_import_does_not_import_pandas(tmp_path):
    code = ("import sys; from src.keitaro import client as k; k.code_for('Example Manager A'); "
            "print('pandas' in sys.modules)")
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH",)}
    env["ACL_CONFIG_DIR"] = str(tmp_path)
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip().splitlines()[-1] == "False"


# ── D3: one-time migration ─────────────────────────────────────────────────


def test_conftest_disables_default_bi_cm_map_sources():
    assert paths._bi_cm_map_sources() == []


def test_migration_copies_first_valid_source_once(tmp_path):
    first = _write_map(tmp_path / "a.json", FAKE)
    second = _write_map(tmp_path / "b.json", OTHER)
    note = paths.migrate_legacy_bi_cm_map([first, second])
    assert note and "bi_cm_map" in note and "Example Manager" not in note
    assert _local().read_bytes() == first.read_bytes()
    assert first.exists()  # the source is left in place
    assert paths.migrate_legacy_bi_cm_map([second]) == ""
    assert _local().read_bytes() == first.read_bytes()


@pytest.mark.parametrize("existing", ['{"codes": {"9005": "Example Manager E"}}', "{ broken", '{"_example": true, "codes": {"1": "A"}}'])
def test_migration_never_overwrites_existing_local(tmp_path, existing):
    _local().parent.mkdir(parents=True, exist_ok=True)
    _local().write_text(existing, encoding="utf-8")
    before = _local().read_bytes()
    note = paths.migrate_legacy_bi_cm_map([_write_map(tmp_path / "a.json", FAKE)])
    assert _local().read_bytes() == before
    valid = cm_map.read_bi_cm_map_file(_local()) is not None
    assert (note == "") if valid else ("needs attention" in note)


def test_migration_skips_example_invalid_and_empty_sources(tmp_path):
    example = _write_map(tmp_path / "ex.json", FAKE, _example=True)
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    empty = _write_map(tmp_path / "empty.json", {})
    blank = _write_map(tmp_path / "blank.json", {"9001": "  "})
    missing = tmp_path / "missing.json"
    assert paths.migrate_legacy_bi_cm_map([example, bad, empty, blank, missing]) == ""
    assert not _local().exists()
    good = _write_map(tmp_path / "good.json", OTHER)
    assert paths.migrate_legacy_bi_cm_map([example, bad, empty, blank, missing, good])
    assert json.loads(_local().read_text(encoding="utf-8"))["codes"] == OTHER


def test_migration_copies_from_the_lazy_git_history_source(tmp_path):
    # The update path of a source install: the map only exists in git history, reached through a
    # callable source that is called only when the earlier sources gave nothing.
    calls: list[str] = []
    data = json.dumps({"codes": FAKE}).encode("utf-8")

    def from_history():
        calls.append("git")
        return data

    note = paths.migrate_legacy_bi_cm_map([tmp_path / "missing.json", from_history])
    assert calls == ["git"]
    assert "git history" in note and "Example Manager" not in note
    assert _local().read_bytes() == data


def test_migration_skips_an_empty_lazy_source_and_uses_the_next(tmp_path):
    calls: list[str] = []
    good = _write_map(tmp_path / "good.json", OTHER)

    def nothing(value):
        def source():
            calls.append(repr(value))
            return value
        return source

    note = paths.migrate_legacy_bi_cm_map([nothing(None), nothing(b""), good])
    assert calls == ["None", "b''"]
    assert "an older install" in note
    assert json.loads(_local().read_text(encoding="utf-8"))["codes"] == OTHER


def test_migration_does_not_call_the_lazy_source_when_a_file_is_found(tmp_path):
    first = _write_map(tmp_path / "a.json", FAKE)

    def must_not_run():
        raise AssertionError("git history read although the checkout file was there")

    assert paths.migrate_legacy_bi_cm_map([first, must_not_run])
    assert _local().read_bytes() == first.read_bytes()


def _versions(tmp_path: Path, folders: dict) -> Path:
    root = tmp_path / "Programs" / "ACL" / "versions"
    for name, codes in folders.items():
        (root / name / "_internal" / "config").mkdir(parents=True)
        (root / name / "ACL.exe").write_bytes(b"")
        if codes is not None:
            extra = {"_example": True} if codes is FAKE else {}
            _write_map(root / name / "_internal" / "config" / "bi_cm_map.json", codes, **extra)
    return root


def test_migration_frozen_scans_versions_newest_first_excluding_running(tmp_path):
    root = _versions(tmp_path, {
        "2026-12-08.2120": {"9001": "Fake Person Old"},
        "2026-12-09.2151": {"9001": "Fake Person Newest"},
        "2026-12-9.1": {"9001": "Fake Person String"},  # a string sort would pick this one
        "2026-12-10.9": FAKE,  # the running version ships the example only
        "2026-12-10.10": None,  # newer, no map
    })
    exe = root / "2026-12-10.9" / "ACL.exe"
    sources = paths._bi_cm_map_version_sources(str(exe), True)
    assert root / "2026-12-10.9" / "_internal/config/bi_cm_map.json" not in sources
    names = [s.parents[2].name for s in sources]
    assert names == ["2026-12-10.10", "2026-12-09.2151", "2026-12-9.1", "2026-12-08.2120"]
    assert [s for s in sources if s.exists()][0] == root / "2026-12-09.2151" / "_internal/config/bi_cm_map.json"
    assert sources.index(root / "2026-12-09.2151" / "_internal/config/bi_cm_map.json") < \
        sources.index(root / "2026-12-08.2120" / "_internal/config/bi_cm_map.json")
    assert paths.migrate_legacy_bi_cm_map(sources)
    assert cm_map.load_cm_map() == {"9001": "Fake Person Newest"}


def test_migration_version_sources_need_a_versions_folder(tmp_path):
    exe = tmp_path / "somewhere" / "app" / "ACL.exe"
    exe.parent.mkdir(parents=True)
    assert paths._bi_cm_map_version_sources(str(exe), True) == []


def test_migration_not_frozen_never_scans_versions(tmp_path):
    root = _versions(tmp_path, {"2026-12-09.2151": OTHER, "2026-12-10.9": None})
    assert paths._bi_cm_map_version_sources(str(root / "2026-12-10.9" / "ACL.exe"), False) == []


def test_git_source_reads_parent_of_deleting_commit(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    calls = []
    blob = json.dumps({"codes": OTHER}).encode("utf-8")

    def run(args, **kw):
        calls.append((args, kw))
        if "log" in args:
            return SimpleNamespace(returncode=0, stdout=b"abc123\n", stderr=b"")
        return SimpleNamespace(returncode=0, stdout=blob, stderr=b"")

    assert paths._bi_cm_map_git_source(repo, run=run) == blob
    log_args, show_args = calls[0][0], calls[1][0]
    assert log_args[:3] == ["git", "-C", str(repo)] and "--diff-filter=D" in log_args
    assert log_args[-2:] == ["--", "config/bi_cm_map.json"]
    assert show_args[-1] == "abc123^:config/bi_cm_map.json"
    assert all(kw.get("timeout") == 10 for _, kw in calls)
    # The bytes come straight into the migration: no temp file with the map is written.
    assert sorted(p.name for p in tmp_path.rglob("*") if p.is_file()) == []
    assert paths.migrate_legacy_bi_cm_map([paths._bi_cm_map_git_source(repo, run=run)])
    assert cm_map.load_cm_map() == OTHER
    # Failures are skipped, never raised.
    for broken in (lambda *a, **k: (_ for _ in ()).throw(subprocess.TimeoutExpired("git", 10)),
                   lambda *a, **k: (_ for _ in ()).throw(OSError("no git")),
                   lambda *a, **k: SimpleNamespace(returncode=128, stdout=b"", stderr=b"fatal")):
        assert paths._bi_cm_map_git_source(repo, run=broken) is None
    empty_log = lambda args, **kw: SimpleNamespace(returncode=0, stdout=b"\n", stderr=b"")  # noqa: E731
    assert paths._bi_cm_map_git_source(repo, run=empty_log) is None
    assert paths._bi_cm_map_git_source(tmp_path / "no-git", run=run) is None


def test_default_sources_order_and_frozen_gate(tmp_path, monkeypatch):
    # The real builder (conftest stubs only `_bi_cm_map_sources`), every input faked.
    real = paths._bi_cm_map_sources_default
    seen = {}
    monkeypatch.setattr(paths, "BI_CM_MAP_LEGACY", str(tmp_path / "legacy.json"))
    monkeypatch.setattr(paths, "_bi_cm_map_git_source", lambda repo, **kw: seen.setdefault("git", b"{}"))
    monkeypatch.setattr(paths, "_bi_cm_map_version_sources",
                        lambda exe, frozen: seen.setdefault("exe", exe) and [tmp_path / "v.json"] if frozen else [])
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    built = real()
    assert built[0] == tmp_path / "legacy.json" and len(built) == 2 and callable(built[1])
    assert "git" not in seen  # lazy: git has not run yet
    assert built[1]() == b"{}" and "git" in seen
    # A valid checkout file wins and git never runs.
    seen.clear()
    _write_map(tmp_path / "legacy.json", FAKE)
    assert paths.migrate_legacy_bi_cm_map(real())
    assert "git" not in seen
    _local().unlink()
    seen.clear()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert real() == [tmp_path / "legacy.json", tmp_path / "v.json"]
    assert "git" not in seen  # a frozen build has no checkout history to read
    assert seen["exe"] == sys.executable


def test_migration_never_raises(tmp_path, monkeypatch):
    def deny(*a, **kw):
        raise PermissionError("denied")

    monkeypatch.setattr(paths, "_atomic_write", deny)
    note = paths.migrate_legacy_bi_cm_map([_write_map(tmp_path / "a.json", FAKE)])
    assert "could not" in note and "Example Manager" not in note
    assert not _local().exists()
    monkeypatch.setattr(paths, "_bi_cm_map_sources", deny)
    assert "could not" in paths.migrate_legacy_bi_cm_map()


def test_prepare_config_dir_runs_migration_and_survives_failure(monkeypatch):
    calls = []
    monkeypatch.setattr(paths, "migrate_legacy_bi_cm_map", lambda sources=None: calls.append(1) or "copied")
    result = config_unify.prepare_config_dir()
    assert calls == [1] and not result.warnings
    calls.clear()

    def boom(sources=None):
        calls.append(1)
        raise RuntimeError("boom")

    monkeypatch.setattr(paths, "migrate_legacy_bi_cm_map", boom)
    after = []
    monkeypatch.setattr(paths, "is_virtualized_environment", lambda: after.append(1) or False)
    result = config_unify.prepare_config_dir()
    assert calls == [1]
    assert after == [1] and result.warnings == []  # the steps after the migration still ran
    assert Path(result.config_dir) == Path(paths.get_local_config_dir())


# ── D5: the team connection sheet delivers the map (fake sheet only) ───────

FAKE_TOKEN = "ghp_FAKEFAKEFAKEFAKEFAKEFAKE0000"
BI_ROWS = [["BI_MYSQL_HOST", "bi.example.invalid"], ["BI_MYSQL_USER", "fake_user"],
           ["BI_MYSQL_PASSWORD", "fake-bi-password-xyz"]]
MAP_ROWS = [["BI_CM_9001", "Example Manager A"], ["BI_CM_9002", "Example Manager B"]]


class FakeSheet:
    def __init__(self, rows=None):
        self.rows, self.updated, self.cleared = rows or [], None, False

    def spreadsheets(self):
        return self

    def values(self):
        return self

    def get(self, **kw):
        return self

    def clear(self, **kw):
        self.cleared = True
        return self

    def update(self, **kw):
        self.updated = kw
        return self

    def execute(self):
        return {"values": self.rows}


@pytest.fixture
def sheet_env(monkeypatch):
    from config import token_vault
    from src.analysis_agent import connection_settings as cs

    for key in (*cs.ALLOWED_KEYS, "MULTILOGIN_AUTOMATION_TOKEN_A", "MULTILOGIN_AUTOMATION_TOKEN_B"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("ACL_CONNECTION_SHEET_ID", "sheet-id-not-secret")
    monkeypatch.setattr(token_vault, "available", lambda: False)
    written = []
    return cs, written, lambda values: written.append(dict(values))


def test_sheet_map_rows_written_to_local_map_and_not_env(sheet_env):
    cs, written, writer = sheet_env
    result = cs.sign_in(writer=writer, service=FakeSheet(BI_ROWS + MAP_ROWS))
    assert result["cm_map"] == 2
    assert cm_map.load_cm_map() == FAKE
    assert written and not any(k.startswith("BI_CM_") for w in written for k in w)
    assert "Example Manager" not in json.dumps(result)
    # Same rows again: the file is not rewritten.
    stamp = _local().stat().st_mtime_ns
    cs.apply(cs.read_remote(FakeSheet(BI_ROWS + MAP_ROWS)), writer)
    assert _local().stat().st_mtime_ns == stamp


def test_sheet_without_map_rows_leaves_local_map_untouched(sheet_env):
    cs, _written, writer = sheet_env
    _write_map(_local(), OTHER)
    before = _local().read_bytes()
    result = cs.sign_in(writer=writer, service=FakeSheet(BI_ROWS))
    assert result["cm_map"] == 0
    assert _local().read_bytes() == before


def test_sheet_with_only_map_rows_is_not_an_error(sheet_env):
    cs, written, writer = sheet_env
    result = cs.sign_in(writer=writer, service=FakeSheet(MAP_ROWS))
    assert result["updated"] == 0 and result["cm_map"] == 2
    assert written == []
    assert cm_map.load_cm_map() == FAKE
    with pytest.raises(cs.SettingsError, match="no connection settings yet"):
        cs.read_remote(FakeSheet([["SOMETHING_ELSE", "x"]]))


@pytest.mark.parametrize("row", [["BI_CM_", "Example Manager C"], ["BI_CM_12x", "Example Manager C"],
                                 ["BI_CM_123456789", "Example Manager C"], ["BI_CM_9003", ""],
                                 ["BI_CM_9003", "9 Example"], ["BI_CM_9003", "<script>"],
                                 ["BI_CM_9003", "A" * 65], ["BI_CM_9003", "Line\u2028Break"]])
def test_invalid_map_row_is_ignored(sheet_env, row):
    cs, written, writer = sheet_env
    cs.sign_in(writer=writer, service=FakeSheet(BI_ROWS + MAP_ROWS + [row]))
    assert cm_map.load_cm_map() == FAKE
    assert written and written[0]["BI_MYSQL_HOST"] == "bi.example.invalid"


def test_sheet_map_with_cyrillic_and_apostrophe_names_is_accepted(sheet_env):
    cs, _written, writer = sheet_env
    names = [["BI_CM_9004", "\u0422\u0435\u0441\u0442 \u041f\u0440\u0438\u043c\u0435\u0440"], ["BI_CM_9005", "O'Example Jr."],
             ["BI_CM_9006", "O\u2019Example"], ["BI_CM_9007", "\u05d3\u05d5\u05d3\u05d5 \u05d0\u05f3"],
             ["BI_CM_9008", "Example Manager 2 (Ops)"]]
    cs.sign_in(writer=writer, service=FakeSheet(BI_ROWS + names))
    assert set(cm_map.load_cm_map()) == {"9004", "9005", "9006", "9007", "9008"}


def test_refresh_on_start_writes_map_and_keeps_it_on_failure(sheet_env, monkeypatch):
    cs, _written, _writer = sheet_env
    monkeypatch.setattr(cs, "has_google_token", lambda: True)
    monkeypatch.setattr(paths, "update_machine_env", lambda values: "")
    monkeypatch.setattr(cs, "_service", lambda interactive: FakeSheet(BI_ROWS + MAP_ROWS))
    assert cs.refresh_on_start()["cm_map"] == 2
    assert cm_map.load_cm_map() == FAKE
    monkeypatch.setattr(cs, "_service", lambda interactive: FakeSheet(BI_ROWS))
    cs.refresh_on_start()
    assert cm_map.load_cm_map() == FAKE


def test_map_write_failure_keeps_env_values_and_old_map(sheet_env, monkeypatch):
    cs, written, writer = sheet_env
    _write_map(_local(), OTHER)

    def deny(*a, **kw):
        raise PermissionError("denied")

    monkeypatch.setattr(paths, "_atomic_write", deny)
    result = cs.sign_in(writer=writer, service=FakeSheet(BI_ROWS + MAP_ROWS))
    assert written and result["cm_map"] == 0
    assert cm_map.load_cm_map() == OTHER


def test_publish_writes_map_rows_and_keeps_existing_when_local_empty(sheet_env, monkeypatch):
    cs, _written, _writer = sheet_env
    monkeypatch.setenv("ACL_LIBRARY_TOKEN", FAKE_TOKEN)
    _write_map(_local(), FAKE)
    svc = FakeSheet([["ACL_LIBRARY_TOKEN", "old"], ["BI_CM_9009", "Example Manager Z"]])
    result = cs.publish(svc)
    sent = dict(map(tuple, svc.updated["body"]["values"]))
    assert sent == {"ACL_LIBRARY_TOKEN": FAKE_TOKEN, "BI_CM_9001": "Example Manager A", "BI_CM_9002": "Example Manager B"}
    assert result["cm_map"] == 2 and "Example Manager" not in json.dumps(result)
    # Local map empty (missing, broken or example): the sheet's map rows are written back as they were.
    for state in (None, "{", json.dumps({"_example": True, "codes": FAKE})):
        if state is None:
            _local().unlink(missing_ok=True)
        else:
            _local().write_text(state, encoding="utf-8")
        svc = FakeSheet([["ACL_LIBRARY_TOKEN", "old"], ["BI_CM_9009", "Example Manager Z"], ["BI_CM_bad", "x"]])
        cs.publish(svc)
        sent = dict(map(tuple, svc.updated["body"]["values"]))
        # Kept exactly, even rows this build cannot read: a publish never trims the team map.
        assert sent == {"ACL_LIBRARY_TOKEN": FAKE_TOKEN, "BI_CM_9009": "Example Manager Z", "BI_CM_bad": "x"}


def test_status_reports_map_count_without_names(sheet_env):
    cs, _written, _writer = sheet_env
    assert cs.status()["cm_map"] == 0
    line = cs.check_cm_map()
    assert not line["ok"] and line["line"] == "Manager map: missing \u2014 sign in to the team connection file"
    _write_map(_local(), FAKE)
    shown = json.dumps(cs.status()) + json.dumps(cs.check_cm_map())
    assert cs.status()["cm_map"] == 2
    assert cs.check_cm_map() == {"name": "Manager map", "ok": True, "configured": True, "line": "Manager map: 2 managers"}
    assert "Example Manager" not in shown
    _local().write_text("{", encoding="utf-8")
    broken = cs.check_cm_map()
    assert not broken["ok"] and broken["configured"] and "cannot be read" in broken["line"]
    assert "Manager map" in [c["name"] for c in cs.check_all()]
    assert "Manager map" not in [c["name"] for c in cs.check_connections()]


def test_map_values_never_reach_logs(sheet_env, caplog, monkeypatch):
    cs, _written, writer = sheet_env
    monkeypatch.setattr(cm_map, "_LOGGED", set())  # log-once state is per process; start fresh
    caplog.set_level("DEBUG")
    cs.sign_in(writer=writer, service=FakeSheet(BI_ROWS + MAP_ROWS))
    cm_map.load_cm_map()
    _local().write_text("{", encoding="utf-8")
    cm_map.load_cm_map()
    paths.migrate_legacy_bi_cm_map([_write_map(Path(paths.get_local_config_dir()) / "src" / "m.json", OTHER)])
    assert "Example Manager" not in caplog.text and "Fake Person" not in caplog.text
    assert "loaded (2 codes)" in caplog.text and "is unusable" in caplog.text  # the logs were really seen


def test_sheet_map_replaces_the_local_map_exactly(sheet_env, caplog):
    cs, _written, writer = sheet_env
    _write_map(_local(), {"9001": "Fake Person One", "9005": "Fake Person Five"})
    caplog.set_level("DEBUG")
    cs.sign_in(writer=writer, service=FakeSheet(BI_ROWS + MAP_ROWS[:1]))
    assert cm_map.load_cm_map() == {"9001": "Example Manager A"}  # the team file is the source of truth
    assert "has 1 manager codes; this computer had 2" in caplog.text
    assert "Fake Person" not in caplog.text and "Example Manager" not in caplog.text


def test_version_folders_with_equal_numbers_have_a_fixed_order(tmp_path):
    root = _versions(tmp_path, {"2026-09-03": OTHER, "2026-09-03e": {"9001": "Fake Person E"}, "2026-12-10.9": None})
    sources = paths._bi_cm_map_version_sources(str(root / "2026-12-10.9" / "ACL.exe"), True)
    assert [s.parents[2].name for s in sources] == ["2026-09-03e", "2026-09-03"]


def test_git_source_with_a_real_repository(tmp_path):
    import shutil

    if not shutil.which("git"):
        pytest.skip("git is not installed")
    repo = tmp_path / "repo"
    (repo / "config").mkdir(parents=True)

    def git(*args):
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
                        "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)

    git("init", "-q")
    assert paths._bi_cm_map_git_source(repo) is None  # no history at all
    original = json.dumps({"codes": OTHER}).encode("utf-8")
    (repo / "config" / "bi_cm_map.json").write_bytes(original)
    (repo / "README").write_text("x", encoding="utf-8")
    git("add", ".")
    git("commit", "-q", "-m", "add")
    assert paths._bi_cm_map_git_source(repo) is None  # never deleted yet: the checkout file is the source
    git("rm", "-q", "config/bi_cm_map.json")
    git("commit", "-q", "-m", "remove")
    (repo / "README").write_text("y", encoding="utf-8")
    git("commit", "-q", "-am", "later")
    assert paths._bi_cm_map_git_source(repo) == original
