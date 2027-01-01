"""ACL-3657: take, return and close read one account under names that differ by spaces or letter case only.

The Hub scope and Multilogin are stand-ins, names are invented; no profile is opened."""
from __future__ import annotations

from dataclasses import replace

import pytest

from src.analysis_agent import account_spend
from src.fb_ads_rpa.profile_lease import profile_lock
from src.meta_campaign_agent.ad_account_map import map_name_for
from src.web import buyer_holds, publish_jobs
from tests.test_acl3369_operational_auth import client_call, scoped  # noqa: F401
from tests.test_acl3635_team_lead import OWN_PROFILE, laptop, lead, own_sibling, post, real_stop  # noqa: F401
from tests.test_company_traffic import env, stats  # noqa: F401

NAMES = [("KLD  B90", "KLD B90"), ("KLD B90", "KLD   B90"), ("kld  b90", "KLD B90")]


def own_account(lead, mapped, hub):  # noqa: F811
    own_sibling(lead, mapped, "Zed5")
    lead["accounts"][-1]["account_name"] = hub


@pytest.mark.parametrize("mapped, hub", NAMES)
def test_a_profile_is_taken_returned_and_found_for_closing(lead, real_stop, mapped, hub):  # noqa: F811
    own_account(lead, mapped, hub)
    assert post("return", hub) == (200, {"ok": True, "held": False})       # nothing held: asks for the account's right
    assert post("take", hub)[0] == 200 and real_stop == [OWN_PROFILE]
    assert post("return", mapped) == (200, {"ok": True, "held": False})
    assert buyer_holds.active() == []
    assert account_spend._entry_for(hub).profile_id == OWN_PROFILE          # what «Close profile» of a warm window uses


@pytest.mark.parametrize("mapped, hub", NAMES)
def test_an_admin_returns_a_colleagues_profile(lead, real_stop, mapped, hub):  # noqa: F811
    own_account(lead, mapped, hub)
    assert post("take", hub)[0] == 200
    hold = buyer_holds.active()[0]
    with buyer_holds.bypass(), profile_lock(hold.profile_key):
        buyer_holds.put(replace(hold, by_email="colleague@example.test"))
    got = client_call("POST", "/api/buyer-holds/return", json={"account": hub}, headers={"x-acl-web-role": "admin"})
    assert (got.status_code, got.json()) == (200, {"ok": True, "held": False})
    assert buyer_holds.active() == []


@pytest.mark.parametrize("other", ["KLD B9", "KLD B900", "KLD B 90"])
def test_another_profile_is_not_returned(lead, real_stop, other):  # noqa: F811
    own_account(lead, "KLD  B90", "KLD B90")
    assert post("take", "KLD B90")[0] == 200
    assert post("return", other)[0] == 403
    assert [h.account for h in buyer_holds.active()] == ["KLD B90"]
    assert account_spend._entry_for(other) is None


def test_rows_that_differ_by_spaces_only_are_not_guessed_at():
    assert map_name_for(["Blue  Sky", "Blue   Sky"], "Blue Sky") == ""
    assert map_name_for(["Blue  Sky", "Blue Sky"], "Blue Sky") == "Blue Sky"
    assert map_name_for(["Blue  Sky", "Blue Skies"], " BLUE SKY ") == "Blue  Sky"


def test_a_kept_window_is_closed_under_a_differently_spaced_name(monkeypatch):
    closed = []
    monkeypatch.setattr(publish_jobs._slots, "kept_labels", lambda: ["Blue  Sky"])
    monkeypatch.setattr(publish_jobs._slots, "release_kept", lambda label: closed.append(("released", label)))
    monkeypatch.setattr(publish_jobs, "_job_profile_key", lambda label, grant: "profile")
    monkeypatch.setattr(publish_jobs, "_stop_idle_profile",
                        lambda label, profile, **kw: closed.append(("stopped", label)) or {"ok": True})
    assert publish_jobs.close_kept_window("blue sky")["ok"]
    assert closed == [("stopped", "Blue  Sky"), ("released", "Blue  Sky")]
    assert publish_jobs.close_kept_window("Blue Skies")["code"] == "not_found"
