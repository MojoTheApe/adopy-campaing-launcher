"""ACL-3628: campaigns, ad sets and ads of one account (GET /api/company-traffic/account). Invented data only."""
from __future__ import annotations

import hashlib
import json
import socket
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from src.analysis_agent import account_spend_api
from src.web import account_contents as ac, company_traffic as ct, home_actions as ha, my_buyers
from tests.test_acl3555_home_actions import adset, record, snap, world  # noqa: F401
from tests.test_company_traffic import ROWS, _raw, _stats, env, stats  # noqa: F401

FIELDS = ("spend", "leads", "ftds", "net")


@pytest.fixture(autouse=True)
def _no_kept_history():
    ac.forget()
    yield
    ac.forget()


def read(account="AccA", buyer="Ann", country="", **kw):
    return ac.read(account, buyer, country, kw.get("date_from", "2026-03-01"), kw.get("date_to", "2026-03-31"),
                   kw.get("span", ""), kw.get("also", ()))


def ok(*args, **kw):
    status, data = read(*args, **kw)
    assert status == 200, data
    return data


def by_name(items):
    return {i["name"]: i for i in items}


def assert_sums(data):
    for level in ("campaigns", "adsets", "ads"):
        for field in FIELDS:
            assert sum(i[field] or 0 for i in data[level]) == pytest.approx(data["totals"][field], abs=0.001), (level, field)
    keys = {i["key"] for level in ("campaigns", "adsets", "ads") for i in data[level]}
    assert len(keys) == sum(len(data[level]) for level in ("campaigns", "adsets", "ads"))
    assert {i["parent"] for i in data["adsets"]} <= {c["key"] for c in data["campaigns"]}
    assert {i["parent"] for i in data["ads"]} <= {a["key"] for a in data["adsets"]}


def rows(world, *more, base=ROWS):  # noqa: F811
    world["env"]["df"] = _stats(list(base) + list(more))


def ad(oid, name, parent="11", status="ACTIVE"):
    return {"id": oid, "adset_id": parent, "name": name, "status": status, "effective_status": status}


def own_list(world, *adsets, campaigns, ads=(), account="AccA", currency="USD"):  # noqa: F811
    snap(world, *adsets, campaigns=campaigns, account=account, currency=currency)
    world["snaps"][account].ads = list(ads)
    world["snaps"][account].finished_at_utc = "2026-03-04T07:00:00+00:00"


def campaign(oid="1", name="Camp one", status="ACTIVE", daily=None):
    return {"id": oid, "name": name, "status": status, "effective_status": status, "daily_budget": daily,
            "lifetime_budget": None}


# -- own account --------------------------------------------------------------

def test_own_account_gets_campaigns_budgets_and_on_off_from_the_saved_list(world):  # noqa: F811
    own_list(world, adset(daily=4000), adset("12", "2", "quiet", "PAUSED"), adset("13", "3", "gone", "ARCHIVED"),
             adset("14", "3", "of a deleted campaign"),
             campaigns=[campaign(daily=9000), campaign("2", "Camp paused", "PAUSED"), campaign("3", "Old", "DELETED")],
             ads=[ad("101", "1_a"), ad("102", "idle"), ad("103", "removed", status="DELETED"), ad("104", "q", "12")])
    data = ok()
    assert data["mine"] is True and data["names"] == "ok" and data["saved_at"] == "2026-03-04T07:00:00+00:00"
    camps = by_name(data["campaigns"])
    assert set(camps) == {"Camp one", "Camp paused", None}
    one = camps["Camp one"]
    assert (one["id"], one["status"], one["spend"], one["leads"], one["ftds"]) == ("1", "ACTIVE", 150.0, 7, 1)
    assert one["budget"] == {"kind": "daily", "amount": 90.0, "currency": "USD"}
    paused = camps["Camp paused"]
    assert (paused["status"], paused["spend"], paused["cpl"], paused["currency"]) == ("PAUSED", 0, None, "USD")
    assert camps[None]["unknown"] is True and camps[None]["spend"] == 7.0 and camps[None]["id"] is None
    sets = by_name(data["adsets"])
    assert (sets["set-1"]["id"], sets["set-1"]["status"]) == ("11", "ACTIVE")
    assert sets["set-1"]["budget"] == {"kind": "daily", "amount": 40.0, "currency": "USD"}
    assert sets["quiet"]["status"] == "PAUSED" and sets["quiet"]["spend"] == 0 and "gone" not in sets
    assert "of a deleted campaign" not in sets
    assert sets[None]["parent"] == camps[None]["key"]
    ads = {(a["parent"], a["name"]): a for a in data["ads"]}
    assert ads["s:11", "1_a"]["id"] == "101" and ads["s:11", "1_a"]["spend"] == 150.0
    assert ads["s:11", "idle"]["spend"] == 0 and ("s:11", "removed") not in ads
    assert ads["s:12", "q"]["id"] == "104" and ads["s:unknown", "1_a"]["id"] is None
    assert_sums(data)
    assert world["hub"] == []


