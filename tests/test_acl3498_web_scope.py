"""ACL-3498: every reopened Web operation works on an account in the person's scope and is refused outside it.

Nothing here reaches Multilogin, Meta or the Hub: the last function before each of them is replaced and recorded.
"""
import json
from types import SimpleNamespace

import pytest

from src.web import app as web, operational_auth as auth, publish_jobs as jobs, web_bindings, web_child
from tests.test_acl3369_operational_auth import ACCOUNT, EMAIL, PROFILE, client_call, scoped  # noqa: F401

FOREIGN = "Unassigned"          # it is on the local map of this workspace, but the Hub does not give it to this person
ROLES = [("buyer", EMAIL), ("team_lead", "member@example.test"), ("admin", "other@example.test")]


@pytest.fixture(params=ROLES, ids=[r for r, _ in ROLES])
def role(request, scoped):
    name, owner = request.param
    scoped["actor"]["role"] = name
    scoped["accounts"][0]["user_email"] = owner
    return scoped


@pytest.fixture
def calls(monkeypatch):
    """Record the last step before the outside world, together with the grant it runs under."""
    from src.analysis_agent import account_refresh, account_spend, account_spend_api, campaign_inventory
    from src.web import campaign_commands, page_forms, publish_api, warm_api

    seen = []

    def record(target, name, answer):
        def fake(*args, **kwargs):
            grant = auth.current_grant()
            seen.append((name, args, grant.account if grant else None))
            return answer
        monkeypatch.setattr(target, name, fake)

    done = SimpleNamespace(error="", to_dict=lambda: {"ok": True})
    monkeypatch.setattr(account_spend_api, "api_enabled", lambda: True)
    monkeypatch.setattr(publish_api, "api_enabled", lambda: True)
    monkeypatch.setattr(campaign_inventory, "backend_ready", lambda: True)
    monkeypatch.setattr(account_refresh, "resolve_account", lambda label: label or None)
    queue = SimpleNamespace(request=lambda *a, **k: seen.append(("request", a, None)) or {"queued": True},
                            start=lambda: None)
    monkeypatch.setattr(account_refresh, "queue", lambda: queue)
    record(account_spend_api, "turn_off", done)
    record(account_spend, "turn_off_history", [])
    record(jobs, "release_kept", {"ok": True, "released": 1})
    record(jobs, "close_kept_window", {"ok": True})
    record(jobs, "take_over", (200, {"ok": True}))
    record(jobs, "return_hold", (200, {"ok": True}))
    monkeypatch.setattr(jobs, "account_profile_key", lambda account: PROFILE)
    record(campaign_commands, "account_history", ({"items": []}, 200))
    record(warm_api, "start_open", ({"job_id": "j"}, 202))
    record(warm_api, "ensure_open", ({"accounts": {}}, 200))
    record(warm_api, "close_profiles", ({"results": {}}, 200))
    record(page_forms, "upload_photo", {"ok": True})
    return seen


def form(path, **data):
    return lambda account: client_call("POST", path, data={"account": account, **data})


def body(path, key="account", **data):
    return lambda account: client_call("POST", path, json={key: [account] if key == "accounts" else account, **data})


def query(path):
    return lambda account: client_call("GET", path, params={"account": account})


#: route -> (request for one account, recorded step, must that step run under the account's own grant)
OPERATIONS = {
    "refresh": (form("/account-refresh/request", trigger="retry"), "request", False),
    "turn-off": (form("/account-spend/turn-off", level="campaign", object_id="123", confirmed="1"), "turn_off", True),
    "turn-off-history": (query("/account-spend/turn-off-history"), "turn_off_history", False),
    "kept-release": (form("/publish-jobs/kept/release"), "release_kept", False),
    "kept-close": (form("/publish-jobs/kept/close"), "close_kept_window", True),
    "command-history": (query("/campaign-commands/history"), "account_history", False),
    "warm-open": (body("/warm/open", "accounts"), "start_open", False),
    "warm-ensure": (body("/warm/ensure", "accounts", trigger="add", campaigns=1), "ensure_open", False),
    "warm-close": (body("/warm/close", "accounts", confirm=True), "close_profiles", False),
    "hold-take": (body("/api/buyer-holds/take"), "take_over", True),
    "hold-return": (body("/api/buyer-holds/return"), "return_hold", False),
    "form-photo": (lambda account: client_call("POST", "/api/form-photo-upload", data={"account": account, "page_id": "1"},
                                               files={"file": ("a.png", b"\x89PNG", "image/png")}), "upload_photo", True),
}


