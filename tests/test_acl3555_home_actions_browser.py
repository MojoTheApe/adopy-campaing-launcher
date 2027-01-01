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
                       "stop": {"level": "adset", "id": "111111", "name": "set", "running": True},
                       "budget": {"level": "adset", "id": "111111", "name": "set", "kind": "daily", "amount": 40, "shared": False}}
        self.writes, self.asked_for = [], []
        self.revision, self.failed, self.outcome, self.fresh, self.error = "a", False, "Succeeded", {}, ""
        self.files = [{"filename": n, "rel_path": n, "folder": "", "type": "Image", "size_bytes": 1}
                      for n in ("alpha.png", "beta.png")]

    def route(self, r):
        url = urlparse(r.request.url)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        body = r.request.post_data_json if "campaign-commands" in url.path and r.request.method == "POST" else None
        if r.request.method == "POST":
            self.writes.append((url.path, body))
        if url.path == "/account-refresh/state":
            return r.fulfill(json={"ok": True, "queued": [], "rows": {}, "holds": {},
                                   "accounts": {"Demo_AM01": {"state": "done", "revision": self.revision}}})
        if url.path == "/campaign-commands/preview" and self.error:
            return r.fulfill(status=409, json={"error": self.error})
        if url.path == "/campaign-commands/op_1" and self.outcome != "Succeeded":
            return r.fulfill(status=500, json={})
        if url.path == "/campaign-commands/availability":
            return r.fulfill(json={"available": True})
        if url.path == "/campaign-commands/preview":
            status = body["command"] == "set_status"
            item = {"id": "111111", "level": "adset", "name": "set", "field": "status" if status else "daily_budget",
                    "before": "ACTIVE" if status else 4000, "after": "PAUSED" if status else 5000,
                    "before_display": "Active" if status else "$40", "after_display": "Paused" if status else "$50", **self.fresh}
            return r.fulfill(json={"op_id": "op_1", "revision_id": "rev_1", "command": body["command"], "value": body["value"],
                                   "account": body["account"], "currency": "USD", "unit": 100, "affected": [item]})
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
            return r.fulfill(json={**card(), "failed": self.failed})
        return super().route(r)


@pytest.fixture
def home(browser, monkeypatch, tmp_path):  # noqa: F811
    import test_web_drill

    contexts = []

    def make(width=1440, font=""):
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
        site.open_accounts(page)
        if font:
            page.add_style_tag(content=f"* {{ font-family: {font} !important; }}")
        return page
    yield make
    for context in contexts:
        context.close()


def assert_account_in_feed(page, account):
    """ACL-3636: "Open account" goes to the account's line in Company traffic, not to another page."""
    at = page.locator("#ct-body [data-f^='account:']:focus")
    expect(at).to_have_count(1)
    assert account in at.evaluate("e => e.closest('tr').textContent")


def commands(page):
    return [(path, body) for path, body in page.served.writes if "campaign-commands" in path]


def read_again(page):
    """Waits for the answer of the next read of Company traffic: it is asked for after the page says what happened."""
    return page.expect_response(lambda r: urlparse(r.url).path == "/api/company-traffic")


def mine(page):
    """The first own launch of the open country."""
    return page.locator('#ct-body tr.ct-row .ct-actions[data-mine="1"]').first


def duplicate_their_mexico_launch(page):
    page.locator('#ct-body [data-ct-country="Mexico"]').click()
    site.open_accounts(page)
    page.locator('#ct-body tr.ct-row .ct-actions[data-mine="0"][data-country="Mexico"]').first.get_by_role("button").click()
    return page.locator("dialog[open]")


