"""ACL-3526: Home, Accounts, the header and the menu — who sees what, and that it fits. Offline, synthetic data."""
import re
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import expect

from src.web import app as web
from tests.test_builder_duplicate_buttons import browser  # noqa: F401
from tests.test_web_home import EMAIL, _web_report

ROOT = Path(__file__).resolve().parents[1]
LONG = "a.very.long.person.name-for-the-header@example-company.test"


def _request(role=None):
    headers = [(b"x-acl-web-role", role.encode())] if role else []
    return web.Request({"type": "http", "method": "GET", "path": "/", "headers": headers, "query_string": b""})


def test_the_role_comes_from_the_gateway_and_an_unknown_one_is_a_buyer(monkeypatch):
    monkeypatch.setattr(web._web_child, "is_web_child", lambda: False)
    assert web._web_role(_request("admin")) == "", "Desktop has no role"
    monkeypatch.setattr(web._web_child, "is_web_child", lambda: True)
    assert [web._web_role(_request(r)) for r in ("admin", "team_lead", "buyer", "owner", None)] == [
        "admin", "team_lead", "buyer", "buyer", "buyer"]


def test_a_country_that_is_on_home_is_offered_once_under_its_stored_key():
    everywhere = web._place_countries()
    names = [name for _, name in everywhere["all"]]
    assert everywhere["home"] == [] and "Chile" in names and len(names) == len(set(names)) > 50
    offered = web._place_countries([{"key": "CL", "country": "Chile"}, {"key": "Chile", "country": "Chile"},
                                    {"key": "", "country": "Peru", "virtual": True}])
    assert offered["home"] == [["CL", "Chile"]]
    others = [name for _, name in offered["all"]]
    assert "Chile" not in others and "Peru" in others


@pytest.fixture
def page_of(browser, monkeypatch, tmp_path):
    """The whole page as this role gets it. "" is Desktop."""
    contexts = []

    def make(role, width=1280, height=900, **amap):
        if role:
            monkeypatch.setenv("ACL_WEB_USER", EMAIL)
        else:
            monkeypatch.delenv("ACL_WEB_USER", raising=False)
        monkeypatch.setitem(web.templates.env.globals, "web_role", lambda *_: role)
        html = _web_report(monkeypatch, tmp_path)
        if amap:
            view = {**web.templates.env.globals["account_map"], **amap}
            monkeypatch.setitem(web.templates.env.globals, "account_map", view)
            from test_web_drill import _MOCK_REPORT, _render_html
            html = _render_html(_MOCK_REPORT, fb_backend="api")
        context = browser.new_context(viewport={"width": width, "height": height})
        contexts.append(context)
        page = context.new_page()
        page.errors, page.posts, page.html = [], [], html
        page.on("pageerror", lambda error: page.errors.append(str(error)))

        def route(r):
            request, path = r.request, urlparse(r.request.url).path
            if request.resource_type == "document":
                return r.fulfill(content_type="text/html", body=html)
            if path.startswith("/static/"):
                asset = ROOT / "src/web/static" / path[len("/static/"):]
                if asset.is_file():
                    return r.fulfill(path=str(asset))
            if request.resource_type == "script":
                return r.fulfill(content_type="application/javascript", body="")
            if path == "/api/buyer-feed":
                return r.fulfill(json={"identity": {"email": LONG, "role": role or "buyer"}})
            if path == "/account-links" and request.method == "POST":
                page.posts.append(request.post_data_json)
                return r.fulfill(status=409, json={"ok": False, "error": "refused"})
            return r.fulfill(json={"files": [], "profiles": [], "rows": [], "accounts": {}, "waiting": False,
                                   "running": [], "buyers": [], "goals": []})
        page.route("**/*", route)
        page.goto("https://acl.test/")
        return page
    yield make
    for context in contexts:
        context.close()


