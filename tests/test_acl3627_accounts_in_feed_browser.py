"""ACL-3627: Company traffic lists the accounts of the selected buyers. Offline browser, invented data."""
from __future__ import annotations

import pytest
from playwright.sync_api import expect

from src.web import account_state
from src.web.app import templates
from tests import _acl3554_home_site as site
from tests.test_acl3554_home_browser import FONTS, choose, home, market, total_row  # noqa: F401
from tests.test_builder_duplicate_buttons import browser  # noqa: F401

# The viewer's accounts on the map: name, country, status of the ad account. Demo_AM01 stands in two countries.
MINE = [("Demo_AM01", "Peru", ""), ("Demo_AM02", "Colombia", ""), ("Demo_AM03", "Chile", ""), ("Demo_AM04", "Saudi Arabia", ""),
        ("Demo_AM01", "Chile", ""),
        ("Demo_AM05", "Peru", ""),            # never read, no spend: Unknown
        ("Demo_AM06", "Mexico", "blocked"),   # Issue
        ("Demo_AM07", "Mexico", "disabled"),  # Dead
        ("Demo_AM08", "Ecuador", "clear"),    # read, no spend: No spend
        ("Demo_AM09", "Peru", "")]            # not in the workbook: New
NEW = "Demo_AM09"
# Accounts without spend as the Hub knows them: buyer, country, code, market, account.
IDLE = [("Nora Vale", "Peru", "PE", "Latam", "Demo_NV90"), ("Mira Stone", "Argentina", "AR", "Latam", "Demo_MS90"),
        ("Owen Hart", "Kuwait", "KW", "GCC", "Demo_OH90")]
LATE = (4, "Peru", "Demo_LATE", 9, 0, 7, 0)      # late leads and net only, no spend
OWN_STATES = {"Demo_AM01": "Active", "Demo_AM02": "Active", "Demo_AM03": "Active", "Demo_AM04": "Active",
              "Demo_AM05": "Unknown", "Demo_AM06": "Issue", "Demo_AM07": "Dead", "Demo_AM08": "No spend", "Demo_AM09": "New"}


def traffic(launches=None, idle=IDLE, available=True, **kw) -> dict:
    data = site.answer(site.frame([*site.LAUNCHES, LATE] if launches is None else launches), **kw)
    items = [{"buyer": b.lower(), "country": c, "code": code, "market": m, "account": a, "mine": False} for b, c, code, m, a in idle]
    # an own account the person took off the map is still in the Hub's answer: it must not come back
    items.append({"buyer": "alex moor", "country": "Peru", "code": "PE", "market": "Latam", "account": "Demo_GONE", "mine": True})
    data["accounts_without_spend"] = {"available": available, "items": items}
    return data


@pytest.fixture
def feed(home, monkeypatch):  # noqa: F811
    real = site.amap

    def amap(mp, tmp_path, accounts):
        view = real(mp, tmp_path, accounts)
        for mc in view["countries"]:
            for row in mc.get("rows") or []:
                # the stand gives every account a little spend; these two have none, so the map can only say so
                if row["account"] in (NEW, "Demo_AM05"):
                    row["state"] = account_state.account_state({**row, "has_data": False, "in_workbook": row["account"] != NEW})
        return view
    monkeypatch.setattr(site, "amap", amap)

    def make(accounts=MINE, **kw):
        kw.setdefault("traffic", traffic())
        return home(accounts=accounts, **kw)
    return make


LISTED = """() => [...document.querySelectorAll('#ct-body .ct-table tbody tr')].reduce((out, tr) => {
  if (tr.classList.contains('ct-group')) {
    const d = tr.querySelector('.ct-ownd');
    out.push({country: tr.querySelector('[data-ct-country]').dataset.ctCountry, dots: d ? d.getAttribute('aria-label') : '',
      states: d ? [...d.children].map(x => x.dataset.state) : [], count: tr.querySelector('.ct-ownn').innerText.trim(), accounts: []});
  } else if (tr.classList.contains('ct-acct')) {
    out.at(-1).accounts.push({name: tr.querySelector('.ct-acct-name').textContent, mine: tr.classList.contains('ct-mine'),
      state: tr.cells[1].querySelector('.ct-state').textContent, owner: tr.cells[1].innerText.replace(/\\s+/g, ' ').trim(),
      spend: tr.cells[2].innerText.trim()});
  }
  return out; }, [])"""


