"""ACL-3636: Home has one feed. The second list of the person's accounts is gone; what stood beside it works.

Offline browser, invented data."""
from __future__ import annotations

import os
import time
from urllib.parse import urlparse

import pytest
from playwright.sync_api import expect

from src.web import account_state
from tests import _acl3554_home_site as site
from tests import test_acl3631_manage_in_feed_browser as managing
from tests import test_acl3635_team_feed_browser as team
from tests.test_acl3554_home_browser import home  # noqa: F401
from tests.test_acl3555_home_actions_browser import duplicate_their_mexico_launch
from tests.test_acl3555_home_actions_browser import home as acting  # noqa: F401
from tests.test_acl3630_account_actions_browser import Stand as ActionsStand, feed, line, menu as menu_country  # noqa: F401
from tests.test_builder_duplicate_buttons import browser  # noqa: F401
from tests.test_web_home import EMAIL


@pytest.mark.parametrize("role", ["buyer", "team_lead", "admin"])
def test_one_feed_and_the_blocks_below(home, role):
    page = home(role)
    expect(page.locator("#ct-root")).to_have_count(1)
    expect(page.locator("#aov, .amap-head, #amap-search-all, #amap-new-country, #amap-slot table")).to_have_count(0)
    expect(page.locator("#view-home")).not_to_contain_text("My campaigns")
    available = page.locator("#amap-slot .amap-available")
    expect(available).to_have_count(1)
    available.locator(":scope > summary").click()
    assert available.get_attribute("open") is not None
    for block in ("#ual-root", "#mb-root"):
        expect(page.locator("#amap-slot " + block)).to_have_count(1)
    assert page.evaluate("""() => !!(document.getElementById('ct-root')
        .compareDocumentPosition(document.querySelector('#amap-slot .amap-available')) & Node.DOCUMENT_POSITION_FOLLOWING)""")
    assert not page.errors, page.errors


def test_manage_of_the_country_menu_opens_that_countrys_page(acting):
    page = acting()                                     # the sidebar of this stand has the Mexico pages
    menu_country(page, "Mexico").get_by_role("menuitem", name="Manage").click()
    expect(page.locator(".view-panel.active")).to_have_id("view-country-mexico-manage")
    assert not page.errors, page.errors


def test_a_duplicate_opens_in_the_builder_block_of_its_country(acting):
    page = acting()
    duplicate_their_mexico_launch(page).locator(".dp-go").click()
    expect(page.locator(".cb-slot")).to_have_count(1)
    slug = page.evaluate("window.aclCompanyTraffic.builderSlug('Demo_AM07', 'Mexico')")
    assert slug == "mexico"
    row = page.locator(f'#manage-builder-{slug} .cb-acc-row[data-acc-label="Demo_AM07"], '
                       f'#cbd-root .cb-acc-row[data-acc-label="Demo_AM07"]')
    assert row.count() >= 1
    assert not page.errors, page.errors


def with_empty(page, country, code, market):
    page.evaluate("""([country, code, market]) => { const n = document.getElementById('ct-own-accounts'), d = JSON.parse(n.textContent);
      d.countries.push({ country, code, market, key: country, count: 0, elsewhere: 0, slug: country.toLowerCase() });
      n.textContent = JSON.stringify(d); return window.aclCompanyTraffic.reload(); }""", [country, code, market])