@pytest.mark.parametrize("role", ["", "buyer", "team_lead", "admin"])
def test_what_each_person_sees_in_the_header_and_on_accounts(page_of, role):
    page = page_of(role)
    desktop, computer = role == "", role in ("", "admin")
    assert (page.locator("#robot-health-link").count() == 1) == desktop
    assert (page.locator(".page-header [data-dashboard-performance]").count() == 1) == desktop
    assert (page.locator("#acl-version").count() == 1) == desktop
    assert (page.locator("#acl-update-btn").count() == 1) == desktop
    assert not page.locator("#acl-source-info").is_visible() or desktop
    expect(page.locator("#acl-built-at")).to_be_visible()
    expect(page.locator("#report-problem-btn")).to_be_visible()
    expect(page.locator("#recent-runs-link")).to_be_visible()
    assert page.locator("#buyer-feed").count() == 0
    page.locator('.sidebar-link[data-view="accounts"]').click()
    accounts = page.locator("#view-accounts")
    expect(accounts).to_be_visible()
    for block in ("#mp-box", "#rl-box"):
        assert (accounts.locator(block).count() == 1) == computer, block
    assert (accounts.locator(".amap-ml").count() > 0) == computer
    assert (accounts.get_by_text("RPA help").count() > 0) == desktop
    expect(accounts.locator("#ac-list")).to_be_attached()
    expect(accounts.get_by_placeholder("last letters: X84")).to_be_visible()
    assert not page.errors, page.errors


@pytest.mark.parametrize("area", [700, 860, 1000, 1200])
@pytest.mark.parametrize("role", ["buyer", "admin"])
def test_the_header_stays_in_two_rows_beside_the_open_builder(page_of, role, area):
    page = page_of(role, width=1920)
    # The Builder drawer takes its width from the page by padding the body.
    page.add_style_tag(content=f"body {{ padding-right: {1920 - area}px !important; }}")
    who = page.locator("#work-identity")
    expect(who).to_contain_text(LONG)
    seen = page.evaluate("""() => {
      const head = document.querySelector('header.page-header'), box = head.getBoundingClientRect();
      const parts = [...head.querySelectorAll('.brand-mark, .period-btn, #work-identity, #buyer-select, #acl-built-at, '
        + '#recent-runs-link, #report-problem-btn, #theme-toggle, #dash-refresh-btn')].map(e => e.getBoundingClientRect());
      const at = id => document.getElementById(id).getBoundingClientRect();
      return {area: box.width, height: box.height, inside: parts.every(r => r.left >= box.left && r.right <= box.right && r.bottom <= box.bottom),
              line: at('work-identity').height, report: at('report-problem-btn'), refresh: at('dash-refresh-btn')};
    }""")
    assert seen["inside"] and seen["height"] <= 140, seen
    assert seen["line"] <= 24, "the e-mail is on one line"
    assert LONG in who.get_attribute("title")
    same_row = abs((seen["report"]["top"] + seen["report"]["bottom"]) - (seen["refresh"]["top"] + seen["refresh"]["bottom"])) < 12
    assert same_row and seen["refresh"]["left"] - seen["report"]["right"] < 260, seen


def test_expanding_an_account_keeps_the_column_widths(page_of):
    page = page_of("buyer")
    widths = "() => [...document.querySelectorAll('#aov tr.aov-row td')].filter(c => c.offsetWidth).map(c => Math.round(c.getBoundingClientRect().width))"
    row = page.locator("#aov tr.aov-row")
    expect(row.locator("button.amap-caret")).to_be_visible()
    before = page.evaluate(widths)
    row.locator("button.amap-caret").click()
    opened = page.locator("#aov tr.aov-row + tr > td[colspan]").first
    expect(opened).to_be_visible()
    assert page.evaluate(widths) == before
    assert int(opened.get_attribute("colspan")) == len(before)


def test_remove_country_is_grey_and_says_where_the_accounts_go(page_of):
    page = page_of("buyer")
    button = page.locator("#aov-expanded .aov-rm")
    expect(button).to_have_text("Remove country")
    assert "danger" not in button.get_attribute("class")
    button.click()
    box = page.locator("dialog[open], .acl-dialog").first
    expect(box).to_contain_text("Remove Mexico?")
    expect(box).to_contain_text("1 account goes to Available accounts. Nothing is deleted")
    assert page.posts == []
    box.get_by_role("button", name="Remove country").click()
    page.wait_for_timeout(200)
    assert page.posts == [{"action": "close", "kind": "country", "value": "Mexico"}]
    expect(page.locator("#aov-expanded .aov-bh")).to_contain_text("refused")     # the reason stands next to the button
    expect(button).to_be_enabled()


