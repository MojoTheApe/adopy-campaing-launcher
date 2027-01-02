# -*- coding: utf-8 -*-
"""ACL-3752: занятый файл - короткое сообщение без чужого имени; перенос аккаунтов не теряет прежние записи."""
from __future__ import annotations

import json
import threading
import time

import pytest
from starlette.testclient import TestClient

from config.paths import get_ad_account_map_path
from src.web import account_move, user_accounts as ua
from src.web import app as web_app
from tests.test_acl3603_accounts_follow_the_person import A, computer, hub, sign_in  # noqa: F401
from tests.test_acl3749_busy_queue_file import _busy


@pytest.fixture
def person(hub, computer):
    computer()
    sign_in(A)
    ua.queue_pending(A, [{"account_name": "Waits 1"}])
    ua._save_state(["Kept 1"], "e1")


@pytest.fixture
def client():
    return TestClient(web_app.app, base_url="http://127.0.0.1:8765", raise_server_exceptions=False)


def _is_busy(answer):
    assert answer.status_code == 503, answer.text[:400]
    assert web_app.BUSY_DATA_MESSAGE in answer.text
    assert ".csv" not in answer.text and "Excel" not in answer.text and ".json" not in answer.text


@pytest.mark.parametrize("name", [ua._STATE_FILE, ua._PENDING_FILE])
def test_home_says_the_data_is_busy(person, client, monkeypatch, name):
    monkeypatch.setattr(web_app, "_page_ready", lambda *a: True)
    _busy(monkeypatch, name)
    answer = client.get("/", headers={"accept": "text/html"})
    _is_busy(answer)
    assert answer.headers["content-type"].startswith("text/html")


@pytest.mark.parametrize("name", [ua._STATE_FILE, ua._PENDING_FILE])
def test_accounts_overview_says_the_data_is_busy(person, client, monkeypatch, name):
    _busy(monkeypatch, name)
    answer = client.get("/api/accounts-overview")
    _is_busy(answer)
    assert answer.json()["ok"] is False


def test_rules_say_the_data_is_busy(person, client, monkeypatch):
    from src.analysis_agent.rules.store import RulesStore

    from src.web import campaign_commands

    monkeypatch.setattr(campaign_commands, "bound_to_loopback", lambda: True)
    RulesStore().create_rule("Alex", {"name": "x"})
    _busy(monkeypatch, "rules.json")
    _is_busy(client.get("/rules/overview"))


def _patch(client):
    return client.post("/account-map-patch", json={"account_name": "Acc 1", "country": "CL"},
                       headers={"origin": "http://127.0.0.1:8765"})


def test_map_patch_says_the_data_is_busy(person, client, monkeypatch):
    _busy(monkeypatch, ua._STATE_FILE)
    _is_busy(_patch(client))
    assert "Acc 1" in open(get_ad_account_map_path(), encoding="utf-8-sig").read()


def test_the_wait_of_a_map_patch_does_not_block_other_requests(person, client, monkeypatch):
    _busy(monkeypatch, ua._STATE_FILE)
    with client:                                     # один цикл событий на все запросы
        done: list[float] = []
        slow = threading.Thread(target=lambda: done.append(_patch(client).status_code), daemon=True)
        slow.start()
        time.sleep(0.3)                              # патч уже ждёт занятый файл
        started = time.monotonic()
        client.get("/report/no-such-route")
        quick = time.monotonic() - started
        still_waiting = slow.is_alive()
        slow.join(20)
    assert still_waiting and quick < 0.5, quick
    assert done == [503]


def test_a_busy_set_aside_list_keeps_the_older_entries(person, monkeypatch):
    account_move.set_aside([{"reason": "older"}])
    path = account_move._base() / account_move.LEFT_FILE
    before = path.read_bytes()
    with monkeypatch.context() as busy:
        _busy(busy, path.name)
        with pytest.raises(OSError):
            account_move.set_aside([{"reason": "newer"}])
    assert path.read_bytes() == before
    account_move.set_aside([{"reason": "newer"}])
    assert [e["reason"] for e in json.loads(path.read_text("utf-8"))["entries"]] == ["older", "newer"]


@pytest.mark.parametrize("name", ["account_notes.json", "history"])
def test_a_busy_own_file_is_not_rewritten_by_the_one_time_copy(person, monkeypatch, name):
    from pathlib import Path

    from config import paths, signed_in

    history = name == "history"
    name = Path(paths.get_publish_history_path()).name if history else name
    base = account_move._base() / signed_in.FOLDER / signed_in.BEFORE
    base.mkdir(parents=True, exist_ok=True)
    mine, own = Path(paths.person_dir()) / name, base / name
    if history:
        own.write_text('{"account_label": "Acc 1", "n": 1}\n', "utf-8")
        mine.write_text('{"account_label": "Acc 1", "n": 2}\n', "utf-8")
    else:
        own.write_text('{"notes": {"Acc 1": "before"}}', "utf-8")
        mine.write_text('{"notes": {"Acc 2": "mine"}}', "utf-8")
    before = mine.read_bytes()
    with monkeypatch.context() as busy:
        real = {m: getattr(Path, m) for m in ("read_text", "read_bytes")}
        for method, read in real.items():
            def busy_read(self, *a, _read=read, **k):
                if self == mine:
                    raise PermissionError(13, "busy")
                return _read(self, *a, **k)

            busy.setattr(Path, method, busy_read)
        with pytest.raises(OSError):
            account_move._copy_here(["account_name"], [{"account_name": "Acc 1"}], [])
    assert mine.read_bytes() == before
