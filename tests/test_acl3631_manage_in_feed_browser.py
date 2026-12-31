"""ACL-3631: an own account is managed inside Company traffic. Offline browser, invented data.

The stand answers the contents of the account and every campaign command itself and keeps what it was asked; a request
it does not know fails the test. Nothing reads Meta, opens a profile or leaves the machine."""
from __future__ import annotations

import os
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect

from tests import _acl3554_home_site as site
from tests.test_acl3554_home_browser import FONTS, market  # noqa: F401
from tests.test_acl3629_account_tabs_browser import Stand as ContentsStand, inside, item, opened, rows_of, tab
from tests.test_builder_duplicate_buttons import browser  # noqa: F401
from tests.test_web_home import EMAIL

ACC = "Demo_AM01"
SET1, SET2 = "PE_Demo_Offer_1", "PE_Demo_Offer_2"
EVIL = '<img src=x onerror="window.__pwned=1">'
SHOTS = os.environ.get("ACL_SHOTS", "")


def saved(key, parent, name, oid, numbers=None, status="ACTIVE", budget=None, **more):
    numbers = numbers or {"spend": 100.0, "leads": 20, "ftds": 4, "net": 500.0, "cpl": 5.0, "cpa": 25.0}
    return {"key": key, "parent": parent, "name": name, "id": oid, "status": status, "effective_status": status,
            "unsure": False, "currency": "USD", "account": ACC, "budget": budget, "goal": 100.0, "vs_goal_pct": None,
            **numbers, **more}


def shown(field, value):
    """A value as the server writes it in a preview."""
    return value if field == "status" else f"${value / 100:,.2f}"


def money_budget(amount, kind="daily"):
    return {"kind": kind, "amount": amount, "currency": "USD"}


def own_account():
    """Alpha: one ad set with its own budget. Beta: a campaign budget shared by two ad sets. One ad set not saved."""
    beta_set = {"kind": "inherited", "amount": None, "currency": "USD"}
    campaigns = [saved("c:100001", None, "Demo Alpha", "100001", budget={"kind": "ad_sets", "amount": None, "currency": "USD"}),
                 saved("c:100002", None, "Demo Beta", "100002", budget=money_budget(50.0))]
    adsets = [saved("s:200001", "c:100001", SET1, "200001", budget=money_budget(70.0)),
              saved("s:200002", "c:100002", SET2, "200002", budget=beta_set),
              saved("s:200003", "c:100002", "Demo Beta second", "200003", status="PAUSED", budget=beta_set)]
    ads = [saved("a:300001", "s:200001", "Demo video one", "300001"),
           saved("a:300002", "s:200001", EVIL, "300002", status="PAUSED")]
    nameless = item("s:name:Demo_Old", "c:100002", "Demo statistics only", [])
    return {"period": {}, "account": ACC, "buyer": "alex moor", "mine": True, "stats_available": True, "currency": "USD",
            "totals": {}, "names": "ok", "saved_at": None, "saved_partial": False, "campaigns": campaigns,
            "adsets": [*adsets, nameless], "ads": ads}


