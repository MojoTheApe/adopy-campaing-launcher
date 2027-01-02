"""ACL-3630: own account actions and list tools in Company traffic. Offline browser, invented data.

The stand answers every request of each operation itself and keeps its method, path and body; a request it does not
know fails the test. No profile is opened and nothing leaves the machine."""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect

from src.web import account_links
from src.web.app import _ct_own_accounts as ct_own_accounts, templates
from tests import _acl3554_home_site as site
from tests.test_acl3554_home_browser import FONTS, choose, market  # noqa: F401
from tests.test_acl3629_account_tabs_browser import Stand as ContentsStand
from tests.test_builder_duplicate_buttons import browser  # noqa: F401
from tests.test_web_home import EMAIL

# Demo_AM01 stands in two countries; Demo_AM05 has no profile and no traffic.
MINE = [*site.MY_ACCOUNTS, ("Demo_AM01", "Chile", "")]
WARM = {"Demo_AM01": "warm", "Demo_AM02": "closed", "Demo_AM03": "open", "Demo_AM04": "by_hand", "Demo_AM06": "closed"}
ALIAS = {"Demo_AM02": "Demo_PROFILE_X84"}
EVIL = '<img src=x onerror="window.__pwned=1"> "quoted"'
LAUNCHES = [*site.LAUNCHES, (0, "Chile", "Demo_AM01", 3, 20, 2, 0)]


class Stand(ContentsStand):
    def __init__(self, make_view, render, traffic, available):
        super().__init__("", traffic)
        self.make_view, self.render_page, self.available = make_view, render, available
        self.accounts, self.notes, self.ops, self.removed = list(MINE), {}, [], set()
        self.fail: dict[str, tuple[int, dict]] = {}       # path → answer instead of success
        self.warm, self.can_act = dict(WARM), True
        self.job = {"state": "running", "results": {}}
        self.warm_asked: list[list[str]] = []
        self.holds, self.page_loads = {}, 0

    def view(self):
        view = self.make_view(self.accounts)
        view["notes"] = dict(self.notes)
        placed = {a for a, _, _ in self.accounts}
        gone = [a for a in dict.fromkeys(m[0] for m in MINE) if a not in placed and a not in self.removed]
        view["available"] = [{"account": a, "status": "new", "assets": []} for a in gone]
        for country in view["countries"]:
            for row in country.get("rows") or []:
                row["workbook_alias"] = ALIAS.get(row["account"], "")
        return self.adjust(view)

    adjust = staticmethod(lambda view: view)

    def route(self, r):
        request, url = r.request, urlparse(r.request.url)
        path, method = url.path, request.method
        if request.resource_type == "document":
            self.page_loads += 1
            return r.fulfill(content_type="text/html", body=self.render_page(self.view()))
        if request.resource_type not in ("fetch", "xhr"):
            return super().route(r)
        if path == "/api/company-traffic/own":          # ACL-3737: a read is over, the feed asks for these lines
            asked = parse_qs(url.query)["account"]
            return r.fulfill(json={"items": [i for i in ct_own_accounts(self.view())["items"] if i["account"] in asked]})
        query = parse_qs(url.query)
        if path == "/warm/state":
            names = query.get("account", [])
            self.warm_asked.append(names)
            return r.fulfill(json={"available": self.available, "actions": self.can_act, "reason": "Only on this computer.",
                                   "accounts": {a: {"state": self.warm[a], "closable": True} for a in names if a in self.warm}})
        if path in ("/account-map", "/account-map/available"):
            body = templates.env.get_template("_account_map.html").render(amap=self.view(), compare=None,
                                                                          compare_fragment_note="", mlx={})
            return r.fulfill(content_type="text/html", body=body)
        if path == "/account-refresh/state":
            return r.fulfill(json={"running": False, "queued": [], "rows": {}, "locks": {}, "holds": {}})
        if path.startswith("/warm/job/"):
            return r.fulfill(json=self.job)
        if path == "/api/buyer-holds" and method == "GET":
            names = query["accounts"][0].split(",")
            return r.fulfill(json={"accounts": {a: self.holds.get(a, {"account": a, "known": True, "held": False}) for a in names}})
        ops = ("/api/account-notes", "/account-links", "/account-map-remove", "/warm/open", "/warm/close", "/api/buyer-holds/take")
        if path not in ops:
            return super().route(r)
        body = request.post_data_json
        self.ops.append((method, path, body))
        if path in self.fail:
            status, data = self.fail[path]
            return r.fulfill(status=status, json=data)
        if path == "/api/account-notes":
            self.notes[body["account"]] = body["text"]
            return r.fulfill(json={"ok": True, "kind": "account", "account": body["account"], "key": body["account"],
                                   "text": body["text"]})
        if path == "/account-links":
            if body["action"] == "unlink":
                account_links.unlink(body["account"], "country", self.stored(body["value"]))
                self.accounts = [a for a in self.accounts if (a[0], a[1]) != (body["account"], self.stored(body["value"]))]
            return r.fulfill(json={"ok": True, "changed": True})
        if path == "/account-map-remove":
            for name, country, _ in self.accounts:
                if name == body["account_name"]:
                    account_links.unlink(name, "country", country)
            self.accounts = [a for a in self.accounts if a[0] != body["account_name"]]
            self.removed.add(body["account_name"])
            return r.fulfill(json={"ok": True})
        if path == "/warm/open":
            return r.fulfill(json={"job_id": "j1"})
        if path == "/warm/close":
            return r.fulfill(json={"results": {a: {"ok": True} for a in body["accounts"]}})
        self.holds[body["account"]] = {"account": body["account"], "known": True, "held": True, "mine": True,
                                       "by": "Alex Moor", "until": "18:00"}
        return r.fulfill(json={"ok": True, "hold": self.holds[body["account"]], "profile": {"account": body["account"]}})

    @staticmethod
    def stored(value):
        return {"PE": "Peru"}.get(value, value)

    def operations(self, path):
        return [(m, p, b) for m, p, b in self.ops if p == path]