@pytest.mark.parametrize("count, stay, text", [
    (0, 0, "It has no accounts. Nothing is deleted."),
    (2, 0, "2 accounts go to Available accounts. Nothing is deleted"),
    (3, 1, "2 accounts go to Available accounts. 1 account stays elsewhere on Home. Nothing is deleted"),
    (1, 1, "1 account stays elsewhere on Home. Nothing is deleted")])
def test_the_window_counts_only_the_accounts_that_become_available(page_of, count, stay, text):
    page = page_of("buyer")
    page.evaluate("([count, stay]) => { amapClose('country', 'CL', 'Chile', count, stay); }", [count, stay])
    box = page.locator("dialog[open], .acl-dialog").first
    expect(box).to_contain_text("Remove Chile?")
    expect(box).to_contain_text(text)


@pytest.mark.parametrize("status, body, text", [
    (503, {"detail": "Current Hub authorization is unavailable."}, "Accounts can't be loaded, try again."),
    (403, {"detail": "This account is outside your current operational scope."}, "outside your current operational scope"),
    (500, None, "Could not save. Try again. (HTTP 500)")])
def test_a_failed_save_is_told_in_a_sentence(page_of, status, body, text):
    page = page_of("buyer")
    shown = page.evaluate("""async ([status, body]) => {
      window.fetch = async () => ({ status, json: async () => { if (!body) throw new Error('no body'); return body; } });
      const line = document.createElement('span');
      await amapSend({ action: 'link' }, line);
      return line.textContent; }""", [status, body])
    assert text in shown


def test_putting_an_account_in_a_country_uses_the_link_operation(page_of):
    row = {"account": "Free one", "status": "active", "spend": 5, "assets": []}
    page = page_of("buyer", available=[row], activity_window={"days": 30, "from": "2026-11-01", "to": "2026-12-01"})
    select = page.get_by_label("Put Free one in a country")
    select.focus()
    groups = select.locator("optgroup").evaluate_all("g => g.map(x => [x.label, x.children.length])")
    assert select.locator("option", has_text="Mexico").get_attribute("value") == "Mexico"
    assert groups[0] == ["On Home", 1] and groups[1][0] == "Other countries" and groups[1][1] > 50
    select.select_option("Chile")
    expect(page.locator(".amap-available")).to_contain_text("refused")
    assert page.posts == [{"action": "link", "kind": "country", "value": "Chile", "account": "Free one"}]
    expect(select).to_have_value("")          # a refusal leaves the account where it was
    expect(select).to_be_enabled()


def test_without_accounts_one_message_and_the_whole_menu(page_of):
    page = page_of("buyer", no_accounts=True, countries=[], available=[], all_accounts=[])
    expect(page.locator("#amap-no-accounts")).to_be_visible()
    expect(page.locator("#workbook-period-notice")).to_have_count(0)
    expect(page.locator("#shared-goals")).to_be_hidden()      # ACL-3554: the editor waits behind Edit goals
    for view in ("home", "targets", "ad-texts", "accounts", "forms"):
        expect(page.locator(f'.sidebar-link[data-view="{view}"]')).to_be_visible()
    page.get_by_role("button", name="Add account", exact=True).click()
    block = page.locator("#ual-root")
    assert block.evaluate("e => e.open")
    expect(block.locator("textarea").first).to_be_focused()


def test_the_menu_folds_on_a_phone_and_a_choice_shows_its_section(page_of):
    page = page_of("buyer", width=390, height=800)
    toggle, item = page.locator("#sb-toggle"), page.locator('.sidebar-link[data-view="accounts"]')
    expect(toggle).to_be_visible()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(item).to_be_hidden()
    toggle.click()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    tab, heading = page.locator(".cbd-tab").bounding_box(), page.locator(".sb-head span").last.bounding_box()
    assert heading["x"] + heading["width"] <= tab["x"], "the Builder tab stands beside the menu, not on it"
    item.click()
    expect(item).to_be_hidden()
    expect(page.locator("#sb-current")).to_have_text("Accounts")
    title = page.locator("#view-accounts h2").first
    expect(title).to_be_in_viewport()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_the_menu_starts_under_the_header_and_scrolls_to_its_last_item(page_of):
    page = page_of("buyer", width=1280, height=420)
    expect(page.locator("#sb-toggle")).to_be_hidden()
    first, last = page.locator(".sidebar-home"), page.locator(".sidebar > *:visible").last
    for scroll in (0, 150, 100000):
        page.evaluate("y => scrollTo(0, y)", scroll)
        page.wait_for_timeout(100)
        page.locator(".sidebar").evaluate("e => { e.scrollTop = 0; }")
        covered = first.evaluate("""e => { const r = e.getBoundingClientRect();
          const top = document.elementFromPoint(r.left + 20, r.top + 2); return !(top && e.contains(top)); }""")
        assert not covered, scroll
        page.locator(".sidebar").evaluate("e => { e.scrollTop = e.scrollHeight; }")
        box = last.bounding_box()
        assert box["y"] + box["height"] <= 421, (scroll, box)