class Stand(ContentsStand):
    def __init__(self, html, traffic):
        super().__init__(html, traffic)
        self.data = own_account()
        self.answers[ACC] = lambda made: self.data
        self.previews, self.executed, self.ops = [], [], {}
        self.refuse: dict[str, str] = {}      # object id -> the preview is refused with this
        self.fail: dict[str, str] = {}        # object id -> Meta does not save it
        self.card = None                      # the answer for the Duplicate panel
        self.before: dict[str, int] = {}      # object id -> the budget Meta reports, minor units
        self.history = [{"op_id": "op_old", "state": "Succeeded", "command": "set_status", "value": "PAUSED",
                         "actor": "Alex Moor", "created_at": "2026-12-01T10:00:00Z", "summary": "1 to change (status), 0 skipped",
                         "message": ""}]

    def objects(self):
        return {x["id"]: x for level in ("campaigns", "adsets", "ads") for x in self.data[level] if x["id"]}

    def preview(self, body):
        number = len(self.previews) + 1
        self.previews.append(body)
        for target in body["targets"]:
            if target["id"] in self.refuse:
                return 409, {"error": self.refuse[target["id"]]}
        affected, skipped = [], []
        for target in body["targets"]:
            obj = self.objects()[target["id"]]
            field = {"set_status": "status", "set_bid": "bid_amount"}.get(body["command"], "daily_budget")
            if field == "status":
                before, after = obj["status"], body["value"]
                if before == after:
                    skipped.append({"level": target["level"], "id": obj["id"], "name": obj["name"], "reason": "Already so"})
                    continue
            else:
                amount = (obj["budget"] or {}).get("amount") or 1
                before = self.before.get(obj["id"], int(amount * 100))
                after = int(round(float(body["value"]) * 100))
            affected.append({"id": obj["id"], "level": target["level"], "name": obj["name"], "field": field,
                             "before": before, "after": after, "before_display": shown(field, before), "after_display": shown(field, after),
                             "constraints": []})
        op = {"op_id": f"op_{number}", "revision_id": f"rev_{number}", "command": body["command"], "value": body["value"],
              "account": body["account"], "currency": "USD", "unit": 100, "affected": affected, "skipped": skipped}
        self.ops[op["op_id"]] = self.ops[op["revision_id"]] = op
        return 200, op

    def result(self, op):
        rows = [{**a, "result": "refused" if a["id"] in self.fail else "saved", "saved": None if a["id"] in self.fail else a["after"],
                 "note": self.fail.get(a["id"], "")} for a in op["affected"]]
        for a in rows:
            obj = self.objects()[a["id"]]
            if a["result"] == "saved" and a["field"] == "status":
                obj["status"] = obj["effective_status"] = a["after"]
            elif a["result"] == "saved" and a["field"] == "daily_budget" and obj["budget"]:
                obj["budget"]["amount"] = a["after"] / 100
        return {**op, "affected": rows, "state": "Failed" if any(a["id"] in self.fail for a in rows) else "Succeeded"}

    def route(self, r):
        url = urlparse(r.request.url)
        path = url.path
        if r.request.resource_type not in ("fetch", "xhr"):
            return super().route(r)
        if path == "/campaign-commands/preview":
            status, data = self.preview(r.request.post_data_json)
            return r.fulfill(status=status, json=data)
        if path == "/campaign-commands/execute":
            op = self.ops[r.request.post_data_json["revision_id"]]
            self.executed.append(op)
            return r.fulfill(status=202, json={"op_id": op["op_id"], "state": "Running"})
        if path == "/campaign-commands/history":
            assert parse_qs(url.query) == {"account": [ACC]}
            return r.fulfill(json={"ok": True, "entries": self.history})
        if path.startswith("/campaign-commands/op_"):
            return r.fulfill(json=self.result(self.ops[path.rsplit("/", 1)[1]]))
        if path == "/campaign-inventory/status":
            return r.fulfill(json={"needs_api": False, "running": [], "accounts": {ACC: {"state": "done", "age_s": 5,
                                                                                         "finished_at": "2026-12-28T10:00:00Z"}}})
        if path == "/campaign-inventory/tree":
            return r.fulfill(json={"ok": True, "rows": [
                {"key": "campaign:100001", "level": "campaign", "id": "100001", "account": ACC, "name": "Demo Alpha",
                 "status": "on", "delivery": {}, "budget": {"kind": "ad_sets"}, "rejected": {"count": 2, "state": "ok", "ads": []}}]})
        if path == "/api/company-traffic/duplicate":       # the panel itself is tested in ACL-3632
            return r.fulfill(json=self.card) if self.card else r.fulfill(status=409, json={"error": "Invented refusal."})
        if path == "/rules/cells":
            return r.fulfill(json={"cells": {}})
        return super().route(r)


@pytest.fixture
def feed(browser, monkeypatch, tmp_path):  # noqa: F811
    contexts, stands = [], []

    def make(width=1440, font="", theme="", accounts=site.MY_ACCOUNTS, adjust=None):
        view = site.amap(monkeypatch, tmp_path, accounts)
        served = Stand(site.render(monkeypatch, tmp_path, view, "", EMAIL), site.answer())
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


def own(page):
    return opened(page, ACC, "Peru")


def row(box, key):
    return box.locator(f'tr.ct-it[data-key="{key}"]')


def switch(box, key):
    return row(box, key).get_by_role("switch")


def tick(box, key):
    row(box, key).get_by_role("checkbox").check()


def dialog(page):
    return page.locator("dialog[open]")


def confirm(page):
    dialog(page).locator('[data-acm="confirm"]').click()


def bar(box):
    return box.locator(".ct-fm-bar")


def window(page):
    return page.locator("#ct-bud")


def amount(page):
    return window(page).get_by_role("textbox", name="New daily budget")


def percent(page):
    return window(page).get_by_role("textbox", name="Change in percent")


def save(page):
    return window(page).locator("[data-fm-save]")


def budget(box, key):
    return row(box, key).locator("button.ct-fm-bud")


def sent(page):
    return [(p["command"], p["value"], [(t["level"], t["id"]) for t in p["targets"]], p["account"]) for p in page.served.previews]


def test_campaigns_ad_sets_and_ads_of_an_own_account_are_switched_by_id_after_a_confirmation(feed):
    page = feed()
    box = own(page)
    for label, level, key, oid in (("Campaigns", "campaign", "c:100001", "100001"), ("Ad sets", "adset", "s:200001", "200001"),
                                   ("Ads", "ad", "a:300001", "300001")):
        tab(box, label).click()
        expect(switch(box, key)).to_have_attribute("aria-checked", "true")
        switch(box, key).click()
        word = {"adset": "ad set"}.get(level, level)
        expect(dialog(page)).to_contain_text(f"Turns off the {word} ")
        assert page.served.executed == [] or len(page.served.executed) < len(page.served.previews)
        confirm(page)
        expect(switch(box, key)).to_have_attribute("aria-checked", "false")
        expect(row(box, key).locator(".ct-fm-said")).to_have_text("Saved")
        assert sent(page)[-1] == ("set_status", "PAUSED", [(level, oid)], ACC)
        switch(box, key).click()                                   # and back on
        confirm(page)
        expect(switch(box, key)).to_have_attribute("aria-checked", "true")
        assert sent(page)[-1] == ("set_status", "ACTIVE", [(level, oid)], ACC)
    assert len(page.served.executed) == 6 and not page.errors, page.errors


