"""ACL-3652: Duplicate and the tabs of an account say the same about a history the Hub gave only in part."""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from src.web import account_contents as ac, home_actions as ha, my_buyers
from tests.test_acl3555_home_actions import ROW, THEIRS, adset, record, snap, world  # noqa: F401
from tests.test_acl3628_account_contents import ok
from tests.test_company_traffic import env, stats  # noqa: F401


@pytest.fixture(params=(False, True), ids=("whole", "cut"))
def cut(request, world, monkeypatch):  # noqa: F811
    real = my_buyers._call

    def call(http, method, path, key, body=None):
        status, data = real(http, method, path, key, body)
        return status, {**data, "truncated": request.param} if path.startswith("/v1/build-history") else data

    monkeypatch.setattr(my_buyers, "_call", call)
    return request.param


def test_an_unknown_campaign_of_a_cut_history_is_not_called_missing(world, cut):  # noqa: F811
    data = ha.duplicate(*THEIRS, "AccA")[1]
    tab = ok("AccB", "Bob", "Kuwait")
    assert data["source"] == (ha.NOT_FOUND_IN_PART if cut else ha.MORE_AFTER_THEIRS)
    assert tab["names"] == ("incomplete" if cut else "ok") and [c["name"] for c in tab["campaigns"]] == [None]
    assert data["campaign"] == "" and data["failed"] is False
    assert len(world["hub"]) == 1                       # one reading for both


def own_tab(name="set-1"):
    """(what the tab of the own account says, the campaign name above this ad set)."""
    data = ok("AccA", "Ann", ROW[0])
    parent = next(a["parent"] for a in data["adsets"] if a["name"] == name)
    return data["names"], next(c["name"] for c in data["campaigns"] if c["key"] == parent)


def test_an_own_unknown_campaign_says_the_same_in_panel_and_tab(world, cut):  # noqa: F811
    source = ha.duplicate(*ROW, "AccA")[1]["source"]
    assert source == (ha.MINE_NOT_FOUND_IN_PART if cut else ha.MORE_AFTER_MINE)
    assert source.endswith(ha.MORE_AFTER_MINE)          # a refresh of the own account helps in both cases
    assert own_tab() == ("incomplete" if cut else "ok", None)


def test_a_campaign_of_the_saved_list_is_not_shown_twice(world, cut):  # noqa: F811
    """Its ad set was renamed since, so only the history knows the old name."""
    snap(world, adset(campaign="900", name="renamed"), campaigns=[{"id": "900", "name": "Own camp", "status": "ACTIVE"}])
    world["records"] = [("Ann", {**record(account="AccA", name="set-1"), "country": ROW[0]})]
    world["env"]["df"]["Campaign ID"] = "900"
    data = ok("AccA", "Ann", ROW[0])
    assert [c["name"] for c in data["campaigns"] if c["name"]] == ["Own camp"] and data["names"] == "ok"
    assert own_tab()[1] == "Own camp"


def test_a_silent_hub_is_said_in_the_own_tab_too(world, monkeypatch):  # noqa: F811
    real = my_buyers._call
    monkeypatch.setattr(my_buyers, "_call", lambda h, m, p, k, body=None:
                        (503, {}) if p.startswith("/v1/build-history") else real(h, m, p, k, body))
    assert ha.duplicate(*ROW, "AccA")[1]["source"] == ha.NOT_LOADED
    assert own_tab() == ("unavailable", None)


def test_an_own_campaign_the_hub_does_not_have_by_id_is_not_blamed_on_the_history(world, cut):  # noqa: F811
    snap(world, adset(campaign="900"), campaigns=[{"id": "900", "name": "Own camp"}])
    assert ha.duplicate(*ROW, "AccA")[1]["source"] == ha.MORE_AFTER_MINE
    assert "/v1/builds?campaign_id=900" in world["hub"]
    assert own_tab() == ("ok", "Own camp")


def test_a_failed_lookup_by_id_is_a_failed_reading(world, cut, monkeypatch):  # noqa: F811
    snap(world, adset(campaign="900"), campaigns=[{"id": "900", "name": "Own camp"}])
    real = my_buyers._call
    monkeypatch.setattr(my_buyers, "_call", lambda h, m, p, k, body=None:
                        (503, {}) if p.startswith("/v1/builds?") else real(h, m, p, k, body))
    data = ha.duplicate(*ROW, "AccA")[1]
    assert data["failed"] is True and data["source"] == ha.NOT_LOADED       # with Try again
    assert own_tab() == ("ok", "Own camp")


def test_try_again_asks_a_silent_hub_at_once(world, monkeypatch):  # noqa: F811
    real = my_buyers._call
    monkeypatch.setattr(my_buyers, "_call", lambda h, m, p, k, body=None:
                        real(h, m, p, k, body) if "operational-scope" in p else (503, {}))
    assert ha.duplicate(*THEIRS, "AccA")[1]["failed"]
    monkeypatch.setattr(my_buyers, "_call", real)
    world["records"] = [("Bob", record())]
    assert ha.duplicate(*THEIRS, "AccA")[1]["source"] == ha.FROM_ACM
    assert len(world["hub"]) == 1


