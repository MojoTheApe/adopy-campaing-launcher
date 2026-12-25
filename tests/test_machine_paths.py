"""Пути этой машины меняются в дешборде, а не в .env (ACL-1239).

ACL-3094: книги статистики здесь больше нет — только папка Creatives и имя.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from src.web import machine_paths as mp


@pytest.fixture
def machine(tmp_path, monkeypatch):
    config = tmp_path / "ACL"
    config.mkdir()
    (config / ".env").write_text("KEEP_ME=1\n", encoding="utf-8")
    monkeypatch.setenv("ACL_CONFIG_DIR", str(config))
    monkeypatch.delenv("FB_STATS_EXCEL", raising=False)
    monkeypatch.delenv("FB_CREATIVES_ROOT", raising=False)
    return tmp_path, config / ".env"


def test_the_creatives_folder_is_saved_to_the_machine_env_and_applied_at_once(machine):
    root, env = machine
    result = mp.save(creatives_folder=f'"{root / "Docs" / "Creatives"}"')
    assert result["creatives_created"] and (root / "Docs" / "Creatives").is_dir()
    assert "stats_workbook" not in result and "stats_changed" not in result
    text = env.read_text(encoding="utf-8")
    assert "KEEP_ME=1" in text and "FB_CREATIVES_ROOT=" in text and "FB_STATS_EXCEL" not in text
    assert mp.current()["creatives_folder"] == str((root / "Docs" / "Creatives").resolve())


def test_a_bad_name_changes_nothing(machine):
    root, env = machine
    with pytest.raises(mp.MachinePathError):
        mp.save(creatives_folder=str(root / "Creatives"), manager="x")
    assert env.read_text(encoding="utf-8") == "KEEP_ME=1\n"
    assert not (root / "Creatives").exists()


def test_a_file_is_not_accepted_as_the_creatives_folder(machine):
    root, _ = machine
    (root / "not-a-folder").write_text("x", encoding="utf-8")
    with pytest.raises(mp.MachinePathError, match="not a folder"):
        mp.save(creatives_folder=str(root / "not-a-folder"))


def test_the_route_saves_and_explains_errors(machine, monkeypatch):
    from src.web import app as web

    root, _ = machine
    cleared = []
    monkeypatch.setattr(web, "cache_clear", lambda **kw: cleared.append(kw))

    class Req:
        def __init__(self, body): self.body = body
        async def json(self): return self.body

    (root / "a-file").write_text("x", encoding="utf-8")
    bad = asyncio.run(web.api_save_machine_paths(Req({"creatives_folder": str(root / "a-file")})))
    assert bad.status_code == 400 and "not a folder" in json.loads(bad.body)["error"]
    assert asyncio.run(web.api_save_machine_paths(Req({"creatives_folder": 5}))).status_code == 400
    # ACL-3094: an old tab's workbook path changes nothing and rebuilds nothing.
    nothing = asyncio.run(web.api_save_machine_paths(Req({"stats_workbook": str(root / "stats.xlsx")})))
    assert nothing.status_code == 400 and json.loads(nothing.body)["error"] == "Nothing to change"
    ok = json.loads(asyncio.run(web.api_save_machine_paths(Req({"creatives_folder": str(root / "C")}))).body)
    assert ok["creatives_created"] and "stats_changed" not in ok and cleared == []
    listing = json.loads(web.api_machine_paths().body)
    assert listing["creatives_folder_found"] and "stats_workbook_found" not in listing


def test_the_accounts_view_offers_the_creatives_field_only():
    from pathlib import Path
    html = (Path(__file__).resolve().parents[1] / "src/web/templates/report.html").read_text(encoding="utf-8")
    panel = html[html.index('id="view-accounts"'):html.index('id="view-targets"')]
    assert 'id="mp-stats"' not in panel and 'id="mp-creatives"' in panel and 'id="mp-save"' in panel


def test_the_manager_name_is_saved_as_the_run_report_label(machine, monkeypatch):
    """ACL-1447: имя менеджера — тег `manager` событий Sentry этой машины."""
    from src.web import app as web

    _, env = machine
    monkeypatch.delenv("ACL_MACHINE_LABEL", raising=False)
    monkeypatch.setenv("MY_CM_NAME", "Alex")
    assert mp.current()["manager_name"] == "Alex"  # до сохранения — имя входа

    class Req:
        def __init__(self, body): self.body = body
        async def json(self): return self.body

    ok = json.loads(asyncio.run(web.api_save_machine_paths(Req({"manager_name": "  Alex   K "}))).body)
    assert ok["ok"] and ok["manager_name"] == "Alex K" and "stats_changed" not in ok
    text = env.read_text(encoding="utf-8")
    assert 'ACL_MACHINE_LABEL="Alex K"' in text and "KEEP_ME=1" in text
    assert "MY_CM_NAME" not in text  # чьи аккаунты в отчёте — не меняется

    for bad in ("x", "a" * 61, 'Alex"=1'):
        with pytest.raises(mp.MachinePathError):
            mp.save(manager=bad)
    assert asyncio.run(web.api_save_machine_paths(Req({"manager_name": 5}))).status_code == 400
    assert 'ACL_MACHINE_LABEL="Alex K"' in env.read_text(encoding="utf-8")


def test_the_accounts_view_offers_the_manager_name():
    from pathlib import Path
    html = (Path(__file__).resolve().parents[1] / "src/web/templates/report.html").read_text(encoding="utf-8")
    panel = html[html.index('id="view-accounts"'):html.index('id="view-targets"')]
    assert 'id="mp-manager"' in panel
    assert "body.manager_name" in html
