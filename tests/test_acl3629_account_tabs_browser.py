"""ACL-3629: an account of Company traffic opens in place with Campaigns, Ad sets and Ads. Offline browser, invented data.

The stand serves ``/api/company-traffic/account`` itself; a request it does not know fails the test."""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect

from src.analysis_agent import campaign_inventory as ci
from src.web import account_contents as ac, cache, company_traffic as ct, buyer as buyer_module
from tests import _acl3554_home_site as site
from tests.test_acl3554_home_browser import FONTS, choose, market  # noqa: F401
from tests.test_builder_duplicate_buttons import browser  # noqa: F401
from tests.test_web_home import EMAIL

ACCOUNT_PATH = "/api/company-traffic/account"
# What the page asks on its own when it opens; none of it is the contents of an account.
PAGE_ASKS = {"/account-refresh/page-open", "/account-refresh/state", "/acl/update/check", "/api/ad-copy", "/api/builder-hidden",
             "/api/builder-state", "/api/buyer-feed", "/api/buyers", "/api/company-traffic", "/api/connections", "/api/creatives",
             "/api/lead-assign/state", "/api/my-buyers/state", "/api/user-accounts/sync", "/api/user-assign/local-hub-notes",
             "/campaign-commands/availability", "/campaign-inventory/status", "/multilogin-slots-repair", "/multilogin-token-expiry",
             "/multilogin-token-status", "/rules/overview", "/warm/settings", "/warm/state", "/goals"}
ME = "alex moor"
# Demo_AM01: two own campaigns of one ad set each. Demo_AM04: one. Demo_NV21 / Demo_BO11: other buyers'.
LAUNCHES = [*site.LAUNCHES, (4, "Peru", "Demo_LATE", 9, 0, 7, 0)]


def item(key, parent, name, rows, currency="USD", **more):
    return {"key": key, "parent": parent, "name": name, "id": None, "status": None, "effective_status": None,
            "unsure": False, "currency": currency, **ac._numbers(rows, True), "vs_goal_pct": None, **more}  # noqa: SLF001


