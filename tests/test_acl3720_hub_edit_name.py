"""ACL-3720: a call to the Hub reaches exactly the account it was made for, also beside a differently spaced name."""
from __future__ import annotations

import json
import threading

import pytest

from config import paths
from src.web import account_move
from src.web import user_accounts as ua
from tests.test_acl3603_accounts_follow_the_person import (  # noqa: F401 - the Hub double
    A, Client, _save, computer, hub, shown, sign_in, write_map)

ONE, TWO, THREE = "Alpha 1", "Alpha  1", "Alpha   1"


@pytest.fixture(autouse=True)
def no_background_sync_left(hub, computer):
    """The sync a request starts (`sync_soon`) ends inside its own test, while its hub and folder are in place."""
    yield
    for thread in threading.enumerate():
        if thread.name == "acl-hub-save":
            thread.join(20)
            assert not thread.is_alive()


@pytest.fixture
def signed(hub, computer):
    computer()
    sign_in(A)
    return hub


def give(hub, *names):
    for i, name in enumerate(names):
        hub.give(A, name, profile_id=f"p-{i}")


def sent(hub, path="/v1/my-accounts/binding", field="account_name"):
    return [body[field] for _who, body in hub.sent(path)]


@pytest.mark.parametrize("name", [ONE, TWO])
def test_an_edit_changes_only_the_account_it_was_made_for(signed, name):
    give(signed, ONE, TWO)

    assert ua.edit_in_hub({"account_name": name, "folder_id": "f-new"})["status"] == "ok"

    assert sent(signed) == [name]
    assert {n: r["folder_id"] for n, r in signed.rows[A].items()} == {ONE: "", TWO: "", name: "f-new"}


def test_queued_edits_of_both_accounts_stay_apart(signed):
    give(signed, ONE, TWO)
    ua.queue_pending(A, [{"account_name": ONE, "folder_id": "f-1"}], edit=True)
    ua.queue_pending(A, [{"account_name": TWO, "folder_id": "f-2"}], edit=True)

    ua.flush_pending(signed, ua.load_key())

    assert {n: r["folder_id"] for n, r in signed.rows[A].items()} == {ONE: "f-1", TWO: "f-2"}
    assert ua.load_pending(A) == []


def test_a_waiting_add_and_an_edit_of_its_twin_stay_two_changes(signed):
    ua.queue_pending(A, [{"account_name": ONE, "profile_id": "p-9"}])
    ua.queue_pending(A, [{"account_name": TWO, "folder_id": "f-2"}], edit=True)
    ua.queue_pending(A, [{"account_name": THREE, "country": "Peru"}])           # another spelling of the waiting add

    assert [(r["account_name"], r.get("folder_id", ""), r.get("country", ""), bool(r.get(ua.EDIT)))
            for r in ua.load_pending(A)] == [(ONE, "", "Peru", False), (TWO, "f-2", "", True)]


def test_nothing_is_sent_when_the_account_cannot_be_told_apart(signed):
    give(signed, TWO, THREE)

    answer = ua.edit_in_hub({"account_name": ONE, "folder_id": "f-new"})

    assert answer["status"] == "refused" and "only in spaces" in answer["error"]
    assert sent(signed) == []


def test_an_account_without_a_twin_is_edited_under_its_hub_spelling(signed):
    give(signed, TWO)

    assert ua.edit_in_hub({"account_name": ONE, "folder_id": "f-new"})["status"] == "ok"
    assert signed.rows[A][TWO]["folder_id"] == "f-new"


def test_removing_one_account_leaves_its_twin(signed, monkeypatch):
    give(signed, ONE, TWO)
    calls = []

    def http(method, url, headers, raw):
        if url.endswith("/v1/my-accounts/remove"):
            calls.append(raw.decode())
            return 200, {}, {"ok": True}
        return signed(method, url, headers, raw)

    ua.remove_accounts([TWO], http)

    assert calls == ['{"account_names": ["Alpha  1"]}']