@pytest.mark.parametrize("two", [True, False])
def test_an_own_ad_set_that_fits_no_one_saved_ad_set_has_no_campaign(world, two):  # noqa: F811
    sets = (adset(), adset("12", "2")) if two else (adset(name="something else"),)
    own_list(world, *sets, campaigns=[campaign(), campaign("2", "Camp two")], ads=[ad("101", "1_a")])
    data = ok()
    unknown = by_name(data["campaigns"])[None]
    assert unknown["spend"] == 157.0
    stat = next(a for a in data["adsets"] if a["name"] == "set-1" and a["spend"])
    assert stat["id"] is None and stat["parent"] == unknown["key"]
    real = [i for level in ("campaigns", "adsets", "ads") for i in data[level] if i["id"]]
    # Two saved ad sets of the name: the traffic is of one of them, so theirs is not known. Another name: it has none.
    unsure = {i["id"] for i in real if i["unsure"]}
    assert unsure == ({"1", "2", "11", "12", "101"} if two else set())
    assert {i["id"] for i in real if i["spend"] is None and i["leads"] is None and i["cpa"] is None} == unsure
    assert all(i["spend"] == 0 for i in real if i["id"] not in unsure)
    assert_sums(data)


def test_an_ad_is_matched_only_by_one_exact_name_in_its_own_ad_set(world):  # noqa: F811
    own_list(world, adset(), adset("12", name="other"), campaigns=[campaign()],
             ads=[ad("101", "1_a"), ad("102", "1_a"), ad("103", "1_a", "12")])
    data = ok()
    traffic = [a for a in data["ads"] if a["parent"] == "s:11" and a["spend"]]
    assert [(a["id"], a["name"], a["spend"]) for a in traffic] == [(None, "1_a", 150.0)]
    assert {a["id"]: (a["spend"], a["unsure"]) for a in data["ads"] if a["id"]} == {
        "101": (None, True), "102": (None, True), "103": (0, False)}
    assert by_name(data["adsets"])["set-1"]["spend"] == 150.0 and not by_name(data["adsets"])["set-1"]["unsure"]
    assert_sums(data)


def test_without_a_saved_list_everything_own_is_under_the_unknown_campaign(world):  # noqa: F811
    data = ok()
    assert data["saved_at"] is None and [c["name"] for c in data["campaigns"]] == [None]
    assert set(by_name(data["adsets"])) == {"set-1", None}
    assert_sums(data)
    assert [p.split("?")[0] for p in world["hub"]] == ["/v1/build-history"]     # ACL-3652: as Duplicate does


def test_a_campaign_with_known_and_unsure_traffic_keeps_its_number_and_says_so(world):  # noqa: F811
    rows(world, _raw("2026-03-03", "1", "AccA", "clear", "Mexico", 20.0, 1, 0))
    own_list(world, adset("10", name="clear"), adset(), adset("12"), campaigns=[campaign()])
    data = ok()
    one = by_name(data["campaigns"])["Camp one"]
    assert (one["spend"], one["unsure"]) == (20.0, True)
    clear = by_name(data["adsets"])["clear"]
    assert (clear["spend"], clear["unsure"]) == (20.0, False)
    assert_sums(data)


