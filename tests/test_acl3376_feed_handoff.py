"""Synthetic current-assignment transfer through the Feed."""
from dataclasses import replace
from types import SimpleNamespace

import pytest
import asyncio
import httpx
from src.web.web_child import WebChildGuard
from src.web import app as web, buyer_holds, feed_handoff as flow, operational_auth as auth
from src.web import profile_ownership as ownership, publish_jobs
from tests.test_acl3375_profile_ownership import GRANT, PID, server
from tests.test_acl3370_operational_feed_browser import browser, opened, payload

URL = "/api/operational-handoff"
BODY = dict(action="take", epoch=1, account=GRANT.account, assignment_ref=GRANT.assignment)


def test_manual_owner_only(server, monkeypatch):
    guard = WebChildGuard(web.app, secret="synthetic-gateway", user=GRANT.actor)
    headers = {"x-acl-gateway":"synthetic-gateway", "x-acl-web-user":GRANT.actor,
               "x-acl-web-role":"buyer", "Origin":"http://127.0.0.1:9090"}
    async def request(body):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=guard),
                                     base_url="http://127.0.0.1:9090") as client:
            return await client.post(URL,json=body,headers=headers)
    def post(body):
        return asyncio.run(request(body))
    assert post(dict(BODY,confirmed_closed=True)).status_code == 400
    assert post(BODY).status_code == 409
    monkeypatch.setenv("ACL_MANUAL_PROFILE_DEVICES", '{"buyer@example.test":"fixture"}')
    assert post(dict(BODY,epoch=2)).status_code == 409
    assert post(dict(BODY,assignment_ref="other")).status_code == 403
    def take(account, **data):
        assert data["trusted_device_owner"] == "device:fixture" and auth.current_grant() == GRANT
        return 200, {"ownership_epoch": 3}
    monkeypatch.setattr(publish_jobs,"take_over",take)
    assert post(BODY).status_code == 200
    for role in ("admin","team_lead","buyer"):
        grant = replace(GRANT,actor="other@example.test",role=role)
        monkeypatch.setattr(auth,"account",lambda *a,**k:grant)
        assert post(BODY).status_code == 403


def test_transfer_recheck_and_return(server,monkeypatch):
    state, calls = server
    monkeypatch.setenv("ACL_MANUAL_PROFILE_DEVICES", '{"buyer@example.test":"fixture"}')
    monkeypatch.setattr(buyer_holds,"get",lambda _:SimpleNamespace(damaged=False,by_email=GRANT.owner))
    def view():
        row = dict(ready=True, account_name=GRANT.account, profile_id=PID, assignment_ref=GRANT.assignment,
                   user_email=GRANT.actor, actions={"open_profile":True}, transfer={"phase":"local","epoch":3})
        flow.annotate(row,{"email":GRANT.actor})
        return row
    state.update(owner="device:other",epoch=3)
    assert view()["handoff"]=="attention"
    state.update(owner="device:fixture")
    assert view()["actions"]=={"open_profile":False,"send_back":True}
    with pytest.raises(auth.Denied):
        flow.perform(dict(BODY,action="verify",epoch=3))
    original=ownership._call
    def transport(grant,op,**kwargs):
        if op=="begin":
            assert kwargs==dict(owner="device:fixture",target="server:fixture",epoch=3)
            state.update(phase="closing",epoch=4,target="server:fixture")
            return state
        return original(grant,op,**kwargs)
    monkeypatch.setattr(ownership,"_call",transport)
    assert flow.perform(dict(BODY,action="send_back",epoch=3))[0]==200
    assert state["phase"]=="closing"
    with pytest.raises(auth.Denied):
        flow.perform(dict(BODY,action="verify",epoch=4))


def test_manual_progress_browser(browser):
    data=payload("buyer")
    row=data["groups"][0]["people"][0]["accounts"][0]
    row.update(handoff="server",transfer={"epoch":1})
    row["actions"]["take"]=True
    context,page,state,calls,errors=opened(browser,390,data)
    try:
        def transfer(route):
            body=route.request.post_data_json
            calls.append(body["action"])
            assert set(body)=={"assignment_ref","account","epoch","action"}
            row["actions"]={"open_profile":False,"prepare":True}
            if body["action"]=="take":
                row.update(handoff="local",transfer={"epoch":3},status="held_locally")
                row["actions"]["send_back"]=True
            else:
                row.update(handoff="returning",transfer={"epoch":4},status="verifying")
            route.fulfill(json={"ok":True})
        page.route("**/api/operational-handoff",transfer)
        page.locator('[data-opf-action="take"]').click()
        page.locator('[data-opf-action="send_back"]').click()
        page.get_by_text("Waiting for trusted",exact=False).wait_for()
        assert page.locator('[data-opf-action="open_profile"]').is_disabled()
        assert not errors and calls == ["take","send_back"]
    finally:
        context.close()
