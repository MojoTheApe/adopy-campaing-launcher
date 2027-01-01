"""ACL-3682: on the Campaigns tab of an opened account a campaign opens into its ad sets and an ad set into its ads.

Offline browser, invented data: the stands of ACL-3629, 3631 and 3635 answer everything."""
from __future__ import annotations

import os

import pytest
from playwright.sync_api import expect

from tests import test_acl3629_account_tabs_browser as tabs
from tests import test_acl3635_team_feed_browser as team
from tests import test_acl3636_one_feed_browser as one
from tests.test_acl3554_home_browser import FONTS
from tests.test_acl3629_account_tabs_browser import inside, opened, rows_of, tab
from tests.test_acl3630_account_actions_browser import acts
from tests.test_acl3631_manage_in_feed_browser import (  # noqa: F401
    ACC, SET1, SET2, UNKNOWN_CARD, bar, budget, confirm, dialog, feed, money_budget, own, row, save, saved, sent, switch, tick, window)
from tests.test_builder_duplicate_buttons import browser  # noqa: F401

SHOTS = os.environ.get("ACL_SHOTS", "")
OVER = "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
ALPHA, BETA, S1, S2, S3, OLD = "c:100001", "c:100002", "s:200001", "s:200002", "s:200003", "s:name:Demo_Old"

other_feed, team_feed, stand = tabs.feed, team.feed, one.stand


def arrow(box, key):
    return row(box, key).locator("button.ct-branch")


def open_(box, *keys):
    for key in keys:
        arrow(box, key).click()
        expect(arrow(box, key)).to_have_attribute("aria-expanded", "true")


def keys(box):
    return rows_of(box).evaluate_all("rows => rows.map(r => r.dataset.key)")


def reread(page):
    count = len(page.served.contents)
    page.evaluate("document.dispatchEvent(new Event('acl:goals-changed'))")
    for _ in range(50):
        if len(page.served.contents) > count:
            return
        page.wait_for_timeout(100)
    raise AssertionError("the account was not read again")


# -- what stands where -----------------------------------------------------------

def test_a_campaign_opens_its_ad_sets_and_an_ad_set_its_ads(feed):
    page = feed()
    box = own(page)
    asked = len(page.served.contents)
    assert keys(box) == [ALPHA, BETA]
    expect(row(box, BETA).locator(".ct-kids")).to_have_text("3 ad sets")
    open_(box, BETA)
    assert keys(box) == [ALPHA, BETA, S2, S3, OLD]
    open_(box, ALPHA, S1)
    assert keys(box) == [ALPHA, S1, "a:300001", "a:300002", BETA, S2, S3, OLD]
    expect(row(box, S1).locator(".ct-kids")).to_have_text("2 ads")
    expect(arrow(box, S2)).to_have_count(0)                                   # no ads are known: nothing to open
    expect(row(box, "a:300001").locator("button.ct-branch")).to_have_count(0)
    expect(tab(box, "Campaigns")).to_have_text("Campaigns 2")
    arrow(box, ALPHA).click()
    assert keys(box) == [ALPHA, BETA, S2, S3, OLD]
    arrow(box, ALPHA).click()
    expect(row(box, "a:300001")).to_be_visible()                              # the ad set inside was left open
    assert len(page.served.contents) == asked and page.served.writes.count("/campaign-commands/preview") == 0
    for name, count in (("Ad sets", 4), ("Ads", 2)):
        tab(box, name).click()
        expect(rows_of(box)).to_have_count(count)
        expect(box.locator(".ct-branch")).to_have_count(0)                    # the other tabs are lists as before
    assert not page.errors, page.errors


def test_the_numbers_of_a_nested_row_are_those_of_its_tab(feed):
    page = feed()
    box = own(page)
    open_(box, ALPHA, S1)
    cells = "r => [...r.cells].slice(1, 9).map(c => c.innerText)"
    nested = {key: row(box, key).evaluate(cells) for key in (S1, "a:300001")}
    tab(box, "Ad sets").click()
    assert row(box, S1).evaluate(cells) == nested[S1]
    tab(box, "Ads").click()
    assert row(box, "a:300001").evaluate(cells) == nested["a:300001"]