@pytest.fixture
def feed(browser, monkeypatch, tmp_path):  # noqa: F811
    contexts, stands = [], []

    def make(width=1440, font="", theme="", web=False, available=True, adjust=None, traffic=None, setup=None):
        real_amap = site.amap
        render = lambda view: site.render(monkeypatch, tmp_path, view, "", EMAIL)  # noqa: E731
        if web:
            monkeypatch.setitem(templates.env.globals, "web_storage_ns", lambda: "demo")
        served = Stand(lambda accounts: real_amap(monkeypatch, tmp_path, accounts), render,
                       site.answer(site.frame(LAUNCHES)) if traffic is None else traffic, available)
        if adjust:
            served.adjust = adjust
        if setup:
            setup(served)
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


def open_country(page, country):
    head = page.locator(f'#ct-body [data-ct-country="{country}"]')
    if head.get_attribute("aria-expanded") != "true":
        head.click()


def line(page, account, country):
    open_country(page, country)
    key = f'["{country}",'
    return page.locator(f"#ct-body tr.ct-acct:has([data-f^='account:{key}'])").filter(has_text=account)


def acts(page, account, country):
    return line(page, account, country).locator(".ct-own-acts")


def dialog(page):
    return page.locator("dialog[open]")


def press(page, name):
    dialog(page).get_by_role("button", name=name, exact=True).click()


def note_box(page):
    return page.locator(".amap-note-pop textarea")


def feed_reload(page):
    """The feed reads its data again, as after a fresh statistics report."""
    with page.expect_response(lambda r: "/api/company-traffic?" in r.url or r.url.endswith("/api/company-traffic")):
        page.evaluate("document.dispatchEvent(new CustomEvent('acl:report-refreshed'))")


def test_own_lines_have_note_open_or_dot_and_icons_and_other_lines_have_none(feed):
    page = feed()
    warm = acts(page, "Demo_AM01", "Peru")
    expect(warm.locator(".ct-notef")).to_have_count(1)
    expect(warm.locator(".ct-opened")).to_be_visible()
    expect(warm.locator(".ct-open")).to_be_hidden()
    assert [b.get_attribute("title") for b in warm.locator(".ct-ic").all()] == ["Remove from Peru", "Remove from ACM"]
    closed = acts(page, "Demo_AM02", "Colombia")
    expect(closed.get_by_role("button", name="Open", exact=True)).to_be_visible()
    expect(closed.locator(".ct-opened")).to_be_hidden()
    expect(acts(page, "Demo_AM03", "Chile").locator(".ct-opened")).to_be_visible()      # open, not by the dashboard
    expect(acts(page, "Demo_AM04", "Saudi Arabia").locator(".ct-open")).to_be_visible()  # by hand: Open asks to reopen
    bare = acts(page, "Demo_AM05", "Peru")                                              # no profile
    expect(bare.locator(".ct-open, .ct-opened")).to_have_count(0)
    other = line(page, "Demo_NV21", "Peru")
    expect(other).to_have_count(1)
    expect(other.locator(".ct-notef, .ct-open, .ct-ic, .ct-own-acts")).to_have_count(0)
    assert {a for names in page.served.warm_asked for a in names} <= {a for a, _, _ in MINE}
    assert not page.served.ops and not page.errors, page.errors


def test_a_name_that_fits_two_own_accounts_and_an_account_off_the_map_get_no_actions(feed):
    traffic = site.answer(site.frame([(0, "Peru", "Demo_X1", 1, 100, 5, 1), (0, "Peru", "Demo_X9", 2, 50, 4, 0)]))
    page = feed(traffic=traffic, setup=lambda s: s.accounts.extend([("Demo_X1 SA", "Peru", ""), ("Demo_X1 PE", "Peru", "")]))
    fits = page.locator("#ct-body tr.ct-acct", has_text="could be Demo_X1 PE or Demo_X1 SA")
    open_country(page, "Peru")
    expect(fits).to_have_count(1)
    expect(fits.locator(".ct-own-acts, .ct-notef, .ct-ic, .ct-offmap")).to_have_count(0)
    off = line(page, "Demo_X9", "Peru")
    expect(off.locator(".ct-offmap")).to_have_text("Not on your map")
    expect(off.locator(".ct-own-acts, .ct-ic")).to_have_count(0)


