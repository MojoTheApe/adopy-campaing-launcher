"""ACL-3635: accounts of the team in the feed of a team lead. Offline browser, invented data.

The stand answers the list of team accounts, their notes, Open and every campaign command itself; a request it does
not know fails the test."""
from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect

from src.analysis_agent.account_names import account_key
from tests import _acl3554_home_site as site
from tests import test_acl3631_manage_in_feed_browser as managed
from tests.test_acl3554_home_browser import FONTS
from tests.test_acl3629_account_tabs_browser import opened
from tests.test_acl3630_account_actions_browser import acts, feed_reload, line, note_box, open_country
from tests.test_acl3631_manage_in_feed_browser import EVIL, dialog, row, switch
from tests.test_builder_duplicate_buttons import browser  # noqa: F401
from tests.test_web_home import EMAIL
from src.web.app import templates
from src.web.publish_jobs import TAKE_WINDOW_OPEN

TEAM, OTHER = "Demo_NV21", "Demo_BO11"          # an account of the lead's team, and one of another team
SHOTS = os.environ.get("ACL_SHOTS", "")


def team_item(name=TEAM, buyer="nora vale", **more):
    return {"assignment_ref": (name.encode().hex() * 8)[:64], "account_name": name, "own": False, "ready": True, "buyer": buyer,
            "key": account_key(name), "note": "", "note_doubt": "", "saved_at": None, "counts": None,
            "status": {"account_status": 1, "disable_reason": 0, "failed": None}, "state": {"key": "active", "line": "Read today"}, **more}


def lead_traffic(lead=True):
    data = site.answer()
    for r in data["rows"]:
        r.setdefault("account_key", account_key(r["account"]))
    return {**data, "lead": lead}


class Stand(managed.Stand):
    def __init__(self, html, traffic):
        super().__init__(html, traffic)
        self.team = [team_item(), team_item("Demo_NV22", state={"key": "issue", "line": "Payment failed"}),
                     team_item("Demo_AM01", "alex moor", own=True)]
        self.team_status, self.team_asked, self.refs, self.notes = 200, 0, [], []
        self.warm, self.note_answer = {}, None
        self.hold, self.taken, self.closed = {"known": True, "held": False}, [], None
        self.window_open = False
        self.history_more = {}                  # ACL-3656: what else the history answer says
        for key in ("campaigns", "adsets", "ads"):
            for x in self.data[key]:
                x["account"] = TEAM
        self.data.update(account=TEAM, buyer="nora vale", mine=False, team=True, team_error="")
        self.answers = {TEAM: lambda made: self.data}

    def route(self, r):
        url = urlparse(r.request.url)
        path, query = url.path, parse_qs(url.query)
        if r.request.resource_type not in ("fetch", "xhr"):
            return super().route(r)
        if path == "/api/team-accounts":
            self.team_asked += 1
            ok = self.team_status == 200
            return r.fulfill(status=self.team_status, json={"ok": ok, "accounts": self.team} if ok else {"ok": False, "error": "The Hub is down."})
        if path == "/api/team-accounts/note":
            body = r.request.post_data_json
            self.notes.append(body)
            status, data = self.note_answer or (200, {"ok": True, "note": body["text"]})
            return r.fulfill(status=status, json=data)
        if path == "/api/company-traffic/account":
            self.refs.append((query["account"][0], query.get("ref", [""])[0]))
            query.pop("ref", None)
            status, data = self.made({k: v if k == "also" else v[0] for k, v in query.items()})
            return r.fulfill(status=status, json=data)
        if path == "/api/company-traffic/target":
            self.targets.append({k: v[0] for k, v in query.items()})
            return r.fulfill(json={"ok": False, "account": TEAM, "reason": "Invented refusal."})
        if path == "/warm/state":
            return r.fulfill(json={"available": True, "actions": True, "reason": "", "accounts": {
                a: {"state": self.warm.get(a, "closed"), "closable": self.warm.get(a) == "warm"} for a in query.get("account", [])}})
        if path == "/warm/open":
            assert r.request.post_data_json["accounts"] == [TEAM]
            self.warm[TEAM] = "warm"
            return r.fulfill(status=202, json={"job_id": "j1"})
        if path == "/warm/close":
            self.closed = r.request.post_data_json
            self.warm.clear()
            return r.fulfill(json={"results": {TEAM: {"ok": True, "code": "closed"}}})
        if path == "/api/buyer-holds":
            return r.fulfill(json={"accounts": {a: self.hold for a in query["accounts"][0].split(",")}})
        if path == "/api/buyer-holds/take":
            if self.window_open and r.request.post_data_json.get("close_window") is not True:
                return r.fulfill(status=409, json={"ok": False, "code": "window_open", "error": TAKE_WINDOW_OPEN})
            assert r.request.post_data_json["team"] is True          # never an own account of a similar name
            self.taken.append(r.request.post_data_json["account"])
            self.hold = {"known": True, "held": True, "mine": True, "by": "Lead", "until": "18:00"}     # the page asks again after it
            return r.fulfill(json={"ok": True, "hold": self.hold, "profile": {"account": TEAM}})
        if path == "/warm/job/j1":
            return r.fulfill(json={"state": "done", "results": {TEAM: {
                "ok": True, "state": "ok", "code": "", "status_read": "skipped", "status_reason": "team",
                "status_note": "The status is updated when the buyer's page reads the account."}}})
        if path == "/campaign-commands/history":
            assert query == {"account": [TEAM]}
            return r.fulfill(json={"ok": True, "entries": self.history, **self.history_more})
        return super().route(r)