def test_names_are_text_and_a_row_without_a_saved_id_has_no_switch_or_checkbox(feed):
    page = feed()
    box = own(page)
    tab(box, "Ad sets").click()
    nameless = row(box, "s:name:Demo_Old")
    expect(nameless).to_have_count(1)
    expect(nameless.get_by_role("switch")).to_have_count(0)
    expect(nameless.get_by_role("checkbox")).to_have_count(0)
    expect(nameless.locator(".ct-fm-acts, .ct-fm-bud")).to_have_count(0)
    tab(box, "Ads").click()
    expect(row(box, "a:300002").locator("b")).to_have_text(EVIL)
    assert page.evaluate("window.__pwned") is None


def test_a_cancelled_refused_or_failed_command_leaves_the_value_and_says_why(feed):
    page = feed()
    box = own(page)
    switch(box, "c:100001").click()
    dialog(page).locator('[data-acm="cancel"]').click()
    expect(switch(box, "c:100001")).to_have_attribute("aria-checked", "true")
    assert page.served.executed == []

    page.served.refuse["100001"] = "Campaign changed since the saved list."
    switch(box, "c:100001").click()
    said = row(box, "c:100001").locator(".ct-fm-said")
    expect(said).to_contain_text("Not sent: Changed since the preview")
    expect(switch(box, "c:100001")).to_have_attribute("aria-checked", "true")

    page.served.refuse.clear()
    page.served.fail["100002"] = "Meta says no"
    switch(box, "c:100002").click()
    confirm(page)
    expect(row(box, "c:100002").locator(".ct-fm-said")).to_contain_text("Failed — previous state kept: Meta says no")
    expect(switch(box, "c:100002")).to_have_attribute("aria-checked", "true")
    market(page, "Latam")                                        # the reason survives a redraw
    expect(row(box, "c:100002").locator(".ct-fm-said")).to_contain_text("Meta says no")


def test_stop_says_what_it_stops_on_the_button_and_in_the_confirmation(feed):
    page = feed()
    box = own(page)
    one = row(box, "c:100001").get_by_role("button", name="Stop")     # a campaign of one ad set stops the ad set
    expect(one).to_have_attribute("title", f"Stops the ad set {SET1}")
    one.click()
    expect(dialog(page)).to_contain_text(f"Stops the ad set {SET1}. The switch of the campaign Demo Alpha is not changed.")
    confirm(page)
    expect(row(box, "c:100001").locator(".ct-fm-said")).to_have_text("Saved")
    assert sent(page)[-1] == ("set_status", "PAUSED", [("adset", "200001")], ACC)
    expect(switch(box, "c:100001")).to_have_attribute("aria-checked", "true")
    expect(one).to_have_count(0)

    two = row(box, "c:100002").get_by_role("button", name="Stop")     # several ad sets: the campaign itself
    expect(two).to_have_attribute("title", "Stops the campaign Demo Beta")
    two.click()
    expect(dialog(page)).to_contain_text("Stops the campaign Demo Beta.")
    confirm(page)
    expect(switch(box, "c:100002")).to_have_attribute("aria-checked", "false")
    assert sent(page)[-1] == ("set_status", "PAUSED", [("campaign", "100002")], ACC)

    tab(box, "Ad sets").click()
    expect(row(box, "s:200002").get_by_role("button", name="Stop")).to_have_attribute("title", f"Stops the ad set {SET2}")
    # the statistics row keeps Duplicate only: no second Stop or Raise budget on a saved row
    expect(row(box, "s:200002").locator('[data-ha="stop"], [data-ha="raise"]')).to_have_count(0)
    expect(row(box, "s:200002").locator('[data-ha="duplicate"]')).to_have_count(1)


def test_the_stop_of_a_campaign_line_of_the_feed_also_says_ad_set(feed):
    page = feed()
    site.open_accounts(page)
    stop = page.locator('#ct-body tr.ct-row .ct-actions[data-mine="1"] [data-ha="stop"]').first
    expect(stop).to_have_attribute("title", f"Stops the ad set {SET1}")


def test_the_window_shows_the_budget_and_amount_and_percent_update_each_other(feed):
    page = feed()
    box = own(page)
    budget(box, "c:100002").click()
    expect(window(page)).to_contain_text("Now$50")
    expect(window(page)).to_contain_text("Campaign budget: Demo Beta")
    expect(amount(page)).to_have_value("60")                    # CPA 25 against a goal of 100: +20 % suggested
    expect(percent(page)).to_have_value("20")
    amount(page).fill("75")
    expect(percent(page)).to_have_value("50")
    expect(save(page)).to_have_text("Save $75 a day")
    percent(page).fill("10")
    expect(amount(page)).to_have_value("55")
    for q, value in ((10, "55"), (20, "60"), (30, "65"), (50, "75")):
        window(page).get_by_role("button", name=f"+{q}%").click()
        expect(amount(page)).to_have_value(value)
        expect(percent(page)).to_have_value(str(q))
    amount(page).fill("40")                                     # any valid amount can be saved, also a lower one
    expect(percent(page)).to_have_value("-20")
    expect(save(page)).to_be_enabled()
    at, below = window(page).bounding_box(), budget(box, "c:100002").bounding_box()
    assert at["y"] >= below["y"] + below["height"] and at["x"] <= below["x"] + below["width"]


