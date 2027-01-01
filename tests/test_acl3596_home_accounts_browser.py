"""ACL-3596: Company traffic groups the campaigns of a country by account. Offline browser, invented data."""
from __future__ import annotations

import pytest
from playwright.sync_api import expect

from src.web import company_teams
from tests import _acl3554_home_site as site
from tests.test_acl3554_home_browser import TILES, choose, home, total_row  # noqa: F401
from tests.test_acl3555_home_actions_browser import Actions
from tests.test_builder_duplicate_buttons import browser  # noqa: F401
from tests.test_web_home import EMAIL

LONG = "Demo_Account_With_A_Very_Long_Name_That_Never_Fits_In_The_First_Column_Of_The_Table_0001"
# buyer, country, account, number, spend, leads, FTDs. Buyer 0 is the viewer. Goal in Peru and Mexico: 90 and 110.
LAUNCHES = [
    (0, "Peru", "Demo_Own_Small", 1, 40, 4, 1), (0, "Peru", "Demo_Own_Small", 2, 30, 3, 1),
    (1, "Peru", "Demo_Big", 3, 900, 90, 12), (1, "Peru", "Demo_Big", 4, 700, 60, 2), (1, "Peru", "Demo_Big", 5, 100, 9, 1),
    (2, "Peru", "Demo_Shared", 6, 500, 40, 6), (3, "Peru", "Demo_Shared", 7, 300, 20, 1), (3, "Peru", "Demo_Shared", 8, 20, 2, 0),
    (4, "Peru", LONG, 9, 200, 20, 3), (0, "Peru", "Demo_Own_Big", 10, 400, 30, 5),
    (1, "Chile", "Demo_Chile", 1, 50, 5, 1), (1, "Chile", "Demo_Chile_Keep", 2, 220, 10, 2),
]
# What the table must say, account by account, in this order.
PERU = [  # account, buyer column, spend, FTDs, CPL, CPA, campaigns
    ("Demo_Own_Big", "Me", "$400", "5", "$14", "$80", [10]),
    ("Demo_Own_Small", "Me", "$70", "2", "$10", "$35", [1, 2]),
    ("Demo_Big", "Nora Vale", "$1,700", "15", "$11", "$114", [3, 4, 5]),
    ("Demo_Shared", "Mira Stone", "$500", "6", "$13", "$84", [6]),
    ("Demo_Shared", "Ben Ortega", "$320", "1", "$15", "$320", [7, 8]),
    (LONG, "Ivy Lund", "$200", "3", "$10", "$67", [9]),
]

GROUPS = """() => {
  const out = [];
  for (const tr of document.querySelectorAll('#ct-body table tbody tr')) {
    const text = i => tr.cells[i].innerText.trim();
    if (tr.classList.contains('ct-group')) out.push({country: tr.querySelector('[data-ct-country]').dataset.ctCountry,
      sums: [text(2), text(4), text(5), text(6)], more: [text(3), text(7), text(8), text(9)], accounts: []});
    else if (tr.classList.contains('ct-acct')) {
      const b = tr.querySelector('[data-ct-account]');
      const buyer = text(1).replace(tr.querySelector('.ct-state').innerText, '').trim();   // ACL-3627: the state follows
      out.at(-1).accounts.push({name: tr.querySelector('.ct-acct-name').textContent, buyer,
        sums: [text(2), text(4), text(5), text(6)], more: [text(3), text(7), text(8), text(9)], open: b.getAttribute('aria-expanded'), campaigns: []});
    } else if (tr.classList.contains('ct-row')) {
      const box = tr.querySelector('.ct-actions');
      out.at(-1).accounts.at(-1).campaigns.push({account: box.dataset.account, adset: box.dataset.adset, buyer: text(1),
        spend: Number(text(2).replace(/[$,]/g, '')), ftds: Number(text(4))});
    }
  }
  return out;
}"""


def traffic(launches=LAUNCHES, names=None) -> dict:
    df = site.frame(launches)
    for index, name in (names or {}).items():
        df.loc[df.index[index], "Account Alias"] = name
    return site.answer(df)