def test_a_saved_note_shows_in_every_line_of_the_account_and_after_a_reload(feed):
    page = feed()
    field = acts(page, "Demo_AM01", "Peru").locator(".ct-notef")
    field.click()
    note_box(page).fill(EVIL)
    note_box(page).press("Enter")
    expect(field).to_have_text(EVIL)
    assert page.served.ops == [("POST", "/api/account-notes", {"account": "Demo_AM01", "text": EVIL, "was": ""})]
    expect(acts(page, "Demo_AM01", "Chile").locator(".ct-notef")).to_have_text(EVIL)    # the same account, other country
    page.reload()
    expect(acts(page, "Demo_AM01", "Peru").locator(".ct-notef")).to_have_text(EVIL)
    assert page.evaluate("window.__pwned") is None and not page.errors, page.errors


def test_a_half_typed_note_keeps_text_and_focus_through_a_redraw_and_a_feed_reload(feed):
    page = feed()
    field = acts(page, "Demo_AM02", "Colombia").locator(".ct-notef")
    field.focus()
    field.press("Enter")
    note_box(page).type("half a note")
    feed_reload(page)
    expect(note_box(page)).to_have_value("half a note")
    expect(note_box(page)).to_be_focused()
    assert not page.served.ops
    note_box(page).press("Escape")
    expect(acts(page, "Demo_AM02", "Colombia").locator(".ct-notef")).to_have_text("half a note")
    expect(acts(page, "Demo_AM02", "Colombia").locator(".ct-notef")).to_be_focused()    # back where it was opened
    page.served.ops.clear()
    feed_reload(page)
    expect(acts(page, "Demo_AM02", "Colombia").locator(".ct-notef")).to_be_focused()    # the field keeps the focus


@pytest.mark.parametrize("answer,why", [((500, {"ok": False, "error": "Could not save the note. Try again."}),
                                         "Could not save the note. Try again."),
                                        ((403, {"detail": "Outside your scope."}), "failed")])
def test_a_refused_note_shows_why_in_the_row_and_keeps_the_text(feed, answer, why):
    page = feed()
    page.served.fail["/api/account-notes"] = answer
    field = acts(page, "Demo_AM01", "Peru").locator(".ct-notef")
    field.click()
    note_box(page).fill("keep me")
    note_box(page).press("Enter")
    error = acts(page, "Demo_AM01", "Peru").locator(".ct-nerr")
    expect(error).to_have_text(f"Note not saved: {why}")
    expect(field).to_have_text("keep me")
    page.mouse.click(5, 5)                    # outside: tries once more, refused again
    acts(page, "Demo_AM02", "Colombia").locator(".ct-notef").click()     # another note: the first is not lost
    note_box(page).press("Escape")
    market(page, "GCC")
    market(page, "All")
    feed_reload(page)
    field = acts(page, "Demo_AM01", "Peru").locator(".ct-notef")
    expect(field).to_have_text("keep me")
    expect(acts(page, "Demo_AM01", "Peru").locator(".ct-nerr")).to_have_text(f"Note not saved: {why}")
    del page.served.fail["/api/account-notes"]
    field.click()
    expect(note_box(page)).to_have_value("keep me")
    note_box(page).press("Enter")
    expect(acts(page, "Demo_AM01", "Peru").locator(".ct-nerr")).to_be_hidden()
    assert page.served.notes == {"Demo_AM01": "keep me"} and not page.errors, page.errors


def test_open_calls_the_same_operation_survives_a_redraw_and_becomes_the_green_dot(feed):
    page = feed()
    row = acts(page, "Demo_AM02", "Colombia")
    row.get_by_role("button", name="Open", exact=True).click()
    expect(row.locator(".ct-open")).to_have_text("Opening…")
    expect(row.locator(".ct-open")).to_be_disabled()
    feed_reload(page)
    market(page, "GCC")
    market(page, "All")
    row = acts(page, "Demo_AM02", "Colombia")
    expect(row.locator(".ct-open")).to_have_text("Opening…")
    page.served.warm["Demo_AM02"] = "warm"
    page.served.job = {"state": "done", "results": {"Demo_AM02": {"ok": True, "status_reason": "Demo reason"}}}
    expect(row.locator(".ct-opened")).to_be_visible(timeout=10000)
    expect(row.locator(".ct-open")).to_be_hidden()
    expect(row.locator(".aov-open-msg")).to_contain_text("Opened.")
    assert page.served.ops == [("POST", "/warm/open", {"accounts": ["Demo_AM02"], "confirm_reopen": False})]


@pytest.mark.parametrize("fail,job,why", [
    ((409, {"error": "Too many profiles are open."}), None, "Too many profiles are open."),
    (None, {"state": "done", "results": {"Demo_AM02": {"ok": False, "message": "Multilogin did not start it"}}},
     "Multilogin did not start it")])