def test_a_country_without_accounts_stays_with_its_menu_and_add_account(feed):
    page = feed()
    with_empty(page, "Bolivia", "BO", "Latam")
    head = page.locator('#ct-body tr.ct-group').filter(has_text="Bolivia")
    expect(head).to_contain_text("No accounts yet")
    head.locator("[data-ct-country]").click()
    add = page.locator('#ct-body tr.ct-rest [data-ct-add]')
    expect(add).to_have_text("Add account")
    above = page.locator('#ct-body [data-f="add"]')
    assert add.is_disabled() == above.is_disabled()
    other = """v => { const n = document.getElementById('ct-own-accounts'), d = JSON.parse(n.textContent); d.other_buyer = v;
      n.textContent = JSON.stringify(d); return window.aclCompanyTraffic.reload(); }"""
    for off in (True, False):
        page.evaluate(other, off)
        for button in (add, above):
            expect(button).to_be_disabled() if off else expect(button).to_be_enabled()
    menu_country(page, "Bolivia")
    expect(page.locator("#ct-menu").get_by_role("menuitem", name="Remove country")).to_be_visible()
    page.keyboard.press("Escape")
    page.locator('[data-ct-market="GCC"]').click()
    expect(head).to_have_count(0)
    page.locator('[data-ct-market="All"]').click()
    page.locator('#ct-body [data-ct-advice="raise"]').click()
    expect(page.locator("#ct-body tr.ct-group").first).to_be_visible()
    expect(head).to_have_count(0)
    page.locator('#ct-body [data-ct-advice=""]').click()
    page.locator('[data-ct-view="compact"]').click()
    expect(page.locator('.ct-cline[data-country="Bolivia"]')).to_contain_text("No accounts yet")
    assert not page.errors, page.errors


def test_own_accounts_stay_usable_when_the_traffic_is_not_read(home):
    page = home(traffic={"error": "The statistics are down."}, status=500)
    expect(page.locator("#ct-body .ct-bad")).to_contain_text("The statistics are down.")
    expect(page.locator("#ct-body .ct-tiles")).to_have_count(0)
    page.locator('#ct-body [data-ct-country="Peru"]').click()
    own = page.locator("#ct-body tr.ct-acct").filter(has_text="Demo_AM01")
    expect(own.locator(".ct-notef")).to_have_count(1)
    expect(own.locator("[data-ct-bin]")).to_have_count(1)
    for view in ("board", "compact", "list"):
        page.locator(f'[data-ct-view="{view}"]').click()
    page.served.status, page.served.traffic = 200, site.answer()
    page.get_by_role("button", name="Try again").click()
    expect(page.locator("#ct-body .ct-tiles")).to_be_visible()
    expect(page.locator("#ct-body .ct-bad")).to_have_count(0)
    assert not page.errors, page.errors


def test_the_old_saved_choices_of_the_removed_list_do_no_harm(home):
    page = home()
    page.evaluate("""() => { for (const [k, v] of [['acl.aov.view', 'compact'], ['acl.aov.open', '{"Peru":false}'],
        ['acl.home.campaigns', 'closed'], ['acl.amap.buyers.open', '1']]) localStorage.setItem(k, v); }""")
    page.reload()
    expect(page.locator("#ct-body .ct-tiles")).to_have_count(1)
    expect(page.locator("#amap-slot .amap-available")).to_have_count(1)
    site.open_accounts(page)
    expect(page.locator("#ct-body tr.ct-row").first).to_be_visible()
    assert not page.errors, page.errors


def test_a_period_comparison_still_draws_its_numbers():
    from src.web.app import templates
    from tests.test_acl110_missing_rows import fixtures

    _report, amap, compare = fixtures()
    html = templates.env.get_template("_account_map.html").render(amap=amap, compare=compare, mlx={})
    assert 'class="amap-head"' in html and 'id="amap-search-all"' in html and 'class="amap-grid-head"' in html
    assert 'id="amap-totals"' in html and 'class="amap-country' in html and "cmp-" in html


# -- before the traffic is read, and without it --------------------------------

SHOTS = os.environ.get("ACL_SHOTS", "")
HOLD = {"person_lock": True, "at": time.time() - 86400, "seen": time.time() - 3600, "title": "",
        "next": "Solve it in the open profile window, then press Retry."}