@pytest.mark.parametrize("font", ["", "Verdana, sans-serif"])            # the second is wide, as on Linux
def test_own_rows_have_three_buttons_others_only_duplicate(home, font):
    page = home(font=font)
    boxes = page.evaluate("""() => [...document.querySelectorAll('.ct-actions')].map(b =>
        [b.dataset.mine, b.dataset.advice, [...b.querySelectorAll('button')].map(x => x.textContent + ((/ha-(go|no)/.exec(x.className) || [''])[0]))])""")
    assert boxes
    for own, advice, got in boxes:
        if own == "0":
            assert got == ["Duplicate" + ("ha-go" if advice == "raise" else "")]
        else:
            assert got == ["Raise budget" + ("ha-go" if advice == "raise" else ""),
                           "Stop" + ("ha-no" if advice == "stop" else ""), "Duplicate"]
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
    with read_again(page):
        page.locator("dialog[open] [data-acm=confirm]").click()
    expect(page.locator(".ha-said.ha-ok").first).to_have_text("Saved")
    assert [p for p, _ in commands(page)] == ["/campaign-commands/preview", "/campaign-commands/execute"]
    assert len(page.served.asked) == asked + 1, "the feed is read again"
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
    assert_account_in_feed(page, "Demo_AM07")


def test_a_stopped_launch_keeps_only_duplicate(home):
    page = home()
    for row in page.served.traffic["rows"]:
        row["stopped"] = row["mine"]
    page.evaluate("window.aclCompanyTraffic.reload()")
    expect(page.locator('#ct-body .ct-actions[data-mine="1"]').first).to_have_text("StoppedDuplicate")


def test_duplicate_opens_a_card_in_an_own_account_with_the_open_fields_marked(home):
    page = home()
    dialog = duplicate_their_mexico_launch(page)
    labels = dialog.locator(".dp-acc")                                  # ACL-3632: the panel, this country first
    expect(labels.filter(has_text="Demo_AM07").locator("input")).to_be_checked()
    expect(labels.filter(has_text="Demo_AM06").locator("input")).to_be_disabled()
    expect(dialog.get_by_role("button", name="Connect another account")).to_be_visible()
    dialog.locator(".dp-go").click()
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
    duplicate_their_mexico_launch(page).locator(".dp-go").click()
    box = page.locator(".cb-slot .cb-creative-search").first
    expect(box).to_have_attribute("placeholder", ORIGINAL + " \u2014 choose a file")
    expect(box).to_have_value(ORIGINAL)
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


# -- review of PR 2566 --------------------------------------------------------

@pytest.mark.parametrize("fresh, words", [
    ({"before": 10000, "before_display": "$100"}, "The budget is $100 now. Enter a higher amount."),
    ({"name": "other name"}, 'now called "other name"'),
])
def test_what_meta_reports_at_confirmation_decides(home, fresh, words):
    page = home()
    page.served.fresh = fresh
    mine(page).get_by_role("button", name="Raise budget").click()
    page.locator("dialog[open] [data-acm=value]").fill("50")
    page.locator("dialog[open] [data-acm=review]").click()
    dialog = page.locator("dialog[open]")
    expect(dialog).to_contain_text(words)
    expect(dialog.locator("[data-acm=confirm]")).to_be_disabled()
    dialog.locator("[data-acm=cancel]").click()
    assert [p for p, _ in commands(page)] == ["/campaign-commands/preview"]


def test_a_change_on_home_or_in_the_tree_repaints_both_parts(home):
    page = home()
    page.evaluate("""() => { window.__loads = 0; const f = aclAccountRefresh.load;
        aclAccountRefresh.load = () => { window.__loads++; return f(); }; }""")
    mine(page).get_by_role("button", name="Stop").click()
    with read_again(page):
        page.locator("dialog[open] [data-acm=confirm]").click()
    expect(page.locator(".ha-said.ha-ok").first).to_be_visible()
    assert page.evaluate("window.__loads") >= 1, "the campaign tree was not told"
    asked = len(page.served.asked)
    page.served.revision = "b"                                  # what a command in the tree or a queue answer leaves
    with read_again(page):
        page.evaluate("aclAccountRefresh.load()")
    assert len(page.served.asked) == asked + 1


def test_the_whole_reason_of_a_refusal_is_on_the_page(home):
    page = home()
    page.served.error = ("Meta refused the change of the budget because the new amount is below the minimum "
                         "that this ad set needs to deliver.")
    mine(page).get_by_role("button", name="Stop").click()
    expect(page.locator(".ha-said.ha-bad").first).to_contain_text("needs to deliver")


