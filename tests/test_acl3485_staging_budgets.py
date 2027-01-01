"""Synthetic Graph transport and isolated operation history only."""
from dataclasses import replace
import asyncio
import json
from types import SimpleNamespace

import pytest

from src.web import staging_budgets as budgets
from tests.test_acl3369_operational_auth import scoped  # noqa: F401
from tests import test_acl1800_campaign_commands as single, test_acl2457_bulk_edit as bulk
from tests.profile_lease_fakes import fake_profile


@pytest.fixture
def env(monkeypatch, tmp_path):
    email = "buyer@example.org"
    grant = budgets.auth.Grant(email, "buyer", single.ACCOUNT, email, "a"*64,
                               single.ACT_DIGITS, "profile", "folder", "A")
    context = [grant]
    monkeypatch.setenv("ACL_WEB_USER", email)
    monkeypatch.setenv("ACL_STAGING_BUDGETS", "1")
    monkeypatch.setenv("ACL_BIND_HOST", "127.0.0.1")
    monkeypatch.setattr(budgets.api, "api_enabled", lambda: True)
    monkeypatch.setattr(budgets.auth, "account", lambda label, **kw: context[0] if label == single.ACCOUNT else None)
    monkeypatch.setattr(budgets, "_bindings", {})
    monkeypatch.setattr(budgets.commands, "_spawn_thread", lambda fn: fn())
    def setup(world):
        monkeypatch.setattr(budgets.api, "open_session", world.open_session)
        monkeypatch.setattr(budgets.commands, "get_store", lambda: world.store)
        return world
    return setup, context


def request():
    return dict(account=single.ACCOUNT, command="set_budget", value="25.50", actor="spoof",
                targets=[single.t("campaign", single.CAMP_CBO)])


def confirm(op):
    return budgets.dispatch("execute", dict(revision_id=op["revision_id"], idempotency_key="key-0000001"))


@pytest.mark.parametrize("role", ["admin", "team_lead", "buyer"])
@pytest.mark.parametrize("mode", ["daily", "lifetime", "bulk"])
def test_budget_round_trip(env, tmp_path, role, mode):
    setup, ctx = env
    ctx[0] = replace(ctx[0], role=role)
    if mode == "bulk":
        w = setup(bulk.World(tmp_path))
        op, code = budgets.dispatch("bulk", dict(account=single.ACCOUNT, campaigns=[bulk.C1, bulk.C2],
                                                 changes={"budget": "25.50"}))
    else:
        w = setup(single.World(tmp_path))
        body = request()
        if mode == "lifetime":
            single._lifetime_world(w)
            body["targets"] = [single.t("campaign", single.CAMP_A), single.t("adset", single.SET_BID)]
        op, code = budgets.dispatch("preview", body)
    assert code == 200 and not w.meta.posts, op
    assert op["actor"] != "spoof"
    confirm(op)
    final, status = budgets.dispatch("status", op)
    assert status == 200 and final["state"] == "Succeeded", final
    assert all(row["saved"] == 2550 for row in final["affected"])
    confirm(op)
    assert len(w.meta.posts) == len(op["affected"])
    assert all(set(params) <= {"daily_budget", "lifetime_budget"} for _, params in w.meta.posts)


@pytest.mark.parametrize("change", ["actor", "owner", "assignment", "role", "profile_id", "canonical_id"])
def test_revoke(env, tmp_path, change):
    setup, ctx = env
    w = setup(single.World(tmp_path))
    op, code = budgets.dispatch("preview", request())
    assert code == 200
    ctx[0] = replace(ctx[0], **{change: "changed"})
    assert confirm(op)[1] == budgets.dispatch("status", op)[1] == 403
    assert not w.meta.posts


def test_not_authorized(env, tmp_path, monkeypatch):
    setup, ctx = env
    w = setup(single.World(tmp_path))
    for change in [dict(account="foreign"), dict(value=-1), dict(value=0)]:
        assert budgets.dispatch("preview", request() | change)[1] == 403
    assert budgets.dispatch("bulk", dict(changes={"budget": 1, "age_min": 23}, account="foreign"))[1] == 403
    ctx[0] = replace(ctx[0], owner="other@example.org")
    assert budgets.dispatch("preview", request())[1] == 403
    assert not w.sessions


