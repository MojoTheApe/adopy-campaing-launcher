"""ACL-3632: the Duplicate panel of Home. Offline browser, invented data.

The stand answers /api/company-traffic/duplicate with cards made by the real code and keeps every request; a request
it does not know fails the test, and nothing that publishes or changes anything may be sent."""
from __future__ import annotations

import json
import os
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect

from src.fb_api import preflight_rules
from src.web import best_builds as page_code, home_actions as ha
from tests import _acl3554_home_site as site
from tests.test_acl3554_home_browser import FONTS
from tests.test_acl3629_account_tabs_browser import LAUNCHES, Stand as ContentsStand, account
from tests.test_builder_duplicate_buttons import browser  # noqa: F401
from tests.test_web_home import EMAIL

ACCOUNTS = [*site.MY_ACCOUNTS, ("Demo_AM07", "Mexico", "")]
EVIL = '<img src=x onerror="window.__pwned=1">'
DUPLICATE = "/api/company-traffic/duplicate"
FORBIDDEN = ("publish", "upload", "campaign-commands", "/warm/open", "/warm/close", "multilogin-open")
LOCAL_CHECKS = {"/preview-publish", "/publish-plan/cached"}          # checks of a draft, nothing leaves


def known_card(adset: str, campaign: str = "") -> dict:
    """A saved campaign of two ad sets and three videos, turned into a card by the real code."""
    ad = {"name": "11 - T", "kind": "video", "file": "demo.mp4", "primary_texts": ["Demo text"], "headlines": ["Demo head"],
          "button": "SIGN_UP"}
    sets = [{"name": n, "interest_groups": [["Forex"]], "age_min": 30, "age_max": 65, "os": "Android",
             "destination": "website", "ads": [ad] * count} for n, count in ((adset, 2), (adset + " second", 1))]
    name = campaign or adset
    x = page_code.from_record("Nora", {"account_name": "Demo_MS11", "published_at": "2026-11-01", "ad_sets": sets,
                                       "campaign": {"id": "900", "name": name, "budget": {"type": "daily", "amount": 90, "currency": "USD"}}})
    form, missing = page_code.form_of(x, "Demo Asset", None)
    return {"form": form, "missing": missing + ["ad_0_creative_file"], "check": [], "source": ha.FROM_ACM, "currency": "USD",
            "names": {}, "failed": False, "campaign": "mark-" + name, "name": name}


def unknown_card(adset: str) -> dict:
    x = ha._from_name("Demo_MS11", "PE_Demo_iOS_Image_Forex_35")
    form, missing = page_code.form_of(x, "Demo Asset", None)
    return {"form": form, "missing": missing + ["budget", "ad_0_tbody1", "ad_0_thead1"], "check": ["os", "age", "targeting"],
            "source": ha.MORE_AFTER_THEIRS, "currency": "", "names": {}, "failed": False, "campaign": "", "name": ""}


class Stand(ContentsStand):
    def __init__(self, html, traffic):
        super().__init__(html, traffic)
        self.duplicates, self.sent = [], []
        self.card = known_card                 # adset -> the answer
        self.refuse: dict[str, int] = {}       # account -> how many of its card requests fail

    def route(self, r):
        request, url = r.request, urlparse(r.request.url)
        if request.method != "GET":
            self.sent.append(url.path)
        if url.path == DUPLICATE:
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            assert set(query) == {"country", "account", "adset", "to"}, query
            self.duplicates.append(query)
            if self.refuse.get(query["to"]):
                self.refuse[query["to"]] -= 1
                return r.fulfill(status=500, json={"error": "Demo refusal."})
            return r.fulfill(json=self.card(query["adset"]))
        if url.path in ("/api/creatives", "/preview-publish", "/publish-plan/cached", "/api/builder-draft", "/api/form-templates",
                        "/api/account-pages", "/api/account-pixels"):
            return r.fulfill(json={"ok": True, "files": [], "templates": []})
        return super().route(r)


