"""ACL-3652: Duplicate and the tabs of an account say the same about a history the Hub gave only in part."""
from __future__ import annotations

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


def test_an_own_unknown_campaign_says_the_same(world, cut):  # noqa: F811
    assert ha.duplicate(*ROW, "AccA")[1]["source"] == (ha.NOT_FOUND_IN_PART if cut else ha.MORE_AFTER_MINE)


def test_the_page_says_the_same_sentence():
    script = (Path(ha.__file__).parent / "static" / "company_traffic.js").read_text(encoding="utf-8")
    assert script.count("'" + ha.INCOMPLETE + " Some campaign names") == 1
    assert ha.NOT_FOUND_IN_PART.startswith(ha.INCOMPLETE)


def test_a_found_campaign_is_copied_as_before(world, cut):  # noqa: F811
    world["records"] = [("Bob", record())]
    data = ha.duplicate(*THEIRS, "AccA")[1]
    assert data["source"] == ha.FROM_ACM and data["name"] == "set-2" and data["form"]["fields"]["ad_0_tbody1"]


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
