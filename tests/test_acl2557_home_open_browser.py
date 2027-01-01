"""ACL-2557: «Open» of an own account in a real browser: progress, refusals, redraw. ACL-3636: in Company traffic.

The whole page with its real scripts; the server is routes of the test. No Meta, no Multilogin, no network.
"""
from __future__ import annotations

from urllib.parse import urlparse

import pytest
from playwright.sync_api import expect

from tests.test_acl3630_account_actions_browser import acts, feed, line, open_country, press  # noqa: F401
from tests.test_builder_duplicate_buttons import browser  # noqa: F401

ACC, ACC2 = "Demo_AM02", "Demo_AM06"          # both have a profile and are closed
COUNTRY, COUNTRY2 = "Colombia", "Mexico"
NOPROF = "Demo_AM05"                          # in Peru


class Server:
    """What the Open operations answer; the rest is the stand of ACL-3630."""

    def __init__(self):
        self.posts = []
        self.jobs = []            # answers of the job poll in turn; the last one repeats
        self.jobs_by_acc = {}     # ACL-2870: account -> its own answers; job_id = "j-<account>"
        self.post_reply = None    # (status, body) instead of a job
        self.queue = [{"running": False, "queued": []}]   # answers of /account-refresh/state in turn
        self.map_gets = 0
        self.after = None         # account -> state of the map after the read
        self.available = True

    def pop(self, seq):
        return seq.pop(0) if len(seq) > 1 else seq[0]

    def serve(self, served):
        inner = served.route
        served.available = self.available

        def route(r):
            path = urlparse(r.request.url).path
            if path == "/warm/open":
                self.posts.append(r.request.post_data_json)
                if self.jobs_by_acc:
                    return r.fulfill(json={"job_id": "j-" + self.posts[-1]["accounts"][0]})
                if self.post_reply:
                    return r.fulfill(status=self.post_reply[0], json=self.post_reply[1])
                return r.fulfill(json={"job_id": "j1"})
            if path.startswith("/warm/job/"):
                if self.jobs_by_acc:
                    return r.fulfill(json=self.pop(self.jobs_by_acc[path.split("/warm/job/j-", 1)[1]]))
                return r.fulfill(json=self.pop(self.jobs))
            if path == "/account-refresh/state":
                return r.fulfill(json=self.pop(self.queue))
            if path == "/account-map":
                self.map_gets += 1
            return inner(r)

        served.route = route


@pytest.fixture
def rig(feed):
    srv = Server()

    def adjust(view):
        for country in view["countries"]:
            for row in country.get("rows") or []:
                if srv.map_gets:                              # a map asked for after Open carries a newer read
                    row["state"] = {**row["state"], "read_at": f"2026-12-31T00:00:{srv.map_gets:02d}"}
                    if srv.after and row["account"] in srv.after:
                        row["state"]["key"] = srv.after[row["account"]]
        return view

    def make(width=1440):
        page = feed(width=width, adjust=adjust, setup=srv.serve, available=srv.available)
        for country in (COUNTRY, COUNTRY2):
            open_country(page, country)
        return page

    return srv, make


def button(pg, acc=ACC):
    return pg.locator(f'#ct-body [data-aov-open="{acc}"]')


def message(pg, acc=ACC):
    return pg.locator(f'#ct-body .ct-openw:has([data-aov-open="{acc}"]) .aov-open-msg')


def state_text(pg, acc=ACC, country=COUNTRY):
    return line(pg, acc, country).locator("td.ct-owner .ct-state").inner_text()


def test_only_accounts_with_a_profile_get_the_button(rig):
    srv, make = rig
    pg = make()
    open_country(pg, "Peru")
    expect(button(pg)).to_be_visible()
    expect(line(pg, NOPROF, "Peru")).to_have_count(1)
    expect(button(pg, NOPROF)).to_have_count(0)
    assert srv.posts == []                                    # nothing is opened by itself
    assert not pg.errors


def test_button_stays_hidden_without_the_api(rig):
    srv, make = rig
    srv.available = False
    pg = make()
    pg.wait_for_timeout(400)
    assert pg.locator("#ct-body [data-aov-open]:visible").count() == 0


def test_open_shows_progress_ignores_second_click_and_repaints_the_row(rig):
    srv, make = rig
    srv.jobs = [{"state": "running", "results": {ACC: {"state": "waiting"}}},
                {"state": "done", "results": {ACC: {"state": "ok", "ok": True, "status_read": "queued"}}}]
    srv.queue = [{"running": True, "queued": [{"account": ACC, "trigger": "open"}]}, {"running": False, "queued": []}]
    srv.after = {ACC: "issue"}
    pg = make()
    assert "Issue" not in state_text(pg)
    button(pg).click()
    expect(button(pg)).to_have_text("Opening…")
    expect(button(pg)).to_be_disabled()
    button(pg).evaluate("b => b.click()")                     # a second press: nothing
    assert srv.posts == [{"accounts": [ACC], "confirm_reopen": False}]
    expect(line(pg, ACC, COUNTRY).locator("td.ct-owner .ct-state")).to_have_text("Issue", timeout=20000)
    assert srv.posts == [{"accounts": [ACC], "confirm_reopen": False}]
    assert srv.map_gets == 1                                  # redrawn without a reload
    expect(button(pg)).to_have_text("Open")
    expect(button(pg)).to_be_enabled()
    assert not pg.errors