def test_campaigns_and_ad_sets_of_one_name_are_not_mixed(feed):
    def adjust(served):
        for c in served.data["campaigns"]:
            c["name"] = "Demo Twin"
        for a in served.data["adsets"][:3]:
            a["name"] = SET1
        served.data["ads"].append(saved("a:300009", S2, "Demo video one", "300009"))
    page = feed(adjust=adjust)
    box = own(page)
    open_(box, BETA, S2)
    assert keys(box) == [ALPHA, BETA, S2, "a:300009", S3, OLD]
    open_(box, ALPHA, S1)
    assert keys(box) == [ALPHA, S1, "a:300001", "a:300002", BETA, S2, "a:300009", S3, OLD]
    switch(box, S2).click()
    confirm(page)
    expect(switch(box, S2)).to_have_attribute("aria-checked", "false")
    assert sent(page) == [("set_status", "PAUSED", [("adset", "200002")], ACC)]
    expect(switch(box, S1)).to_have_attribute("aria-checked", "true")


def nameless(served):
    served.data["campaigns"][1].update(name=None, id=None, budget=None)


def test_a_campaign_without_a_known_name_starts_opened(feed):
    page = feed(adjust=nameless)
    box = own(page)
    asked = len(page.served.contents)
    expect(row(box, BETA).locator("b")).to_have_text("Campaign name not known")
    expect(row(box, BETA).locator(".ct-kids")).to_have_text("3 ad sets")
    expect(arrow(box, BETA)).to_have_attribute("aria-expanded", "true")
    expect(arrow(box, BETA)).to_have_attribute("aria-label", "Ad sets of the campaign Campaign name not known")
    assert keys(box) == [ALPHA, BETA, S2, S3, OLD]                             # a campaign with a name starts closed
    expect(row(box, S2).locator("b")).to_have_text(SET2)
    expect(switch(box, BETA)).to_have_count(0)
    expect(switch(box, S2)).to_be_visible()
    assert len(page.served.contents) == asked


def test_a_closed_campaign_without_a_name_stays_closed(feed):
    page = feed(adjust=nameless)
    box = own(page)
    arrow(box, BETA).press("Enter")
    expect(arrow(box, BETA)).to_have_attribute("aria-expanded", "false")
    expect(arrow(box, BETA)).to_be_focused()
    reread(page)
    page.wait_for_timeout(300)
    assert keys(box) == [ALPHA, BETA]
    tab(box, "Ad sets").click()
    tab(box, "Campaigns").click()
    assert keys(box) == [ALPHA, BETA]
    tabs.account(page, ACC, "Peru").click()
    expect(rows_of(box)).to_have_count(0)
    assert keys(own(page)) == [ALPHA, BETA]
    open_(box, BETA)
    reread(page)
    page.wait_for_timeout(300)
    assert keys(box) == [ALPHA, BETA, S2, S3, OLD]
    assert not page.errors, page.errors


def test_the_ad_sets_of_a_campaign_without_a_name_come_in_portions(feed):
    def adjust(served):
        nameless(served)
        served.data["adsets"] += [saved(f"s:{i}", BETA, f"Demo set {i}", str(i)) for i in range(400000, 400040)]
    page = feed(adjust=adjust)
    box = own(page)
    expect(row(box, BETA).locator(".ct-kids")).to_have_text("43 ad sets")
    assert len(keys(box)) == 2 + 25
    box.get_by_role("button", name="Show 18 more").click()
    assert len(keys(box)) == 2 + 43
    reread(page)
    page.wait_for_timeout(300)
    assert len(keys(box)) == 2 + 43


def test_another_buyers_campaign_without_a_name_starts_opened(other_feed):
    page = other_feed()

    def unknown(data):
        return {**data, "campaigns": [{**c, "name": None} for c in data["campaigns"]]}
    page.served.answers = {"Demo_BO11": unknown}
    box = opened(page, "Demo_BO11", "Peru")
    first = rows_of(box).first.get_attribute("data-key")
    expect(arrow(box, first)).to_have_attribute("aria-expanded", "true")
    expect(row(box, "s:name:" + first[2:])).to_be_visible()
    expect(box.locator('[role="switch"], [data-fm], input, [data-ha="raise"], [data-ha="stop"]')).to_have_count(0)