@pytest.mark.parametrize("name", sorted(OPERATIONS))
def test_operation_of_the_persons_account_works_and_a_foreign_one_has_no_effect(role, calls, name):
    send, step, bound = OPERATIONS[name]
    for account in (FOREIGN, "unknown-account"):
        assert send(account).status_code == 403, account
    assert calls == []
    answer = send(ACCOUNT)
    assert answer.status_code in (200, 202), answer.text
    assert [c[0] for c in calls] == [step]
    assert not bound or calls[0][2] == ACCOUNT


@pytest.mark.parametrize("name", sorted(OPERATIONS))
def test_a_revoked_account_is_refused_at_once(role, calls, name):
    role["accounts"].clear()
    assert OPERATIONS[name][0](ACCOUNT).status_code == 403 and calls == []


@pytest.mark.parametrize("name", sorted(OPERATIONS))
def test_nothing_runs_while_the_hub_is_silent(role, calls, name):
    role["status"] = 503
    assert OPERATIONS[name][0](ACCOUNT).status_code == 503 and calls == []


def test_a_mixed_selection_starts_nothing(role, calls):
    assert client_call("POST", "/warm/open", json={"accounts": [ACCOUNT, FOREIGN]}).status_code == 403
    assert calls == []


def test_queued_work_takes_the_authority_of_the_moment(scoped):
    ran = []
    assert auth.run_current(ACCOUNT, lambda: ran.append(auth.current_grant().account)) is None and ran == [ACCOUNT]
    scoped["accounts"].clear()
    with pytest.raises(auth.Denied):
        auth.run_current(ACCOUNT, lambda: ran.append("late"))
    assert ran == [ACCOUNT]


def test_lists_show_only_the_scope(role, monkeypatch):
    from src.analysis_agent import country_split
    from src.web import warm_api

    asked = []
    monkeypatch.setattr(warm_api, "state", lambda labels, *_profiles: asked.append(labels) or {"accounts": {}})
    client_call("GET", "/warm/state", params=[("account", ACCOUNT), ("account", FOREIGN)])
    assert asked == [[ACCOUNT]]
    monkeypatch.setattr(jobs, "slots_snapshot", lambda: {"accounts": [{"account": ACCOUNT}, {"account": FOREIGN}]})
    assert client_call("GET", "/publish-jobs/slots").json()["accounts"] == [{"account": ACCOUNT}]
    split = {"state": "ok", "currency": "USD", "rows": [{"country": "Chile", "spend": 5.0}]}
    monkeypatch.setattr(country_split, "all_splits", lambda *a: {ACCOUNT: split, FOREIGN: split})
    monkeypatch.setattr(country_split, "running_now", lambda: [ACCOUNT, FOREIGN])
    data = client_call("GET", "/account-spend/countries", params={
        "date_from": "2026-12-01", "date_to": "2026-12-02"}).json()
    assert list(data["splits"]) == [ACCOUNT] and data["running"] == [ACCOUNT]
    assert FOREIGN not in json.dumps(data["countries"])