def open_countries(page):
    page.evaluate("""() => { let b;
      while ((b = document.querySelector('#ct-body [data-ct-country][aria-expanded="false"]'))) b.click(); }""")


def listed(page):
    open_countries(page)
    return page.evaluate(LISTED)


def pairs(groups):
    return [(g["country"], a["name"]) for g in groups for a in g["accounts"]]


def expected_pairs():
    traffic_pairs = {(x[1], x[2]) for x in [*site.LAUNCHES, LATE]}
    return traffic_pairs | {(c, a) for a, c, _ in MINE} | {(c, a) for _, c, _, _, a in IDLE}


def test_every_account_is_listed_once_under_its_country_own_first(feed):
    page = feed()
    groups = listed(page)
    got = pairs(groups)
    assert len(got) == len(set(got)) and set(got) == expected_pairs()
    assert ("Peru", "Demo_GONE") not in got and "Argentina" in [g["country"] for g in groups]
    for group in groups:
        mine = [a["mine"] for a in group["accounts"]]
        assert mine == sorted(mine, reverse=True), group["country"]
        for part in (True, False):                                      # inside each: by spend, none last, then name
            rows = [a for a in group["accounts"] if a["mine"] is part]
            key = [(a["spend"] in ("", "$0"), -int(a["spend"].strip("$").replace(",", "") or 0), a["name"]) for a in rows]
            assert key == sorted(key), (group["country"], key)
    assert not page.errors, page.errors


def test_dots_and_counts_equal_the_listed_accounts_and_states_follow_the_map(feed):
    page = feed()
    for group in listed(page):
        mine = [a for a in group["accounts"] if a["mine"]]
        assert group["count"] == f"{len(mine)} my / {len(group['accounts'])}"
        want = [a["state"] for a in mine]
        assert sorted(group["states"]) == sorted(s.lower().replace(" ", "") for s in want)
        for state in set(want):
            assert f"{want.count(state)} {state}" in group["dots"]
        for account in mine:
            assert account["state"] == OWN_STATES[account["name"]], account
        for account in group["accounts"]:
            if not account["mine"]:
                assert account["state"] == ("No spend" if account["spend"] in ("", "$0") else "Active"), account
    assert not page.errors, page.errors


def test_an_account_with_late_money_only_is_listed_once_as_no_spend_and_stopped(feed):
    page = feed()
    open_countries(page)
    row = page.locator("#ct-body tr.ct-acct", has_text="Demo_LATE")
    expect(row).to_have_count(1)
    expect(row.locator("td.ct-owner .ct-state")).to_have_text("No spend")
    expect(row.locator(".ct-stopped")).to_have_text("stopped")
    expect(row.locator("button")).to_have_attribute("aria-expanded", "false")    # ACL-3629: late money is traffic, it opens
    idle = page.locator("#ct-body tr.ct-acct", has_text="Demo_NV90")        # no traffic at all: no numbers, not "stopped"
    expect(idle.locator(".ct-stopped")).to_have_count(0)
    assert idle.locator("td").all_inner_texts()[2:10] == [""] * 8


def test_unknown_stays_unknown_with_spend_and_nothing_is_guessed_as_issue_or_dead(feed, monkeypatch):
    monkeypatch.setattr(account_state, "account_state",
                        lambda row, today=None: {"key": "unknown", "label": "Unknown", "reason": "", "status_line": "", "status_tip": ""})
    page = feed()
    states = {(a["mine"], a["state"]) for g in listed(page) for a in g["accounts"]}
    assert {s for mine, s in states if mine} == {"Unknown"}
    assert {s for mine, s in states if not mine} == {"Active", "No spend"}
    assert not page.errors, page.errors


