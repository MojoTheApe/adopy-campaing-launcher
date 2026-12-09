"""ACL-3106: an advisory, verification or settings page is never a Facebook lock; a real lock still is.

Fixtures only: synthetic addresses, a fake tab list, a fake Graph transport and a temporary hold file.
No Meta, browser, Multilogin or network call is made (an autouse fixture refuses sockets and DNS).
"""
from __future__ import annotations

import socket
from types import SimpleNamespace

import pytest

from src.analysis_agent import account_spend
from src.fb_api import account_blocks as blocks
from src.fb_api import graph
from src.fb_api.graph import Checkpoint, LoggedOut, classify_stop_url, stop_signal
from tests.test_acl1760_api_read import ACCOUNT, D, world  # noqa: F401,E402  (fixture)

KEY = "prof-3106"
LABEL = "TST_PROFILE_A"
ADS_URL = "https://adsmanager.facebook.com/adsmanager/manage/campaigns?act=1"
TWO_FACTOR_SETTINGS = "https://accountscenter.facebook.com/password_and_security/two_factor"
CHECKPOINT_URL = "https://www.facebook.com/checkpoint/1501092823525282/?next=https%3A%2F%2Fwww.facebook.com%2F"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("ACL-3106 tests must not reach the network")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


@pytest.fixture(autouse=True)
def _holds(tmp_path, monkeypatch):
    monkeypatch.setattr(blocks, "_PATH_OVERRIDE", tmp_path / "holds.json")
    blocks._TIMED_META.clear()
    yield
    blocks._TIMED_META.clear()


@pytest.fixture
def events(monkeypatch):
    seen: list[tuple[str, dict]] = []
    monkeypatch.setattr(blocks, "_event", lambda name, **fields: seen.append((name, fields)))
    return seen


# ───────── T1: one table of addresses ─────────

LOCK = [
    ("www.facebook.com", "/checkpoint/1501092823525282/", "checkpoint"),
    ("www.facebook.com", "/checkpoint", "checkpoint"),
    ("m.facebook.com", "/checkpoint/block/", "checkpoint"),
    ("www.facebook.com", "/two_step_verification/authentication/", "checkpoint"),
    ("www.facebook.com", "/two_factor/remember_browser", "checkpoint"),
    ("www.facebook.com", "/hacked-protection/", "checkpoint"),
    ("www.facebook.com", "/hacked-protection/start", "checkpoint"),
    ("business.facebook.com", "/checkpoint/N/", "checkpoint"),
    ("touch.facebook.com", "/checkpoint/1234/", "checkpoint"),
    ("facebook.com", "/checkpoint/", "checkpoint"),
    ("web.facebook.com", "/checkpoint/1/", "checkpoint"),
    ("adsmanager.facebook.com", "/checkpoint/1/", "checkpoint"),
    ("www.facebook.com.", "/checkpoint/1/", "checkpoint"),      # a fully qualified host name
    ("secure.facebook.com", "/checkpoint/1/", "checkpoint"),
    ("free.facebook.com", "/checkpoint/1/", "checkpoint"),
    ("0.facebook.com", "/checkpoint/1/", "checkpoint"),
    ("x.facebook.com", "/two_factor/x", "checkpoint"),
    ("iphone.facebook.com", "/checkpoint/1/", "checkpoint"),
    ("ru-ru.facebook.com", "/checkpoint/1/", "checkpoint"),     # locale hosts serve the whole www site
    ("es-la.facebook.com", "/hacked-protection/start", "checkpoint"),
    ("www.facebook.com", "/login/", "login"),
    ("www.facebook.com", "/recover/initiate", "login"),
    # A logged-out page is a logout on any host (the host rule is for checkpoints only).
    ("accountscenter.facebook.com", "/login/", "login"),
]
ADVISORY = [
    ("accountscenter.facebook.com", "/password_and_security/two_factor", ""),
    ("accountscenter.facebook.com", "/two_factor/", ""),            # this host is never a lock page
    ("www.facebook.com", "/security/2fac/two_factor_setup/", ""),
    ("www.facebook.com", "/settings/security/two_step_verification", ""),
    ("business.facebook.com", "/settings/security/two_factor", ""),
    ("www.facebook.com", "/hacked-protection/details/", ""),
    ("www.facebook.com", "/groups/checkpoint-fans/", ""),
    ("www.facebook.com", "/id/verify/", ""),
    ("www.facebook.com", "/two_factor_setup/", ""),
    ("www.facebook.com", "/settings/two_factor_x/", ""),
    ("adsmanager.facebook.com", "/adsmanager/manage/campaigns", ""),
    ("l.facebook.com", "/checkpoint", ""),                         # the link shim is not a lock page
    ("lm.facebook.com", "/checkpoint/1/", ""),
    ("ru-ru-x.facebook.com", "/checkpoint/1/", ""),               # not a locale host
    ("ru.facebook.com", "/checkpoint/1/", ""),
]
PATH_ONLY = [
    ("", "/checkpoint/1234", "checkpoint"), ("", "/two_step_verification/x", "checkpoint"),
    ("", "/two_factor/x", "checkpoint"), ("", "/hacked-protection/start", "checkpoint"),
    ("", "/hacked-protection/details/", ""), ("", "/password_and_security/two_factor", ""),
    ("", "/security/2fac/two_factor_setup/", ""), ("", "/login.php", "login"), ("", "", ""),
]
TABLE = LOCK + ADVISORY + PATH_ONLY


