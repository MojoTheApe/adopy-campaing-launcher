"""ACL-3635: a team lead manages accounts of the team from the feed, server side.

The Hub scope, Meta and the gateway are stand-ins, names and numbers are invented; no profile is opened."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from src.analysis_agent import account_spend, campaign_inventory as ci
from src.web import account_contents as ac, company_teams, home_actions as ha, publish_jobs, staging_budgets as budgets, team_accounts, warm_api
from src.fb_ads_rpa import browser as rpa_browser
from src.web import buyer_holds, operational_auth as auth
from src.web import app as web
from tests import test_acl1800_campaign_commands as fb
from tests.profile_lease_fakes import fake_profile
from tests.test_acl3369_operational_auth import EMAIL as LEAD, client_call, scoped  # noqa: F401
from tests.test_acl3555_home_actions import adset, record, world  # noqa: F401
from tests.test_acl3634_team_accounts import (BUYER, BUYER_ROW, LEAD as GATE_LEAD, _Via, _routes, _run, call, cfg,  # noqa: F401
                                              client, hub, seed, snapshot, by_ref)
from tests.test_company_traffic import env, stats  # noqa: F401

MEMBER = "member@example.test"
ACC = "TeamAccount"
REF = "2" * 64
TEAM_PROFILE = fake_profile(ACC)
OWN_PROFILE = fake_profile("own account of the lead")
REAL_STOP = rpa_browser.stop_profile_on_request


def member_row(**more):
    return {"account_name": ACC, "user_email": MEMBER, "canonical_id": fb.ACT_DIGITS, "ad_account_id": fb.ACT_DIGITS,
            "profile_id": TEAM_PROFILE, "folder_id": "folder-test", "multilogin_instance": "B", "assignment_ref": REF,
            "ready": True, **more}


def map_file() -> Path:
    from config import paths

    return Path(paths.get_ad_account_map_path())


@pytest.fixture
def lead(scoped):  # noqa: F811
    scoped["actor"]["role"] = "team_lead"
    scoped["accounts"].append(member_row())
    return scoped


# -- the right and the profile of a team account ------------------------------

def test_a_team_account_needs_no_synchronising_and_leaves_the_map_alone(lead):
    before = map_file().read_bytes()
    grant = auth.account(ACC)
    assert (grant.owner, grant.actor, grant.role) == (MEMBER, LEAD, "team_lead")
    assert account_spend._entry_for(ACC) is None                      # nothing outside the authorised work
    seen = auth.run(grant, lambda: account_spend._entry_for(ACC), label=ACC)
    assert (seen.ad_account_id, seen.profile_id, seen.folder_id, seen.multilogin_instance) == (
        f"act_{fb.ACT_DIGITS}", TEAM_PROFILE, "folder-test", "B")
    auth.run(grant, lambda: auth.verify_entry(account_spend._entry_for(ACC), ACC), label=ACC)
    assert auth.run(grant, lambda: account_spend._entry_for("SomeOther"), label=ACC) is None
    assert map_file().read_bytes() == before


@pytest.mark.parametrize("role", ["admin", "buyer"])
def test_only_a_lead_works_without_an_own_map_row(lead, role):
    lead["actor"]["role"] = role
    with pytest.raises(auth.Denied, match="Synchronize accounts first"):
        auth.account(ACC)


def test_an_own_account_still_needs_its_map_row(lead):
    lead["accounts"][1]["user_email"] = LEAD
    with pytest.raises(auth.Denied, match="Synchronize accounts first"):
        auth.account(ACC)


@pytest.mark.parametrize("row", [f"{ACC},act_{fb.ACT_DIGITS},{fake_profile('older')},folder-test,B",      # another profile
                                 f"Else,act_{fb.ACT_DIGITS},{fake_profile('else')},folder-test,B"])       # its number at another name
def test_a_map_that_contradicts_the_hub_is_refused(lead, row):
    with map_file().open("a", encoding="utf-8") as f:
        f.write(row + "\n")
    with pytest.raises(auth.Denied):
        auth.account(ACC)


# -- commands -----------------------------------------------------------------

@pytest.fixture
def meta(lead, monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_BIND_HOST", "127.0.0.1")
    monkeypatch.setattr(budgets.api, "api_enabled", lambda: True)
    monkeypatch.setattr(budgets, "_bindings", {})
    monkeypatch.setattr(budgets.commands, "_spawn_thread", lambda fn: fn())
    w = fb.World(tmp_path)
    real = w.open_session

    def open_session(account, writing):
        auth.verify_entry(account_spend._entry_for(account), account)     # as the real session does before the profile
        return real(account, writing)
    monkeypatch.setattr(budgets.api, "open_session", open_session)
    monkeypatch.setattr(budgets.commands, "get_store", lambda: w.store)
    return w


STOP = {"account": ACC, "command": "set_status", "value": "PAUSED", "targets": [fb.t("campaign", fb.CAMP_CBO)]}
RAISE = {"account": ACC, "command": "set_budget", "value": "70", "targets": [fb.t("campaign", fb.CAMP_CBO)]}


def execute(op):
    return budgets.dispatch("execute", {"revision_id": op["revision_id"], "idempotency_key": "key-0000001"})


@pytest.mark.parametrize("body, wrote", [(STOP, {"status": "PAUSED"}), (RAISE, {"daily_budget": "7000"})])
def test_a_lead_switches_and_raises_and_no_list_of_accounts_changes(meta, body, wrote):
    before = map_file().read_bytes()
    op, code = budgets.dispatch("preview", body)
    assert code == 200 and not meta.meta.posts, op
    execute(op)
    final, _ = budgets.dispatch("status", op)
    assert final["state"] == "Succeeded", final
    assert [(p, {k: str(v) for k, v in params.items()}) for p, params in meta.meta.posts] == [(f"/{fb.CAMP_CBO}", wrote)]
    assert map_file().read_bytes() == before
    assert not list(map_file().parent.rglob("campaign_inventory.json"))      # no list of the account is kept here


@pytest.mark.parametrize("who", ["lead of another team", "buyer", "signed out"])
def test_others_are_refused_and_nothing_is_changed(meta, lead, monkeypatch, who):
    if who == "signed out":
        monkeypatch.setattr(auth.user_accounts, "load_key", lambda: "")
    else:
        lead["accounts"].pop()                       # the Hub scope of these people does not have the row
        lead["actor"]["role"] = "buyer" if who == "buyer" else "team_lead"
    for body in (STOP, RAISE):
        got, code = budgets.dispatch("preview", body)
        assert code == 403, got
    assert not meta.sessions and not meta.meta.posts


@pytest.mark.parametrize("change", ["taken away", "role", "other profile"])
@pytest.mark.parametrize("body", [STOP, RAISE])
def test_a_right_lost_after_the_preview_is_refused_at_the_next_command(meta, lead, change, body):
    op, code = budgets.dispatch("preview", body)
    assert code == 200
    if change == "taken away":
        lead["accounts"].pop()
    elif change == "role":
        lead["actor"]["role"] = "buyer"
    else:
        lead["accounts"][1]["profile_id"] = fake_profile("moved")
    assert execute(op)[1] in (403, 409)
    assert not meta.meta.posts


# -- open and its state -------------------------------------------------------

def test_open_takes_the_profile_of_the_assignment_and_the_state_is_shown(lead, monkeypatch):
    opened, states = [], []

    class Registry:
        def open_many(self, items, *, job_id, on_result):
            for label, entry in items:
                auth.verify_entry(entry, label)
                opened.append((label, entry.profile_id))
                on_result(label, {"ok": True})

        def states(self, pairs):
            states.extend(pairs)
            return {label: {"state": "warm"} for label, _pid in pairs}

    monkeypatch.setattr(warm_api, "_registry", Registry)
    monkeypatch.setattr(warm_api, "note_tab_lock", lambda label: False)
    monkeypatch.setattr(warm_api, "availability", lambda: {"available": True, "actions": True})
    before = map_file().read_bytes()
    warm_api._JOBS["j"] = {"job_id": "j", "state": "running", "results": {ACC: {}}, "started": 0}
    warm_api._run_open("j", [ACC])
    got = warm_api._JOBS.pop("j")["results"][ACC]
    assert opened == [(ACC, TEAM_PROFILE)] and got["ok"]
    assert (got["status_read"], got["status_reason"]) == ("skipped", "team")
    assert client_call("GET", f"/warm/state?account={ACC}&account=Unknown").json()["accounts"] == {ACC: {"state": "warm"}}
    assert states == [(ACC, TEAM_PROFILE)] and map_file().read_bytes() == before
    lead["accounts"].pop()
    warm_api._JOBS["j"] = {"job_id": "j", "state": "running", "results": {ACC: {}}, "started": 0}
    warm_api._run_open("j", [ACC])
    assert warm_api._JOBS.pop("j")["results"][ACC]["code"] == "denied" and len(opened) == 1


def test_close_takes_the_profile_of_the_assignment_and_only_while_the_right_is_there(lead, monkeypatch):
    closed = []

    class Registry:
        def close_one(self, label, entry):
            auth.verify_entry(entry, label)
            closed.append((label, entry.profile_id))
            return {"ok": True, "code": "closed"}

    monkeypatch.setattr(warm_api, "_registry", Registry)
    monkeypatch.setattr(warm_api, "_guard", lambda: None)
    assert warm_api.close_profiles([ACC], True)[0]["results"][ACC]["ok"] and closed == [(ACC, TEAM_PROFILE)]
    lead["actor"]["role"] = "admin"
    assert warm_api.close_profiles([ACC], True)[0]["results"][ACC]["code"] == "denied"
    lead["actor"]["role"] = "team_lead"
    lead["accounts"].pop()
    assert warm_api.close_profiles([ACC], True)[0]["results"][ACC]["code"] == "denied" and len(closed) == 1


# -- open on my laptop --------------------------------------------------------

@pytest.fixture
def laptop(lead, monkeypatch):
    """The real take and return; only Multilogin, the slot coordinator and the pause record are stand-ins."""
    stopped = []
    coordinator = SimpleNamespace(profile_status=lambda pid: {"running": 0, "waiting": 0}, drop_profile=lambda pid, reason: True)

    def stop(entry, label):
        auth.verify_entry(entry, label)
        stopped.append((label, entry.profile_id))
        return "closed"
    monkeypatch.setattr(publish_jobs, "_coordinator", lambda: coordinator)
    monkeypatch.setattr(publish_jobs, "_profile_gone_on_server", lambda entry: True)
    monkeypatch.setattr("src.fb_ads_rpa.mlx_profiles.open_profiles_detailed", lambda: [])
    monkeypatch.setattr("src.fb_ads_rpa.browser.stop_profile_on_request", stop)
    monkeypatch.setattr("src.fb_api.stop_log.record_stop", lambda key: None)
    monkeypatch.delenv("ACL_MULTI_NODE", raising=False)
    monkeypatch.delenv("ACL_PROFILE_COORDINATION", raising=False)
    return stopped


def hold_state(role="team_lead"):
    got = client_call("GET", f"/api/buyer-holds?accounts={ACC}", headers={"x-acl-web-role": role})
    return got.json()["accounts"][ACC]


def test_a_lead_takes_a_team_profile_to_the_laptop_and_gives_it_back(lead, laptop):
    before = map_file().read_bytes()
    assert (hold_state()["known"], hold_state()["held"]) == (True, False)
    assert hold_state("admin")["known"] is False
    got = client_call("POST", "/api/buyer-holds/take", json={"account": ACC})
    assert got.status_code == 200 and got.json()["profile"]["profile_id"] == TEAM_PROFILE, got.text
    assert laptop == [(ACC, TEAM_PROFILE)] and hold_state()["mine"] is True
    lead["accounts"].pop()                                  # out of the team: what was taken can still be given back
    got = client_call("POST", "/api/buyer-holds/return", json={"account": ACC})
    assert got.status_code == 200 and got.json()["held"] is False, got.text
    lead["accounts"].append(member_row())
    assert hold_state()["held"] is False and map_file().read_bytes() == before


@pytest.fixture
def real_stop(lead, laptop, monkeypatch):
    """The real stop; only the last call to Multilogin is caught. `own_sibling` gives the lead an own account."""
    from config import paths
    from src.fb_ads_rpa import browser

    sent = []
    monkeypatch.setattr("src.fb_ads_rpa.rpa_publisher.get_ad_account_map_path", paths.get_ad_account_map_path)
    monkeypatch.setattr(browser, "stop_profile_on_request", REAL_STOP)
    monkeypatch.setattr(browser.MultiloginAttachOnlyProvider, "_stop_profile",
                        lambda self, entry, label, pid, udd, allow_kill=True: sent.append(pid))
    monkeypatch.setattr(browser, "_find_mlx_profile_dir", lambda pid: None)
    monkeypatch.setattr("src.fb_api.launch.wait_start_settled", lambda pid: True)
    monkeypatch.setattr("src.fb_api.launch.record_profile_stop", lambda **kw: None)
    monkeypatch.setattr("src.fb_api.profile.wait_gone", lambda pid: True)
    return sent


def own_sibling(lead, own, team):
    lead["accounts"][1]["account_name"] = team
    lead["accounts"].append(member_row(account_name=own, user_email=LEAD, canonical_id="777", ad_account_id="777",
                                       profile_id=OWN_PROFILE, multilogin_instance="A", assignment_ref="9" * 64))
    with map_file().open("a") as f:
        f.write(f"{own},act_777,{OWN_PROFILE},folder-test,A\n")


SIBLINGS = pytest.mark.parametrize("own, team", [("Doc12", "Doc120"), ("Elf19", "Elf191 PE"), ("Elf191", "Elf191 PE"),
                                                 ("KLD B9", "KLD B90"), ("Elf191 SA", "Elf191 PE"), ("Zed5", "Elf191 PE")])


def post(path, account, **more):
    got = client_call("POST", f"/api/buyer-holds/{path}", json={"account": account, **more})
    return got.status_code, got.json()


@SIBLINGS
def test_take_and_return_never_touch_the_leads_own_account_of_a_similar_name(lead, real_stop, own, team):
    own_sibling(lead, own, team)
    code, got = post("take", team)
    assert code == 200 and got["profile"]["profile_id"] == TEAM_PROFILE and real_stop == [TEAM_PROFILE], got
    states = client_call("GET", "/api/buyer-holds", params={"accounts": f"{own},{team}"},
                         headers={"x-acl-web-role": "team_lead"}).json()["accounts"]
    assert (states[own]["held"], states[team]["held"]) == (False, True)
    assert post("return", team) == (200, {"ok": True, "held": False})
    # the other way round: the own one is on the laptop, the team line neither shows nor returns it
    assert post("take", own)[0] == 200 and real_stop == [TEAM_PROFILE, OWN_PROFILE]
    assert hold_of(team)["held"] is False
    post("return", team, team=True)
    lead["accounts"].pop(1)                                 # out of the team while the page still shows the line
    for action in ("take", "return"):
        assert post(action, team, team=True)[0] in (403, 409)
    assert [h.account for h in buyer_holds.active()] == [own] and real_stop == [TEAM_PROFILE, OWN_PROFILE]
    assert post("return", own) == (200, {"ok": True, "held": False})
    assert post("take", team, team=True)[0] in (403, 409) and real_stop == [TEAM_PROFILE, OWN_PROFILE]


@pytest.mark.parametrize("role", ["buyer", "team_lead", "admin"])
@pytest.mark.parametrize("mapped, label", [("Elf191", "Elf191 CO"), ("Elf191 SA", "Elf191"), ("Doc12", "Doc12 MX"), ("KLD B90", "KLD B90 CO"),
                                           ("KLD_BFL_B95", "FacebookMKTOBFLB95 SA"), ("FacebookMKTOBFLB95", "KLD_BFL_B95")])
def test_an_own_profile_is_returned_under_any_spelling_of_its_name(lead, real_stop, role, mapped, label):
    """The Builder takes it by the label of the report, Home returns it by the name of the map, and the other way round."""
    own_sibling(lead, mapped, "Zed5")
    lead["actor"]["role"] = role
    for taken, returned in ((label, mapped), (mapped, label)):
        assert post("take", taken)[0] == 200 and len(buyer_holds.active()) == 1
        assert post("return", returned) == (200, {"ok": True, "held": False}) and buyer_holds.active() == []


def hold_of(account):
    return client_call("GET", "/api/buyer-holds", params={"accounts": account},
                       headers={"x-acl-web-role": "team_lead"}).json()["accounts"][account]


@SIBLINGS
def test_close_and_state_never_mean_the_leads_own_account_of_a_similar_name(lead, real_stop, monkeypatch, own, team):
    import threading
    from src.fb_api import warm

    own_sibling(lead, own, team)
    reg = warm.registry().__class__.__new__(warm.registry().__class__)
    reg._close_window = warm_api._close_via_mlx
    reg._scan = lambda pids: {pid: ("port", 1) for pid in pids}
    reg.session = lambda pid: SimpleNamespace(dashboard_started=True, port=1, lock=threading.Lock())
    reg._forget = lambda pid, **kw: None
    asked = []
    reg.states = lambda pairs: asked.extend(pairs) or {}
    monkeypatch.setattr(warm_api, "_registry", lambda: reg)
    monkeypatch.setattr(warm_api, "_guard", lambda: None)
    monkeypatch.setattr(warm_api, "availability", lambda: {"available": True, "actions": True})
    assert warm_api.close_profiles([team], True)[0]["results"][team]["ok"] and real_stop == [TEAM_PROFILE]
    client_call("GET", f"/warm/state?account={team}")
    assert asked == [(team, TEAM_PROFILE)]


@SIBLINGS
def test_a_publish_for_a_team_account_does_not_fall_on_an_own_one_of_a_similar_name(lead, real_stop, own, team):
    from src.fb_ads_rpa import rpa_publisher
    from src.fb_ads_rpa.profile_lease import ProfileLeaseError

    own_sibling(lead, own, team)
    grant = auth.account(team)

    def work():
        with pytest.raises(ProfileLeaseError):
            rpa_publisher.profile_key_for(team)
        assert rpa_publisher.RpaPublisher._resolve_entry(None, team) is None
        with pytest.raises(RuntimeError):
            rpa_publisher.close_account_profile(team)
        assert rpa_publisher.profile_key_for(own) == OWN_PROFILE       # the lead's own row still answers for itself
    auth.run(grant, work, label=team)
    with pytest.raises(auth.Denied, match="Synchronize"):
        publish_jobs._start_job(team, "Peru", [], via_multilogin=True, activate=False, dry_run=True, hand_off=True)
    assert real_stop == []


NAMED, NAMELESS = [{"profile_id": TEAM_PROFILE, "name": "Running"}], [{"profile_id": TEAM_PROFILE, "name": ""}]


@pytest.mark.parametrize("warm, mine, listed, stopped, here, asked", [
    (1, 0, [], True, False, True), (2, 1, [], True, False, True), (1, 1, NAMED, False, False, False),      # by the queue
    (0, 0, NAMED, True, False, True), (0, 0, NAMELESS, True, False, True), (0, 0, None, True, False, True),
    (0, 0, [], False, False, True), (0, 0, [], True, False, False),            # nothing listed: only Multilogin's own word counts
    (0, 1, NAMED, False, False, False), (0, 0, NAMED, False, True, False)])     # the lead's own window
def test_the_lead_agrees_before_the_buyers_window_is_closed(lead, laptop, monkeypatch, warm, mine, listed, stopped, here, asked):
    from src.fb_api import warm as warm_mod

    def profiles():
        if listed is None:
            raise OSError("the list cannot be read")
        return listed
    monkeypatch.setattr(publish_jobs, "_coordinator", lambda: SimpleNamespace(
        profile_status=lambda pid: {"running": 0, "waiting": 0, "warm": warm}, own_windows=lambda pid: mine,
        drop_profile=lambda pid, reason: True))
    monkeypatch.setattr("src.fb_ads_rpa.mlx_profiles.open_profiles_detailed", profiles)
    monkeypatch.setattr(publish_jobs, "_profile_gone_on_server", lambda entry: stopped or bool(laptop))
    monkeypatch.setattr(warm_mod, "registry", lambda: SimpleNamespace(session=lambda pid: SimpleNamespace(dashboard_started=here)))
    code, got = post("take", ACC)
    if not asked:
        assert code == 200, got
        return
    assert (code, got["code"], got["error"]) == (409, "window_open", publish_jobs.TAKE_WINDOW_OPEN)
    assert laptop == [] and buyer_holds.active() == []
    assert post("take", ACC, close_window="yes")[0] == 409
    assert post("take", ACC, close_window=True)[0] == 200 and laptop == [(ACC, TEAM_PROFILE)]


def test_only_a_kept_window_is_an_own_window_and_not_a_running_job():
    from src.web.profile_slots import RemoteSlots

    child = RemoteSlots.__new__(RemoteSlots)
    child._lock = __import__("threading").RLock()
    child._leases = {str(n): {"profile_id": pid, "state": state} for n, (pid, state) in enumerate(
        [(TEAM_PROFILE.upper(), "warm"), (TEAM_PROFILE, "running"), (OWN_PROFILE, "warm")])}
    assert child.own_windows(TEAM_PROFILE) == 1


def test_the_right_is_checked_before_a_take_or_a_close_does_or_says_anything(lead, laptop, monkeypatch):
    from src.fb_ads_rpa.profile_lease import physical_profile_key, profile_lock

    key, closed = physical_profile_key(TEAM_PROFILE), []
    with buyer_holds.bypass(), profile_lock(key):
        buyer_holds.put(buyer_holds.new_hold(profile_key=key, account=ACC, email=MEMBER, role="buyer", node_id="", problem=None,
                                             job_id="", profile={}))
    assert "Already with buyer" in post("take", ACC)[1]["error"]
    monkeypatch.setattr(warm_api, "_registry", lambda: SimpleNamespace(
        close_one=lambda label, entry: closed.append(label) or {"ok": True, "code": "closed"}))
    monkeypatch.setattr(warm_api, "_guard", lambda: None)
    monkeypatch.setattr(auth, "verify_entry", lambda entry, label: (_ for _ in ()).throw(auth.Denied(403, "The right is gone.")))
    code, got = post("take", ACC)
    assert (code, got["error"]) == (403, "The right is gone.") and laptop == []
    assert warm_api.close_profiles([ACC], True)[0]["results"][ACC]["ok"] is False and closed == []


@pytest.mark.parametrize("kept", [True, False])
def test_closing_the_window_of_a_team_job_never_means_an_own_account_of_a_similar_name(lead, real_stop, monkeypatch, kept):
    own_sibling(lead, "Elf191", "Elf191 PE")
    stopped = []
    monkeypatch.setattr(publish_jobs, "_stop_idle_profile", lambda label, profile, **kw: stopped.append(profile) or {"ok": True})
    monkeypatch.setattr(publish_jobs, "_jobs", {"j": {"account_label": "Elf191 PE", "status": "done"}})
    monkeypatch.setattr(publish_jobs, "_job_grants", {"j": auth.account("Elf191 PE")})
    monkeypatch.setattr(publish_jobs, "_slots", SimpleNamespace(kept_labels=lambda: ["Elf191 PE"], release_kept=lambda label: 1,
                                                                release=lambda job: None, wake=lambda: None))
    def close():
        return publish_jobs.close_kept_window("Elf191 PE") if kept else publish_jobs.close_profile("j")
    # a job of a team account needs its row on the map of this workspace; without it nothing is closed
    assert close()["code"] == "failed" and stopped == []
    with map_file().open("a") as f:
        f.write(f"Elf191 PE,act_{fb.ACT_DIGITS},{TEAM_PROFILE},folder-test,B\n")
    assert close()["ok"] and stopped == [TEAM_PROFILE]


@pytest.mark.parametrize("who", ["admin", "buyer", "former lead"])
def test_nobody_else_takes_or_returns_a_member_profile(lead, laptop, who):
    if who == "former lead":
        lead["accounts"].pop()
    else:
        lead["actor"]["role"] = who
    for action in ("take", "return"):
        assert client_call("POST", f"/api/buyer-holds/{action}", json={"account": ACC}).status_code in (403, 409)
    assert laptop == []


# -- what the page of a lead gets ---------------------------------------------

@pytest.mark.parametrize("role, web_mode, lead_flag", [("team_lead", True, True), ("admin", True, False), ("buyer", True, False),
                                                       ("team_lead", False, False)])
def test_only_a_lead_on_the_website_is_told_to_ask_for_team_accounts(env, monkeypatch, role, web_mode, lead_flag):  # noqa: F811
    from src.web import company_traffic as ct, web_child

    monkeypatch.setattr(ct, "_refusal", lambda who=None: who.update(role=role) if who is not None else None)
    monkeypatch.setattr(web_child, "is_web_child", lambda: web_mode)
    status, data = ct.read("2026-03-01", "2026-03-31")
    assert status == 200 and data["lead"] is lead_flag


@pytest.mark.parametrize("line, name, same", [
    ("Elf191", "Elf191 PE", True), ("KLD B90", "kld b90  CO", True), ("KLD_BFL_J33", "FacebookMKTOBFLJ33 SA", True),
    ("Elf191 SA", "Elf191 PE", False), ("Elf191 PE", "Elf191", False), ("Elf19", "Elf191 PE", False), ("KLD B93", "KLD B90", False),
    ("KLD Media", "KLD B90", False), ("KLD", "KLD B90", False), ("KLD_BFL_J33 PE", "KLD_BFL_J33 SA", False), ("", "Elf191", False)])
def test_a_line_is_short_for_an_account_only_without_a_tail_of_its_own(line, name, same):
    assert auth.short_name_of(line, name) is same


@pytest.mark.parametrize("line, names, taken", [
    ("elf191  PE", ["Elf191 PE"], True), ("Elf191", ["Elf191 PE"], True), ("Elf191 SA", ["Elf191 PE"], False),
    ("Elf191", ["Elf191 PE", "Elf191 SA"], False), ("Elf191", ["Elf191 PE", "Elf191"], False), ("KLD B93", ["KLD B90"], False)])
def test_the_saved_list_is_given_only_to_the_line_of_that_account(monkeypatch, line, names, taken):
    gateway(monkeypatch, name=names[0])
    history(monkeypatch, "2026-03-04T06:00:00Z")
    rows = [member_row(account_name=name, assignment_ref=str(n) * 64) for n, name in enumerate(names, 2)]
    monkeypatch.setattr(auth, "scope", lambda: {"accounts": rows + [member_row(account_name="Elf191 CO", user_email="x@example.test",
                                                                               assignment_ref="9" * 64)]})
    if taken:
        assert team_accounts.saved_list(REF, line).account == names[0]
    else:
        with pytest.raises(auth.Denied, match="another account"):
            team_accounts.saved_list(REF, line)

def test_the_list_names_buyers_without_emails_and_says_the_state(cfg, client, monkeypatch):  # noqa: F811
    seed(cfg, BUYER, "Demo One", note="hi", snap=snapshot("Demo One", account_status=2, disable_reason=1))
    _routes(GATE_LEAD, monkeypatch, _Via(client))
    monkeypatch.setattr(company_teams, "buyer_keys", lambda emails: {e: e.split("@")[0] for e in emails})
    code, data = _run(web.api_team_accounts())
    got = by_ref(data)[BUYER_ROW["assignment_ref"]]
    assert code == 200 and got["buyer"] == "buyer" and got["note"] == "hi" and got["ready"] is True
    assert got["state"]["key"] in ("dead", "unknown") and got["state"]["line"]
    assert "@" not in json.dumps(data)


def test_buyers_are_named_as_in_the_feed(monkeypatch):
    company_teams.forget()
    match = company_teams._match
    monkeypatch.setattr(company_teams.user_accounts, "load_key", lambda: "key")
    monkeypatch.setattr(company_teams, "_statistics_names", lambda: {match("a@example.test"): "Ann Stat"})
    monkeypatch.setattr(company_teams, "_hub_answer", lambda *a: {"teams": [], "buyers": [
        {"match": match("a@example.test"), "name": "Ann Hub"}, {"match": match("b@example.test"), "name": "Bob Hub"},
        {"match": match("c@example.test"), "name": "ann stat"}]})
    assert company_teams.buyer_keys(["a@example.test", "b@example.test", "c@example.test", "d@example.test"]) == {
        "a@example.test": "ann stat", "b@example.test": "bob hub"}


@pytest.mark.parametrize("label, doubt", [("Demo One", ""), ("Demo 7 CO", "similar"), (None, "unread")])
def test_the_lead_is_told_when_the_buyer_may_not_see_the_note(cfg, client, hub, label, doubt):  # noqa: F811
    if label == "Demo 7 CO":
        hub.rows[0] = {**BUYER_ROW, "account_name": "Demo 7"}
    if label:
        seed(cfg, BUYER, label)
    _, data = call(client, "/team/accounts", GATE_LEAD)
    assert by_ref(data)[BUYER_ROW["assignment_ref"]]["note_doubt"] == doubt


def test_a_proven_other_name_is_no_doubt(cfg, client, hub):  # noqa: F811
    from src.analysis_agent.account_refresh_machine import binding_values

    hub.rows[0] = {**BUYER_ROW, "account_name": "Demo 7"}
    seed(cfg, BUYER, "Demo 7 CO", binding=binding_values(f"act_{BUYER_ROW['ad_account_id']}", BUYER_ROW["profile_id"]))
    _, data = call(client, "/team/accounts", GATE_LEAD)
    assert by_ref(data)[BUYER_ROW["assignment_ref"]]["note_doubt"] == ""


# -- campaigns of a team account ----------------------------------------------

def gateway(monkeypatch, *, status=200, name="AccB", own=False, error="No."):
    raw = ci.Snapshot(account="other label", state="ok", finished_at_utc="2026-03-04T07:00:00+00:00", currency="USD",
                      campaigns=[{"id": "1", "name": "Camp", "status": "ACTIVE", "effective_status": "ACTIVE", "daily_budget": 5000}],
                      adsets=[adset(name="set-2")]).to_dict()
    data = {"ok": True, "assignment_ref": REF, "account_name": name, "own": own, "saved_at": raw["finished_at_utc"], "snapshot": raw}
    monkeypatch.setattr(team_accounts, "call", lambda path, body: (status, data if status == 200 else {"ok": False, "error": error}))
    return data


def history(monkeypatch, at):
    op = {"account": "AccB", "updated_at": at, "affected": [
        {"level": "campaign", "id": "1", "field": "daily_budget", "saved": 7000, "result": "saved"},
        {"level": "campaign", "id": "1", "field": "status", "saved": "PAUSED", "result": "refused"}]}
    monkeypatch.setattr(budgets.commands, "get_store", lambda: SimpleNamespace(history=lambda limit: [op]))


def contents(ref=REF):
    ac.forget()
    status, data = ac.read("AccB", "Bob", "Kuwait", "2026-03-01", "2026-03-31", ref=ref)
    assert status == 200
    return data


def test_a_team_account_shows_the_saved_campaigns_by_id(world, monkeypatch):  # noqa: F811
    gateway(monkeypatch)
    history(monkeypatch, "2026-03-04T06:00:00Z")                      # before the list was read
    data = contents()
    assert data["team"] is True and data["mine"] is False and data["team_error"] == ""
    camp = data["campaigns"][0]
    assert (camp["id"], camp["account"], camp["budget"]["amount"]) == ("1", "AccB", 50.0)
    assert data["totals"]["spend"] == contents(ref="")["totals"]["spend"]
    history(monkeypatch, "2026-03-04T08:00:00Z")                      # the lead's own later change, only what Meta confirmed
    camp = contents()["campaigns"][0]
    assert (camp["budget"]["amount"], camp["status"]) == (70.0, "ACTIVE")


def test_a_campaign_of_the_team_list_is_one_row_when_only_the_history_knows_its_ad_set(world, monkeypatch):  # noqa: F811
    """Its ad set was renamed since the traffic (ACL-3652 has the same for an own account)."""
    raw = gateway(monkeypatch)["snapshot"]
    raw["campaigns"][0]["id"], raw["adsets"][0]["campaign_id"], raw["adsets"][0]["name"] = "900", "900", "renamed"
    history(monkeypatch, "2026-03-04T06:00:00Z")
    world["records"] = [("Bob", record(account="AccB", name="set-2"))]
    world["env"]["df"]["Campaign ID"] = "900"
    data = contents()
    camp, = data["campaigns"]
    assert (camp["id"], camp["name"], data["team"], data["names"]) == ("900", "Camp", True, "ok")
    assert camp["spend"] == data["totals"]["spend"] > 0
    assert {a["name"]: a["parent"] for a in data["adsets"]} == {"renamed": camp["key"], "set-2": camp["key"]}


def shown(data):
    """{id or name of an ad set: (its spend, can it have more)}"""
    return {a["id"] or a["name"]: (a["spend"], a["unsure"]) for a in data["adsets"]}


@pytest.fixture
def team_sets(monkeypatch):
    """The saved ad sets of the team account: set-2 (id 11), which has the traffic, and the given ones."""
    def make(*more):
        raw = gateway(monkeypatch)["snapshot"]
        history(monkeypatch, "2026-03-04T06:00:00Z")
        raw["adsets"] += [{**raw["adsets"][0], **one} for one in more]
    return make


def test_traffic_of_another_buyer_on_a_team_ad_set_is_unknown_and_not_zero(world, team_sets):  # noqa: F811
    team_sets({"id": "77", "name": "set-9"}, {"id": "78", "name": "set-quiet"})
    df = world["env"]["df"]
    other = df[(df["Account Alias"] == "AccB") & (df["Adset Name"] == "set-2")].iloc[0].copy()
    other["CM"], other["Adset Name"], other["Ad Title"] = "Somebody", "set-9", "z"
    world["env"]["df"] = pd.concat([df, pd.DataFrame([other])], ignore_index=True)
    data = contents()
    got = shown(data)
    assert got["77"] == (None, True) and got["78"] == (0, False) and got["11"] == (data["totals"]["spend"], False)


def test_of_two_team_ad_sets_of_one_name_none_is_chosen(world, team_sets):  # noqa: F811
    team_sets({"id": "88"})
    world["records"] = [("Bob", record(account="AccB", name="set-2"))]
    world["env"]["df"]["Campaign ID"] = "900"                       # the history alone would name one campaign
    data = contents()
    got = shown(data)
    assert got["11"] == got["88"] == (None, True) and got["set-2"] == (data["totals"]["spend"], False)
    assert [c["name"] for c in data["campaigns"] if c["spend"]] == [None]       # as on an own account
    assert data["names"] == "ok" and world["hub"] == []


def test_a_deleted_twin_does_not_make_the_living_ad_set_unsure(world, team_sets):  # noqa: F811
    team_sets({"id": "88", "effective_status": "DELETED"})
    data = contents()
    assert shown(data) == {"11": (data["totals"]["spend"], False)}
    assert world["hub"] == []                                       # the saved list knows them all: nothing is asked


def test_the_list_of_the_team_is_never_taken_for_an_own_line(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(team_accounts, "call", lambda path, body: pytest.fail("the gateway was asked"))
    ac.forget()
    status, data = ac.read("AccA", "Ann", "", "2026-03-01", "2026-03-31", ref=REF)
    assert status == 200 and data["mine"] is True and data["team"] is False


@pytest.mark.parametrize("buyer_at, amount", [("2026-03-04T07:30:00+00:00", 70.0), ("2026-03-04T08:30:00+00:00", 60.0)])
def test_the_later_change_of_the_two_people_is_shown(world, monkeypatch, buyer_at, amount):  # noqa: F811
    raw = gateway(monkeypatch)["snapshot"]
    history(monkeypatch, "2026-03-04T08:00:00Z")
    ci.put_confirmed(raw, [{"level": "campaign", "id": "1", "field": "daily_budget", "saved": 6000, "result": "saved"}], at=buyer_at)
    assert contents()["campaigns"][0]["budget"]["amount"] == amount


def test_the_time_of_a_confirmed_change_is_kept_until_the_next_reading(monkeypatch, tmp_path):
    monkeypatch.setattr(ci, "_store_path", lambda: tmp_path / "inventory.json")
    snap = ci.Snapshot(account="AccB", state="ok", finished_at_utc="2026-03-04T07:00:00+00:00",
                       campaigns=[{"id": "1", "status": "ACTIVE", "daily_budget": 5000}])
    ci._put_result(snap)
    ci.apply_confirmed("AccB", [{"level": "campaign", "id": "1", "field": "status", "saved": "PAUSED", "result": "saved"}])
    camp = ci._load_all()["AccB"]["snapshot"]["campaigns"][0]
    assert camp["status"] == "PAUSED" and set(camp["changed_at"]) == {"status"} and camp["changed_at"]["status"].endswith("+00:00")
    ci._put_result(ci.Snapshot(account="AccB", state="ok", campaigns=[{"id": "1", "status": "ACTIVE"}]))
    assert "changed_at" not in ci._load_all()["AccB"]["snapshot"]["campaigns"][0]


@pytest.mark.parametrize("answer, words", [({"status": 403, "error": "Outside."}, "Outside."), ({"name": "Other 5"}, "another account"),
                                           ({"own": True}, "another account")])
def test_without_the_right_the_answer_is_the_one_of_any_other_buyer(world, monkeypatch, answer, words):  # noqa: F811
    gateway(monkeypatch, **answer)
    data = contents()
    assert data["team"] is False and words in data["team_error"]
    assert not any(x["id"] for level in ("campaigns", "adsets", "ads") for x in data[level])


def test_stop_and_raise_of_a_feed_row_find_the_ids_of_a_team_account(world, monkeypatch):  # noqa: F811
    history(monkeypatch, "2026-03-04T06:00:00Z")
    assert ha.target("Kuwait", "AccB", "set-2")[0] == 403
    gateway(monkeypatch)
    status, got = ha.target("Kuwait", "AccB", "set-2", REF)
    assert status == 200 and got["ok"], got
    assert (got["account"], got["stop"]["id"], got["budget"]["id"], got["budget"]["amount"]) == ("AccB", "11", "1", 50.0)
    gateway(monkeypatch, status=403, error="Outside.")
    assert ha.target("Kuwait", "AccB", "set-2", REF) == (403, {"error": "Outside."})


# -- whose note it is: two more borders of the rule (review of ACL-3634) -------

def test_a_saved_list_of_an_account_the_person_does_not_have_proves_nothing():
    same = auth.note_identity([dict(BUYER_ROW)], BUYER, {"Demo Three": {"machine_binding": "f" * 64}})
    assert same("Demo Three") != same("Demo One") and same("Demo Three") == ("name", "demo three")


def test_another_tail_is_not_joined_while_the_ad_account_is_unknown():
    rows = [{**BUYER_ROW, "account_name": name, "ad_account_id": "", "canonical_id": ""} for name in ("Elf191 SA", "Elf191 PE")]
    same = auth.note_identity(rows, BUYER, {})
    assert len({same("Elf191 SA"), same("Elf191 PE"), same("Elf191 CO")}) == 3


@pytest.mark.parametrize("stored, at, applied", [
    (None, "2026-03-04T08:00:00Z", True), ("junk", "2026-03-04T08:00:00Z", True), ("2026-03-04T09:00:00", "2026-03-04T08:00:00Z", True),
    ("2026-03-04T09:00:00Z", "2026-03-04T08:00:00Z", False), ("2026-03-04T09:00:00Z", "junk", False)])
def test_a_change_without_a_time_is_older_than_any_with_one(stored, at, applied):
    camp = {"id": "1", "status": "ACTIVE", **({"changed_at": {"status": stored}} if stored else {})}
    ci.put_confirmed({"campaigns": [camp]}, [{"level": "campaign", "id": "1", "field": "status", "saved": "PAUSED", "result": "saved"}], at=at)
    assert camp["status"] == ("PAUSED" if applied else "ACTIVE")