@pytest.fixture
def stand(browser, monkeypatch, tmp_path):  # noqa: F811
    """A page over any stand; `held` keeps the answer of /api/company-traffic back until `release`."""
    contexts = []

    def make(cls=managing.Stand, held=False, status=200, width=1440, lead=False, theme="", clock=False, view=None, adjust=None):
        monkeypatch.setitem(templates_globals(), "web_storage_ns", lambda: "demo")
        amap = site.amap(monkeypatch, tmp_path) if view is None else view(site.amap(monkeypatch, tmp_path))
        monkeypatch.setenv("MY_CM_NAME", site.ME)
        html = site.render(monkeypatch, tmp_path, amap, "", EMAIL)
        if lead:
            html = html.replace('"lead": false', '"lead": true')
        served = cls(html, team.lead_traffic() if lead else site.answer())
        served.status, waiting = status, []
        if adjust:
            adjust(served)
        plain = served.route

        def route(r):
            if held and not served.released and urlparse(r.request.url).path == "/api/company-traffic":
                return waiting.append(r)
            return plain(r)
        served.released = False
        context = browser.new_context(viewport={"width": width, "height": 900})
        contexts.append(context)
        page = context.new_page()
        if clock:
            page.clock.install()
        page.errors, page.served, page.waiting = [], served, waiting
        page.on("pageerror", lambda error: page.errors.append(str(error)))
        page.route("**/*", route)
        page.goto("https://acl.test/")
        if theme:
            page.evaluate("t => document.documentElement.setAttribute('data-theme', t)", theme)

        def release():
            served.released = True
            for r in waiting:
                plain(r)
            waiting.clear()
        page.release = release
        return page
    yield make
    for context in contexts:
        context.close()


def templates_globals():
    from src.web.app import templates

    return templates.env.globals


def country(page, name):
    head = page.locator(f'#ct-body [data-ct-country="{name}"]')
    if head.get_attribute("aria-expanded") != "true":
        head.click()


def shot(page, name):
    if SHOTS:
        page.screenshot(path=os.path.join(SHOTS, name + ".png"))


def account_line(page, name):
    return page.locator("#ct-body tr.ct-acct").filter(has=page.locator(f'.ct-acct-name:text-is("{name}")'))


@pytest.mark.parametrize("state", ["waiting", "failed"])
def test_an_own_account_is_opened_and_managed_without_the_traffic(stand, state):
    page = stand(held=state == "waiting", status=200 if state == "waiting" else 500)
    if state == "waiting":
        expect(page.locator("#ct-body [role=status]").first).to_contain_text("Loading company traffic")
    else:
        expect(page.locator("#ct-body .ct-bad")).to_contain_text("could not be read")
    expect(page.locator("#ct-body [data-ct-newcountry]")).to_be_visible()
    expect(page.locator("#ct-body .ct-tiles, #ct-body [data-ct-advice]")).to_have_count(0)
    country(page, "Peru")
    account_line(page, "Demo_AM01").locator("[data-ct-account]").click()
    box = managing.inside(page, "Demo_AM01")
    managing.switch(box, "c:100001").click()
    expect(page.locator("dialog[open]")).to_be_visible()
    page.locator("dialog[open]").get_by_role("button", name="Cancel", exact=True).click()
    shot(page, f"without-traffic-{state}")
    if state == "waiting":
        page.release()
        expect(page.locator("#ct-body .ct-tiles")).to_be_visible()
        expect(managing.switch(managing.inside(page, "Demo_AM01"), "c:100001")).to_be_visible()     # it stays open
        expect(page.locator('#ct-body [data-ct-country][aria-expanded="true"]')).to_have_count(1)
    assert not page.errors, page.errors


def opened_offline(page, name="Demo_AM01", where="Peru"):
    expect(page.locator("#ct-body .ct-bad")).to_be_visible()
    country(page, where)
    account_line(page, name).locator("[data-ct-account]").click()
    box = managing.inside(page, name)
    expect(managing.switch(box, "c:100001")).to_be_visible()
    return box


