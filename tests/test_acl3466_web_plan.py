"""Web preflight uses the existing read-only plan and a current Hub grant."""
from dataclasses import replace

import pytest

from src.web import operational_auth as auth, plan_cache, publish_api, web_child
from tests.test_acl3369_operational_auth import ACCOUNT, client_call, form, scoped  # noqa: F401


@pytest.mark.parametrize("suffix,fn", [("", "check_plan"), ("/cached", "cached_plan")])
def test_web_plan(scoped, monkeypatch, suffix, fn):
    monkeypatch.setenv("ACL_FB_BACKEND", "api")
    path = "/publish-plan" + suffix
    assert web_child.web_refusal(path, "POST", "buyer") is None
    assert web_child.web_refusal(path, "GET", "admin")[0] == 403
    calls = []

    def read(slots, **kwargs):
        grant = auth.current_grant()
        assert grant.account == kwargs["account_label"] == ACCOUNT
        calls.append(grant)
        return {"dry_run": True, "results": []}

    monkeypatch.setattr(publish_api, fn, read)
    data = dict(form("sample"), dry_run="1")
    assert client_call("POST", path, data=dict(data, dry_run="0")).status_code == 400
    assert client_call("POST", path, data=dict(data, account_label="Unassigned")).status_code == 403
    assert not calls
    assert client_call("POST", path, data=data).status_code == 200
    assert len(calls) == 1
    assert auth.current_grant() is None
    scoped["accounts"].clear()
    assert client_call("POST", path, data=data).status_code == 403
    assert len(calls) == 1


def test_plan_namespace(scoped):
    grant = auth.account(ACCOUNT)

    def keys(g):
        with auth.job_grant(g):
            return (plan_cache.key_for(ACCOUNT, "MX", "101", "digest"),
                    publish_api._plan_flight_key([], ACCOUNT, "MX"))

    first = keys(grant)
    for other in [replace(grant, actor="another@example.test"), replace(grant, assignment="b" * 64)]:
        assert all(a != b for a, b in zip(first, keys(other)))
    with pytest.raises(auth.Denied):
        keys(None)


@pytest.mark.parametrize("route,fn", [("page-forms", "read_forms"), ("page-photos", "read_photos")])
def test_page_read(scoped, monkeypatch, route, fn):
    from src.web import page_forms

    monkeypatch.setenv("ACL_FB_BACKEND", "api")
    path = "/api/" + route
    assert web_child.web_refusal(path, "POST", "buyer") is None
    calls = []

    def read(label, page):
        assert auth.current_grant().account == label == ACCOUNT
        calls.append(page)
        return {"ok": True}

    monkeypatch.setattr(page_forms, fn, read)
    data = {"page_id": "100", "account_label": ACCOUNT}
    assert client_call("POST", path, data=dict(data, account_label="Unassigned")).status_code == 403
    assert client_call("POST", path, data=data).status_code == 200
    assert calls == ["100"]

    def revoke(*args):
        scoped["accounts"].clear()
        return {"ok": True, "value": "private-result"}

    monkeypatch.setattr(page_forms, fn, revoke)
    result = client_call("POST", path, data=data)
    assert result.status_code == 403 and "private-result" not in result.text


def test_copy_checks_both_ends(scoped):
    path = "/api/copy-to-accounts/targets"
    for source, target in [(ACCOUNT, "Unassigned"), ("Unassigned", ACCOUNT)]:
        result = client_call("POST", path, json={"source": source, "targets": [target]})
        assert result.status_code == 403