@pytest.mark.parametrize("host, path, want", TABLE)
def test_classify_stop_url_table(host, path, want):
    assert classify_stop_url(path, host) == want


@pytest.mark.parametrize("host, path, want", LOCK + ADVISORY)
def test_a_full_address_classifies_like_its_host_and_path(host, path, want):
    # Hosts and paths are case-insensitive, as a browser reports them.
    assert classify_stop_url(path.upper(), host.upper()) == want


def test_the_legacy_reading_is_kept_only_to_name_what_changed():
    # The substring rule of the old build; used for the `profile_lock_ignored` telemetry only.
    assert graph._legacy_stop_kind("/password_and_security/two_factor") == "checkpoint"
    assert graph._legacy_stop_kind("/security/2fac/two_factor_setup/") == "checkpoint"
    assert graph._legacy_stop_kind("/hacked-protection/details/") == ""
    assert graph._legacy_stop_kind("/login/") == "login"
    assert graph._legacy_stop_kind("/adsmanager/manage") == ""


# ───────── T2: each rule is load-bearing (mutation guards) ─────────

def test_mutation_dropping_the_checkpoint_rule_loses_a_real_lock():
    assert classify_stop_url("/checkpoint/1234/", "www.facebook.com") == "checkpoint"


def test_mutation_dropping_the_two_factor_rules_loses_a_real_lock():
    assert classify_stop_url("/two_step_verification/authentication/", "www.facebook.com") == "checkpoint"
    assert classify_stop_url("/two_factor/remember_browser", "www.facebook.com") == "checkpoint"


def test_mutation_dropping_the_hacked_protection_rule_loses_a_real_lock():
    assert classify_stop_url("/hacked-protection/start", "www.facebook.com") == "checkpoint"


def test_mutation_widening_the_two_factor_rule_back_to_a_substring_holds_a_settings_page():
    assert classify_stop_url("/security/2fac/two_factor_setup/", "www.facebook.com") == ""
    assert classify_stop_url("/settings/security/two_step_verification", "www.facebook.com") == ""


def test_mutation_dropping_the_details_exemption_holds_the_notice_page():
    assert classify_stop_url("/hacked-protection/details/", "www.facebook.com") == ""


def test_mutation_dropping_the_host_allowlist_holds_a_settings_host():
    assert classify_stop_url("/two_factor/", "accountscenter.facebook.com") == ""
    assert classify_stop_url("/checkpoint", "l.facebook.com") == ""


def test_mutation_putting_the_host_rule_before_the_login_rule_loses_a_logout():
    assert classify_stop_url("/login/", "accountscenter.facebook.com") == "login"