def test_an_unclear_removal_is_not_sent_and_is_said(signed):
    give(signed, TWO, THREE)

    ua.remove_accounts([ONE], signed)

    assert signed.sent("/v1/my-accounts/remove") == []
    assert [(n["account_name"], n["reason"]) for n in ua.take_attention(A)] == [(ONE, "not_removed")]


def test_a_refused_twin_name_is_explained_and_the_local_row_stays(signed, monkeypatch):
    def http(method, url, headers, raw):
        if url.endswith("/v1/my-accounts/add"):
            return 200, {}, {"results": [{"account_name": ONE, "status": "taken", "by_name": "Someone Else",
                                          "similar_to": TWO}]}
        return signed(method, url, headers, raw)

    monkeypatch.setattr(ua, "_urllib_http", http)
    answer = ua.add_to_hub([{"account_name": ONE}])
    assert answer["results"][ua._name_key(ONE)]["similar_to"] == TWO
    added, later, taken, refused = account_move._offer(http, [{"account_name": ONE}])
    assert (added, later, taken) == ([], [], []) and "Alpha  1 already exists" in refused[0][1]

    from src.web import app

    rows = [{"state": "add", "account_name": ONE}]
    app._local_add_apply_hub(rows, answer)
    assert rows[0]["state"] == "taken" and rows[0]["error"].startswith("An account named Alpha  1 already exists.")


@pytest.mark.parametrize("one", [{}, {"profile_id": "p-1", "folder_id": "f-1"}])
def test_a_waiting_edit_never_reaches_the_twin_over_several_syncs(hub, computer, monkeypatch, one):
    computer()
    hub.give(A, ONE, **one)
    hub.give(A, TWO, profile_id="p-2")
    sign_in(A)
    down = [True]

    def flaky(method, url, headers, raw):
        if url.endswith("/binding") and down[0]:
            return 503, {}, {}
        return hub(method, url, headers, raw)

    monkeypatch.setattr(ua, "_urllib_http", flaky)
    def one_now():
        return [{f: row.get(f) or "" for f in ("profile_id", "folder_id", "ad_account_id")}
                for row in (hub.rows[A][ONE], shown()[ONE])]

    before = one_now()
    assert _save(account_name=TWO, folder_id="f-2", profile_id="p-2", ad_account_id="act_222222222")["hub"] == "pending"
    for step in range(4):
        down[0] = step < 1
        ua.sync()
        assert one_now() == before
    assert hub.rows[A][TWO]["folder_id"] == "f-2" and ua.load_pending(A) == []


def test_a_waiting_edit_of_an_account_without_a_twin_is_kept_under_another_spacing(signed):
    give(signed, TWO)
    ua.queue_pending(A, [{"account_name": ONE, "folder_id": "f-1"}], edit=True)
    rows = [dict(signed.rows[A][TWO])]

    assert ua._with_unsent(rows, ua.load_key(), False, 0)[0]["folder_id"] == "f-1"


def test_removing_one_account_keeps_the_waiting_edit_of_its_twin(signed):
    give(signed, ONE, TWO)
    ua.queue_pending(A, [{"account_name": TWO, "folder_id": "f-2"}], edit=True)
    ua.queue_pending(A, [{"account_name": THREE}])                  # a waiting add of the removed name goes with it

    ua.remove_accounts([ONE], signed)

    assert [r["account_name"] for r in ua.load_pending(A)] == [TWO]


def test_connecting_a_twin_name_says_that_the_name_is_too_similar(hub, computer, monkeypatch):
    computer()
    hub.give(A, TWO, profile_id="p-2")
    sign_in(A)

    def http(method, url, headers, raw):
        if url.endswith("/add"):
            return 200, {}, {"results": [{"account_name": "Gamma 1", "status": "taken", "by_name": "Someone Else",
                                          "similar_to": "Gamma  1"}]}
        return hub(method, url, headers, raw)

    monkeypatch.setattr(ua, "_urllib_http", http)
    answer = _save(account_name="Gamma 1", profile_id="p-9", folder_id="f-9")

    assert answer["hub"] == "refused" and "an account named Gamma  1 already exists" in answer["hub_message"]