def test_the_teams_campaign_without_a_name_starts_opened(team_feed):
    page = team_feed(adjust=nameless)
    acts(page, team.TEAM, "Peru")
    box = opened(page, team.TEAM, "Peru")
    assert keys(box) == [ALPHA, BETA, S2, S3, OLD]


@pytest.mark.parametrize("width", [1600, 390])
def test_a_stopped_account_shows_its_ad_set_name_at_once(feed, width):
    def adjust(served):
        served.data["campaigns"] = [{**served.data["campaigns"][1], "name": None, "id": None, "budget": None}]
        served.data["adsets"] = [{**served.data["adsets"][0], "parent": BETA, "status": "PAUSED", "effective_status": "PAUSED"}]
        served.data["ads"] = []
    page = feed(width=width, adjust=adjust)
    box = own(page)
    expect(row(box, BETA).locator(".ct-kids")).to_have_text("1 ad set")
    expect(row(box, S1).locator("b")).to_have_text(SET1)
    assert page.evaluate(OVER) <= 0
    if SHOTS:
        page.mouse.move(0, 0)
        page.locator("#ct-body tr.ct-acct").filter(has_text=ACC).first.evaluate("e => window.scrollTo(0, e.getBoundingClientRect().top + scrollY - 80)")
        page.screenshot(path=os.path.join(SHOTS, f"no-name-{width}.png"))


def test_many_ad_sets_are_shown_in_portions_under_their_campaign(feed):
    def adjust(served):
        served.data["adsets"] += [saved(f"s:{i}", ALPHA, f"Demo set {i}", str(i)) for i in range(400000, 400040)]
    page = feed(adjust=adjust)
    box = own(page)
    open_(box, ALPHA)
    assert len(keys(box)) == 2 + 25 and keys(box)[-1] == BETA
    box.get_by_role("button", name="Show 16 more").press("Enter")
    assert len(keys(box)) == 2 + 41 and keys(box)[-1] == BETA
    expect(rows_of(box).nth(26)).to_be_focused()
    assert not page.errors, page.errors


# -- the controls ------------------------------------------------------------------

def act_on(page, box, what):
    """One control of a row; what the stand was asked is returned."""
    before = len(sent(page))
    if what == "ad":
        switch(box, "a:300001").click()
    elif what == "set":
        switch(box, S2).click()
    elif what == "stop":
        row(box, S1).get_by_role("button", name="Stop").click()
    else:
        (budget(box, S1) if what == "budget" else row(box, S1).get_by_role("button", name="Raise budget")).click()
        save(page).click()
    expect(dialog(page)).to_be_visible()
    dialog(page).get_by_role("button", name="Cancel").click()
    expect(dialog(page)).to_have_count(0)
    return sent(page)[before:]


@pytest.mark.parametrize("what, where", [("set", "Ad sets"), ("stop", "Ad sets"), ("budget", "Ad sets"), ("raise", "Ad sets"), ("ad", "Ads")])
def test_a_nested_control_sends_the_command_of_its_tab(feed, what, where):
    page = feed()
    box = own(page)
    open_(box, ALPHA, S1, BETA)
    nested = act_on(page, box, what)
    tab(box, where).click()
    assert nested and act_on(page, box, what) == nested
    assert page.served.executed == [] and not page.errors, page.errors


def test_duplicate_of_a_nested_ad_set_opens_the_same_copy(feed):
    page = feed(adjust=lambda s: setattr(s, "card", UNKNOWN_CARD))
    box = own(page)
    open_(box, BETA)
    row(box, S2).get_by_role("button", name="Duplicate").click()
    expect(page.locator("dialog.dp .dp-camp")).to_have_count(1)
    expect(page.locator("dialog.dp")).to_contain_text(SET2)
    expect(page.locator("dialog.dp")).not_to_contain_text("Only ad set")
    page.keyboard.press("Escape")
    expect(row(box, S2).get_by_role("button", name="Duplicate")).to_be_focused()


