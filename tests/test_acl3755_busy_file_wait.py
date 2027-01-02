# -*- coding: utf-8 -*-
"""ACL-3755: ожидание занятого файла не держит сервер; перенос не дублирует записи; «занято» - не «пусто».

Настоящие файлы в папке теста; хаб подменён, сети нет.
"""
from __future__ import annotations

import asyncio
import csv
import json
import shutil
import subprocess
import time
from pathlib import Path

import httpx
import pytest

from config.paths import get_ad_account_map_path
from src.web import account_move, user_accounts as ua
from src.web import app as web_app
from tests.test_acl3603_accounts_follow_the_person import A, computer, hub, sign_in  # noqa: F401
from tests.test_acl3749_busy_queue_file import _busy

REPORT = Path(__file__).resolve().parent.parent / "src" / "web" / "templates" / "report.html"


@pytest.fixture
def person(hub, computer, monkeypatch):
    computer()
    hub.give(A, "Main 1", page_id="100", profile_id="p")
    sign_in(A)
    ua.sync()
    real = type(hub).__call__

    def with_remove(self, method, url, headers, body):
        if url.endswith("/v1/my-accounts/remove"):
            for name in json.loads(body)["account_names"]:
                self.rows[A][name]["removed_at"] = "x"
            return 200, {}, {"ok": True}
        return real(self, method, url, headers, body)

    monkeypatch.setattr(type(hub), "__call__", with_remove)
    return hub


def _run(*steps):
    """Запросы на одном цикле событий: (пауза перед запросом, путь, тело)."""
    async def go():
        transport = httpx.ASGITransport(app=web_app.app, client=("127.0.0.1", 1))
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            tasks, started = [], asyncio.get_running_loop().time()
            for pause, path, body in steps:
                await asyncio.sleep(pause)
                send = client.post(path, json=body) if body is not None else client.get(path)
                tasks.append(asyncio.create_task(send))
            await asyncio.wait([tasks[-1]])
            took = asyncio.get_running_loop().time() - started
            first_done = tasks[0].done()
            return [r.status_code for r in await asyncio.gather(*tasks)], took, first_done

    return asyncio.run(go())


def _busy_for(monkeypatch, seconds: float):
    """Файл состояния занят `seconds` секунд."""
    until, real = time.monotonic() + seconds, Path.read_bytes

    def read(self):
        if self.name == ua._STATE_FILE and time.monotonic() < until:
            raise PermissionError(13, "busy")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read)


def _page():
    with open(get_ad_account_map_path(), encoding="utf-8-sig", newline="") as f:
        return {r["account_name"]: r["page_id"] for r in csv.DictReader(f)}


PATCH = "/account-map-patch"


def test_the_wait_does_not_block_other_requests(person, monkeypatch):
    _busy_for(monkeypatch, 0.8)
    codes, took, patch_done = _run((0, PATCH, {"account_name": "Main 1", "page_id": "5"}),
                                   (0.2, "/report/no-such-route", None))
    assert codes == [200, 404] and not patch_done and took < 0.6, took


def test_an_account_removed_during_the_wait_stays_removed(person, monkeypatch):
    real = ua.restore

    def slow(names, **kwargs):
        time.sleep(0.4)               # сохранение ждёт занятый файл, пока приходит удаление
        real(names, **kwargs)

    monkeypatch.setattr(ua, "restore", slow)
    codes, _took, _done = _run((0, PATCH, {"account_name": "Main 1", "page_id": "5"}),
                               (0.2, "/account-map-remove", {"account_name": "Main 1"}))
    assert codes == [200, 200]
    assert ua.is_removed("Main 1")
    ua.sync()
    assert "Main 1" not in person.names(A) and "Main 1" not in _page()


def test_of_two_quick_saves_the_later_one_wins(person, monkeypatch):
    read, answer, reads = ua.is_on_hub, type(person).__call__, []

    def slow_first(name):
        reads.append(name)
        if len(reads) == 1:
            time.sleep(0.4)           # первое сохранение читает дольше второго
        return read(name)

    def late_answer(self, method, url, headers, body):
        done = answer(self, method, url, headers, body)
        if url.endswith("/v1/my-accounts/binding") and b"1002" in body:
            time.sleep(0.6)           # хаб уже принял второе, ответ ещё в пути
        return done

    monkeypatch.setattr(ua, "is_on_hub", slow_first)
    monkeypatch.setattr(type(person), "__call__", late_answer)
    codes, _took, _done = _run((0, PATCH, {"account_name": "Main 1", "page_id": "1001"}),
                               (0.1, PATCH, {"account_name": "Main 1", "page_id": "1002"}))
    assert codes == [200, 200]
    assert person.rows[A]["Main 1"]["page_id"] == _page()["Main 1"] == "1002"