@pytest.mark.parametrize("value", ["0", "-5", "", "abc", "1e3", "12.345", "50"])
def test_an_amount_that_is_not_a_new_positive_one_cannot_be_saved(feed, value):
    page = feed()
    box = own(page)
    budget(box, "c:100002").click()
    amount(page).fill(value)
    expect(save(page)).to_be_disabled()
    amount(page).press("Enter")
    assert page.served.previews == []
    expect(window(page)).to_be_visible()


@pytest.mark.parametrize("cpa, ftds, pct, words", [
    (79.99, 4, "20", "Suggested +20%: CPA is 20% below goal"), (80.0, 4, "10", "Suggested +10%: CPA is 20% below goal"),
    (100.0, 4, "10", "Suggested +10%: CPA is at goal"), (100.01, 4, "0", "raising is not suggested"), (None, 0, "0", None)])
def test_the_suggestion_at_each_border(feed, cpa, ftds, pct, words):
    def change(served):
        served.data["campaigns"][1].update(cpa=cpa, ftds=ftds, goal=100.0)
    page = feed(adjust=change)
    box = own(page)
    budget(box, "c:100002").click()
    expect(percent(page)).to_have_value(pct)
    tip = window(page).locator(".ct-fm-tip")
    if words:
        expect(tip).to_contain_text(words)
    else:
        expect(tip).to_have_count(0)


def test_save_raises_the_budget_where_it_is_set_and_shows_it_only_after_meta_saved_it(feed):
    page = feed()
    box = own(page)
    expect(budget(box, "c:100001")).to_have_text("$70 ✎")             # one ad set: its budget is the campaign line's
    budget(box, "c:100001").click()
    amount(page).fill("91")
    save(page).click()
    expect(dialog(page)).to_contain_text("Raises the budget of the ad set " + SET1)
    expect(budget(box, "c:100001")).to_have_text("$70 ✎")
    confirm(page)
    expect(budget(box, "c:100001")).to_have_text("$91 ✎")
    assert sent(page)[-1] == ("set_budget", "91", [("adset", "200001")], ACC)

    tab(box, "Ad sets").click()
    expect(row(box, "s:200002").locator(".ct-fm-bud")).to_have_text("campaign")
    row(box, "s:200002").get_by_role("button", name="Raise budget").click()
    expect(window(page)).to_contain_text("Campaign budget: Demo Beta (shared by its ad sets)")
    save(page).click()
    confirm(page)
    assert sent(page)[-1] == ("set_budget", "60", [("campaign", "100002")], ACC)

    tab(box, "Campaigns").click()
    page.served.fail["100002"] = "Meta says no"
    budget(box, "c:100002").click()
    amount(page).fill("99")
    save(page).click()
    confirm(page)
    expect(row(box, "c:100002").locator(".ct-fm-said")).to_contain_text("Meta says no")
    expect(budget(box, "c:100002")).to_have_text("$60 ✎")


def test_a_budget_that_changed_in_meta_is_not_saved(feed):
    page = feed()
    page.served.before["100002"] = 9000
    box = own(page)
    budget(box, "c:100002").click()
    save(page).click()
    expect(dialog(page)).to_contain_text("is $90.00 now, so nothing was changed")
    expect(dialog(page).locator('[data-acm="confirm"]')).to_be_disabled()
    dialog(page).locator('[data-acm="cancel"]').click()
    assert page.served.executed == []
    expect(budget(box, "c:100002")).to_have_text("$50 ✎")


def test_the_window_and_typed_text_survive_a_redraw_and_escape_gives_the_focus_back(feed):
    page = feed()
    box = own(page)
    budget(box, "c:100002").click()
    amount(page).fill("77")
    page.evaluate("document.dispatchEvent(new Event('acl:goals-changed'))")        # the feed and the account are read again
    for _ in range(50):
        if len(page.served.contents) > 1:
            break
        page.wait_for_timeout(100)
    assert len(page.served.contents) > 1
    expect(rows_of(inside(page, ACC))).to_have_count(2)
    expect(window(page)).to_be_visible()
    expect(amount(page)).to_have_value("77")
    amount(page).press("Escape")
    expect(window(page)).to_be_hidden()
    expect(budget(box, "c:100002")).to_be_focused()


def test_bulk_sends_only_the_ticked_rows_that_are_shown_and_reports_each(feed):
    page = feed()
    box = own(page)
    expect(bar(box)).to_contain_text("Tick rows to change several at once")
    tick(box, "c:100001")
    tick(box, "c:100002")
    expect(bar(box).get_by_role("status")).to_have_text("2 ticked")
    market(page, "Latam")                                          # ticks survive a redraw
    expect(row(box, "c:100002").get_by_role("checkbox")).to_be_checked()
    tab(box, "Ad sets").click()                                    # rows of another tab are not on the screen
    expect(bar(box)).to_contain_text("Tick rows")
    tick(box, "s:200002")
    tick(box, "s:200003")
    expect(bar(box).get_by_role("status")).to_have_text("2 ticked")
    bar(box).get_by_role("button", name="Turn off").click()
    confirm(page)
    expect(row(box, "s:200002").locator(".ct-fm-said")).to_have_text("Saved")
    expect(row(box, "s:200003").locator(".ct-fm-said")).to_have_text("Skipped: Already so")
    expect(switch(box, "s:200002")).to_have_attribute("aria-checked", "false")
    assert sent(page) == [("set_status", "PAUSED", [("adset", "200002"), ("adset", "200003")], ACC)]

    page.served.fail["200003"] = "Meta says no"
    bar(box).get_by_role("button", name="Turn on").click()
    confirm(page)
    expect(row(box, "s:200003").locator(".ct-fm-said")).to_contain_text("Meta says no")
    expect(row(box, "s:200002").locator(".ct-fm-said")).to_have_text("Saved")
    expect(switch(box, "s:200002")).to_have_attribute("aria-checked", "true")
    expect(switch(box, "s:200003")).to_have_attribute("aria-checked", "false")