def test_mutation_dropping_the_added_hosts_or_the_locale_rule_loses_a_real_lock():
    for host in ("secure.facebook.com", "free.facebook.com", "0.facebook.com", "x.facebook.com",
                 "iphone.facebook.com", "ru-ru.facebook.com", "de-de.facebook.com"):
        assert classify_stop_url("/checkpoint/1/", host) == "checkpoint", host
    assert graph.is_lock_host("ES-LA.facebook.com.") and not graph.is_lock_host("accountscenter.facebook.com")


def test_mutation_listed_mobile_hosts_still_hold():
    for host in ("touch.facebook.com", "mobile.facebook.com", "d.facebook.com", "mbasic.facebook.com"):
        assert classify_stop_url("/checkpoint/1/", host) == "checkpoint", host


def test_the_owned_tab_identity_check_reads_the_same_rule():
    from src.fb_api.cdp import PageIdentityError, PageTab

    expected = ADS_URL
    with pytest.raises(PageIdentityError) as err:
        PageTab._check_url(CHECKPOINT_URL, expected)
    assert err.value.kind == "checkpoint" and err.value.signal == "www.facebook.com/checkpoint/N"
    # A two-factor SETUP page is not a checkpoint (it is still another page than the owned one).
    with pytest.raises(PageIdentityError) as err:
        PageTab._check_url("https://www.facebook.com/two_factor_setup/", expected)
    assert err.value.kind != "checkpoint"


# ───────── T8: the signal is safe to show and to send ─────────

@pytest.mark.parametrize("url, want", [
    (CHECKPOINT_URL, "www.facebook.com/checkpoint/N"),
    ("https://www.facebook.com/checkpoint/?access_token=EAABsecretsecretsecret#frag", "www.facebook.com/checkpoint"),
    ("https://user:pass@www.facebook.com/two_factor/x", "www.facebook.com/two_factor/x"),
    ("https://WWW.Facebook.com/a/b/c/d/e/f", "www.facebook.com/a/b/c"),
    ("https://www.facebook.com/checkpoint/%E2%9C%93ok%20x/", "www.facebook.com/checkpoint/ok-x"),
    ("https://www.facebook.com/1234567890123/", "www.facebook.com/N"),
    ("", ""), ("not a url", ""),
])
def test_stop_signal_keeps_host_and_three_safe_segments(url, want):
    assert stop_signal(url) == want


def test_stop_signal_from_host_and_path_and_the_length_cap():
    assert stop_signal(host="www.facebook.com", path="/checkpoint/12345/") == "www.facebook.com/checkpoint/N"
    assert stop_signal(host="", path="/two_factor/x?next=1") == "/two_factor/x"
    long = stop_signal("https://www.facebook.com/" + "a" * 500 + "/b/c")
    assert len(long) <= 80 and long.startswith("www.facebook.com/aaa")


def test_stop_signal_survives_the_telemetry_scrub_unchanged():
    from src.fb_api import telemetry as _tm

    sig = stop_signal(CHECKPOINT_URL)
    assert _tm.scrub(sig) == sig == "www.facebook.com/checkpoint/N"


def test_the_hold_the_event_and_the_refusal_carry_only_the_sanitized_signal(events):
    url = "https://www.facebook.com/checkpoint/1501092823525282/?access_token=EAABsecretsecretsecret&id=9876543210"
    assert blocks.note_tab_url(KEY, LABEL, url, "Open profile") is True
    raw = blocks._path().read_text(encoding="utf-8")
    assert '"signal": "www.facebook.com/checkpoint/N"' in raw
    assert "EAAB" not in raw and "9876543210" not in raw and "http" not in raw and "1501092823525282" not in raw
    set_events = [f for n, f in events if n == "profile_block_set"]
    assert set_events and set_events[-1]["signal"] == "www.facebook.com/checkpoint/N"
    msg, code = blocks.refusal(KEY, LABEL, "publish")
    assert "(www.facebook.com/checkpoint/N)" in msg and "EAAB" not in msg and code == "account_blocked"


# ───────── T5 / T5b: Open profile on a healthy profile with an advisory tab ─────────

