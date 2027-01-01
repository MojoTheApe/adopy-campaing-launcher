"""ACL-3720: a call to the Hub reaches exactly the account it was made for, also beside a differently spaced name."""
from __future__ import annotations

import pytest

from src.web import account_move
from src.web import user_accounts as ua
from tests.test_acl3603_accounts_follow_the_person import A, computer, hub, sign_in  # noqa: F401 - the Hub double

ONE, TWO, THREE = "Alpha 1", "Alpha  1", "Alpha   1"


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


def test_an_edit_of_a_waiting_add_is_still_one_add(signed):
    ua.queue_pending(A, [{"account_name": TWO}])
    ua.queue_pending(A, [{"account_name": ONE, "folder_id": "f-1"}], edit=True)

    assert [(r["account_name"], r["folder_id"], r.get(ua.EDIT)) for r in ua.load_pending(A)] == [(TWO, "f-1", None)]


def test_nothing_is_sent_when_the_account_cannot_be_told_apart(signed):
    give(signed, TWO, THREE)

    answer = ua.edit_in_hub({"account_name": ONE, "folder_id": "f-new"})

    assert answer["status"] == "refused" and "apart from spaces" in answer["error"]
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