def test_saves_of_different_accounts_do_not_wait_for_each_other(person, monkeypatch):
    answer = type(person).__call__

    def slow(self, method, url, headers, body):
        if url.endswith("/v1/my-accounts/add"):
            time.sleep(0.6)
        return answer(self, method, url, headers, body)

    monkeypatch.setattr(type(person), "__call__", slow)
    codes, took, _done = _run(*[(0, PATCH, {"account_name": f"New {i}", "page_id": "5"}) for i in range(3)])
    assert codes == [200, 200, 200] and took < 1.5, took
    assert not len(web_app._save_turns)


def test_a_repeated_move_does_not_keep_the_same_rows_twice(person, monkeypatch):
    Path(get_ad_account_map_path()).write_text("account_name,ad_account_id\nAcc 1,1\n", "utf-8")
    ua.queue_pending(ua.UNSIGNED, [{"account_name": "Acc 1"}])
    monkeypatch.setattr(account_move, "_first", lambda label, me: False)
    left = account_move._base() / account_move.LEFT_FILE

    def entries():
        return json.loads(left.read_text("utf-8"))["entries"] if left.exists() else []

    state = account_move._base() / ua._STATE_FILE
    state.write_text('{"names": []}', "utf-8")
    with monkeypatch.context() as busy:          # занят файл, который читают перед записью
        real = Path.read_bytes
        busy.setattr(Path, "read_bytes", lambda self: (_ for _ in ()).throw(PermissionError(13, "busy"))
                     if self == state else real(self))
        with pytest.raises(OSError):
            account_move.leave_signed_out(A, None)
    assert entries() == []
    with monkeypatch.context() as busy:          # занят файл, который пишут после записи списка
        busy.setattr(ua, "add_notes", lambda *a: (_ for _ in ()).throw(ua.PendingSaveError("busy")))
        with pytest.raises(ua.PendingSaveError):
            account_move.leave_signed_out(A, None)
    assert len(entries()) == 1
    account_move.leave_signed_out(A, None)
    assert len(entries()) == 1


def _function(source: str, start: str) -> str:
    begin = source.index(start)
    depth, i = 0, source.index("{", begin)
    while True:
        depth += {"{": 1, "}": -1}.get(source[i], 0)
        i += 1
        if not depth:
            return source[begin:i]


def test_a_busy_overview_is_asked_again_and_is_not_an_empty_list():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    page = REPORT.read_text("utf-8")
    load = _function(page, "function load(force) {")
    forms = _function(page, "function loadProfilesForCountryForms() {")
    script = """
const answers = [{ok: false, code: 'busy', error: 'busy'}, {ok: true, accounts: [], open_profiles: []}];
let asked = 0, filled = 0, loading = false, loaded = false, openProfiles = [], knownLabels = [];
const fetch = () => { const a = answers[Math.min(asked++, 1)]; return Promise.resolve({json: () => a}); };
const el = () => null, esc = String, render = () => {}, fillCountryProfileSelects = () => {};
const fillCountryConnected = () => { filled++; };
const tick = () => new Promise(r => setTimeout(r, 5));
""" + load + "\n" + forms + """
(async () => {
  load(false); await tick(); load(false); await tick(); load(false); await tick();
  const view = asked;
  asked = 0; loadProfilesForCountryForms(); await tick(); const busyFilled = filled;
  loadProfilesForCountryForms(); await tick();
  console.log(JSON.stringify([view, busyFilled, filled]));
})();
"""
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == [2, 0, 1]


def test_a_queued_row_with_another_connection_is_set_aside_too(person, monkeypatch):
    monkeypatch.setattr(account_move, "_first", lambda label, me: False)
    Path(get_ad_account_map_path()).write_text("account_name,ad_account_id\n", "utf-8")
    account_move.set_aside([{"person": "", "reason": "signed_out", "links": [],
                             "row": {"account_name": "Acc 1", "ad_account_id": "1", "page_id": "7"}}])
    left = account_move._base() / account_move.LEFT_FILE

    def kept(ad_account_id):
        ua.queue_pending(ua.UNSIGNED, [{"account_name": "Acc 1", "ad_account_id": ad_account_id}])
        account_move.leave_signed_out(A, None)
        return [e["row"]["ad_account_id"] for e in json.loads(left.read_text("utf-8"))["entries"]]

    assert kept("1") == ["1"]          # всё из очереди уже сохранено
    assert kept("2") == ["1", "2"]