def toggles(page, country="Peru"):
    return page.locator(f'#ct-body tr.ct-acct [data-ct-account*=\'["{country}",\']')


def peru(page):
    return next(c for c in page.evaluate(GROUPS) if c["country"] == "Peru")


def test_campaigns_stand_under_their_account_and_buyer_and_the_sums_add_up(home):
    page = home(accounts=[], traffic=traffic())
    site.open_accounts(page)
    country = peru(page)
    got = [(a["name"], a["buyer"], *a["sums"], sorted(int(c["adset"].rsplit("_", 1)[1]) for c in a["campaigns"]))
           for a in country["accounts"]]
    assert got == PERU
    for account in country["accounts"]:
        assert {c["account"] for c in account["campaigns"]} == {account["name"]}
        assert {c["buyer"] for c in account["campaigns"]} == {account["buyer"]}
        assert f"${sum(c['spend'] for c in account['campaigns']):,}" == account["sums"][0]
        assert sum(c["ftds"] for c in account["campaigns"]) == int(account["sums"][1])
    spend = sum(int(a["sums"][0].strip("$").replace(",", "")) for a in country["accounts"])
    assert country["sums"][:2] == [f"${spend:,}", str(sum(int(a["sums"][1]) for a in country["accounts"]))]
    net = sum(200 * x[6] - 100 for x in LAUNCHES if x[1] == "Peru")
    leads, ftds = (sum(x[i] for x in LAUNCHES if x[1] == "Peru") for i in (5, 6))
    assert country["more"] == [f"{leads:,}", f"{ftds / leads * 100:.1f}%", site.money(net), site.money(net / ftds)]
    assert country["accounts"][0]["more"] == ["30", "16.7%", "$900", "$180"]       # leads, CR, net deposit, player value
    assert page.locator("#ct-body tr.ct-row .ct-acc").count() == 0                 # the account is not repeated
    assert not page.errors, page.errors


def test_mixed_currencies_in_an_account_follow_the_rule_of_the_totals(home):
    data = traffic()
    next(r for r in data["rows"] if r["adset"] == "PE_Demo_Offer_4")["currency"] = "EUR"
    page = home(accounts=[], traffic=data)
    page.locator('#ct-body [data-ct-country="Peru"]').click()       # no sum of spend: it is no longer the first country
    big = next(a for a in peru(page)["accounts"] if a["name"] == "Demo_Big")
    assert big["sums"] == ["—", "15", "—", "—"]
    assert big["more"][2:] == ["—", "—"], "net deposits of different currencies are not added up"


def test_own_accounts_come_first_and_the_rest_by_spend(home):
    page = home(accounts=[], traffic=traffic())
    accounts = peru(page)["accounts"]
    assert [a["buyer"] == "Me" for a in accounts] == [True, True, False, False, False, False]
    spends = [int(a["sums"][0].strip("$").replace(",", "")) for a in accounts]
    assert spends[:2] == sorted(spends[:2], reverse=True) and spends[2:] == sorted(spends[2:], reverse=True)
    assert page.locator("#ct-body tr.ct-acct .ct-me:visible").count() == 2
    site.open_accounts(page)
    big = next(a for a in peru(page)["accounts"] if a["name"] == "Demo_Big")
    assert [c["spend"] for c in big["campaigns"]] == [900, 700, 100], "campaigns keep today's order"


def test_accounts_open_and_close_by_click_and_keyboard_and_say_their_state(home):
    page = home(accounts=[], traffic=traffic())
    rows = page.locator("#ct-body tr.ct-row")
    button = page.get_by_role("button", name="Demo_Big", exact=True)
    expect(button).to_have_attribute("aria-expanded", "false")                     # closed by default
    expect(page.locator('#ct-body [data-ct-account][aria-expanded="false"]')).to_have_count(6)
    expect(rows).to_have_count(0)
    button.click()
    expect(button).to_have_attribute("aria-expanded", "true")
    expect(rows).to_have_count(3)
    button.press("Enter")
    expect(button).to_have_attribute("aria-expanded", "false")
    expect(button).to_be_focused()
    expect(rows).to_have_count(0)
    button.press("Space")
    expect(button).to_have_attribute("aria-expanded", "true")
    expect(button).to_be_focused()
    for away, back in (('[data-ct-advice="stop"]', '[data-ct-advice=""]'), ('[data-ct-market="GCC"]', '[data-ct-market="All"]'),
                       ('[data-ct-view="board"]', '[data-ct-view="list"]')):
        page.locator(away).click()
        page.locator(back).click()
        expect(button).to_have_attribute("aria-expanded", "true")
        expect(rows).to_have_count(3)
    assert not page.errors, page.errors


