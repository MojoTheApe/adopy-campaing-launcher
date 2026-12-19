"""ACL-3370 proxy and exact scoped Feed actions (no external providers)."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import pytest
from fastapi.testclient import TestClient

from src.web import app as web, my_buyers, operational_feed, user_accounts
from tests.profile_lease_fakes import fake_profile

EMAIL = "buyer@example.test"
PROFILE = fake_profile("Feed account")
BINDING = {"canonical_id":"101","profile_id":PROFILE,"folder_id":"folder-test","multilogin_instance":"A",
           "user_email":EMAIL,"assigned_at":"2026-12-01T00:00:00Z"}
REF = hashlib.sha256(json.dumps(list(operational_feed._binding(BINDING)), separators=(",", ":")).encode()).hexdigest()


def feed_data(role="buyer", accounts=None):
    rows = accounts if accounts is not None else [dict(BINDING, key=REF, account_name="Feed account", country="MX",
        assignment_ref="1"*64, ready=True, actions={"prepare":True,"open_profile":True}, metrics=None)]
    summary = {"accounts":len(rows),"ready":len(rows),"review":0,"known_metrics":0,
               "metrics":{"spend":[],"unknown_spend":False,"leads":None,"ftd":None}}
    return {"actor":{"email":EMAIL,"role":role},"period":{"from":"2026-12-01","to":"2026-12-07"},
            "source":"daily_account_snapshots","summary":deepcopy(summary),"groups":[{"id":"self","label":"My accounts","kind":"self",
            "summary":deepcopy(summary),"people":[{"id":EMAIL,"label":"Synthetic buyer","role":role,"memberships":[],
                                                "summary":deepcopy(summary),"accounts":rows}]}]}


def rows(payload):
    return payload["groups"][0]["people"][0]["accounts"]


@pytest.fixture
def current(monkeypatch):
    monkeypatch.setenv("ACL_WEB_USER",EMAIL)
    monkeypatch.setattr(user_accounts,"load_key",lambda:f"{EMAIL}.9999999999." + "a"*64)
    monkeypatch.setattr(my_buyers,"_transport",lambda:None)
    state = {"feed":feed_data(),"state_status":404,"observations":[],"feed_status":200}
    calls=[]
    def call(_http,method,path,key,body=None):
        assert method=="GET" and key.startswith(EMAIL+".")
        calls.append(path)
        if path.startswith("/v1/operational-feed?"):
            return state["feed_status"],deepcopy(state["feed"])
        assert path=="/v1/operational-state"
        if state.get("on_state"):
            state["on_state"]()
        return state["state_status"],{"observations":deepcopy(state["observations"])}
    monkeypatch.setattr(my_buyers,"_call",call)
    return state,calls


def test_actual_proxy_unknown_when_independent_state_is_absent_or_binding_stale(current):
    state,calls=current
    c=TestClient(web.app, base_url="http://127.0.0.1:9090")
    out=c.get("/api/operational-feed?from=2026-12-01&to=2026-12-07")
    assert out.status_code==200
    assert rows(out.json())[0]["status"]=="unknown"
    assert calls==["/v1/operational-state","/v1/operational-feed?from=2026-12-01&to=2026-12-07"]
    state["state_status"]=200
    state["observations"]=[dict(BINDING,assignment_ref=REF,binding_ref=REF,assigned_at="older",status="running",observed_at="2026-12-03")]
    assert rows(c.get("/api/operational-feed").json())[0]["status"]=="unknown"
    state["observations"]=[dict(BINDING,binding_ref="wrong",status="ready",observed_at="2026-12-03T12:00:00Z")]
    assert rows(c.get("/api/operational-feed").json())[0]["status"]=="unknown"
    state["observations"]=[dict(BINDING,binding_ref=REF,status="held_locally",observed_at="2026-12-03T12:00:00Z",stale=True)]
    out=c.get("/api/operational-feed").json()
    row=rows(out)[0]
    assert row["status"]=="held_locally" and row["locked"] and row["stale"]
    assert row["actions"]=={"prepare":True,"open_profile":False}
    assert out["summary"]["statuses"]=={"held_locally":1}
    state["observations"].append(dict(state["observations"][0],status="ready"))
    assert rows(c.get("/api/operational-feed").json())[0]["status"]=="unknown"


def test_current_named_scope_refusal_returns_no_cached_rows(current):
    state,_=current
    c=TestClient(web.app, base_url="http://127.0.0.1:9090")
    assert c.get("/api/operational-feed").status_code==200
    state["state_status"]=403
    denied=c.get("/api/operational-feed")
    assert denied.status_code==403 and "groups" not in denied.json()
    state["state_status"]=404
    state["feed_status"]=409
    assert c.get("/api/operational-feed").status_code==409
    state["feed_status"]=200
    state["feed"]["actor"]["email"]="wrong@example.test"
    assert c.get("/api/operational-feed").status_code==403


def test_desktop_feed_route_unavailable(monkeypatch):
    monkeypatch.delenv("ACL_WEB_USER",raising=False)
    assert TestClient(web.app, base_url="http://127.0.0.1:9090").get("/api/operational-feed").status_code==403


def test_stale_feed_profile_assignment_ref_cannot_start_provider(monkeypatch):
    from src.web import operational_auth as auth
    from src.analysis_agent import account_spend
    monkeypatch.setenv("ACL_WEB_USER",EMAIL)
    grant=auth.Grant(EMAIL,"buyer","Feed account",EMAIL,"1"*64,"101",PROFILE,"folder-test","A")
    async def require(*args):
        assert args==(PROFILE,"folder-test","A")
        return grant
    monkeypatch.setattr(auth,"require_profile",require)
    started=[]
    def open_synthetic(*args):
        started.append(args)
        return True, "Synthetic opened"
    async def execute(current_grant, fn, *args, **kwargs):
        assert current_grant == grant and kwargs == {"projection": False}
        return fn(*args)
    monkeypatch.setattr(auth,"execute",execute)
    monkeypatch.setattr(account_spend,"open_profile_for_automation",open_synthetic)
    c=TestClient(web.app,base_url="http://127.0.0.1:9090")
    outcome=c.post("/mlx-profile-open",headers={"Origin":"http://127.0.0.1:9090"},
                   data={"profile_id":PROFILE,"folder_id":"folder-test","instance":"A","assignment_ref":"2"*64})
    assert outcome.status_code==403 and not started
    allowed=c.post("/mlx-profile-open",headers={"Origin":"http://127.0.0.1:9090"},
                   data={"profile_id":PROFILE,"folder_id":"folder-test","instance":"A","assignment_ref":"1"*64})
    assert allowed.status_code==200 and started==[(PROFILE,"folder-test","A","Feed account")]


def test_reassignment_between_reads_cannot_retain_old_roster_at_actual_web_guard(current):
    from src.web.web_child import WebChildGuard

    state,calls=current
    earlier=deepcopy(state["feed"])
    state["state_status"]=200
    state["observations"]=[dict(BINDING,binding_ref=REF,status="ready",observed_at="2026-12-03T12:00:00Z")]
    # A formerly authorized account is reassigned before the latest authoritative Feed read.
    # The state read may still hold its preceding observation; neither the row nor actions may survive.
    def reassignment():
        state["feed"]=feed_data(accounts=[])
    state["on_state"]=reassignment
    gateway="synthetic-gateway"
    guard=WebChildGuard(web.app,secret=gateway,user=EMAIL)
    client=TestClient(guard,base_url="http://127.0.0.1:9090")
    headers={"x-acl-gateway":gateway,"x-acl-web-user":EMAIL,"x-acl-web-role":"buyer"}
    result=client.get("/api/operational-feed",headers=headers)
    assert result.status_code==200
    assert rows(earlier) and rows(result.json())==[]
    assert result.json()["summary"]["accounts"]==0
    assert "Feed account" not in result.text and PROFILE not in result.text
    assert calls==["/v1/operational-state","/v1/operational-feed?from=&to="]
    # Missing optional state still permits the latest current Feed with Unknown observations.
    state["on_state"]=None
    state["state_status"]=404
    state["feed"]=earlier
    restored=client.get("/api/operational-feed",headers=headers)
    assert restored.status_code==200 and rows(restored.json())[0]["status"]=="unknown"