def test_own_traffic_the_map_does_not_have_is_listed_from_the_rows(feed):
    page = feed(traffic=traffic([(0, "Peru", "Demo_AM77", 1, 100, 5, 1), (0, "Peru", "Demo_AM78", 2, 0, 3, 0)]))
    peru = next(g for g in listed(page) if g["country"] == "Peru")
    got = {a["name"]: (a["mine"], a["state"]) for a in peru["accounts"]}
    assert got["Demo_AM77"] == (True, "Active") and got["Demo_AM78"] == (True, "No spend")


def test_traffic_of_a_name_that_fits_two_own_accounts_goes_to_neither(feed):
    mine = [("Demo_X1 SA", "Peru", "disabled"), ("Demo_X1 PE", "Peru", "blocked"), ("Demo_X2 CO", "Peru", "disabled")]
    page = feed(accounts=mine, traffic=traffic([
        (0, "Peru", "Demo_X1", 1, 100, 5, 1), (0, "Peru", "Demo_X1 PE", 2, 70, 3, 0),
        (0, "Peru", "Demo_X2", 3, 40, 3, 0), (0, "Chile", "Demo_X2", 4, 30, 3, 0)], idle=[]))
    got = {(g["country"], a["name"]): (a["state"], a["spend"]) for g in listed(page) for a in g["accounts"]}
    assert got == {
        ("Peru", "Demo_X1 SA"): ("Dead", ""), ("Peru", "Demo_X1 PE"): ("Issue", "$70"), ("Peru", "Demo_X1"): ("could be Demo_X1 PE or Demo_X1 SA", "$100"),
        # the only account of its number, also in a country where the map does not have it
        ("Peru", "Demo_X2 CO"): ("Dead", "$40"), ("Chile", "Demo_X2 CO"): ("Dead", "$30")}
    peru = next(g for g in listed(page) if g["country"] == "Peru")
    assert peru["count"] == "3 my / 3" and len(peru["states"]) == 3 and buttons(page)["All"] == 3, "not one more account"
    page.locator('[data-ct-own="active"]').click()
    expect(page.locator("#ct-body .ct-none")).to_be_visible()
    page.locator('[data-ct-own="all"]').click()
    expect(page.locator("#ct-body tr.ct-acct", has_text="could be Demo_X1 PE or Demo_X1 SA")).to_have_count(1)
    assert not page.errors, page.errors


def buttons(page):
    return {b.split(" ", 1)[0] if not b.startswith("No spend") else "No spend": int(b.rsplit(" ", 1)[1])
            for b in page.locator("#ct-body [data-ct-own]").all_inner_texts()}


def test_each_my_accounts_button_shows_exactly_what_it_counts(feed):
    page = feed()
    counts = buttons(page)
    assert counts == {"All": 9, "Active": 4, "Issue": 1, "Dead": 1, "No spend": 1, "New": 1, "Unknown": 1}
    everything = pairs(listed(page))
    for label, key in (("All", "all"), ("Active", "active"), ("Issue", "issue"), ("Dead", "dead"), ("No spend", "nospend"),
                       ("New", "new"), ("Unknown", "unknown")):
        button = page.locator(f'[data-ct-own="{key}"]')
        button.click()
        expect(button).to_have_attribute("aria-pressed", "true")
        expect(page.locator('[data-ct-advice=""]')).to_have_attribute("aria-pressed", "false")
        groups = page.evaluate(LISTED)                                       # the countries are opened already
        accounts = [a for g in groups for a in g["accounts"]]
        assert all(a["mine"] and (label == "All" or a["state"] == label) for a in accounts), label
        assert len({a["name"] for a in accounts}) == counts[label], label
        if label == "All":
            assert sorted(c for c, a in pairs(groups) if a == "Demo_AM01") == ["Chile", "Peru"], "counted once, shown in both"
        button.click()
        expect(button).to_have_attribute("aria-pressed", "false")
        assert pairs(listed(page)) == everything
    assert not page.errors, page.errors