@pytest.mark.parametrize("advice", ["raise", "stop", "check"])
def test_a_result_button_shows_only_matching_accounts_opened(home, advice):
    data = traffic([*LAUNCHES, (1, "Chile", "Demo_Chile_Check", 3, 150, 2, 0)])     # CPL above the limit of Chile
    page = home(accounts=[], traffic=data)
    page.locator(f'[data-ct-advice="{advice}"]').click()
    want: dict = {}
    for r in data["rows"]:
        if r["advice"] == advice:
            want.setdefault((r["country"], r["account"], r["buyer"]), []).append(r["adset"])
    assert want, "the invented data has this result"
    expect(page.locator("#ct-body tr.ct-acct")).to_have_count(len(want))
    expect(page.locator("#ct-body tr.ct-row")).to_have_count(sum(map(len, want.values())))
    got = {}
    for country in page.evaluate(GROUPS):
        for a in country["accounts"]:
            assert a["open"] == "true"
            buyer = "alex moor" if a["buyer"] == "Me" else a["buyer"].lower()
            got[(country["country"], a["name"], buyer)] = sorted(c["adset"] for c in a["campaigns"])
    assert got == {k: sorted(v) for k, v in want.items()}
    page.locator('[data-ct-advice=""]').click()
    expect(page.locator('#ct-body [data-ct-account][aria-expanded="true"]')).to_have_count(0)


def test_25_accounts_and_25_campaigns_then_show_more_and_totals_count_everything(home):
    many = [(1, "Peru", "Demo_Long", n + 1, 2000 - n, 20, 3) for n in range(40)]
    many += [(1, "Peru", f"Demo_{n:02}", 1, 500 - n, 10, 2) for n in range(29)]
    page = home(accounts=[], traffic=traffic(many))
    accounts, rows = page.locator("#ct-body tr.ct-acct"), page.locator("#ct-body tr.ct-row")
    expect(accounts).to_have_count(25)
    before = total_row(page)
    assert before[1] == "69 campaigns"
    country = page.locator("#ct-body tr.ct-group td").all_inner_texts()
    page.get_by_role("button", name="Demo_Long", exact=True).click()
    expect(rows).to_have_count(25)
    page.get_by_role("button", name="Show 15 more", exact=True).press("Enter")
    expect(rows).to_have_count(40)
    assert page.evaluate("[...document.querySelectorAll('#ct-body tr.ct-row')].indexOf(document.activeElement.closest('tr'))") == 25, \
        "from the keyboard the focus goes on to the first new campaign"
    page.get_by_role("button", name="Show 5 more", exact=True).press("Enter")
    expect(accounts).to_have_count(30)
    assert page.evaluate("[...document.querySelectorAll('#ct-body tr.ct-acct')].indexOf(document.activeElement.closest('tr'))") == 25, \
        "and to the first new account"
    expect(page.locator("#ct-body .ct-more")).to_have_count(0)
    assert total_row(page) == before and page.locator("#ct-body tr.ct-group td").all_inner_texts() == country
    assert not page.errors, page.errors


