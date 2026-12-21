import copy
import secrets

import httpx
import pytest

from src.web import builder_access as shared, operational_auth as auth
from tests.test_acl3369_operational_auth import client_call, scoped, ACCOUNT, EMAIL, ASSIGNMENT


@pytest.mark.parametrize("role", ["admin", "buyer", "team_lead"])
def test_shared_builder(scoped, monkeypatch, role):
    monkeypatch.setenv("WEB_BUILDER_ALL_ACCOUNTS", "1")
    monkeypatch.setenv("WEB_ONBOARDING_HUB", "https://hub.example")
    monkeypatch.setenv("WEB_ONBOARDING_PROOF_KEY", secrets.token_hex(32))
    monkeypatch.setattr(shared.user_accounts, "hub_url", lambda: "https://hub.example")
    scoped["actor"]["role"] = role
    data = copy.deepcopy(scoped)
    scoped["accounts"].clear()
    row = data["accounts"][0]
    row.update(assigned_at="2026-12-19", user_email="other@example.test")

    def get(url, **kwargs):
        assert url == "https://hub.example/v1/builder-scope"
        assert kwargs["headers"]["X-Builder-Proof"]
        return httpx.Response(200, json=data, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", get)
    assert shared.options() == [{"name": ACCOUNT, "ref": ASSIGNMENT}]
    assert shared.select(ASSIGNMENT, "Chile")["ok"]
    prepared = client_call("POST", "/connection/prepare", json={"account": ACCOUNT})
    assert prepared.json()["code"] == "deferred_to_authorized_job"
    assert client_call("POST", "/account-spend/open-profile", data={"account": ACCOUNT}).status_code == 403
    grant = shared.account(ACCOUNT)
    assert grant.builder_only and grant.actor == EMAIL and grant.owner == row["user_email"]
    assert shared.landing_row(ACCOUNT)["_delegated_grant"] == grant
    assert not auth.picker_grants()
    with pytest.raises(auth.Denied):
        auth.account(ACCOUNT)
    report = {"countries": [{"country": "Chile"}]}
    shared.add_to_builder(report, lambda _: "CL")
    assert report["countries"][0]["open_recs"] == {ACCOUNT: []}
    auth.revalidate(grant)
    data["accounts"].append(row)
    with pytest.raises(auth.Denied):
        shared.options()
    data["accounts"].pop()
    row.update(assignment_ref="b"*64, user_email="new@example.test")
    with pytest.raises(auth.Denied):
        auth.revalidate(grant)
    with pytest.raises(auth.Denied):
        shared.select(ASSIGNMENT, "Chile")
    assert client_call("POST", "/connection/prepare", json={"account": ACCOUNT}).status_code == 403
    data["accounts"].clear()
    assert not shared.picker()
    import sys
    monkeypatch.setitem(sys.modules, "httpx", None)
    with pytest.raises(auth.Denied, match="transport is unavailable"):
        shared.options()
    monkeypatch.delenv("WEB_BUILDER_ALL_ACCOUNTS")
    with pytest.raises(auth.Denied):
        shared.options()
