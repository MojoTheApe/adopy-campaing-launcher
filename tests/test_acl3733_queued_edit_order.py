"""ACL-3733: a value that waits in the queue never overwrites a newer one the Hub has already saved."""
from __future__ import annotations

import asyncio

import pytest

from src.web import user_accounts as ua
from tests.test_acl3603_accounts_follow_the_person import A, computer, hub, sign_in  # noqa: F401 - the Hub double

ONE, TWO, OTHER = "Alpha 1", "Alpha  1", "Beta 2"


@pytest.fixture
def signed(hub, computer):
    computer()
    for i, name in enumerate((ONE, TWO, OTHER)):
        hub.give(A, name, profile_id=f"p-{i}")
    sign_in(A)
    return hub


def save(name, **changed):
    """One connect save of an account that is already in the map, as the dashboard sends it to the Hub."""
    from src.web import app

    return asyncio.run(app._hub_after_save({"account_name": name, **changed}, changed, new=False))


def save_offline(hub, name, **changed):
    hub.down = True
    assert save(name, **changed)["hub"] == "pending"
    hub.down = False


def flush(hub):
    ua.flush_pending(hub, ua.load_key())
    assert ua.load_pending(A) == []


def values(hub, field):
    return {name: row[field] for name, row in hub.rows[A].items()}


def during(monkeypatch, path, action):
    """`action` runs once, while the next request to `path` is on its way."""
    real, done = ua._urllib_http, []

    def http(method, url, headers, raw):
        if url.endswith(path) and not done:
            done.append(True)
            monkeypatch.setattr(ua, "_urllib_http", real)
            action()
            monkeypatch.setattr(ua, "_urllib_http", http)
        return real(method, url, headers, raw)

    monkeypatch.setattr(ua, "_urllib_http", http)
    return http


def test_an_older_waiting_value_is_never_sent(signed):
    save_offline(signed, ONE, folder_id="f-old")
    assert save(ONE, folder_id="f-new") == {"hub": "sent"}

    flush(signed)

    assert values(signed, "folder_id")[ONE] == "f-new"


def test_other_fields_and_other_accounts_are_still_sent(signed):
    save_offline(signed, ONE, folder_id="f-old", page_id="g-1")
    save_offline(signed, TWO, folder_id="f-twin")
    save_offline(signed, OTHER, folder_id="f-other")
    save(ONE, folder_id="f-new")

    flush(signed)

    assert values(signed, "folder_id") == {ONE: "f-new", TWO: "f-twin", OTHER: "f-other"}
    assert values(signed, "page_id")[ONE] == "g-1"


def test_a_waiting_add_does_not_bring_its_old_values_back(signed):
    ua.queue_pending(A, [{"account_name": "Gamma 3", "folder_id": "f-old", "page_id": "g-1"}])

    assert ua.save_in_hub({"account_name": "Gamma 3", "folder_id": "f-new"}, {}, edit=False)["status"] == "ok"
    flush(signed)

    row = signed.rows[A]["Gamma 3"]
    assert (row["folder_id"], row["page_id"]) == ("f-new", "g-1")


def test_a_change_queued_while_the_save_is_running_stays(signed, monkeypatch):
    save_offline(signed, ONE, folder_id="f-old")
    during(monkeypatch, "/v1/my-accounts/binding",
           lambda: ua.queue_pending(A, [{"account_name": ONE, "folder_id": "f-newest"}], edit=True))

    save(ONE, folder_id="f-new")
    flush(signed)

    assert values(signed, "folder_id")[ONE] == "f-newest"


def test_a_save_made_while_the_queue_is_being_sent_wins(signed, monkeypatch):
    save_offline(signed, ONE, folder_id="f-old")
    http = during(monkeypatch, "/v1/my-accounts", lambda: save(ONE, folder_id="f-new"))

    flush(http)

    assert values(signed, "folder_id")[ONE] == "f-new"


def test_a_web_binding_save_drops_the_older_waiting_value(signed, monkeypatch):
    from src.web import my_buyers, web_bindings

    save_offline(signed, ONE, folder_id="f-old")
    row = signed.rows[A][ONE]

    def call(_transport, _method, _path, _key, body):
        row.update(body["fields"])
        return 200, {"row": dict(row)}

    monkeypatch.setattr(web_bindings, "_own_row", lambda name: dict(row))
    monkeypatch.setattr(web_bindings.auth, "_named_key", lambda: (A, ua.load_key()))
    monkeypatch.setattr(my_buyers, "_call", call)

    web_bindings.save(ONE, {"folder_id": "f-new"})
    flush(signed)

    assert values(signed, "folder_id")[ONE] == "f-new"


def test_a_change_queued_between_an_add_and_its_edit_stays(signed, monkeypatch):
    """The Hub already has the account, so the add is followed by an edit with the values read before the add."""
    during(monkeypatch, "/v1/my-accounts/add",
           lambda: ua.queue_pending(A, [{"account_name": ONE, "folder_id": "f-newest"}], edit=True))

    ua.save_in_hub({"account_name": ONE, "folder_id": "f-new"}, {"folder_id": "f-new"}, edit=False)
    flush(signed)

    assert values(signed, "folder_id")[ONE] == "f-newest"