def test_a_person_can_close_an_account_under_a_chosen_result_without_touching_all_campaigns(home):
    page = home(accounts=[], traffic=traffic())
    big_one = page.get_by_role("button", name="Demo_Big", exact=True)
    own = page.get_by_role("button", name="Demo_Own_Big", exact=True)
    rows = page.locator("#ct-body tr.ct-row")
    own.click()                                                  # opened under All campaigns
    page.locator('[data-ct-advice="stop"]').click()
    expect(big_one).to_have_attribute("aria-expanded", "true")
    before = rows.count()
    big_one.click()
    expect(big_one).to_have_attribute("aria-expanded", "false")
    expect(rows).to_have_count(before - 1)
    big_one.press("Enter")
    expect(big_one).to_have_attribute("aria-expanded", "true")
    expect(big_one).to_be_focused()
    big_one.press("Enter")
    page.locator('[data-ct-market="Latam"]').click()             # another filter leaves it as the person left it
    expect(big_one).to_have_attribute("aria-expanded", "false")
    page.locator('[data-ct-advice="stop"]').click()              # a second click shows all campaigns
    page.locator('[data-ct-advice="stop"]').click()              # a result chosen again starts opened
    expect(big_one).to_have_attribute("aria-expanded", "true")
    big_one.click()
    page.locator('[data-ct-advice=""]').click()
    expect(big_one).to_have_attribute("aria-expanded", "false")
    expect(own).to_have_attribute("aria-expanded", "true")
    expect(page.locator('#ct-body [data-ct-account][aria-expanded="true"]')).to_have_count(1)
    assert not page.errors, page.errors


def thousands():
    launches = [(i % 200 % 13, list(site.GOALS)[i % 200 % 8], f"Demo_{i % 200}", i, 100 + i % 700, 20, i % 8) for i in range(4000)]
    data = traffic(launches)

    def drawn(advice):
        per_account: dict = {}
        for r in data["rows"]:
            if r["advice"] == advice:
                key = (r["country"], r["buyer"], r["account"])
                per_account[key] = per_account.get(key, 0) + 1
        return sum(min(n, 25) for n in per_account.values())      # 200 accounts, at most 25 a country

    return data, drawn


# Every built row acts on the row of the answer that it shows.
WRONG = """rows => [...document.querySelectorAll('#ct-body tr.ct-row')].filter(tr => {
  const box = tr.querySelector('.ct-actions'), r = rows[Number(box.dataset.i)];
  return !box.children.length || r.adset !== box.dataset.adset || tr.querySelector('b').textContent !== r.adset;
}).length"""
NOW = """() => { document.querySelector('[data-ct-advice="stop"]').click();
  return document.querySelectorAll('#ct-body tr.ct-row').length; }"""


def test_thousands_of_campaigns_come_first_screen_first_then_all_without_scrolling(home):
    data, drawn = thousands()
    page = home(accounts=[], traffic=data)
    want, rows = drawn("stop"), page.locator("#ct-body tr.ct-row")
    at_once = page.evaluate(NOW)
    assert 0 < at_once < 100 < want, "the click draws the first screen only"
    expect(rows).to_have_count(want, timeout=30000)
    assert page.evaluate("window.scrollY") == 0 and page.evaluate(WRONG, data["rows"]) == 0
    assert not page.errors, page.errors


def test_printing_finishes_the_table_at_once(home):
    data, drawn = thousands()
    page = home(accounts=[], traffic=data)
    got = page.evaluate("""() => { document.querySelector('[data-ct-advice="stop"]').click();
        window.dispatchEvent(new Event('beforeprint'));
        return document.querySelectorAll('#ct-body tr.ct-row').length; }""")
    assert got == drawn("stop")


