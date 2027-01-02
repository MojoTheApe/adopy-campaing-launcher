"""ACL-3744: saving, removing and adding one account at the same time ends with the last action."""
from __future__ import annotations

import json
import threading

import pytest

from src.web import user_accounts as ua
from tests.test_acl3603_accounts_follow_the_person import A, computer, hub, shown, sign_in  # noqa: F401
from tests.test_acl3733_queued_edit_order import during, save

ONE, TWO, NEW = "Alpha 1", "Alpha  1", "New 1"
ADD, EDIT_PATH = "/v1/my-accounts/add", "/v1/my-accounts/binding"


@pytest.fixture
def signed(hub, computer, monkeypatch):
    plain = type(hub).__call__

    def call(self, method, url, headers, raw):
        if self.down or not url.endswith("/v1/my-accounts/remove"):
            return plain(self, method, url, headers, raw)
        who = ua._email_of(headers["Authorization"].removeprefix("Bearer "))
        for name in json.loads(raw)["account_names"]:
            if name in self.rows[who]:
                self.rows[who][name]["removed_at"] = "2027-01-01"
        return 200, {}, {"ok": True}

    monkeypatch.setattr(type(hub), "__call__", call)
    computer()
    for i, name in enumerate((ONE, TWO)):
        hub.give(A, name, profile_id=f"p-{i}")
    sign_in(A)
    return hub


def gone(hub, name):
    return bool(hub.rows[A][name]["removed_at"])


def remove(name):
    ua.remove_accounts([name], rows=list(shown()))


def settle():
    for _ in range(3):
        ua.sync()


@pytest.mark.parametrize("via", ["save", "sync"])
def test_an_add_queued_anew_while_an_edit_is_on_its_way_stays_an_add(signed, monkeypatch, via):
    def remove_and_add():
        remove(ONE)
        signed.down = True                      # the Hub takes the removal and does not get the new add
        row = {"account_name": ONE, "folder_id": "f-again", "profile_id": "p-9"}
        mark = next(ua._order)
        ua.remember_for_hub(ua.save_in_hub(row, {}, edit=False, mark=mark), [row], mark=mark)
        signed.down = False

    if via == "sync":
        ua.queue_pending(A, [{"account_name": ONE, "folder_id": "f-1"}], edit=True)
    during(monkeypatch, EDIT_PATH, remove_and_add)

    if via == "save":
        save(ONE, folder_id="f-1")
    else:
        ua.sync()
    settle()

    assert not gone(signed, ONE) and signed.rows[A][ONE]["folder_id"] == "f-again"
    assert ONE in shown() and ua.take_attention(A) == []


@pytest.mark.parametrize("path", [ADD, EDIT_PATH])
def test_an_account_removed_while_its_save_is_open_stays_removed(signed, monkeypatch, path):
    """The save succeeds after the removal: on the add of a new account and on the edit of a listed one."""
    name = NEW if path == ADD else ONE
    during(monkeypatch, path, lambda: remove(name))

    if path == ADD:
        from src.web import app
        import asyncio

        asyncio.run(app._hub_after_save({"account_name": NEW, "profile_id": "p-7"}, {"profile_id": "p-7"}, new=True))
    else:
        save(ONE, folder_id="f-1")
    settle()

    assert (name not in signed.rows[A] or gone(signed, name)) and name not in shown() and ua.is_removed(name)
    assert not gone(signed, TWO) and TWO in shown()


@pytest.mark.parametrize("path", [ADD, EDIT_PATH])
def test_a_save_that_fails_after_the_removal_does_not_bring_the_account_back(signed, monkeypatch, path):
    name = NEW if path == ADD else ONE
    real = ua._urllib_http

    def http(method, url, headers, raw):
        if url.endswith(path) and b"f-1" in raw:
            monkeypatch.setattr(ua, "_urllib_http", real)
            remove(name)                        # the Hub does not list a new account yet: the removal finds nothing
            real(method, url, headers, raw)     # and then takes the save, whose answer is lost
            raise OSError("timeout")
        return real(method, url, headers, raw)

    monkeypatch.setattr(ua, "_urllib_http", http)

    if path == ADD:
        row = {"account_name": NEW, "folder_id": "f-1", "profile_id": "p-7"}
        mark = next(ua._order)
        ua.remember_for_hub(ua.save_in_hub(row, {}, edit=False, mark=mark), [row], mark=mark)
    else:
        save(ONE, folder_id="f-1")
    settle()

    assert gone(signed, name) and name not in shown() and ua.is_removed(name)
    assert ua.load_pending(A) == [] and not gone(signed, TWO)


def test_an_account_removed_while_a_sync_adds_it_and_loses_the_answer_stays_removed(signed, monkeypatch):
    ua.queue_pending(A, [{"account_name": NEW, "profile_id": "p-7"}])
    real = ua._urllib_http

    def http(method, url, headers, raw):
        if url.endswith(ADD):
            monkeypatch.setattr(ua, "_urllib_http", real)
            remove(NEW)
            real(method, url, headers, raw)
            raise OSError("timeout")
        return real(method, url, headers, raw)

    monkeypatch.setattr(ua, "_urllib_http", http)

    settle()

    assert gone(signed, NEW) and NEW not in shown()