def test_revoke_queued(env, tmp_path, monkeypatch):
    setup, ctx = env
    w = setup(single.World(tmp_path))
    work = []
    monkeypatch.setattr(budgets.commands, "_spawn_thread", work.append)
    op, _ = budgets.dispatch("preview", request())
    confirm(op)
    ctx[0] = None
    work[0]()
    assert not w.meta.posts and len(w.sessions) == 1


def test_mixed_account_no_confirmation(env, tmp_path):
    setup, _ = env
    w = setup(bulk.World(tmp_path))
    w.meta.objs[bulk.C2]["account_id"] = "999999"
    op, code = budgets.dispatch("bulk", dict(account=single.ACCOUNT, campaigns=[bulk.C1, bulk.C2],
                                              changes={"budget": "25.50"}))
    assert code >= 400 and "revision_id" not in op
    assert not w.meta.posts and not budgets._bindings


def test_revocation_before_second_post(env, tmp_path, monkeypatch):
    setup, ctx = env
    w = setup(bulk.World(tmp_path))
    op, code = budgets.dispatch("bulk", dict(account=single.ACCOUNT, campaigns=[bulk.C1, bulk.C2],
                                               changes={"budget": "25.50"}))
    assert code == 200
    original = budgets.BudgetClient.post

    def revoke(self, path, params):
        assert budgets.auth.current_grant() == self.grant
        if w.meta.posts:
            ctx[0] = None
        return original(self, path, params)

    monkeypatch.setattr(budgets.BudgetClient, "post", revoke)
    confirm(op)
    assert len(w.meta.posts) == 1
    assert budgets.auth.current_grant() is None


def test_status_command_runs_under_the_same_grant(env, tmp_path):
    """Status, bid and bulk edits use the Desktop runner; a revoked account stops them before the write."""
    setup, ctx = env
    w = setup(single.World(tmp_path))
    body = dict(account=single.ACCOUNT, command="set_status", value="PAUSED", actor="spoof",
                targets=[single.t("campaign", single.CAMP_CBO)])
    op, code = budgets.dispatch("preview", body)
    assert code == 200 and op["actor"] != "spoof" and not w.meta.posts
    kept, ctx[0] = ctx[0], None
    assert confirm(op)[1] == 403 and not w.meta.posts
    ctx[0] = kept
    confirm(op)
    assert len(w.meta.posts) == 1 and w.meta.posts[0][1] == {"status": "PAUSED"}


def test_status_command_stops_between_writes(env, tmp_path, monkeypatch):
    setup, ctx = env
    w = setup(bulk.World(tmp_path))
    op, code = budgets.dispatch("preview", dict(account=single.ACCOUNT, command="set_status", value="ACTIVE",
                                                targets=[single.t("campaign", bulk.C1), single.t("campaign", bulk.C2)]))
    assert code == 200, op
    original = budgets.GrantClient.post

    def revoke(self, *args, **kwargs):
        if w.meta.posts:
            ctx[0] = None
        return original(self, *args, **kwargs)

    monkeypatch.setattr(budgets.GrantClient, "post", revoke)
    confirm(op)
    assert len(w.meta.posts) == 1


def test_backend_guard(env, tmp_path, monkeypatch):
    setup, _ = env
    w = setup(single.World(tmp_path))
    monkeypatch.setattr(budgets.api, "api_enabled", lambda: False)
    assert budgets.dispatch("preview", request())[1] == 409
    assert not w.sessions


@pytest.mark.parametrize("defect", ["outside", "duplicate", "revoked", "stale", "role", "owner"])
def test_endpoint_checks_real_scope_before_graph(scoped, monkeypatch, defect):
    from src.web import app

    monkeypatch.setenv("ACL_STAGING_BUDGETS", "1")
    monkeypatch.setenv("ACL_BIND_HOST", "127.0.0.1")
    monkeypatch.setattr(budgets.api, "api_enabled", lambda: True)
    monkeypatch.setattr(budgets.api, "open_session", lambda *args: pytest.fail("unexpected Graph operation"))
    row = scoped["accounts"][0]
    body = request() | {"account": row["account_name"]}
    if defect == "outside":
        body["account"] = "Unassigned"
    elif defect == "duplicate":
        scoped["accounts"].append(row | {"profile_id": fake_profile("other")})
    elif defect == "revoked":
        scoped["status"] = 403
    elif defect == "stale":
        row["folder_id"] = "changed"
    elif defect == "role":
        scoped["actor"]["role"] = "unknown"
    else:
        row["user_email"] = "someone@example.test"

    async def read():
        return body

    response = asyncio.run(app.campaign_commands_preview(SimpleNamespace(json=read)))
    assert response.status_code in (403, 409)
    assert "error" in json.loads(response.body)