def test_several_rows_ask_a_silent_hub_once(world, monkeypatch):  # noqa: F811
    asked, waiting, real_lock = [], threading.Semaphore(0), ac._history_lock

    class Counted:
        """Says when a request has looked at the kept answers, which it does before it waits for the reading."""
        def __enter__(self):
            real_lock.acquire()

        def __exit__(self, *exc):
            real_lock.release()
            waiting.release()

    def silent(path, key):
        asked.append(path)
        if len(asked) == 1:
            for _ in range(9):          # 8 first looks and the second one of the request that is reading
                assert waiting.acquire(timeout=20)
        raise ha._Unread("silent")

    def ask(_n):
        with pytest.raises(ha._Unread):
            ac.country_history("Kuwait", "k", again=True)

    monkeypatch.setattr(ac, "_history_lock", Counted())
    monkeypatch.setattr(ha, "_hub", silent)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(ask, range(8)))
    assert len(asked) == 1
    ask(0)
    assert len(asked) == 2              # Try again after that asks at once


def test_duplicate_finds_a_campaign_of_a_later_part(world, monkeypatch):  # noqa: F811
    """ACL-3653: the history comes in parts; Duplicate and the tab read all of them, once for both."""
    real, asked = my_buyers._call, []

    def call(http, method, path, key, body=None):
        if not path.startswith("/v1/build-history"):
            return real(http, method, path, key, body)
        asked.append(path.rsplit("cursor=", 1)[1])
        found = [] if asked[-1] == "" else [{"person": "Bob", "build": record()}]
        return 200, {"me": "Ann", "records": found, "specs": [], "truncated": not found, "next": None if found else "b"}

    monkeypatch.setattr(my_buyers, "_call", call)
    data, tab = ha.duplicate(*THEIRS, "AccA")[1], ok("AccB", "Bob", "Kuwait")
    assert data["source"] == ha.FROM_ACM and tab["campaigns"][0]["name"] == data["name"] and tab["names"] == "ok"
    assert asked == ["", "b"]


def test_the_page_says_the_same_sentence():
    script = (Path(ha.__file__).parent / "static" / "company_traffic.js").read_text(encoding="utf-8")
    assert script.count("'" + ha.INCOMPLETE + " Some campaign names") == 1
    for text in (ha.NOT_FOUND_IN_PART, ha.MINE_NOT_FOUND_IN_PART, ha.UNSURE_IN_PART):
        assert text.startswith(ha.INCOMPLETE)


@pytest.mark.parametrize("by_id", (False, True))
@pytest.mark.parametrize("mine", (False, True))
def test_a_found_campaign_is_certain_in_a_cut_history_only_by_its_id(world, cut, by_id, mine):  # noqa: F811
    world["records"] = [("Ann", {**record(account="AccA", name="set-1"), "country": ROW[0]})] if mine else [("Bob", record())]
    if by_id:
        world["env"]["df"]["Campaign ID"] = "900"
    data = ha.duplicate(*(ROW if mine else THEIRS), "AccA")[1]
    if mine:
        tab = own_tab()
    else:
        shown = ok("AccB", "Bob", "Kuwait")
        tab = shown["names"], shown["campaigns"][0]["name"]
    if cut and not by_id:
        assert data["source"] == ha.UNSURE_IN_PART and not data["name"]
        assert not data["form"]["fields"].get("ad_0_tbody1")
        assert tab == ("incomplete", None)
    else:
        assert data["source"] == ha.FROM_ACM and data["name"] and data["form"]["fields"]["ad_0_tbody1"]
        assert tab[1] == data["name"]


def test_several_campaigns_of_one_name_are_said_as_before(world, cut):  # noqa: F811
    world["records"] = [("Bob", record(1, campaign="900")), ("Bob", record(2, campaign="901"))]
    assert ha.duplicate(*THEIRS, "AccA")[1]["source"] == ha.SEVERAL


def test_an_own_campaign_found_by_its_id_is_copied(world, cut):  # noqa: F811
    snap(world, adset(campaign="900"))
    own = record(account="AccA", name="set-1")
    world["by_id"] = {own["build_id"]: own}
    assert ha.duplicate(*ROW, "AccA")[1]["source"] == ha.FROM_ACM


def test_a_hub_that_did_not_answer_is_still_that(world, cut, monkeypatch):  # noqa: F811
    real = my_buyers._call
    monkeypatch.setattr(my_buyers, "_call", lambda h, m, p, k, body=None:
                        real(h, m, p, k, body) if "operational-scope" in p else (503, {}))
    assert ha.duplicate(*THEIRS, "AccA")[1]["source"] == ha.NOT_LOADED
    assert ok("AccB", "Bob", "Kuwait")["names"] == "unavailable"


def test_tabs_and_panel_ask_with_one_address(world):  # noqa: F811
    ok("AccB", "Bob", "Kuwait")
    ha.duplicate(*THEIRS, "AccA")
    assert [p for p in world["hub"] if p.startswith("/v1/build-history")] == world["hub"][:1]
    ac.forget()
    ha.duplicate(*THEIRS, "AccA")
    assert world["hub"][0] == world["hub"][1]