# -- ticks on several levels -------------------------------------------------------

def test_a_budget_ticked_on_two_levels_is_raised_once(feed):
    page = feed()
    box = own(page)
    open_(box, ALPHA, BETA)
    for key in (ALPHA, S1, BETA, S2):                  # two budgets: of the only ad set, and of the campaign of S2
        tick(box, key)
    bar(box).get_by_role("button", name="Raise budget").click()
    window(page).get_by_role("button", name="+10%").click()
    save(page).click()
    expect(dialog(page).locator("table.acm-diff tr")).to_have_count(2)
    confirm(page)
    expect(budget(box, BETA)).to_have_text("$55 ✎")
    expect(budget(box, S1)).to_have_text("$77 ✎")
    expect(budget(box, ALPHA)).to_have_text("$77 ✎")
    assert sorted(t for p in sent(page) for t in p[2]) == [("adset", "200001"), ("campaign", "100002")]


def test_bulk_switches_name_each_item_once_with_its_own_level(feed):
    page = feed()
    box = own(page)
    open_(box, ALPHA, S1)
    for key in (ALPHA, S1, "a:300001"):
        tick(box, key)
    bar(box).get_by_role("button", name="Turn off").click()
    confirm(page)
    expect(switch(box, "a:300001")).to_have_attribute("aria-checked", "false")
    assert sent(page) == [("set_status", "PAUSED", [("campaign", "100001"), ("adset", "200001"), ("ad", "300001")], ACC)]


def test_the_bid_goes_to_the_ticked_ad_sets_only(feed):
    page = feed()
    box = own(page)
    open_(box, BETA)
    tick(box, BETA)
    expect(bar(box).get_by_role("button", name="Set bid")).to_have_count(0)
    tick(box, S2)
    bar(box).get_by_role("button", name="Set bid").click()
    dialog(page).get_by_role("textbox").fill("3")
    dialog(page).get_by_role("button", name="Review").click()
    expect(dialog(page).locator('[data-acm="confirm"]')).to_be_visible()
    assert sent(page) == [("set_bid", "3", [("adset", "200002")], ACC)]


def test_a_campaign_ticked_with_its_ad_set_is_duplicated_once(feed):
    page = feed(adjust=lambda s: setattr(s, "card", UNKNOWN_CARD))
    box = own(page)
    open_(box, ALPHA, BETA)
    for key in (ALPHA, S1, BETA, S2):
        tick(box, key)
    bar(box).get_by_role("button", name="Duplicate").click()
    expect(page.locator("dialog.dp .dp-camp")).to_have_count(2)


def test_ticked_ads_alone_have_no_budget_bid_or_copy(feed):
    page = feed()
    box = own(page)
    open_(box, ALPHA, S1)
    tick(box, "a:300001")
    expect(bar(box).get_by_role("button")).to_have_text(["Turn on", "Turn off", "Rules and history"])


def test_a_ticked_row_that_was_closed_is_not_changed(feed):
    page = feed()
    box = own(page)
    open_(box, BETA)
    tick(box, ALPHA)
    tick(box, S2)
    arrow(box, BETA).click()
    expect(bar(box)).to_contain_text("1 ticked")
    bar(box).get_by_role("button", name="Turn off").click()
    expect(dialog(page)).to_be_visible()
    assert sent(page) == [("set_status", "PAUSED", [("campaign", "100001")], ACC)]


def test_what_a_campaign_is_changing_cannot_be_sent_again_from_its_ad_set(feed):
    page = feed()
    held = []
    page.route("**/campaign-commands/execute", lambda r: held.append(r))
    box = own(page)
    open_(box, ALPHA)
    row(box, ALPHA).get_by_role("button", name="Stop").click()                # stops its only ad set
    confirm(page)
    expect(switch(box, S1)).to_have_attribute("aria-busy", "true")
    for button in (switch(box, S1), row(box, S1).get_by_role("button", name="Stop"), budget(box, S1)):
        button.click(force=True)
    tick(box, S1)
    bar(box).get_by_role("button", name="Turn off").click()
    page.wait_for_timeout(200)
    assert sent(page) == [("set_status", "PAUSED", [("adset", "200001")], ACC)]
    expect(window(page)).to_be_hidden()
    expect(switch(box, ALPHA)).not_to_have_attribute("aria-checked", "false")
    assert not page.errors, page.errors