def test_bulk_raise_takes_a_percent_and_shows_every_change_in_one_confirmation(feed):
    page = feed()
    box = own(page)
    tick(box, "c:100001")
    tick(box, "c:100002")
    bar(box).get_by_role("button", name="Raise budget").click()
    expect(window(page).get_by_role("textbox")).to_have_count(1)          # a percent only
    for bad in ("0", "-10", "", "x"):
        window(page).get_by_role("textbox", name="Raise in percent").fill(bad)
        expect(save(page)).to_be_disabled()
    window(page).get_by_role("button", name="+30%").click()
    save(page).click()
    expect(dialog(page)).to_contain_text("Raises each budget by 30%.")
    expect(dialog(page).locator("table.acm-diff tr")).to_have_count(2)
    assert page.served.executed == []
    confirm(page)
    expect(budget(box, "c:100001")).to_have_text("$91 ✎")
    expect(budget(box, "c:100002")).to_have_text("$65 ✎")
    expect(row(box, "c:100001").locator(".ct-fm-said")).to_have_text("Saved")
    expect(row(box, "c:100002").locator(".ct-fm-said")).to_have_text("Saved")
    assert sorted(sent(page)) == [("set_budget", "65", [("campaign", "100002")], ACC),
                                  ("set_budget", "91", [("adset", "200001")], ACC)]


def test_two_ad_sets_of_one_campaign_budget_raise_it_once(feed):
    page = feed()
    box = own(page)
    tab(box, "Ad sets").click()
    tick(box, "s:200002")
    tick(box, "s:200003")
    bar(box).get_by_role("button", name="Raise budget").click()
    window(page).get_by_role("button", name="+10%").click()
    save(page).click()
    confirm(page)
    expect(row(box, "s:200003").locator(".ct-fm-said")).to_have_text("Saved")
    assert sent(page) == [("set_budget", "55", [("campaign", "100002")], ACC)]


def test_bulk_bid_goes_to_the_ticked_ad_sets_and_duplicate_takes_every_ticked_row(feed):
    page = feed()
    box = own(page)
    tab(box, "Ad sets").click()
    tick(box, "s:200001")
    tick(box, "s:200002")
    bar(box).get_by_role("button", name="Set bid").click()
    dialog(page).locator('[data-acm="value"]').fill("4")
    dialog(page).locator('[data-acm="review"]').click()
    confirm(page)
    expect(row(box, "s:200001").locator(".ct-fm-said")).to_have_text("Saved")
    assert sent(page) == [("set_bid", "4", [("adset", "200001"), ("adset", "200002")], ACC)]
    bar(box).get_by_role("button", name="Duplicate").click()
    panel = page.locator("dialog.dp")
    expect(panel).to_be_visible()
    expect(panel.locator(".dp-camp h3")).to_have_count(2)
    page.keyboard.press("Escape")
    expect(panel).to_have_count(0)
    expect(bar(box).get_by_role("button", name="Duplicate")).to_be_focused()


UNKNOWN_CARD = {"form": {"fields": {"ad_count": "1"}}, "missing": [], "check": [], "source": "Demo source", "currency": "", "names": {},
                "failed": False, "campaign": "", "name": ""}


def test_bulk_duplicate_says_how_many_ad_sets_of_a_campaign_are_left_out(feed):
    page = feed(adjust=lambda s: setattr(s, "card", UNKNOWN_CARD))
    box = own(page)
    tick(box, "c:100001")                                         # one ad set
    tick(box, "c:100002")                                         # three ad sets, one of them from statistics only
    bar(box).get_by_role("button", name="Duplicate").click()
    panel = page.locator("dialog.dp")
    expect(panel.locator(".dp-camp")).to_have_count(2)
    expect(panel.get_by_text("Only ad set")).to_have_count(1)
    expect(panel).to_contain_text(f"Only ad set {SET2} of 3 is copied.")


def test_bulk_duplicate_leaves_out_ad_sets_of_an_unknown_campaign(feed):
    def adjust(served):
        served.card = UNKNOWN_CARD
        served.data["campaigns"][1]["name"] = None
    page = feed(adjust=adjust)
    box = own(page)
    tick(box, "c:100002")
    expect(bar(box).get_by_role("button", name="Duplicate")).to_be_disabled()
    tick(box, "c:100001")
    bar(box).get_by_role("button", name="Duplicate").click()
    expect(page.locator("dialog.dp .dp-camp")).to_have_count(1)
    expect(page.locator("dialog.dp h2")).to_have_text(SET1)