@pytest.mark.parametrize("reason", [
    "Not enough free memory to open another profile. Close one and try again.",
    "This profile is busy with another action.",
    "This account is on hold after a checkpoint.",
    "This profile was closed a moment ago. Try again in 3 minutes.",
])
def test_refusal_reason_is_shown(rig, reason):
    srv, make = rig
    srv.jobs = [{"state": "done", "results": {ACC: {"state": "failed", "ok": False, "code": "refused", "message": reason}}}]
    pg = make()
    button(pg).click()
    expect(message(pg)).to_contain_text(reason, timeout=10000)
    assert pg.locator("#ct-body .aov-open-msg.warm-bad").count() == 1
    expect(button(pg)).to_be_enabled()
    assert srv.map_gets == 0                                  # отказ ничего не перерисовывает


def test_start_refusal_shows_server_error(rig):
    srv, make = rig
    srv.post_reply = (409, {"error": "Profiles are already being opened; wait for it to finish."})
    pg = make()
    button(pg).click()
    expect(message(pg)).to_contain_text("already being opened", timeout=10000)


def test_hand_opened_window_needs_confirmation_then_reopens(rig):
    srv, make = rig
    srv.jobs = [{"state": "done", "results": {ACC: {"state": "failed", "ok": False, "code": "open_by_hand",
                                                    "message": "Profile is open in Multilogin by hand."}}},
                {"state": "done", "results": {ACC: {"state": "ok", "ok": True, "status_read": "skipped"}}}]
    pg = make()
    button(pg).click()
    pg.wait_for_selector(".aov-open-reopen")
    assert srv.posts == [{"accounts": [ACC], "confirm_reopen": False}]
    pg.click(".aov-open-reopen")
    press(pg, "Reopen")
    expect(message(pg)).to_contain_text("Opened", timeout=10000)
    assert srv.posts[1] == {"accounts": [ACC], "confirm_reopen": True}


@pytest.mark.parametrize("width", [1440])
def test_two_opens_run_in_parallel_without_disabling_each_other(rig, width):
    srv, make = rig
    running = {"state": "running", "results": {}}
    srv.jobs_by_acc = {
        ACC: [running, running, {"state": "done", "results": {ACC: {"state": "ok", "ok": True, "status_read": "skipped", "status_reason": "x"}}}],
        ACC2: [running],
    }
    pg = make(width)
    button(pg).click()
    expect(button(pg)).to_have_text("Opening…")
    expect(button(pg)).to_be_disabled()
    expect(button(pg, ACC2)).to_be_enabled()                  # B is not blocked while A is being opened
    button(pg, ACC2).click()                                  # and starts at once with its own job
    expect(button(pg, ACC2)).to_have_text("Opening…")
    assert [p["accounts"] for p in srv.posts] == [[ACC], [ACC2]]
    button(pg).evaluate("b => b.click()")                     # a second press of A: nothing
    assert len(srv.posts) == 2
    expect(button(pg)).to_have_text("Open", timeout=15000)
    expect(button(pg, ACC2)).to_have_text("Opening…")         # B goes on
    expect(button(pg, ACC2)).to_be_disabled()
    expect(message(pg)).to_contain_text("Opened")
    expect(message(pg, ACC2)).to_have_text("")
    assert not pg.errors


def test_failure_on_one_account_stays_on_its_row_and_warm_bar_is_not_disabled(rig):
    srv, make = rig
    bad = {"state": "done", "results": {ACC: {"state": "failed", "ok": False, "code": "refused", "message": "Not enough free memory."}}}
    srv.jobs_by_acc = {ACC: [bad], ACC2: [{"state": "running", "results": {}}]}
    pg = make()
    # the stand has no real warm bar: one of the same classes
    pg.evaluate("document.body.appendChild(Object.assign(document.createElement('div'), {id: 'demo-bar', className: 'warm-bar', innerHTML: '<button type=button>Open profiles for today</button>'}))")
    button(pg, ACC2).click()
    expect(pg.locator("#demo-bar button")).to_be_enabled()    # the bar lives during a single Open
    button(pg).click()
    expect(message(pg)).to_have_text("Not enough free memory.", timeout=15000)
    expect(button(pg)).to_be_enabled()
    expect(message(pg, ACC2)).to_have_text("")
    expect(button(pg, ACC2)).to_be_disabled()
    expect(button(pg, ACC2)).to_have_text("Opening…")
    assert not pg.errors
