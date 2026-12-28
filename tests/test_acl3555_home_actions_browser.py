"""ACL-3555: Raise budget, Stop and Duplicate on Home. Offline browser, invented data."""
from __future__ import annotations

import json
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect

from src.fb_api import preflight_rules
from tests import _acl3554_home_site as site
from tests.test_builder_duplicate_buttons import browser  # noqa: F401
from tests.test_web_home import EMAIL

ACCOUNTS = site.MY_ACCOUNTS + [("Demo_AM07", "Mexico", "")]
ORIGINAL = "2175_1.png"


def card() -> dict:
    """What /duplicate answers when only the statistics are known, made by the real code."""
    from src.web import best_builds as page, home_actions as ha

    x = ha._from_name("Demo_MS12", "MX_Offer_iOS_Image_Forex_35")
    form, missing = page.form_of(x, "Pemex", None)
    names = ha._creatives(x, form, missing, None, ORIGINAL)     # as for a statistics row whose top creative is this
    missing += ["budget", "ad_0_tbody1", "ad_0_thead1"]
    return {"form": form, "missing": list(dict.fromkeys(missing)), "check": ["os", "age", "targeting"], "names": names,
            "source": ha.MORE_AFTER_THEIRS, "currency": ""}


class Actions(site.Site):
    """The Home page with the action routes. `target` is the answer for every row."""

    def __init__(self, html, traffic):
        super().__init__(html, traffic)
        self.target = {"ok": True, "account": "Demo_AM01", "currency": "USD",
                       "stop": {"level": "adset", "id": "111111", "running": True},
                       "budget": {"level": "adset", "id": "111111", "kind": "daily", "amount": 40, "shared": False}}
        self.writes, self.asked_for = [], []
        self.files = [{"filename": n, "rel_path": n, "folder": "", "type": "Image", "size_bytes": 1}
                      for n in ("alpha.png", "beta.png")]

    def route(self, r):
        url = urlparse(r.request.url)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        body = r.request.post_data_json if "campaign-commands" in url.path and r.request.method == "POST" else None
        if r.request.method == "POST":
            self.writes.append((url.path, body))
        if url.path == "/campaign-commands/availability":
            return r.fulfill(json={"available": True})
        if url.path == "/campaign-commands/preview":
            status = body["command"] == "set_status"
            return r.fulfill(json={"op_id": "op_1", "revision_id": "rev_1", "command": body["command"], "value": body["value"],
                                   "account": body["account"], "currency": "USD", "unit": 100, "affected": [{
                                       "id": "111111", "level": "adset", "name": "set", "field": "status" if status else "daily_budget",
                                       "before_display": "Active" if status else "$40", "after_display": "Paused" if status else "$50"}]})
        if url.path == "/campaign-commands/execute":
            return r.fulfill(status=202, json={"op_id": "op_1", "state": "Running"})
        if url.path == "/campaign-commands/op_1":
            status = [b for p, b in self.writes if p.endswith("preview")][-1]["command"] == "set_status"
            return r.fulfill(json={"op_id": "op_1", "state": "Succeeded", "unit": 100, "affected": [{
                "id": "111111", "level": "adset", "result": "saved", "field": "status" if status else "daily_budget",
                "saved": "PAUSED" if status else 5000}]})
        if url.path == "/api/creatives":
            return r.fulfill(json={"files": self.files})
        if url.path == "/api/company-traffic/target":
            self.asked_for.append(query)
            return r.fulfill(json=self.target)
        if url.path == "/api/company-traffic/duplicate":
            self.asked_for.append(query)
            return r.fulfill(json=card())
        return super().route(r)