def test_rules_rejected_ads_and_history_are_reached_inside_the_account(feed):
    page = feed()
    box = own(page)
    before = len(page.served.writes)
    bar(box).get_by_role("button", name="Rules and history").click()
    tools = page.locator("dialog.ct-fm-window")
    expect(tools.locator(".hc-table")).to_contain_text("Demo Alpha")
    expect(tools.locator(".hc-table thead")).to_contain_text("Rules")
    tools.locator('th[data-sort="rejected"]').click()
    expect(tools.locator('th[data-sort="rejected"]')).to_contain_text("rejected first")
    expect(tools.locator(".hc-bulk")).to_contain_text("Bulk edit")
    expect(tools.locator(".hc-bulk")).not_to_contain_text("did not load")
    expect(tools.locator(".ct-fm-history li")).to_contain_text("1 to change (status)")
    assert page.served.writes[before:] == []                          # opening asks for no read of Meta
    shot(page, "tools-1440", FONTS[0])
    assert tools.evaluate("d => d.scrollWidth - d.clientWidth") <= 0
    tools.get_by_role("button", name="Close").click()
    expect(rows_of(inside(page, ACC))).to_have_count(2)


def test_another_buyers_account_has_no_switches_checkboxes_or_budget_buttons(feed):
    page = feed()
    box = opened(page, "Demo_BO11", "Peru")
    for label in ("Campaigns", "Ad sets", "Ads"):
        tab(box, label).click()
        expect(box.locator('[role="switch"], input[type="checkbox"], .ct-fm-bud, .ct-fm-bar, .ct-fm-acts')).to_have_count(0)
        expect(box.locator('[data-ha="raise"], [data-ha="stop"]')).to_have_count(0)


def test_commands_that_are_off_leave_the_controls_disabled_with_the_reason(feed):
    page = feed()
    page.route("**/campaign-commands/availability", lambda r: r.fulfill(json={"available": False, "reason": "Only on this computer"}))
    box = own(page)
    expect(switch(box, "c:100001")).to_be_disabled()
    expect(switch(box, "c:100001")).to_have_attribute("title", "Commands unavailable: Only on this computer")
    expect(budget(box, "c:100002")).to_be_disabled()


def test_expand_all_reads_nothing_and_opening_sends_no_write(feed):
    page = feed()
    page.wait_for_timeout(500)
    before = len(page.served.writes)                                   # what the page itself sends on load
    page.locator('#ct-body [data-ct-fold="open"]').click()
    page.wait_for_timeout(300)
    assert page.served.contents == []
    page.locator('#ct-body [data-ct-fold="closed"]').click()
    own(page)
    assert page.served.writes[before:] == []
    assert page.served.previews == []


# -- one line manages one account (review of ACL-3631) --------------------------

def two_accounts(served):
    """The Peru traffic is named plain "Elf191", so the answer brings the saved lists of both own accounts."""
    served.traffic = site.answer(site.frame([(0, "Peru", "Elf191", 1, 410, 58, 7), (0, "Saudi Arabia", "Elf191 SA", 1, 300, 20, 2)]))
    for level, theirs in (("campaigns", "c:100002"), ("adsets", "s:200002"), ("adsets", "s:200003")):
        for x in served.data[level]:
            x["account"] = "Elf191 SA" if x["key"] == theirs else x.get("account") if x.get("account") == "Elf191 SA" else "Elf191 PE"
    served.answers["Elf191"] = lambda made: served.data


ELVES = [("Elf191 PE", "Peru", ""), ("Elf191 SA", "Saudi Arabia", "")]


def test_items_of_another_own_account_in_the_line_are_named_and_get_no_controls(feed):
    page = feed(accounts=ELVES, adjust=two_accounts)
    box = opened(page, "Elf191 PE", "Peru")
    expect(switch(box, "c:100001")).to_have_count(1)
    foreign = row(box, "c:100002")
    expect(foreign).to_contain_text("In another account: Elf191 SA")
    expect(foreign.locator('[role="switch"], input, .ct-fm-bud, .ct-fm-acts, [data-ha="stop"], [data-ha="raise"]')).to_have_count(0)
    tick(box, "c:100001")
    expect(bar(box).get_by_role("status")).to_have_text("1 ticked")
    switch(box, "c:100001").click()
    confirm(page)
    expect(row(box, "c:100001").locator(".ct-fm-said")).to_have_text("Saved")
    assert {p["account"] for p in page.served.previews} == {"Elf191 PE"} and not page.errors


def test_budgets_of_two_accounts_are_refused_before_anything_is_asked(feed):
    page = feed()
    box = own(page)
    page.evaluate("""() => {
      const of = document.querySelector('#ct-body tr.ct-inside').dataset.of;
      const job = (account, key, id) => ({ rows: [{ key: JSON.stringify([of, key]), id, level: 'campaign', account }], account, level: 'campaign', id, name: id, amount: 50, value: '60' });
      window.aclFeedManage.budgets([job('Demo_AM01', 'c:100001', '100001'), job('Demo_AM02', 'c:100002', '100002')], 'x');
    }""")
    expect(row(box, "c:100002").locator(".ct-fm-said")).to_contain_text("these budgets are in two accounts")
    assert page.served.previews == [] and dialog(page).count() == 0


