"""ACL-3653: the app reads a large campaign history of the Hub in parts. Invented data only."""
from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import pytest

from src.web import account_contents as ac, my_buyers
from tests.test_acl3555_home_actions import record, world  # noqa: F401
from tests.test_acl3628_account_contents import _no_kept_history, assert_sums, ok, read  # noqa: F401
from tests.test_company_traffic import env, stats  # noqa: F401


@pytest.fixture
def hub(world, monkeypatch):  # noqa: F811
    """``parts``: the answers by cursor; a number instead of an answer is the status of a failure."""
    state = {"parts": {}, "asked": []}
    real = my_buyers._call

    def call(http, method, path, key, body=None):
        if not path.startswith("/v1/build-history"):
            return real(http, method, path, key, body)
        cursor = parse_qs(urlsplit(path).query, keep_blank_values=True)["cursor"][0]
        state["asked"].append(cursor)
        found = state["parts"][cursor]
        return (found, None) if isinstance(found, int) else (200, found)

    monkeypatch.setattr(my_buyers, "_call", call)
    return state


def part(*builds, next_=None, **more):
    return {"me": "Ann", "records": [{"person": "Bob", "build": b} for b in builds], "specs": [],
            "truncated": next_ is not None, "next": next_, **more}


def names(data):
    return [c["name"] for c in data["campaigns"]]


def test_a_name_from_a_later_part_is_shown_and_every_part_is_asked_once(hub):
    hub["parts"] = {"": part(record(2, name="other", campaign="901"), next_="5|2026-12-01T00:00:00+00:00|x|-|0"),
                    "5|2026-12-01T00:00:00+00:00|x|-|0": part(record(3, name="third", campaign="902"), next_="b"),
                    "b": part(record(campaign="900"))}
    data = ok("AccB", "Bob", "Kuwait")
    assert names(data) == ["set-2"] and data["names"] == "ok"
    assert_sums(data)
    assert ok("AccB", "Bob", "Kuwait") == data
    assert hub["asked"] == list(hub["parts"])


def test_all_parts_are_one_answer(hub):
    hub["parts"] = {"": {**part(next_="b"), "records": [1], "specs": [2]}, "b": {**part(), "records": [3], "specs": [4]}}
    data, failed, size = ac._in_parts("/v1/build-history?cursor=", "k")
    assert data == {"me": "Ann", "records": [1, 3], "specs": [2, 4], "truncated": False} and failed is False
    assert size == sum(len(json.dumps(p)) for p in hub["parts"].values())


def test_a_failed_part_leaves_the_loaded_ones_and_is_asked_again_soon(hub, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(ac.time, "monotonic", lambda: clock[0])
    monkeypatch.setitem(hub["parts"], "", part(record(campaign="900"), next_="b"))
    hub["parts"]["b"] = 503
    data = ok("AccB", "Bob", "Kuwait")
    # Two campaigns could have this name while a part is missing: nothing is named, and the answer says why.
    assert data["names"] == "incomplete" and names(data) == [None]
    assert_sums(data)
    assert len(ac._country_history("/v1/build-history?cursor=", "k")["records"]) == 1
    hub["parts"]["b"] = part()
    clock[0] += ac.HISTORY_FAILED_S
    data = ok("AccB", "Bob", "Kuwait")
    assert data["names"] == "ok" and names(data) == ["set-2"]


def test_a_loaded_name_the_statistics_prove_stays_when_a_part_failed(hub, world):  # noqa: F811
    world["env"]["df"]["Campaign ID"] = "900"
    hub["parts"] = {"": part(record(campaign="900"), next_="b"), "b": 0}
    data = ok("AccB", "Bob", "Kuwait")
    assert names(data) == ["set-2"] and data["names"] == "incomplete"


def test_no_more_parts_than_the_bound(hub):
    hub["parts"] = {"": part(record(1), next_="1"), **{str(n): part(record(n + 1), next_=str(n + 1)) for n in range(1, 40)}}
    got = ac._country_history("/v1/build-history?cursor=", "k")
    assert len(hub["asked"]) == len(got["records"]) == ac.HISTORY_PARTS and got["truncated"] is True
    ac.forget()
    assert ok("AccB", "Bob", "Kuwait")["names"] == "incomplete"


def test_no_new_part_after_the_time_is_over(hub, monkeypatch):
    clock = [100.0]

    def tick():
        clock[0] += ac.HISTORY_PARTS_S / 2
        return clock[0]

    hub["parts"] = {"": part(record(1), next_="1"), **{str(n): part(record(n + 1), next_=str(n + 1)) for n in range(1, 40)}}
    monkeypatch.setattr(ac.time, "monotonic", tick)
    got, failed, _size = ac._in_parts("/v1/build-history?cursor=", "k")
    assert len(hub["asked"]) == 2 and got["truncated"] is True and failed is False


def test_no_new_part_after_the_size_is_reached(hub, monkeypatch):
    hub["parts"] = {"": part(record(1), next_="1"), **{str(n): part(record(n + 1), next_=str(n + 1)) for n in range(1, 40)}}
    monkeypatch.setattr(ac, "HISTORY_CHARS", len(json.dumps(hub["parts"][""])) * 2)
    got, failed, size = ac._in_parts("/v1/build-history?cursor=", "k")
    assert len(hub["asked"]) == len(got["records"]) <= 3 and size >= ac.HISTORY_CHARS
    assert got["truncated"] is True and failed is False
    ac.forget()
    assert ok("AccB", "Bob", "Kuwait")["names"] == "incomplete"


def test_large_histories_of_several_countries_are_not_kept_together(hub, monkeypatch):
    hub["parts"] = {"": part(record(1))}
    one = len(json.dumps(hub["parts"][""]))
    monkeypatch.setattr(ac, "HISTORY_CHARS", int(one * 2.5))
    for name in "abc":
        ac._country_history(f"/v1/build-history?country={name}&cursor=", "k")
    assert len(ac._history) == 2 and len(hub["asked"]) == 3
    ac._country_history("/v1/build-history?country=c&cursor=", "k")
    assert len(hub["asked"]) == 3                               # the newest ones stay
    monkeypatch.setattr(ac, "HISTORY_CHARS", 1)
    ac._country_history("/v1/build-history?country=d&cursor=", "k")
    ac._country_history("/v1/build-history?country=d&cursor=", "k")
    assert len(ac._history) == 1 and len(hub["asked"]) == 4     # a history above the bound alone is still kept


@pytest.mark.parametrize("cut", (False, True))
def test_an_older_hub_gives_its_one_answer(hub, cut):
    answer = part(record(campaign="900"), truncated=cut)
    del answer["next"]
    hub["parts"] = {"": answer}
    data = ok("AccB", "Bob", "Kuwait")
    assert hub["asked"] == [""] and data["names"] == ("incomplete" if cut else "ok")


def test_a_first_part_that_failed_is_no_history(hub):
    hub["parts"] = {"": 503}
    assert ok("AccB", "Bob", "Kuwait")["names"] == "unavailable"