def test_save_and_remove_stay_on_the_screen_beside_the_open_builder(page_of):
    page = page_of("buyer", width=1536)
    account = {"label": "KLD_BFL_X84_a_long_account_name", "connected": True, "missing": [], "countries": ["Chile"],
               "country": "Chile", "ad_account_id": "act_1", "profile_id": "p", "local_only": False}
    page.route("**/accounts-overview*", lambda r: r.fulfill(json={"ok": True, "accounts": [account], "open_profiles": []}))
    page.evaluate("cbDrawer.open()")
    page.locator('.sidebar-link[data-view="accounts"]').click()
    expect(page.locator("#ac-list .ac-drop")).to_have_attribute("title", re.compile("stays assigned and in this list"))
    for button in (page.locator("#ac-list .ac-save"), page.locator("#ac-list .ac-drop")):
        expect(button).to_be_visible()
        assert button.evaluate("""e => { const r = e.getBoundingClientRect(), s = e.closest('.table-scroll');
          return s.scrollWidth > s.clientWidth && r.right <= s.getBoundingClientRect().right
            && e.contains(document.elementFromPoint(r.left + 5, r.top + 5)); }""")
    page.locator("#ac-list .ac-drop").click()
    window = page.get_by_role("dialog").inner_text()
    assert "stays assigned and in this list" in window and "computer" not in window and "sheet" not in window


@pytest.mark.parametrize("role, shown", [("buyer", 0), ("", 1)])
def test_the_question_about_hand_opened_windows_is_only_on_desktop(page_of, role, shown):
    page = page_of(role)
    page.route("**/warm/state*", lambda r: r.fulfill(json={"available": True, "accounts": {}}))
    page.reload()
    page.locator("#aov [data-aov-go]").first.click()
    expect(page.locator(".view-panel.active .warm-open-all").first).to_be_visible()
    assert bool(page.locator(".warm-auto-reopen").count()) == bool(shown)


@pytest.mark.parametrize("role, text", [("buyer", "stays assigned and moves to Available accounts"), ("", "on this computer")])
def test_remove_from_acl_says_what_happens_there(page_of, role, text):
    page = page_of(role)
    page.locator("#aov [data-aov-go]").first.click()
    button = page.locator(".view-panel.active .amap-x-acl").first
    button.click()
    for said in (button.get_attribute("title"), page.get_by_role("dialog").inner_text()):
        assert text in said and ("computer" in said) == (not role), said


def test_the_remove_buttons_of_a_country_are_on_the_screen(page_of):
    page = page_of("buyer")
    page.locator("#aov [data-aov-go]").first.click()
    cells = page.locator(".view-panel.active td.amap-actions")
    expect(cells.first).to_be_visible()
    for cell in cells.all():
        assert cell.evaluate("""e => { const r = e.getBoundingClientRect(), s = e.closest('.amap-table-scroll').getBoundingClientRect();
          return r.right <= s.right + 1 && r.right <= innerWidth; }""")
    leads = page.locator(".view-panel.active table.amap-grid thead th", has_text="Leads").first
    assert leads.evaluate("""e => { const text = document.createRange(); text.selectNodeContents(e);
      return text.getClientRects().length === 1 && e.scrollWidth <= e.clientWidth; }"""), "one word on one line"
    status = page.locator(".view-panel.active table.amap-grid thead th", has_text="Status").first
    assert status.evaluate("""e => { const text = document.createRange(); text.selectNodeContents(e);
      return text.getBoundingClientRect().right <= e.closest('tr').lastElementChild.getBoundingClientRect().left; }""")
