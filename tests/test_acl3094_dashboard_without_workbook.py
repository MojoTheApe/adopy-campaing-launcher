"""ACL-3094: the dashboard has no Stats workbook field, hint or reader.

Fictional data only; get_cached_report and BI are stubbed; .env lives in a temporary ACL_CONFIG_DIR.
"""
from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from src.analysis_agent import bi_stats, morning_service
from src.web import app as web

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def client(monkeypatch):
    for name in ("BI_MYSQL_HOST", "BI_MYSQL_USER", "BI_MYSQL_PASSWORD", "FB_STATS_SOURCE", "FB_STATS_EXCEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(web, "_page_ready", lambda *a, **k: True)
    return TestClient(web.app, base_url="http://localhost")


def _fail_with(monkeypatch, exc):
    def boom(*a, **k):
        raise exc
    monkeypatch.setattr(web, "get_cached_report", boom)


class _Req:
    def __init__(self, body):
        self.body = body

    async def json(self):
        return self.body


@pytest.fixture()
def machine(tmp_path, monkeypatch):
    config = tmp_path / "ACL"
    config.mkdir()
    env = config / ".env"
    env.write_bytes(b"KEEP_ME=1\nFB_STATS_EXCEL=C:/old/stats.xlsx\nACL_MACHINE_LABEL=Test Person\n")
    monkeypatch.setenv("ACL_CONFIG_DIR", str(config))
    monkeypatch.delenv("FB_CREATIVES_ROOT", raising=False)
    monkeypatch.setenv("ACL_MACHINE_LABEL", "Test Person")
    return tmp_path, env


def test_not_connected_shows_sign_in(client, monkeypatch):
    _fail_with(monkeypatch, morning_service.StatsNotConnected())
    response = client.get("/")
    assert response.status_code == 200
    html = response.text
    assert "Connect statistics" in html
    for banned in ("FB_STATS_EXCEL", "workbook", "Workbook", "Excel", "No data file"):
        assert banned not in html, banned


def test_not_connected_with_broken_archive_still_shows_sign_in(client, monkeypatch):
    _fail_with(monkeypatch, morning_service.StatsNotConnected("the stats archive could not be read: DatabaseError"))
    html = client.get("/").text
    assert "Connect statistics" in html and "Excel" not in html


def test_bi_unavailable_shows_no_data_without_excel_hint(client, monkeypatch):
    monkeypatch.setenv("BI_MYSQL_HOST", "bi.invalid")
    monkeypatch.setenv("BI_MYSQL_USER", "reader")
    monkeypatch.setenv("BI_MYSQL_PASSWORD", "x")
    _fail_with(monkeypatch, bi_stats.BIUnavailable(
        "BI unavailable (TimeoutError) and the stats archive has no saved days yet"))
    html = client.get("/").text
    assert "No data file" in html and "BI unavailable (TimeoutError)" in html
    for banned in ("FB_STATS_EXCEL", "workbook", "Excel"):
        assert banned not in html, banned


def test_other_missing_file_is_no_data_not_sign_in(client, monkeypatch):
    # The sign-in screen answers the type, not a message text (ACL-3094 R2).
    _fail_with(monkeypatch, FileNotFoundError("BI is not connected on this computer"))
    html = client.get("/").text
    assert "No data file" in html and "Connect statistics" not in html


def test_machine_paths_get_has_no_stats_workbook(machine):
    body = json.loads(web.api_machine_paths().body)
    assert body["ok"]
    assert not [key for key in body if key.startswith("stats_workbook")]
    assert {"creatives_folder", "creatives_folder_found", "manager_name"} <= set(body)


def test_machine_paths_post_ignores_stats_workbook(machine, monkeypatch):
    _, env = machine
    before = env.read_bytes()
    cleared = []
    monkeypatch.setattr(web, "cache_clear", lambda **kw: cleared.append(kw))
    response = asyncio.run(web.api_save_machine_paths(_Req({"stats_workbook": "C:/x.xlsx"})))
    assert response.status_code == 400
    assert json.loads(response.body)["error"] == "Nothing to change"
    assert env.read_bytes() == before
    assert cleared == []


def test_machine_paths_post_creatives_still_saves(machine, monkeypatch):
    root, env = machine
    cleared = []
    monkeypatch.setattr(web, "cache_clear", lambda **kw: cleared.append(kw))
    folder = root / "Creatives"
    response = asyncio.run(web.api_save_machine_paths(
        _Req({"creatives_folder": str(folder), "stats_workbook": "C:/ignored.xlsx"})))
    assert response.status_code == 200
    body = json.loads(response.body)
    assert body["ok"] and body["creatives_created"] and "stats_changed" not in body
    text = env.read_text(encoding="utf-8")
    assert "FB_CREATIVES_ROOT=" in text
    assert "ACL_MACHINE_LABEL=Test Person" in text  # the folder did not land in the name
    assert "FB_STATS_EXCEL=C:/old/stats.xlsx" in text  # untouched (D5)
    assert "ignored.xlsx" not in text
    assert cleared == []


def test_creative_brief_never_reads_workbook(monkeypatch, tmp_path):
    image = tmp_path / "MX_Amazon_x.jpg"
    image.write_bytes(b"")
    monkeypatch.setattr(pd, "read_excel", lambda *a, **k: pytest.fail("workbook read"))
    monkeypatch.setattr(web, "find_creative_file", lambda name: image)
    monkeypatch.setattr(web, "scan_file", lambda path: {"interest": "x", "text_segment": "OTHER", "country_code": "MX"})
    monkeypatch.setattr(web, "build_audience_profile", lambda *a: {})
    monkeypatch.setattr(web, "vision_analyze", lambda path: {})
    seen = []
    monkeypatch.setattr(web, "generate_brief", lambda scan, vision, stats, audience: seen.append(stats) or {})
    _fail_with(monkeypatch, morning_service.StatsNotConnected())
    monkeypatch.setattr(web, "_page_ready", lambda *a, **k: True)
    TestClient(web.app, base_url="http://localhost").get("/brief", params={"creative": "MX_Amazon_x"})
    assert seen and seen[0]["excel_found"] is False and seen[0]["by_interest"] == []


def test_report_page_has_no_workbook_field():
    report = (ROOT / "src/web/templates/report.html").read_text(encoding="utf-8")
    assert 'id="mp-stats"' not in report
    assert "Stats workbook" not in report
    assert "stats_workbook" not in report
    assert "AMAP_BOOK_SOURCE" not in report and "empty_source_is_workbook" not in report
    loading = (ROOT / "src/web/templates/loading.html").read_text(encoding="utf-8")
    assert "stats workbook" not in loading.lower()
    error = (ROOT / "src/web/templates/error.html").read_text(encoding="utf-8")
    assert "FB_STATS_EXCEL" not in error


def test_source_name_for_saved_workbook_rows():
    from src.analysis_agent import bi_compare

    assert bi_compare.SOURCE_NAMES["workbook"] == "Saved history"
    info = bi_compare.provenance("workbook")
    assert info["source"] == "Saved history" and info["description"] == "the saved history"


def test_correlate_without_df_reads_nothing(monkeypatch):
    from src.creative_agent import stats_correlator

    monkeypatch.setattr(pd, "read_excel", lambda *a, **k: pytest.fail("workbook read"))
    assert stats_correlator.correlate("x", "OTHER", "MX") == {
        "by_interest": [], "by_text_segment": [], "cell": {}, "best_creative": "", "excel_found": False,
    }


_BANNED = re.compile(r"FB_STATS_EXCEL|get_excel_path|cursor example|stats_workbook", re.IGNORECASE)


def _runtime_files():
    files = list((ROOT / "src").rglob("*.py"))
    files += list((ROOT / "src/web/templates").glob("*.html"))
    files += [ROOT / "config/paths.py", ROOT / "serve.py", ROOT / "scripts/acl_doctor.py", ROOT / ".env.example"]
    files += list((ROOT / "packaging/windows").glob("*.py"))
    return files


def test_no_runtime_reference_to_workbook():
    hits = []
    for path in _runtime_files():
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _BANNED.search(line):
                hits.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()}")
    assert hits == []