@pytest.fixture
def feed(browser, monkeypatch, tmp_path):  # noqa: F811
    contexts, stands = [], []

    def make(width=1440, theme="", font="", lead=True, adjust=None):
        monkeypatch.setitem(templates.env.globals, "web_storage_ns", lambda: "demo")        # team accounts are on the website only
        served = Stand(site.render(monkeypatch, tmp_path, site.amap(monkeypatch, tmp_path), "", EMAIL), lead_traffic(lead))
        if adjust:
            adjust(served)
        stands.append(served)
        context = browser.new_context(viewport={"width": width, "height": 900})
        contexts.append(context)
        page = context.new_page()
        page.errors, page.served = [], served
        page.on("pageerror", lambda error: page.errors.append(str(error)))
        page.route("**/*", served.route)
        page.goto("https://acl.test/")
        expect(page.locator("#ct-body .ct-tiles")).to_have_count(1)
        if theme:
            page.evaluate("t => document.documentElement.setAttribute('data-theme', t)", theme)
        if font:
            page.add_style_tag(content=f"* {{ font-family: {font} !important; }}")
        return page
    yield make
    for context in contexts:
        context.close()
    assert [s.unknown for s in stands if s.unknown] == []


def names(page, country):
    open_country(page, country)
    return page.locator("#ct-body tr.ct-acct .ct-acct-name").all_inner_texts()


def test_team_accounts_stand_between_own_and_others_with_a_tag_a_stripe_and_no_remove(feed):
    page = feed()
    team = line(page, TEAM, "Peru")
    expect(team.locator(".ct-teamtag").first).to_have_text("Team")
    expect(team).to_contain_text("Nora Vale")
    assert "inset" in team.locator("td").first.evaluate("n => getComputedStyle(n).boxShadow")
    box = acts(page, TEAM, "Peru")
    expect(box.locator(".ct-notef")).to_have_count(1)
    expect(box.get_by_role("button", name="Open", exact=True)).to_be_visible()
    expect(box.locator("[data-ct-unlink], [data-ct-bin]")).to_have_count(0)
    other = line(page, OTHER, "Peru")
    expect(other.locator(".ct-teamtag, .ct-own-acts")).to_have_count(0)
    order = [n for n in names(page, "Peru") if n]
    assert order.index("Demo_AM05") < order.index(TEAM) < order.index(OTHER)
    expect(line(page, "Demo_NV22", "Kuwait").locator(".ct-state").first).to_contain_text("Issue")
    own = page.locator('#ct-body [data-ct-own="all"]').inner_text()
    assert own == "All 6"                                       # the lead's own accounts are counted as before
    assert page.served.team_asked == 1 and not page.errors, page.errors


def test_an_admin_or_buyer_asks_nothing_and_sees_no_controls(feed):
    page = feed(lead=False)
    team = line(page, TEAM, "Peru")
    expect(team.locator(".ct-teamtag, .ct-own-acts")).to_have_count(0)
    box = opened(page, TEAM, "Peru")
    expect(box.locator('[role="switch"], [data-fm]')).to_have_count(0)
    expect(box.locator('[data-ha="raise"], [data-ha="stop"]')).to_have_count(0)
    assert page.served.team_asked == 0 and page.served.refs == [(TEAM, "")] and not page.errors