@pytest.fixture
def feed(browser, monkeypatch, tmp_path):  # noqa: F811
    contexts, stands = [], []

    def make(width=1440, font="", theme="", accounts=ACCOUNTS, card=None, traffic=None):
        import test_web_drill

        mock = test_web_drill._MOCK_REPORT                      # the Builder has a block for each country of the report
        blocks = [{**mock["countries"][0], "country": c, "close_recs": {},
                   "open_recs": {a: [] for a, where, _ in accounts if where == c}}
                  for c in dict.fromkeys(where for _, where, _ in accounts)]
        monkeypatch.setattr(test_web_drill, "_MOCK_REPORT", {**mock, "countries": blocks, "is_fallback_mode": False})
        view = site.amap(monkeypatch, tmp_path, accounts)
        html = site.render(monkeypatch, tmp_path, view, "", EMAIL)
        html = html.replace("window.CB_PREFLIGHT_RULES = {};",
                            "window.CB_PREFLIGHT_RULES = " + json.dumps(preflight_rules.export_rules()) + ";", 1)
        served = Stand(html, site.answer(site.frame(LAUNCHES)) if traffic is None else traffic)
        if card:
            served.card = card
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
    for s in stands:
        assert [p for p in s.sent if p not in LOCAL_CHECKS and any(w in p for w in FORBIDDEN)] == []


def open_peru(page, mine=False):
    """The Duplicate button of a Peru launch: another buyer's, or an own one."""
    head = page.locator('#ct-body [data-ct-country="Peru"]')
    if head.get_attribute("aria-expanded") != "true":
        head.click()
    page.evaluate("""() => document.querySelector('#ct-body [data-ct-fold="open"]').click()""")
    owner = "Demo_AM01" if mine else "Demo_MS11"
    button = page.locator(f'#ct-body tr.ct-row .ct-actions[data-account="{owner}"][data-country="Peru"] [data-ha="duplicate"]').first
    button.click()
    return button


def panel(page):
    return page.locator("dialog.dp[open]")


def acc(page, name):
    return panel(page).locator(".dp-acc").filter(has_text=name)


def go(page):
    return panel(page).locator(".dp-go")


def cards(page):
    """[country|account] of every Builder card."""
    return sorted(page.evaluate("[...document.querySelectorAll('.cb-slot')].map(s => cbFormKey(s.closest('form')))"))


def facts(page):
    return dict(zip(panel(page).locator("dt").all_inner_texts(), panel(page).locator("dd").all_inner_texts()))


@pytest.mark.parametrize("mine", [False, True])
def test_own_and_other_campaigns_open_a_panel_that_says_what_is_copied_and_what_is_left(feed, mine):
    page = feed()
    open_peru(page, mine)
    expect(panel(page)).to_have_count(1)
    expect(panel(page).locator("h2")).to_have_text("PE_Demo_Offer_1")
    expect(panel(page)).to_contain_text("From my account · Demo_AM01" if mine else "From Mira Stone · Demo_MS11")
    expect(panel(page)).to_contain_text("CPA $")
    assert facts(page) == {"Ad sets": "2", "Ads": "3 videos", "Audience": "Forex, 30+, Android", "Budget": "$90 a day",
                           "Texts": "Copied"}
    need = panel(page).locator(".dp-need")
    for word in ("landing link", "creative file (ad 1)"):
        expect(need).to_contain_text(word)
    expect(need).not_to_contain_text("Page")                                   # automatic, not the person's work
    expect(need).not_to_contain_text("pixel")
    expect(page.locator(".cb-slot")).to_have_count(0)                          # looking opens nothing
    assert not page.errors, page.errors


@pytest.mark.parametrize("currency, asked", [("USD", False), ("EUR", True)])
def test_the_budget_is_asked_only_for_an_account_of_another_currency(feed, currency, asked):
    page = feed()
    page.evaluate("""c => { const of = window.cbLifetime.facts;
      window.cbLifetime.facts = account => ({...of(account), currency: c}); }""", currency)
    open_peru(page)
    expect(go(page)).to_be_enabled()
    assert ("budget for Demo_AM01" in panel(page).locator(".dp-need").inner_text()) is asked