def test_a_change_queued_while_the_fill_is_running_stays(signed, monkeypatch):
    from config import paths
    from src.web import hub_fill
    from tests.test_acl3603_accounts_follow_the_person import write_map

    write_map(paths.get_ad_account_map_path(), [{"account_name": ONE, "profile_id": "p-0", "page_id": "g-old"}])

    def colleagues(*_args):                 # the fill has read the map and the queue, nothing is sent yet
        ua.queue_pending(A, [{"account_name": ONE, "page_id": "g-newest"}], edit=True)
        return []

    monkeypatch.setattr(hub_fill, "_colleagues", colleagues)

    hub_fill.run(signed, ua.load_key(), list(signed.rows[A].values()))
    flush(signed)

    assert values(signed, "page_id")[ONE] == "g-newest"


def test_a_change_queued_while_this_computer_offers_its_accounts_stays(hub, computer, monkeypatch):
    from tests.test_acl3603_accounts_follow_the_person import older_computer

    folder = computer()
    older_computer(folder, synced_by=A, key_of=A, rows=[{"account_name": ONE, "profile_id": "p-0", "page_id": "g-old"}])
    during(monkeypatch, "/v1/my-settings",          # the rows of the map are read, the add is not sent yet
           lambda: ua.queue_pending(A, [{"account_name": ONE, "page_id": "g-newest"}], edit=True))

    sign_in(A)
    flush(hub)

    assert values(hub, "page_id")[ONE] == "g-newest"


@pytest.mark.parametrize("newer_first", [True, False])
def test_an_older_save_that_fails_late_does_not_come_back(signed, monkeypatch, newer_first):
    """Two saves at once: the older request times out, before or after the newer one succeeded."""
    real = ua._urllib_http

    def http(method, url, headers, raw):
        if url.endswith("/v1/my-accounts/binding") and b"f-old" in raw:
            monkeypatch.setattr(ua, "_urllib_http", real)
            if newer_first:
                save(ONE, folder_id="f-new")
                raise OSError("timeout")

            def newer(*args):                           # the older one fails while the newer is on its way
                if args[1].endswith("/v1/my-accounts/binding"):
                    ua.remember_for_hub({"status": "offline", "email": A},
                                        [{"account_name": ONE, "folder_id": "f-old"}], edit=True, mark=old)
                return real(*args)

            monkeypatch.setattr(ua, "_urllib_http", newer)
            save(ONE, folder_id="f-new")
            raise OSError("timeout")
        return real(method, url, headers, raw)

    old = next(ua._order)
    monkeypatch.setattr(ua, "_urllib_http", http)

    save(ONE, folder_id="f-old")
    flush(signed)

    assert values(signed, "folder_id")[ONE] == "f-new"


def test_a_save_that_fails_after_a_sync_sent_the_older_value_is_still_sent(signed, monkeypatch):
    """The newer save is on its way while a sync sends the older waiting value; then the newer one times out."""
    save_offline(signed, ONE, folder_id="f-old")
    real = ua._urllib_http

    def http(method, url, headers, raw):
        if url.endswith("/v1/my-accounts/binding") and b"f-new" in raw:
            monkeypatch.setattr(ua, "_urllib_http", real)
            flush(real)
            raise OSError("timeout")
        return real(method, url, headers, raw)

    monkeypatch.setattr(ua, "_urllib_http", http)

    assert save(ONE, folder_id="f-new")["hub"] == "pending"
    flush(signed)

    assert values(signed, "folder_id")[ONE] == "f-new"


@pytest.mark.parametrize("failing, saved", [(TWO, ONE), (ONE, TWO)])
def test_a_save_of_a_twin_does_not_drop_the_failed_save_of_the_other(signed, monkeypatch, failing, saved):
    real = ua._urllib_http

    def http(method, url, headers, raw):
        if url.endswith("/v1/my-accounts/binding") and b"f-mine" in raw:
            monkeypatch.setattr(ua, "_urllib_http", real)
            save(saved, folder_id="f-twin")
            raise OSError("timeout")
        return real(method, url, headers, raw)

    monkeypatch.setattr(ua, "_urllib_http", http)

    assert save(failing, folder_id="f-mine")["hub"] == "pending"
    flush(signed)

    assert (values(signed, "folder_id")[failing], values(signed, "folder_id")[saved]) == ("f-mine", "f-twin")


def test_a_newer_save_that_fails_during_the_sync_of_the_older_value_is_not_superseded(signed, monkeypatch):
    """The other order: the newer save times out while the sync's request is on its way."""
    save_offline(signed, ONE, folder_id="f-old")
    mark, after = next(ua._order), []
    real = ua.superseded

    def superseded(*args, **kwargs):
        real(*args, **kwargs)
        after.extend(ua.load_pending(A))    # before the send takes its row out of the queue (ACL-3735)

    monkeypatch.setattr(ua, "superseded", superseded)
    http = during(monkeypatch, "/v1/my-accounts/binding", lambda: ua.remember_for_hub(
        {"status": "offline", "email": A}, [{"account_name": ONE, "folder_id": "f-new"}], edit=True, mark=mark))

    ua.flush_pending(http, ua.load_key())

    assert [row.get("folder_id") for row in after] == ["f-new"]


def test_the_add_of_a_save_judges_by_the_order_of_the_save(signed):
    mark = next(ua._order)
    ua.queue_pending(A, [{"account_name": "Gamma 3", "folder_id": "f-newest"}])

    ua.save_in_hub({"account_name": "Gamma 3", "folder_id": "f-new"}, {}, edit=False, mark=mark)

    assert [row["folder_id"] for row in ua.load_pending(A)] == ["f-newest"]