def test_status_picture_belongs_to_the_account(role, monkeypatch, tmp_path):
    from src.analysis_agent import account_spend

    picture = tmp_path / "p.png"
    picture.write_bytes(b"\x89PNG")
    monkeypatch.setattr(account_spend, "status_shot_path", lambda shot: picture)
    monkeypatch.setattr(account_spend, "shot_belongs_to", lambda shot, account: shot == "own" and account == ACCOUNT)
    assert client_call("GET", "/account-spend/status-shot/own").status_code == 200
    for path in ("/account-spend/status-shot/other", "/account-spend/status-shot/other/view"):
        assert client_call("GET", path).status_code == 404


def test_picture_name_is_matched_whole():
    from src.analysis_agent import account_spend as spend

    head = f"{spend._STATUS_SHOT_PREFIX}{spend._safe_name('Acc')}__"
    stamp = next(s for s in ("20261223_101112", "20261223T101112", "20261223-101112", "20261223_101112_123456",
                             "20261223T101112Z") if spend._SHOT_STAMP.fullmatch(s))
    assert spend.shot_belongs_to(head + stamp, "Acc")
    assert not spend.shot_belongs_to(head + stamp, "Ac") and not spend.shot_belongs_to(head + "x__" + stamp, "Acc")
    assert not spend.shot_belongs_to(head + stamp, "")


@pytest.mark.parametrize("path", ["/rpa-codegen", "/rules/run", "/multilogin-start-direct"])
def test_what_stays_closed(path):
    assert web_child.web_refusal(path, "POST", "admin") == (403, web_child.UNAVAILABLE_WEB_MESSAGE)


# ── adding an account ──

@pytest.fixture
def hub(scoped, monkeypatch):
    """The Hub of this test: accounts are added and bound there, then the workspace map follows."""
    from src.web import hidden_accounts

    state = SimpleNamespace(calls=[], refuse=None, taken=False, shared=None, scope=scoped)
    scope_call = auth.my_buyers._call

    def call(http, method, path, key, payload=None):
        if path != "/v1/my-accounts/binding":
            return scope_call(http, method, path, key, payload)
        state.calls.append(payload)
        if state.refuse:
            return state.refuse
        row = next(r for r in scoped["accounts"] if r["account_name"] == payload["account_name"])
        row.update(payload["fields"])
        row["ready"] = bool(row.get("ad_account_id") and row.get("profile_id"))
        row["preparable"] = bool(row.get("profile_id") and not row.get("ad_account_id"))
        row["canonical_id"] = str(row.get("ad_account_id") or "").replace("act_", "") or None
        return 200, {"ok": True, "changed": True, "row": dict(row)}

    def add(rows):
        name = rows[0]["account_name"]
        if state.taken:
            return {"status": "ok", "results": {name.lower(): {"status": "taken", "by_name": "Dan"}}}
        scoped["accounts"].append({"account_name": name, "user_email": EMAIL, "assignment_ref": "3" * 64,
                                   "canonical_id": None, "ready": False, **(state.shared or {})})
        if state.shared:
            return {"status": "ok", "results": {name.lower(): {"status": "added", "shared": True, "by_name": "Dan"}}}
        return {"status": "ok", "results": {name.lower(): {"status": "added"}}}

    monkeypatch.setattr(auth.my_buyers, "_call", call)
    monkeypatch.setattr(web_bindings.user_accounts, "add_to_hub", add)
    monkeypatch.setattr(web_bindings.user_accounts, "_name_key", lambda name: name.lower())
    monkeypatch.setattr(web_bindings.user_accounts, "merge_into_map",
                        lambda rows, gone, sync_hidden=(): state.calls.append(("map", rows[0]["account_name"])))
    monkeypatch.setattr(hidden_accounts, "is_hidden", lambda name: False)
    return state


def patch(**data):
    return client_call("POST", "/account-map-patch", json=data)