def test_the_lead_switches_raises_and_stops_a_team_campaign(feed):
    page = feed()
    acts(page, TEAM, "Peru")
    box = opened(page, TEAM, "Peru")
    assert page.served.refs == [(TEAM, team_item()["assignment_ref"])]
    switch(box, "c:100001").click()
    dialog(page).get_by_role("button", name="Confirm").click()
    expect(switch(box, "c:100001")).to_have_attribute("aria-checked", "false")
    assert page.served.previews[0]["account"] == TEAM
    assert page.served.previews[0]["targets"] == [{"level": "campaign", "id": "100001"}]
    row(box, "c:100002").locator('[data-fm="budget"]').click()
    page.locator("#ct-bud").get_by_role("button", name="+20%").click()
    page.locator("#ct-bud .ct-fm-save").click()
    dialog(page).get_by_role("button", name="Confirm").click()
    expect(row(box, "c:100002")).to_contain_text("$60")
    assert page.served.executed[-1]["account"] == TEAM and not page.errors, page.errors


def test_a_team_account_has_the_history_only(feed):
    page = feed()
    acts(page, TEAM, "Peru")
    box = opened(page, TEAM, "Peru")
    box.get_by_role("button", name="History", exact=True).click()
    expect(dialog(page)).to_contain_text("History of changes")
    expect(dialog(page).locator("li")).to_have_count(1)
    expect(dialog(page).locator(".hc")).to_have_count(0)
    assert not page.errors, page.errors


def test_the_row_and_the_history_name_another_person(feed):
    """ACL-3656: the name stands in the row and in the history, and leaves the row after the viewer's own change."""
    def adjust(s):
        s.data["campaigns"][0]["changed"] = {"by": "Nora Vale", "at": "2026-03-04T12:00:00Z"}
        s.history = [{"created_at": "2026-03-04T12:00:00Z", "summary": "1 to change (status)", "state": "Succeeded",
                      "by": "Nora Vale"},
                     {"created_at": "2026-03-03T12:00:00Z", "summary": "older", "state": "Succeeded", "actor": "Some label"}]
    page = feed(adjust=adjust)
    acts(page, TEAM, "Peru")
    box = opened(page, TEAM, "Peru")
    first = row(box, page.served.data["campaigns"][0]["key"])
    expect(first).to_contain_text("Changed by Nora Vale, 4 Mar")
    expect(box.get_by_text("Changed by")).to_have_count(1)
    box.get_by_role("button", name="History", exact=True).click()
    expect(dialog(page).locator("li").first).to_contain_text("by Nora Vale")
    expect(dialog(page).locator("li").nth(1)).not_to_contain_text("Some label")
    dialog(page).get_by_role("button", name="Close").click()
    switch(box, "c:100001").click()
    dialog(page).get_by_role("button", name="Confirm").click()
    expect(switch(box, "c:100001")).to_have_attribute("aria-checked", "false")
    expect(box.get_by_text("Changed by")).to_have_count(0)
    assert not page.errors, page.errors


def test_the_history_says_when_other_peoples_changes_could_not_be_read(feed):
    def adjust(s):
        s.history, s.history_more = [], {"others_unread": True}
    page = feed(adjust=adjust)
    acts(page, TEAM, "Peru")
    opened(page, TEAM, "Peru").get_by_role("button", name="History", exact=True).click()
    expect(dialog(page).locator("li")).to_have_text(["Changes made by other people could not be read."])
    expect(dialog(page)).not_to_contain_text("Nothing has been changed")
    assert not page.errors, page.errors


def test_without_the_saved_list_the_reason_is_said_and_nothing_is_managed(feed):
    def adjust(s):
        s.answers = {TEAM: lambda made: {**made, "team": False, "team_error": f"Refused. {EVIL}"}}
    page = feed(adjust=adjust)
    acts(page, TEAM, "Peru")
    box = opened(page, TEAM, "Peru")
    expect(box).to_contain_text("This account cannot be managed here now: Refused.")
    expect(box.locator('[role="switch"], .ct-fm-bar')).to_have_count(0)
    assert page.evaluate("window.__pwned") is None and not page.errors