def test_the_newer_of_two_saves_of_an_unknown_account_wins(signed, monkeypatch):
    signed.give(A, NEW, profile_id="p-7")       # listed in the Hub, the app has not read it yet

    def one(value):
        ua.save_in_hub({"account_name": NEW, "folder_id": value}, {"folder_id": value}, edit=False)

    during(monkeypatch, ADD, lambda: None)
    real = ua._urllib_http

    def http(method, url, headers, raw):
        answer = real(method, url, headers, raw)
        if url.endswith(ADD) and b"older" in raw:
            monkeypatch.setattr(ua, "_urllib_http", real)
            one("newer")                        # runs whole while the older add's answer is on its way
        return answer

    monkeypatch.setattr(ua, "_urllib_http", http)

    one("older")

    assert signed.rows[A][NEW]["folder_id"] == "newer"


def test_an_account_removed_and_then_added_again_stays_added(signed, monkeypatch):
    def remove_and_add():
        remove(ONE)
        ua.save_in_hub({"account_name": ONE, "profile_id": "p-9"}, {}, edit=False)

    during(monkeypatch, EDIT_PATH, remove_and_add)

    save(ONE, folder_id="f-1")
    settle()

    assert not gone(signed, ONE) and ONE in shown()


def test_a_save_of_an_account_whose_add_waits_reaches_the_hub(signed):
    """Removed and added again while the Hub did not get the add: the next save cannot go as an edit."""
    remove(ONE)
    signed.down = True
    row = {"account_name": ONE, "profile_id": "p-9"}
    mark = next(ua._order)
    ua.remember_for_hub(ua.save_in_hub(row, {}, edit=False, mark=mark), [row], mark=mark)
    signed.down = False

    assert not ua.is_on_hub(ONE) and ua.is_on_hub(TWO)
    save(ONE, folder_id="f-1")

    assert not gone(signed, ONE) and signed.rows[A][ONE]["folder_id"] == "f-1"


@pytest.mark.parametrize("removed, saved", [(ONE, TWO), (TWO, ONE)])
def test_a_twin_saved_while_the_removal_is_on_its_way_does_not_bring_the_account_back(signed, monkeypatch,
                                                                                   removed, saved):
    during(monkeypatch, "/v1/my-accounts/remove", lambda: save(saved, folder_id="f-1"))

    remove(removed)
    settle()

    assert gone(signed, removed) and ua.is_removed(removed)
    assert not gone(signed, saved) and not ua.is_removed(saved)


def test_a_removal_made_while_a_failed_save_is_queued_is_not_undone(signed, monkeypatch):
    signed.down = True
    row = {"account_name": NEW, "folder_id": "f-1", "profile_id": "p-7"}
    mark = next(ua._order)
    answer = ua.save_in_hub(row, {}, edit=False, mark=mark)
    check, threads = ua._removed_after, []

    def check_then_remove(*args):
        result = check(*args)
        if not threads:                         # another request removes the account right after the check
            threads.append(threading.Thread(target=remove, args=(NEW,)))
            threads[0].start()
            threads[0].join(0.5)
        return result

    monkeypatch.setattr(ua, "_removed_after", check_then_remove)
    ua.remember_for_hub(answer, [row], mark=mark)
    threads[0].join(20)
    signed.down = False
    settle()

    assert NEW not in signed.rows[A] or gone(signed, NEW)
    assert ua.is_removed(NEW) and ua.load_pending(A) == []


def test_a_removal_whose_answer_is_lost_is_not_reported_as_not_done(signed, monkeypatch):
    real = ua._urllib_http

    def http(method, url, headers, raw):
        answer = real(method, url, headers, raw)
        if url.endswith("/v1/my-accounts/remove"):
            monkeypatch.setattr(ua, "_urllib_http", real)
            raise OSError("answer lost")
        return answer

    monkeypatch.setattr(ua, "_urllib_http", http)

    remove(ONE)
    settle()

    assert gone(signed, ONE) and not gone(signed, TWO)
    assert ua.pending_removals(A) == [] and ua.take_attention(A) == []


def test_a_sync_with_an_older_list_keeps_the_removal_of_a_twin_whose_other_name_was_added_again(signed, monkeypatch):
    real = ua._urllib_http

    def http(method, url, headers, raw):
        answer = real(method, url, headers, raw)
        if url.endswith("/v1/my-accounts"):         # the sync has its list; both removals and the add follow
            monkeypatch.setattr(ua, "_urllib_http", real)
            remove(TWO)
            remove(ONE)
            ua.save_in_hub({"account_name": ONE, "profile_id": "p-9"}, {}, edit=False)
        return answer

    monkeypatch.setattr(ua, "_urllib_http", http)
    signed.give(A, "Beta 2", profile_id="p-b")      # the list has changed: the sync reads it in full

    ua.sync()

    assert ua.is_removed(TWO) and not ua.is_removed(ONE)


def test_a_sync_whose_list_was_read_before_the_removal_reached_the_hub_keeps_it(signed, monkeypatch):
    signed.down = True
    remove(ONE)
    signed.down = False
    signed.give(A, "Beta 2", profile_id="p-b")
    real = ua._urllib_http

    def http(method, url, headers, raw):
        answer = real(method, url, headers, raw)
        if url.endswith("/v1/my-accounts"):         # the sync has its list, another request sends the removal
            monkeypatch.setattr(ua, "_urllib_http", real)
            ua.flush_removals(real, ua.load_key())
        return answer

    monkeypatch.setattr(ua, "flush_removals", ua.flush_removals)
    monkeypatch.setattr(ua, "_urllib_http", http)

    ua.sync()

    assert gone(signed, ONE) and ua.is_removed(ONE) and ONE not in shown()