@pytest.mark.parametrize("event", ["report", "days"])
@pytest.mark.parametrize("again", [200, 500])
def test_an_account_opened_without_the_traffic_takes_the_numbers_of_the_new_report(stand, event, again):
    page = stand(status=500)
    opened_offline(page)
    asked = len(page.served.contents)
    for item in page.served.data["campaigns"]:
        item["spend"] = 999.0
    page.served.status = again
    page.evaluate("""days => { if (days) window._amapPick = {from: '2026-12-20', to: '2026-12-21'};
        document.dispatchEvent(new CustomEvent('acl:report-refreshed')); }""", event == "days")
    expect(managing.row(managing.inside(page, "Demo_AM01"), "c:100001")).to_contain_text("999")
    assert len(page.served.contents) > asked and not page.errors, page.errors
    if event == "days":
        assert "2026-12-20" in [q.get("date_from") for q in page.served.contents[asked:]]


def test_an_answer_of_other_days_than_the_traffic_is_asked_again(stand):
    page = stand(status=500)
    page.served.data["period"] = DAYS
    opened_offline(page)
    asked = len(page.served.contents)
    page.served.status, page.served.traffic["period"] = 200, {"from": "2026-12-02", "to": "2026-12-28"}
    page.get_by_role("button", name="Try again").click()
    expect(page.locator("#ct-body .ct-tiles")).to_be_visible()
    expect(managing.switch(managing.inside(page, "Demo_AM01"), "c:100001")).to_be_visible()
    assert len(page.served.contents) == asked + 1 and not page.errors, page.errors


DAYS = {"from": "2026-12-01", "to": "2026-12-28"}                     # those of the traffic of the stand


@pytest.mark.parametrize("report", ["same", "new"])
def test_only_an_answer_of_the_same_report_is_kept_when_the_traffic_comes(stand, report):
    def adjust(served):
        served.data.update(period=DAYS, stats_time="2026-12-28 09:00")
        served.traffic["stats_time"] = "2026-12-28 09:00" if report == "same" else "2026-12-28 10:00"
    page = stand(held=True, adjust=adjust)
    country(page, "Peru")
    account_line(page, "Demo_AM01").locator("[data-ct-account]").click()
    expect(managing.switch(managing.inside(page, "Demo_AM01"), "c:100001")).to_be_visible()
    asked = len(page.served.contents)
    page.release()
    expect(page.locator("#ct-body .ct-tiles")).to_be_visible()
    page.wait_for_timeout(300)
    assert len(page.served.contents) == asked + (report == "new") and not page.errors, page.errors


def test_the_country_the_person_opened_is_the_only_one_open_when_the_traffic_comes(stand):
    page = stand(held=True)
    names = page.locator("#ct-body [data-ct-country]").evaluate_all("list => list.map(n => n.getAttribute('data-ct-country'))")
    page.locator(f'#ct-body [data-ct-country="{names[-1]}"]').click()
    page.release()
    expect(page.locator("#ct-body .ct-tiles")).to_be_visible()
    opened = page.locator('#ct-body [data-ct-country][aria-expanded="true"]')
    expect(opened).to_have_count(1)
    assert opened.get_attribute("data-ct-country") == names[-1]


@pytest.mark.parametrize("view", ["list", "compact"])
def test_numbers_that_are_not_known_are_empty_and_not_zero(stand, view):
    page = stand(held=True)
    page.locator(f'[data-ct-view="{view}"]').click()
    body = page.locator("#ct-body .ct-part-main")
    expect(body).to_contain_text("Peru")
    text = body.inner_text()
    assert "No spend" not in text and "$" not in text and "FTDs ·" not in text
    if view == "list":
        cells = page.locator("#ct-body tr.ct-group", has_text="Peru").locator("td:not(.ct-l):not(.ct-last)").all_inner_texts()
        assert cells and not "".join(cells).strip(" –—\n\xa0"), cells
    page.release()
    expect(page.locator("#ct-body .ct-tiles")).to_be_visible()