def contents_of(rows, account, buyer, country, mine):
    """An answer in the shape of ``account_contents``: a campaign per ad set, two ads in each."""
    rows = [r for r in rows if r["account"] == account and r["buyer"] == buyer and (not country or r["country"] == country)]
    campaigns, adsets, ads = [], [], []
    for r in rows:
        name, spend = r["adset"], r["spend"]
        budget = {"kind": "daily", "amount": 55.0, "currency": "USD"} if mine else None
        campaigns.append(item(f"c:{name}", None, f"Demo Campaign {name}", [r], unknown=False, budget=None))
        adsets.append(item(f"s:name:{name}", f"c:{name}", name, [r], budget=budget))
        half = {**r, "spend": spend / 2, "leads": r["leads"] // 2, "ftds": r["ftds"] // 2, "net": r["net"] / 2}
        rest = {**r, "spend": spend - half["spend"], "leads": r["leads"] - half["leads"],
                "ftds": r["ftds"] - half["ftds"], "net": r["net"] - half["net"]}
        ads.append(item(f"s:name:{name}/name:1", f"s:name:{name}", f"Demo ad one {name}", [half]))
        ads.append(item(f"s:name:{name}/name:2", f"s:name:{name}", f"Demo ad two {name}", [rest]))
    return {"period": {}, "account": account, "buyer": buyer, "mine": mine, "stats_available": True, "currency": "USD",
            "totals": ac._numbers(rows, True), "names": "ok", "saved_at": None, "saved_partial": False,  # noqa: SLF001
            "campaigns": campaigns, "adsets": adsets, "ads": ads}


class Stand(site.Site):
    """``answers[account]``: a function of the made answer, or (status, JSON). ``holding``: answers wait for ``release``."""

    def __init__(self, html, traffic):
        super().__init__(html, traffic)
        self.contents: list[dict] = []          # the query of every request for contents
        self.answers, self.holding, self.held = {}, False, []
        self.unknown, self.writes, self.targets = [], [], []
        self.lists = {}         # account -> its summary in /account-refresh/state

    def made(self, query):
        data = contents_of(self.traffic["rows"], query["account"], query["buyer"], query.get("country", ""), query["buyer"] == ME)
        change = self.answers.get(query["account"])
        if isinstance(change, tuple):
            return change
        return 200, change(data) if change else data

    def release(self, count=1):
        for _ in range(count):
            route, query = self.held.pop(0)
            status, data = self.made(query)
            route.fulfill(status=status, json=data)

    def route(self, r):
        url = urlparse(r.request.url)
        query = {k: v if k == "also" else v[0] for k, v in parse_qs(url.query).items()}
        if r.request.resource_type in ("fetch", "xhr"):
            if url.path == ACCOUNT_PATH:
                self.contents.append(query)
                assert set(query) <= {"account", "buyer", "country", "date_from", "date_to", "also"}, query
                if self.holding:
                    self.held.append((r, query))
                    return None
                status, data = self.made(query)
                return r.fulfill(status=status, json=data)
            if url.path == "/account-refresh/state":
                return r.fulfill(json={"ok": True, "queued": [], "rows": {}, "holds": {}, "accounts": self.lists})
            if url.path == "/account-refresh/request":       # ACL-3759: opening an own account asks; here it is fresh
                return r.fulfill(json={"ok": True, "queued": False, "reason": "fresh"})
            if url.path == "/api/company-traffic/target":
                self.targets.append(query)
                return r.fulfill(json={"ok": False, "account": query["account"], "reason": "Invented refusal."})
            if url.path == "/campaign-commands/availability":
                return r.fulfill(json={"available": True})
            if url.path not in PAGE_ASKS and not (self.lists and url.path in ("/campaign-inventory/tree", "/rules/cells")):   # My campaigns
                self.unknown.append(url.path)
                return r.fulfill(status=404, json={})
            if r.request.method == "POST":
                self.writes.append(url.path)
        return super().route(r)


@pytest.fixture
def feed(browser, monkeypatch, tmp_path):  # noqa: F811
    contexts, stands = [], []

    def make(width=1440, font="", traffic=None, accounts=site.MY_ACCOUNTS, theme=""):
        view = site.amap(monkeypatch, tmp_path, accounts)
        served = Stand(site.render(monkeypatch, tmp_path, view, "", EMAIL),
                       site.answer(site.frame(LAUNCHES)) if traffic is None else traffic)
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


def account(page, name, country=""):
    """The button of an account line; its country is opened first."""
    if country:
        head = page.locator(f'#ct-body [data-ct-country="{country}"]')
        if head.get_attribute("aria-expanded") != "true":
            head.click()
    scope = f'[data-ct-account*=\'"{country}",\']' if country else "[data-ct-account]"
    return page.locator(f"#ct-body {scope}").filter(has_text=name)


def inside(page, name):
    key = page.locator("#ct-body [data-ct-account]").filter(has_text=name).first.get_attribute("data-ct-account")
    return page.locator(f"#ct-body tr.ct-inside[data-of='{key}']")


def opened(page, name, country):
    account(page, name, country).click()
    box = inside(page, name)
    expect(box.locator('[role="tab"]')).to_have_count(3)
    return box


def tab(box, name):
    return box.get_by_role("tab", name=name + " ")


def rows_of(box):
    return box.locator('[role="tabpanel"]:visible tr.ct-it')


def number(text):
    return int(text.replace("$", "").replace(",", ""))


def feed_rows(page):
    return page.locator("#ct-body tr.ct-row")


@pytest.mark.parametrize("name, country, mine", [("Demo_AM01", "Peru", True), ("Demo_BO11", "Peru", False)])
def test_own_and_other_accounts_open_with_three_tabs_whose_counts_equal_their_rows(feed, name, country, mine):
    page = feed()
    box = opened(page, name, country)
    expect(box.locator('[role="tab"]')).to_have_text(["Campaigns 2", "Ad sets 2", "Ads 4"])
    line = page.locator("#ct-body tr.ct-acct").filter(has_text=name).locator("td").all_inner_texts()
    for label, count in (("Campaigns", 2), ("Ad sets", 2), ("Ads", 4)):
        tab(box, label).click()
        expect(tab(box, label)).to_have_attribute("aria-selected", "true")
        expect(rows_of(box)).to_have_count(count)
        cells = rows_of(box).evaluate_all("rows => rows.map(r => [...r.cells].map(c => c.innerText.trim()))")
        for column in (1, 2, 3, 7):                       # spend, leads, FTDs, net deposit add up to the account line
            assert sum(number(c[column]) for c in cells) == number(line[column + 1]), (label, column)
    expect(box.locator("thead th").first).to_have_text("Name")
    assert box.locator("thead th").all_inner_texts()[:10] == ["Name", "Spend", "Leads", "FTDs", "CPL", "CPA", "CR",
                                                              "Net Deposit", "PV", "Budget / day"]
    assert page.served.contents == [{"account": name, "buyer": ME if mine else "ben ortega", "country": country,
                                     "date_from": "2026-12-01", "date_to": "2026-12-28"}]
    assert not page.errors, page.errors


def test_only_an_opened_account_is_asked_for_and_its_answer_is_kept(feed):
    page = feed()
    for view in ("board", "compact", "list"):
        page.locator(f'[data-ct-view="{view}"]').click()
    page.locator('#ct-body [data-ct-country="Mexico"]').click()
    market(page, "Latam")
    market(page, "All")
    page.wait_for_timeout(300)
    assert page.served.contents == []
    box = opened(page, "Demo_AM01", "Peru")
    for label in ("Ads", "Ad sets", "Campaigns"):
        tab(box, label).click()
    button = account(page, "Demo_AM01", "Peru")
    button.click()
    expect(inside(page, "Demo_AM01")).to_have_count(0)
    button.click()
    expect(rows_of(inside(page, "Demo_AM01"))).to_have_count(2)
    market(page, "GCC")
    market(page, "All")
    page.locator('[data-ct-view="board"]').click()
    page.locator('[data-ct-view="list"]').click()
    expect(rows_of(inside(page, "Demo_AM01"))).to_have_count(2)
    assert [q["account"] for q in page.served.contents] == ["Demo_AM01"]
    assert not page.errors, page.errors


def test_loading_keeps_the_rows_of_the_feed_and_at_most_three_are_read_at_once(feed):
    page = feed()
    page.served.holding = True
    account(page, "Demo_AM01", "Peru").click()
    box = inside(page, "Demo_AM01")
    expect(box.get_by_role("status")).to_have_text("Loading campaigns, ad sets and ads…")
    expect(box.locator('[role="tab"]')).to_have_count(0)
    expect(feed_rows(page)).to_have_count(2)                    # what was known stays while it loads
    for name in ("Demo_BO11", "Demo_MS11", "Demo_NV21", "Demo_OH51"):
        account(page, name, "Peru").click()
    page.wait_for_timeout(500)
    assert len(page.served.contents) == 3
    account(page, "Demo_OH51", "Peru").click()                  # closed while it waited: never asked
    page.served.release(1)
    expect(box.locator('[role="tab"]')).to_have_count(3)
    page.wait_for_timeout(300)
    assert [q["account"] for q in page.served.contents][3:] == ["Demo_NV21"]
    page.served.release(3)
    expect(page.locator("#ct-body [role=tablist]")).to_have_count(4)
    expect(feed_rows(page)).to_have_count(0)
    assert len(page.served.contents) == 4 and not page.errors, page.errors


def test_a_failed_read_says_so_in_its_account_and_retry_reads_again(feed):
    page = feed()
    page.served.answers["Demo_AM01"] = (500, {"error": "The account could not be read. Try again in a minute."})
    account(page, "Demo_AM01", "Peru").click()
    box = inside(page, "Demo_AM01")
    expect(box.get_by_role("alert")).to_contain_text("The account could not be read. Try again in a minute.")
    expect(feed_rows(page)).to_have_count(2)
    other = opened(page, "Demo_BO11", "Peru")                   # the rest of the feed works
    expect(rows_of(other)).to_have_count(2)
    del page.served.answers["Demo_AM01"]
    box.get_by_role("button", name="Retry").press("Enter")
    expect(box.locator('[role="tab"]')).to_have_count(3)
    expect(account(page, "Demo_AM01", "Peru")).to_be_focused()
    assert [q["account"] for q in page.served.contents] == ["Demo_AM01", "Demo_BO11", "Demo_AM01"]
    assert not page.errors, page.errors


def test_closing_a_failed_account_and_opening_it_again_reads_again(feed):
    page = feed()
    page.served.answers["Demo_AM01"] = (500, {})
    button = account(page, "Demo_AM01", "Peru")
    button.click()
    expect(inside(page, "Demo_AM01").get_by_role("alert")).to_contain_text("The account could not be read.")
    button.click()
    del page.served.answers["Demo_AM01"]
    button.click()
    expect(inside(page, "Demo_AM01").locator('[role="tab"]')).to_have_count(3)
    assert len(page.served.contents) == 2


@pytest.mark.parametrize("names, words", [("incomplete", "The campaign history is incomplete: older campaigns are not loaded. Some campaign names could not be checked"),
                                          ("unavailable", "Campaign names could not be loaded. Ad sets and ads are shown.")])
def test_names_that_could_not_be_loaded_are_one_line_and_ad_sets_are_still_shown(feed, names, words):
    page = feed()
    page.served.answers["Demo_BO11"] = lambda d: {**d, "names": names}
    box = opened(page, "Demo_BO11", "Peru")
    expect(box.locator(".ct-note")).to_have_count(1)
    expect(box.locator(".ct-note")).to_contain_text(words)
    tab(box, "Ad sets").click()
    expect(rows_of(box)).to_have_count(2)


def test_a_partly_saved_list_is_said_and_an_empty_account_says_so_in_each_tab(feed):
    page = feed()
    page.served.answers["Demo_AM05"] = lambda d: {**d, "saved_partial": True}
    box = opened(page, "Demo_AM05", "Peru")                       # own, no traffic at all
    expect(box.locator(".ct-note").first).to_have_text("The saved campaign list of this account is not complete.")
    expect(box.locator('[role="tab"]')).to_have_text(["Campaigns 0", "Ad sets 0", "Ads 0"])
    for label, words in (("Campaigns", "No campaigns"), ("Ad sets", "No ad sets"), ("Ads", "No ads")):
        tab(box, label).click()
        expect(box.locator('[role="tabpanel"]:visible')).to_have_text(words + " for this period.")
    assert page.served.contents[0]["account"] == "Demo_AM05"
    assert not page.errors, page.errors


def test_an_account_of_another_buyer_without_any_traffic_does_not_open(feed):
    data = site.answer(site.frame(LAUNCHES))
    data["accounts_without_spend"] = {"available": True, "items": [
        {"buyer": "nora vale", "country": "Peru", "code": "PE", "market": "Latam", "account": "Demo_IDLE", "mine": False}]}
    page = feed(traffic=data)
    line = page.locator("#ct-body tr.ct-acct").filter(has_text="Demo_IDLE")
    expect(line.locator("button")).to_have_count(0)
    late = account(page, "Demo_LATE", "Peru")                     # late money only is traffic: it opens
    expect(late).to_contain_text("stopped")
    late.click()
    expect(inside(page, "Demo_LATE").locator('[role="tab"]')).to_have_count(3)


def unsure(data):
    """The first campaign, ad set and ad of the answer have no numbers of their own; the second have some."""
    for level in ("campaigns", "adsets", "ads"):
        data[level][0].update(unsure=True, spend=None, leads=None, ftds=None, net=None, cpl=None, cpa=None)
        data[level][1].update(unsure=True)
    data["campaigns"][0]["name"] = None
    return data


@pytest.mark.parametrize("width", [1440, 390])
def test_unknown_numbers_are_a_dash_with_a_reason_that_can_be_read_without_hover(feed, width):
    page = feed(width=width)
    page.served.answers["Demo_AM01"] = unsure
    box = opened(page, "Demo_AM01", "Peru")
    row = rows_of(box).first
    assert row.locator("td").all_inner_texts()[1:9] == ["—"] * 8
    expect(row.locator("b")).to_have_text("Campaign name not known")
    chip = row.get_by_role("button", name="Numbers unknown")
    why = chip.get_attribute("title")
    assert why.endswith("so the numbers are not known.")
    expect(row.locator(f'td[title="{why}"]')).to_have_count(8)          # and on hover of every dash
    expect(row.locator(".ct-why")).to_have_count(0)
    chip.press("Enter")
    expect(row.locator(".ct-why")).to_have_text(why)
    expect(chip).to_have_attribute("aria-expanded", "true")
    expect(rows_of(box).last.get_by_role("button", name="May be more")).to_be_visible()             # the second campaign
    if width == 390:
        expect(row.locator(".ct-nums")).to_contain_text("— leads · — FTDs")
    page.evaluate("window.aclCompanyTraffic.takeAccounts(document)")
    chip.press("Enter")
    expect(row.locator(".ct-why")).to_have_count(0)
    assert not page.errors, page.errors


def twins(data):
    for c in data["campaigns"]:
        c["name"] = "Demo Twin"
    return data


def test_campaigns_of_one_name_look_different(feed):
    page = feed()
    page.served.answers["Demo_BO11"] = twins
    box = opened(page, "Demo_BO11", "Peru")
    expect(rows_of(box).locator(".ct-under")).to_have_text([
        "1 of 2 with this name · Ad sets: PE_Demo_Offer_1", "2 of 2 with this name · Ad sets: PE_Demo_Offer_2"])
    tab(box, "Ad sets").click()
    expect(rows_of(box).locator(".ct-under")).to_have_text(["Campaign: Demo Twin"] * 2)
    tab(box, "Ads").click()
    expect(rows_of(box).locator(".ct-under").first).to_have_text("Ad set: PE_Demo_Offer_1")


def test_own_actions_and_budget_stand_on_the_campaign_of_one_ad_set_and_on_the_ad_set(feed):
    page = feed()
    box = opened(page, "Demo_AM01", "Peru")
    first = rows_of(box).first
    expect(first.locator("td").last.get_by_role("button")).to_have_text(["Raise budget", "Stop", "Duplicate"])
    expect(first.locator("td").nth(9)).to_have_text("$55")        # the ad set's daily budget
    first.get_by_role("button", name="Stop").click()
    expect(page.locator("dialog[open]")).to_contain_text("Invented refusal.")
    assert (page.served.targets[-1]["account"], page.served.targets[-1]["adset"]) == ("Demo_AM01", "PE_Demo_Offer_1")
    page.keyboard.press("Escape")
    tab(box, "Ad sets").click()
    expect(rows_of(box).get_by_role("button", name="Stop")).to_have_count(2)
    tab(box, "Ads").click()
    expect(rows_of(box).get_by_role("button")).to_have_count(0)
    other = opened(page, "Demo_BO11", "Peru")
    expect(rows_of(other).first.locator("td").last.get_by_role("button")).to_have_text(["Duplicate"])
    assert not [p for p in page.served.writes if "command" in p]
    assert not page.errors, page.errors


def two_ad_sets(data):
    """Both ad sets in one campaign, and the budget on the campaign."""
    one = data["campaigns"][0]
    one.update(name="Demo Shared", budget={"kind": "daily", "amount": 90.0, "currency": "USD"},
               **{k: data["campaigns"][0][k] + data["campaigns"][1][k] for k in ("spend", "leads", "ftds", "net")})
    for a in data["adsets"]:
        a.update(parent=one["key"], budget={"kind": "inherited", "amount": None, "currency": "USD"})
    data["campaigns"] = [one]
    return data


def test_a_campaign_of_several_ad_sets_points_to_them_and_loses_no_action(feed):
    page = feed()
    page.served.answers["Demo_AM01"] = two_ad_sets
    box = opened(page, "Demo_AM01", "Peru")
    row = rows_of(box).first
    expect(row.locator(".ct-actions button")).to_have_text(["Duplicate"])       # ACL-3632; Raise and Stop stay on Ad sets
    expect(row.locator("td").nth(9)).to_have_text("$90")
    link = row.locator(".ct-link")
    expect(link).to_contain_text("on Ad sets")
    link.press("Enter")
    expect(tab(box, "Ad sets")).to_be_focused()
    expect(tab(box, "Ad sets")).to_have_attribute("aria-selected", "true")
    expect(rows_of(box).locator(".ct-actions")).to_have_count(2)
    # the ad sets inherit the campaign's budget: the one the feed knows for them is shown
    assert rows_of(box).evaluate_all("rows => rows.map(r => r.cells[9].innerText)") == ["$40", "$30"]


def test_check_cpl_stays_and_a_feed_row_without_an_ad_set_keeps_its_buttons(feed):
    data = site.answer(site.frame([(0, "Mexico", "Demo_AM06", 1, 130, 4, 0), (0, "Mexico", "Demo_AM06", 2, 20, 1, 0)]))
    page = feed(traffic=data)
    page.served.answers["Demo_AM06"] = lambda d: {**d, "adsets": d["adsets"][:1]}
    box = opened(page, "Demo_AM06", "Mexico")
    first = rows_of(box).first
    first.get_by_role("button", name="Check CPL").click()
    expect(first.locator(".ct-why")).to_contain_text("is above the")
    tab(box, "Ad sets").click()
    expect(rows_of(box)).to_have_count(1)
    left = box.locator(".ct-left")
    expect(left).to_contain_text("MX_Demo_Offer_2")
    expect(left.get_by_role("button")).to_have_text(["Raise budget", "Stop", "Duplicate"])


def test_expand_all_and_collapse_all_read_nothing_and_start_nothing(feed):
    page = feed()
    writes = list(page.served.writes)
    page.get_by_role("button", name="Expand all", exact=True).first.click()
    expect(page.locator('#ct-body [data-ct-country][aria-expanded="false"]')).to_have_count(0)
    expect(feed_rows(page)).to_have_count(len(page.served.traffic["rows"]) - 1)      # the stopped one has no row
    expect(page.locator("#ct-body tr.ct-inside")).to_have_count(0)
    page.wait_for_timeout(500)
    assert page.served.contents == [] and page.served.writes == writes
    line = page.locator("#ct-body tr.ct-acct").filter(has_text="Demo_BO11")
    line.get_by_role("button", name="Show campaigns, ad sets and ads of Demo_BO11").press("Enter")
    expect(inside(page, "Demo_BO11").locator('[role="tab"]')).to_have_count(3)
    expect(account(page, "Demo_BO11")).to_be_focused()
    assert [q["account"] for q in page.served.contents] == ["Demo_BO11"]
    page.get_by_role("button", name="Collapse all", exact=True).first.click()
    expect(page.locator('#ct-body [data-ct-country][aria-expanded="true"]')).to_have_count(0)
    expect(page.locator("#ct-body tr.ct-acct")).to_have_count(0)
    page.locator('#ct-body [data-ct-country="Peru"]').click()
    expect(page.locator('#ct-body [data-ct-account][aria-expanded="true"]')).to_have_count(0)
    assert len(page.served.contents) == 1 and page.served.writes == writes
    assert not page.errors, page.errors


def test_a_chosen_advice_reads_nothing_until_an_account_is_opened_by_hand(feed):
    page = feed()
    for advice in ("raise", "stop", "check", "stop"):
        page.locator(f'[data-ct-advice="{advice}"]').click()
    want = [r for r in page.served.traffic["rows"] if r["advice"] == "stop"]
    expect(feed_rows(page)).to_have_count(len(want))
    page.wait_for_timeout(500)
    assert page.served.contents == []
    button = account(page, "Demo_NV21")
    expect(button).to_have_attribute("aria-expanded", "true")
    button.click()
    button.click()
    box = inside(page, "Demo_NV21")
    expect(box.locator(".ct-note")).to_have_text(["Everything in this account is shown, not only Stop."])
    expect(box.locator('[role="tab"]')).to_have_count(3)
    assert [q["account"] for q in page.served.contents] == ["Demo_NV21"]
    page.get_by_role("button", name="Collapse all", exact=True).first.click()
    expect(page.locator('#ct-body [data-ct-account][aria-expanded="true"]')).to_have_count(0)
    page.get_by_role("button", name="Expand all", exact=True).first.click()
    expect(feed_rows(page)).to_have_count(len(want))
    assert len(page.served.contents) == 1 and not page.errors, page.errors


def test_a_new_period_drops_the_answers_and_a_late_one_is_never_drawn(feed):
    page = feed()
    opened(page, "Demo_BO11", "Peru")
    page.locator('#ct-body [data-ct-country="Kuwait"]').click()
    opened(page, "Demo_NV22", "Kuwait")
    page.locator('#ct-body [data-ct-country="Kuwait"]').click()          # open, but its country is closed now
    page.served.holding = True
    opened_one = account(page, "Demo_AM01", "Peru")
    opened_one.click()
    page.wait_for_timeout(300)
    assert len(page.served.contents) == 3
    old_route, old_query = page.served.held.pop(0)
    page.served.traffic = {**page.served.traffic, "period": {"from": "2026-12-20", "to": "2026-12-28"}}
    page.evaluate("window.aclCompanyTraffic.reload()")
    page.wait_for_function("document.querySelectorAll('#ct-body tr.ct-inside [role=status]').length === 2")
    page.wait_for_timeout(300)
    again = page.served.contents[3:]
    assert sorted(q["account"] for q in again) == ["Demo_AM01", "Demo_BO11"], "Kuwait is not drawn: not asked"
    assert {(q["date_from"], q["date_to"]) for q in again} == {("2026-12-20", "2026-12-28")}
    stale = page.served.made(old_query)[1]
    stale["campaigns"][0]["name"] = "Demo STALE"
    try:
        old_route.fulfill(json=stale)
    except Exception:  # noqa: BLE001 - the page has dropped the request
        pass
    page.wait_for_timeout(500)
    assert "Demo STALE" not in page.locator("#ct-body").inner_text()
    expect(inside(page, "Demo_AM01").get_by_role("status")).to_have_count(1)
    page.served.release(len(page.served.held))
    expect(inside(page, "Demo_AM01").locator('[role="tab"]')).to_have_count(3)
    assert "Demo STALE" not in page.locator("#ct-body").inner_text()
    assert not page.errors, page.errors


def test_an_answer_that_arrives_while_the_feed_is_read_again_is_dropped(feed):
    page = feed()
    page.served.holding = True
    account(page, "Demo_AM01", "Peru").click()
    page.wait_for_timeout(200)
    page.evaluate("""() => { const f = window.fetch; window.__feed = [];
      window.fetch = (u, o) => String(u).startsWith('/api/company-traffic?')
        ? new Promise(done => window.__feed.push(() => done(f(u, o)))) : f(u, o);
      window.aclCompanyTraffic.reload(); }""")
    page.served.release(1)
    page.wait_for_timeout(500)
    expect(inside(page, "Demo_AM01").locator('[role="tab"]')).to_have_count(0)
    page.evaluate("window.__feed.forEach(go => go())")
    page.wait_for_timeout(500)
    assert len(page.served.contents) == 2
    page.served.release(1)
    expect(inside(page, "Demo_AM01").locator('[role="tab"]')).to_have_count(3)


def test_loading_ends_when_the_feed_could_not_be_read_again_meanwhile(feed):
    page = feed()
    page.served.holding = True
    account(page, "Demo_AM01", "Peru").click()
    page.wait_for_timeout(200)
    page.served.status = 500
    page.evaluate("window.aclCompanyTraffic.reload()")
    expect(page.locator("#ct-body .ct-bad")).to_have_count(1)
    page.wait_for_timeout(200)
    page.served.release(len(page.served.held))
    expect(inside(page, "Demo_AM01").locator('[role="tab"]')).to_have_count(3)


def test_tabs_work_with_the_keyboard_and_the_choice_and_focus_survive_a_redraw(feed):
    page = feed()
    box = opened(page, "Demo_AM01", "Peru")
    expect(box.get_by_role("tablist")).to_have_attribute("aria-label", "Contents of Demo_AM01")
    for t in box.get_by_role("tab").all():
        panel = box.locator(f"#{t.get_attribute('aria-controls')}")
        expect(panel).to_have_attribute("role", "tabpanel")
        expect(panel).to_have_attribute("aria-labelledby", t.get_attribute("id"))
    tab(box, "Campaigns").focus()
    for key, name in (("ArrowRight", "Ad sets"), ("ArrowRight", "Ads"), ("ArrowRight", "Campaigns"), ("ArrowLeft", "Ads"),
                      ("Home", "Campaigns"), ("End", "Ads")):
        page.keyboard.press(key)
        expect(tab(box, name)).to_be_focused()
        expect(tab(box, name)).to_have_attribute("aria-selected", "true")
        expect(tab(box, name)).to_have_attribute("tabindex", "0")
        expect(box.locator('[role="tab"][tabindex="-1"]')).to_have_count(2)
        expect(box.locator('[role="tabpanel"]:visible')).to_have_count(1)
    other = opened(page, "Demo_BO11", "Peru")                      # each account has its own choice
    expect(tab(other, "Campaigns")).to_have_attribute("aria-selected", "true")
    tab(box, "Ads").focus()
    page.served.holding = True
    page.evaluate("window.aclCompanyTraffic.reload()")
    expect(box.get_by_role("status")).to_have_count(1)             # read again: the tabs are gone for a moment
    page.wait_for_timeout(200)
    page.served.release(len(page.served.held))
    expect(rows_of(box)).to_have_count(4)
    expect(tab(box, "Ads")).to_have_attribute("aria-selected", "true")
    expect(tab(box, "Ads")).to_be_focused()
    assert not page.errors, page.errors


def many(data):
    one = data["ads"][0]
    data["ads"] = [{**one, "key": f"a:{i}", "name": f"Demo ad {i:02}"} for i in range(60)]
    return data


def test_a_long_tab_shows_25_and_then_the_rest(feed):
    page = feed()
    page.served.answers["Demo_AM01"] = many
    box = opened(page, "Demo_AM01", "Peru")
    tab(box, "Ads").click()
    expect(tab(box, "Ads")).to_have_text("Ads 60")
    expect(rows_of(box)).to_have_count(25)
    box.get_by_role("button", name="Show 35 more").press("Enter")
    expect(rows_of(box)).to_have_count(60)
    expect(rows_of(box).nth(25)).to_be_focused()


def test_one_account_under_two_statistics_names_is_one_list_that_adds_up(feed):
    data = site.answer(site.frame([(0, "Peru", "Demo_AM01", 1, 100, 10, 2), (0, "Peru", "Demo_AM01 PE", 2, 60, 6, 1)]))
    page = feed(traffic=data, accounts=[("Demo_AM01", "Peru", "")])
    box = opened(page, "Demo_AM01", "Peru")
    assert sorted(q["account"] for q in page.served.contents) == ["Demo_AM01", "Demo_AM01 PE"]
    expect(tab(box, "Ads")).to_have_text("Ads 4")
    spends = rows_of(box).evaluate_all("rows => rows.map(r => r.cells[1].innerText)")
    assert sorted(spends) == ["$100", "$60"]
    assert {q["account"]: q["also"] for q in page.served.contents} == {"Demo_AM01": ["Demo_AM01 PE"], "Demo_AM01 PE": ["Demo_AM01"]}


def test_one_ad_set_under_two_statistics_names_is_one_row_with_the_sum(feed):
    data = site.answer(site.frame([(0, "Peru", "Demo_AM01", 1, 100, 10, 2), (0, "Peru", "Demo_AM01 PE", 1, 60, 6, 1)]))
    page = feed(traffic=data, accounts=[("Demo_AM01", "Peru", "")])
    box = opened(page, "Demo_AM01", "Peru")
    for name in ("Campaigns", "Ad sets"):
        tab(box, name).click()
        expect(rows_of(box)).to_have_count(1)
        assert rows_of(box).locator("td").all_inner_texts()[1:6] == ["$160", "16", "3", "$10", "$54"]
    assert "May be more" not in box.inner_text()


@pytest.mark.parametrize("goals, shown", [((100, 200, 100), None), ((100, 100, 100), 100), ((None, 100, None), 100)])
def test_different_goals_of_one_ad_set_give_no_goal(feed, goals, shown):
    names = ("Demo_AM01", "Demo_AM01 PE", "Demo_AM01 SA")
    page = feed(traffic=site.answer(site.frame([(0, "Peru", name, 1, 100, 10, 2) for name in names])), accounts=[("Demo_AM01", "Peru", "")])

    def with_goal(goal):
        return lambda data: {**data, "adsets": [{**a, "goal": goal} for a in data["adsets"]]}
    page.served.answers = {name: with_goal(goal) for name, goal in zip(names, goals)}
    page.evaluate("""() => { const real = window.aclFeedManage.panel;
      window.aclFeedManage.panel = (...a) => { window.__data = a[1]; return real(...a); }; }""")
    expect(rows_of(opened(page, "Demo_AM01", "Peru"))).to_have_count(1)
    assert len(page.served.contents) == 3
    assert page.evaluate("window.__data.adsets.map(a => a.goal)") == [shown]


def test_a_saved_twin_with_unknown_numbers_has_no_buttons(feed):
    page = feed()

    def twin(data):
        own = data["adsets"][0]
        data["adsets"].insert(0, {**own, "key": "s:77", "unsure": True, **dict.fromkeys(("spend", "leads", "ftds", "net", "cpl", "cpa"))})
        return data
    page.served.answers["Demo_AM01"] = twin
    box = opened(page, "Demo_AM01", "Peru")
    tab(box, "Ad sets").click()
    saved = box.locator('tr[data-key="s:77"]')
    expect(saved.get_by_role("button")).to_have_text(["Numbers unknown"])
    expect(rows_of(box).get_by_role("button", name="Stop")).to_have_count(2)


def test_names_that_differ_only_in_spaces_keep_their_own_buttons(feed):
    data = site.answer(site.frame(LAUNCHES))
    first, second = [r for r in data["rows"] if r["account"] == "Demo_AM01"][:2]
    first["adset"], second["adset"] = "Demo  gap", "Demo gap"
    page = feed(traffic=data)
    box = opened(page, "Demo_AM01", "Peru")
    tab(box, "Ad sets").click()
    for name in ("Demo  gap", "Demo gap"):
        row = box.locator(f'tr[data-key="s:name:{name}"]')
        expect(row.get_by_role("button", name="Stop")).to_have_count(1)
        row.get_by_role("button", name="Stop").click()
        expect(page.locator("dialog[open]")).to_contain_text("Invented refusal.")
        assert page.served.targets[-1]["adset"] == name
        page.keyboard.press("Escape")


@pytest.mark.parametrize("before", [None, "a"])
def test_opened_tabs_are_read_again_after_the_list_of_the_account_was_refreshed(feed, before):
    page = feed()
    page.served.lists = {"Demo_AM01": {"state": "done", "revision": before}}
    page.evaluate("window.aclAccountRefresh.load()")
    box = opened(page, "Demo_AM01", "Peru")
    count = len(page.served.contents)

    def renamed(data):
        data["campaigns"][0]["name"] = "Demo renamed in Meta"
        return data
    page.served.answers["Demo_AM01"] = renamed
    page.evaluate("window.aclAccountRefresh.load()")
    page.wait_for_timeout(300)
    assert len(page.served.contents) == count, "nothing new: nothing is read"
    page.served.lists = {"Demo_AM01": {"state": "done", "revision": "b"}}
    page.evaluate("window.aclAccountRefresh.load()")
    expect(rows_of(box).first.locator("b")).to_have_text("Demo renamed in Meta")
    assert len(page.served.contents) == count + 1


def test_twins_with_many_ad_sets_and_long_tabs_stay_short(feed):
    page = feed()

    def big(data):
        one, other = data["campaigns"][:2]
        one["name"] = other["name"] = "Demo Twin"
        data["adsets"] = [{**data["adsets"][0], "key": f"s:{i}", "name": f"Demo set {i}"} for i in range(300)]
        data["ads"] = [{**data["ads"][0], "key": f"a:{i}", "parent": "s:1", "name": f"Demo ad {i}"} for i in range(12000)]
        return data
    page.served.answers["Demo_AM01"] = big
    box = opened(page, "Demo_AM01", "Peru")
    expect(rows_of(box).first.locator(".ct-under")).to_have_text(
        "1 of 2 with this name · Ad sets: Demo set 0, Demo set 1, Demo set 2 and 297 more")
    tab(box, "Ads").click()
    box.get_by_role("button", name="Show 100 more of 11,975").press("Enter")
    expect(rows_of(box)).to_have_count(125)
    expect(rows_of(box).nth(25)).to_be_focused()
    box.get_by_role("button", name="Show 100 more of 11,875").press("Enter")
    expect(rows_of(box)).to_have_count(225)
    expect(rows_of(box).nth(125)).to_be_focused()


def test_a_chip_opens_the_account_with_its_tabs(feed):
    page = feed()
    page.locator('[data-ct-view="compact"]').click()
    page.locator("#ct-body .ct-chip", has_text="Demo_NV22").click()
    expect(inside(page, "Demo_NV22").locator('[role="tab"]')).to_have_count(3)
    assert [q["account"] for q in page.served.contents] == ["Demo_NV22"]


def test_names_are_text_and_never_markup(feed):
    page = feed()

    def evil(data):
        for level in ("campaigns", "adsets", "ads"):
            data[level][0]["name"] = site.EVIL
        data["campaigns"][1]["name"] = site.EVIL
        return data
    page.served.answers["Demo_AM01"] = evil
    box = opened(page, "Demo_AM01", "Peru")
    for label in ("Campaigns", "Ad sets", "Ads"):
        tab(box, label).click()
        expect(rows_of(box).locator("b").first).to_have_text(site.EVIL)
    page.served.answers["Demo_BO11"] = (500, {"error": site.EVIL})
    account(page, "Demo_BO11", "Peru").click()
    expect(inside(page, "Demo_BO11").get_by_role("alert")).to_contain_text(site.EVIL)
    assert page.evaluate("window.__pwned") is None and page.locator("#ct-root img[onerror]").count() == 0
    assert not page.errors, page.errors


def test_the_real_server_answer_is_drawn(feed, monkeypatch):
    """The page against ``account_contents`` itself: an own account without a saved list."""
    frame = site.frame(LAUNCHES)
    monkeypatch.setattr(ct, "_refusal", lambda: None)
    monkeypatch.setattr(cache, "loaded_statistics", lambda: frame)
    monkeypatch.setattr(buyer_module, "default_cm", lambda: site.ME)
    monkeypatch.setattr(ci, "saved_accounts", lambda: [])
    monkeypatch.setattr(ct, "_own_names", lambda: [])
    monkeypatch.setattr(ct, "_viewer_goals", lambda viewer: [])
    page = feed()

    def real(query):
        return ac.read(query["account"], query["buyer"], query["country"])
    page.served.made = real
    box = opened(page, "Demo_AM01", "Peru")
    expect(box.get_by_role("tab")).to_have_text(["Campaigns 1", "Ad sets 2", "Ads 2"])
    expect(rows_of(box).locator("b")).to_have_text(["Campaign name not known", "PE_Demo_Offer_1", "PE_Demo_Offer_2"])
    assert rows_of(box).locator("td").all_inner_texts()[1:4] == ["$620", "84", "9"]
    tab(box, "Ad sets").click()
    expect(rows_of(box).get_by_role("button", name="Stop")).to_have_count(2)
    expect(box.locator(".ct-left")).to_have_count(0)
    assert not page.errors, page.errors


# Anything that sticks out of its cell or of the opened block.
OUT = """() => [...document.querySelectorAll('#ct-body :is(.ct-tabs button, .ct-items .ct-actions button, .ct-items .ct-chk, .ct-link, .ct-full, .ct-under, .ct-fold button, .ct-items b)')]
  .filter(e => { const box = e.closest('td, .ct-tabs, .ct-fold, .ct-left'); if (!box || !e.offsetParent) return false;
    const a = e.getBoundingClientRect(), b = box.getBoundingClientRect(); return a.width && (a.left < b.left - 1 || a.right > b.right + 1); })
  .map(e => e.className + ' ' + e.textContent)"""


@pytest.mark.parametrize("font", FONTS)
@pytest.mark.parametrize("width,theme", [(1600, "light"), (1440, "light"), (1366, "dark"), (390, "light")])
def test_the_opened_account_fits(feed, width, theme, font):
    page = feed(width=width, font=font, theme=theme)
    page.served.answers["Demo_AM01"] = unsure
    page.served.answers["Demo_BO11"] = twins
    page.get_by_role("button", name="Expand all", exact=True).first.click()
    fits = "document.documentElement.scrollWidth <= innerWidth"
    assert page.evaluate(fits) and page.evaluate(OUT) == []
    for name in ("Demo_AM01", "Demo_BO11"):
        page.locator("#ct-body tr.ct-acct").filter(has_text=name).first.locator(".ct-full").click()
    expect(page.locator("#ct-body [role=tablist]")).to_have_count(2)
    for label in ("Campaigns", "Ad sets", "Ads"):
        for name in ("Demo_AM01", "Demo_BO11"):
            tab(inside(page, name), label).click()
        assert page.evaluate(fits), (label, "sideways page scroll")
        assert page.evaluate(OUT) == [], label
        if width != 390:
            assert page.locator("#ct-body .ct-scroll").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    if width == 390:
        expect(rows_of(inside(page, "Demo_BO11")).first.locator(".ct-nums")).to_be_visible()
    assert not page.errors, page.errors


def test_the_opened_account_fits_in_a_wider_font(feed):
    """The font of a Linux computer is wider than each one here, so the letters are spread."""
    page = feed(width=1366, font=FONTS[-1])
    page.add_style_tag(content="#ct-root b, #ct-root .ct-under, #ct-root th, #ct-root .ct-tabs button { letter-spacing: .8px; }")
    box = opened(page, "Demo_AM01", "Peru")
    for name in ("Campaigns", "Ad sets", "Ads"):
        tab(box, name).click()
        assert rows_of(box).count()
        assert box.locator(".ct-items").evaluate("""t => [...t.querySelectorAll('th, td')]
          .filter(e => e.scrollWidth > e.clientWidth + 1 && !e.querySelector('.ct-sr')).map(e => e.innerText)""") == [], name
    assert page.locator("#ct-body .ct-scroll").evaluate("e => e.scrollWidth <= e.clientWidth + 1")


@pytest.mark.parametrize("font", FONTS)
@pytest.mark.parametrize("width", [1600, 1366])
def test_a_large_cpl_or_cpa_stays_one_number_in_the_tabs(feed, width, font):
    rows = [*LAUNCHES, (1, "Peru", "Demo_BIG", 1, 1900000, 3, 1)]
    page = feed(width=width, font=font, traffic=site.answer(site.frame(rows)))
    box = opened(page, "Demo_BIG", "Peru")
    assert "$633,334" in box.inner_text() and "$1,900,000" in box.inner_text()
    broken = box.evaluate("""box => [...box.querySelectorAll('[role="tabpanel"]:not([hidden]) td:is(:nth-child(5), :nth-child(6))')].filter(td => {
      const r = document.createRange(); r.selectNodeContents(td);
      const a = r.getBoundingClientRect(), b = td.getBoundingClientRect();
      return new Set([...r.getClientRects()].map(x => Math.round(x.top))).size > 1 || a.left < b.left || a.right > b.right; }).map(td => td.innerText)""")
    assert broken == []