def test_an_unknown_outcome_offers_the_account(home):
    page = home()
    page.served.outcome, page.served.target = "lost", {**page.served.target, "account": "Demo_AM07"}
    mine(page).get_by_role("button", name="Stop").click()
    page.locator("dialog[open] [data-acm=confirm]").click()
    line = page.locator(".ha-said.ha-bad").first
    expect(line).to_contain_text("not known", timeout=20000)
    line.get_by_role("button", name="Open account").click()
    assert_account_in_feed(page, "Demo_AM07")


def test_the_original_file_name_stays_with_its_ad(home):
    page = home()
    page.evaluate("""async () => {
      const c = await (await fetch('/api/company-traffic/duplicate')).json(), f = c.form.fields;
      f.ad_count = '2';
      Object.keys(f).filter(k => k.startsWith('ad_0_')).forEach(k => f['ad_1_' + k.slice(5)] = f[k]);
      c.form.ads = 2; c.missing.push('ad_1_creative_file');
      c.names = {ad_0_creative_file: 'first.png', ad_1_creative_file: 'second.png'};
      window.__s = await aclAddBuild(window.aclCompanyTraffic.builderSlug('Demo_AM07', 'Mexico'), 'Demo_AM07', c);
    }""")
    page.evaluate("cbRemoveAd(__s.querySelector('.cb-ad-row .cb-ad-remove, .cb-ad-row [onclick*=cbRemoveAd]'))")
    page.wait_for_timeout(500)
    page.evaluate("() => { __s.querySelectorAll('[data-bb-gap]').forEach(n => n._bbWas = null); cbMarkRestored(__s); }")
    assert page.evaluate("[...__s.querySelectorAll('.cb-ad-row .cb-creative-search')].map(x => x.placeholder)") == [
        "second.png \u2014 choose a file"]
    assert page.evaluate("[...__s.querySelectorAll('.cb-ad-row .cb-creative-search')].map(x => x.value)") == ["second.png"]


def test_a_saved_composition_that_did_not_load_can_be_tried_again(home):
    page = home()
    page.served.failed = True
    dialog = duplicate_their_mexico_launch(page)                       # ACL-3632: said before a card is made
    dialog.get_by_role("button", name="Try again").wait_for()
    expect(page.locator(".cb-slot")).to_have_count(0)
    asked = len(page.served.asked_for)
    page.served.failed = False
    dialog.get_by_role("button", name="Try again").click()
    expect(dialog.get_by_role("button", name="Try again")).to_have_count(0)
    assert len(page.served.asked_for) == asked + 1
    dialog.locator(".dp-go").click()
    expect(page.locator("dialog[open]")).to_have_count(0)
    expect(page.locator(".cb-slot .cb-origin")).to_have_count(1)


def test_an_unmatched_row_says_why_it_cannot_be_copied(home):
    page = home()
    for row in page.served.traffic["rows"]:
        row["matched"] = False
    page.evaluate("window.aclCompanyTraffic.reload()")
    page.wait_for_timeout(500)
    page.locator("#ct-body tr.ct-row .ct-actions").first.get_by_role("button", name="Duplicate").click()
    expect(page.locator("dialog[open]")).to_contain_text("not matched to an ad set")


def test_on_a_phone_own_buttons_need_no_sideways_scrolling(home):
    page = home(390)
    page.locator('#ct-body [data-ct-fold="open"]').click()
    expect(page.locator('#ct-body tr.ct-row .ct-actions[data-mine="1"] button')).to_have_count(15)
    got = page.evaluate("""() => [...document.querySelectorAll('#ct-body tr.ct-row .ct-actions[data-mine="1"] button')]
        .filter(b => b.offsetParent).map(b => { const r = b.getBoundingClientRect(); return [r.left, r.right]; })""")
    assert len(got) == 15 and all(left >= 0 and right <= 390 for left, right in got), got
    assert page.evaluate("document.documentElement.scrollWidth") <= 390