def test_an_own_ad_set_with_another_buyers_traffic_is_not_shown_as_zero(world):  # noqa: F811
    rows(world, _raw("2026-03-03", "2", "AccA", "bobs", "Mexico", 33.0, 1, 0))
    own_list(world, adset(), adset("12", "2", "bobs"), campaigns=[campaign(), campaign("2", "Camp two")])
    data = ok()
    bobs = by_name(data["adsets"])["bobs"]
    assert (bobs["spend"], bobs["unsure"]) == (None, True) and by_name(data["campaigns"])["Camp two"]["spend"] is None
    assert data["totals"]["spend"] == pytest.approx(157.0)
    assert_sums(data)


@pytest.mark.parametrize("state", ["ok", "partial"])
def test_a_partly_read_saved_list_says_so(world, state):  # noqa: F811
    own_list(world, adset(), campaigns=[campaign()])
    world["snaps"]["AccA"].state = state
    assert ok()["saved_partial"] is (state == "partial")


def test_two_own_accounts_of_the_name_with_one_list_unread_use_no_list(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ct, "_own_names", lambda: ["AccA one", "AccA two"])
    own_list(world, adset(), campaigns=[campaign()], account="AccA one")
    data = ok()
    assert data["saved_at"] is None and [c["name"] for c in data["campaigns"]] == [None]


def test_empty_ad_names_stay_in_the_sums_as_one_unknown_item(world):  # noqa: F811
    rows(world, _raw("2026-03-04", "1", "AccA", "set-1", "Mexico", 3.0, 1, 0, AD_TITLE=""),
         _raw("2026-03-05", "1", "AccA", "set-1", "Mexico", 4.0, 1, 0, AD_TITLE="Unknown"),
         _raw("2026-03-05", "1", "AccA", "", "Mexico", 2.0, 1, 0))
    data = ok()
    nameless = [a for a in data["ads"] if a["name"] is None]
    assert [(a["parent"], a["spend"]) for a in nameless] == [("s:name:set-1", 7.0)]
    assert by_name(data["adsets"])[None]["spend"] == 9.0
    assert data["totals"]["spend"] == pytest.approx(166.0)
    assert_sums(data)


# -- another buyer ------------------------------------------------------------

def test_another_buyers_campaigns_carry_the_hub_name_and_nothing_else(world):  # noqa: F811
    world["records"] = [("bob@example.test", record(name="set-2")), ("bob@example.test", record(2, name="nothing", campaign="901"))]
    world["records"][0][1]["campaign"]["name"] = "Their campaign"
    data = ok("AccB", "Bob")
    camps = by_name(data["campaigns"])
    assert set(camps) == {"Their campaign", None}
    assert camps["Their campaign"]["spend"] == 40.0 and camps[None]["spend"] == 10.0
    for item in data["campaigns"] + data["adsets"] + data["ads"]:
        assert item["id"] is None and item["status"] is None and item.get("budget") is None
    assert data["saved_at"] is None and data["mine"] is False and data["names"] == "ok"
    assert_sums(data)
    text = json.dumps(data)
    for secret in ("@", "a" * 64, "theirs.example", "900", "act_1", "Body", "Forex", "00000000-"):
        assert secret not in text, secret
    assert sorted(p.split("?")[0] for p in world["hub"]) == ["/v1/build-history"] * 2  # Kuwait and France


def test_one_history_request_when_a_country_is_given(world):  # noqa: F811
    data = ok("AccB", "Bob", "Kuwait")
    assert [a["name"] for a in data["adsets"]] == ["set-2"] and data["totals"]["spend"] == 40.0
    assert len(world["hub"]) == 1 and "country=kuwait&country=kw" in world["hub"][0]


def test_the_history_is_kept_for_a_minute_per_session(world, monkeypatch):  # noqa: F811
    clock = [100.0]
    monkeypatch.setattr(ac.time, "monotonic", lambda: clock[0])
    first = ok("AccB", "Bob", "Kuwait")
    assert ok("AccB", "Bob", "Kuwait") == first and len(world["hub"]) == 1
    clock[0] += ac.HISTORY_S
    ok("AccB", "Bob", "Kuwait")
    assert len(world["hub"]) == 2
    ac._country_history("/v1/build-history?country=kuwait&country=kw&from=2024-01-01&to=2099-12-31", "another-key")
    assert len(world["hub"]) == 3