def test_a_failed_open_shows_why_in_the_row_and_leaves_open(feed, fail, job, why):
    page = feed()
    if fail:
        page.served.fail["/warm/open"] = fail
    else:
        page.served.job = job
    row = acts(page, "Demo_AM02", "Colombia")
    row.get_by_role("button", name="Open", exact=True).click()
    expect(row.locator(".aov-open-msg")).to_have_text(why, timeout=10000)
    expect(row.locator(".ct-open")).to_have_text("Open")
    expect(row.locator(".ct-open")).to_be_enabled()
    expect(row.locator(".ct-opened")).to_be_hidden()


def test_without_the_api_there_is_no_open_and_no_dot(feed):
    page = feed(available=False)
    row = acts(page, "Demo_AM02", "Colombia")
    expect(row.locator(".ct-open")).to_be_hidden()
    expect(row.locator(".ct-opened")).to_be_hidden()


def keyed_by_code(view):
    """The store holds a code, the page shows the name: the code is what has to be sent."""
    for country in view["countries"]:
        if country["country"] == "Peru":
            country["key"] = "PE"
    return view


def test_remove_from_country_asks_sends_the_stored_key_and_moves_only_that_country(feed):
    page = feed(adjust=keyed_by_code)
    button = acts(page, "Demo_AM01", "Peru").locator("[data-ct-unlink]")
    button.click()
    expect(dialog(page)).to_contain_text("Take Demo_AM01 out of Peru?")
    expect(dialog(page)).to_contain_text("moves to Available accounts")
    expect(dialog(page)).to_contain_text("The account stays in ACM")
    press(page, "Cancel")
    assert page.served.ops == []
    acts(page, "Demo_AM05", "Peru").locator("[data-ct-unlink]").click()
    press(page, "Take out")
    expect(page.locator('.amap-available tr', has_text="Demo_AM05")).to_have_count(1)
    assert page.served.ops == [("POST", "/account-links",
                                {"action": "unlink", "kind": "country", "value": "PE", "account": "Demo_AM05"})]
    open_country(page, "Peru")
    expect(page.locator("#ct-body tr.ct-acct", has_text="Demo_AM05")).to_have_count(0)
    assert page.served.page_loads == 1 and not page.errors, page.errors


def test_the_same_account_in_two_countries_leaves_only_the_chosen_one(feed):
    page = feed()
    acts(page, "Demo_AM01", "Chile").locator("[data-ct-unlink]").click()
    press(page, "Take out")
    expect(line(page, "Demo_AM01", "Chile").locator("[data-ct-unlink]")).to_have_count(0)   # its traffic stays listed
    expect(line(page, "Demo_AM01", "Chile").locator("[data-ct-bin]")).to_have_count(1)      # still on the map in Peru
    expect(acts(page, "Demo_AM01", "Peru").locator("[data-ct-unlink]")).to_have_count(1)
    assert page.served.operations("/account-links")[0][2]["value"] == "Chile"


def test_a_refused_remove_from_country_shows_why_and_changes_nothing(feed):
    page = feed()
    page.served.fail["/account-links"] = (403, {"detail": "This account is outside your scope."})
    acts(page, "Demo_AM05", "Peru").locator("[data-ct-unlink]").click()
    press(page, "Take out")
    row = acts(page, "Demo_AM05", "Peru")
    expect(row.locator(".acl-inline-err")).to_have_text("This account is outside your scope.")
    market(page, "GCC")
    market(page, "All")
    expect(acts(page, "Demo_AM05", "Peru").locator(".acl-inline-err")).to_be_visible()
    expect(acts(page, "Demo_AM05", "Peru").locator("[data-ct-unlink]")).to_be_enabled()
    assert page.served.page_loads == 1


def test_remove_from_acm_names_the_running_budget_and_the_account_is_gone_afterwards(feed):
    page = feed()
    button = acts(page, "Demo_AM01", "Peru").locator("[data-ct-bin]")
    button.click()
    # two launches of Peru with a daily budget each; the third one, in Chile, has none known
    expect(dialog(page)).to_contain_text("Remove Demo_AM01")
    expect(dialog(page)).to_contain_text("from ACM")
    expect(dialog(page)).to_contain_text("Nothing changes in Meta: running campaigns keep running.")
    press(page, "Cancel")
    acts(page, "Demo_AM02", "Colombia").locator("[data-ct-bin]").click()
    expect(dialog(page)).to_contain_text("Nothing changes in Meta: running campaigns keep spending, $35 a day for the ones listed here.")
    press(page, "Cancel")
    assert page.served.ops == [] and page.served.page_loads == 1
    acts(page, "Demo_AM05", "Peru").locator("[data-ct-bin]").click()
    with page.expect_navigation():
        press(page, "Remove from ACM")
    assert page.served.ops == [("POST", "/account-map-remove", {"account_name": "Demo_AM05", "also_unlink": True})]
    open_country(page, "Peru")
    expect(page.locator("#ct-body tr.ct-acct", has_text="Demo_AM05")).to_have_count(0)
    expect(page.locator("#ct-body [data-ct-own='all']")).to_have_text("All 5")