def _open(monkeypatch, tabs):
    from src.web import warm_api

    monkeypatch.setattr(warm_api, "_local_tabs", lambda label, pid: list(tabs))
    monkeypatch.setattr(warm_api, "_profile_id", lambda label: "pid")
    monkeypatch.setattr(account_spend, "_profile_key", lambda label, *a, **k: KEY)
    monkeypatch.setattr(warm_api, "request_status_read", lambda label: "queued")
    seen: dict = {}
    monkeypatch.setattr(warm_api, "_set_result", lambda job, label, result: seen.update(result))
    with blocks.problem_action("open"):
        warm_api._on_open_result("job", LABEL, {"ok": True})
    return seen


HEALTHY_TABS = [(ADS_URL, "Ads Manager"), (TWO_FACTOR_SETTINGS, "Two-factor authentication")]


def test_open_profile_with_a_two_factor_settings_tab_sets_no_hold(monkeypatch, events):
    from src.web import warm_api

    for _press in range(2):                                  # a repeat press changes nothing
        seen = _open(monkeypatch, HEALTHY_TABS)
        assert seen["locked"] is False and seen["status_read"] == "queued"
        assert not blocks.is_held(KEY)
    ignored = [f for n, f in events if n == "profile_lock_ignored"]
    assert [f["signal"] for f in ignored] == ["accountscenter.facebook.com/password_and_security/two_factor"] * 2
    assert not [n for n, _ in events if n == "profile_block_set"]
    # Publish's own look at the same tabs: no lock seen now, nothing refused.
    with blocks.problem_action("publish"):
        assert warm_api.note_tab_lock(LABEL, action="Publish") is False
        assert blocks.lock_seen_now(KEY) is False
    assert blocks.refusal(KEY, LABEL, "publish") is None


def test_open_profile_on_a_real_checkpoint_tab_still_holds_and_names_the_address(monkeypatch, events):
    from src.web import warm_api

    seen = _open(monkeypatch, [(ADS_URL, "Ads Manager"), (CHECKPOINT_URL, "Facebook")])
    assert seen["locked"] is True
    held = blocks.hold_of(KEY)
    assert held["kind"] == "checkpoint" and held["code"] is None and held["action"] == "Open profile"
    assert held["signal"] == "www.facebook.com/checkpoint/N"
    first_at = held["at"]
    # A second press keeps the first date and the signal.
    _open(monkeypatch, [(CHECKPOINT_URL, "Facebook")])
    held = blocks.hold_of(KEY)
    assert held["at"] == first_at and held["signal"] == "www.facebook.com/checkpoint/N"
    with blocks.problem_action("publish"):
        assert warm_api.note_tab_lock(LABEL, action="Publish") is True and blocks.lock_seen_now(KEY)
    msg, code = blocks.refusal(KEY, LABEL, "publish")
    assert code == "account_blocked"
    assert msg.startswith(f"Facebook security check on {LABEL}, found during Open profile "
                          "(www.facebook.com/checkpoint/N).")


def test_an_existing_hold_without_a_signal_gets_one_on_the_next_look(monkeypatch):
    blocks.note_person_lock(KEY, LABEL, "Open profile")             # an older build: no signal
    assert "signal" not in blocks.hold_of(KEY)
    _open(monkeypatch, [(CHECKPOINT_URL, "Facebook")])
    assert blocks.hold_of(KEY)["signal"] == "www.facebook.com/checkpoint/N"


def test_the_first_signal_of_a_hold_stays_when_the_lock_is_seen_elsewhere(monkeypatch):
    _open(monkeypatch, [(CHECKPOINT_URL, "Facebook")])
    _open(monkeypatch, [("https://www.facebook.com/two_factor/remember_browser", "Facebook")])
    assert blocks.hold_of(KEY)["signal"] == "www.facebook.com/checkpoint/N"
    blocks.note_stop(KEY, LABEL, Checkpoint("c", signal="www.facebook.com/two_factor/x"), "Publish")
    assert blocks.hold_of(KEY)["signal"] == "www.facebook.com/checkpoint/N"