def test_the_focused_action_button_keeps_the_focus_when_the_data_is_read_again(home):
    page = home()
    for part in ("#ct-body",):
        button = page.locator(part + ' .ct-actions[data-mine="1"] button[data-ha="stop"]').first
        button.focus()
        button.evaluate("b => window.__was = b")
        with read_again(page):
            page.evaluate("window.aclCompanyTraffic.reload()")
        page.wait_for_function("!document.contains(window.__was)")
        assert page.evaluate(f"""() => document.activeElement.dataset.ha === 'stop'
            && !!document.activeElement.closest('{part}')"""), part



# -- owner, 29.12: the original name is editable text --------------------------

def original_box(home):
    """A duplicate whose original stayed unresolved although the library has a file of that name."""
    page = home()
    page.served.files = page.served.files + [{"filename": ORIGINAL, "rel_path": ORIGINAL, "folder": "", "type": "Image",
                                              "size_bytes": 1}]
    page.evaluate("window.cbRefreshCreatives(0)")
    duplicate_their_mexico_launch(page).locator(".dp-go").click()
    box = page.locator(".cb-slot .cb-creative-search").first
    expect(box).to_have_value(ORIGINAL)
    page.locator('#cbd-root [data-act="level"][data-level="ad"]').click()
    return page, box, page.locator('.cb-slot input[type="hidden"][name$="_ad_0_creative_file"]').first


def test_the_original_name_is_shown_as_text_and_selects_nothing_by_itself(home):
    page, box, hidden = original_box(home)
    box.click()
    options = page.locator(".cb-slot .cb-creative-sel-wrap .cb-sel-dropdown:not([hidden]) .cb-sel-opt[data-val]")
    expect(options).to_have_count(3)                                      # the whole list, not a search for the name
    box.select_text()
    assert box.evaluate("b => b.value.slice(b.selectionStart, b.selectionEnd)") == ORIGINAL
    box.blur()
    box.focus()
    box.blur()
    expect(box).to_have_value(ORIGINAL)
    expect(hidden).to_have_value("")
    assert box.get_attribute("data-bb-gap") is not None
    expect(page.locator(".cbd-publish-all")).to_be_disabled()
    expect(page.locator("#cbd-root")).to_contain_text("Choose a file")
    assert page.locator(".cb-slot [data-preview-col] .cbp-media").count() == 0
    assert not page.errors, page.errors


def test_an_edited_name_stays_after_leaving_and_reloading_and_an_exact_one_selects_the_file(home):
    page, box, hidden = original_box(home)
    box.fill("my new video.mp4")
    box.blur()
    expect(box).to_have_value("my new video.mp4")
    expect(hidden).to_have_value("")
    assert box.get_attribute("data-bb-gap") is not None
    page.evaluate("cbKeep.save()")
    page.reload()
    box = page.locator(".cb-slot .cb-creative-search").first
    hidden = page.locator('.cb-slot input[type="hidden"][name$="_ad_0_creative_file"]').first
    expect(box).to_have_value("my new video.mp4")
    expect(hidden).to_have_value("")
    expect(box).to_have_attribute("data-bb-gap", "")
    expect(page.locator(".cbd-publish-all")).to_be_disabled()
    page.evaluate("cbDrawer.open(); cbTree.open(document.querySelector('.cb-slot').dataset.cbdId)")
    page.locator('#cbd-root [data-act="level"][data-level="ad"]').click()
    box.fill("alpha.png")                                               # as a paste over the whole text
    expect(hidden).to_have_value("alpha.png")
    expect(box).not_to_have_attribute("data-bb-gap", "")
    box.blur()
    expect(box).to_have_value("alpha.png")
    expect(page.locator(".cb-origin")).not_to_contain_text("creative file")
    assert not page.errors, page.errors


def paste(box, text):
    """A real paste over the whole text, from the clipboard."""
    page = box.page
    page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin="https://acl.test")
    page.evaluate("t => navigator.clipboard.writeText(t)", text)
    box.click()
    box.press("Control+a")
    box.press("Control+v")


