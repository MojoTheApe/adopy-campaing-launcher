"""ACL-3631: what the server gives the opened own account, and what it refuses. Invented data only."""
from __future__ import annotations

import pytest

from src.fb_api import commands
from src.web import account_contents as ac, staging_budgets
from tests.test_acl3369_operational_auth import scoped  # noqa: F401
from tests.test_acl3555_home_actions import adset, world  # noqa: F401
from tests.test_acl3628_account_contents import ad, campaign, ok, own_list
from tests.test_company_traffic import env, stats  # noqa: F401


@pytest.fixture(autouse=True)
def _no_kept_history():
    ac.forget()
    yield
    ac.forget()


def test_saved_items_carry_the_account_of_their_commands_and_the_goal_they_are_judged_by(world):  # noqa: F811
    own_list(world, adset(daily=4000), campaigns=[campaign(daily=9000)], ads=[ad("101", "1_a")])
    data = ok()
    saved = [x for level in ("campaigns", "adsets", "ads") for x in data[level] if x["id"]]
    assert saved and {x["account"] for x in saved} == {"AccA"}
    for level in ("campaigns", "adsets", "ads"):
        for x in data[level]:
            assert (x["goal"] is None) == (x["vs_goal_pct"] is None), x


@pytest.mark.parametrize("command, value, level", [
    ("set_status", "PAUSED", "campaign"), ("set_status", "ACTIVE", "adset"), ("set_status", "PAUSED", "ad"),
    ("set_budget", "60", "campaign"), ("set_budget", "60", "adset"), ("set_bid", "4", "adset")])
def test_a_buyers_command_for_another_persons_account_is_refused_and_nothing_changes(
        scoped, monkeypatch, command, value, level):  # noqa: F811
    opened = []
    monkeypatch.setattr(staging_budgets.api, "open_session", lambda *a, **k: opened.append(a))
    monkeypatch.setattr(staging_budgets.api, "_guard", lambda: None)
    before = commands.get_store().history()
    for account in ("Unassigned", "Somebody else"):
        data, code = staging_budgets.dispatch("preview", {
            "account": account, "command": command, "value": value, "actor": scoped["actor"]["email"],
            "targets": [{"level": level, "id": "1234567"}]})
        assert code == 403 and "revision_id" not in data, data
    assert staging_budgets.dispatch("execute", {"revision_id": "rev_" + "0" * 20, "idempotency_key": "key-0000001"})[1] == 403
    assert commands.get_store().history() == before == [] and not commands.get_store()._ops
    assert opened == []