def removing(hub):
    """The Hub double with the remove route: the exact name, letter case aside."""
    def http(method, url, headers, raw):
        if url.endswith("/my-accounts/remove"):
            for sent_name in json.loads(raw)["account_names"]:
                for name, row in hub.rows[A].items():
                    if name.lower() == sent_name.lower():
                        row["removed_at"] = "2026-02-02"
            return 200, {}, {"ok": True}
        return hub(method, url, headers, raw)
    return http


@pytest.mark.parametrize("then", ["edit", "remove"])
@pytest.mark.parametrize("gone", [ONE, TWO])
def test_a_removed_twin_stays_removed_and_the_other_is_never_touched(hub, computer, monkeypatch, gone, then):
    other = TWO if gone == ONE else ONE
    computer()
    hub.give(A, ONE, profile_id="p-1", folder_id="f-1")
    hub.give(A, TWO, profile_id="p-2", folder_id="f-2")
    sign_in(A)
    http = removing(hub)
    monkeypatch.setattr(ua, "_urllib_http", http)
    before = dict(hub.rows[A][other])

    ua.remove_accounts([gone], http)
    for _again in range(2):
        ua.sync()
        assert list(shown()) == [other] and hub.names(A) == [other]

    if then == "edit":
        _save(account_name=gone, folder_id="f-X", profile_id="p-X")
    else:
        ua.remove_accounts([gone], http)
    ua.sync()

    assert hub.rows[A][other] == before


def test_a_name_with_a_twin_only_on_this_computer_is_not_sent(hub, computer):
    computer()
    hub.give(A, TWO, profile_id="p-2", folder_id="f-2")
    sign_in(A)
    write_map(paths.get_ad_account_map_path(), [{"account_name": TWO}, {"account_name": ONE}])

    assert ua.edit_in_hub({"account_name": ONE, "folder_id": "f-x"})["status"] == "refused"
    assert sent(hub) == [] and hub.rows[A][TWO]["folder_id"] == "f-2"


@pytest.mark.parametrize("local", ["ALPHA 1", "Alpha 1", "alpha   1"])
def test_an_account_without_a_twin_is_saved_and_removed_as_before(hub, computer, monkeypatch, local):
    computer()
    hub.give(A, TWO, profile_id="p-2")
    sign_in(A)
    write_map(paths.get_ad_account_map_path(), [{"account_name": local, "profile_id": "p-2"}])
    http = removing(hub)
    monkeypatch.setattr(ua, "_urllib_http", http)

    assert _save(account_name=local, folder_id="f-9")["hub"] == "sent"
    assert hub.rows[A][TWO]["folder_id"] == "f-9"

    ua.remove_accounts([local], http)
    ua.sync()
    assert hub.names(A) == [] and shown() == {}


@pytest.mark.parametrize("typed, there", [(ONE, TWO), (TWO, ONE)])
def test_a_removal_under_another_spacing_of_an_account_without_a_twin_is_sent(hub, computer, monkeypatch, typed, there):
    computer()
    hub.give(A, there, profile_id="p-2")
    sign_in(A)
    write_map(paths.get_ad_account_map_path(), [{"account_name": there, "profile_id": "p-2"}])
    ua.sync()
    http = removing(hub)
    monkeypatch.setattr(ua, "_urllib_http", http)

    ua.remove_accounts([typed], http)
    ua.sync()

    assert hub.names(A) == [] and shown() == {} and ua.take_attention(A) == []


