"""Synthetic current-assignment transfer through the Hub feed actions."""
from dataclasses import replace
from types import SimpleNamespace

import pytest
import asyncio
import httpx
from src.web.web_child import WebChildGuard
from src.web import app as web, buyer_holds, feed_handoff as flow, operational_auth as auth
from src.web import profile_ownership as ownership, publish_jobs
from tests.test_acl1819_preflight_browser import browser  # noqa: F401
from tests.test_acl3375_profile_ownership import GRANT, PID, server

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


@pytest.mark.parametrize("row, actions, words", [
    ({"handoff": "server", "actions": {"take": True}}, ["take"], ""),
    ({"handoff": "server", "actions": {"take": True}, "managed_launch": "offline"}, ["take"], "Agent offline"),
    ({"handoff": "server", "actions": {"take": True}, "managed_launch": "attention"}, [], "uncertain"),
    ({"handoff": "server", "actions": {"take": False}}, [], ""),
    ({"handoff": "local", "actions": {"send_back": True}}, ["send_back"], "Reserved for manual use"),
    ({"handoff": "local", "actions": {"send_back": True}, "managed_launch": "opened"}, ["send_back"], "Launch confirmed"),
    ({"handoff": "local", "actions": {}}, [], "Held on a local device"),
    ({"handoff": "receipt", "actions": {"verify": True}}, ["verify"], "Verify return before use"),
    ({"handoff": "attention", "actions": {}}, [], "Do not reopen"),
    ({"actions": {"take": True}}, [], "unavailable"),
])
def test_account_control_buttons(row, actions, words):
    out = flow.slot(row | {"assignment_ref": "ref", "transfer": {"epoch": 3}})
    assert [b["action"] for b in out["buttons"]] == actions and words in out["note"]
    assert not flow.slot(row | {"assignment_ref": "ref"}, available=False)["buttons"]


def test_a_colleague_with_the_profile_is_not_an_error(server, monkeypatch):
    monkeypatch.setenv("ACL_MANUAL_PROFILE_DEVICES", '{"buyer@example.test":"fixture"}')
    monkeypatch.setattr(buyer_holds, "get", lambda _: SimpleNamespace(damaged=False, by_email="colleague@example.test"))
    row = dict(ready=True, account_name=GRANT.account, profile_id=PID, assignment_ref=GRANT.assignment, locked=False,
               user_email=GRANT.actor, actions={"open_profile": True}, transfer={"phase": "local", "epoch": 3})
    flow.annotate(row, {"email": GRANT.actor})
    out = flow.slot(row)
    assert "colleague" in out["note"] and out["buttons"] == [] and row["actions"] == {"open_profile": False}


def test_own_row_of_a_shared_account_decides_the_buttons(monkeypatch):
    from src.web import operational_feed

    def row(email, take):
        return {"account_name": "Shared", "user_email": email, "assignment_ref": email, "handoff": "server",
                "actions": {"take": take}, "transfer": {"epoch": 2}}
    people = [{"accounts": [row("me@example.test", True)]}, {"accounts": [row("a@example.test", False)]}]
    data = {"actor": {"email": "me@example.test"}, "sync": {"state_available": True}, "groups": [{"people": people}]}
    for order in (people, people[::-1]):
        data["groups"] = [{"people": order}]
        monkeypatch.setattr(operational_feed, "read", lambda *a: (200, data))
        (found,) = flow.slots().values()
        assert found["assignment_ref"] == "me@example.test" and found["buttons"][0]["action"] == "take"
    monkeypatch.setattr(operational_feed, "read", lambda *a: (503, {"error": "x"}))
    assert flow.slots() == {}


def test_account_control_moves_the_profile_in_the_browser(browser):
    import json
    from pathlib import Path

    html = (Path(web.__file__).parent / "templates/_buyer_hold.html").read_text(encoding="utf-8")
    html = web.templates.env.from_string(html).render(web_storage_ns=lambda: "web")
    state = {"handoff": "server", "note": "", "assignment_ref": "ref-1", "epoch": 4,
             "buttons": [{"action": "take", "label": "Open on my PC", "managed": True}]}
    sent, page = [], browser.new_page()

    def route(r):
        if r.request.url.endswith("/api/operational-handoff"):
            sent.append(r.request.post_data_json)
            if len(sent) == 1:
                state.update(handoff="local", note="Reserved.", epoch=6,
                             buttons=[{"action": "send_back", "label": "Request return to server"}])
                return r.fulfill(json={"ok": True, "message": "Reserved. Waiting."})
            return r.fulfill(status=409, json={"error": "The transfer changed."})
        if "/api/buyer-holds" in r.request.url:
            return r.fulfill(json={"accounts": {"Doc": {"known": False, "coordinated": True} | state}})
        return r.fulfill(content_type="text/html", body="<body>" + html + '<span class="acl-bh-slot" data-bh-account="Doc"></span>')
    try:
        page.route("**/*", route)
        page.goto("https://acl.test/")
        page.get_by_role("button", name="Open on my PC").click()
        page.get_by_text("Reserved. Waiting.").wait_for()
        page.get_by_role("button", name="Request return to server").click()
        page.get_by_text("The transfer changed.").wait_for()
        assert sent == [{"account": "Doc", "assignment_ref": "ref-1", "action": "take", "epoch": 4, "managed": True},
                        {"account": "Doc", "assignment_ref": "ref-1", "action": "send_back", "epoch": 6}]
        state.pop("handoff")
        page.evaluate("aclBuyerHold.refresh()")
        page.get_by_text("Its status is not confirmed yet").wait_for()
    finally:
        page.close()