def test_a_traffic_request_without_an_end_is_given_up_and_can_be_repeated(stand):
    page = stand(held=True, clock=True)
    expect(page.locator("#ct-body [role=status]").first).to_contain_text("Loading company traffic")
    page.clock.run_for(59_000)
    expect(page.locator("#ct-body .ct-bad")).to_have_count(0)
    page.clock.run_for(2_000)
    expect(page.locator("#ct-body .ct-bad")).to_contain_text("Company traffic did not answer in time.")
    country(page, "Peru")
    expect(account_line(page, "Demo_AM01")).to_have_count(1)
    page.waiting.clear()
    page.served.released = True
    page.get_by_role("button", name="Try again").click()
    expect(page.locator("#ct-body .ct-tiles")).to_be_visible()
    assert not page.errors, page.errors


def test_a_lead_has_the_team_accounts_without_the_traffic_and_they_go_to_their_countries_with_it(stand):
    page = stand(cls=team.Stand, held=True, lead=True)
    country(page, "Team accounts")
    line_ = account_line(page, team.TEAM)
    expect(line_.locator("td.ct-owner .ct-teamtag")).to_have_count(1)
    line_.locator("[data-ct-account]").click()
    expect(managing.switch(managing.inside(page, team.TEAM), "c:100001")).to_be_visible()
    assert page.served.refs[-1] == (team.TEAM, team.team_item()["assignment_ref"])
    red = page.locator("#ct-body tr.ct-reason.ct-team")
    expect(red).to_contain_text("Payment failed")
    expect(red.locator("button")).to_have_count(0)                      # the buyer reads it again
    page.release()
    expect(page.locator("#ct-body .ct-tiles")).to_be_visible()
    expect(page.locator('#ct-body [data-ct-country="Team accounts"]')).to_have_count(0)
    expect(managing.switch(managing.inside(page, team.TEAM), "c:100001")).to_be_visible()      # open in its country now
    assert not page.errors, page.errors


# -- the reason of a red account -------------------------------------------------

@pytest.mark.parametrize("state", ["waiting", "failed"])
def test_a_lead_without_own_accounts_has_the_team_accounts_without_the_traffic(stand, state):
    """Before the traffic is read there are only the team's accounts to show; the message about own ones stays below."""
    def nobody(view):
        return {**view, "countries": [], "no_accounts": True}
    page = stand(cls=team.Stand, held=state == "waiting", status=200 if state == "waiting" else 500, lead=True, view=nobody)
    country(page, "Team accounts")
    account_line(page, team.TEAM).locator("[data-ct-account]").click()
    expect(managing.switch(managing.inside(page, team.TEAM), "c:100001")).to_be_visible()
    expect(page.locator("#amap-no-accounts")).to_be_visible()
    if state == "waiting":
        expect(page.locator("#ct-body [role=status]").first).to_have_text(
            "Loading company traffic… The team accounts are below, the numbers follow.")
        page.release()
        expect(page.locator("#ct-body .ct-tiles")).to_be_visible()
        expect(managing.switch(managing.inside(page, team.TEAM), "c:100001")).to_be_visible()
    else:
        expect(page.locator("#ct-body .ct-bad")).to_contain_text("could not be read")
    assert page.served.team_asked == 1 and not page.errors, page.errors


@pytest.mark.parametrize("accounts", [True, False])
def test_the_loading_line_names_only_accounts_that_are_there(stand, accounts):
    page = stand(held=True, view=None if accounts else lambda view: {**view, "countries": [], "no_accounts": True})
    expect(page.locator("#ct-body [role=status]").first).to_have_text(
        "Loading company traffic…" + (" Your accounts are below, the numbers follow." if accounts else ""))
    assert not page.errors, page.errors