def test_countries_do_not_push_out_or_wait_for_each_other(world, monkeypatch):  # noqa: F811
    for _ in range(3):
        ok("AccB", "Bob", "Kuwait")
        ok("AccB", "Bob", "France")
    assert len(world["hub"]) == 2
    asked, both = [], threading.Barrier(2, timeout=20)

    def slow(path, key):
        asked.append(path)
        both.wait()                     # passes only when both countries are being read at once
        return {"path": path}

    monkeypatch.setattr(ac.ha, "_hub", slow)
    paths = ["/one", next(p for p in (f"/other{i}" for i in range(99)) if _slot(p) != _slot("/one"))]
    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(lambda p: ac._country_history(p, "k")["path"], paths * 4))
    assert got == paths * 4 and sorted(asked) == sorted(paths)


def _slot(path):
    return int(hashlib.sha256(f"k\n{path}".encode()).hexdigest()[:8], 16) % len(ac._reading)


def test_only_a_few_answers_are_kept(monkeypatch):
    monkeypatch.setattr(ac.ha, "_hub", lambda path, key: {"path": path})
    for i in range(ac.HISTORY_KEPT + 3):
        ac._country_history(f"/{i}", "k")
    assert len(ac._history) == ac.HISTORY_KEPT


@pytest.mark.parametrize("cut", [False, True])
@pytest.mark.parametrize("stats_id", ["", "900", "901"])
def test_a_cut_history_gives_only_names_the_statistics_prove(world, monkeypatch, cut, stats_id):  # noqa: F811
    """The Hub drops the oldest records when it cuts, and a record and its plan apart: a newer campaign can be missing."""
    real = my_buyers._call

    def call(http, method, path, key, body=None):
        status, data = real(http, method, path, key, body)
        return status, {**data, "truncated": cut} if path.startswith("/v1/build-history") else data

    monkeypatch.setattr(my_buyers, "_call", call)
    world["records"] = [("Bob", record(campaign="900"))]
    if stats_id:
        world["env"]["df"]["Campaign ID"] = stats_id
    data = ok("AccB", "Bob", "Kuwait")
    named = stats_id == "900" or not cut and not stats_id
    assert [c["name"] for c in data["campaigns"]] == (["set-2"] if named else [None])
    assert data["names"] == ("incomplete" if cut else "ok")
    assert_sums(data)


def test_two_campaigns_of_one_name_stay_two(world):  # noqa: F811
    rows(world, _raw("2026-03-03", "2", "AccB", "set-9", "Kuwait", 5.0, 0, 0))
    world["records"] = [("Bob", record(1, campaign="900")), ("Bob", record(2, name="set-9", campaign="901"))]
    for _person, build in world["records"]:
        build["campaign"]["name"] = "Same name"
    data = ok("AccB", "Bob", "Kuwait")
    assert [(c["name"], c["spend"]) for c in data["campaigns"]] == [("Same name", 40.0), ("Same name", 5.0)]
    assert "900" not in json.dumps(data["campaigns"]) and "901" not in json.dumps(data["campaigns"])
    assert_sums(data)

    def key_of(adset, answer):
        return next(a["parent"] for a in answer["adsets"] if a["name"] == adset)

    keys = {name: key_of(name, data) for name in ("set-2", "set-9")}
    assert len(set(keys.values())) == 2
    rows(world, _raw("2026-03-05", "2", "AccB", "set-9", "Kuwait", 500.0, 0, 0))        # now the other one spends more
    turned = ok("AccB", "Bob", "Kuwait")
    assert [c["spend"] for c in turned["campaigns"]] == [500.0, 40.0]
    assert {name: key_of(name, turned) for name in keys} == keys
    only = ok("AccB", "Bob", "Kuwait", date_from="2026-03-05")
    assert [c["key"] for c in only["campaigns"]] == [keys["set-9"]]