@pytest.mark.parametrize("mapped, there", [(TWO, ONE), (ONE, TWO)])
def test_an_account_without_a_twin_assigned_again_elsewhere_is_listed_again(hub, computer, mapped, there):
    computer()
    hub.give(A, there, profile_id="p-2")
    sign_in(A)
    write_map(paths.get_ad_account_map_path(), [{"account_name": mapped, "profile_id": "p-2"}])
    ua.sync()
    hub.rows[A][there]["removed_at"] = "2026-02-02"
    ua.sync()
    assert shown() == {}

    hub.rows[A][there]["removed_at"] = None
    ua.sync()

    assert list(shown()) == [mapped]


@pytest.mark.parametrize("edit", [False, True])
def test_a_change_queued_with_single_spaces_still_reaches_its_account(signed, edit):
    give(signed, TWO)
    if edit:
        ua.queue_pending(A, [{"account_name": ONE, "folder_id": "f-9"}], edit=True)
        ua.flush_pending(signed, ua.load_key())
        assert signed.rows[A][TWO]["folder_id"] == "f-9" and ua.load_pending(A) == []
    else:
        ua._edit_queue(A, drop=set(), add=[ONE])
        ua.flush_removals(removing(signed), ua.load_key())
        assert signed.names(A) == [] and ua.pending_removals(A) == []


def test_the_builder_drops_twins_only_when_both_are_removed(hub, computer, monkeypatch):
    from src.web import builder_access as access

    computer()
    give(hub, ONE, TWO)
    sign_in(A)
    http = removing(hub)
    monkeypatch.setattr(ua, "_urllib_http", http)

    ua.remove_accounts([ONE], http)
    ua.sync()
    assert ua._name_key(ONE) not in access._removed()

    ua.remove_accounts([TWO], http)
    ua.sync()
    assert ua._name_key(ONE) in access._removed() and shown() == {}


def remove_on_screen(name):
    from src.web import app

    answer = Client(app.app).post("/account-map-remove", json={"account_name": name}).json()
    assert answer["ok"], answer


@pytest.mark.parametrize("gone, there", [(ONE, TWO), (TWO, ONE)])
def test_removing_a_second_row_of_this_computer_leaves_the_hub_account(hub, computer, monkeypatch, gone, there):
    computer()
    hub.give(A, there, profile_id="p-2")
    sign_in(A)
    write_map(paths.get_ad_account_map_path(), [{"account_name": there, "profile_id": "p-2"},
                                                {"account_name": gone, "profile_id": "p-1"}])
    ua.sync()
    monkeypatch.setattr(ua, "_urllib_http", removing(hub))

    remove_on_screen(gone)
    ua.sync()

    assert hub.names(A) == [there] and list(shown()) == [there]


@pytest.mark.parametrize("gone", [ONE, TWO])
def test_an_updated_computer_reads_the_list_again_and_knows_its_twins(hub, computer, monkeypatch, gone):
    other = TWO if gone == ONE else ONE
    computer()
    give(hub, ONE, TWO)
    sign_in(A)
    ua.sync()
    monkeypatch.setattr(ua, "_urllib_http", removing(hub))
    path = ua._own(ua._STATE_FILE)                  # the state as the previous version saved it: etag, no `hub`
    state = json.loads(path.read_text(encoding="utf-8"))
    assert state.pop("etag") and state.pop("hub")
    ua.sync()                                       # a fresh etag, as that version would hold
    state = json.loads(path.read_text(encoding="utf-8"))
    state.pop("hub"), state.pop("twins", None)
    path.write_text(json.dumps(state), encoding="utf-8")

    ua.sync()
    hub.rows[A][gone]["removed_at"] = "2026-02-02"
    ua.sync()
    assert list(shown()) == [other]
    remove_on_screen(gone)

    assert hub.names(A) == [other]


def test_a_sheet_name_spelled_like_the_removed_twin_keeps_the_other_on_the_overview(hub, computer, monkeypatch):
    from src.analysis_agent import gsheet_accounts
    from src.web import app

    computer()
    give(hub, ONE, TWO)
    sign_in(A)
    ua.sync()
    monkeypatch.setattr(ua, "_urllib_http", removing(hub))
    monkeypatch.setattr(gsheet_accounts, "fetch_account_rows", lambda: [{"account_label": ONE}])

    remove_on_screen(ONE)
    accounts = Client(app.app).get("/api/accounts-overview").json()["accounts"]

    assert [a["label"] for a in accounts] == [TWO]


