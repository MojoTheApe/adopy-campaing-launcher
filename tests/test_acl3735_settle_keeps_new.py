"""ACL-3735: a change queued while the waiting changes are being sent stays and is sent by the next sync."""
from __future__ import annotations

import pytest

from src.web import user_accounts as ua
from tests.test_acl3603_accounts_follow_the_person import A, computer, hub, sign_in  # noqa: F401 - the Hub double

ONE, NEW = "Alpha 1", "Gamma 3"
ADD, EDIT_PATH = "/v1/my-accounts/add", "/v1/my-accounts/binding"


@pytest.fixture
def signed(hub, computer):
    computer()
    hub.give(A, ONE, profile_id="p-1")
    sign_in(A)
    return hub


def held(hub, path, action):
    """A Hub whose first request to `path` stays open while `action` runs."""
    done = []

    def http(method, url, headers, raw):
        answer = hub(method, url, headers, raw)
        if url.endswith(path) and not done:
            done.append(True)
            action()
        return answer
    return http


def queue(name, *, edit=False, **fields):
    ua.queue_pending(A, [{"account_name": name, **fields}], edit=edit)


def flush(http):
    ua.flush_pending(http, ua.load_key())


def edits(hub):
    return [body["fields"] for _who, body in hub.sent(EDIT_PATH)]


def waiting():
    return [(r["account_name"], {k: v for k, v in r.items() if k not in ("account_name", ua.EDIT)})
            for r in ua.load_pending(A)]


def test_an_edit_queued_while_an_edit_is_sent_stays(signed):
    queue(ONE, edit=True, folder_id="f-old", page_id="g-1")

    flush(held(signed, EDIT_PATH, lambda: queue(ONE, edit=True, folder_id="f-new")))

    assert waiting() == [(ONE, {"folder_id": "f-new"})]
    flush(signed)
    assert edits(signed) == [{"folder_id": "f-old", "page_id": "g-1"}, {"folder_id": "f-new"}]
    assert waiting() == []


@pytest.mark.parametrize("edit", [True, False])     # offline, a change of a waiting add is queued as an add
def test_a_change_queued_while_an_add_is_sent_stays(signed, edit):
    queue(NEW, folder_id="f-old", page_id="g-1")

    flush(held(signed, ADD, lambda: queue(NEW, edit=edit, country="Peru")))

    assert waiting() == [(NEW, {"country": "Peru"})]
    flush(signed)
    assert signed.rows[A][NEW]["country"] == "Peru"
    assert len(signed.sent(ADD)) == 1 and edits(signed) == [{"country": "Peru"}]
    assert waiting() == []


def test_an_account_added_while_others_are_sent_stays(signed):
    queue(ONE, edit=True, folder_id="f-1")

    flush(held(signed, EDIT_PATH, lambda: queue(NEW, folder_id="f-3")))

    assert waiting() == [(NEW, {"folder_id": "f-3"})]
    flush(signed)
    assert signed.rows[A][NEW]["folder_id"] == "f-3" and len(edits(signed)) == 1


def test_a_value_queued_just_before_the_request_is_sent_once(signed):
    queue(ONE, edit=True, folder_id="f-old")

    # The flush has read the queue and asks for the Hub list; the edit request is not made yet.
    flush(held(signed, "/v1/my-accounts", lambda: queue(ONE, edit=True, folder_id="f-new")))

    assert edits(signed) == [{"folder_id": "f-new"}] and waiting() == []


def test_a_removal_made_while_an_add_is_sent_stays(signed):
    queue(NEW, folder_id="f-3")

    def remove():
        signed.down = True                  # the Hub does not get the removal right now
        ua.remove_accounts([NEW])
        signed.down = False

    flush(held(signed, ADD, remove))

    assert ua.pending_removals(A) == [NEW] and waiting() == []
    ua.flush_removals(signed, ua.load_key())
    assert [body["account_names"] for _who, body in signed.sent("/v1/my-accounts/remove")] == [[NEW]]
    assert len(signed.sent(ADD)) == 1


def test_an_account_removed_and_added_again_while_it_is_sent_is_added_again(signed):
    queue(NEW, folder_id="f-old")

    def remove_and_add():
        signed.down = True
        ua.remove_accounts([NEW])
        signed.down = False
        queue(NEW, country="Peru")

    flush(held(signed, ADD, remove_and_add))

    assert [r.get(ua.EDIT, False) for r in ua.load_pending(A)] == [False]
    assert waiting() == [(NEW, {"country": "Peru"})]


def test_a_save_that_fails_while_the_older_value_is_on_its_way_reaches_the_hub(signed):
    """The failed save is older than the send: it was made after the value was queued, before the queue was read."""
    queue(ONE, edit=True, folder_id="f-old")
    mark = next(ua._order)

    flush(held(signed, EDIT_PATH, lambda: ua.remember_for_hub(
        {"status": "offline", "email": A}, [{"account_name": ONE, "folder_id": "f-new"}], edit=True, mark=mark)))

    assert waiting() == [(ONE, {"folder_id": "f-new"})]
    flush(signed)
    assert signed.rows[A][ONE]["folder_id"] == "f-new" and len(edits(signed)) == 2