@pytest.mark.parametrize("own_pe_list", [False, True])
def test_traffic_under_another_name_of_the_account_is_not_shown_as_zero(world, own_pe_list):  # noqa: F811
    """"AccA MX" and "AccA PE" with one saved list: the list can be of both."""
    rows(world, _raw("2026-03-03", "1", "AccA MX", "set-1", "Mexico", 20.0, 1, 0),
         _raw("2026-03-03", "1", "AccA PE", "south", "Mexico", 77.0, 1, 0), base=())
    own_list(world, adset(), adset("12", "2", "south"), campaigns=[campaign(), campaign("2", "Camp two")],
             account="AccA MX" if own_pe_list else "AccA")
    if own_pe_list:
        own_list(world, adset("55", "5", "south"), campaigns=[campaign("5", "Camp PE")], account="AccA PE")
    data = ok("AccA MX", "Ann")
    south = by_name(data["adsets"])["south"]
    assert data["totals"]["spend"] == 20.0 and by_name(data["adsets"])["set-1"]["spend"] == 20.0
    assert (south["spend"], south["unsure"]) == ((0, False) if own_pe_list else (None, True))
    assert_sums(data)


def test_a_name_read_beside_this_one_makes_nothing_unsure(world):  # noqa: F811
    more = [_raw("2026-03-03", "1", "AccA MX", "set-1", "Mexico", 20.0, 1, 0),
            _raw("2026-03-03", "1", "AccA PE", "south", "Mexico", 77.0, 1, 0)]
    rows(world, *more, base=())
    own_list(world, adset(), adset("12", "2", "south"), campaigns=[campaign(), campaign("2", "Camp two")])
    south = by_name(ok("AccA MX", "Ann", also=["AccA PE"])["adsets"])["south"]
    assert (south["spend"], south["unsure"]) == (0, False)
    south = by_name(ok("AccA PE", "Ann", also=["AccA MX"])["adsets"])["south"]
    assert (south["spend"], south["unsure"]) == (77.0, False)
    # the same name of another buyer is not on the screen of this account
    rows(world, *more, _raw("2026-03-03", "2", "AccA PE", "south", "Mexico", 5.0, 1, 0), base=())
    assert by_name(ok("AccA MX", "Ann", also=["AccA PE"])["adsets"])["south"]["unsure"] is True


def test_a_name_read_beside_that_fits_two_accounts_stays_unsure(world, monkeypatch):  # noqa: F811
    """"AccA" can be "AccA PE" too, whose list is not read: its answer has the money under an unknown campaign."""
    rows(world, _raw("2026-03-03", "1", "AccA SA", "set-1", "Mexico", 20.0, 1, 0),
         _raw("2026-03-03", "1", "AccA", "south", "Mexico", 60.0, 1, 0), base=())
    monkeypatch.setattr(ct, "_own_names", lambda: ["AccA SA", "AccA PE"])
    own_list(world, adset(), adset("12", "2", "south"), campaigns=[campaign(), campaign("2", "Camp two")], account="AccA SA")
    south = by_name(ok("AccA SA", "Ann", also=["AccA"])["adsets"])["south"]
    assert (south["spend"], south["unsure"]) == (None, True)
    beside = by_name(ok("AccA", "Ann", also=["AccA SA"])["adsets"])["south"]
    assert beside["spend"] == 60.0 and beside["key"] != south["key"]


def test_two_saved_ad_sets_of_the_name_read_beside_stay_unsure(world):  # noqa: F811
    """The answer for the other name cannot say which of the two has the money, so neither gets a sure number here."""
    rows(world, _raw("2026-03-03", "1", "AccA MX", "set-1", "Mexico", 20.0, 1, 0),
         _raw("2026-03-03", "1", "AccA PE", "south", "Mexico", 77.0, 1, 0), base=())
    own_list(world, adset(), adset("12", "2", "south"), adset("13", "3", "south"),
             campaigns=[campaign(), campaign("2", "Camp two"), campaign("3", "Camp three")])
    south = [a for a in ok("AccA MX", "Ann", also=["AccA PE"])["adsets"] if a["name"] == "south"]
    assert [(a["spend"], a["unsure"]) for a in south] == [(None, True)] * 2


def test_the_route_passes_the_names_read_beside(monkeypatch):
    from src.web import app as web

    got = []
    monkeypatch.setattr(ac, "read", lambda *args: (got.append(args), (200, {}))[1])
    TestClient(web.app, base_url="http://127.0.0.1").get("/api/company-traffic/account", params={"account": "AccA", "buyer": "Ann", "also": ["AccA PE", "AccA MX"]})
    assert got == [("AccA", "Ann", "", "", "", "", ["AccA PE", "AccA MX"], "")]


