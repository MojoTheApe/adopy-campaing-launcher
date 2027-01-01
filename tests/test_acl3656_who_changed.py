"""ACL-3656: who changed a campaign. The author is the signed-in person the web command journal already keeps.

Invented data only: the journals of the people are files, the gateway and the Hub are the stands of ACL-3634."""
from __future__ import annotations

import json

import pytest

from src.fb_api import commands
from src.web import account_contents as ac, campaign_commands, company_teams, team_accounts, web_child
from src.web_gateway import team_data
from src.web_gateway.children import user_dir
from tests import test_acl1800_campaign_commands as fb
from tests.test_acl3369_operational_auth import scoped  # noqa: F401
from tests.test_acl3635_team_lead import STOP, budgets, execute, lead, meta  # noqa: F401
from tests.test_acl3634_team_accounts import (ADMIN, BUYER, BUYER_ROW, KEYS, LEAD, MATE, MATE_ROW,  # noqa: F401
                                              call, cfg, client, hub)

ACT = BUYER_ROW["ad_account_id"]
NAMES = {LEAD: "Lena Lead", BUYER: "Bo Buyer", MATE: "Mia Mate"}
REF = BUYER_ROW["assignment_ref"]


@pytest.fixture(autouse=True)
def _hub_names(hub, monkeypatch):  # noqa: F811
    scope = type(hub).__call__

    def answer(self, url, key):
        if url.endswith("/v1/company-teams"):
            self.calls.append(url)
            return 200, {"teams": [], "buyers": [{"match": company_teams._match(e), "name": n} for e, n in NAMES.items()]}
        return scope(self, url, key)
    monkeypatch.setattr(type(hub), "__call__", answer)


def did(cfg, who, at, *, actor=None, act=ACT, result="saved", target="1", account="Demo One"):  # noqa: F811
    store = commands.OperationStore(user_dir(cfg, who) / team_data.HISTORY_FILE, clock=lambda: 0)
    op = {"op_id": f"op_{len(at)}_{team_data.holder_of(who)}_{at}", "state": "Succeeded", "command": "set_status", "value": "PAUSED",
          "account": account, "act": f"act_{act}", "actor": who if actor is None else actor,
          "created_at": at, "summary": "1 to change (status)", "message": "",
          "affected": [{"id": target, "level": "campaign", "field": "status", "result": result}]}
    store.save(op)


def signed_in(monkeypatch, client, who):  # noqa: F811
    """This process is the web child of `who`; its gateway calls go to the stand."""
    monkeypatch.setenv(web_child.USER_ENV, who)
    monkeypatch.setattr(team_accounts, "call", lambda path, body: call(client, path, who, body))
    monkeypatch.setattr(campaign_commands._cmd, "get_store",
                        lambda: commands.OperationStore(user_dir(cfg_of[0], who) / team_data.HISTORY_FILE))


cfg_of: list = []


@pytest.fixture(autouse=True)
def _cfg(cfg):  # noqa: F811
    cfg_of[:] = [cfg]


def history(ref=REF):
    data, code = campaign_commands.account_history("Demo One", assignment_ref=ref)
    assert code == 200
    return data["entries"]


def rows():
    item = lambda key, parent, oid: {"key": key, "parent": parent, "id": oid}  # noqa: E731
    return [item("c", None, "1")], [item("s", "c", "2")], [item("a", "s", "3")]


def marked(which):
    campaigns, adsets, ads = rows()
    ac._mark_changes(campaigns, adsets, ads, which)
    return [row.get("changed") for row in (*campaigns, *adsets, *ads)]


def test_the_buyer_sees_the_leads_name_and_time(cfg, client, monkeypatch):  # noqa: F811
    did(cfg, LEAD, "2027-01-01T10:00:00Z")
    signed_in(monkeypatch, client, BUYER)
    [entry] = history()
    assert (entry["by"], entry["created_at"], entry["summary"]) == ("Lena Lead", "2027-01-01T10:00:00Z",
                                                                  "1 to change (status)")
    assert LEAD not in str(entry)
    by_lead = {"by": "Lena Lead", "at": "2027-01-01T10:00:00Z"}
    assert marked({"account": "Demo One"}) == [by_lead, None, None]


def test_a_change_below_a_campaign_names_its_row_too(cfg, client, monkeypatch):  # noqa: F811
    did(cfg, LEAD, "2027-01-01T10:00:00Z", target="3")
    signed_in(monkeypatch, client, BUYER)
    assert [bool(c) for c in marked({"account": "Demo One"})] == [True, True, True]


def test_the_own_last_change_has_no_name(cfg, client, monkeypatch):  # noqa: F811
    did(cfg, LEAD, "2027-01-01T10:00:00Z")
    did(cfg, BUYER, "2027-01-01T11:00:00Z")
    signed_in(monkeypatch, client, BUYER)
    assert marked({"account": "Demo One"}) == [None, None, None]
    assert [e.get("by") for e in history()] == [None, "Lena Lead"]


def test_an_unconfirmed_change_does_not_name_the_row(cfg, client, monkeypatch):  # noqa: F811
    did(cfg, LEAD, "2027-01-01T10:00:00Z", result="refused")
    signed_in(monkeypatch, client, BUYER)
    assert marked({"account": "Demo One"}) == [None, None, None]


@pytest.mark.parametrize("actor", ["Some label", "unlabelled", "", "somebody@else.test"])
def test_a_change_without_a_recorded_author_has_no_name(cfg, client, monkeypatch, actor):  # noqa: F811
    did(cfg, LEAD, "2027-01-01T10:00:00Z", actor=actor)
    signed_in(monkeypatch, client, BUYER)
    [entry] = history()
    assert entry["by"] == ""
    assert marked({"account": "Demo One"}) == [None, None, None]