def test_ticked_rows_that_are_all_being_changed_say_so(feed):
    page = feed()
    held = []
    page.route("**/campaign-commands/execute", lambda r: held.append(r))
    box = own(page)
    open_(box, ALPHA)
    row(box, ALPHA).get_by_role("button", name="Stop").click()                # stops its only ad set
    confirm(page)
    tick(box, S1)
    words = "1 ticked. Still being changed: wait for the result"
    for name in ("Turn off", "Raise budget", "Set bid"):
        row(box, S1).get_by_role("checkbox").uncheck()
        tick(box, S1)
        expect(bar(box).get_by_role("status")).to_have_text("1 ticked")
        bar(box).get_by_role("button", name=name).click()
        expect(bar(box).get_by_role("status")).to_have_text(words)
    expect(window(page)).to_be_hidden()
    expect(page.locator("dialog[open]")).to_have_count(0)
    assert len(sent(page)) == 1
    page.wait_for_timeout(100)
    held[0].fallback()
    expect(bar(box).get_by_role("status")).to_have_text("1 ticked")
    assert not page.errors, page.errors


def test_a_campaign_budget_that_is_being_raised_is_left_out_of_a_bulk_raise(feed):
    page = feed()
    held = []
    page.route("**/campaign-commands/execute", lambda r: held.append(r) if not held else r.fallback())
    box = own(page)
    open_(box, ALPHA, BETA)
    row(box, S2).get_by_role("button", name="Raise budget").click()           # the budget of its campaign
    window(page).get_by_role("button", name="+10%").click()
    save(page).click()
    confirm(page)
    expect(budget(box, BETA)).to_have_attribute("aria-busy", "true")
    tick(box, BETA)
    tick(box, S1)
    bar(box).get_by_role("button", name="Raise budget").click()
    window(page).get_by_role("button", name="+10%").click()
    save(page).click()
    expect(dialog(page).locator("table.acm-diff tr")).to_have_count(1)
    confirm(page)
    expect(budget(box, S1)).to_have_text("$77 ✎")
    assert [p[2] for p in sent(page)] == [[("campaign", "100002")], [("adset", "200001")]]


def drop(page, key):
    page.served.data["adsets"] = [a for a in page.served.data["adsets"] if a["key"] != key]
    reread(page)


def test_a_running_raise_is_left_out_also_when_a_refresh_took_the_ticked_row(feed):
    page = feed()
    held = []
    page.route("**/campaign-commands/execute", lambda r: held.append(r) if not held else r.fallback())
    box = own(page)
    open_(box, ALPHA, BETA)
    row(box, BETA).get_by_role("button", name="Raise budget").click()
    window(page).get_by_role("button", name="+10%").click()
    save(page).click()
    confirm(page)
    expect(budget(box, BETA)).to_have_attribute("aria-busy", "true")
    tick(box, S1)
    tick(box, S2)                                                             # shares the budget that is being raised
    bar(box).get_by_role("button", name="Raise budget").click()
    window(page).get_by_role("button", name="+10%").click()
    drop(page, S2)
    expect(row(box, S2)).to_have_count(0)
    save(page).click()
    expect(dialog(page).locator("table.acm-diff tr")).to_have_count(1)
    assert [p[2] for p in sent(page)] == [[("campaign", "100002")], [("adset", "200001")]]