def test_a_new_choice_or_a_refresh_while_building_keeps_the_rows_right(home):
    data, drawn = thousands()
    page = home(accounts=[], traffic=data)
    rows = page.locator("#ct-body tr.ct-row")
    page.evaluate("""() => { document.querySelector('[data-ct-advice="stop"]').click();
        document.querySelector('[data-ct-advice="raise"]').click(); }""")
    expect(rows).to_have_count(drawn("raise"), timeout=30000)
    page.wait_for_timeout(500)
    assert set(page.locator("#ct-body tr.ct-row .ct-actions").evaluate_all("els => els.map(e => e.dataset.advice)")) == {"raise"}
    page.evaluate(NOW)
    page.evaluate("window.aclCompanyTraffic.reload()")             # fresh data while the rows are being built
    expect(rows).to_have_count(drawn("stop"), timeout=30000)
    page.wait_for_timeout(500)
    expect(rows).to_have_count(drawn("stop"))
    assert page.evaluate(WRONG, data["rows"]) == 0
    first = page.evaluate("""() => { document.querySelector('[data-ct-advice=""]').click();
        document.querySelector('[data-ct-advice="stop"]').click();
        const b = document.querySelector('#ct-body [data-ct-account]'); b.click(); return b.dataset.ctAccount; }""")
    page.wait_for_timeout(2000)
    expect(page.locator(f"#ct-body [data-ct-account='{first}']")).to_have_attribute("aria-expanded", "false")
    assert rows.count() < drawn("stop") and page.evaluate(WRONG, data["rows"]) == 0
    page.evaluate("""() => { document.querySelector('[data-ct-advice="raise"]').click();
        document.querySelector('[data-ct-advice=""]').click(); }""")
    page.wait_for_timeout(1000)
    expect(rows).to_have_count(0)                                  # nothing of the old choice arrives later
    assert not page.errors, page.errors


def test_a_redraw_leaves_a_scrolled_page_and_its_focus_where_they_were(home):
    data, drawn = thousands()
    page = home(accounts=[], traffic=data)
    rows = page.locator("#ct-body tr.ct-row")
    page.locator('[data-ct-advice="stop"]').click()
    expect(rows).to_have_count(drawn("stop"), timeout=30000)
    last = page.locator("#ct-body [data-ct-account]").last
    last.focus()
    y = page.evaluate("window.scrollY")
    page.evaluate("window.aclCompanyTraffic.reload()")
    expect(rows).to_have_count(drawn("stop"), timeout=30000)
    expect(last).to_be_focused()
    assert page.evaluate("window.scrollY") == y
    assert not page.errors, page.errors


@pytest.mark.parametrize("width", [390, 1366, 1920])
def test_account_names_stand_further_in_than_the_country_name(home, width):
    page = home(accounts=[], width=width, traffic=traffic())
    site.open_accounts(page)
    country, account, campaign = page.evaluate("""() => {
      const left = n => { const r = document.createRange(); r.selectNodeContents(n); return r.getBoundingClientRect().left; };
      const c = document.querySelector('#ct-body [data-ct-country="Peru"]');
      return [left(c.lastChild), left(document.querySelector('#ct-body .ct-acct-name')),
              left(document.querySelector('#ct-body tr.ct-row b'))]; }""")
    assert country + 6 <= account and account + 2 <= campaign, (country, account, campaign)


@pytest.fixture
def acting(browser, monkeypatch, tmp_path):  # noqa: F811
    contexts = []
    launches = [(0, "Peru", "Demo_AM01", 1, 410, 58, 7), (0, "Peru", "Demo_AM05", 2, 300, 26, 2),
                (0, "Peru", "Demo_AM05", 3, 90, 9, 1), (1, "Peru", "Demo_NV21", 4, 360, 12, 0),
                (1, "Peru", "Demo_NV22", 5, 90, 9, 1)]

    def make():
        view = site.amap(monkeypatch, tmp_path)
        served = Actions(site.render(monkeypatch, tmp_path, view, "", EMAIL), traffic(launches))
        context = browser.new_context(viewport={"width": 1440, "height": 900})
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


@pytest.mark.parametrize("button", ["Raise budget", "Stop", "Duplicate"])
@pytest.mark.parametrize("account, number", [("Demo_AM05", 3), ("Demo_NV22", 5)])
def test_row_buttons_act_on_the_campaign_of_their_row_inside_a_group(acting, button, account, number):
    page = acting()
    site.open_accounts(page)
    row = page.locator(f'#ct-body tr.ct-row:has(.ct-actions[data-account="{account}"][data-adset="PE_Demo_Offer_{number}"])')
    if account == "Demo_NV22" and button != "Duplicate":
        expect(row.get_by_role("button", name=button)).to_have_count(0)            # another buyer's: Duplicate only
        return
    group = next(a for a in peru(page)["accounts"] if a["name"] == account)        # the row is inside its account
    assert f"PE_Demo_Offer_{number}" in [c["adset"] for c in group["campaigns"]]
    row.get_by_role("button", name=button).click()
    if button == "Duplicate":
        with page.expect_response(lambda r: "/api/company-traffic/duplicate" in r.url, timeout=5000):
            page.locator("dialog[open]").get_by_role("button", name="Open in Builder").click()
    else:
        expect(page.locator("dialog[open]")).to_have_count(1)
    assert page.served.asked_for, page.errors
    asked = page.served.asked_for[-1]
    assert (asked["account"], asked["adset"]) == (account, f"PE_Demo_Offer_{number}")