def test_traffic_that_fits_two_own_accounts_is_not_managed(feed):
    def adjust(served):
        two_accounts(served)
        served.traffic = site.answer(site.frame([(0, "Peru", "Elf191", 1, 410, 58, 7)]))
    page = feed(accounts=[("Elf191 PE", "Peru", ""), ("Elf191 SA", "Peru", "")], adjust=adjust)
    page.locator("#ct-body tr.ct-acct", has_text="could be Elf191 PE or Elf191 SA").locator("[data-ct-account]").click()
    box = page.locator("#ct-body tr.ct-inside")
    expect(box.locator('[role="tab"]')).to_have_count(3)
    expect(box.locator('[role="switch"], .ct-fm-bar, .ct-fm-bud')).to_have_count(0)


def test_a_command_goes_to_the_account_as_its_saved_list_names_it(feed):
    def adjust(served):
        for level in ("campaigns", "adsets", "ads"):
            for x in served.data[level]:
                x["account"] = "demo_am01 "
    page = feed(adjust=adjust)
    box = own(page)
    switch(box, "c:100001").click()
    dialog(page).locator('[data-acm="cancel"]').click()
    assert [p["account"] for p in page.served.previews] == ["demo_am01 "]


def test_unknown_numbers_keep_the_controls_and_give_no_advice(feed):
    def adjust(served):
        served.data["campaigns"][1].update(unsure=True, spend=None, leads=None, ftds=None, net=None, cpl=None, cpa=None)
    page = feed(adjust=adjust)
    box = own(page)
    expect(switch(box, "c:100002")).to_be_enabled()
    expect(row(box, "c:100002").locator(".ha-go, .ha-no")).to_have_count(0)
    budget(box, "c:100002").click()
    expect(window(page)).to_contain_text("The numbers of this campaign are not known, so no raise is suggested.")
    expect(percent(page)).to_have_value("0")


def test_more_traffic_than_shown_gives_no_advice_either(feed):
    page = feed(adjust=lambda s: s.data["campaigns"][1].update(unsure=True))
    budget(own(page), "c:100002").click()
    expect(window(page)).to_contain_text("can have more traffic than shown, so no raise is suggested")
    expect(window(page)).not_to_contain_text("Suggested")


def test_a_busy_row_is_not_sent_again_alone_or_in_bulk(feed):
    page = feed()
    held = []
    page.route("**/campaign-commands/execute", lambda r: held.append(r))
    box = own(page)
    switch(box, "c:100001").click()
    confirm(page)
    expect(switch(box, "c:100001")).to_have_attribute("aria-busy", "true")
    switch(box, "c:100001").click(force=True)
    row(box, "c:100001").get_by_role("button", name="Stop").click(force=True)
    budget(box, "c:100001").click(force=True)
    expect(window(page)).to_be_hidden()
    assert len(page.served.previews) == 1
    tick(box, "c:100001")
    tick(box, "c:100002")
    bar(box).get_by_role("button", name="Raise budget").click()
    window(page).get_by_role("button", name="+10%").click()
    save(page).click()
    expect(dialog(page).locator("table.acm-diff tr")).to_have_count(1)
    assert sent(page)[1:] == [("set_budget", "55", [("campaign", "100002")], ACC)]
    dialog(page).get_by_role("button", name="Cancel").click()
    for name, value in (("Turn off", "PAUSED"), ("Turn on", "ACTIVE")):
        with page.expect_request("**/campaign-commands/preview"):
            bar(box).get_by_role("button", name=name).click()
        assert sent(page)[-1] == ("set_status", value, [("campaign", "100002")], ACC)
        expect(row(box, "c:100002").locator('[aria-busy="true"]').first).to_be_visible()
        dialog(page).get_by_role("button", name="Cancel").click()
        expect(row(box, "c:100002").locator('[aria-busy="true"]')).to_have_count(0)


def test_one_refused_budget_is_named_and_the_others_are_saved(feed):
    page = feed()
    page.served.refuse["200001"] = "Budget type changed or unclear. Review again."
    box = own(page)
    tick(box, "c:100001")
    tick(box, "c:100002")
    bar(box).get_by_role("button", name="Raise budget").click()
    window(page).get_by_role("button", name="+10%").click()
    save(page).click()
    expect(dialog(page)).to_contain_text(SET1)
    expect(dialog(page)).to_contain_text("not sent.")
    confirm(page)
    expect(row(box, "c:100002").locator(".ct-fm-said")).to_have_text("Saved")
    expect(row(box, "c:100001").locator(".ct-fm-said")).to_contain_text("Not sent")
    expect(budget(box, "c:100001")).to_have_text("$70 ✎")


def test_a_lower_amount_and_a_shared_campaign_budget_are_named(feed):
    page = feed()
    box = own(page)
    budget(box, "c:100002").click()
    amount(page).fill("40")
    expect(window(page)).to_contain_text("-20% lower")
    expect(save(page)).to_have_text("Lower to $40 a day")
    save(page).click()
    expect(dialog(page)).to_contain_text("Lowers the budget of the campaign Demo Beta.")
    dialog(page).locator('[data-acm="cancel"]').click()
    tab(box, "Ad sets").click()
    tick(box, "s:200002")
    bar(box).get_by_role("button", name="Raise budget").click()
    window(page).get_by_role("button", name="+10%").click()
    save(page).click()
    expect(dialog(page)).to_contain_text("The budget of Demo Beta is the campaign budget, shared by all its ad sets.")