def test_only_the_history_of_a_visible_account_is_given(cfg, client, monkeypatch):  # noqa: F811
    did(cfg, LEAD, "2027-01-01T10:00:00Z")
    status, data = call(client, "/team/changes", MATE, {"assignment_ref": REF})
    assert status == 403 and "changes" not in data
    assert call(client, "/team/changes", MATE, {"account": "Demo One"})[1]["changes"] == []
    # another ad account under the same people is not this one
    assert call(client, "/team/changes", MATE, {"assignment_ref": MATE_ROW["assignment_ref"]})[1]["changes"] == []
    status, data = call(client, "/team/changes", LEAD, {"assignment_ref": REF})
    assert status == 200 and len(data["changes"]) == 1 and data["changes"][0]["name"] == ""   # the lead's own


def test_an_admin_outside_the_list_of_names_is_named_by_the_signed_in_mail(cfg, client):  # noqa: F811
    did(cfg, ADMIN, "2027-01-01T10:00:00Z")
    [change] = call(client, "/team/changes", BUYER, {"assignment_ref": REF})[1]["changes"]
    assert change["name"] == ADMIN.split("@")[0]


def test_an_older_gateway_leaves_only_the_own_history(cfg, client, monkeypatch):  # noqa: F811
    did(cfg, LEAD, "2027-01-01T10:00:00Z")
    did(cfg, BUYER, "2027-01-01T09:00:00Z")
    signed_in(monkeypatch, client, BUYER)
    monkeypatch.setattr(team_accounts, "call", lambda path, body: (503, {"ok": False, "error": "Not Found"}))
    data, _ = campaign_commands.account_history("Demo One", assignment_ref=REF)
    assert [e["created_at"] for e in data["entries"]] == ["2027-01-01T09:00:00Z"] and data["others_unread"] is True
    assert marked({"account": "Demo One"}) == [None, None, None]


def test_a_lead_does_not_see_the_owner_named_in_a_row_but_does_in_history(cfg, client, monkeypatch):  # noqa: F811
    did(cfg, BUYER, "2027-01-01T10:00:00Z")
    signed_in(monkeypatch, client, LEAD)
    assert marked({"assignment_ref": REF}) == [None, None, None]
    assert [e["by"] for e in history()] == ["Bo Buyer"]


def test_an_assignment_that_is_not_ready_gives_nothing(cfg, client, hub):  # noqa: F811
    did(cfg, LEAD, "2027-01-01T10:00:00Z")
    hub.rows[0]["ready"] = False
    status, data = call(client, "/team/changes", BUYER, {"assignment_ref": REF})
    assert status == 403 and "changes" not in data
    assert call(client, "/team/changes", BUYER, {"account": "Demo One"})[1]["changes"] == []


def test_a_large_command_does_not_hide_an_earlier_one(cfg, client):  # noqa: F811
    """Every step of a command writes the whole record again, so one command can take megabytes of the journal."""
    did(cfg, LEAD, "2027-01-01T10:00:00Z")
    path = user_dir(cfg, LEAD) / team_data.HISTORY_FILE
    large = {"op_id": "op_large", "state": "Running", "act": f"act_{ACT}", "actor": LEAD,
             "created_at": "2027-01-01T11:00:00Z", "affected": [], "message": "x" * 60_000}
    with path.open("ab") as fh:
        for state in ["Running"] * 100 + ["Succeeded"]:
            fh.write((json.dumps({**large, "state": state}) + "\n").encode())
        fh.write(f'{{"op_id": "op_large", "act": "act_{ACT}", "state": "Fai'.encode() + b"\xd0")   # half written
    got = call(client, "/team/changes", BUYER, {"assignment_ref": REF})[1]["changes"]
    assert [(c["created_at"], c["state"]) for c in got] == [
        ("2027-01-01T11:00:00Z", "Succeeded"), ("2027-01-01T10:00:00Z", "Succeeded")]


@pytest.mark.parametrize("confirm_first", [False, True])
def test_the_real_web_command_names_who_confirmed_last(cfg, client, hub, meta, monkeypatch, confirm_first):  # noqa: F811
    """The journal is the one the web command writes itself. A lead previews, the account's buyer changes, the lead
    confirms: the lead is the last. Here MATE is the buyer; the lead is the web user of the command stand."""
    lead_mail = web_child.web_user()
    assert lead_mail != MATE
    ticks = iter(range(1_800_000_000, 1_800_001_000, 10))
    store = commands.OperationStore(user_dir(cfg, lead_mail) / team_data.HISTORY_FILE, clock=lambda: next(ticks))
    monkeypatch.setattr(budgets.commands, "get_store", lambda: store)
    op, code = budgets.dispatch("preview", STOP)
    assert code == 200, op
    hub.rows[1].update(ad_account_id=fb.ACT_DIGITS, canonical_id=fb.ACT_DIGITS)
    between = commands.OperationStore.now_iso(1_800_000_000 + (500 if confirm_first else 5))
    did(cfg, MATE, between, act=fb.ACT_DIGITS, target=fb.CAMP_CBO)
    execute(op)
    signed_in(monkeypatch, client, MATE)
    campaigns = [{"key": "c", "parent": None, "id": fb.CAMP_CBO}]
    ac._mark_changes(campaigns, [], [], {"account": MATE_ROW["account_name"]})
    assert ("changed" in campaigns[0]) is not confirm_first
    if not confirm_first:
        assert campaigns[0]["changed"]["at"] > op["created_at"]