def test_stop_on_a_campaign_row_sends_the_assignment(feed):
    page = feed()
    acts(page, TEAM, "Peru")
    page.locator('#ct-body [data-ct-advice="stop"]').click()
    stop = page.locator(f'#ct-body .ct-actions[data-account="{TEAM}"] [data-ha="stop"]').first
    stop.click()
    expect(dialog(page)).to_contain_text("Invented refusal.")
    expect(dialog(page).get_by_role("button", name="Open account")).to_have_count(0)
    assert page.served.targets[0]["ref"] == team_item()["assignment_ref"]


def test_the_board_gives_the_lead_the_team_campaigns_to_stop(feed):
    page = feed()
    acts(page, TEAM, "Peru")
    page.locator('[data-ct-view="board"]').click()
    card = page.locator('[data-column="stop"] .ct-item.ct-team').filter(has_text=TEAM)
    expect(card).to_have_count(1)
    expect(card.locator('[data-ha="stop"]')).to_be_visible()


def write_note(page, text):
    acts(page, TEAM, "Peru").locator(".ct-notef").click()
    note_box(page).fill(text)
    note_box(page).press("Enter")


def test_the_note_is_saved_by_the_assignment_and_a_conflict_shows_the_buyers_text(feed):
    page = feed(adjust=lambda s: s.team[0].update(note="old"))
    field = acts(page, TEAM, "Peru").locator(".ct-notef")
    expect(field).to_have_text("old")
    write_note(page, "call today")
    expect(field).to_have_text("call today")
    ref = team_item()["assignment_ref"]
    assert page.served.notes == [{"assignment_ref": ref, "text": "call today", "was": "old"}]
    expect(page.locator(".amap-note-pop")).to_be_hidden()
    page.served.note_answer = (409, {"ok": False, "error": "This note was changed.", "note": "from the buyer"})
    write_note(page, "mine")
    expect(page.locator(".amap-note-state")).to_contain_text("from the buyer")
    page.served.note_answer = None
    note_box(page).press("Enter")
    expect(field).to_have_text("mine")
    assert page.served.notes[-1] == {"assignment_ref": ref, "text": "mine", "was": "from the buyer"} and not page.errors


def test_a_deleted_team_note_comes_back_with_undo(feed):
    page = feed(adjust=lambda s: s.team[0].update(note="old"))
    acts(page, TEAM, "Peru").locator(".ct-notef").click()
    page.locator(".amap-note-del").click()
    page.locator(".amap-note-toast button").click()
    expect(acts(page, TEAM, "Peru").locator(".ct-notef")).to_have_text("old")
    assert [(n["text"], n["was"]) for n in page.served.notes] == [("", "old"), ("old", "")]


def test_a_refused_note_and_a_doubt_are_said_in_the_line(feed):
    page = feed(adjust=lambda s: s.team[0].update(note="old", note_doubt="similar"))
    box = acts(page, TEAM, "Peru")
    expect(box.locator(".ct-ndoubt")).to_contain_text("The buyer may not see this note")
    page.served.note_answer = (403, {"ok": False, "error": "This account is not in your team any more."})
    write_note(page, "new")
    expect(box.locator(".ct-nerr")).to_have_text("Note not saved: This account is not in your team any more.")


def test_open_turns_into_the_dot_and_says_when_the_status_changes(feed):
    page = feed()
    box = acts(page, TEAM, "Peru")
    box.get_by_role("button", name="Open", exact=True).click()
    expect(box.locator(".ct-opened")).to_be_visible()
    assert "not in the account list" not in box.inner_text() and not page.errors


def test_a_failed_list_is_said_and_asked_again_by_the_person_only(feed):
    page = feed(adjust=lambda s: setattr(s, "team_status", 503))
    note = page.locator("#ct-body [role='alert']").filter(has_text="The Hub is down.")
    expect(note).to_have_count(1)
    page.served.team_status = 200
    note.get_by_role("button", name="Try again").click()
    expect(acts(page, TEAM, "Peru")).to_have_count(1)
    expect(note).to_have_count(0)
    assert page.served.team_asked == 2
    page.evaluate("window.aclCompanyTraffic.reload()")          # after a command: the heavy list is not asked again
    page.wait_for_timeout(300)
    assert page.served.team_asked == 2
    feed_reload(page)                                          # fresh statistics
    page.wait_for_timeout(300)
    assert page.served.team_asked == 3