def stories_box(home, name="story.png"):
    """A duplicate whose Stories / Reels original stayed unresolved; the library has a file of that name."""
    page = home()
    page.served.files = page.served.files + [{"filename": name, "rel_path": name, "folder": "", "type": "Image",
                                              "size_bytes": 1}]
    page.evaluate("window.cbRefreshCreatives(0)")
    page.evaluate("""async name => {
      const c = await (await fetch('/api/company-traffic/duplicate')).json();
      c.form.fields.ad_0_creative_file_vertical = '';
      c.missing.push('ad_0_creative_file_vertical');
      c.names = {ad_0_creative_file_vertical: name};
      window.__s = await aclAddBuild(window.aclCompanyTraffic.builderSlug('Demo_AM07', 'Mexico'), 'Demo_AM07', c);
    }""", name)
    box = page.locator(".cb-slot .cb-vertical-search").first
    expect(box).to_have_value(name)
    page.locator('#cbd-root [data-act="level"][data-level="ad"]').click()
    return page, box, page.locator('.cb-slot input[type="hidden"][name$="_ad_0_creative_file_vertical"]').first


BOXES_OF_ORIGINAL = [pytest.param(original_box, ORIGINAL, id="main"), pytest.param(stories_box, "story.png", id="stories")]


@pytest.mark.parametrize("make, name", BOXES_OF_ORIGINAL)
def test_undo_and_backspace_back_to_the_original_name_select_nothing(home, make, name):
    page, box, hidden = make(home)
    box.click()
    for back in ("Control+z", "Backspace"):
        box.press("End")
        box.press("x")
        box.press(back)
        expect(box).to_have_value(name)
        expect(hidden).to_have_value("")
        expect(box).to_have_attribute("data-bb-gap", "")
    box.press("Backspace")                                               # and typing its last letter again
    box.press(name[-1])
    expect(box).to_have_value(name)
    expect(hidden).to_have_value("")
    assert not page.errors, page.errors


@pytest.mark.parametrize("make, name", BOXES_OF_ORIGINAL)
def test_pasting_the_original_name_is_the_persons_own_choice_and_undo_returns_to_it(home, make, name):
    page, box, hidden = make(home)
    paste(box, name)
    expect(hidden).to_have_value(name)
    box.press("End")
    box.press("x")
    expect(hidden).to_have_value("")
    box.press("Control+z")
    expect(box).to_have_value(name)
    expect(hidden).to_have_value(name)
    assert not page.errors, page.errors


@pytest.mark.parametrize("make, name", BOXES_OF_ORIGINAL)
def test_pasting_another_name_over_a_chosen_file_selects_that_file(home, make, name):
    page, box, hidden = make(home)
    paste(box, "alpha.png")
    expect(hidden).to_have_value("alpha.png")
    paste(box, "beta.png")
    expect(box).to_have_value("beta.png")
    expect(hidden).to_have_value("beta.png")
    paste(box, name)
    expect(hidden).to_have_value(name)
    assert not page.errors, page.errors


def test_an_unmatched_stories_file_name_blocks_publish_until_a_file_is_chosen(home):
    page, box, hidden = stories_box(home)
    said = page.locator("#cbd-root")
    expect(said).to_contain_text("Choose the Stories / Reels file of ad 1")
    expect(page.locator(".cbd-publish-all")).to_be_disabled()
    box.fill("")
    box.blur()
    expect(said).not_to_contain_text("Choose the Stories / Reels file")     # an empty optional field is fine
    box.fill("another name.png")
    box.blur()
    expect(said).to_contain_text("Choose the Stories / Reels file of ad 1")
    expect(box).to_have_attribute("data-bb-gap", "")
    expect(page.locator(".cbd-publish-all")).to_be_disabled()
    box.fill("alpha.png")
    expect(hidden).to_have_value("alpha.png")
    expect(said).not_to_contain_text("Choose the Stories / Reels file")
    assert not page.errors, page.errors
