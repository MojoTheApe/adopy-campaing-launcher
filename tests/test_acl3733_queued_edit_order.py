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