def test_a_hub_name_with_a_country_tail_is_the_same_line_and_two_of_them_are_not_guessed(feed):
    page = feed(adjust=lambda s: s.team.__setitem__(0, team_item(TEAM + " PE")))
    expect(line(page, TEAM, "Peru").locator(".ct-teamtag:visible")).to_have_count(1)
    page = feed(adjust=lambda s: s.team.__setitem__(slice(0, 1), [team_item(TEAM + " PE"), team_item(TEAM + " CO")]))
    expect(acts(page, "Demo_NV22", "Kuwait")).to_have_count(1)
    expect(line(page, TEAM, "Peru").locator(".ct-teamtag")).to_have_count(0)



def test_a_team_line_manages_only_its_own_account_also_under_a_hub_name_with_a_tail(feed):
    """The rule of ACL-3631: commands of a line go to the account of the line, here as the Hub names it."""
    hub = TEAM + " PE"

    def adjust(served):
        served.team[0] = team_item(hub)
        for level in ("campaigns", "adsets", "ads"):
            for x in served.data[level]:
                x["account"] = TEAM + " CO" if x["key"] == "c:100002" else hub
    page = feed(adjust=adjust)
    acts(page, TEAM, "Peru")
    box = opened(page, TEAM, "Peru")
    foreign = row(box, "c:100002")
    expect(foreign).to_contain_text("In another account: " + TEAM + " CO")
    expect(foreign.locator('[role="switch"], input, .ct-fm-bud, .ct-fm-acts, [data-ha="stop"], [data-ha="raise"]')).to_have_count(0)
    switch(box, "c:100001").click()
    dialog(page).get_by_role("button", name="Confirm").click()
    expect(switch(box, "c:100001")).to_have_attribute("aria-checked", "false")
    assert {p["account"] for p in page.served.previews} == {hub} and not page.errors, page.errors


def rename(served, old, new):
    for r in served.traffic["rows"]:
        if r["account"] == old:
            r.update(account=new, account_key=account_key(new))


@pytest.mark.parametrize("statistics, hub", [("Elf191 SA", "Elf191 PE"), ("KLD B93", "KLD B90"), ("KLD Media", "KLD B90"), ("KLD", "KLD B90")])
def test_a_line_with_another_tail_is_not_the_team_account(feed, statistics, hub):
    def adjust(served):
        rename(served, TEAM, statistics)
        served.team[0] = team_item(hub, note="of another account")
        served.answers = {statistics: lambda made: {**made, "team": False, "mine": False}}
    page = feed(adjust=adjust)
    expect(acts(page, "Demo_NV22", "Kuwait")).to_have_count(1)
    found = line(page, statistics, "Peru")
    expect(found.locator(".ct-teamtag, .ct-own-acts, .ct-notef, [data-ct-open], [data-ct-laptop]")).to_have_count(0)
    box = opened(page, statistics, "Peru")
    expect(box.locator('[role="switch"], [data-fm], [data-ha="stop"], [data-ha="raise"]')).to_have_count(0)
    assert page.served.refs == [(statistics, "")] and not page.errors, page.errors


@pytest.mark.parametrize("statistics, hub", [("Elf191", "Elf191 PE"), ("KLD B90", "KLD B90 CO")])
def test_a_line_without_a_tail_is_the_only_account_of_its_number(feed, statistics, hub):
    def adjust(served):
        rename(served, TEAM, statistics)
        served.team[0] = team_item(hub, note="call today")
    page = feed(adjust=adjust)
    expect(acts(page, statistics, "Peru").locator(".ct-notef")).to_have_text("call today")

    def two(served):
        adjust(served)
        served.team.append(team_item(statistics + " SA"))
    page = feed(adjust=two)
    expect(acts(page, "Demo_NV22", "Kuwait")).to_have_count(1)
    expect(line(page, statistics, "Peru").locator(".ct-teamtag")).to_have_count(0)


def test_the_account_of_another_buyer_with_the_same_name_is_not_joined(feed):
    page = feed(adjust=lambda s: s.team.__setitem__(0, team_item(buyer="somebody else")))
    expect(acts(page, "Demo_NV22", "Kuwait")).to_have_count(1)
    expect(line(page, TEAM, "Peru").locator(".ct-teamtag, .ct-own-acts")).to_have_count(0)


def test_an_account_that_is_not_ready_has_the_note_only(feed):
    page = feed(adjust=lambda s: s.team.__setitem__(0, team_item(ready=False)))
    box = acts(page, TEAM, "Peru")
    expect(box.locator(".ct-notef")).to_have_count(1)
    expect(box.locator("button")).to_have_count(0)
    inside = opened(page, TEAM, "Peru")
    expect(inside.locator('[role="switch"], [data-fm]')).to_have_count(0)


