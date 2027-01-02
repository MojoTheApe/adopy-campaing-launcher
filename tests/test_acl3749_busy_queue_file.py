# -*- coding: utf-8 -*-
"""ACL-3749: занятый файл (Windows: другой поток делает replace) - не «испорчен» и не «пуст».

Настоящие файлы в папке теста; хаб подменён, сети нет.
"""
from __future__ import annotations

import threading
from pathlib import Path

import pytest

from src.analysis_agent.rules import store as rules_store
from src.fb_api import operation_journal as oj
from src.web import user_accounts as ua
from tests.test_acl3603_accounts_follow_the_person import A, computer, hub, sign_in  # noqa: F401


def _fake_reads(monkeypatch, name: str, times: int, answer):
    """Первые `times` чтений файла `name` отвечают `answer`: исключение или байты."""
    left = [times]
    for method in ("read_text", "read_bytes"):
        real = getattr(Path, method)

        def read(self, *a, _real=real, _text=method == "read_text", **k):
            if self.name == name and left[0]:
                left[0] -= 1
                if isinstance(answer, Exception):
                    raise answer
                return answer.decode() if _text else answer
            return _real(self, *a, **k)

        monkeypatch.setattr(Path, method, read)


def _busy(monkeypatch, name: str, times: int = 10 ** 6):
    _fake_reads(monkeypatch, name, times, PermissionError(13, "busy"))


@pytest.fixture
def queue(hub, computer):
    computer()
    sign_in(A)
    ua.queue_pending(A, [{"account_name": "Waits 1", "folder_id": "keep"}])
    return ua._local(ua._PENDING_FILE)


def _names():
    return sorted(r["account_name"] for r in ua.load_pending(A))


def test_a_reader_and_a_writer_at_once_lose_nothing(queue):
    stop, failed = threading.Event(), []

    def reader():
        while not stop.is_set():
            try:
                if "Waits 1" not in _names():
                    failed.append("empty")
            except ua.PendingSaveError:
                pass

    threads = [threading.Thread(target=reader, daemon=True) for _ in range(3)]
    for t in threads:
        t.start()
    try:
        for i in range(150):
            try:
                ua.queue_pending(A, [{"account_name": "Other 2", "page_id": str(i)}], edit=True)
            except ua.PendingSaveError:
                pass
    finally:
        stop.set()
        for t in threads:
            t.join(10)
    assert failed == [] and not queue.with_suffix(".bad").exists()
    assert _names() == ["Other 2", "Waits 1"]


def test_a_short_busy_moment_is_repeated(queue, monkeypatch):
    _busy(monkeypatch, queue.name, 3)
    assert _names() == ["Waits 1"]
    assert not queue.with_suffix(".bad").exists()


def test_a_file_that_stays_busy_is_neither_overwritten_nor_set_aside(queue, monkeypatch):
    before = queue.read_bytes()
    with monkeypatch.context() as busy:
        _busy(busy, queue.name)
        with pytest.raises(ua.PendingSaveError):
            ua.queue_pending(A, [{"account_name": "Other 2"}])
        with pytest.raises(ua.PendingSaveError):
            ua.add_notes(A, [{"account_name": "Waits 1", "reason": "taken"}])
        with pytest.raises(ua.PendingSaveError):
            ua.load_pending(A)
        assert ua.take_attention(A) == []
    assert queue.read_bytes() == before and not queue.with_suffix(".bad").exists()


def test_a_sync_with_a_busy_queue_sends_nothing(queue, hub, monkeypatch):
    before, sent = queue.read_bytes(), []

    def http(method, url, headers, body):
        sent.append((method, url))
        return hub(method, url, headers, body)

    _busy(monkeypatch, queue.name)
    assert ua.sync(http, lambda: "token")["status"] == "offline"
    assert [u for m, u in sent if m == "POST" and "/my-accounts/" in u] == []
    monkeypatch.undo()
    assert queue.read_bytes() == before


def test_broken_content_is_set_aside(queue):
    queue.write_bytes(b"{broken")
    assert ua.load_pending(A) == []
    assert queue.with_suffix(".bad").read_bytes() == b"{broken" and not queue.exists()


def test_a_file_just_replaced_by_a_good_one_is_not_set_aside(queue, monkeypatch):
    _fake_reads(monkeypatch, queue.name, 1, b"{broken")
    assert _names() == ["Waits 1"]
    assert queue.exists() and not queue.with_suffix(".bad").exists()


def test_a_busy_state_file_is_not_overwritten_as_empty(hub, computer, monkeypatch):
    computer()
    sign_in(A)
    ua._save_state(["Kept 1"], "e1", removed=["Gone 1"])
    path = ua._own(ua._STATE_FILE)
    before = path.read_bytes()
    with monkeypatch.context() as busy:
        _busy(busy, path.name)
        with pytest.raises(OSError):
            ua._save_state([], "e2")
    assert path.read_bytes() == before


def test_a_busy_operation_record_is_not_set_aside(tmp_path, monkeypatch):
    journal = oj.OperationJournal(tmp_path)
    args = ("act_1", "tag", "fp", "name")
    path = journal.open(*args).path
    before = path.read_bytes()
    with monkeypatch.context() as busy:
        _busy(busy, path.name)
        with pytest.raises(oj.JournalError):
            journal.open(*args)
    assert path.read_bytes() == before and list(tmp_path.glob("*.corrupt")) == []


def test_a_busy_rules_file_is_not_set_aside(tmp_path, monkeypatch):
    path = tmp_path / "rules.json"
    path.write_text('{"schema_version": 1, "rules": {}}', "utf-8")
    _busy(monkeypatch, path.name)
    with pytest.raises(rules_store.RulesStoreError):
        rules_store.RulesStore(tmp_path).list_rules()
    assert path.exists() and list(tmp_path.glob("rules.json.corrupt-*")) == []