def test_a_lead_without_any_account_reads_why_and_can_ask_again(stand):
    def down(served):
        served.team_status = 500
    page = stand(cls=team.Stand, status=500, lead=True, adjust=down,
                 view=lambda view: {**view, "countries": [], "no_accounts": True})
    expect(page.locator("#ct-body .ct-bad")).to_have_count(2)            # the traffic and the team, each with its button
    expect(page.locator("#ct-view")).to_be_hidden()
    page.served.team_status = 200
    page.locator("[data-ct-teamagain]").click()
    expect(page.locator('#ct-body [data-ct-country="Team accounts"]')).to_be_visible()
    expect(page.locator("#ct-body .ct-bad")).to_have_count(1)
    assert not page.errors, page.errors


def folds(page):
    return [page.locator("#ct-root").get_by_role("button", name=name, exact=True) for name in ("Expand all", "Collapse all")]


def test_expand_all_and_collapse_all_work_from_the_keyboard_and_keep_the_focus(home):
    page = home()
    expand, collapse = folds(page)
    rows = page.locator("#ct-body tr.ct-row")
    expand.focus()
    page.keyboard.press("Enter")
    expect(rows.first).to_be_visible()
    expect(page.locator('#ct-body [data-ct-country][aria-expanded="false"]')).to_have_count(0)
    expect(expand).to_be_focused()
    page.keyboard.press("Tab")
    expect(collapse).to_be_focused()
    page.keyboard.press("Space")
    expect(rows).to_have_count(0)
    expect(page.locator('#ct-body [data-ct-country][aria-expanded="true"]')).to_have_count(0)
    expect(collapse).to_be_focused()
    page.keyboard.press("Shift+Tab")
    expect(expand).to_be_focused()
    assert not page.errors, page.errors