def test_the_lead_opens_a_team_account_on_the_laptop(feed):
    page = feed()
    box = acts(page, TEAM, "Peru")
    box.get_by_role("button", name="Open on my laptop").click()
    expect(box.locator(".acl-bh-slot")).to_contain_text("with buyer Lead until 18:00")
    assert page.served.taken == [TEAM] and not page.errors, page.errors


@pytest.mark.parametrize("agree", [True, False])
def test_the_lead_is_asked_before_the_buyers_window_is_closed(feed, agree):
    page = feed(adjust=lambda s: setattr(s, "window_open", True))
    box = acts(page, TEAM, "Peru")
    box.get_by_role("button", name="Open on my laptop").click()
    expect(dialog(page)).to_contain_text("the buyer's window closes")
    assert page.served.taken == []
    dialog(page).get_by_role("button", name="Close and take it" if agree else "Cancel").click()
    if agree:
        expect(box.locator(".acl-bh-slot")).to_contain_text("with buyer Lead until 18:00")
    else:
        expect(box.get_by_role("button", name="Open on my laptop")).to_be_enabled()
        expect(box.locator(".ct-aerr")).to_have_text("")
    assert page.served.taken == ([TEAM] if agree else []) and not page.errors, page.errors


def test_lists_of_two_statistics_names_are_managed_only_when_every_one_of_them_is(feed):
    """A team line has one name today; the merge of several lists must still not lose or invent the right."""
    text = Path("src/web/static/company_traffic.js").read_text(encoding="utf-8")
    start = text.index("  function merged(list) {")
    merged = text[start:text.index("\n  }\n", start) + 4]
    got = feed().evaluate("""source => {
      const merged = new Function("var TABS = [['campaigns'], ['adsets'], ['ads']];" + source + '; return merged;')();
      const list = more => Object.assign({ names: 'ok', campaigns: [], adsets: [], ads: [], mine: false, team: false }, more);
      return ['mine', 'team'].map(k => [true, false].map(v => merged([list({ [k]: true }), list({ [k]: v })])[k])); }""", merged)
    assert got == [[True, False], [True, False]]


def test_where_only_the_buyer_may_take_the_profile_the_lead_is_told(feed):
    page = feed(adjust=lambda s: setattr(s, "hold", {"known": False, "coordinated": True, "handoff": "server", "note": "", "buttons": []}))
    box = acts(page, TEAM, "Peru")
    box.get_by_role("button", name="Open on my laptop").click()
    expect(box.locator(".ct-aerr")).to_have_text("Only the buyer of this account can open it on a laptop.")
    assert page.served.taken == []


def country_menu(page):
    page.locator('#ct-body [data-ct-menu="Peru"]').click()
    return page.locator("#ct-menu").get_by_role("menuitem", name="Close team profiles")


def test_the_lead_closes_a_team_profile_that_is_open_here(feed):
    page = feed()
    box = acts(page, TEAM, "Peru")
    expect(country_menu(page)).to_have_attribute("aria-disabled", "true")
    page.keyboard.press("Escape")
    box.get_by_role("button", name="Open", exact=True).click()
    expect(box.locator(".ct-opened")).to_be_visible()
    country_menu(page).click()
    page.get_by_role("button", name="Close profiles", exact=True).last.click()
    expect(box.locator(".ct-opened")).to_be_hidden()
    assert page.served.closed == {"accounts": [TEAM], "confirm": True} and not page.errors, page.errors


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("width", [390, 1024, 1440])
def test_the_line_fits(feed, width, theme):
    page = feed(width=width, theme=theme, font=FONTS[0] if FONTS else "", adjust=lambda s: s.team[0].update(note="old", note_doubt="unread"))
    expect(acts(page, TEAM, "Peru")).to_be_visible()
    opened(page, TEAM, "Peru")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    out = page.evaluate("""() => [...document.querySelectorAll('.ct-team .ct-own-acts > *, .ct-team .ct-teamtag')].filter(n => n.offsetWidth)
      .filter(n => { const a = n.getBoundingClientRect(), b = n.closest('td').getBoundingClientRect(); return a.right > b.right + 1 || a.left < b.left - 1; }).length""")
    assert out == 0
    if SHOTS:
        page.locator("#ct-root").screenshot(path=f"{SHOTS}/team-{width}-{theme}.png")
    assert json.dumps(page.errors) == "[]"