def test_a_bid_is_not_sent_for_a_busy_ad_set_that_a_refresh_took_away(feed):
    page = feed()
    held = []
    page.route("**/campaign-commands/execute", lambda r: held.append(r))
    box = own(page)
    open_(box, ALPHA, BETA)
    row(box, ALPHA).get_by_role("button", name="Stop").click()                # stops its only ad set
    confirm(page)
    tick(box, S1)
    tick(box, S2)
    bar(box).get_by_role("button", name="Set bid").click()
    dialog(page).get_by_role("textbox").fill("3")
    drop(page, S1)
    expect(row(box, S1)).to_have_count(0)
    dialog(page).get_by_role("button", name="Review").click()
    expect(dialog(page).locator('[data-acm="confirm"]')).to_be_visible()
    assert [p[2] for p in sent(page)] == [[("adset", "200001")], [("adset", "200002")]]


def test_what_is_said_about_a_nested_ad_set_is_not_said_at_its_campaign(other_feed):
    page = other_feed()                                                       # own rows without saved ids: the buttons of the statistics
    page.served.answers["Demo_AM01"] = tabs.two_ad_sets
    box = opened(page, "Demo_AM01", "Peru")
    campaign = rows_of(box).first.get_attribute("data-key")
    open_(box, campaign)
    page.route("**/api/company-traffic/target*", lambda r: None)
    nested = rows_of(box).nth(1)
    nested.get_by_role("button", name="Stop").click()
    expect(nested.locator(".ha-said")).to_have_text("Checking…")
    expect(box.locator(".ha-said")).to_have_count(1)
    expect(row(box, campaign).get_by_role("button", name="Duplicate")).to_be_visible()


# -- staying open, the keyboard ------------------------------------------------------

def test_open_rows_and_the_focus_survive_a_refresh_and_another_tab(feed):
    page = feed()
    box = own(page)
    open_(box, ALPHA, S1)
    arrow(box, S1).focus()
    reread(page)
    expect(rows_of(inside(page, ACC))).to_have_count(5)
    assert keys(box) == [ALPHA, S1, "a:300001", "a:300002", BETA]
    expect(arrow(box, S1)).to_be_focused()
    tab(box, "Ads").click()
    tab(box, "Campaigns").click()
    assert keys(box) == [ALPHA, S1, "a:300001", "a:300002", BETA]


def test_the_arrows_work_from_the_keyboard_and_say_their_state(feed):
    page = feed()
    box = own(page)
    button = box.get_by_role("button", name="Ad sets of the campaign Demo Alpha", exact=True)
    expect(button).to_have_attribute("aria-expanded", "false")
    button.press("Enter")
    expect(button).to_have_attribute("aria-expanded", "true")
    expect(button).to_be_focused()
    ads = box.get_by_role("button", name=f"Ads of the ad set {SET1}", exact=True)
    ads.press("Space")
    expect(ads).to_have_attribute("aria-expanded", "true")
    expect(ads).to_be_focused()
    expect(row(box, "a:300001")).to_be_visible()
    button.press("Enter")
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(row(box, S1)).to_have_count(0)


# -- other accounts --------------------------------------------------------------------

def test_another_buyers_campaign_opens_without_controls(other_feed):
    page = other_feed()
    box = opened(page, "Demo_BO11", "Peru")
    first = rows_of(box).first.get_attribute("data-key")
    open_(box, first)
    open_(box, "s:name:" + first[2:])
    expect(rows_of(box)).to_have_count(2 + 1 + 2)
    expect(box.locator('[role="switch"], [data-fm], input, [data-ha="raise"], [data-ha="stop"]')).to_have_count(0)
    nested = row(box, "s:name:" + first[2:]).get_by_role("button", name="Duplicate")
    expect(nested).to_be_visible()
    nested.focus()
    reread(page)
    expect(rows_of(box)).to_have_count(2 + 1 + 2)
    expect(nested).to_be_focused()                          # not the same button of the campaign above
    assert not page.errors, page.errors


def test_the_lead_manages_a_nested_ad_set_of_the_team(team_feed):
    page = team_feed()
    acts(page, team.TEAM, "Peru")
    box = opened(page, team.TEAM, "Peru")
    open_(box, BETA)
    switch(box, S2).click()
    confirm(page)
    expect(switch(box, S2)).to_have_attribute("aria-checked", "false")
    assert page.served.previews[0]["account"] == team.TEAM
    assert page.served.previews[0]["targets"] == [{"level": "adset", "id": "200002"}]
    assert not page.errors, page.errors