def test_two_campaigns_of_the_name_give_no_name(world):  # noqa: F811
    world["records"] = [("Bob", record(1, campaign="900")), ("Bob", record(2, campaign="901"))]
    data = ok("AccB", "Bob", "Kuwait")
    assert [c["name"] for c in data["campaigns"]] == [None] and data["names"] == "ok"


def test_traffic_older_than_the_publication_belongs_to_another_campaign(world):  # noqa: F811
    world["records"] = [("Bob", record())]
    assert [c["name"] for c in ok("AccB", "Bob", "Kuwait")["campaigns"]] == ["set-2"]
    rows(world, _raw("2026-02-10", "2", "AccB", "set-2", "Kuwait", 5.0, 0, 0))
    assert [c["name"] for c in ok("AccB", "Bob", "Kuwait")["campaigns"]] == [None]   # also outside the period


def test_a_record_of_another_account_or_likeness_names_nothing(world):  # noqa: F811
    world["records"] = [("Bob", record(1, account="AccC")), ("Bob", record(2, name="set-2 copy", campaign="901"))]
    assert [c["name"] for c in ok("AccB", "Bob", "Kuwait")["campaigns"]] == [None]


def test_the_name_must_fit_in_every_country_of_the_ad_set(world):  # noqa: F811
    rows(world, _raw("2026-03-03", "2", "AccB", "set-2", "France", 5.0, 0, 0))
    world["records"] = [("Bob", record())]        # a Kuwait record only
    data = ok("AccB", "Bob")
    assert [c["name"] for c in data["campaigns"]] == [None] and data["names"] == "ok"
    assert "set-2" in [c["name"] for c in ok("AccB", "Bob", "Kuwait")["campaigns"]]


def test_a_shared_account_shows_each_buyer_only_their_own_rows(world):  # noqa: F811
    rows(world, _raw("2026-03-03", "2", "AccA", "bob-set", "Mexico", 33.0, 1, 0))
    assert ok("AccA", "Ann")["totals"]["spend"] == pytest.approx(157.0)
    theirs = ok("AccA", "bob")
    assert [a["name"] for a in theirs["adsets"]] == ["bob-set"] and theirs["totals"]["spend"] == 33.0


@pytest.mark.parametrize("answer", [(0, None), (500, {"error": "x"}), OSError("down")])
def test_without_the_history_the_request_succeeds_and_says_so(world, monkeypatch, answer):  # noqa: F811
    real = my_buyers._call

    def call(http, method, path, key, body=None):
        if path.startswith("/v1/build-history"):
            if isinstance(answer, Exception):
                raise answer
            return answer
        return real(http, method, path, key, body)

    monkeypatch.setattr(my_buyers, "_call", call)
    data = ok("AccB", "Bob")
    assert data["names"] == "unavailable" and [c["name"] for c in data["campaigns"]] == [None]
    assert set(by_name(data["adsets"])) == {"set-2", "set-3"} and len(data["ads"]) == 2
    assert_sums(data)


# -- numbers ------------------------------------------------------------------

@pytest.mark.parametrize("account,buyer", [("AccA", "Ann"), ("AccB", "Bob")])
def test_the_numbers_are_those_of_the_account_in_the_feed(world, account, buyer):  # noqa: F811
    feed = [r for r in ct.read("2026-03-01", "2026-03-31")[1]["rows"]
            if r["account"] == account and r["buyer"] == buyer.casefold()]
    data = ok(account, buyer)
    for field in FIELDS:
        assert data["totals"][field] == pytest.approx(sum(r[field] for r in feed))
    stat = {a["name"]: a for a in data["adsets"]}
    for r in feed:
        item = stat[r["adset"] if r["matched"] else None]
        assert [item[k] for k in ("cpl", "cpa", "vs_goal_pct")] == [r[k] for k in ("cpl", "cpa", "vs_goal_pct")]