@pytest.mark.parametrize("how", ["cancel", "escape", "confirm"])
def test_the_keyboard_stays_on_the_pressed_control(feed, how):
    page = feed()
    box = own(page)
    for control in (switch(box, "c:100002"), budget(box, "c:100002")):
        control.focus()
        page.keyboard.press("Enter")
        if window(page).is_visible():
            amount(page).fill("61")
            amount(page).press("Enter")
        expect(dialog(page)).to_be_visible()
        if how == "escape":
            page.keyboard.press("Escape")
        elif how == "cancel":
            dialog(page).locator('[data-acm="cancel"]').click()
        else:
            confirm(page)
            expect(row(box, "c:100002").locator(".ct-fm-said")).to_have_text("Saved")
        expect(dialog(page)).to_have_count(0)
        expect(control).to_be_focused()


def test_stop_that_removes_its_button_leaves_the_keyboard_on_the_row(feed):
    page = feed()
    box = own(page)
    stop = row(box, "c:100002").get_by_role("button", name="Stop")
    stop.focus()
    page.keyboard.press("Enter")
    confirm(page)
    expect(stop).to_have_count(0)
    expect(row(box, "c:100002")).to_be_focused()


def test_one_unanswered_availability_question_does_not_switch_the_controls_off(feed):
    page = feed()
    asked = []

    def answer(r):
        asked.append(1)
        return r.fulfill(status=503, json={}) if len(asked) == 1 else r.fulfill(json={"available": True})
    page.route("**/campaign-commands/availability", answer)
    box = own(page)
    expect(switch(box, "c:100001")).to_be_enabled()
    switch(box, "c:100001").click()
    confirm(page)
    expect(row(box, "c:100001").locator(".ct-fm-said")).to_have_text("Saved")


@pytest.mark.parametrize("budget_window", [False, True])
def test_a_page_error_after_the_command_was_sent_does_not_say_not_sent(feed, budget_window):
    page = feed()
    page.evaluate("() => { window.acmCommands.home.settle = () => { throw new Error('invented page error'); }; }")
    box = own(page)
    if budget_window:
        budget(box, "c:100001").click()
        window(page).get_by_role("button", name="+10%").click()
        save(page).click()
    else:
        switch(box, "c:100001").click()
    confirm(page)
    said = row(box, "c:100001").locator(".ct-fm-said")
    expect(said).to_contain_text("The result is not known.")
    expect(said).not_to_contain_text("Not sent")
    assert len(page.served.executed) == 1


def test_an_account_under_two_statistics_names_is_still_managed(feed):
    def adjust(served):
        rows = served.traffic["rows"]
        rows.append({**next(r for r in rows if r["account"] == ACC), "account": ACC + " PE"})
        served.answers[ACC + " PE"] = lambda made: served.data
    page = feed(adjust=adjust)
    box = own(page)
    assert {q["account"] for q in page.served.contents} == {ACC, ACC + " PE"}
    switch(box, "c:100001").click()
    confirm(page)
    expect(switch(box, "c:100001")).to_have_attribute("aria-checked", "false")
    assert sent(page) == [("set_status", "PAUSED", [("campaign", "100001")], ACC)] and not page.errors, page.errors


def test_a_row_drawn_for_another_account_is_not_managed(feed):
    page = feed()
    box = own(page)
    at = switch(box, "c:100001")
    expect(at).to_be_visible()
    handle = at.element_handle()
    page.evaluate("""() => { window.__find = Array.prototype.find;
      Array.prototype.find = function (f, me) { const x = window.__find.call(this, f, me);
        return x && x.key === 'c:100001' && x.account ? Object.assign({}, x, { account: 'Demo_AM05' }) : x; }; }""")
    handle.evaluate("n => n.click()")
    page.evaluate("() => { Array.prototype.find = window.__find; }")
    page.wait_for_timeout(200)
    assert page.served.previews == [] and not page.errors, page.errors


def test_a_lost_answer_does_not_send_the_person_to_a_button_that_is_not_here(feed):
    page = feed()
    page.route("**/campaign-commands/execute", lambda r: r.abort())
    box = own(page)
    switch(box, "c:100001").click()
    confirm(page)
    said = row(box, "c:100001").locator(".ct-fm-said")
    expect(said).to_contain_text("The result is not known.")
    expect(said).not_to_contain_text("Retry")


@pytest.mark.parametrize("width, theme", [(1600, ""), (1440, ""), (1366, "dark"), (390, "")])
@pytest.mark.parametrize("font", FONTS)
def test_the_controls_fit_without_sideways_scroll(feed, width, theme, font):
    page = feed(width=width, font=font, theme=theme)
    box = own(page)
    tick(box, "c:100001")
    tick(box, "c:100002")
    shot(page, f"own-{width}", font)
    expect(budget(box, "c:100002")).to_be_visible()
    expect(row(box, "c:100002").get_by_role("button", name="Raise budget")).to_be_visible()
    over = "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
    assert page.evaluate(over) <= 0
    budget(box, "c:100002").click()
    shot(page, f"budget-{width}", font)
    at = window(page).bounding_box()
    assert at["x"] >= 0 and at["x"] + at["width"] <= width
    assert page.evaluate(over) <= 0
    save(page).click()
    shot(page, f"confirm-{width}", font)
    assert page.evaluate(over) <= 0
    assert not page.errors, page.errors


def shot(page, name, font):
    if SHOTS and font == FONTS[0]:
        page.screenshot(path=os.path.join(SHOTS, f"{name}.png"))