def test_new_account_is_prepared_and_becomes_ready(hub):
    from tests.profile_lease_fakes import fake_profile

    new = fake_profile("brand-new")
    assert patch(account_name="NewOne", profile_id=new, folder_id="folder-new", multilogin_instance="A").status_code == 200
    assert hub.calls[-1] == ("map", "NewOne")
    with pytest.raises(auth.Denied):
        auth.account("NewOne")                       # no operation before the ad account is known
    grant = auth.profile(new, "folder-new", "A")
    assert grant.prepare_only and grant.canonical_id == ""
    auth.revalidate(grant)
    assert patch(account_name="NewOne", ad_account_id="5550001112").status_code == 200
    with pytest.raises(auth.Denied):
        auth.revalidate(grant)                       # the preparing grant ends with the preparation
    hub.scope["accounts"][0:1] = []
    assert auth.account("NewOne", projection=False).canonical_id == "5550001112"


@pytest.mark.parametrize("code,text", [("profile_taken", "belongs to a different ad account"),
                                       ("ad_account_taken", "another Multilogin profile"), ("several", "different profiles"),
                                       ("shared", "Other people work")])
def test_hub_refusal_leaves_the_map_alone(hub, code, text):
    hub.refuse = (409, {"error": "x", "code": code})
    answer = patch(account_name=ACCOUNT, profile_id=PROFILE)
    assert answer.status_code == 409 and text in answer.json()["error"]
    assert not [c for c in hub.calls if isinstance(c, tuple)]


def test_account_of_another_buyer_is_named_and_not_written(hub):
    hub.taken = True
    answer = patch(account_name="TheirAccount", country="CL")
    assert answer.status_code == 409 and answer.json()["error"] == "Dan has a different account with this name or profile." and hub.calls == []


def test_silent_hub_saves_nothing(hub):
    hub.refuse = (0, None)
    assert patch(account_name=ACCOUNT, country="CL").status_code == 503
    assert not [c for c in hub.calls if isinstance(c, tuple)]


# ── through the real session and the real dispatcher (nothing of ours is stubbed on the way) ──