@pytest.fixture
def home(browser, monkeypatch, tmp_path):  # noqa: F811
    import test_web_drill

    contexts = []

    def make(width=1440):
        mock = test_web_drill._MOCK_REPORT
        country = {**mock["countries"][0], "country": "Mexico", "close_recs": {},
                   "open_recs": {"Demo_AM06": [], "Demo_AM07": []}}
        monkeypatch.setattr(test_web_drill, "_MOCK_REPORT", {**mock, "countries": [country], "is_fallback_mode": False})
        view = site.amap(monkeypatch, tmp_path, ACCOUNTS)
        html = site.render(monkeypatch, tmp_path, view, "", EMAIL)
        assert "window.CB_PREFLIGHT_RULES = {};" in html                  # the real publish checks
        html = html.replace("window.CB_PREFLIGHT_RULES = {};",
                            "window.CB_PREFLIGHT_RULES = " + json.dumps(preflight_rules.export_rules()) + ";", 1)
        served = Actions(html, site.answer())
        context = browser.new_context(viewport={"width": width, "height": 900})
        contexts.append(context)
        page = context.new_page()
        page.errors, page.served = [], served
        page.on("pageerror", lambda error: page.errors.append(str(error)))
        page.route("**/*", served.route)
        page.goto("https://acl.test/")
        expect(page.locator("#ct-body .ct-tiles")).to_have_count(1)
        return page
    yield make
    for context in contexts:
        context.close()


def commands(page):
    return [(path, body) for path, body in page.served.writes if "campaign-commands" in path]


def mine(page):
    """The first own launch of the open country."""
    return page.locator('#ct-body tr.ct-row .ct-actions[data-mine="1"]').first


def duplicate_their_mexico_launch(page):
    page.locator('#ct-body [data-ct-country="Mexico"]').click()
    page.locator('#ct-body tr.ct-row .ct-actions[data-mine="0"][data-country="Mexico"]').first.get_by_role("button").click()
    return page.locator("dialog[open]")


def test_own_rows_have_three_buttons_others_only_duplicate(home):
    page = home()
    boxes = page.evaluate("""() => [...document.querySelectorAll('.ct-actions')].map(b =>
        [b.dataset.mine, b.dataset.advice, [...b.querySelectorAll('button')].map(x => x.textContent + ((/ha-(go|no)/.exec(x.className) || [''])[0]))])""")
    assert boxes
    for own, advice, got in boxes:
        if own == "0":
            assert got == ["Duplicate" + ("ha-go" if advice == "raise" else "")]
        else:
            assert got == ["Raise budget" + ("ha-go" if advice == "raise" else ""),
                           "Stop" + ("ha-no" if advice == "stop" else ""), "Duplicate"]
    assert page.locator("#aov tr.ct-launch .ct-actions button").count() == 15
    wrapped = page.evaluate("""() => [...document.querySelectorAll('td > .ct-actions')].filter(b => b.offsetParent &&
        new Set([...b.querySelectorAll('button')].map(x => Math.round(x.getBoundingClientRect().top))).size > 1).map(
        b => [b.dataset.adset, b.clientWidth, [...b.children].map(x => x.offsetWidth)])""")
    assert wrapped == [], wrapped
    assert not page.errors, page.errors


def test_raise_budget_writes_only_after_confirmation_and_reads_again(home):
    page = home()
    asked = len(page.served.asked)
    mine(page).get_by_role("button", name="Raise budget").click()
    dialog = page.locator("dialog[open]")
    expect(dialog).to_contain_text("Now $40 a day")
    assert commands(page) == []
    dialog.locator("[data-acm=value]").fill("50")
    dialog.locator("[data-acm=review]").click()
    expect(page.locator("dialog[open] [data-acm=confirm]")).to_be_visible()
    assert [p for p, _ in commands(page)] == ["/campaign-commands/preview"]
    sent = dict(commands(page)[0][1])
    sent.pop("actor")
    assert sent == {"account": "Demo_AM01", "command": "set_budget", "value": "50", "targets": [{"level": "adset", "id": "111111"}]}
    page.locator("dialog[open] [data-acm=confirm]").click()
    expect(page.locator(".ha-said.ha-ok").first).to_have_text("Saved")
    assert [p for p, _ in commands(page)] == ["/campaign-commands/preview", "/campaign-commands/execute"]
    assert len(page.served.asked) == asked + 1, "the top part and My campaigns are read again"
    assert not page.errors, page.errors


def test_stop_cancelled_changes_nothing_and_confirmed_pauses(home):
    page = home()
    mine(page).get_by_role("button", name="Stop").click()
    page.locator("dialog[open] [data-acm=cancel]").click()
    assert [p for p, _ in commands(page)] == ["/campaign-commands/preview"]
    page.served.writes.clear()
    mine(page).get_by_role("button", name="Stop").click()
    page.locator("dialog[open] [data-acm=confirm]").click()
    expect(page.locator(".ha-said.ha-ok").first).to_be_visible()
    assert commands(page)[0][1]["value"] == "PAUSED"


