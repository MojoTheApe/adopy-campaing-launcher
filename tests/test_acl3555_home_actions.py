"""ACL-3555: Raise budget / Stop / Duplicate of a Home row, server side. Invented data only."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from src.analysis_agent import account_names, campaign_inventory as ci
from src.web import account_contents, best_builds as page, build_records as br, home_actions as ha, my_buyers, staging_budgets, user_accounts
from tests.test_acl3369_operational_auth import scoped  # noqa: F401
from src.web import company_traffic as ct  # noqa: E402
from tests.test_company_traffic import env  # noqa: F401
from tests.test_company_traffic import stats  # noqa: F401

ROW = ("Mexico", "AccA", "set-1")          # Ann's own
THEIRS = ("Kuwait", "AccB", "set-2")       # Bob's


def adset(oid="11", campaign="1", name="set-1", status="ACTIVE", daily=None, lifetime=None):
    return {"id": oid, "campaign_id": campaign, "name": name, "status": status, "effective_status": status,
            "daily_budget": daily, "lifetime_budget": lifetime}


def record(n=1, account="AccB", name="set-2", source=None, campaign="900", body="Body", currency="USD"):
    ads = [{"id": "1", "index": 1, "name": "2175 1 - T", "kind": "image", "file": "2175_1.png", "file_ref": "MX/2175_1.png",
            "file_md5": "aa", "primary_texts": [body] if body else [], "headlines": ["Head"], "descriptions": [],
            "button": "SIGN_UP"}]
    out = {"schema_version": 1, "build_id": f"00000000-0000-5000-8000-{n:012d}", "published_at": "2026-03-02T10:00:00.000Z",
           "account_name": account, "ad_account_id": "act_1", "country": "Kuwait", "asset": "Nvi", "partial": False,
           "campaign": {"id": campaign, "name": name, "budget": {"type": "daily", "amount": 50, "currency": currency}},
           "ad_sets": [{"id": "3", "index": 1, "name": name, "interest_groups": [["Forex"]], "age_min": 30, "age_max": 65,
                        "os": "iOS", "language": "Arabic", "destination": "website", "ads": ads}],
           "form": {"fields": {"asset": "Nvidia", "budget": "50", "budget_type": "daily", "ad_count": "1",
                               "name_override": "Their build", "targeting": "Forex", "age": "30", "os": "iOS",
                               "tracking_link": "https://theirs.example/x", "ad_0_text_mode": "typed",
                               "ad_0_tbody1": body, "ad_0_thead1": "Head", "ad_0_creative_type": "Image",
                               "ad_0_creative_file": "MX/2175_1.png"},
                    "shown": {}, "hint": "Forex", "hints": ["Forex"], "ads": 1},
           "omitted_fields": []}
    if source:
        out.update(source=source, form={}, missing_fields=["custom_audiences"])
    return out


@pytest.fixture
def world(env, monkeypatch, tmp_path):  # noqa: F811
    state = {"env": env, "snaps": {}, "records": [], "hub": [], "by_id": {}}
    br.use_folder_for_tests(tmp_path / "records")
    monkeypatch.setattr(ci, "saved_accounts", lambda: list(state["snaps"]))
    monkeypatch.setattr(ci, "get_snapshot", lambda account: state["snaps"].get(account))
    monkeypatch.setattr("src.meta_campaign_agent.ad_account_map.load_ad_account_map",
                        lambda *_a, **_k: {"AccA": None, "AccMine2": None})
    real = my_buyers._call

    def call(http, method, path, key, body=None):
        if path.startswith("/v1/operational-scope"):
            return real(http, method, path, key, body)
        state["hub"].append(path)
        assert method == "GET"
        if path.startswith("/v1/build-history"):
            return 200, {"me": "Ann", "records": [{"person": p, "build": r} for p, r in state["records"]], "specs": []}
        if path.startswith("/v1/builds?"):
            return 200, {"builds": [{"build_id": k} for k in state["by_id"]]}
        return 200, {"person": "ann@example.test", "build": state["by_id"][path.rsplit("/", 1)[1]]}

    account_contents.forget()                   # ACL-3652: Duplicate reads the history the tabs keep for a minute
    monkeypatch.setattr(my_buyers, "_call", call)
    monkeypatch.setattr(page, "library", lambda: page.Library([("MX/2175_1.png", "2175_1.png")]))
    yield state
    account_contents.forget()
    br.use_folder_for_tests(None)


def snap(state, *adsets, campaigns=(), account="AccA", currency="USD"):
    state["snaps"][account] = SimpleNamespace(account=account, currency=currency, adsets=list(adsets),
                                              campaigns=list(campaigns), ads=[])


# -- raise budget and stop ----------------------------------------------------

def test_an_ad_set_budget_is_changed_on_the_ad_set(world):
    snap(world, adset(daily=4000), campaigns=[{"id": "1"}])
    status, data = ha.target(*ROW)
    assert status == 200 and data["ok"], data
    assert data["account"] == "AccA" and data["currency"] == "USD"
    assert data["stop"] == {"level": "adset", "id": "11", "name": "set-1", "running": True}
    assert data["budget"] == {"level": "adset", "id": "11", "name": "set-1", "kind": "daily", "amount": 40.0, "shared": False}
    assert world["hub"] == []


def test_a_campaign_budget_is_changed_on_the_campaign(world):
    snap(world, adset(), adset("12", name="other"), campaigns=[{"id": "1", "daily_budget": 9000}])
    data = ha.target(*ROW)[1]
    assert data["budget"] == {"level": "campaign", "id": "1", "name": "", "kind": "daily", "amount": 90.0, "shared": True}
    assert data["stop"]["id"] == "11"


@pytest.mark.parametrize("case", ["no_list", "no_name", "two_sets", "two_accounts"])
def test_without_one_clear_match_there_is_no_target(world, case):
    if case == "no_name":
        snap(world, adset(name="something else"))
    elif case == "two_sets":
        snap(world, adset(), adset("12", campaign="2", status="PAUSED"))
    elif case == "two_accounts":
        snap(world, adset(), account="acca")
        snap(world, adset("12"), account="ACCA")
    status, data = ha.target(*ROW)
    assert status == 200 and data["ok"] is False and data["reason"]
    assert "stop" not in data and "budget" not in data
    assert ("Several" in data["reason"]) == case.startswith("two")


def test_somebody_elses_row_is_403_whatever_the_role(world):
    for role in ("buyer", "team_lead", "admin"):
        world["env"]["role"] = role
        snap(world, adset(name="set-2"), account="AccB")
        status, data = ha.target(*THEIRS)
        assert status == 403 and data == {"error": ha.NOT_YOURS}


def test_the_row_must_exist_and_the_person_be_signed_in(world):
    assert ha.target("Mexico", "AccA", "nope")[0] == 404
    world["env"]["email"] = ""
    assert ha.target(*ROW)[0] == 401
    assert ha.duplicate(*ROW, "AccA")[0] == 401


def test_web_buyer_cannot_preview_a_command_on_another_persons_account(scoped, monkeypatch):  # noqa: F811
    from src.web import app

    monkeypatch.setenv("ACL_STAGING_BUDGETS", "1")
    monkeypatch.setenv("ACL_BIND_HOST", "127.0.0.1")
    monkeypatch.setattr(staging_budgets.api, "api_enabled", lambda: True)
    monkeypatch.setattr(staging_budgets.api, "open_session", lambda *a: pytest.fail("unexpected Graph operation"))
    row = scoped["accounts"][0]
    row["user_email"] = "someone@example.test"
    for body in ({"command": "set_budget", "value": "50"}, {"command": "set_status", "value": "PAUSED"}):
        body.update(account=row["account_name"], targets=[{"level": "adset", "id": "123456"}])

        async def read(sent=body):
            return sent

        response = asyncio.run(app.campaign_commands_preview(SimpleNamespace(json=read)))
        assert response.status_code == 403, response.body


def test_home_marks_a_paused_launch_and_shows_the_budget_of_its_own_campaign(world):
    from src.web import company_traffic as ct

    def mine():
        rows = [{"mine": True, "matched": True, "account": "AccA", "adset": "set-1", "currency": "USD"}]
        ct.add_own_budgets(rows)
        return rows[0]["budget_day"], rows[0]["stopped"]

    snap(world, adset(), campaigns=[{"id": "1", "daily_budget": 9000}])
    assert mine() == (90.0, False)
    snap(world, adset(status="PAUSED", daily=4000))
    assert mine() == (None, True)


# -- duplicate ----------------------------------------------------------------

def test_a_saved_build_of_another_buyer_fills_the_card_without_their_link(world):
    world["records"] = [("Bob", record())]
    status, data = ha.duplicate(*THEIRS, "AccA")
    assert status == 200, data
    fields = data["form"]["fields"]
    assert data["source"] == ha.FROM_ACM and data["currency"] == "USD"
    assert fields["targeting"] == "Forex" and fields["budget"] == "50" and fields["ad_0_tbody1"] == "Body"
    assert not fields.get("tracking_link") and "theirs.example" not in json.dumps(data)
    assert data["check"] == []


def test_a_collected_composition_is_named_and_lists_what_is_missing(world):
    world["records"] = [("Bob", record(source="meta", body=""))]
    data = ha.duplicate(*THEIRS, "AccA")[1]
    assert data["source"] == ha.FROM_META
    assert {"custom_audiences", "ad_0_tbody1"} <= set(data["missing"])
    assert data["form"]["fields"]["targeting"] == "Forex"


def test_an_acm_record_wins_over_the_collected_one(world):
    world["records"] = [("Bob", record(1)), ("Bob", record(2, source="meta", body="Meta body"))]
    assert ha.duplicate(*THEIRS, "AccA")[1]["source"] == ha.FROM_ACM


def test_several_campaigns_of_the_name_copy_no_composition(world):
    world["records"] = [("Bob", record(1, campaign="900")), ("Bob", record(2, campaign="901"))]
    data = ha.duplicate(*THEIRS, "AccA")[1]
    assert data["source"] == ha.SEVERAL
    assert not data["form"]["fields"].get("ad_0_tbody1")


def test_with_statistics_only_the_card_has_the_name_and_asks_for_the_rest(world):
    data = ha.duplicate(*THEIRS, "AccA")[1]
    fields = data["form"]["fields"]
    assert data["source"] == ha.MORE_AFTER_THEIRS
    assert fields["name_override"] == "set-2" and fields["budget"] == "" and data["currency"] == ""
    assert {"budget", "targeting", "ad_0_creative_file", "ad_0_tbody1", "ad_0_thead1"} <= set(data["missing"])
    assert ha.duplicate(*ROW, "AccA")[1]["source"] == ha.MORE_AFTER_MINE


def test_values_read_from_the_ad_set_name_are_marked_to_check(world, monkeypatch):
    launch = ha._from_name("AccB", "KW_Offer_iOS_Image_Forex_35")
    form, _missing = page.form_of(launch, "Nvidia", None)
    assert form["fields"]["age"] == "35" and form["fields"]["os"] == "iOS" and form["fields"]["targeting"]


def test_the_own_campaign_is_asked_for_by_id_when_the_history_has_none(world):
    snap(world, adset(campaign="900"))
    own = record(account="AccA", name="set-1")
    world["by_id"] = {own["build_id"]: own}
    data = ha.duplicate(*ROW, "AccA")[1]
    assert data["source"] == ha.FROM_ACM
    assert "/v1/builds?campaign_id=900" in world["hub"]


def test_a_silent_hub_still_opens_the_card(world, monkeypatch):
    def broken(*_a, **_k):
        raise OSError("down")

    monkeypatch.setattr(ha, "_saved_launches", broken)
    assert ha.duplicate(*THEIRS, "AccA")[1]["source"] == ha.NOT_LOADED


@pytest.mark.parametrize("to", ["AccB", "Unknown account", ""])
def test_the_copy_goes_only_to_an_own_account(world, to):
    status, data = ha.duplicate(*THEIRS, to)
    assert status == 403 and data == {"error": ha.NOT_YOUR_ACCOUNT}
    assert world["hub"] == []


def test_web_copy_refuses_an_account_of_another_person(scoped, monkeypatch):  # noqa: F811
    row = scoped["accounts"][0]
    row["user_email"] = "someone@example.test"
    with pytest.raises(Exception) as refused:
        ha._require_own_account(row["account_name"])
    assert getattr(refused.value, "status", 0) == 403


def test_routes_answer_without_private_values(world):
    from src.web.app import app

    client = TestClient(app, base_url="http://127.0.0.1")
    world["records"] = [("Bob", record())]
    got = client.get("/api/company-traffic/duplicate", params={"country": "Kuwait", "account": "AccB", "adset": "set-2", "to": "AccA"})
    assert got.status_code == 200 and "no-store" in got.headers["cache-control"]
    assert "@" not in got.text and "a" * 64 not in got.text
    assert client.get("/api/company-traffic/target", params=dict(zip(("country", "account", "adset"), THEIRS))).status_code == 403


# -- creative files (owner, 28.12) --------------------------------------------

def _duplicated(world, monkeypatch, library, md5="", name="2175_1.png", kind="image", root=None):
    rec = record(source="meta")
    ad = rec["ad_sets"][0]["ads"][0]
    ad.update(file=name, file_md5=md5, kind=kind)
    ad.pop("file_ref")
    world["records"] = [("Bob", rec)]
    monkeypatch.setattr(page, "library", lambda: page.Library(library, root))
    data = ha.duplicate(*THEIRS, "AccA")[1]
    return data["form"]["fields"].get("ad_0_creative_file"), data["names"], data["missing"]


def test_the_only_file_of_the_same_full_name_is_chosen(world, monkeypatch):
    value, names, missing = _duplicated(world, monkeypatch, [("MX/2175_1.png", "2175_1.png"), ("MX/2175_2.png", "2175_2.png")])
    assert value == "MX/2175_1.png" and names == {} and "ad_0_creative_file" not in missing


@pytest.mark.parametrize("library", [[("MX/other.png", "other.png")], [("MX/2175_1.png", "2175_1.png"), ("CL/2175_1.png", "2175_1.png")], []])
def test_no_file_or_several_of_the_name_leave_it_to_the_person(world, monkeypatch, library):
    value, names, missing = _duplicated(world, monkeypatch, library)
    assert not value and names == {"ad_0_creative_file": "2175_1.png"} and "ad_0_creative_file" in missing


@pytest.mark.parametrize("kind", ["image", "video"])
def test_another_content_is_not_the_original_and_its_name_is_shown(world, monkeypatch, tmp_path, kind):
    root = tmp_path / "lib"
    root.mkdir()
    (root / "a.png").write_bytes(b"other content")
    value, names, missing = _duplicated(world, monkeypatch, [("a.png", "a.png")], md5="f" * 32, name="a.png", kind=kind, root=root)
    assert not value and names == {"ad_0_creative_file": "a.png"} and "ad_0_creative_file" in missing


def test_the_content_picks_one_of_two_files_of_the_name(world, monkeypatch, tmp_path):
    import hashlib

    root = tmp_path / "lib"
    for folder, body in (("A", b"one"), ("B", b"two")):
        (root / folder).mkdir(parents=True)
        (root / folder / "a.png").write_bytes(body)
    value, names, _missing = _duplicated(world, monkeypatch, [("A/a.png", "a.png"), ("B/a.png", "a.png")],
                                         md5=hashlib.md5(b"two").hexdigest(), name="a.png", root=root)
    assert value == "B/a.png" and names == {}


def test_statistics_alone_show_the_number_of_the_original_creative(world):
    data = ha.duplicate(*THEIRS, "AccA")[1]
    assert data["names"] == {"ad_0_creative_file": "1_a"} and not data["form"]["fields"].get("ad_0_creative_file")


@pytest.mark.parametrize("holder", ["AccB", "", "Elsewhere"])
def test_of_two_ad_accounts_claiming_a_campaign_only_the_one_with_its_statistics_counts(world, holder):
    """ACL-3559: the rule of Best builds. No statistics for the id, or those of a third account: no composition."""
    ours = record(1, source="meta")
    theirs = record(2, account="Elsewhere", source="meta")
    theirs["ad_account_id"] = "act_2"
    world["records"] = [("Bob", ours), ("Eve", theirs)]
    df = world["env"]["df"].copy()
    if holder:
        seed = df[df["Adset Name"] == "set-2"].iloc[:1].assign(**{"Account Alias": holder})
        df = df.assign(**{"Campaign ID": ""})
        df = pd.concat([df, seed.assign(**{"Campaign ID": "900", "Adset Name": "of-900"})], ignore_index=True)
    world["env"]["df"] = df
    source = ha.duplicate(*THEIRS, "AccA")[1]["source"]
    assert source == (ha.FROM_META if holder == "AccB" else ha.MORE_AFTER_THEIRS)


# -- review of PR 2566 --------------------------------------------------------

def _two_of_one_key(monkeypatch):
    monkeypatch.setattr("src.meta_campaign_agent.ad_account_map.load_ad_account_map",
                        lambda *_a, **_k: {"AccA KW": None, "AccA MX": None})


def test_an_unread_account_of_the_same_statistics_name_stops_the_change(world, monkeypatch):
    _two_of_one_key(monkeypatch)
    snap(world, adset(daily=4000), account="AccA KW")
    data = ha.target(*ROW)[1]
    assert data["ok"] is False and "AccA MX" in data["reason"], data
    rows = [{"mine": True, "matched": True, "account": "AccA", "account_key": "acca", "adset": "set-1", "currency": "USD"}]
    ct.add_own_budgets(rows)
    assert rows[0]["budget_day"] is None


def test_of_two_read_accounts_the_one_that_has_the_ad_set_is_the_target(world, monkeypatch):
    _two_of_one_key(monkeypatch)
    snap(world, adset(daily=4000), account="AccA KW")
    snap(world, adset(name="other"), account="AccA MX")
    assert ha.target(*ROW)[1]["account"] == "AccA KW"
    snap(world, adset("12"), account="AccA MX")
    data = ha.target(*ROW)[1]
    assert data["ok"] is False and "Several" in data["reason"]


def test_an_ad_set_switched_off_with_an_issue_is_stopped(world):
    snap(world, {**adset(), "status": "PAUSED", "effective_status": "WITH_ISSUES"})
    rows = [{"mine": True, "matched": True, "account": "AccA", "account_key": "acca", "adset": "set-1", "currency": "USD"}]
    ct.add_own_budgets(rows)
    assert rows[0]["stopped"] and not ha.target(*ROW)[1]["stop"]["running"]


@pytest.mark.parametrize("case", ["saved_list", "by_id", "statistics_ids", "older_statistics"])
def test_no_composition_is_guessed_when_another_campaign_is_possible(world, case):
    where, account = THEIRS, "AccB"
    if case in ("saved_list", "by_id"):
        where, account = ROW, "AccA"
        snap(world, adset(campaign="900"), adset("12", campaign="901"))
    one = {**record(account=account, name=where[2]), "country": where[0]}
    if case == "by_id":
        world["by_id"] = {one["build_id"]: one}
    else:
        world["records"] = [("Bob", one)]
    df = world["env"]["df"]
    if case == "statistics_ids":
        seed = df[df["Adset Name"] == "set-2"].iloc[:1]
        world["env"]["df"] = pd.concat([df.assign(**{"Campaign ID": ""}), seed.assign(**{"Campaign ID": "900"}),
                                        seed.assign(**{"Campaign ID": "901"})], ignore_index=True)
    if case == "older_statistics":
        one["published_at"] = "2026-03-20T10:00:00.000Z"
    data = ha.duplicate(*where, "AccA")[1]
    assert data["source"] == ha.SEVERAL, data["source"]
    assert not data["form"]["fields"].get("ad_0_tbody1")


def test_a_hub_that_does_not_answer_is_not_nothing_saved(world, monkeypatch):
    real = my_buyers._call
    monkeypatch.setattr(my_buyers, "_call", lambda h, m, p, k, body=None:
                        real(h, m, p, k, body) if "operational-scope" in p else (503, {}))
    status, data = ha.duplicate(*THEIRS, "AccA")
    assert status == 200 and data["failed"] and data["source"] == ha.NOT_LOADED
    assert data["form"]["fields"]["name_override"] == "set-2"


def test_a_confirmed_lifetime_budget_reaches_the_saved_list():
    assert ci._CONFIRMED_FIELDS["lifetime_budget"] == "lifetime_budget"


# -- second review of PR 2566 -------------------------------------------------

def _web(scoped, monkeypatch, *names):  # noqa: F811
    """The real scope and allowed_labels of Web: own assignments, and one of a buyer the person leads."""
    from src.web import operational_auth as auth, web_child

    monkeypatch.setattr(web_child, "is_web_child", lambda: True)
    base = scoped["accounts"][0]
    scoped["accounts"] = [{**base, "account_name": n, "canonical_id": str(101 + i), "ad_account_id": f"act_{101 + i}"}
                          for i, n in enumerate(names)]
    scoped["accounts"].append({**base, "account_name": "AccA MX", "user_email": "buyer@example.test",
                               "canonical_id": "999", "ad_account_id": "act_999"})
    calls, real = [], auth.scope
    monkeypatch.setattr(auth, "scope", lambda: calls.append(1) or real())
    return calls


def _own_rows(n, account="AccA"):
    return [{"mine": True, "matched": True, "account": account, "account_key": account_names.account_key(account),
             "adset": f"set-{i}", "currency": "USD"} for i in range(n)]


def test_the_budget_column_asks_the_hub_once_for_all_rows(world, scoped, monkeypatch):  # noqa: F811
    calls = _web(scoped, monkeypatch, "AccA")
    snap(world, adset(daily=4000))
    rows = _own_rows(50)
    ct.add_own_budgets(rows)
    assert len(calls) <= 1, len(calls)
    assert rows[1]["budget_day"] == 40


@pytest.mark.parametrize("own, listed, statistics", [
    ("FacebookMKTOBFLJ33", "FacebookMKTOBFLJ33", "KLD_BFL_J33"),      # the other prefix name in the statistics
    ("KLD_BFL_J33", "FacebookMKTOBFLJ33", "KLD_BFL_J33"),             # saved under the other name of the assignment
])
def test_on_web_two_names_of_one_account_are_one(world, scoped, monkeypatch, own, listed, statistics):  # noqa: F811
    _web(scoped, monkeypatch, own)
    snap(world, adset(daily=4000), account=listed)
    labels, missing, found = ct.saved_for(statistics, "set-1", [listed])
    assert missing == [] and labels == [listed] and len(found) == 1, (labels, missing)


def test_no_internal_key_is_ever_shown(world, scoped, monkeypatch):  # noqa: F811
    _web(scoped, monkeypatch, "FacebookMKTOBFLJ33", "AccA KW")
    labels, missing, _found = ct.saved_for("KLD_BFL_J33", "set-1", [])
    assert labels == ["FacebookMKTOBFLJ33"] and missing == labels
    assert not any(n.startswith("rule") for n in ct.saved_for("AccA", "set-1", [])[0])


@pytest.mark.parametrize("raw", ["set  1", "set\t1", "set\n1", "set\u00a01", "set 1 Draft", "n" * 200, "a  " + "b" * 200])
def test_the_fresh_name_is_the_saved_name_after_the_same_cleaning(raw):
    from src.fb_api import commands

    saved = ci.parse_inventory([{"id": "11111", "name": raw}], "adset")[0][0]["name"]

    class Client:
        def get(self, *_a):
            return {"id": "11111", "account_id": "1", "name": raw}

    live = commands.read_object(Client(), "act_1", "adset", "11111")["name"]
    assert live == saved[:160].rstrip()


def test_two_ad_sets_equal_in_the_compared_part_are_refused(world):
    long = "n" * 160
    snap(world, adset(name=long + "one"), adset("12", name=long + "two"))
    _labels, _missing, found = ct.saved_for("AccA", long + "one", ["AccA"])
    assert len(found) == 2


@pytest.mark.parametrize("ref", ["shared:abc/one.mp4", "gdrive:f1.0123456789abcdef/one.mp4"])
def test_a_file_of_another_folder_wins_over_the_same_name_in_the_main_one(ref):
    from src.web import best_builds, home_actions as page

    class Files(best_builds.Library):
        here = True

        def find(self, value, file, label, md5=""):
            return (value, "one.mp4") if self.here and value == ref else None

    files = Files([("MX/one.mp4", "one.mp4")])
    assert page._match(files, ref, "one.mp4", "") == ref
    files.here = False
    assert page._match(files, ref, "one.mp4", "") == "MX/one.mp4", "gone: the only file of this name (owner rule)"