@pytest.fixture
def session(role, monkeypatch):
    """The real `_open_session` and Graph client over a synthetic tab; returns what reached the tab."""
    from pathlib import Path

    from config import paths
    from src.analysis_agent import account_spend_api as api
    from src.fb_api import account_blocks
    from src.meta_campaign_agent.ad_account_map import AccountMapEntry

    act = "act_1234567890"
    role["accounts"][0].update(canonical_id="1234567890", ad_account_id=act)
    amap = Path(paths.get_ad_account_map_path())
    amap.write_text(amap.read_text(encoding="utf-8").replace("act_101", act), encoding="utf-8")
    sent = []
    tab = SimpleNamespace(
        install=lambda: None, navigate=lambda *a, **k: None,
        wait_ready=lambda **k: {"has_token": True, "kind": "ads_manager"},
        write=lambda *a, **k: sent.append(("write", a)) or {"status": 200, "body": {"success": True}},
        upload_form_photo=lambda *a, **k: sent.append(("photo", a)) or {
            "ok": True, "status": 200, "photo_id": "1", "width": 10, "height": 10})
    entry = AccountMapEntry(act, profile_id=PROFILE, folder_id="folder-test")
    monkeypatch.setattr(api._as, "_entry_for", lambda *_: entry)
    monkeypatch.setattr(api, "_cooldown_state", lambda *_: (0, ""))
    monkeypatch.setattr(account_blocks, "refusal", lambda *a, **k: None)
    monkeypatch.setattr(api, "_open_gated", lambda *a: SimpleNamespace(cdp_url="synthetic", profile_id=PROFILE))
    monkeypatch.setattr(api, "_open_tab", lambda *_: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(api, "_make_graph", lambda *_a, **_k: tab)
    monkeypatch.setattr(api, "_launch_note_session", lambda *_a, **_k: None)
    monkeypatch.setattr(api, "_start_cooldown", lambda *a, **k: None)
    monkeypatch.setattr(api._as, "_finish_started", lambda *a, **k: None)
    return SimpleNamespace(api=api, sent=sent, scope=role)


@pytest.mark.parametrize("kind", ["commands", "photo"])
def test_a_write_session_opens_in_web_and_checks_every_write(session, kind):
    from src.fb_api import graph

    def write(client):
        return (client.post("1000001", {"status": "PAUSED"}) if kind == "commands"
                else client.upload_form_photo("1", b"\x89PNG", mime="image/png"))

    with auth.job_grant(auth.account(ACCOUNT)), session.api._open_session(ACCOUNT, **{kind: True}) as opened:
        opened.client._sleep = lambda *_: None
        write(opened.client)
        assert len(session.sent) == 1
        session.scope["accounts"][0]["assignment_ref"] = "8" * 64
        with pytest.raises(graph.GraphStop):
            write(opened.client)
    assert len(session.sent) == 1


def test_no_write_session_without_a_complete_account(session):
    from dataclasses import replace

    for grant in (None, replace(auth.account(ACCOUNT), prepare_only=True)):
        with auth.job_grant(grant), pytest.raises(auth.Denied):
            with session.api._open_session(ACCOUNT, commands=True):
                pytest.fail("opened")
    assert session.sent == []


@pytest.fixture
def refresh_queue(scoped, monkeypatch, tmp_path):
    from src.analysis_agent import account_refresh as ar, account_refresh_state as ars, campaign_inventory as ci
    from src.analysis_agent.account_refresh_machine import MachineStore
    from src.web import profile_ownership

    monkeypatch.setenv("ACL_AUTO_REFRESH", "0")
    monkeypatch.setattr(ars, "machine_root", lambda: tmp_path / "machine")
    monkeypatch.setattr(ar, "binding", lambda account: "a" * 64)
    monkeypatch.setattr(profile_ownership, "enabled", lambda: True)
    monkeypatch.setattr(profile_ownership, "authorize", lambda grant: None)
    seen = []

    def reader(account, trigger):
        seen.append((account, auth.current_grant().account))
        return ci.Snapshot(account=account, state="failed", error="synthetic")

    (tmp_path / "ws").mkdir()
    queue = ar.RefreshQueue(reader=reader, store=ars.RefreshStore(tmp_path / "ws"), accounts=lambda: [ACCOUNT],
                            machine=MachineStore(tmp_path / "machine"))
    return queue, seen


def test_queued_read_runs_with_profile_coordination(refresh_queue):
    queue, seen = refresh_queue
    queue.request(ACCOUNT, "retry", force=True)
    queue._drain_once()
    assert seen == [(ACCOUNT, ACCOUNT)]


def test_queued_read_of_a_lost_account_says_so_and_does_not_come_back(refresh_queue, scoped):
    queue, seen = refresh_queue
    queue.request(ACCOUNT, "retry", force=True)
    scoped["accounts"].clear()
    queue._drain_once()
    state = queue.state()
    assert seen == [] and state["queued"] == [] and state["reading"] == []
    assert state["rows"][ACCOUNT]["state"] == "failed" and "outside" in state["rows"][ACCOUNT]["error"]


# ── lists and local settings after an account is gone ──

def test_closing_a_country_leaves_and_hides_accounts_outside_the_scope(role, monkeypatch):
    from src.web import account_links
    from src.web.buyer import get_selected_cm

    for name in (ACCOUNT, FOREIGN):
        account_links.link(name, "country", "Chile", buyer=get_selected_cm())
    monkeypatch.setattr(web, "_accounts_spending_today", lambda names: list(names))
    ask = client_call("POST", "/account-links", json={"action": "close", "kind": "country", "value": "Chile"})
    assert ask.status_code == 409 and FOREIGN not in ask.text and ACCOUNT in ask.text
    done = client_call("POST", "/account-links", json={"action": "close", "kind": "country", "value": "Chile",
                                                       "confirm": True})
    assert done.json()["freed"] == [ACCOUNT]
    assert account_links.values_for(FOREIGN, "country") == ["Chile"]


def test_refresh_state_never_names_a_lost_account(role, monkeypatch):
    from src.analysis_agent import account_refresh

    state = {"rows": {ACCOUNT: {}, FOREIGN: {}}, "queued": [{"account": FOREIGN, "trigger": "retry"}],
             "running": FOREIGN, "reading": [FOREIGN, ACCOUNT], "halt": {"account": FOREIGN, "reason": "x"}, "sweep": None}
    monkeypatch.setattr(account_refresh, "queue", lambda: SimpleNamespace(state=lambda: state))
    monkeypatch.setattr(account_refresh, "dashboard_accounts", lambda: [ACCOUNT, FOREIGN])
    answer = client_call("GET", "/account-refresh/state")
    assert answer.status_code == 200 and FOREIGN not in answer.text
    assert answer.json()["running"] == ACCOUNT


def test_profile_search_needs_a_name(scoped, monkeypatch):
    for text in ("", " a", "ab"):
        assert "3 characters" in client_call("POST", "/multilogin-search", json={"search_text": text}).json()["error"]


def test_the_holder_gives_a_profile_back_after_losing_the_account(scoped, monkeypatch):
    from src.fb_ads_rpa.profile_lease import physical_profile_key, profile_lock
    from src.web import buyer_holds

    returned = []
    key = physical_profile_key(PROFILE)
    monkeypatch.setattr(jobs, "return_hold", lambda key, **k: returned.append((key, k["email"])) or (200, {"ok": True}))
    scoped["accounts"].clear()

    def held_by(email):
        with buyer_holds.bypass(), profile_lock(key):
            buyer_holds.delete(key)
            buyer_holds.put(buyer_holds.new_hold(profile_key=key, account=ACCOUNT, email=email, role="buyer", node_id="",
                                                 problem=None, job_id="", profile={}))
    held_by("somebody@example.test")
    assert client_call("POST", "/api/buyer-holds/return", json={"account": ACCOUNT}).status_code == 403
    held_by(EMAIL)
    assert client_call("POST", "/api/buyer-holds/return", json={"account": ACCOUNT}).status_code == 200
    assert returned == [(key, EMAIL)]


def test_a_second_name_never_changes_the_account_it_belongs_to(hub):
    """The Hub refuses to move one of two names alone; a not yet saved second name never reaches the first one."""
    from tests.profile_lease_fakes import fake_profile

    hub.refuse = (409, {"error": "x", "code": "two_names", "account_name": "Other SA"})
    answer = patch(account_name=ACCOUNT, ad_account_id="5550001112")
    assert answer.status_code == 409 and "Other SA" in answer.text and "two names" in answer.text
    hub.refuse, hub.calls[:] = None, []
    first, second = dict(hub.scope["accounts"][0]), f"{ACCOUNT.split()[0]} zz"
    assert patch(account_name=second, profile_id=fake_profile("another")).status_code == 200
    assert [c["account_name"] for c in hub.calls if isinstance(c, dict)] == [second]
    assert hub.scope["accounts"][0] == first


def test_names_that_share_only_the_first_word_are_different_accounts(scoped):
    row = scoped["accounts"][0]
    scoped["accounts"][:] = [row | {"account_name": "KLD B90"}]
    assert auth.account("kld b90", projection=False).account == "KLD B90"
    for other in ("KLD B93", "KLD Media", "KLD"):
        with pytest.raises(auth.Denied):
            auth.account(other, projection=False)
        assert auth.account_key(other) not in auth.allowed_labels() and web_bindings._own_row(other) is None
    assert auth.account_key("FacebookMKTOBFLB98") == auth.account_key("KLD_BFL_B98 CL")
    assert auth.account("KLD B90 CO", projection=False).account == "KLD B90"        # a report's own tail
    assert auth.same_label("Elf191 SA", "elf191") and not auth.same_label("KLD B90", "KLD B93")


def test_a_new_name_is_claimed_without_its_profile(hub, monkeypatch):
    """The Hub checks the profile and the ad account in the second step; the first one sends only the name."""
    sent = []
    add = web_bindings.user_accounts.add_to_hub
    monkeypatch.setattr(web_bindings.user_accounts, "add_to_hub", lambda rows: sent.append(rows) or add(rows))
    hub.refuse = (409, {"error": "x", "code": "profile_taken"})
    assert patch(account_name="NewOne", country="CL", profile_id=PROFILE, folder_id="f").status_code == 409
    assert sent == [[{"account_name": "NewOne", "country": "CL"}]]


def test_many_accounts_cost_one_hub_read_and_too_many_cost_none(scoped, monkeypatch):
    import asyncio

    from fastapi import HTTPException
    from src.web import warm_api

    reads = []
    real = auth.scope
    monkeypatch.setattr(auth, "scope", lambda *a, **k: reads.append(1) or real(*a, **k))
    asyncio.run(web._require_labels([ACCOUNT] * 5))
    assert len(reads) == 1
    with pytest.raises(HTTPException):
        asyncio.run(web._require_labels([ACCOUNT, FOREIGN]))
    assert len(reads) == 2
    with pytest.raises(HTTPException) as refused:
        asyncio.run(web._require_labels([ACCOUNT] * (warm_api.MAX_ACCOUNTS + 1)))
    assert refused.value.status_code == 400
    assert len(reads) == 2


# ── one account at several people ──

def _also_at(scoped, email, ref, **changes):
    scoped["accounts"].append({**scoped["accounts"][0], "user_email": email, "assignment_ref": ref, **changes})


def test_an_account_of_two_people_is_one_account_for_who_sees_both(role):
    _also_at(role, "aaa@example.test", "7" * 64)
    grant = auth.account(ACCOUNT)
    assert grant.account == ACCOUNT and set(auth.visible_grants()) == {auth.account_key(ACCOUNT)}
    assert auth.profile(PROFILE, "folder-test", "A").profile_id == PROFILE
    assert auth.profile_view(PROFILE).profile_id == PROFILE
    assert auth.run_current(ACCOUNT, lambda: auth.current_grant().account) == ACCOUNT


def test_running_work_survives_a_colleague_joining_or_leaving(scoped):
    scoped["actor"]["role"] = "admin"
    scoped["accounts"][0]["user_email"] = "zzz@example.test"
    grant = auth.account(ACCOUNT)
    _also_at(scoped, EMAIL, "7" * 64)
    auth.revalidate(grant)                                     # a new holder does not interrupt it
    assert auth.account(ACCOUNT).owner == EMAIL                # new work prefers the person's own row
    del scoped["accounts"][0]
    with pytest.raises(auth.Denied):
        auth.revalidate(grant)                                 # its own assignment is gone


def test_people_with_different_profiles_under_one_name_are_refused(scoped):
    from tests.profile_lease_fakes import fake_profile

    scoped["actor"]["role"] = "admin"
    _also_at(scoped, "aaa@example.test", "7" * 64, profile_id=fake_profile("contradiction"))
    with pytest.raises(auth.Denied):
        auth.account(ACCOUNT)


def test_adding_an_account_a_colleague_has_takes_its_binding_and_names_the_colleague(hub):
    hub.shared = {"profile_id": PROFILE, "folder_id": "folder-test", "multilogin_instance": "A",
                  "ad_account_id": "act_55", "canonical_id": "55", "ready": True}
    answer = patch(account_name="Shared1", country="CL")
    assert answer.status_code == 200 and answer.json()["shared_with"] == "Dan"
    assert auth.account_key("Shared1") in auth.visible_grants()


def test_only_web_asks_the_hub_to_share(scoped, monkeypatch):
    from src.web import user_accounts

    sent = []

    def http(method, url, headers, body):
        import json
        sent.append(json.loads(body))
        return 200, {}, {"results": [{"account_name": "A1", "status": "added", "shared": True, "by_name": "Dan"}]}

    assert user_accounts.add_to_hub([{"account_name": "A1"}], http)["results"]["a1"]["shared"] is True
    monkeypatch.setattr(user_accounts, "_web_child", lambda: False)
    monkeypatch.setattr(user_accounts, "load_key", lambda: "key")
    monkeypatch.setattr(user_accounts, "_email_of", lambda key: EMAIL)
    user_accounts.add_to_hub([{"account_name": "A1"}], http)
    assert [r.get("share") for r in sent] == [True, None]


def test_a_choice_saved_under_the_first_word_still_finds_its_account(monkeypatch):
    from src.web import builder_access

    grant = auth.Grant("me@example.com", "buyer", "KLD B90", "me@example.com", "9" * 64, "9090", PROFILE, "f", "A")
    monkeypatch.setattr(builder_access, "_saved", lambda: {"kld": ["9" * 64, "Peru"]})
    monkeypatch.setattr(builder_access, "_catalog", lambda: auth.Names({"kld b90": (grant, {})}, {"kld b90"}))
    monkeypatch.setattr(auth, "_assert_projection", lambda *a: None)
    assert list(builder_access.selected("KLD B90")) == ["kld b90"] == list(builder_access.selected())


def test_another_tail_gets_its_own_local_row_only_in_web(scoped, tmp_path):
    from tests.profile_lease_fakes import fake_profile

    for web, names in ((True, ["Elf191", "Elf191 PE"]), (False, ["Elf191"])):
        path = tmp_path / f"map{web}.csv"
        path.write_text(f"account_name,ad_account_id,profile_id\nElf191,act_7,{PROFILE}\n", encoding="utf-8")
        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(auth.user_accounts, "_web_child", lambda web=web: web)
            auth.user_accounts.merge_into_map([{"account_name": "Elf191 PE", "ad_account_id": "act_8",
                                                "profile_id": fake_profile("other")}], [], map_path=path)
        lines = path.read_text(encoding="utf-8-sig").splitlines()
        assert [line.split(",")[0] for line in lines[1:]] == names and "act_7" in lines[1]


def test_two_names_of_one_account_answer_for_the_name_that_was_asked(scoped):
    from src.web import builder_access
    from tests.profile_lease_fakes import fake_profile

    first, second = "Elf191 SA", "Elf191 PE"
    row = scoped["accounts"][0] = scoped["accounts"][0] | {"account_name": first}
    scoped["accounts"].insert(0, row | {"account_name": second, "assignment_ref": "9" * 64})
    assert auth.account(first, projection=False).account == first
    assert auth.account(second, projection=False).account == second
    assert web_bindings._own_row(second)["account_name"] == second
    assert set(auth.allowed_labels()) == {"elf191 sa", "elf191 pe"} == set(auth.picker_grants())
    assert auth.account("Elf191 CO", projection=False).profile_id == row["profile_id"]        # a report's own tail
    # The same number, another account: each name answers for itself, an unknown tail for neither.
    scoped["accounts"][0] |= {"ad_account_id": "act_88", "canonical_id": "88", "profile_id": fake_profile("other")}
    for grants in (auth.picker_grants(), auth.visible_grants(), builder_access._catalog()):
        pick = lambda name: (lambda g: g[0] if isinstance(g, tuple) else g)(grants[auth.account_key(name)])  # noqa: E731
        assert (pick(first).canonical_id, pick(second).canonical_id) == (row["canonical_id"], "88")
        assert auth.account_key("Elf191 CO") not in grants
    with pytest.raises(auth.Denied):
        auth.account("Elf191 CO", projection=False)
    # A name that is not ready never answers with the other account.
    scoped["accounts"][0] |= {"ready": False, "ad_account_id": None, "canonical_id": None}
    for grants in (auth.allowed_labels(), auth.picker_grants(), builder_access._catalog()):
        assert auth.account_key(first) in grants and auth.account_key(second) not in grants