def test_new_and_unknown_are_hidden_at_zero_and_advice_and_state_exclude_each_other(feed):
    page = feed(accounts=[("Demo_AM06", "Mexico", "blocked")], traffic=traffic([*site.LAUNCHES]))
    assert set(buttons(page)) == {"All", "Active", "Issue", "Dead", "No spend"}
    assert buttons(page)["Dead"] == 0
    active, stop = page.locator('[data-ct-own="active"]'), page.locator('[data-ct-advice="stop"]')
    active.click()
    stop.click()
    expect(active).to_have_attribute("aria-pressed", "false")
    expect(stop).to_have_attribute("aria-pressed", "true")
    assert "Demo_AM06" not in page.locator("#ct-body table").inner_text(), "no campaign with the advice: hidden"
    active.click()
    expect(stop).to_have_attribute("aria-pressed", "false")
    expect(active).to_have_attribute("aria-pressed", "true")
    page.locator('[data-ct-own="dead"]').click()
    expect(page.locator("#ct-body .ct-none")).to_have_text("No accounts for this choice.")


def money_of(cell):
    return int(cell.replace("$", "").replace(",", ""))


def shown_sums(page):
    rows = page.locator("#ct-body .ct-table tbody tr.ct-group").evaluate_all(
        "rows => rows.map(r => [2, 3, 4, 8].map(i => r.cells[i].innerText.trim()))")
    return [sum(money_of(r[i]) for r in rows if r[i]) for i in range(4)]


def test_the_totals_end_the_table_and_equal_what_is_shown(feed):
    page = feed()
    assert page.locator("#ct-body .ct-table > :last-child").evaluate("e => e.tagName + ' ' + e.rows[0].className") == "TFOOT ct-total"

    def check():
        total = total_row(page)
        assert [money_of(total[i]) for i in (2, 3, 4, 8)] == shown_sums(page), total
    check()
    for act in (lambda: market(page, "GCC"), lambda: market(page, "All"), lambda: choose(page, "t", ["A"]),
                lambda: choose(page, "b", ["alex moor"]), lambda: page.locator('[data-ct-own="active"]').click(),
                lambda: page.locator('[data-ct-advice="stop"]').click()):
        act()
        check()
    assert not page.errors, page.errors


def test_filters_and_cards_apply_to_accounts_without_spend(feed):
    page = feed()
    idle = lambda: {a for _, a in pairs(listed(page)) if a.endswith("90")}  # noqa: E731
    assert idle() == {"Demo_NV90", "Demo_MS90", "Demo_OH90"}
    market(page, "GCC")
    assert idle() == {"Demo_OH90"} and {g["country"] for g in listed(page)} <= {"Kuwait", "Saudi Arabia", "United Arab Emirates"}
    market(page, "Latam")
    assert idle() == {"Demo_NV90", "Demo_MS90"}
    market(page, "All")
    choose(page, "t", ["B"])
    assert idle() == set() and not any(a["mine"] for g in listed(page) for a in g["accounts"])
    choose(page, "t", [])
    choose(page, "b", ["mira stone"])
    assert idle() == {"Demo_MS90"} and "Argentina" in [g["country"] for g in listed(page)]
    page.locator('.ct-tile[data-ct-who="mira stone"]').click()
    page.locator('.ct-tile[data-ct-who="owen hart"]').click()
    assert idle() == {"Demo_OH90"}
    assert not page.errors, page.errors


CHIPS = """() => [...document.querySelectorAll('#ct-body .ct-cline')].flatMap(l =>
  [...l.querySelectorAll('.ct-chip')].map(c => [l.dataset.country, c.querySelector('b').textContent]))"""