def test_an_old_hold_file_without_a_signal_reads_with_todays_row_text():
    import json
    import time

    blocks._path().write_text(json.dumps({KEY: {"kind": "checkpoint", "code": None, "label": LABEL,
                                               "action": "Open profile", "at": time.time(), "target_id": ""}}),
                              encoding="utf-8")
    assert blocks.view({LABEL: KEY})[LABEL]["reason"] == f"Facebook security check on {LABEL}, found during Open profile."


# ───────── T6: a false hold written by an older build ends on the next look ─────────

def test_a_false_hold_from_the_two_factor_settings_tab_ends_on_the_next_open(monkeypatch, events):
    blocks.note_person_lock(KEY, LABEL, "Open profile", title="Two-factor authentication")
    assert blocks.is_held(KEY) and "signal" not in blocks.hold_of(KEY)
    seen = _open(monkeypatch, HEALTHY_TABS)
    assert seen["locked"] is False and not blocks.is_held(KEY)
    cleared = [f for n, f in events if n == "profile_block_cleared"]
    assert cleared and cleared[-1].get("by") == "tab_clear"


def test_a_graph_hold_is_not_cleared_by_healthy_tabs(monkeypatch):
    assert blocks.note_stop(KEY, LABEL, Checkpoint("synthetic", code=190, subcode=459), "Open profile")
    _open(monkeypatch, HEALTHY_TABS)
    assert blocks.hold_of(KEY)["code"] == 190


# ───────── T10: the tab look never breaks Open ─────────