@pytest.mark.parametrize("kind", ["Raise budget", "Stop"])
def test_an_unclear_match_says_why_and_offers_the_account(home, kind):
    page = home()
    page.served.target = {"ok": False, "account": "Demo_AM07", "reason": "Several campaigns match this name, so nothing was changed."}
    mine(page).get_by_role("button", name=kind).click()
    dialog = page.locator("dialog[open]")
    expect(dialog).to_contain_text("Several campaigns match")
    assert commands(page) == []
    dialog.get_by_role("button", name="Open account").click()
    expect(page.locator("dialog[open]")).to_have_count(0)
    expect(page.locator('.view-panel.active[id$="-manage"]')).to_have_count(1)


def test_a_stopped_launch_keeps_only_duplicate(home):
    page = home()
    for row in page.served.traffic["rows"]:
        row["stopped"] = row["mine"]
    page.evaluate("window.aclCompanyTraffic.reload()")
    expect(page.locator('#ct-body .ct-actions[data-mine="1"]').first).to_have_text("StoppedDuplicate")


def test_duplicate_opens_a_card_in_an_own_account_with_the_open_fields_marked(home):
    page = home()
    dialog = duplicate_their_mexico_launch(page)
    expect(dialog).to_contain_text("Duplicate to my account")
    labels = dialog.locator(".ha-pick label")
    expect(labels.first).to_contain_text("Demo_AM07")                    # same country, not blocked, first
    expect(labels.first.locator("input")).to_be_checked()
    expect(labels.filter(has_text="Demo_AM06").locator("input")).to_be_disabled()
    expect(labels.last).to_contain_text("Connect another account")
    dialog.get_by_role("button", name="Open in Builder").click()
    expect(page.locator(".cb-origin")).to_contain_text("Only statistics are known. More appears after the owner")
    text = page.locator(".cb-origin").inner_text()
    for word in ("fields to fill or check", "budget", "creative file", "ad text", "headline", "targeting"):
        assert word in text, (word, text)
    assert page.locator(".cb-slot [data-bb-gap]").count() >= 4
    assert page.served.asked_for[-1]["to"] == "Demo_AM07" and page.served.asked_for[-1]["account"].startswith("Demo_")
    sent = [p for p, _ in page.served.writes if any(w in p for w in ("publish", "upload", "campaign-commands"))
            and p not in ("/preview-publish", "/publish-plan/cached")]       # local checks of a draft
    assert sent == [], sent
    budget = page.locator('.cb-slot [name$="_budget"]').first              # a filled field leaves the line
    budget.fill("40")
    budget.blur()
    expect(page.locator(".cb-origin")).not_to_contain_text("budget")
    assert not page.errors, page.errors


def test_the_creative_field_names_the_original_opens_the_whole_list_and_blocks_publish(home):
    page = home()
    duplicate_their_mexico_launch(page).get_by_role("button", name="Open in Builder").click()
    box = page.locator(".cb-slot .cb-creative-search").first
    expect(box).to_have_attribute("placeholder", ORIGINAL + " \u2014 choose a file")
    expect(box).to_have_value("")
    assert box.get_attribute("data-bb-gap") is not None
    hidden = page.locator('.cb-slot input[type="hidden"][name$="_ad_0_creative_file"]')
    assert hidden.input_value() == ""
    expect(page.locator(".cbd-publish-all")).to_be_disabled()              # the existing required-field check
    expect(page.locator("#cbd-root")).to_contain_text("Choose a file")
    page.locator('#cbd-root [data-act="level"][data-level="ad"]').click()
    box.click()
    options = page.locator(".cb-slot .cb-creative-sel-wrap .cb-sel-dropdown:not([hidden]) .cb-sel-opt[data-val]")
    expect(options).to_have_count(2)
    options.first.dispatch_event("mousedown")
    expect(hidden).to_have_value("alpha.png")
    expect(page.locator(".cb-origin")).not_to_contain_text("creative file")
    assert not page.errors, page.errors