def during_a_sync(monkeypatch, action):
    """`action` starts when a sync has computed its state and not written it yet; the sync then writes."""
    computed, done = threading.Event(), threading.Event()
    save = ua._save_state

    def slow_save(*args, **kwargs):
        if threading.current_thread().name == "slow-sync" and not computed.is_set():
            computed.set()
            done.wait(2)                    # with the lock the action cannot end before the write
        return save(*args, **kwargs)

    monkeypatch.setattr(ua, "_save_state", slow_save)
    sync = threading.Thread(target=ua.sync, name="slow-sync")
    sync.start()
    assert computed.wait(20)
    action()
    done.set()
    sync.join(20)
    assert not sync.is_alive()


def test_a_remove_made_while_a_sync_writes_is_not_lost(hub, computer, monkeypatch):
    computer()
    hub.give(A, ONE, profile_id="p-2")
    sign_in(A)
    write_map(paths.get_ad_account_map_path(), [{"account_name": ONE, "profile_id": "p-2"},
                                                {"account_name": TWO, "profile_id": "p-1"}])
    monkeypatch.setattr(ua, "sync_soon", lambda: None)
    monkeypatch.setattr(ua, "_urllib_http", removing(hub))
    hub.rows[A][ONE]["folder_id"] = "f-9"           # the list changed, so the sync writes its state

    during_a_sync(monkeypatch, lambda: remove_on_screen(TWO))

    assert hub.names(A) == [ONE] and ua.load_state()["removed"] == [TWO]


def test_an_account_restored_while_a_sync_writes_stays_restored(signed, monkeypatch):
    give(signed, ONE)
    ua.sync()
    ua.remove_accounts(["Gamma 1"], signed)                 # the Hub has no row for it: only this computer knows
    signed.rows[A][ONE]["folder_id"] = "f-9"

    during_a_sync(monkeypatch, lambda: ua.restore(["Gamma 1"]))

    assert ua.load_state()["removed"] == []


def test_remove_answers_while_a_sync_waits_for_the_hub(hub, computer, monkeypatch):
    computer()
    give(hub, ONE, TWO)
    sign_in(A)
    ua.sync()
    monkeypatch.setattr(ua, "sync_soon", lambda: None)
    asked, answer, http = threading.Event(), threading.Event(), removing(hub)

    def slow(method, url, headers, raw):
        if threading.current_thread().name == "slow-sync" and url.endswith("/v1/my-accounts"):
            asked.set()
            answer.wait(30)
        return http(method, url, headers, raw)

    monkeypatch.setattr(ua, "_urllib_http", slow)
    sync = threading.Thread(target=ua.sync, name="slow-sync")
    sync.start()
    assert asked.wait(20)

    remove_on_screen(ONE)
    still_waiting = sync.is_alive()
    answer.set()
    sync.join(20)

    assert still_waiting and hub.names(A) == [TWO]


@pytest.mark.parametrize("typed", [ONE, TWO])
def test_without_the_saved_state_only_the_exact_spelling_is_removed(signed, typed):
    give(signed, TWO)
    ua.sync()
    ua._edit_queue(A, drop=set(), add=[typed])
    ua._own(ua._STATE_FILE).unlink()
    http = removing(signed)

    result = ua.flush_removals(http, ua.load_key())

    if typed == TWO:
        assert signed.names(A) == [] and ua.pending_removals(A) == []
        return
    assert signed.names(A) == [TWO] and result["left"] == [ONE] and ua.pending_removals(A) == [ONE]
    ua.sync()                                       # writes the state again
    ua.flush_removals(http, ua.load_key())
    assert signed.names(A) == [] and ua.pending_removals(A) == []