def test_a_teams_opened_rows_go_with_the_account_to_its_country(stand):
    page = stand(cls=team.Stand, held=True, lead=True)
    one.country(page, "Team accounts")
    one.account_line(page, team.TEAM).locator("[data-ct-account]").click()
    box = inside(page, team.TEAM)
    open_(box, ALPHA, S1)
    page.release()
    expect(page.locator('#ct-body [data-ct-country="Team accounts"]')).to_have_count(0)
    box = inside(page, team.TEAM)
    expect(arrow(box, S1)).to_have_attribute("aria-expanded", "true")
    expect(row(box, "a:300001")).to_be_visible()
    expect(arrow(box, BETA)).to_have_attribute("aria-expanded", "false")
    assert not page.errors, page.errors


# -- the look --------------------------------------------------------------------------

LONG = "PE_Demo_Offer_with_a_long_name_Broad_25-65_Men_Android_Feed_Reels_2026-12-28_copy_2"


# The arrow answers a finger 5 px outside it on the left and 7 px above and below; the checkbox and the switch keep their own places.
TOUCH = """r => {
  const a = r.querySelector('.ct-branch'), b = a.getBoundingClientRect(), mid = (b.left + b.right) / 2;
  const at = (x, y) => document.elementFromPoint(x, y);
  a.scrollIntoView({block: 'center'});
  const n = a.getBoundingClientRect();
  const tick = r.querySelector('[type=checkbox]'), sw = r.querySelector('[role=switch]'), t = tick.getBoundingClientRect(), s = sw.getBoundingClientRect();
  return [at(n.left - 5, n.top + n.height / 2) === a && at(mid, n.top - 7) === a && at(mid, n.bottom + 7) === a,
    at(t.right - 1, t.top + t.height / 2) === tick, at(s.left + 2, s.top + s.height / 2) === sw];
}"""


@pytest.mark.parametrize("width, theme", [(1600, ""), (1440, ""), (1366, "dark"), (390, "")])
@pytest.mark.parametrize("font", FONTS)
def test_the_tree_fits_without_sideways_scroll(feed, width, theme, font):
    def adjust(served):
        served.data["adsets"][0]["name"] = LONG
        served.data["ads"][0]["name"] = LONG
    page = feed(width=width, font=font, theme=theme, adjust=adjust)
    if font == FONTS[-1]:
        page.add_style_tag(content="#ct-root b, #ct-root .ct-kids, #ct-root th { letter-spacing: .8px; }")
    box = own(page)
    open_(box, ALPHA, S1, BETA)
    tick(box, S1)
    assert page.evaluate(OVER) <= 0
    assert page.evaluate(tabs.OUT) == []
    if width != 390:
        assert page.locator("#ct-body .ct-scroll").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    else:
        expect(row(box, "a:300001").locator(".ct-nums")).to_be_visible()
        expect(row(box, S1).get_by_role("button", name="Raise budget")).to_be_visible()
        assert row(box, S1).evaluate(TOUCH) == [True, True, True]
        for key in (ALPHA, S1, BETA, S2):                                     # the buttons stand under the numbers of their row
            edges = row(box, key).evaluate("r => ['.ct-nums', 'button.ct-fm-bud', '.ct-last button'].map(s => r.querySelector(s)).filter(n => n).map(n => Math.round(n.getBoundingClientRect().left))")
            assert len(edges) > 1 and len(set(edges)) == 1, (key, edges)
    left = [row(box, key).locator("b").first.evaluate(
        "b => { const r = document.createRange(); r.selectNodeContents(b); return r.getClientRects()[0].left; }") for key in (ALPHA, S1)]
    assert left[1] > left[0], "an ad set stands further in than its campaign"
    if SHOTS and font == FONTS[0]:
        page.mouse.move(0, 0)
        page.locator("#ct-body tr.ct-acct").filter(has_text=ACC).first.evaluate("e => window.scrollTo(0, e.getBoundingClientRect().top + scrollY - 20)")
        page.screenshot(path=os.path.join(SHOTS, f"tree-{width}.png"))
    assert not page.errors, page.errors