def test_a_refused_remove_from_acm_shows_why_and_changes_nothing(feed):
    page = feed()
    page.served.fail["/account-map-remove"] = (403, {"detail": "This account is outside your scope."})
    acts(page, "Demo_AM05", "Peru").locator("[data-ct-bin]").click()
    press(page, "Remove from ACM")
    expect(acts(page, "Demo_AM05", "Peru").locator(".acl-inline-err")).to_have_text("This account is outside your scope.")
    assert page.served.page_loads == 1


def test_remove_from_acm_with_a_silent_hub_says_so_before_the_page_reloads(feed):
    # ACL-3670: the server removes here and names what the Hub has not accepted yet.
    page = feed()
    page.served.fail["/account-map-remove"] = (200, {"ok": True, "waiting": ["Demo_AM05"]})
    acts(page, "Demo_AM05", "Peru").locator("[data-ct-bin]").click()
    press(page, "Remove from ACM")
    expect(dialog(page)).to_contain_text("The ACL Hub did not answer, so it does not have this removal yet.")
    expect(dialog(page)).to_contain_text("ACM sends it again on the next sync.")
    assert page.served.page_loads == 1
    with page.expect_navigation():
        press(page, "OK")


def names_shown(page):
    return sorted(set(page.locator("#ct-body tr.ct-acct .ct-acct-name").all_inner_texts()))


def test_search_finds_by_account_and_by_profile_opens_the_country_and_reads_nothing(feed):
    page = feed()
    box = page.get_by_role("searchbox", name="Find account or profile")
    expect(page.locator("#ct-body tr.ct-acct", has_text="Demo_AM02")).to_have_count(0)
    box.press_sequentially("profile_x84")                      # the statistics name of Demo_AM02
    assert names_shown(page) == ["Demo_AM02"]
    expect(page.locator('#ct-body [data-ct-country="Colombia"]')).to_have_attribute("aria-expanded", "true")
    expect(box).to_be_focused()
    box.fill("demo_nv21")                                      # another buyer's, by name
    assert names_shown(page) == ["Demo_NV21"]
    feed_reload(page)
    expect(box).to_have_value("demo_nv21")
    box.fill("nothing_like_it")
    expect(page.locator("#ct-body .ct-none")).to_have_text("No account matches “nothing_like_it”.")
    box.press("Escape")
    expect(box).to_have_value("")
    expect(page.locator('#ct-body [data-ct-country="Colombia"]')).to_have_attribute("aria-expanded", "false")
    assert page.served.contents == [] and page.served.ops == [] and not page.errors, page.errors


def test_search_does_not_read_an_account_opened_before_the_feed_was_read_again(feed):
    page = feed()
    line(page, "Demo_AM02", "Colombia").locator("[data-ct-account]").click()
    expect(page.locator('#ct-body [role="tab"]')).to_have_count(3)
    page.locator('#ct-body [data-ct-country="Colombia"]').click()      # closed again, then the data is read anew
    feed_reload(page)
    asked = len(page.served.contents)
    page.get_by_role("searchbox", name="Find account or profile").fill("demo_am02")
    expect(page.locator("#ct-body tr.ct-acct")).to_have_count(1)
    assert len(page.served.contents) == asked


def test_search_says_when_the_filters_hide_what_it_found(feed):
    page = feed()
    market(page, "GCC")
    page.get_by_role("searchbox", name="Find account or profile").fill("demo_am02")
    found = page.locator(".ct-found")
    expect(found).to_contain_text("1 matching account is hidden by the filters.")
    found.get_by_role("button", name="Show all").click()
    assert names_shown(page) == ["Demo_AM02"]
    expect(found).to_be_hidden()
    expect(page.locator('[data-ct-market="All"]')).to_have_attribute("aria-pressed", "true")


def test_the_tools_stand_in_one_row_and_call_the_operations_of_the_list_below(feed):
    page = feed(width=1440)
    tools = page.locator(".ct-tools")
    order = tools.locator("> input, > button").evaluate_all("els => els.map(e => e.textContent || e.placeholder)")
    assert order == ["Find account or profile", "Add account", "Add country", "Expand all", "Collapse all"]
    tools.get_by_role("button", name="Add account").click()
    assert page.locator("#ual-root, #ua-root").first.evaluate("e => e.open") is True
    tools.get_by_role("button", name="Add country").click()
    name = page.get_by_role("textbox", name="New country", exact=True)
    expect(name).to_be_focused()
    tools.locator("[data-ct-savecountry]").click()
    expect(page.locator("#ct-new-msg")).to_have_text("name the country")
    name.fill("Demo_Land")
    page.served.fail["/account-links"] = (503, {"ok": False, "error": "Accounts can't be loaded, try again."})
    name.press("Enter")
    expect(page.locator("#ct-new-msg")).to_have_text("Accounts can't be loaded, try again.")
    expect(name).to_have_value("Demo_Land")
    del page.served.fail["/account-links"]
    page.locator("#ct-new-country-acc").select_option("Demo_AM02")
    with page.expect_navigation():
        name.press("Enter")
    assert page.served.operations("/account-links")[-1] == (
        "POST", "/account-links", {"action": "link", "kind": "country", "value": "Demo_Land", "account": "Demo_AM02"})
    page.locator('[data-ct-view="board"]').click()
    expect(page.locator(".ct-tools")).to_be_hidden()