REMOVED_SCRIPTS = (
    "run_morning.py", "run_upload_interactive.py", "run_analysis_then_upload.py",
    "analysis_agent/build_marketing_director_report.py", "scripts/_ecuador_targets_report.py",
    "scripts/_mx_amazon_breakdown.py", "scripts/export_report.py", "scripts/sync_creatives_from_excel.py",
    ".cursor/commands/run-morning.md", ".cursor/commands/marketing-director-report.md",
    ".cursor/rules/marketing-director-report.mdc",
)


def test_removed_scripts_are_gone():
    assert [name for name in REMOVED_SCRIPTS if (ROOT / name).exists()] == []
    bare = subprocess.run([sys.executable, str(ROOT / "run.py")], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=60)
    assert bare.returncode == 2
    assert "upload-plan" in bare.stdout
    for gone in ("analyze", "morning", "upload-bridge", "FB_STATS_EXCEL"):
        assert gone not in bare.stdout, gone
    legacy = subprocess.run([sys.executable, str(ROOT / "run.py"), "--country", "all"], capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=60)
    assert legacy.returncode == 2  # no silent "analyze" any more


def test_creative_diary_script_still_starts():
    shown = subprocess.run([sys.executable, str(ROOT / "scripts/sync_creative_archive.py"), "--help"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert shown.returncode == 0, shown.stderr


@pytest.fixture()
def real_cache(monkeypatch, tmp_path):
    """The real cache and loader; only BI and GSheet are cut off. Fictional archive in tmp_path."""
    from copy import deepcopy

    from src.web import cache

    monkeypatch.setenv("BI_ARCHIVE_PATH", str(tmp_path / "archive.sqlite3"))
    monkeypatch.delenv("BI_STATS_ALL_CMS", raising=False)
    monkeypatch.setattr(bi_stats, "fetch_raw", lambda cfg=None: pytest.fail("BI must not be asked"))
    monkeypatch.setattr(bi_stats, "fetch_revision", lambda cfg=None: pytest.fail("BI must not be asked"))
    monkeypatch.setattr(morning_service, "fetch_account_rows", lambda **kw: [])
    monkeypatch.setattr(cache, "_CACHE", deepcopy(cache._CACHE))
    cache.cache_clear()
    return tmp_path / "archive.sqlite3"


def test_empty_archive_page_shows_sign_in_through_real_cache(client, real_cache):
    html = client.get("/").text
    assert "Connect statistics" in html and "No data file" not in html


def test_corrupt_archive_page_shows_sign_in_through_real_cache(client, real_cache):
    real_cache.write_bytes(b"not a sqlite database, just junk bytes" * 8)
    html = client.get("/").text
    assert "Connect statistics" in html and "No data file" not in html


def test_saved_days_page_shows_note_and_saved_history(client, real_cache):
    from tests.test_acl3094_stats_without_workbook import _seed_saved_workbook_rows

    today = pd.Timestamp.today().normalize()
    _seed_saved_workbook_rows([(today - pd.Timedelta(days=n)).date() for n in (1, 2)])
    html = client.get("/").text
    assert "BI is not connected on this computer — showing saved days." in html
    assert "Saved history" in html
    assert "Connect statistics" not in html


_VISIBLE_FILES = [
    *sorted((ROOT / "src/web/templates").glob("*.html")),
    *sorted((ROOT / "src/web/static").glob("*.js")),
    ROOT / "src/analysis_agent/rules/evidence.py",
]
# A quoted string or an HTML text node that says "workbook" as a word.
# Identifiers (not_in_workbook, workbook_alias, workbook_through) are not words.
_VISIBLE_WORKBOOK = re.compile(
    r"'[^'\n]*{w}[^'\n]*'|\"[^\"\n]*{w}[^\"\n]*\"|>[^<>\n]*{w}[^<>\n]*<".replace("{w}", r"(?<![-\w])workbook(?![-\w])"),
    re.IGNORECASE,
)


def _strip_comments(path: Path, text: str) -> str:
    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("//", "#", "/*", "*", "{#")):
            lines.append("")
            continue
        if path.suffix in (".js", ".html"):
            line = re.sub(r"\s//\s.*$", "", line)
        if path.suffix == ".py":
            line = re.sub(r"\s#\s.*$", "", line)
        lines.append(line)
    return "\n".join(lines)


def test_no_visible_text_says_workbook():
    # D6 (review F2): the owner reads "statistics" / "saved history", never "workbook".
    hits = []
    for path in _VISIBLE_FILES:
        text = _strip_comments(path, path.read_text(encoding="utf-8"))
        for n, line in enumerate(text.splitlines(), 1):
            for m in _VISIBLE_WORKBOOK.finditer(line):
                hits.append(f"{path.relative_to(ROOT)}:{n}: {m.group(0)[:90]}")
    assert hits == []


def test_creative_brief_without_statistics_never_mentions_excel(monkeypatch, tmp_path):
    # Review F1: the real brief text, with statistics unavailable and with no matching rows.
    from src.creative_agent import prompt_generator

    monkeypatch.setattr(prompt_generator, "_OUTPUT_DIR", tmp_path / "out")
    image = tmp_path / "MX_Amazon_x.jpg"
    image.write_bytes(b"")
    monkeypatch.setattr(web, "find_creative_file", lambda name: image)
    monkeypatch.setattr(web, "scan_file", lambda path: {
        "interest": "x", "text_segment": "OTHER", "country_code": "MX", "media_type": "image"})
    monkeypatch.setattr(web, "build_audience_profile", lambda *a: {})
    monkeypatch.setattr(web, "vision_analyze", lambda path: {})
    seen = []
    real = prompt_generator.generate_brief
    monkeypatch.setattr(web, "generate_brief", lambda *a: seen.append(real(*a)) or seen[-1])
    monkeypatch.setattr(web, "_page_ready", lambda *a, **k: True)
    client = TestClient(web.app, base_url="http://localhost")

    _fail_with(monkeypatch, morning_service.StatsNotConnected())
    client.get("/brief", params={"creative": "MX_Amazon_x"})
    assert seen, "brief not generated"
    unavailable = seen[-1]["markdown"]
    assert "Excel" not in unavailable and "Statistics are not available" in unavailable

    empty = pd.DataFrame()  # statistics loaded, no rows for the period
    monkeypatch.setattr(web, "get_cached_report", lambda *a, **k: ({}, empty, []))
    client.get("/brief", params={"creative": "MX_Amazon_x"})
    no_rows = seen[-1]["markdown"]
    assert "Excel" not in no_rows and "No statistics for this interest" in no_rows