def test_compact_shows_the_accounts_of_the_list_and_a_chip_opens_it_there(feed):
    page = feed()
    page.locator('[data-ct-view="compact"]').click()          # Kuwait was never opened: the chip opens it
    page.locator("#ct-body .ct-chip", has_text="Demo_NV22").click()
    expect(page.locator("#ct-body tr.ct-acct", has_text="Demo_NV22")).to_be_visible()
    in_list = pairs(listed(page))
    page.locator('[data-ct-view="compact"]').click()
    assert sorted(map(tuple, page.evaluate(CHIPS))) == sorted(in_list)
    own = page.locator("#ct-body .ct-chip.ct-mine", has_text="Demo_AM06")
    assert own.inner_text() == "Demo_AM06 Issue"
    spent = page.locator('#ct-body .ct-cline[data-country="Kuwait"] .ct-chip', has_text="Demo_NV22")
    assert " ".join(spent.inner_text().split()).startswith("Nora · Demo_NV22 $690 · 5 FTD")
    for state in ("active", "issue"):
        page.locator(f'[data-ct-own="{state}"]').click()
        assert all(a.startswith("Demo_AM") for _, a in page.evaluate(CHIPS))
        page.locator(f'[data-ct-own="{state}"]').click()
    for country, account in (("Kuwait", "Demo_NV22"), ("Argentina", "Demo_MS90")):
        page.locator('[data-ct-view="compact"]').click()
        chip = page.locator(f'#ct-body .ct-cline[data-country="{country}"] .ct-chip', has_text=account)
        chip.press("Enter")
        expect(page.locator(f'#ct-body [data-ct-country="{country}"]')).to_have_attribute("aria-expanded", "true")
        expect(page.locator('[data-ct-view="list"]')).to_have_attribute("aria-pressed", "true")
        row = page.locator("#ct-body tr.ct-acct", has_text=account)
        expect(row.locator(f'[data-f^="account:"]')).to_be_focused()
        expect(row).to_be_in_viewport()
        if account == "Demo_NV22":
            expect(row.locator("button")).to_have_attribute("aria-expanded", "true")
    assert not page.errors, page.errors


def many(n=400):
    return [("Owen Hart", "Peru", "PE", "Latam", f"Demo_Idle_{i:03}") for i in range(n)]


def test_hundreds_of_accounts_stay_quick_and_a_chip_reaches_one_far_down(feed):
    page = feed(traffic=traffic(idle=many()))
    took = page.evaluate("""() => { const t = performance.now();
      document.querySelector('[data-ct-view="compact"]').click(); document.querySelector('[data-ct-view="list"]').click();
      return performance.now() - t; }""")
    assert took < 2500, took
    rows = page.locator("#ct-body tr.ct-acct")
    assert rows.count() < 80
    page.locator('[data-ct-view="compact"]').click()
    page.locator("#ct-body .ct-chip", has_text="Demo_Idle_399").click()
    expect(page.locator("#ct-body tr.ct-acct", has_text="Demo_Idle_399").locator(".ct-still")).to_be_focused()
    assert not page.errors, page.errors


def test_what_could_not_be_loaded_is_said(feed):
    page = feed(traffic=traffic(available=False, idle=[]))
    expect(page.locator("#ct-body .ct-note")).to_have_text(["Other buyers’ accounts without spend could not be loaded."])
    page.evaluate("""() => { const n = document.getElementById('ct-own-accounts');
      n.textContent = JSON.stringify({available: false, items: []}); window.aclCompanyTraffic.reload(); }""")
    expect(page.locator("#ct-body .ct-note", has_text="Your accounts could not be loaded.")).to_be_visible()
    expect(page.locator("#ct-body [data-ct-own]")).to_have_count(0)


def test_a_server_without_the_list_is_said_too(feed):
    data = traffic()
    del data["accounts_without_spend"]
    page = feed(traffic=data)
    expect(page.locator("#ct-body .ct-note")).to_have_text(["Other buyers’ accounts without spend could not be loaded."])


def test_without_statistics_accounts_are_listed_without_numbers(feed):
    page = feed(traffic=traffic(stats=False))
    expect(page.locator("#ct-body .ct-note", has_text="Statistics are not loaded yet")).to_be_visible()
    groups = listed(page)
    assert ("Mexico", "Demo_AM06") in pairs(groups)
    assert all(a["spend"] == "" for g in groups for a in g["accounts"])
    assert {a["state"] for g in groups for a in g["accounts"] if not a["mine"]} == {"Unknown"}
    expect(page.locator("#ct-body tr.ct-total")).to_have_count(0)
    assert not page.errors, page.errors


