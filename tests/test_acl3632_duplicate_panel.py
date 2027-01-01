"""ACL-3632: what the Duplicate panel asks the server for. Invented data only."""
from __future__ import annotations

from fastapi.testclient import TestClient

from src.web import home_actions as ha
from tests.test_acl3369_operational_auth import scoped  # noqa: F401
from tests.test_acl3555_home_actions import ROW, THEIRS, env, record, stats, world  # noqa: F401


def two_sets(campaign="900"):
    one = record(campaign=campaign)
    second = {**one["ad_sets"][0], "id": "4", "index": 2, "name": "set-9"}
    return {**one, "ad_sets": [*one["ad_sets"], second]}


def test_two_ad_sets_of_one_campaign_name_the_same_saved_campaign(world):
    world["records"] = [("Bob", two_sets())]
    df = world["env"]["df"]
    world["env"]["df"] = __import__("pandas").concat(
        [df, df[df["Adset Name"] == "set-2"].assign(**{"Adset Name": "set-9"})], ignore_index=True)
    first = ha.duplicate(*THEIRS, "AccA")[1]
    second = ha.duplicate("Kuwait", "AccB", "set-9", "AccMine2")[1]
    assert first["campaign"] and first["campaign"] == second["campaign"]
    assert first["name"] == "set-2" and "900" not in first["campaign"]


def test_an_unknown_campaign_has_no_mark_and_no_name(world):
    data = ha.duplicate(*THEIRS, "AccA")[1]
    assert data["campaign"] == "" and data["name"] == ""
    world["records"] = [("Bob", record(1, campaign="900")), ("Bob", record(2, campaign="901"))]
    assert ha.duplicate(*THEIRS, "AccA")[1]["campaign"] == ""


def test_the_route_refuses_a_target_that_is_not_the_persons_own_account(world):
    from src.web.app import app

    client = TestClient(app, base_url="http://127.0.0.1")
    world["records"] = [("Bob", record())]
    for where, to in ((THEIRS, "AccB"), (ROW, "AccB"), (THEIRS, "")):
        got = client.get("/api/company-traffic/duplicate",
                         params={"country": where[0], "account": where[1], "adset": where[2], "to": to})
        assert got.status_code == 403 and got.json() == {"error": ha.NOT_YOUR_ACCOUNT}, (where, to)
    assert world["hub"] == []