def menu(page, country):
    page.locator(f'#ct-body [data-ct-menu="{country}"]').click()
    return page.locator("#ct-menu")


def test_the_country_menu_works_from_the_keyboard_one_at_a_time(feed):
    page = feed()
    button = page.locator('#ct-body [data-ct-menu="Peru"]')
    button.focus()
    button.press("Enter")
    box = page.locator("#ct-menu")
    expect(box).to_be_visible()
    expect(button).to_have_attribute("aria-expanded", "true")
    items = box.get_by_role("menuitem")
    assert [t.strip() for t in items.all_inner_texts()] == ["Open profiles for today", "Close profiles", "Remove country"]
    expect(items.nth(0)).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(items.nth(1)).to_be_focused()
    page.keyboard.press("End")
    expect(items.nth(2)).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(items.nth(0)).to_be_focused()
    page.keyboard.press("Escape")
    expect(box).to_be_hidden()
    expect(button).to_be_focused()
    menu(page, "Peru")
    menu(page, "Chile")
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(box).to_have_attribute("aria-label", "Actions for Chile")
    page.mouse.click(5, 5)
    expect(box).to_be_hidden()
    # a country with no account of the person has no menu
    expect(page.locator('#ct-body [data-ct-menu="Kuwait"]')).to_have_count(0)
    assert page.served.ops == []


def test_open_and_close_profiles_of_a_country_send_its_own_accounts(feed):
    page = feed()
    page.served.job = {"state": "done", "results": {"Demo_AM01": {"ok": True}}}
    menu(page, "Peru").get_by_role("menuitem", name="Open profiles for today").click()
    message = page.locator('.ct-cnode[data-country="Peru"] .warm-msg')
    expect(message).to_have_text("1 of 1 ready.", timeout=10000)
    assert page.served.ops == [("POST", "/warm/open", {"accounts": ["Demo_AM01"], "confirm_reopen": False})]
    page.served.ops.clear()
    menu(page, "Peru").get_by_role("menuitem", name="Close profiles").click()
    expect(dialog(page)).to_contain_text("Close 1 profile(s)?")
    press(page, "Cancel")
    assert page.served.ops == []
    menu(page, "Peru").get_by_role("menuitem", name="Close profiles").click()
    press(page, "Close profiles")
    expect(message).to_have_text("1 closed.")
    assert page.served.ops == [("POST", "/warm/close", {"accounts": ["Demo_AM01"], "confirm": True})]
    page.served.fail["/warm/close"] = (409, {"error": "Another action is using a profile."})
    menu(page, "Peru").get_by_role("menuitem", name="Close profiles").click()
    press(page, "Close profiles")
    expect(message).to_have_text("Another action is using a profile.")
    market(page, "GCC")
    market(page, "All")
    expect(page.locator('.ct-cnode[data-country="Peru"] .warm-msg')).to_have_text("Another action is using a profile.")


def test_manage_and_remove_country_are_the_same_operations(feed):
    page = feed(adjust=keyed_by_code)
    page.evaluate("""() => { const a = document.createElement('a'); a.className = 'sidebar-link'; a.dataset.view = 'country-peru-manage';
      a.addEventListener('click', () => { window.__manage = a.dataset.view; }); document.body.appendChild(a); }""")
    menu(page, "Peru").get_by_role("menuitem", name="Manage").click()
    assert page.evaluate("window.__manage") == "country-peru-manage"
    menu(page, "Peru").get_by_role("menuitem", name="Remove country").click()
    expect(dialog(page)).to_contain_text("Remove Peru?")
    press(page, "Cancel")
    assert page.served.ops == []
    page.served.fail["/account-links"] = (500, {"ok": False, "error": "Could not save: disk"})
    menu(page, "Peru").get_by_role("menuitem", name="Remove country").click()
    press(page, "Remove country")
    expect(page.locator('.ct-cnode[data-country="Peru"] .acl-inline-err')).to_have_text("Could not save: disk")
    assert page.served.page_loads == 1
    del page.served.fail["/account-links"]
    menu(page, "Peru").get_by_role("menuitem", name="Remove country").click()
    with page.expect_navigation():
        press(page, "Remove country")
    assert page.served.ops[-1] == ("POST", "/account-links", {"action": "close", "kind": "country", "value": "PE"})


def other_buyer(view):
    """Desktop with another Workspace buyer chosen: the map is theirs, the person's own countries come apart."""
    own = view["countries"]
    theirs = [{**c, "rows": [], "key": c["key"]} for c in own if c["country"] == "Peru"]
    for mc in theirs:
        mc.update(state_counts={})
    return {**view, "countries": theirs, "own_countries": own}