def test_an_unknown_campaign_says_what_is_missing_and_shows_no_guess(feed):
    page = feed(card=unknown_card)
    open_peru(page)
    got = facts(page)
    assert got["Ad sets"] == got["Ads"] == "Not known (the card has 1)"
    assert got["Budget"] == got["Texts"] == "Not known"
    assert got["Audience"].startswith("From the ad set name: ") and got["Audience"].endswith("(check it)")
    expect(panel(page)).to_contain_text(ha.MORE_AFTER_THEIRS)
    expect(panel(page).locator(".dp-need")).to_contain_text("budget")
    expect(panel(page).locator(".dp-need")).to_contain_text("Check: devices, age, targeting")
    go(page).click()
    expect(panel(page)).to_have_count(0)
    expect(page.locator(".cb-slot .cb-origin")).to_contain_text("Only statistics are known")


def test_only_own_accounts_this_country_first_and_issue_or_dead_cannot_be_ticked(feed):
    page = feed()
    page.evaluate("""() => { const n = document.getElementById('ct-own-accounts'), d = JSON.parse(n.textContent);
        d.items.filter(a => a.account === 'Demo_AM04').forEach(a => a.state = 'dead'); n.textContent = JSON.stringify(d);
        aclCompanyTraffic.reload(); }""")
    page.wait_for_timeout(300)
    open_peru(page)
    names = panel(page).locator(".dp-acc .dp-name").all_inner_texts()
    assert names == ["Demo_AM01", "Demo_AM05", "Demo_AM02", "Demo_AM03", "Demo_AM04", "Demo_AM06", "Demo_AM07"]
    assert panel(page).locator(".dp-group").all_inner_texts() == ["Peru", "Other countries"]
    for name, state in (("Demo_AM04", "Dead"), ("Demo_AM06", "Issue")):
        expect(acc(page, name).locator("input")).to_be_disabled()
        expect(acc(page, name)).to_contain_text(state)
    expect(acc(page, "Demo_AM01").locator("input")).to_be_checked()             # the first of this country
    expect(acc(page, "Demo_AM05").locator("input")).not_to_be_checked()
    assert not any(n.startswith(("Demo_NV", "Demo_MS", "Demo_BO")) for n in names)
    assert {q["to"] for q in page.served.duplicates} == {"Demo_AM01"}


def test_two_ticked_accounts_open_exactly_two_cards_even_after_a_double_click(feed):
    page = feed()
    open_peru(page)
    expect(go(page)).to_have_text("Open 1 card in Builder")
    acc(page, "Demo_AM01").locator("input").uncheck()
    expect(go(page)).to_have_text("Open 0 cards in Builder")
    expect(go(page)).to_be_disabled()
    for name in ("Demo_AM01", "Demo_AM07"):
        acc(page, name).locator("input").check()
    expect(go(page)).to_have_text("Open 2 cards in Builder")
    go(page).dblclick()
    expect(panel(page)).to_have_count(0)
    page.wait_for_timeout(500)
    assert cards(page) == ["Mexico|Demo_AM07", "Peru|Demo_AM01"]
    assert [q["to"] for q in page.served.duplicates][1:] == ["Demo_AM01", "Demo_AM07"]
    assert not page.errors, page.errors


def test_a_card_that_fails_is_named_and_the_retry_does_not_repeat_the_good_one(feed):
    page = feed()
    page.served.refuse = {"Demo_AM07": 1}
    open_peru(page)
    acc(page, "Demo_AM07").locator("input").check()
    go(page).click()
    expect(panel(page).get_by_role("alert")).to_contain_text("Not opened: PE_Demo_Offer_1 → Demo_AM07: Demo refusal.")
    expect(panel(page).get_by_role("status")).to_have_text("1 card is open in Builder.")
    expect(go(page)).to_have_text("Open 1 card in Builder")
    expect(acc(page, "Demo_AM01")).to_contain_text("card opened")
    assert cards(page) == ["Peru|Demo_AM01"]
    go(page).click()
    expect(panel(page)).to_have_count(0)
    assert cards(page) == ["Mexico|Demo_AM07", "Peru|Demo_AM01"]


