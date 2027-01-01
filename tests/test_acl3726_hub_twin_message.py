"""ACL-3726: the Hub refuses a new name that differs only by spaces, and ACL says which account exists."""
from __future__ import annotations

import asyncio

import pytest

from src.web import account_move, app
from src.web import user_accounts as ua
from tests.test_acl3603_accounts_follow_the_person import (  # noqa: F401 - the Hub double
    A, computer, hub, sign_in)

ONE, TWO = "Alpha 1", "Alpha  1"


@pytest.fixture
def signed(hub, computer):
    computer()
    sign_in(A)
    return hub


def test_the_person_is_told_which_account_exists(signed, monkeypatch):
    def add(method, url, headers, raw):
        if url.endswith("/v1/my-accounts/add"):
            return 200, {}, {"results": [{"account_name": ONE, "status": "taken", "by_name": None,
                                          "similar_to": TWO}]}
        return signed(method, url, headers, raw)

    monkeypatch.setattr(ua, "_urllib_http", add)
    out = asyncio.run(app._hub_after_save({"account_name": ONE}, {}, new=True))

    assert out["hub"] == "refused" and TWO in out["hub_message"] and "only by spaces" in out["hub_message"]


def test_add_accounts_and_the_move_say_it_too(signed):
    def http(method, url, headers, raw):
        return 200, {}, {"results": [{"account_name": ONE, "status": "taken", "by_name": "Someone Else",
                                      "similar_to": TWO}]}

    answer = ua.add_to_hub([{"account_name": ONE}], http)
    added, later, taken, refused = account_move._offer(http, [{"account_name": ONE}])
    assert (added, later, taken) == ([], [], []) and "Alpha  1 already exists" in refused[0][1]

    rows = [{"state": "add", "account_name": ONE}]
    app._local_add_apply_hub(rows, answer)
    assert rows[0]["state"] == "taken" and rows[0]["error"].startswith("An account named Alpha  1 already exists.")