@pytest.mark.parametrize("width", [390, 1366, 1920])
def test_the_page_never_scrolls_sideways_and_a_long_account_name_is_shortened(home, width):
    page = home(accounts=[], width=width, traffic=traffic())
    button = page.get_by_role("button", name=LONG, exact=True)                     # the whole name for a screen reader
    name = button.locator(".ct-acct-name")
    expect(button).to_have_attribute("title", LONG)                                # and on hover
    assert name.evaluate("e => e.scrollWidth > e.clientWidth"), "shortened"
    site.open_accounts(page)
    fits = "document.documentElement.scrollWidth <= window.innerWidth"
    assert page.evaluate(fits), width
    assert page.locator("#ct-body .ct-scroll").evaluate("e => e.scrollWidth <= e.clientWidth + 1") or width == 1366
    page.evaluate("cbDrawer.toggle()")
    expect(page.locator("body.cbd-open")).to_have_count(1)
    assert page.evaluate(fits), (width, "builder open")
    if width == 390:
        expect(page.locator("#ct-body tr.ct-acct .ct-nums").first).to_be_visible()
        expect(page.locator("#ct-body tr.ct-acct .ct-nums").first).to_contain_text(" FTDs · CR ")


def test_account_names_are_text_and_never_markup(home):
    page = home(accounts=[], traffic=traffic(names={2: site.EVIL, 3: site.EVIL, 4: site.EVIL}))
    button = page.get_by_role("button", name=site.EVIL, exact=True)
    expect(button).to_have_attribute("title", site.EVIL)
    button.click()
    expect(page.locator("#ct-body tr.ct-row")).to_have_count(3)
    button.press("Enter")
    expect(page.locator("#ct-body tr.ct-row")).to_have_count(0)
    assert page.evaluate("window.__pwned") is None and page.locator("#ct-root img[onerror]").count() == 0
    assert not page.errors, page.errors


LEAD_TEAM = "lead:" + "0123456789abcdef" * 2                       # ACL-3593: a team made from a lead's buyer list


@pytest.mark.parametrize("others", [0, 2], ids=["the only team", "beside other teams"])
def test_a_leads_team_is_in_the_teams_filter_and_filters_its_buyers(home, others):
    hub = {"teams": [{"id": LEAD_TEAM, "name": "Nora Vale's team"}, *({"id": f"t{i}", "name": f"Team {i}"} for i in range(others))],
           "buyers": [{"name": n, "team_ids": [LEAD_TEAM] if n in ("Nora Vale", "Ivy Lund") else []} for n, _ in site.BUYERS]}
    page = home(accounts=[], traffic=site.answer(team_list=company_teams._result(hub, {})))  # noqa: SLF001
    everyone = 1 + len(site.BUYERS)
    expect(page.locator("#ct-body .ct-tile")).to_have_count(everyone)
    page.locator('[data-ct-pop="t"]').click()
    page.get_by_role("checkbox", name="Nora Vale's team").check()
    expect(page.locator('[data-ct-pop="t"]')).to_have_text("Nora Vale's team")
    assert sorted(t["who"] for t in page.evaluate(TILES)) == ["", "ivy lund", "nora vale"]
    theirs = [x for x in site.LAUNCHES if site.BUYERS[x[0]][0] in ("Nora Vale", "Ivy Lund")]
    assert total_row(page)[1] == f"{len(theirs)} campaigns"
    page.keyboard.press("Escape")
    choose(page, "t", [])                                            # All teams again
    expect(page.locator("#ct-body .ct-tile")).to_have_count(everyone)
    assert not page.errors, page.errors