def fragment(page, edit: str) -> str:
    """The account map of the page with its island changed by `edit` (JS over `d`)."""
    return page.evaluate("""([html, edit]) => {
      const doc = new DOMParser().parseFromString(html, 'text/html'), n = doc.getElementById('ct-own-accounts');
      const d = JSON.parse(n.textContent); new Function('d', edit)(d); n.textContent = JSON.stringify(d);
      return doc.getElementById('amap-slot').innerHTML; }""", [page.served.html, edit])


@pytest.mark.parametrize("how", [
    "window.aclRefreshHomeMap()", "window.aclSwapAccountMap(html)", "window.aclWarmHome.repaint('Demo_AM06')",
    "window.aclWarmHome.afterTakeOut('Mexico')", "amapRefreshCountryLines({from: '', to: '', span: ''})"])
def test_the_feed_follows_every_redraw_of_the_account_map(feed, how):
    page = feed()
    html = fragment(page, "d.items = d.items.filter(a => a.account !== 'Demo_AM07');"
                          "d.items.find(a => a.account === 'Demo_AM06').state = 'dead';")
    page.route("**/account-map*", lambda r: r.fulfill(content_type="text/html", body=html))
    assert buttons(page)["All"] == 9
    page.evaluate(f"async html => {{ await {how}; }}", html)
    expect(page.locator('[data-ct-own="all"]')).to_have_text("All 8")
    expect(page.locator('[data-ct-own="dead"]')).to_have_text("Dead 1")
    expect(page.locator('[data-ct-own="issue"]')).to_have_text("Issue 0")
    assert not page.errors, page.errors


def test_the_island_is_in_every_variant_of_the_map_and_names_are_text(feed):
    bad = "</script><script>window.__pwned=1</script>"
    view = {"countries": [{"country": "Peru", "key": "PE", "rows": [{"account": bad, "state": {"key": "active"}}]}]}
    render = templates.env.from_string(
        '<script type="application/json">{{ amap | ct_own_accounts | tojson }}</script>').render(amap=view)
    assert render.count("</script>") == 1
    gone = templates.env.filters["ct_own_accounts"]({"accounts_unavailable": True})
    assert (gone["available"], gone["items"], gone["lead"]) == (False, [], False)
    page = feed(traffic=traffic([(1, "Peru", site.EVIL, 1, 100, 5, 1)], idle=[("Nora Vale", "Peru", "PE", "Latam", site.EVIL + "2")]))
    listed(page)
    page.locator('[data-ct-view="compact"]').click()
    assert page.evaluate("window.__pwned") is None and page.locator("#ct-root img[onerror]").count() == 0
    assert not page.errors, page.errors


# Anything that sticks out of its cell, line or card.
OUT = """() => [...document.querySelectorAll('#ct-body :is(.ct-own, .ct-act, .ct-ownd, .ct-ownn, .ct-state, .ct-chip, .ct-cwho, .ct-still, .ct-up, .ct-down, .ct-warn)')]
  .filter(e => { const box = e.closest('td, .ct-cline, .ct-acts'); if (!box || !e.offsetParent || !box.offsetParent) return false;
    const a = e.getBoundingClientRect(), b = box.getBoundingClientRect(); return a.width && (a.left < b.left - 1 || a.right > b.right + 1); })
  .map(e => e.className + ' ' + e.textContent)"""


@pytest.mark.parametrize("font", FONTS)
@pytest.mark.parametrize("width,theme", [(1600, "light"), (1440, "light"), (1366, "dark"), (390, "light")])
def test_the_screen_fits_with_accounts(feed, width, theme, font):
    page = feed(width=width, font=font)
    page.evaluate("theme => document.documentElement.setAttribute('data-theme', theme)", theme)
    open_countries(page)
    for view in ("list", "board", "compact"):
        page.locator(f'[data-ct-view="{view}"]').click()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (view, "sideways page scroll")
        assert page.evaluate(OUT) == [], view
        if view == "list" and width != 390:
            assert page.locator("#ct-body .ct-scroll").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    page.locator('[data-ct-view="list"]').click()
    if width == 390:
        expect(page.locator("#ct-body tr.ct-group .ct-ownn").first).to_be_visible()
        expect(page.locator("#ct-body tr.ct-total")).to_be_visible()
    assert not page.errors, page.errors


