"""Scoped push through the actual streaming endpoint and an offline synthetic feed."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import time

import httpx
import pytest
from fastapi import FastAPI

from src.web import app as web, feed_push as push
from src.web.web_child import WebChildGuard
from src.web_gateway import proxy
from tests.test_acl3098_proxy_stream import _request
from tests.test_acl3370_operational_feed import feed_data


def _run(coro):
    # A shared synchronous Chromium fixture can own the test thread's loop.
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run,coro).result()


@pytest.fixture
def workspace(monkeypatch):
    info = feed_data()
    email = info["actor"]["email"]
    monkeypatch.setenv("ACL_WEB_USER", email)
    monkeypatch.setenv("ACL_FEED_PUSH", "1")
    monkeypatch.setattr(push, "_channel", push.Channel())
    data = {"status":200, "payload":info, "reads":0}
    def read(*args):
        data["reads"] += 1
        return data["status"], deepcopy(data["payload"])
    monkeypatch.setattr(push.operational_feed, "read", read)
    return data


def test_forward_expiration_only_from_verified_identity():
    request = _request()
    request.scope["headers"].append((b"x-acl-access-exp", b"99999"))
    request.state.access_exp = 123
    forwarded = proxy.child_headers(request, port=9000, email="buyer@example.test", role="buyer", secret="test")
    assert [v for k,v in forwarded if k=="x-acl-access-exp"] == ["123"]


@pytest.mark.parametrize("role", ["buyer", "team_lead", "admin"])
def test_coalesced_scoped_invalidation_and_revocation(workspace,monkeypatch,role):
    monkeypatch.setattr(push,"PERIOD",0.02)
    actor = workspace["payload"]["actor"]
    actor["role"] = role
    channel = push._channel
    channel.active = 4
    async def exercise():
        streams = [channel.events(actor["email"],time.time()+10) for _ in range(4)]
        async def receive():
            return await asyncio.gather(*(anext(s) for s in streams))
        assert await receive() == ['id: 1\ndata: {"revision":1}\n\n']*4
        assert await receive() == [": current\n\n"]*4
        workspace["payload"]["groups"].clear()
        assert await receive() == ['id: 2\ndata: {"revision":2}\n\n']*4
        actor["role"] = "buyer" if role != "buyer" else "team_lead"
        assert await receive() == ["event: reset\ndata: {}\n\n"]*4
        for s in streams:
            assert await anext(s,None) is None
        assert workspace["reads"]==4
        workspace["status"]=403
        assert await anext(channel.events(actor["email"],time.time()+5))=="event: reset\ndata: {}\n\n"
        assert await anext(channel.events(actor["email"],time.time()-1),None) is None
    _run(exercise())


def test_gateway_denial_and_reconnect_burst_bounded(workspace,monkeypatch):
    monkeypatch.setattr(push,"MAX_LIFETIME",0.5)
    email=workspace["payload"]["actor"]["email"]
    test_app=FastAPI()
    test_app.get("/events")(web.web_operational_events)
    guarded=WebChildGuard(test_app,secret="fixture",user=email)
    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=guarded),base_url="http://test") as client:
            headers={"x-acl-gateway":"fixture","x-acl-web-user":email}
            assert (await client.get("/events")).status_code==403
            assert (await client.get("/events",headers=headers)).status_code==403
            headers["x-acl-access-exp"]=str(int(time.time())+30)
            results=await asyncio.gather(*(client.get("/events",headers=headers) for _ in range(32)))
            assert sorted(r.status_code for r in results)==[200]*4+[429]*28
            assert all(email not in r.text for r in results)
            assert workspace["reads"]==1 and push._channel.active==0
    _run(exercise())


def test_pending_sample_cannot_outlive_access_or_switch_workspace(workspace,monkeypatch):
    async def exercise():
        channel=push._channel
        user=workspace["payload"]["actor"]["email"]
        async def delayed():
            await asyncio.sleep(0.1)
            return user, "buyer", "revision"
        monkeypatch.setattr(channel,"sample", delayed)
        assert await anext(channel.events(user,time.time()+0.02),None) is None
        assert await anext(channel.events("foreign@example.test",time.time()+30),None) is None
    _run(exercise())


def test_disabled_by_default_no_observer(workspace,monkeypatch):
    monkeypatch.delenv("ACL_FEED_PUSH")
    assert _run(push.open_stream(_request())).status_code==404
    assert workspace["reads"]==0
