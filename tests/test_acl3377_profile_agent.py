"""No network, production or real launcher. Synthetic enrolled workstation only."""
from __future__ import annotations

from types import SimpleNamespace
import hashlib
import json
import sys
import time
from uuid import uuid4

import pytest

from src import profile_agent as agent
from src.web import feed_handoff, profile_ownership, operational_auth, publish_jobs
from tests.test_acl3375_profile_ownership import GRANT, server


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI")
def test_enroll_once_and_selftest(tmp_path,monkeypatch,capsys):
    path=tmp_path/"enrollment"
    values=iter(["https://hub.example.test",GRANT.actor,"fixture"])
    monkeypatch.setattr("builtins.input",lambda _:next(values))
    agent.enroll(path)
    config=json.loads(agent.token_vault.unprotect_bytes(path.read_bytes()))
    assert config["key"].encode() not in path.read_bytes()
    output=capsys.readouterr().out
    assert config["key"] not in output
    assert hashlib.sha256(config["key"].encode()).hexdigest() in output
    with pytest.raises(ValueError):
        agent.enroll(path)
    assert agent.self_test()==0


@pytest.mark.parametrize("origin",["http://demo.test","https://demo.test/x","https://other@demo.test"])
def test_origin_validation(origin):
    with pytest.raises(ValueError):
        agent._identity(origin,GRANT.actor,"device:fixture")


@pytest.fixture
def command():
    identity=agent._identity("https://hub.example.test",GRANT.actor,"device:fixture")
    cmd=dict(id=str(uuid4()),action="open",profile=str(uuid4()),epoch=3)
    grant=dict(identity,**cmd,instance="A",folder="test",receipt=str(uuid4()),until=int(time.time()*1000)+8000)
    calls=[]
    def send(op,**body):
        calls.append(op)
        if op=="poll":
            return {"command":cmd}
        if op=="redeem":
            return grant
        return {"ok":True}
    return identity,cmd,grant,calls,send


@pytest.mark.parametrize("change",[{"device":"device:other"},{"employee":"other@example.test"},
                                   {"epoch":2},{"profile":"wrong"},{"folder":"../x"}])
def test_wrong_or_malformed(command,change):
    identity,cmd,grant,calls,send=command
    grant.update(change)
    with pytest.raises(ValueError):
        agent.step(identity,send,lambda _: pytest.fail("no launch"))
    assert calls==["poll","redeem"]


def test_expired_or_revoked_prevents_start(command):
    identity,cmd,grant,calls,send=command
    provider=lambda _:SimpleNamespace(profile_run_state=lambda p:"stopped",
                                     start_profile=lambda *a,**k:pytest.fail("no launch"))
    grant["until"]=1
    assert agent.step(identity,send,provider)=="failed"
    assert "confirm" not in calls
    grant["until"]=int(time.time()*1000)+10000
    def revoke(op, **body):
        if op=="confirm":
            return {"ok":False}
        return send(op,**body)
    assert agent.step(identity,revoke,provider)=="failed"


def test_ambiguous_closure_never_released(command):
    identity,cmd,grant,calls,send=command
    cmd.update(action="close")
    grant.update(action="close")
    provider=lambda _:SimpleNamespace(profile_run_state=lambda p:"stopped",stop_profile=lambda *a,**k:None)
    assert agent.step(identity,send,provider,gone=lambda _:False)=="failed"


def test_offline_manual_and_explicit_managed_intent(server,monkeypatch):
    monkeypatch.setenv("ACL_MANUAL_PROFILE_DEVICES",json.dumps({GRANT.actor:"fixture"}))
    monkeypatch.setenv("ACL_MANAGED_PROFILE_AGENT","1")
    real=profile_ownership._call
    status={"state":"offline"}
    def observe(grant,op,**kwargs):
        if op=="device":
            return status
        return real(grant,op,**kwargs)
    monkeypatch.setattr(profile_ownership,"_call",observe)
    intents=[]
    def reserve(*args,**kwargs):
        intents.append(profile_ownership._MANAGED.get())
        return 200,{"ownership_epoch":3}
    monkeypatch.setattr(publish_jobs,"take_over",reserve)
    body=dict(action="take",account=GRANT.account,assignment_ref=GRANT.assignment,epoch=1)
    with pytest.raises(operational_auth.Denied):
        feed_handoff.perform(dict(body,managed=True))
    assert not intents
    assert feed_handoff.perform(body)[0]==200
    status["state"]="available"
    assert feed_handoff.perform(dict(body,managed=True))[0]==200
    assert intents==[False,True] and not profile_ownership._MANAGED.get()