def test_web_preflight_graph_read_only(scoped, monkeypatch, tmp_path):
    from pathlib import Path
    from config import paths
    from tests.test_acl1761_api_create import ACT, FakeMeta, _draft
    from tests.test_acl1761_plan_check import _read_session

    scoped["accounts"][0].update(canonical_id=ACT.removeprefix("act_"), ad_account_id=ACT)
    amap = Path(paths.get_ad_account_map_path())
    amap.write_text(amap.read_text(encoding="utf8").replace("act_101", ACT), encoding="utf8")
    monkeypatch.setenv("ACL_FB_BACKEND", "api")
    draft = _draft(tmp_path, ads=1)
    draft.account_label = ACCOUNT
    draft.ad_account_id = ACT
    draft.status = "DRAFT"
    monkeypatch.setattr(publish_api, "build_drafts", lambda *args, **kwargs: [draft])
    opened = _read_session(monkeypatch, FakeMeta())
    data = dict(form("test-graph"), dry_run="1", force="1")
    response = client_call("POST", "/publish-plan", data=data)
    assert response.status_code == 200
    result = response.json()
    assert result["dry_run"] and not result["error"], result["error"]
    assert result["results"][0]["success"] and result["results"][0]["dry_run"]
    assert len(opened) == 1 and opened[0].calls and not opened[0].writes

    def cached():
        response = client_call("POST", "/publish-plan/cached", data=dict(data, force="0"))
        assert response.status_code == 200
        return response.json()["results"]

    assert cached()[0]["cached"] is True
    # Use the same process, account and assignment so an actor-only leak is visible.
    first = scoped["actor"]["email"]
    other = "admin@example.test"
    with monkeypatch.context() as second:
        second.setenv("ACL_WEB_USER", other)
        second.setattr(auth, "_named_key", lambda: (other, "synthetic"))
        second.setattr(auth.my_buyers, "_call", lambda *_: (200, {
            "actor": {"email": other, "role": "admin"}, "accounts": scoped["accounts"], "users": [],
        }))
        assert not cached()
        assert client_call("POST", "/publish-plan", data=data).json()["results"][0]["success"]
        assert cached()[0]["cached"] is True
    assert auth.web_child.web_user() == first and cached()[0]["cached"] is True
    scoped["accounts"][0]["assignment_ref"] = "e" * 64
    assert not cached()
    assert len(opened) == 2 and all(not c.writes for c in opened)

def test_copy_only_current_bindings(scoped, monkeypatch):
    from pathlib import Path
    from config import paths
    from tests.test_acl3369_operational_auth import OTHER_PROFILE

    monkeypatch.setenv("ACL_FB_BACKEND", "api")
    row = dict(scoped["accounts"][0], account_name="Other", profile_id=OTHER_PROFILE,
               assignment_ref="f" * 64, canonical_id="999", ad_account_id="act_999")
    scoped["accounts"].append(row)
    amap = Path(paths.get_ad_account_map_path())
    amap.write_text(amap.read_text(encoding="utf8").replace("Unassigned,", "Other,"), encoding="utf8")
    body = {"source": ACCOUNT, "targets": ["Other"]}
    result = client_call("POST", "/api/copy-to-accounts/targets", json=body)
    assert result.status_code == 200 and len(result.json()["targets"]) == 1
    from src.web import copy_to_accounts
    original = copy_to_accounts.describe_targets

    def revoke_source(*args, **kwargs):
        result = original(*args, **kwargs)
        scoped["accounts"][0]["assignment_ref"] = "a" * 64
        return result

    with monkeypatch.context() as during:
        during.setattr(copy_to_accounts, "describe_targets", revoke_source)
        denied = client_call("POST", "/api/copy-to-accounts/targets", json=body)
        assert denied.status_code == 409 and "targets" not in denied.json()
    row["folder_id"] = "different"
    result = client_call("POST", "/api/copy-to-accounts/targets", json=body)
    assert result.status_code in {403, 409}


def test_web_hidden_preference(scoped, tmp_path, monkeypatch):
    from src.web import account_links

    monkeypatch.setattr(account_links, "hidden_path", lambda: tmp_path / "hidden.csv")
    monkeypatch.setattr(account_links, "all_pairs", lambda *_: [])
    account_links.hide_accounts(["Unassigned"])
    path = "/api/available-accounts/hidden"
    assert web_child.web_refusal(path, "POST", "buyer") is None
    for hidden in (True, False):
        assert client_call("POST", path, json={"accounts": [ACCOUNT, "Unassigned"], "hidden": hidden}).status_code == 403
        result = client_call("POST", path, json={"accounts": [ACCOUNT], "hidden": hidden})
        assert result.status_code == 200 and result.json()["hidden_count"] == int(hidden)
        assert "Unassigned" not in result.text
    assert account_links.hidden_accounts() == ["Unassigned"]