def test_with_another_workspace_buyer_actions_are_for_own_accounts_and_remove_country_says_why_not(feed):
    page = feed(adjust=other_buyer)
    acts(page, "Demo_AM02", "Colombia").locator("[data-ct-unlink]").click()
    expect(dialog(page)).to_contain_text("Take Demo_AM02 out of Colombia?")
    press(page, "Cancel")
    box = menu(page, "Colombia")
    remove = box.get_by_role("menuitem", name="Remove country")
    expect(remove).to_have_attribute("aria-disabled", "true")
    expect(remove).to_contain_text("Choose your own name in Workspace")
    remove.click(force=True)
    expect(dialog(page)).to_have_count(0)
    expect(box.get_by_role("menuitem", name="Manage")).to_have_count(0)
    assert page.served.ops == []


def test_with_another_workspace_buyer_add_account_and_add_country_are_off_and_say_why(feed):
    page = feed(adjust=other_buyer)
    page.evaluate("() => { window.amapOpenAdd = () => { window.__added = true; }; }")
    for name in ("Add account", "Add country"):
        button = page.locator(".ct-tools").get_by_role("button", name=name)
        expect(button).to_be_disabled()
        expect(button).to_have_accessible_description("Choose your own name in Workspace to add accounts and countries.")
        button.click(force=True)
    expect(page.locator(".ct-otherb")).to_be_visible()
    expect(page.locator("#ct-addc")).to_be_hidden()
    assert page.evaluate("window.__added") is None and page.served.ops == []


def test_an_open_country_form_closes_when_another_buyer_is_chosen(feed):
    page = feed()
    button = page.locator(".ct-tools").get_by_role("button", name="Add country")
    button.click()
    expect(page.locator("#ct-addc")).to_be_visible()
    page.evaluate("""() => {                                 // the account map of the page, as the server marks it
      const map = document.getElementById('ct-own-accounts');
      map.textContent = JSON.stringify({ ...JSON.parse(map.textContent), other_buyer: true });
      window.aclCompanyTraffic.reload();
    }""")
    expect(page.locator("#ct-addc")).to_be_hidden()
    expect(button).to_be_disabled()
    expect(button).to_have_attribute("aria-expanded", "false")
    assert page.served.ops == []


def test_with_the_own_name_in_workspace_adding_is_on(feed):
    page = feed()
    expect(page.locator(".ct-otherb")).to_be_hidden()
    for name in ("Add account", "Add country"):
        expect(page.locator(".ct-tools").get_by_role("button", name=name)).to_be_enabled()


def test_the_profile_state_is_asked_once_and_not_on_redraws(feed):
    page = feed()
    acts(page, "Demo_AM02", "Colombia")
    page.wait_for_load_state("networkidle")
    asked = len(page.served.warm_asked)
    assert asked
    for name in ("GCC", "All", "Latam", "All"):
        market(page, name)
    page.locator("#ct-search").fill("AM0")
    page.locator("#ct-search").fill("")
    feed_reload(page)
    page.evaluate("window.aclCompanyTraffic.takeAccounts(document)")
    page.wait_for_timeout(500)
    assert len(page.served.warm_asked) == asked, page.served.warm_asked[asked:]


def test_opened_goes_away_when_the_profile_is_closed(feed):
    page = feed()
    row = acts(page, "Demo_AM02", "Colombia")
    page.served.warm["Demo_AM02"] = "warm"
    page.served.job = {"state": "done", "results": {"Demo_AM02": {"ok": True, "status_reason": "Demo reason"}}}
    row.get_by_role("button", name="Open", exact=True).click()
    expect(row.locator(".ct-opened")).to_be_visible(timeout=10000)
    expect(row.locator(".aov-open-msg")).to_contain_text("Opened.")
    page.served.warm["Demo_AM02"] = "closed"
    menu(page, "Colombia").get_by_role("menuitem", name="Close profiles").click()
    press(page, "Close profiles")
    expect(row.get_by_role("button", name="Open", exact=True)).to_be_visible()
    expect(row.locator(".aov-open-msg")).to_have_text("")


def test_an_account_that_is_being_opened_cannot_be_opened_from_its_other_country(feed):
    page = feed()
    page.served.warm.pop("Demo_AM01", None)
    page.evaluate("window.aclWarmHome.refresh()")
    first, other = acts(page, "Demo_AM01", "Peru"), acts(page, "Demo_AM01", "Chile")
    expect(first.locator(".ct-open")).to_be_enabled()
    first.locator(".ct-open").click()
    expect(first.locator(".ct-open")).to_have_text("Opening…")
    expect(other.locator(".ct-open")).to_be_disabled()
    expect(other.locator(".ct-open")).to_have_attribute("title", "This profile is being opened")
    page.served.job = {"state": "done", "results": {"Demo_AM01": {"ok": False, "message": "Demo refusal"}}}
    expect(other.locator(".ct-open")).to_be_enabled(timeout=10000)


