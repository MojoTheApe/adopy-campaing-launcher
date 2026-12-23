"""Synthetic Builder registration checks, no live Hub or provider."""
import asyncio

import httpx
import pytest

from src.web import app as web, builder_onboarding as flow


@pytest.fixture
def picker(monkeypatch):
    calls, rows = [], []
    monkeypatch.setenv("WEB_ONBOARDING_ENV", "isolated")
    monkeypatch.setattr(flow.builder_access, "enabled", lambda: True)
    monkeypatch.setattr(flow.auth, "_named_key", lambda: ("actor@example.test", "fixture"))
    monkeypatch.setattr(flow.builder_access, "options", lambda: rows)
    monkeypatch.setattr(flow, "attest", lambda *args: {"synthetic": True})

    def hub(actor, key, body):
        calls.append(body["action"])
        assert body["builder_country"] == "CL" and "target" not in body
        if "proof" not in body:
            return {"challenge": "test", "target": "owner@example.test"}
        if body["action"] == "confirm":
            return {"assignment_ref": "fresh", "ok": True}
        return {"ref": "a"*64, "target": "owner@example.test", "country": "CL", "account_name": "Synthetic968"}

    def select(ref, country):
        assert (ref, country) == ("fresh", "Chile")
        calls.append("use")
        return {"ok": True}

    monkeypatch.setattr(flow, "_hub", hub)
    monkeypatch.setattr(flow.builder_access, "select", select)

    def send(**extra):
        async def run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app),
                                         base_url="http://127.0.0.1") as client:
                return await client.post("/api/builder/onboard", json={
                    "action": "preview", "country": "Chile", "query": "968", **extra})
        return asyncio.run(run())
    return send, calls, rows


def test_builder_preview_and_confirm(picker):
    send, calls, _ = picker
    ref = send().json()["ref"]
    assert calls == ["preview", "preview"]
    assert send(action="confirm", ref=ref).json() == {"ok": True}
    assert calls[-3:] == ["check", "confirm", "use"]


def test_existing_reused_and_ambiguous_blocked(picker):
    send, calls, rows = picker
    rows.append({"name": "Demo968", "ref": "known"})
    assert send().json() == {"existing": rows[0]}
    rows.append({"name": "Another968", "ref": "two"})
    assert send().status_code == 409
    assert not calls


def test_forged_or_disabled(picker, monkeypatch):
    send, calls, _ = picker
    for data in [{"country": "Chile-other"}, {"target": "other"}, {"proof": {}}, {"action": "confirm"}]:
        assert send(**data).status_code == 400
    monkeypatch.setattr(flow.builder_access, "enabled", lambda: False)
    assert send().status_code == 403
    assert not calls


def test_failure_after_registration_is_explicit(picker, monkeypatch):
    send, calls, _ = picker

    def changed(*args):
        raise flow.auth.Denied(409, "changed")

    monkeypatch.setattr(flow.builder_access, "select", changed)
    res = send(action="confirm", ref="a"*64)
    assert res.status_code == 409
    assert "Registered in Hub" in res.json()["detail"]
    assert calls == ["check", "confirm"]


def test_owner_choice(picker, monkeypatch):
    send, calls, _ = picker
    actor, owner = "actor@example.test", "owner@example.test"
    assert send(owner_choice=owner).status_code == 403
    monkeypatch.setenv("WEB_ONBOARDING_ENV", "acl-qa2428")
    scope = {"actor": {"role": "buyer", "email": actor},
             "users": [{"role": "buyer", "email": owner}]}
    monkeypatch.setattr(flow.auth, "scope", lambda: scope)
    assert send(owner_choice=owner).status_code == 403
    scope["actor"]["role"] = "admin"
    assert send(owner_choice="missing@example.test").status_code == 403
    assert not calls
    assert send(owner_choice=owner).status_code == 200
    scope["users"].clear()
    assert send(action="confirm", ref="a"*64, owner_choice=owner).status_code == 403
