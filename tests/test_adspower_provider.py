"""AdsPower next to Multilogin: identity, the Local API client, opening and Web authorization. No real calls."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
import requests

from src import adspower
from src.adspower import client as api, opening
from src.fb_ads_rpa import profile_lease
from src.fb_api import profile as prof
from src.web import operational_auth as auth
from tests.profile_lease_fakes import fake_profile
from tests.test_acl3369_operational_auth import ACCOUNT, scoped  # noqa: F401 - fixture

PID = "adspower:k1abc23"
RAW = "k1abc23"


class _Http:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return SimpleNamespace(status_code=200, json=lambda: answer)


def ok(data=None):
    return {"code": 0, "msg": "success", "data": data}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ADSPOWER_API_KEY", "secret-key")
    monkeypatch.delenv("ADSPOWER_API_BASE", raising=False)


def _client(*answers):
    http, naps = _Http(*answers), []
    return api.AdsPowerClient(session=http, sleep=naps.append), http, naps


# ── identity ────────────────────────────────────────────────────────────

def test_ids_name_their_provider():
    assert adspower.canonical_id(" AdsPower:K1ABC23 ") == PID and adspower.raw_id(PID) == RAW
    for bad in (RAW, "adspower:", "adspower:a/b", "adspower:../x", fake_profile("x"), None):
        assert adspower.canonical_id(bad) == ""
    assert adspower.binding_matches(PID, "ads") and adspower.binding_matches(fake_profile("x"), "A")
    assert not adspower.binding_matches(PID, "A") and not adspower.binding_matches(fake_profile("x"), "ADS")


# ── client ──────────────────────────────────────────────────────────────

def test_state_reads_the_port_and_keeps_the_key_in_the_header():
    client, http, _ = _client(ok({"status": "Active", "debug_port": "5123"}), ok({"status": "Inactive"}),
                              ok({"status": "Active", "ws": {"selenium": "127.0.0.1:5124"}}))
    assert client.state(PID) == api.ProfileState(True, "5123")
    assert client.state(PID) == api.ProfileState(False)
    assert client.state(PID).port == "5124"
    method, url, kw = http.calls[0]
    assert (method, url) == ("GET", "http://127.0.0.1:50325/api/v2/browser-profile/active")
    assert kw["params"] == {"profile_id": RAW} and "secret-key" not in url
    assert kw["headers"]["Authorization"] == "Bearer secret-key" and kw["allow_redirects"] is False


@pytest.mark.parametrize("base", ["http://example.com:50325", "https://127.0.0.1:50325", "http://127.0.0.1:50325/x",
                                  "http://127.0.0.1", "http://u@127.0.0.1:50325", "http://127.0.0.1:bad"])
def test_the_key_is_never_sent_to_another_address(monkeypatch, base):
    monkeypatch.setenv("ADSPOWER_API_BASE", base)
    with pytest.raises(api.AdsPowerError, match="this computer"):
        _client()


def test_no_key_and_no_app(monkeypatch):
    client, *_ = _client(requests.exceptions.ConnectionError("[WinError 10061] actively refused"))
    with pytest.raises(api.AdsPowerError) as err:
        client.state(PID)
    assert err.value.code == api.NOT_RUNNING
    monkeypatch.delenv("ADSPOWER_API_KEY")
    with pytest.raises(api.AdsPowerError) as err:
        _client()
    assert err.value.code == api.NO_KEY


@pytest.mark.parametrize("lost", [requests.exceptions.ReadTimeout("read timed out"),
                                  requests.exceptions.ConnectionError("10054 connection reset")])
def test_a_lost_answer_is_not_reported_as_app_closed(lost):
    client, *_ = _client(lost)
    with pytest.raises(api.AdsPowerError) as err:
        client.start(PID)
    assert err.value.code == api.TIMEOUT


def test_rate_limit_is_waited_out_and_a_refusal_hides_the_key():
    busy = {"code": -1, "msg": "Too many request per second, please check"}
    client, http, naps = _client(busy, busy, ok({"status": "Inactive"}))
    assert client.state(PID).active is False and len(naps) == 2 and len(http.calls) == 3
    client, http, _ = _client({"code": -1, "msg": "bad key secret-key"})
    with pytest.raises(api.AdsPowerError) as err:
        client.start(PID)
    assert "secret-key" not in str(err.value) and len(http.calls) == 1


@pytest.mark.parametrize("config,expected", [
    ({"proxy_soft": "no_proxy"}, False), ({"proxy_soft": "other", "proxy_host": "h"}, True),
    ({"proxy_soft": "other", "proxy_host": ""}, False), ({"proxy_soft": "brightdata"}, True), ({}, None), (None, None)])
def test_proxy_of_the_exact_profile(config, expected):
    client, *_ = _client(ok({"list": [{"profile_id": RAW, "group_id": "7", "user_proxy_config": config}]}))
    assert client.info(PID).has_proxy is expected


def test_another_profile_in_the_answer_is_not_ours():
    client, *_ = _client(ok({"list": [{"profile_id": "other12", "user_proxy_config": {"proxy_soft": "brightdata"}}]}))
    with pytest.raises(api.AdsPowerError) as err:
        client.info(PID)
    assert err.value.code == api.NOT_FOUND


# ── opening ─────────────────────────────────────────────────────────────

class _App:
    """AdsPower on this computer, in memory."""

    def __init__(self, *, active=False, port="5123", proxy=True, elsewhere=False, start_error=None, opens=True):
        self.active, self.port, self.proxy, self.elsewhere = active, port, proxy, elsewhere
        self.start_error, self.opens, self.calls = start_error, opens, []

    def info(self, pid):
        return SimpleNamespace(has_proxy=self.proxy)

    def state(self, pid):
        return api.ProfileState(self.active, self.port if self.active else "")

    def opened_elsewhere(self, pid):
        return self.elsewhere

    def start(self, pid):
        self.calls.append("start")
        self.active = self.opens
        if self.start_error:
            raise self.start_error
        return self.port

    def stop(self, pid):
        self.calls.append("stop")
        self.active = False


@pytest.fixture
def use(monkeypatch, tmp_path):
    from src.fb_api import launch
    monkeypatch.setattr(launch, "_record", lambda *_: None)
    monkeypatch.setattr(prof, "_wait_for_sync", lambda *_: "")

    def run(app, pid=PID, instance="ADS"):
        return opening.open_adspower(pid, "7", instance, client_factory=lambda: app, sleep=lambda _: None)
    return run


def test_a_closed_profile_is_started_once_and_is_ours(use):
    app = _App()
    got = use(app)
    assert (got.port, got.started_now, got.instance, got.cdp_url) == ("5123", True, "ADS", "http://127.0.0.1:5123")
    assert app.calls == ["start"]


def test_an_open_window_is_attached_to_and_stays_foreign(use):
    app = _App(active=True)
    got = use(app)
    assert got.port == "5123" and not got.started_now and not got.started_by_us and app.calls == []


@pytest.mark.parametrize("app,code", [
    (_App(proxy=False), "profile_no_proxy"), (_App(proxy=None), "profile_no_proxy"),
    (_App(proxy=False, active=True), "profile_no_proxy"), (_App(elsewhere=True), "open_elsewhere"),
    (_App(active=True, port=""), "open_by_hand")])
def test_refusals_start_nothing(use, app, code):
    with pytest.raises(prof.ProfileError) as err:
        use(app)
    assert err.value.code == code and app.calls == []


def test_a_lost_start_answer_looks_and_never_starts_twice(use):
    lost = api.AdsPowerError("late", api.TIMEOUT)
    app = _App(start_error=lost)
    assert use(app).started_now and app.calls == ["start"]
    app = _App(start_error=lost, opens=False)
    with pytest.raises(prof.ProfileError) as err:
        use(app)
    assert err.value.code == "profile_closing" and app.calls == ["start"]


def test_provider_mismatch_and_unknown_lock_key_stop_before_adspower(use, monkeypatch):
    app = _App()
    for pid, instance in ((PID, "A"), (fake_profile("x"), "ADS")):
        with pytest.raises(prof.ProfileError) as err:
            use(app, pid, instance)
        assert err.value.code == "provider_mismatch"

    def refuse(*_a, **_k):
        raise profile_lease.ProfileLeaseError("unknown id.")
    monkeypatch.setattr(profile_lease, "physical_profile_key", refuse)
    with pytest.raises(prof.ProfileError) as err:
        use(app)
    assert err.value.code == "profile_lease" and app.calls == []


def test_open_profile_routes_by_provider_and_never_touches_multilogin(monkeypatch):
    seen = []
    monkeypatch.setattr(opening, "open_adspower", lambda *a, **k: seen.append(a) or "opened")

    def never(*_a, **_k):
        raise AssertionError("Multilogin was asked")
    assert prof.open_profile(PID, "7", "ADS", launcher_factory=never, local_probe=never) == "opened"
    assert seen == [(PID, "7", "ADS")]


def test_stop_closes_through_adspower():
    from src.fb_api import stop_log
    stop_log_calls = []
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(stop_log, "record_stop", stop_log_calls.append)
        app = _App(active=True)
        assert opening.stop_adspower(PID, client_factory=lambda: app, sleep=lambda _: None) == "closed"
        assert opening.stop_adspower(PID, client_factory=lambda: app, sleep=lambda _: None) == "closed"
    assert app.calls == ["stop"] and stop_log_calls == [PID]


# ── lock, map and close ─────────────────────────────────────────────────

def test_one_lock_per_profile_whatever_the_spelling():
    assert profile_lease.physical_profile_key(" AdsPower:K1ABC23 ") == PID
    assert profile_lease.profile_lock(PID) is profile_lease.profile_lock("ADSPOWER:k1abc23")
    with profile_lease.profile_lock(PID):
        profile_lease.require_profile_lease(PID)
    for bad in (RAW, "adspower:", "adspower:../x"):
        with pytest.raises(profile_lease.ProfileLeaseError):
            profile_lease.physical_profile_key(bad)
    with pytest.raises(profile_lease.ProfileLeaseError):
        profile_lease.physical_profile_key(PID, provider="dolphin")


def test_a_profile_with_a_buyer_is_not_opened(use):
    from datetime import timedelta
    from src.web import buyer_holds
    at = buyer_holds.now()
    with profile_lease.profile_lock(PID):
        buyer_holds.put(buyer_holds.Hold(
            profile_key=PID, account="Test", by_email="buyer@example.com", by_role="buyer",
            taken_at=at.isoformat(), expires_at=(at + timedelta(hours=1)).isoformat()))
    app = _App()
    with pytest.raises(buyer_holds.ProfileHeld):
        use(app)
    assert app.calls == []


def test_the_map_keeps_ads_and_still_defaults_unknown_slots(tmp_path):
    from src.meta_campaign_agent.ad_account_map import load_ad_account_map
    path = tmp_path / "map.csv"
    path.write_text("account_name,ad_account_id,multilogin_instance,profile_id\n"
                    f"One,1,ads,{PID}\nTwo,2,B,x\nThree,3,Z,x\nFour,4,,x\n", encoding="utf-8")
    got = load_ad_account_map(path)
    assert [got[n].multilogin_instance for n in ("One", "Two", "Three", "Four")] == ["ADS", "B", "A", "A"]
    assert got["One"].profile_id == PID


def test_close_button_and_closed_proof_ask_adspower_not_multilogin(monkeypatch):
    from src.fb_ads_rpa import browser
    from src.fb_api import warm
    from src.meta_campaign_agent.ad_account_map import AccountMapEntry

    def never(*_a, **_k):
        raise AssertionError("Multilogin was asked")
    monkeypatch.setattr(browser, "MultiloginAttachOnlyProvider", never)
    monkeypatch.setattr(prof, "_default_launcher", never)
    monkeypatch.setattr(opening, "stop_adspower", lambda pid: "closed:" + pid)
    entry = AccountMapEntry(ad_account_id="act_1", multilogin_instance="ADS", profile_id=PID)
    assert browser.stop_profile_on_request(entry, "One") == "closed:" + PID
    app = _App(active=True)
    monkeypatch.setattr(api, "AdsPowerClient", lambda: app)
    assert warm._default_lock_state(PID, "ADS") == "running"
    app.active = False
    assert warm._default_lock_state(PID, "ADS") == "stopped"
    with pytest.raises(RuntimeError, match="only through the AdsPower app"):
        browser._check_buyer_hold(PID, "direct start")


def test_stop_refuses_an_id_that_is_not_adspower():
    with pytest.raises(api.AdsPowerError) as err:
        opening.stop_adspower(fake_profile("x"), client_factory=lambda: _App(active=True))
    assert err.value.code == "provider_mismatch"


# ── Web authorization ───────────────────────────────────────────────────

def test_web_grant_accepts_a_whole_adspower_binding_only(scoped):  # noqa: F811
    row = scoped["accounts"][0]
    row.update(profile_id=PID, multilogin_instance="ADS", folder_id="7")
    grant = auth.profile(PID, "7", "ADS")
    assert (grant.profile_id, grant.instance) == (PID, "ADS")
    with pytest.raises(auth.Denied, match="binding differs"):
        auth.profile(PID, "7", "A")
    row["multilogin_instance"] = "A"
    with pytest.raises(auth.Denied, match="needs review"):
        auth.account(ACCOUNT, projection=False)
    row.update(profile_id=fake_profile(ACCOUNT), multilogin_instance="ADS")
    with pytest.raises(auth.Denied, match="needs review"):
        auth.account(ACCOUNT, projection=False)