def test_expand_all_and_collapse_all_fit_and_work_on_a_phone(home):
    page = home(width=390)
    expand, collapse = folds(page)
    for button in (expand, collapse):
        button.scroll_into_view_if_needed()
        box = button.bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= 390
    expand.click()
    expect(page.locator("#ct-body tr.ct-row").first).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    collapse.click()
    expect(page.locator("#ct-body tr.ct-row")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth") and not page.errors, page.errors


def locked(view):
    for block in view["countries"]:
        for row in block.get("rows") or []:
            if row["account"] == "Demo_AM02":
                row["hold"] = HOLD
                row["state"] = account_state.account_state(row)
    return view


class Reads(ActionsStand):
    """Keeps the queue of status reads: a Retry stays in it until `reading` is emptied."""
    reading: list = []
    posts, refuse, dead, hold, waiting = 0, False, False, False, ()

    def route(self, r):
        path = urlparse(r.request.url).path
        if path == "/account-refresh/request":
            self.posts += 1
            if self.refuse:
                return r.fulfill(status=409, json={"ok": False, "error": "Account reads are off here."})
            self.reading = self.reading + [r.request.post_data]
            return r.fulfill(json={"ok": True})
        if path == "/account-refresh/state":
            if self.hold:
                self.waiting = [*self.waiting, r]
                return None
            if self.dead:
                return r.fulfill(status=500, json={})
            return r.fulfill(json={"running": False, "queued": [{"account": "Demo_AM02"}] if self.reading else [], "rows": {}, "holds": {}})
        return super().route(r)


@pytest.mark.parametrize("width,theme", [(1440, ""), (390, "dark")])
def test_a_locked_account_says_why_since_when_and_what_to_do_in_sight(feed, width, theme):
    page = feed(width=width, theme=theme, adjust=locked)
    line(page, "Demo_AM02", "Colombia")
    reason = page.locator("#ct-body tr.ct-reason").filter(has_text="Facebook locked")
    expect(reason).to_be_visible()
    expect(reason).to_contain_text("Facebook locked · since ")
    expect(reason).to_contain_text("Solve it in the open profile window, then press Retry.")
    expect(reason.get_by_role("button", name="Retry Demo_AM02")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    country(page, "Mexico")                                             # a disabled one: the reason, nothing to retry
    dead = page.locator("#ct-body tr.ct-reason").filter(has_text="blocked")
    expect(dead).to_be_visible()
    expect(dead.locator("button")).to_have_count(0)
    reason.scroll_into_view_if_needed()
    shot(page, f"locked-{width}")
    assert not page.errors, page.errors


@pytest.fixture
def reads(feed, monkeypatch):  # noqa: F811
    import tests.test_acl3630_account_actions_browser as actions

    monkeypatch.setattr(actions, "Stand", Reads)
    page = feed(adjust=locked)
    line(page, "Demo_AM02", "Colombia")
    return page


def test_a_refused_retry_can_be_pressed_again_and_says_why_beside_it(reads):
    reads.served.refuse = True
    button = reads.get_by_role("button", name="Retry Demo_AM02")
    button.click()
    reason = reads.locator("#ct-body tr.ct-reason").filter(has_text="Facebook locked")
    expect(reason).to_contain_text("Not read: Account reads are off here.")
    expect(button).to_be_enabled()
    expect(button).to_have_text("Retry")
    reads.served.refuse = False
    button.click()
    expect(button).to_have_text("Reading…")
    expect(reason).not_to_contain_text("Not read")
    assert reads.served.posts == 2 and not reads.errors, reads.errors


def test_retry_comes_back_when_the_state_of_the_reads_does_not_answer(reads):
    reads.served.dead = True
    button = reads.get_by_role("button", name="Retry Demo_AM02")
    button.click()
    expect(reads.locator("#ct-body tr.ct-reason")).to_contain_text(["It is not known whether the account was read."], timeout=9000)
    expect(button).to_be_enabled()
    reads.served.dead, reads.served.reading = False, []                 # the next answer still ends that read
    reads.served.adjust = lambda view: view
    reads.evaluate("window.aclAccountRefresh.load()")
    expect(reads.locator("#ct-body tr.ct-reason").filter(has_text="Facebook locked")).to_have_count(0)
    assert reads.served.posts == 1 and not reads.errors, reads.errors


def test_a_state_from_before_the_click_does_not_end_the_waiting(reads):
    reads.served.hold = True
    reads.evaluate("() => { window.aclAccountRefresh.load(); }")
    reads.wait_for_timeout(200)
    button = reads.get_by_role("button", name="Retry Demo_AM02")
    button.click()
    reads.wait_for_timeout(200)
    assert len(reads.served.waiting) == 1 and reads.served.posts == 1
    reads.served.hold = False
    reads.served.waiting[0].fulfill(json={"running": False, "queued": [], "rows": {}, "holds": {}})
    reads.wait_for_timeout(500)
    expect(button).to_be_disabled()
    reads.served.adjust, reads.served.reading = (lambda view: view), []
    expect(reads.locator("#ct-body tr.ct-reason").filter(has_text="Facebook locked")).to_have_count(0)
    assert not reads.errors, reads.errors


def test_retry_asks_for_one_read_and_takes_the_new_state_when_it_is_over(reads):
    page = reads
    page.get_by_role("button", name="Retry Demo_AM02").click()
    wait = page.get_by_role("button", name="Retry Demo_AM02")
    expect(wait).to_have_text("Reading…")
    expect(wait).to_be_disabled()
    assert len(page.served.reading) == 1 and "Demo_AM02" in page.served.reading[0] and "retry" in page.served.reading[0]
    page.served.adjust = lambda view: view                              # the read found the profile unlocked
    page.served.reading = []
    expect(page.locator("#ct-body tr.ct-reason").filter(has_text="Facebook locked")).to_have_count(0)
    page.wait_for_timeout(2500)
    assert page.served.posts == 1 and not page.errors, page.errors      # no second read by itself


def test_retry_in_rules_and_history_is_seen_with_its_reason(stand):
    class Held(managing.Stand):
        asked_reads: list = []

        def route(self, r):
            path = urlparse(r.request.url).path
            if path == "/account-refresh/state":
                return r.fulfill(json={"ok": True, "queued": [], "rows": {}, "accounts": {}, "needs_api": False, "holds": {managing.ACC: {
                    "kind": "checkpoint", "at": 1_800_000_000.0, "reason": "Meta asks to confirm this account.", "next": "Then press Retry."}}})
            if path == "/account-refresh/request":
                self.asked_reads = self.asked_reads + [r.request.post_data]
                return r.fulfill(json={"ok": True})
            return super().route(r)

    page = stand(cls=Held)
    expect(page.locator("#ct-body .ct-tiles")).to_be_visible()
    country(page, "Peru")
    account_line(page, managing.ACC).locator("[data-ct-account]").click()
    page.locator('[data-fm="tools"]').first.click()
    window = page.locator("dialog[open]")
    expect(window).to_contain_text("Meta asks to confirm this account.")
    window.get_by_role("button", name="Retry", exact=True).click()
    page.wait_for_timeout(200)
    retries = [body for body in page.served.asked_reads if "retry" in body]       # ACL-3759: opening asks too
    assert len(retries) == 1 and managing.ACC in retries[0]
    assert not page.errors, page.errors


# -- a country known only from the accounts' own reading ---------------------------

def test_a_country_only_the_own_reading_knows_is_said(feed):
    def uruguay(view):
        view["countries"].append({"country": "Uruguay", "key": "", "virtual": True, "from_reading": True, "rows": []})
        return view
    page = feed(adjust=uruguay)
    head = page.locator("#ct-body tr.ct-group").filter(has_text="Uruguay")
    expect(head).to_contain_text("Not on your map")
    expect(head.locator("[data-ct-menu]")).to_have_count(0)
    country(page, "Uruguay")
    said = page.locator("#ct-body tr.ct-rest").filter(has_text="Uruguay is not on your map, but your accounts recorded spend here")
    expect(said.locator("[data-ct-add]")).to_have_text("Add account")
    assert not page.errors, page.errors


# -- where "Open account" and Duplicate lead --------------------------------------

def test_open_account_goes_to_the_account_in_the_country_of_the_campaign(feed):
    page = feed()                                       # Demo_AM01 stands in Peru and in Chile
    for name in ("Chile", "Peru"):
        assert page.evaluate("c => window.aclCompanyTraffic.openAccount('Demo_AM01', c)", name)
        at = page.evaluate("document.activeElement.getAttribute('data-f')")
        assert at.startswith(f'account:["{name}",') and "Demo_AM01" in at
    assert not page.errors, page.errors


def test_open_account_takes_off_the_filters_that_hide_it_and_keeps_the_others(feed):
    page = feed()
    page.locator('[data-ct-market="Latam"]').click()
    assert page.evaluate("window.aclCompanyTraffic.openAccount('Demo_AM01', 'Peru')")
    expect(page.locator('[data-ct-market="Latam"]')).to_have_attribute("aria-pressed", "true")
    page.locator('[data-ct-market="GCC"]').click()
    page.locator('.ct-tile[data-ct-who="ben ortega"]').click()
    assert page.evaluate("window.aclCompanyTraffic.openAccount('Demo_AM01', 'Peru')")
    expect(page.locator('[data-ct-market="All"]')).to_have_attribute("aria-pressed", "true")
    expect(page.locator('.ct-tile[data-ct-who="ben ortega"]')).to_have_attribute("aria-pressed", "false")
    assert page.evaluate("document.activeElement.getAttribute('data-f')").startswith('account:["Peru",')
    assert not page.errors, page.errors


def test_the_builder_block_is_the_one_of_the_campaigns_country(feed):
    page = feed()
    assert page.evaluate("['Chile', 'Peru'].map(c => window.aclCompanyTraffic.builderSlug('Demo_AM01', c))") == ["chile", "peru"]