def test_open_on_my_laptop_takes_the_account_as_open_on_my_pc_does(feed):
    page = feed(web=True)
    row = acts(page, "Demo_AM02", "Colombia")
    icon = row.get_by_role("button", name="Open on my laptop: Demo_AM02")
    expect(icon).to_have_attribute("title", "Open on my laptop")
    page.served.fail["/api/buyer-holds/take"] = (409, {"ok": False, "error": "A run is using this profile."})
    icon.click()
    expect(row.locator(".ct-aerr")).to_have_text("A run is using this profile.")
    expect(row.locator(".ct-bh [data-bh-act='return']")).to_have_count(0)
    del page.served.fail["/api/buyer-holds/take"]
    icon.click()
    expect(row.locator(".ct-bh")).to_contain_text("Return to server")
    market(page, "GCC")
    market(page, "All")
    expect(acts(page, "Demo_AM02", "Colombia").locator(".ct-bh")).to_contain_text("with buyer Alex Moor until 18:00")
    assert page.served.operations("/api/buyer-holds/take")[-1] == (
        "POST", "/api/buyer-holds/take", {"account": "Demo_AM02", "job_id": ""})
    assert not page.errors, page.errors


def test_the_desktop_app_has_no_open_on_my_laptop(feed):
    page = feed()
    expect(acts(page, "Demo_AM02", "Colombia").locator("[data-ct-laptop]")).to_have_count(0)


@pytest.mark.parametrize("width,theme", [(1600, ""), (1440, ""), (1366, "dark"), (390, ""), (390, "dark")])
@pytest.mark.parametrize("font", FONTS, ids=["own", "wide"])
def test_it_fits_without_sideways_scroll(feed, width, theme, font):
    page = feed(width=width, theme=theme, font=font, web=True)
    page.served.fail["/api/account-notes"] = (500, {"ok": False, "error": "Could not save the note. Try again."})
    field = acts(page, "Demo_AM02", "Colombia").locator(".ct-notef")
    field.click()
    note_box(page).fill("A long note about which videos work best for this account and why they do")
    note_box(page).press("Enter")
    note_box(page).press("Escape")
    expect(acts(page, "Demo_AM02", "Colombia").locator(".ct-nerr")).to_be_visible()
    for country in ("Peru", "Chile"):
        open_country(page, country)
    wide = page.evaluate("""() => ({page: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      table: (() => { const s = document.querySelector('#ct-body .ct-scroll'); return s.scrollWidth - s.clientWidth; })(),
      out: [...document.querySelectorAll('#ct-body .ct-own-acts > *, .ct-tools > *, .ct-cnode .ct-dots')].filter(e => {
        if (!e.offsetParent) return false;
        const r = e.getBoundingClientRect(), c = (e.closest('td') || document.getElementById('ct-body')).getBoundingClientRect();
        return r.width && (r.left < c.left - 1 || r.right > c.right + 1); }).map(e => e.className || e.tagName),
      icons: [...document.querySelectorAll('#ct-body .ct-ic svg')].map(s => s.getBoundingClientRect().width)})""")
    assert wide["page"] <= 0 and wide["table"] <= 0 and wide["out"] == [], wide
    assert wide["icons"] and min(wide["icons"]) >= 16
    if width == 390:                    # the controls wrap under the line
        row = line(page, "Demo_AM02", "Colombia")
        head = row.locator("td").first.bounding_box()
        assert row.locator(".ct-own-acts").bounding_box()["y"] >= head["y"] + head["height"] - 1
    assert not page.errors, page.errors


def test_compact_and_board_have_no_account_controls(feed):
    page = feed()
    for view in ("compact", "board"):
        page.locator(f'[data-ct-view="{view}"]').click()
        expect(page.locator("#ct-body .ct-own-acts, #ct-body [data-ct-menu]")).to_have_count(0)
        expect(page.locator(".ct-tools")).to_be_hidden()


@pytest.mark.parametrize("width", [1600, 1440, 1366])
@pytest.mark.parametrize("font", FONTS, ids=["own", "wide"])
def test_both_names_of_a_line_that_fits_two_accounts_are_whole_in_the_buyer_cell(feed, width, font):
    names = ["Demo_LONGNAME_X1 PE", "Demo_LONGNAME_X1 SA"]
    traffic = site.answer(site.frame([(0, "Peru", "Demo_LONGNAME_X1", 1, 100, 5, 1)]))
    page = feed(width=width, font=font, traffic=traffic, setup=lambda s: s.accounts.extend([(n, "Peru", "") for n in names]))
    open_country(page, "Peru")
    state = page.locator("#ct-body td.ct-owner .ct-state.ct-fits")
    words = f"could be {names[0]} or {names[1]}"
    expect(state).to_have_text(words)
    assert words in state.get_attribute("title")
    cut = state.evaluate("""e => { const td = e.closest('td'), c = td.getBoundingClientRect(), r = document.createRange();
      r.selectNodeContents(e);
      return {cell: td.scrollWidth - td.clientWidth,
        out: [...r.getClientRects()].filter(b => b.left < c.left - 1 || b.right > c.right + 1 || b.bottom > c.bottom + 1).length}; }""")
    assert cut["cell"] <= 0 and not cut["out"], cut
    active = page.locator("#ct-body td.ct-owner .ct-state:not(.ct-fits)").first
    assert active.evaluate("e => getComputedStyle(e).whiteSpace") == "nowrap"