def test_different_currencies_are_not_added_up(world):  # noqa: F811
    rows(world, _raw("2026-03-03", "1", "AccA", "set-eur", "Mexico", 30.0, 2, 1, STATS_CURRENCY="EUR"))
    data = ok()
    assert data["currency"] == ""
    assert data["totals"]["spend"] is None and data["totals"]["net"] is None and data["totals"]["cpa"] is None
    assert data["totals"]["ftds"] == 4
    euro = by_name(data["adsets"])["set-eur"]
    assert (euro["currency"], euro["spend"], euro["cpa"]) == ("EUR", 30.0, 30.0)
    assert by_name(data["campaigns"])[None]["spend"] is None


@pytest.mark.parametrize("account,buyer", [("Nope", "Ann"), ("AccA", "Nobody")])
def test_an_unknown_account_or_buyer_is_empty(world, account, buyer):  # noqa: F811
    data = ok(account, buyer)
    assert (data["campaigns"], data["adsets"], data["ads"]) == ([], [], [])
    assert data["totals"] == {"spend": 0, "leads": 0, "ftds": 0, "net": 0, "cpl": None, "cpa": None}
    assert world["hub"] == []


def test_without_statistics_the_saved_list_has_no_invented_zeros(world):  # noqa: F811
    own_list(world, adset(), campaigns=[campaign()])
    world["env"]["df"] = None
    data = ok()
    assert data["stats_available"] is False and data["totals"]["spend"] is None
    assert [(c["name"], c["spend"]) for c in data["campaigns"]] == [("Camp one", None)]


@pytest.mark.parametrize("times, said", [(["10:00"], "10:00"), (["10:00", "11:00"], "changed")])
def test_the_answer_says_of_which_report_its_numbers_are(world, monkeypatch, times, said):  # noqa: F811
    """ACL-3636: the feed keeps an answer from before its traffic only when both are of one report."""
    from src.web import cache
    left = list(times)
    monkeypatch.setattr(cache, "cache_built_at", lambda: left.pop(0) if len(left) > 1 else left[0])
    assert ok()["stats_time"] == said


# -- access, errors, side effects ---------------------------------------------

@pytest.mark.parametrize("change,status", [({"email": ""}, 401), ({"status": 403}, 403), ({"status": 0}, 503),
                                           ({"role": "nobody"}, 403)])
def test_signed_out_and_disabled_get_no_data(world, change, status):  # noqa: F811
    world["env"].update(change)
    got, data = read("AccB", "Bob")
    assert got == status and set(data) == {"error"} and world["hub"] == []


def test_missing_parameters_bad_dates_and_failures(world, monkeypatch):  # noqa: F811
    assert read("", "Ann") == (400, {"error": ac.BAD_ACCOUNT})
    assert read("AccA", " ") == (400, {"error": ac.BAD_ACCOUNT})
    assert read(date_from="yesterday") == (400, {"error": ct.BAD_PERIOD})
    monkeypatch.setattr(ac, "_answer", lambda *a: 1 / 0)
    assert read() == (500, {"error": ac.FAILED})


@pytest.mark.parametrize("account,buyer", [("AccA", "Ann"), ("AccB", "Bob")])
def test_no_meta_call_no_profile_no_write(world, monkeypatch, tmp_path, account, buyer):  # noqa: F811
    def forbidden(*_a, **_k):
        raise AssertionError("must not be called")

    monkeypatch.setattr(account_spend_api, "_session", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    own_list(world, adset(), campaigns=[campaign()])
    before = {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")}
    assert ok(account, buyer)["names"] == "ok"
    assert {p: p.stat().st_mtime_ns for p in tmp_path.rglob("*")} == before


def test_route_passes_the_parameters_and_forbids_caching(world):  # noqa: F811
    from src.web.app import app

    client = TestClient(app, base_url="http://127.0.0.1")
    got = client.get("/api/company-traffic/account", params={
        "account": "AccB", "buyer": "Bob", "country": "Kuwait", "date_from": "2026-03-01", "date_to": "2026-03-31"})
    assert got.status_code == 200 and "no-store" in got.headers["cache-control"]
    assert got.json()["totals"]["spend"] == 40.0 and "@" not in got.text
    assert client.get("/api/company-traffic/account").status_code == 400
    world["env"]["email"] = ""
    assert client.get("/api/company-traffic/account", params={"account": "AccB", "buyer": "Bob"}).status_code == 401