def test_a_card_that_differs_from_what_the_panel_said_is_not_opened(feed):
    page = feed()
    open_peru(page)
    page.served.card = unknown_card
    go(page).click()
    expect(panel(page).get_by_role("alert")).to_contain_text("has changed")
    expect(page.locator(".cb-slot")).to_have_count(0)
    assert facts(page)["Budget"] == "Not known"
    go(page).click()
    expect(page.locator(".cb-slot")).to_have_count(1)


def test_a_campaign_that_cannot_be_read_says_why_and_can_be_tried_again(feed):
    answers = [(500, "Demo read error.")]
    page = feed()
    real = page.served.route

    def route(r):
        if urlparse(r.request.url).path == DUPLICATE and answers:
            status, text = answers.pop()
            return r.fulfill(status=status, json={"error": text})
        return real(r)

    page.unroute("**/*")
    page.route("**/*", route)
    open_peru(page)
    expect(panel(page).get_by_role("alert").first).to_contain_text("Demo read error.")
    expect(go(page)).to_be_disabled()
    panel(page).get_by_role("button", name="Try again").click()
    expect(go(page)).to_be_enabled()


def rows_js(*wanted):
    """Feed rows as the bulk bar of ACL-3631 passes them."""
    return f"""async () => {{ const d = await (await fetch('/api/company-traffic')).json();
        const rows = {json.dumps(wanted)}.map(([account, adset]) => d.rows.find(r => r.account === account && r.adset === adset));
        rows.forEach(r => r.buyer_name = 'Demo buyer'); window.aclDuplicatePanel.open(rows, null); }}"""


def test_several_campaigns_make_campaigns_times_accounts_cards(feed):
    page = feed()
    page.evaluate(rows_js(["Demo_MS11", "PE_Demo_Offer_1"], ["Demo_BO11", "PE_Demo_Offer_2"]))
    expect(panel(page).locator("h2")).to_have_text("2 campaigns")
    expect(panel(page).locator(".dp-camp")).to_have_count(2)
    acc(page, "Demo_AM05").locator("input").check()
    expect(go(page)).to_have_text("Open 4 cards in Builder")
    go(page).click()
    expect(page.locator(".cb-slot")).to_have_count(4)
    assert cards(page) == ["Peru|Demo_AM01", "Peru|Demo_AM01", "Peru|Demo_AM05", "Peru|Demo_AM05"]


def test_two_ad_sets_of_one_saved_campaign_make_one_card_per_account(feed):
    page = feed(card=lambda adset: known_card(adset, "Demo one campaign"))
    page.evaluate(rows_js(["Demo_BO11", "PE_Demo_Offer_1"], ["Demo_BO11", "PE_Demo_Offer_2"]))
    expect(panel(page).locator("h2")).to_have_text("1 campaign")
    expect(go(page)).to_have_text("Open 1 card in Builder")


def test_names_from_people_stay_text(feed):
    page = feed(card=lambda adset: {**known_card(adset, EVIL), "source": EVIL},
                accounts=[*ACCOUNTS, (EVIL, "Peru", "")])
    open_peru(page)
    expect(panel(page).locator("h2")).to_have_text(EVIL)
    expect(acc(page, EVIL)).to_have_count(1)
    assert page.evaluate("window.__pwned") is None


def test_escape_returns_the_focus_to_the_button_and_tab_stays_inside(feed):
    page = feed()
    button = open_peru(page)
    name = button.get_attribute("data-f")
    assert page.evaluate("document.activeElement.getAttribute('aria-label')") == "Close"
    for key in ["Tab"] * 25 + ["Shift+Tab"] * 25:
        page.keyboard.press(key)
        assert page.evaluate("!!document.activeElement.closest('dialog.dp')"), key
    button.evaluate("b => window.__was = b")
    page.evaluate("aclCompanyTraffic.reload()")
    page.wait_for_function("!document.contains(window.__was)")
    expect(panel(page)).to_have_count(1)
    page.keyboard.press("Escape")
    expect(page.locator("dialog.dp")).to_have_count(0)
    assert page.evaluate("document.activeElement.getAttribute('data-f')") == name
    page.keyboard.press("Enter")
    panel(page).get_by_role("button", name="Close").click()
    assert page.evaluate("document.activeElement.getAttribute('data-f')") == name