def test_a_failing_classifier_leaves_open_working(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("synthetic classifier failure")

    monkeypatch.setattr(graph, "classify_stop_url", boom)
    seen = _open(monkeypatch, [(CHECKPOINT_URL, "Facebook")])
    assert seen["locked"] is False and seen["status_read"] == "queued"
    assert not blocks.is_held(KEY)


# ───────── T7: Graph paths keep their stop and say which answer it was ─────────

class _Transport:
    def __init__(self, code, sub, title=""):
        self.err = {"code": code, "error_subcode": sub, "message": "synthetic", "error_user_title": title}

    def request(self, method, path, params):
        return {"status": 400, "headers": {}, "body": {"error": dict(self.err)}}

    def state(self):
        return {"kind": "ads_manager", "has_token": True, "host": "adsmanager.facebook.com",
                "path": "/adsmanager/manage/campaigns"}

    def reacquire(self, timeout=None):
        return self.state()


@pytest.mark.parametrize("sub", [459, 464])
def test_graph_checkpoint_answers_still_stop_and_name_the_answer(sub):
    client = graph.GraphClient(_Transport(190, sub), sleep=lambda s: None, min_interval_s=0.0)
    with pytest.raises(Checkpoint) as err:
        client.get("/me/adaccounts")
    assert err.value.signal == f"Graph 190/{sub}"
    with blocks.problem_action("open"):
        assert blocks.note_stop(KEY, LABEL, err.value)
    held = blocks.hold_of(KEY)
    assert held["code"] == 190 and held["signal"] == f"Graph 190/{sub}"
    msg, _ = blocks.refusal(KEY, LABEL, "publish")
    assert msg.startswith(f"Facebook security check on {LABEL}, found during Open profile (Graph 190/{sub}).")


def test_confirm_this_account_keeps_its_own_words_and_lifts_as_before():
    client = graph.GraphClient(_Transport(31, 3858385), sleep=lambda s: None, min_interval_s=0.0)
    with pytest.raises(graph.AuthRequired) as err:
        client.get("/me/adaccounts")
    assert err.value.signal == "Graph 31/3858385"
    with blocks.problem_action("open"):
        assert blocks.note_stop(KEY, LABEL, err.value)
    msg, _ = blocks.refusal(KEY, LABEL, "publish")
    assert msg.startswith("Meta asks to confirm this account (security check).") and "Graph" not in msg
    assert blocks.lift_auth_hold(KEY, "publish") is True and not blocks.is_held(KEY)


def test_a_page_state_checkpoint_names_the_page():
    class OnCheckpoint(_Transport):
        def state(self):
            return {"kind": "checkpoint", "host": "www.facebook.com", "path": "/checkpoint/12345/"}

    client = graph.GraphClient(OnCheckpoint(190, 1), sleep=lambda s: None, min_interval_s=0.0)
    with pytest.raises(Checkpoint) as err:
        client._check_page()
    assert err.value.signal == "www.facebook.com/checkpoint/N"


def test_a_bare_page_state_without_host_or_path_still_stops():
    class Bare(_Transport):
        def state(self):
            return {"kind": "checkpoint"}

    client = graph.GraphClient(Bare(190, 1), sleep=lambda s: None, min_interval_s=0.0)
    with pytest.raises(Checkpoint) as err:
        client._check_page()
    assert err.value.signal == ""


def test_the_timeout_probe_names_the_browser_address():
    from src.fb_api import token_capture

    tab = SimpleNamespace(browser_url=lambda: CHECKPOINT_URL)
    stop = token_capture.InPageGraph(tab)._timeout_stop(TimeoutError())
    assert isinstance(stop, Checkpoint) and stop.signal == "www.facebook.com/checkpoint/N"
    tab = SimpleNamespace(browser_url=lambda: TWO_FACTOR_SETTINGS)
    stop = token_capture.InPageGraph(tab)._timeout_stop(TimeoutError())
    assert not isinstance(stop, (Checkpoint, LoggedOut))


def test_a_lost_owned_tab_carries_the_signal_of_its_identity_error():
    from src.fb_api import token_capture
    from src.fb_api.cdp import PageIdentityError

    tc = token_capture.InPageGraph(SimpleNamespace())
    stop = tc._stop_connection(PageIdentityError("checkpoint", signal="www.facebook.com/checkpoint/N"))
    assert isinstance(stop, Checkpoint) and stop.signal == "www.facebook.com/checkpoint/N"


def test_a_stop_rebuilt_after_an_unknown_write_keeps_its_signal():
    class OnCheckpoint(_Transport):
        def state(self):
            return {"kind": "checkpoint", "host": "www.facebook.com", "path": "/checkpoint/1/"}

    client = graph.GraphClient(OnCheckpoint(190, 1), sleep=lambda s: None, min_interval_s=0.0, allow_writes=True)
    with pytest.raises(graph.WriteUnknown):
        client._check_page_after_write("/act_1/campaigns")
    assert isinstance(client.stopped, Checkpoint) and client.stopped.signal == "www.facebook.com/checkpoint/N"


# ───────── T9: the sentence names the signal; the old sentence stays without one ─────────

def test_the_checkpoint_sentence_names_the_signal():
    reason, step = blocks.describe("checkpoint", LABEL, "Open profile", None, signal="www.facebook.com/checkpoint/N")
    assert reason == f"Facebook security check on {LABEL}, found during Open profile (www.facebook.com/checkpoint/N)."
    assert step == "Solve the checkpoint in the open profile window, then press Retry."


def test_without_a_signal_the_sentence_is_unchanged():
    reason, _ = blocks.describe("checkpoint", LABEL, "Open profile", None)
    assert reason == f"Facebook security check on {LABEL}, found during Open profile."
    # A machine stop (no address, no Graph answer) and an old hold read from disk keep today's words.
    blocks.note_stop(KEY, LABEL, Checkpoint("the profile is on a Facebook checkpoint"), "Open profile")
    msg, _ = blocks.refusal(KEY, LABEL, "publish")
    assert msg == (f"Facebook security check on {LABEL}, found during Open profile. Solve the checkpoint in the "
                   "open profile window, then press Retry. Nothing was created.")


@pytest.mark.parametrize("kind", ["logged_out", "policy_block", "page_unresponsive", "rate_limited"])
def test_other_kinds_ignore_the_signal(kind):
    assert blocks.describe(kind, LABEL, "Open profile", 368, signal="x/y") == blocks.describe(
        kind, LABEL, "Open profile", 368)


def test_the_row_and_the_publish_panel_name_the_signal(monkeypatch):
    from src.web import publish_jobs

    blocks.note_stop(KEY, LABEL, Checkpoint("c", signal="www.facebook.com/checkpoint/N"), "Open profile")
    row = blocks.view({LABEL: KEY})[LABEL]
    assert row["reason"].endswith("(www.facebook.com/checkpoint/N).")
    pub = SimpleNamespace(stop=Checkpoint("c", signal="Graph 190/459"), problem_kind=lambda: "checkpoint")
    problem = publish_jobs._profile_problem(pub, LABEL)
    assert problem["reason"] == f"Facebook security check on {LABEL}, found during Publish (Graph 190/459)."


def test_a_login_hold_keeps_its_one_text_with_a_signal():
    assert blocks.note_tab_url(KEY, LABEL, "https://www.facebook.com/login/?next=x", "Open profile")
    assert blocks.hold_of(KEY)["signal"] == "www.facebook.com/login"
    msg, _ = blocks.refusal(KEY, LABEL, "publish")
    assert msg == f"{blocks.LOGIN_REASON} {blocks.LOGIN_NEXT}"


def test_the_in_run_halt_names_the_signal(monkeypatch):
    from src.web import publish_api

    reported = []
    monkeypatch.setattr(publish_api._tm, "report_stop", lambda kind, text, extra: reported.append(text))
    monkeypatch.setattr(publish_api, "_start_cooldown", lambda *a, **k: None)
    pub = publish_api.ApiPublisher()
    pub.account_label = LABEL
    with pytest.raises(publish_api.ApiPublishError) as err:
        pub._halt(Checkpoint("the profile is on a Facebook checkpoint", signal="www.facebook.com/checkpoint/N"))
    assert str(err.value).endswith("(www.facebook.com/checkpoint/N)")
    assert reported and reported[0].endswith("(www.facebook.com/checkpoint/N)")
    with pytest.raises(publish_api.ApiPublishError) as err:
        pub._halt(Checkpoint("the profile is on a Facebook checkpoint"))
    assert str(err.value) == f"{LABEL}: Graph API stopped (checkpoint): the profile is on a Facebook checkpoint"


# ───────── round 2 (review R1209R, T1): each fixed path is pinned ─────────

def test_open_profile_with_the_accounts_center_two_factor_tab_sets_no_hold(monkeypatch, events):
    # The host rule decides here: `/two_factor/` is a lock path, but Accounts Center never shows a lock page.
    seen = _open(monkeypatch, [(ADS_URL, "Ads Manager"), ("https://accountscenter.facebook.com/two_factor/", "")])
    assert seen["locked"] is False and not blocks.is_held(KEY)
    assert [f["signal"] for n, f in events if n == "profile_lock_ignored"] == ["accountscenter.facebook.com/two_factor"]


def test_open_profile_on_a_locale_host_checkpoint_still_holds(monkeypatch):
    seen = _open(monkeypatch, [("https://ru-ru.facebook.com/checkpoint/1501092823525282/", "Facebook")])
    assert seen["locked"] is True and blocks.hold_of(KEY)["signal"] == "ru-ru.facebook.com/checkpoint/N"


def test_the_timeout_probe_reads_the_host_too():
    from src.fb_api import token_capture

    tab = SimpleNamespace(browser_url=lambda: "https://accountscenter.facebook.com/two_factor/")
    stop = token_capture.InPageGraph(tab)._timeout_stop(TimeoutError())
    assert isinstance(stop, graph.PageUnresponsive)


def test_a_logout_found_after_an_unknown_write_stays_a_hold():
    class OnLogin(_Transport):
        def state(self):
            return {"kind": "login", "host": "www.facebook.com", "path": "/login/"}

    client = graph.GraphClient(OnLogin(190, 1), sleep=lambda s: None, min_interval_s=0.0, allow_writes=True)
    with pytest.raises(graph.WriteUnknown):
        client._check_page_after_write("/act_1/campaigns")
    stop = client.stopped
    assert isinstance(stop, LoggedOut) and stop.page_seen is True and stop.signal == "www.facebook.com/login"
    assert blocks.note_stop(KEY, LABEL, stop, "Publish") is True


def test_a_rebuilt_graph_stop_keeps_its_code():
    class Transport(_Transport):
        def state(self):
            raise Checkpoint("c", code=190, subcode=459, signal="Graph 190/459")

    client = graph.GraphClient(Transport(190, 1), sleep=lambda s: None, min_interval_s=0.0, allow_writes=True)
    with pytest.raises(graph.WriteUnknown):
        client._check_page_after_write("/act_1/campaigns")
    assert (client.stopped.code, client.stopped.subcode, client.stopped.signal) == (190, 459, "Graph 190/459")


def test_a_token_reacquired_onto_a_bare_checkpoint_state_names_the_graph_answer():
    class Reacquire(_Transport):
        def reacquire(self, timeout=None):
            return {"kind": "checkpoint"}

    client = graph.GraphClient(Reacquire(190, 460), sleep=lambda s: None, min_interval_s=0.0)
    with pytest.raises(Checkpoint) as err:
        client.get("/me/adaccounts")
    assert err.value.signal == "Graph 190/460"


def test_a_token_reacquired_onto_a_checkpoint_page_names_the_page():
    class Reacquire(_Transport):
        def reacquire(self, timeout=None):
            return {"kind": "checkpoint", "host": "www.facebook.com", "path": "/checkpoint/77/"}

    client = graph.GraphClient(Reacquire(190, 460), sleep=lambda s: None, min_interval_s=0.0)
    with pytest.raises(Checkpoint) as err:
        client.get("/me/adaccounts")
    assert err.value.signal == "www.facebook.com/checkpoint/N"


@pytest.mark.parametrize("state, cls, signal", [
    ({"kind": "checkpoint", "host": "www.facebook.com", "path": "/checkpoint/12/"}, Checkpoint,
     "www.facebook.com/checkpoint/N"),
    ({"kind": "login", "host": "www.facebook.com", "path": "/login/"}, LoggedOut, "www.facebook.com/login"),
    ({"kind": "checkpoint"}, Checkpoint, ""),
])
def test_the_one_page_state_stop_builder(state, cls, signal):
    stop = graph.page_state_stop(state)
    assert type(stop) is cls and stop.signal == signal
    assert getattr(stop, "page_seen", True) is True
    assert graph.page_state_stop({"kind": "ads_manager"}) is None and graph.page_state_stop(None) is None


def test_the_cold_read_and_the_cold_publish_use_the_one_builder():
    import inspect

    from src.analysis_agent import account_spend_api
    from src.web import publish_api

    assert "page_state_stop(state)" in inspect.getsource(account_spend_api._open_session)
    assert "page_state_stop(state)" in inspect.getsource(publish_api.ApiPublisher.open)


def test_a_cold_read_on_a_checkpoint_page_names_it_in_the_hold(world):  # noqa: F811
    from src.analysis_agent import account_spend_api as api

    world.page.state_value = {"kind": "checkpoint", "has_token": False, "host": "www.facebook.com",
                              "path": "/checkpoint/1501092823525282/"}
    api.read_via_api(ACCOUNT, D, D)
    held = blocks.hold_of(api._as._profile_key(ACCOUNT))
    assert held["kind"] == "checkpoint" and held["signal"] == "www.facebook.com/checkpoint/N"


def test_the_in_run_halt_does_not_repeat_a_graph_code(monkeypatch):
    from src.web import publish_api

    monkeypatch.setattr(publish_api._tm, "report_stop", lambda *a, **k: None)
    monkeypatch.setattr(publish_api, "_start_cooldown", lambda *a, **k: None)
    pub = publish_api.ApiPublisher()
    pub.account_label = LABEL
    with pytest.raises(publish_api.ApiPublishError) as err:
        pub._halt(Checkpoint("the session is on a Facebook checkpoint (190/459)", code=190, subcode=459,
                             signal="Graph 190/459"))
    assert str(err.value).endswith("checkpoint (190/459)")


def test_recapture_stops_carry_the_page_signal():
    from src.fb_api import token_capture

    assert token_capture._state_signal({"host": "www.facebook.com", "path": "/checkpoint/9/"}) == \
        "www.facebook.com/checkpoint/N"
    assert token_capture._state_signal(None) == ""