CHECKS = [(0, "Mexico", "Demo_AM06", 1, 130, 4, 0), (1, "Chile", "Demo_NV23", 1, 1900000, 3, 1)]     # CPL above the limit


@pytest.mark.parametrize("font", FONTS)
def test_a_press_on_check_cpl_says_why_on_a_phone(feed, font):
    page = feed(width=390, font=font, traffic=traffic([*site.LAUNCHES, *CHECKS]))
    page.locator('[data-ct-advice="check"]').click()
    chip = page.locator('#ct-body tr.ct-row button.ct-chk').first
    why = page.locator("#ct-body .ct-why")
    expect(chip).to_be_visible()
    expect(chip).to_have_attribute("aria-expanded", "false")
    title = chip.get_attribute("title")
    assert title.startswith("CPL $") and title.endswith(" limit")
    expect(why).to_have_count(0)
    for key in ("Enter", "Space"):
        chip.press(key)
        expect(chip).to_have_attribute("aria-expanded", "true")
        expect(why).to_have_text(title)
        expect(chip).to_be_focused()
        assert why.bounding_box()["y"] > chip.bounding_box()["y"]
        assert chip.evaluate("e => getComputedStyle(e).outlineStyle") != "none", "the focus is seen"
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert why.evaluate("e => e.getBoundingClientRect().right <= innerWidth")
        chip.press(key)
        expect(chip).to_have_attribute("aria-expanded", "false")
        expect(why).to_have_count(0)
    chip.click()
    for redraw in ("window.aclCompanyTraffic.reload()", "document.querySelector('[data-ct-view=\\'board\\']').click();"
                   "document.querySelector('[data-ct-view=\\'list\\']').click()"):
        chip.focus()
        page.evaluate(redraw)
        page.wait_for_timeout(300)
        expect(chip).to_have_attribute("aria-expanded", "true")
        expect(why).to_have_text(title)
    assert not page.errors, page.errors


def test_an_open_reason_and_its_focus_survive_the_portioned_drawing(feed):
    launches = [(1, "Chile", f"Demo_{i // 20}", i, 150, 2, 0) for i in range(400)]     # CPL $75, limit $30
    page = feed(traffic=traffic(launches, idle=[]))
    page.locator('[data-ct-advice="check"]').click()
    rows = page.locator("#ct-body tr.ct-row")
    expect(rows).to_have_count(400, timeout=30000)
    chip = page.locator("#ct-body button.ct-chk").nth(350)                              # far below the first portion
    chip.press("Enter")
    key = chip.get_attribute("data-f")
    page.evaluate("window.aclCompanyTraffic.reload()")
    expect(rows).to_have_count(400, timeout=30000)
    same = page.locator(f"#ct-body button.ct-chk[data-f='{key}']")
    expect(same).to_be_focused()
    expect(same).to_have_attribute("aria-expanded", "true")
    expect(page.locator("#ct-body .ct-why")).to_have_count(1)
    assert not page.errors, page.errors


NUMBERS = """() => [...document.querySelectorAll('#ct-body .ct-table :is(tbody, tfoot) td:is(:nth-child(6), :nth-child(7))')].flatMap(td => {
  if (!td.innerText.trim()) return [];
  const r = document.createRange(); r.selectNodeContents(td);
  const lines = new Set([...r.getClientRects()].map(x => Math.round(x.top))).size, a = r.getBoundingClientRect(), b = td.getBoundingClientRect();
  return lines > 1 || a.left < b.left || a.right > b.right ? [td.innerText + ' ' + lines + ' ' + a.width + '/' + b.width] : []; })"""


@pytest.mark.parametrize("font", FONTS)
@pytest.mark.parametrize("width", [1600, 1440, 1366])
def test_a_large_cpl_or_cpa_stays_one_number(feed, width, font):
    page = feed(width=width, font=font, traffic=traffic([*site.LAUNCHES, *CHECKS]))
    open_countries(page)
    assert "$633,334" in page.locator("#ct-body table").inner_text()
    assert page.evaluate(NUMBERS) == []