def test_a_redraw_of_the_feed_keeps_the_panel_the_ticks_and_the_focus(feed):
    page = feed()
    open_peru(page)
    acc(page, "Demo_AM07").locator("input").check()
    acc(page, "Demo_AM07").locator("input").focus()
    asked = len(page.served.asked)
    with page.expect_response(lambda r: urlparse(r.url).path == "/api/company-traffic"):
        page.evaluate("aclCompanyTraffic.reload()")
    page.wait_for_timeout(300)
    assert len(page.served.asked) == asked + 1
    expect(acc(page, "Demo_AM07").locator("input")).to_be_checked()
    expect(go(page)).to_have_text("Open 2 cards in Builder")
    assert page.evaluate("document.activeElement.closest('.dp-acc').textContent.includes('Demo_AM07')")


def test_a_campaign_of_several_ad_sets_offers_only_duplicate_on_its_campaign_row(feed):
    page = feed()

    def joined(data):
        first = data["adsets"][0]["parent"]
        data["adsets"] = [{**a, "parent": first} for a in data["adsets"]]
        data["campaigns"] = data["campaigns"][:1]
        return data

    page.served.answers["Demo_AM01"] = joined
    account(page, "Demo_AM01", "Peru").click()
    box = page.locator("#ct-body .ct-actions[data-only=\"duplicate\"]")
    expect(box.locator("button")).to_have_text(["Duplicate"])
    box.locator("button").click()
    expect(panel(page)).to_have_count(1)
    expect(panel(page).locator(".dp-camp")).not_to_contain_text("Only ad set")          # its composition is saved: all of it is copied


def in_one_campaign(name):
    def joined(data):
        first = data["adsets"][0]["parent"]
        data["adsets"] = [{**a, "parent": first} for a in data["adsets"]]
        data["campaigns"] = [{**data["campaigns"][0], "name": name}]
        return data
    return joined


def test_a_campaign_without_a_saved_composition_says_that_one_ad_set_of_several_is_copied(feed):
    page = feed(card=unknown_card)
    seen = []
    page.served.answers["Demo_AM01"] = lambda data: seen.append(len(data["adsets"])) or in_one_campaign("Demo several")(data)
    account(page, "Demo_AM01", "Peru").click()
    page.locator('#ct-body .ct-actions[data-only="duplicate"] button').click()
    assert seen[-1] > 1
    expect(panel(page).locator(".dp-camp")).to_contain_text(f"Only ad set PE_Demo_Offer_1 of {seen[-1]} is copied.")


def test_ad_sets_of_an_unknown_campaign_are_not_duplicated_together(feed):
    page = feed(card=unknown_card)
    page.served.answers["Demo_AM01"] = in_one_campaign(None)
    account(page, "Demo_AM01", "Peru").click()
    line = page.locator("#ct-body tr.ct-it").first
    expect(line).to_contain_text("Campaign name not known")
    expect(line.locator('[data-ha="duplicate"]')).to_have_count(0)
    line.locator(".ct-branch").click()                                        # it starts opened; closed, it points to its ad sets
    expect(page.locator("#ct-body tr.ct-it")).to_have_count(1)
    expect(line.locator('[data-ha="duplicate"]')).to_have_count(0)
    line.get_by_role("button", name="on Ad sets").click()
    first = page.locator('#ct-body tr.ct-it [data-ha="duplicate"]').first
    first.click()
    expect(panel(page)).to_have_count(1)
    expect(panel(page).locator(".dp-camp")).not_to_contain_text("Only ad set")


def test_ticked_campaigns_also_say_what_is_left_out(feed):
    page = feed(card=unknown_card)
    page.evaluate("""async () => { const d = await (await fetch('/api/company-traffic')).json();
        window.aclDuplicatePanel.open([{ ...d.rows.find(r => r.account === 'Demo_MS11'), ad_sets: 3 }, { ...d.rows.find(r => r.account === 'Demo_BO11'), ad_sets: 1 }], null); }""")
    expect(panel(page).locator(".dp-camp")).to_have_count(2)
    expect(panel(page).get_by_text("of 3 is copied")).to_have_count(1)
    expect(panel(page).get_by_text("Only ad set")).to_have_count(1)


