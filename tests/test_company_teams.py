import hashlib

import pytest

from src.web import company_teams

KEY = "me@example.test.100.signature"
TEAMS = [{"id": "alpha", "name": "Alpha"}, {"id": "beta", "name": "Beta"}]


def _match(email):
    return hashlib.sha256(("acl-company-teams:" + email).encode()).hexdigest()


def _buyer(email, name, team_ids=()):
    return {"match": _match(email), "name": name, "team_ids": list(team_ids)}


@pytest.fixture
def hub(monkeypatch):
    state = {"calls": 0, "status": 200, "error": None, "clock": 1000.0, "key": KEY,
             "data": {"teams": TEAMS, "buyers": [
                 _buyer("bo@example.test", "Bo In Hub", ["alpha", "beta"]),
                 _buyer("cy@example.test", "Cy Two"),
                 _buyer("no@example.test", None, ["alpha"]),
             ]},
             "codes": {"bo@example.test": "101"}, "names": {"101": "Bo Stats"}}

    def http(method, url, headers, body):
        assert method == "GET" and body is None and url.endswith("/v1/company-teams")
        assert headers["Authorization"] == "Bearer " + state["key"]
        state["calls"] += 1
        if state["error"]:
            raise state["error"]
        return state["status"], {}, state["data"]

    company_teams.forget()
    monkeypatch.setattr(company_teams.my_buyers, "_transport", lambda: http)
    monkeypatch.setattr(company_teams.user_accounts, "load_key", lambda: state["key"])
    monkeypatch.setattr(company_teams.buyer_feed, "_codes", lambda: state["codes"])
    monkeypatch.setattr(company_teams.cm_map, "load_cm_map", lambda: state["names"])
    monkeypatch.setattr(company_teams.time, "monotonic", lambda: state["clock"])
    yield state
    company_teams.forget()


UNAVAILABLE = {"available": False, "teams": [], "buyers": []}


def test_buyers_carry_the_statistics_name_and_nothing_about_the_email(hub):
    result = company_teams.read()
    assert result == {"available": True, "teams": TEAMS, "buyers": [
        {"name": "Bo Stats", "team_ids": ["alpha", "beta"]},
        {"name": "Cy Two", "team_ids": []},
    ]}


def test_a_hub_name_that_belongs_to_another_statistics_buyer_is_left_out(hub):
    hub["data"]["buyers"][1]["name"] = "bo stats"
    assert [b["name"] for b in company_teams.read()["buyers"]] == ["Bo Stats"]


@pytest.mark.parametrize("status,data", [
    (404, None), (401, None), (503, {"error": "unavailable"}), (200, None), (200, {}),
    (200, {"teams": "x", "buyers": []}),
])
def test_old_or_broken_hub_is_unavailable(hub, status, data):
    hub.update(status=status, data=data)
    assert company_teams.read() == UNAVAILABLE


def test_silent_hub_and_missing_session_are_unavailable(hub):
    hub["error"] = TimeoutError("timed out")
    assert company_teams.read() == UNAVAILABLE
    company_teams.forget()
    hub["key"] = ""
    assert company_teams.read() == UNAVAILABLE
    assert hub["calls"] == 1


def test_unusable_statistics_mapping_is_unavailable(hub, monkeypatch):
    def broken():
        raise ValueError("Unsupported BI mapping schema")

    monkeypatch.setattr(company_teams.buyer_feed, "_codes", broken)
    assert company_teams.read() == UNAVAILABLE


def test_answer_is_cached_briefly_per_session(hub):
    company_teams.read()
    hub["names"] = {"101": "Bo Renamed"}
    assert company_teams.read()["buyers"][0]["name"] == "Bo Renamed"
    assert hub["calls"] == 1
    hub["clock"] += company_teams.CACHE_S + 1
    company_teams.read()
    assert hub["calls"] == 2
    hub["key"] = "other@example.test.100.signature"
    company_teams.read()
    assert hub["calls"] == 3


# -- ACL-3633: the accounts of the company --------------------------------------

def _account(email, account, country="Chile", name=None):
    return {"match": _match(email), "account": account, "country": country, "name": name}


@pytest.fixture
def accounts_hub(hub, monkeypatch):
    hub["data"] = {"accounts": [
        _account("bo@example.test", "AccA", "Mexico", "Bo In Hub"),
        _account("cy@example.test", "AccB", "", "Cy Two"),
        _account("no@example.test", "AccC"),                             # no name anywhere
        _account("dee@example.test", "AccD", name="bo stats"),           # claims another buyer's name
        _account("cy@example.test", "who@example.test", name="Cy Two"),  # an address is not an account
        _account("cy@example.test", "  ", name="Cy Two"),
        "junk",
    ]}

    def http(method, url, headers, body):
        assert method == "GET" and body is None and url.endswith("/v1/company-accounts")
        hub["calls"] += 1
        if hub["error"]:
            raise hub["error"]
        return hub["status"], {}, hub["data"]

    monkeypatch.setattr(company_teams.my_buyers, "_transport", lambda: http)
    return hub


def test_accounts_carry_the_statistics_name_and_nothing_about_the_email(accounts_hub):
    assert company_teams.read_accounts() == {"available": True, "accounts": [
        {"buyer": "Bo Stats", "account": "AccA", "country": "Mexico", "mapped": True},
        {"buyer": "Cy Two", "account": "AccB", "country": "", "mapped": False},
    ], "mapped_names": ["bo stats"]}


@pytest.mark.parametrize("status,data", [
    (404, None), (401, None), (503, {"error": "unavailable"}), (200, None), (200, {}), (200, {"accounts": "x"}),
])
def test_old_or_broken_hub_gives_no_accounts(accounts_hub, status, data):
    accounts_hub.update(status=status, data=data)
    assert company_teams.read_accounts() == {"available": False, "accounts": [], "mapped_names": []}


def test_silent_hub_and_missing_session_give_no_accounts(accounts_hub):
    accounts_hub["error"] = TimeoutError("timed out")
    assert company_teams.read_accounts()["available"] is False
    company_teams.forget()
    accounts_hub["key"] = ""
    assert company_teams.read_accounts()["available"] is False
    assert accounts_hub["calls"] == 1


def test_accounts_are_cached_briefly_per_session(accounts_hub):
    company_teams.read_accounts()
    company_teams.read_accounts()
    assert accounts_hub["calls"] == 1
    accounts_hub["clock"] += company_teams.CACHE_S + 1
    company_teams.read_accounts()
    assert accounts_hub["calls"] == 2
    accounts_hub["key"] = "other@example.test.100.signature"
    company_teams.read_accounts()
    assert accounts_hub["calls"] == 3
