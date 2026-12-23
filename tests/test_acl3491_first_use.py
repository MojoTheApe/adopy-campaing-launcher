"""Synthetic first selection through Hub readback with no local account or report."""
import pytest

from config import paths
from src.web import app, builder_access as shared, builder_onboarding as flow
from tests.test_acl3369_operational_auth import ACCOUNT, ASSIGNMENT, EMAIL, scoped  # noqa: F401


def test_no_local_account_or_country(scoped, monkeypatch, tmp_path):
    path = tmp_path / "empty.csv"
    monkeypatch.setattr(paths, "get_ad_account_map_path", lambda: str(path))
    monkeypatch.setenv("WEB_BUILDER_ALL_ACCOUNTS", "1")
    monkeypatch.setenv("WEB_ONBOARDING_ENV", "synthetic")
    monkeypatch.setattr(shared, "_path", lambda: tmp_path / "pick.json")
    catalog = {}
    monkeypatch.setattr(shared, "_catalog", lambda: catalog)
    monkeypatch.setattr(flow, "attest", lambda *args: {"signed": True})
    row = scoped["accounts"][0]
    grant = shared.auth._grant(scoped, row)
    ref = "a" * 64

    def hub(actor, key, body):
        assert actor == EMAIL and body["builder_country"] == "CL"
        if "proof" not in body:
            return {"target":EMAIL, "key":ACCOUNT, "challenge":"synthetic"}
        if body["action"] == "preview":
            return {"target":EMAIL, "country":"CL", "ref":ref, "meta_suffix":"101",
                    "account_name":ACCOUNT, "profile_id":"never-return"}
        assert body["ref"] == ref
        catalog[shared.auth.account_key(ACCOUNT)] = (grant, row)
        return {"ok":True, "assignment_ref":ASSIGNMENT}

    monkeypatch.setattr(flow, "_hub", hub)

    def send(**extra):
        data = dict(country="Chile", query=ACCOUNT, action="preview")
        return flow.onboard({**data, **extra}, app._COUNTRY_CODES, None, None)

    for extra in ({"query":"https://example.test/?act=101"}, {"ad_account_id":"101"}, {"country":"unknown"}):
        with pytest.raises(flow.auth.Denied):
            send(**extra)
    result = send()
    assert "profile_id" not in result and result["meta_suffix"] == "101"
    assert not path.exists()
    assert send(action="confirm", ref=ref)["ok"]
    report = {"countries":[]}
    shared.add_to_builder(report, app._country_code)
    assert report["countries"][0]["country"] == "Chile"
    assert report["countries"][0]["open_recs"] == {ACCOUNT:[]}
    assert send()["existing"]["ref"] == ASSIGNMENT
    monkeypatch.setattr(shared, "options", lambda: [{"name":ACCOUNT+" - Example", "ref":ASSIGNMENT}])
    assert send(query=ACCOUNT+" - Example")["existing"]["ref"] == ASSIGNMENT
    catalog.clear()
    assert shared.selected() == {}