@pytest.mark.parametrize("mode", ["daily", "lifetime", "bulk"])
@pytest.mark.parametrize("change", ["ambiguous_preview", "ambiguous_confirm", "swapped", "missing"])
def test_budget_kind_must_stay_unique_and_match_before_any_write(env, tmp_path, mode, change):
    setup, _ = env
    if mode == "bulk":
        w = setup(bulk.World(tmp_path))
        action, body = "bulk", dict(account=single.ACCOUNT, campaigns=[bulk.C1, bulk.C2],
                                     changes={"budget": "25.50"})
        target = w.meta.objs[bulk.C2]
    else:
        w = setup(single.World(tmp_path))
        action, body = "preview", request()
        target = w.meta.objs[single.CAMP_CBO]
        if mode == "lifetime":
            single._lifetime_world(w)
            body["targets"] = [single.t("campaign", single.CAMP_A), single.t("adset", single.SET_BID)]
            target = w.meta.objs[single.SET_BID]
    field, other = ("daily_budget", "lifetime_budget") if target.get("daily_budget") else ("lifetime_budget", "daily_budget")
    if change == "ambiguous_preview":
        target[other] = target[field]
        assert budgets.dispatch(action, body)[1] == 409
    else:
        op, code = budgets.dispatch(action, body)
        assert code == 200
        if change != "missing":
            target[other] = target[field]
        if change != "ambiguous_confirm":
            del target[field]
        confirm(op)
        assert budgets.dispatch("status", op)[0]["state"] != "Succeeded"
    assert not w.meta.posts


def test_ambiguous_readback_cannot_confirm_save(env, tmp_path, monkeypatch):
    setup, _ = env
    w = setup(single.World(tmp_path))
    op, _ = budgets.dispatch("preview", request())
    original = budgets.BudgetClient.post

    def ambiguous(self, path, params):
        reply = original(self, path, params)
        w.meta.objs[single.CAMP_CBO]["lifetime_budget"] = "2550"
        return reply

    monkeypatch.setattr(budgets.BudgetClient, "post", ambiguous)
    confirm(op)
    final, _ = budgets.dispatch("status", op)
    assert len(w.meta.posts) == 1
    assert final["affected"][0]["result"] == "unknown"
    assert final["state"] != "Succeeded"


def test_one_budget_that_cannot_be_changed_is_named_and_the_rest_is_saved(env, tmp_path, monkeypatch):
    """ACL-3631: the reason stands beside its object, the others are not refused with it."""
    setup, _ = env
    w = setup(single.World(tmp_path))
    done = []
    monkeypatch.setattr(budgets.api, "_refresh_after_write", lambda op, sess: done.append([a["id"] for a in op["affected"]]))
    monkeypatch.setattr(budgets.api, "_refresh_after_release", lambda op: done.append("read again"))
    body = {**request(), "targets": [single.t("campaign", single.CAMP_CBO), single.t("campaign", "999000999")]}
    op, code = budgets.dispatch("preview", body)
    assert code == 200 and [a["id"] for a in op["affected"]] == [single.CAMP_CBO]
    assert op["skipped"][0]["id"] == "999000999" and op["skipped"][0]["reason"]
    confirm(op)
    assert budgets.dispatch("status", op)[0]["state"] == "Succeeded"
    assert [path for path, _ in w.meta.posts] == ["/" + single.CAMP_CBO]
    assert done == [[single.CAMP_CBO], "read again"]                 # the saved list gets the budget, as on the Desktop


def test_nothing_to_change_gives_the_reason_and_nothing_to_confirm(env, tmp_path):
    setup, _ = env
    w = setup(single.World(tmp_path))
    op, code = budgets.dispatch("preview", {**request(), "targets": [single.t("campaign", "999000999")]})
    assert code == 200 and not op["affected"] and op["skipped"] and not budgets._bindings
    assert budgets.dispatch("execute", dict(revision_id=op["revision_id"], idempotency_key="key-0000001"))[1] == 403
    assert not w.meta.posts