@pytest.mark.parametrize("change", [
    lambda c: c["form"]["fields"].update(budget="900"), lambda c: c["form"]["fields"].update(ad_0_tbody1="Other text"),
    lambda c: c["missing"].append("budget"), lambda c: c["check"].append("age"), lambda c: c.update(currency="EUR"),
    lambda c: c["names"].update(ad_0_creative_file="other.mp4"), lambda c: c.update(name="Demo renamed")])
def test_any_change_since_the_panel_was_drawn_opens_no_card_in_any_account(feed, change):
    page = feed()
    open_peru(page)
    acc(page, "Demo_AM05").locator("input").check()
    expect(go(page)).to_have_text("Open 2 cards in Builder")

    def changed(adset):
        card = known_card(adset)
        change(card)
        return card
    page.served.card = changed
    go(page).click()
    expect(panel(page).get_by_role("alert")).to_contain_text("has changed")
    assert panel(page).get_by_role("alert").inner_text().count("press again") == 1        # two accounts, one message
    expect(go(page)).to_be_enabled()
    expect(page.locator(".cb-slot")).to_have_count(0)                      # not in the second account either
    go(page).click()
    expect(page.locator(".cb-slot")).to_have_count(2)


@pytest.mark.parametrize("first, then", [(unknown_card, known_card), (known_card, unknown_card)])
def test_a_second_press_opens_no_second_card_when_the_campaign_became_known_or_unknown(feed, first, then):
    page = feed(card=first)
    open_peru(page)
    acc(page, "Demo_AM05").locator("input").check()
    expect(go(page)).to_have_text("Open 2 cards in Builder")
    answers = [first, then]                                      # the first account as shown, the second already changed
    page.served.card = lambda adset: (answers.pop(0) if answers else then)(adset)
    go(page).click()
    expect(panel(page).get_by_role("alert")).to_contain_text("has changed")
    expect(panel(page).get_by_role("status")).to_have_text("1 card is open in Builder.")
    expect(acc(page, "Demo_AM01")).to_contain_text("card opened")
    expect(go(page)).to_have_text("Open 1 card in Builder")
    go(page).click()
    expect(panel(page)).to_have_count(0)
    assert cards(page) == ["Peru|Demo_AM01", "Peru|Demo_AM05"]


def test_two_ad_sets_of_one_campaign_stay_opened_when_it_becomes_unknown(feed):
    page = feed(card=lambda adset: known_card(adset, "Demo one campaign"))
    page.evaluate(rows_js(["Demo_BO11", "PE_Demo_Offer_1"], ["Demo_BO11", "PE_Demo_Offer_2"]))
    acc(page, "Demo_AM05").locator("input").check()
    answers = [known_card("PE_Demo_Offer_1", "Demo one campaign")]
    page.served.card = lambda adset: answers.pop() if answers else unknown_card(adset)
    go(page).click()
    expect(panel(page).get_by_role("alert")).to_contain_text("has changed")
    assert cards(page) == ["Peru|Demo_AM01"]
    expect(acc(page, "Demo_AM01")).to_contain_text("card opened")
    acc(page, "Demo_AM05").locator("input").uncheck()
    expect(go(page)).to_have_text("Open 0 cards in Builder")     # both ad sets were in the opened card


def test_an_ad_set_is_not_lost_when_two_unknown_rows_turn_out_to_be_one_campaign(feed):
    page = feed(card=unknown_card)
    page.evaluate(rows_js(["Demo_BO11", "PE_Demo_Offer_1"], ["Demo_BO11", "PE_Demo_Offer_2"]))
    expect(go(page)).to_have_text("Open 2 cards in Builder")
    answers = [unknown_card]                                     # the card of the first row opens, then the campaign is saved
    page.served.card = lambda adset: (answers.pop() if answers else lambda a: known_card(a, "Demo one campaign"))(adset)
    go(page).click()
    expect(panel(page).get_by_role("alert")).to_contain_text("has changed")
    assert cards(page) == ["Peru|Demo_AM01"]
    # the first row is still shown as it was opened; the second is the saved campaign and is not in any card
    expect(go(page)).to_have_text("Open 1 card in Builder")
    go(page).click()
    expect(panel(page)).to_have_count(0)
    assert cards(page) == ["Peru|Demo_AM01", "Peru|Demo_AM01"]


