"""ACL-3498: the Web Builder offers the person's own scope and nothing else."""
import pytest

from src.web import builder_access as shared, operational_auth as auth
from tests.test_acl3369_operational_auth import client_call, scoped, ACCOUNT, EMAIL, ASSIGNMENT  # noqa: F401


@pytest.mark.parametrize("role,owner", [("buyer", EMAIL), ("team_lead", "member@example.test"),
                                        ("admin", "other@example.test")])
def test_builder_follows_the_scope(scoped, monkeypatch, role, owner):
    # The former cross-team switch no longer widens anything.
    monkeypatch.setenv("WEB_BUILDER_ALL_ACCOUNTS", "1")
    row = scoped["accounts"][0]
    scoped["actor"]["role"] = role
    row["user_email"] = owner
    assert shared.options() == [{"name": ACCOUNT, "ref": ASSIGNMENT}]
    assert shared.select(ASSIGNMENT, "Chile")["ok"]
    grant = shared.account(ACCOUNT)
    assert grant.actor == EMAIL and grant.owner == owner and not grant.builder_only
    auth.revalidate(grant)
    report = {"countries": [{"country": "Chile"}]}
    shared.add_to_builder(report, lambda _: "CL")
    assert report["countries"][0]["open_recs"] == {ACCOUNT: []}
    assert client_call("POST", "/connection/prepare", json={"account": "Unassigned"}).status_code == 403


def test_selected_account_leaves_the_builder_with_the_assignment(scoped):
    assert shared.select(ASSIGNMENT, "Chile")["ok"]
    grant = shared.account(ACCOUNT)
    scoped["accounts"][0]["assignment_ref"] = "b" * 64
    with pytest.raises(auth.Denied):
        auth.revalidate(grant)
    with pytest.raises(auth.Denied):
        shared.select(ASSIGNMENT, "Chile")
    scoped["accounts"].clear()
    assert not shared.picker() and shared.options() == []
    assert client_call("POST", "/connection/prepare", json={"account": ACCOUNT}).status_code == 403


def test_unfinished_account_is_not_offered(scoped):
    scoped["accounts"][0].update(ready=False, preparable=True, ad_account_id="", canonical_id=None)
    assert shared.options() == []
    with pytest.raises(auth.Denied):
        auth.account(ACCOUNT)