def test_a_part_of_a_campaign_in_a_card_is_said_and_the_whole_can_still_be_opened(feed):
    page = feed(card=unknown_card)
    page.evaluate(rows_js(["Demo_BO11", "PE_Demo_Offer_1"], ["Demo_BO11", "PE_Demo_Offer_2"]))
    acc(page, "Demo_AM05").locator("input").check()
    answers = [unknown_card]                                     # A -> AM01 opens; A -> AM05 and B are already the saved campaign
    page.served.card = lambda adset: (answers.pop() if answers else lambda a: known_card(a, "Demo one campaign"))(adset)
    go(page).click()
    expect(panel(page).get_by_role("alert")).to_contain_text("has changed")
    expect(panel(page)).to_contain_text("A card with a part of this campaign is already open in Demo_AM01. The next card has the whole campaign.")
    expect(acc(page, "Demo_AM01")).not_to_contain_text("card opened")
    expect(go(page)).to_have_text("Open 2 cards in Builder")
    go(page).click()
    expect(panel(page)).to_have_count(0)
    assert cards(page) == ["Peru|Demo_AM01", "Peru|Demo_AM01", "Peru|Demo_AM05"]


def test_with_another_buyer_in_workspace_the_panel_says_what_to_do(feed):
    page = feed()
    page.evaluate("""() => {                                 // the account map of the page, as the server marks it
      const map = document.getElementById('ct-own-accounts');
      map.textContent = JSON.stringify({ ...JSON.parse(map.textContent), other_buyer: true });
      window.aclCompanyTraffic.reload();
    }""")
    page.wait_for_function("window.aclCompanyTraffic.otherBuyer() !== ''")
    open_peru(page)
    expect(panel(page).locator(".dp-camp dl")).to_have_count(1)
    expect(panel(page)).to_contain_text("Choose your own name in Workspace to open cards in Builder.")
    expect(go(page)).to_be_disabled()
    assert facts(page)["Ad sets"] == "2"                                   # what is copied is still shown


@pytest.mark.parametrize("font", FONTS)
@pytest.mark.parametrize("width, theme", [(1600, ""), (1440, ""), (1366, "dark"), (390, "")])
def test_the_panel_fits(feed, width, theme, font):
    page = feed(width, font, theme)
    open_peru(page)
    expect(go(page)).to_be_enabled()
    box = panel(page).bounding_box()
    assert abs(box["x"] + box["width"] - width) <= 1 and box["height"] == 900
    assert abs(box["width"] - min(410, width)) <= 1
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    assert panel(page).evaluate("d => [...d.querySelectorAll('*')].filter(n => n.getBoundingClientRect().right > d.getBoundingClientRect().right + 1).length") == 0
    assert panel(page).locator(".dp-body").evaluate("n => n.scrollWidth <= n.clientWidth")
    assert go(page).bounding_box()["y"] + go(page).bounding_box()["height"] <= 900


SHOTS = os.environ.get("ACL_SHOTS")


@pytest.mark.skipif(not SHOTS, reason="screenshots on request")
@pytest.mark.parametrize("width, theme, tag", [(1600, "", "1600"), (1366, "dark", "1366-dark"), (390, "", "390")])
def test_screenshots(feed, width, theme, tag):
    for name, card, both in (("known", known_card, False), ("unknown", unknown_card, False), ("two-accounts", known_card, True)):
        page = feed(width, "", theme, card=card)
        open_peru(page)
        expect(go(page)).to_be_enabled()
        if both:
            acc(page, "Demo_AM07").locator("input").check()
        page.screenshot(path=f"{SHOTS}/panel-{name}-{tag}.png")
