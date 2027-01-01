"""ACL-3554: Home — Company traffic on top, My campaigns below, one screen for every role. Offline, invented data."""
from __future__ import annotations

import pytest
from playwright.sync_api import expect

from tests import _acl3554_home_site as site
from tests.test_builder_duplicate_buttons import browser  # noqa: F401
from tests.test_web_home import EMAIL


# The page's own font, and a wide one as on Linux: its digits are 18% wider than the ones of Segoe UI.
FONTS = ["", 'Verdana, sans-serif']


@pytest.fixture
def home(browser, monkeypatch, tmp_path):
    contexts = []

    def make(role="", width=1440, traffic=None, accounts=site.MY_ACCOUNTS, status=200, font=""):
        view = site.amap(monkeypatch, tmp_path, accounts)
        served = site.Site(site.render(monkeypatch, tmp_path, view, role, EMAIL),
                           site.answer() if traffic is None else traffic)
        served.status = status
        context = browser.new_context(viewport={"width": width, "height": 900})
        contexts.append(context)
        page = context.new_page()
        page.errors, page.served = [], served
        page.on("pageerror", lambda error: page.errors.append(str(error)))
        page.route("**/*", served.route)
        page.goto("https://acl.test/")
        expect(page.locator("#ct-body .ct-tiles, #ct-body .ct-bad")).to_have_count(1)
        if font:
            page.add_style_tag(content=f"* {{ font-family: {font} !important; }}")
        return page
    yield make
    for context in contexts:
        context.close()


def market(page, name):
    page.locator(f'[data-ct-market="{name}"]').click()


def choose(page, kind, values):
    """Set the checkbox list `kind` ("t" teams, "b" buyers) to exactly `values`."""
    page.locator(f'[data-ct-pop="{kind}"]').click()
    page.locator(f'[data-ct-ck="{kind}"][value=""]').click()
    for value in values:
        page.locator(f'[data-ct-ck="{kind}"][value="{value}"]').click()
    page.keyboard.press("Escape")


TILES = """() => [...document.querySelectorAll('#ct-body .ct-tile')].map(b => ({who: b.dataset.ctWho,
  ftds: b.querySelector('b').textContent, tone: b.dataset.tone, text: b.textContent, on: b.getAttribute('aria-pressed')}))"""


def total_row(page):
    return page.locator("#ct-body tr.ct-total td").all_inner_texts()


def expected(mk, team_set, picked):
    """What the filters must show, worked out here from the invented launches."""
    team = {name.lower(): t for name, t in site.BUYERS}
    gcc = {"Saudi Arabia", "United Arab Emirates", "Kuwait"}
    names = [n.lower() for n, t in site.BUYERS if not team_set or t in team_set]
    scope = [x for x in site.LAUNCHES
             if (mk == "All" or (x[1] in gcc) == (mk == "GCC")) and (not team_set or team[site.BUYERS[x[0]][0].lower()] in team_set)]
    rows = [x for x in scope if not picked or site.BUYERS[x[0]][0].lower() in picked]
    sums = {n: [sum(x[i] for x in scope if site.BUYERS[x[0]][0].lower() == n) for i in (4, 6)] for n in names}
    order = sorted(names, key=lambda n: (n != "alex moor", -sums[n][1], -sums[n][0], n))
    return order, sums, rows


def test_every_market_team_and_buyer_choice_gives_the_right_tiles_totals_and_rows(home):
    page = home()
    for mk in ("All", "Latam", "GCC"):
        market(page, mk)
        for team_set in ([], ["A"], ["B", "C"]):
            choose(page, "t", team_set)
            for picked in ([], ["ben ortega"], ["ben ortega", "nora vale"], ["zoe marsh"]):
                allowed = [n for n in picked if not team_set or dict((a.lower(), b) for a, b in site.BUYERS)[n] in team_set]
                choose(page, "b", allowed)
                order, sums, rows = expected(mk, team_set, allowed)
                tiles = page.evaluate(TILES)
                where = (mk, team_set, picked)
                assert [t["who"] for t in tiles] == [""] + order, where
                for tile in tiles[1:]:
                    spend, ftds = sums[tile["who"]]
                    assert tile["ftds"] == f"{ftds} FTDs", (where, tile)
                    if not spend:                                    # nobody drops out: no spend is grey
                        assert tile["tone"] == "n" and "No spend" in tile["text"], (where, tile)
                    else:
                        assert tile["tone"] != "n", (where, tile)
                    assert tile["on"] == ("true" if tile["who"] in allowed else "false")
                assert tiles[0]["ftds"] == f"{sum(v[1] for v in sums.values())} FTDs", where
                if rows:
                    cells = total_row(page)
                    assert cells[1] == f"{len(rows)} campaign{'' if len(rows) == 1 else 's'}", where
                    assert cells[2] == f"${sum(x[4] for x in rows):,}" and cells[4] == f"{sum(x[6] for x in rows):,}", where
                    leads, ftds = sum(x[5] for x in rows), sum(x[6] for x in rows)
                    net = ftds * 200 - 100 * len(rows)
                    assert cells[3] == f"{leads:,}" and cells[7] == f"{ftds / leads * 100:.1f}%", where
                    assert cells[8] == f"{'-' if net < 0 else ''}${abs(net):,}", where
                    assert cells[9] == (site.money(net / ftds) if ftds else "—"), where
                else:
                    expect(page.locator("#ct-body .ct-none")).to_have_text("No campaigns for this choice.")
    assert not page.errors, page.errors


def test_tiles_select_several_buyers_and_the_buyer_list_follows_the_teams(home):
    page = home()
    page.locator('.ct-tile[data-ct-who="ben ortega"]').click()
    page.locator('.ct-tile[data-ct-who="ivy lund"]').click()
    assert total_row(page)[1] == "6 campaigns"
    expect(page.locator('[data-ct-pop="b"]')).to_have_text("Ben Ortega, Ivy Lund")
    choose(page, "t", ["A"])                                        # both are in team B: the choice is dropped
    expect(page.locator('[data-ct-pop="b"]')).to_have_text("All buyers")
    page.locator('[data-ct-pop="b"]').click()
    expect(page.locator('[data-ct-ck="b"]')).to_have_count(1 + 5)
    choose_all = page.locator('[data-ct-ck="b"][value=""]')
    expect(choose_all).to_be_checked()
    page.keyboard.press("Escape")
    page.locator('.ct-tile[data-ct-who=""]').click()
    expect(page.locator('.ct-tile[data-ct-who=""]')).to_have_attribute("aria-pressed", "true")


def test_colours_results_budgets_and_advice_buttons(home):
    page = home()
    site.open_accounts(page)
    rows = page.locator("#ct-body tr.ct-row")
    of = lambda account: page.locator(f'#ct-body tr.ct-row:has([data-account="{account}"])')  # noqa: E731
    expect(rows).to_have_count(sum(x[1] == "Peru" for x in site.LAUNCHES))       # only the biggest country is open
    expect(rows.first).to_have_class("ct-row ct-mine")
    am01 = of("Demo_AM01").first
    assert am01.locator("td").all_inner_texts()[:11] == ["PE_Demo_Offer_1", "Me", "$410", "58", "7", "$8", "$59",
                                                          "12.1%", "$1,300", "$186", "$40"]
    assert page.locator("#ct-body thead th").all_inner_texts()[:11] == [
        "Country", "Buyer", "Spend", "Leads", "FTDs", "CPL", "CPA", "CR", "Net Deposit", "PV", "Budget / day"]
    expect(page.locator("#ct-body .ct-table .ct-res")).to_have_count(0)
    assert of("Demo_NV21").locator("td").all_inner_texts()[7:10] == ["0.0%", "-$100", "—"], "no FTDs: no player value"
    assert of("Demo_MS11").locator("td").nth(10).inner_text() == "", "another buyer's budget is unknown"
    for advice in ("raise", "stop", "check"):
        page.locator(f'[data-ct-advice="{advice}"]').click()
        shown = page.locator("#ct-body tr.ct-row .ct-actions")
        want = [r for r in page.served.traffic["rows"] if r["advice"] == advice]
        expect(shown).to_have_count(len(want))                       # all countries, opened
        assert set(shown.evaluate_all("els => els.map(e => e.dataset.advice)")) <= {advice}
    page.locator('[data-ct-advice=""]').click()
    expect(rows).to_have_count(sum(x[1] == "Peru" for x in site.LAUNCHES))


def test_results_on_the_board_and_in_my_campaigns_keep_their_words_and_colours(home):
    launches = [*site.LAUNCHES, (0, "Peru", "Demo_AM05", 3, 360, 12, 0)]
    page = home(traffic=site.answer(site.frame(launches)))
    read = """box => [...document.querySelectorAll(box)].map(e => {
      const r = e.querySelector('.ct-res'); return [e.querySelector('.ct-actions').dataset.account, r.textContent, r.dataset.tone]; })"""
    assert sorted(page.evaluate(read, "#aov tr.ct-launch")) == [
        ["Demo_AM01", "17% above goal", "y"], ["Demo_AM01", "35% below goal", "g"], ["Demo_AM02", "117% above goal", "r"],
        ["Demo_AM03", "Too early", "e"], ["Demo_AM04", "16% below goal", "g"], ["Demo_AM05", "No FTDs", "r"]]
    page.locator('[data-ct-view="board"]').click()
    assert sorted(page.evaluate(read, '#ct-body [data-column="raise"] .ct-item')) == [
        ["Demo_AM01", "35% below goal", "g"], ["Demo_AM04", "16% below goal", "g"]]
    assert sorted(page.evaluate(read, '#ct-body [data-column="stop"] .ct-item')) == [
        ["Demo_AM02", "117% above goal", "r"], ["Demo_AM05", "No FTDs", "r"]]
    others = page.evaluate(read, '#ct-body [data-column="others"] .ct-item')
    assert ["Demo_BO11", "46% below goal", "g"] in others and all(tone == "g" for _, _, tone in others)
    assert not page.errors, page.errors


# amounts that are cut or stand on two lines
# ACL-3630: the last cell of an own account line holds its controls, which take two lines by design.
BROKEN = """() => [...document.querySelectorAll('.ct-table tbody td:nth-child(n+3):nth-child(-n+11):not(.ct-has-acts)')].filter(td => {
      const r = document.createRange(); r.selectNodeContents(td);
      return td.scrollWidth > td.clientWidth || new Set([...r.getClientRects()].map(b => Math.round(b.top))).size > 1; }).map(td => td.innerText)"""


def late_money(currency="USD", more=(), nora=-641.7) -> dict:
    """Two campaigns that run and stopped ones, without spend and FTDs, whose players still move money or arrive late:
    in an account that runs, in an account of its own and in a country of its own. The last one has nothing at all."""
    launches = [(0, "Peru", "Demo_AM01", 1, 100, 5, 1), (1, "Peru", "Demo_NV21", 2, 100, 5, 1), (0, "Peru", "Demo_AM01", 3, 0, 20, 0),
                (3, "Peru", "Demo_BO11", 4, 0, 0, 0), (4, "Kuwait", "Demo_IL32", 5, 0, 7, 0), (4, "Chile", "Demo_IL31", 6, 0, 0, 0)]
    df = site.frame([*launches, *more])
    df["$ Net"] = [200.0, nora, 30.0, -80.0, 5000.0, 0.0] + [200.0 * x[6] - 100 for x in more]
    data = site.answer(df)
    for row in data["rows"]:
        if row["account"] == "Demo_BO11":
            row["currency"] = currency
    return data


# The second cell without the state word of an account (ACL-3627).
CELLS = """rows => rows.map(r => [...r.cells].map(c => { const s = c.querySelector('.ct-state');
  return (s ? c.innerText.replace(s.innerText, '') : c.innerText).trim(); }))"""


def sums(page, cls):
    """{name: [buyer, spend, leads, FTDs, CPL, CPA, CR, net deposit, PV]} of the rows of one level."""
    return {" ".join(r[0].split()).lstrip("▾▸ "): r[1:10] for r in page.locator(f"#ct-body tr.{cls}").evaluate_all(CELLS)}


def tile_cpl(page, who=""):
    return next(t["text"] for t in page.evaluate(TILES) if t["who"] == who).split("CPL ")[1].split(" ")[0]


def test_stopped_campaigns_are_in_the_sums_and_have_a_row_only_where_nothing_runs(home):
    page = home(traffic=late_money(), accounts=[])
    site.open_accounts(page)
    assert sums(page, "ct-total") == {"Total": ["2 campaigns", "$200", "37", "2", "$6", "$100", "5.4%", "$4,509", "$2,255"]}
    assert sums(page, "ct-group") == {
        "Peru": ["1 my / 3", "$200", "30", "2", "$7", "$100", "6.7%", "-$492", "-$246"],
        "Kuwait stopped": ["0 my / 1", "$0", "7", "0", "—", "—", "0.0%", "$5,000", "—"]}
    assert sums(page, "ct-acct") == {
        "Demo_AM01": ["Me", "$100", "25", "1", "$4", "$100", "4.0%", "$230", "$230"],
        "Demo_NV21": ["Nora Vale", "$100", "5", "1", "$20", "$100", "20.0%", "-$642", "-$642"],
        "Demo_BO11 stopped": ["Ben Ortega", "$0", "0", "0", "—", "—", "—", "-$80", "—"]}
    expect(page.locator("#ct-body tr.ct-row")).to_have_count(2)                    # the stopped ones are not listed
    expect(page.locator("#ct-body tr:has(.ct-stopped)")).to_have_count(2)
    # ACL-3629: it opens to what ran inside it; the feed itself has no row for it
    expect(page.locator("#ct-body tr.ct-acct:has(.ct-stopped) button[data-ct-account]")).to_have_attribute("aria-expanded", "false")
    page.locator('[data-ct-country="Kuwait"]').click()                             # a country opens to its stopped accounts
    assert sums(page, "ct-acct")["Demo_IL32 stopped"] == ["Ivy Lund", "$0", "7", "0", "—", "—", "0.0%", "$5,000", "—"]
    expect(page.locator('[data-ct-advice=""]')).to_have_text("All campaigns 2")
    assert not page.errors, page.errors


def test_accounts_add_up_to_their_country_and_countries_to_the_total(home):
    page = home(traffic=late_money(nora=-641.0, more=[(2, "Peru", "Demo_MS11", 7, 820, 131, 13), (4, "Mexico", "Demo_IL33", 8, 130, 15, 1)]),
                accounts=[])
    for country in ("Peru", "Mexico", "Kuwait"):
        button = page.locator(f'[data-ct-country="{country}"]')
        if button.get_attribute("aria-expanded") == "false":
            button.click()

    def added(rows):                                                              # spend, leads, FTDs, net deposit
        return [sum(int(r[i].replace("$", "").replace(",", "")) for r in rows) for i in (1, 2, 3, 7)]
    rows = page.locator("#ct-body .ct-table :is(tbody, tfoot) tr").evaluate_all("rows => rows.map(r => [r.className, ...[...r.cells].slice(1, 10).map(c => c.innerText.trim())])")
    total, groups = next(r[1:] for r in rows if r[0].startswith("ct-total")), []
    for r in rows:
        if r[0].startswith("ct-group"):
            groups.append((r[1:], []))
        elif r[0].startswith("ct-acct"):
            groups[-1][1].append(r[1:])
    assert len(groups) == 3 and added([g for g, _ in groups]) == added([total])
    assert [len(accounts) for _, accounts in groups] == [4, 1, 1]                 # Kuwait has only a stopped one
    for group, accounts in groups:
        assert added(accounts) == added([group])


def test_stopped_campaigns_follow_market_team_and_buyer_and_stand_alone_without_running_ones(home):
    page = home(traffic=late_money(), accounts=[])
    market(page, "GCC")
    assert sums(page, "ct-total") == {"Total": ["0 campaigns", "$0", "7", "0", "—", "—", "0.0%", "$5,000", "—"]}
    assert list(sums(page, "ct-group")) == ["Kuwait stopped"]
    market(page, "Latam")
    assert sums(page, "ct-total")["Total"][2:] == ["30", "2", "$7", "$100", "6.7%", "-$492", "-$246"]
    assert tile_cpl(page) == "$7"
    market(page, "All")
    choose(page, "t", ["B"])
    assert sums(page, "ct-total")["Total"][:3] == ["0 campaigns", "$0", "7"] and sums(page, "ct-total")["Total"][7] == "$4,920"
    assert list(sums(page, "ct-group")) == ["Kuwait stopped", "Peru stopped"]
    choose(page, "t", ["A"])
    assert sums(page, "ct-total")["Total"][2:] == ["30", "2", "$7", "$100", "6.7%", "-$412", "-$206"]
    choose(page, "t", [])
    choose(page, "b", ["nora vale"])
    assert sums(page, "ct-total")["Total"][2:] == ["5", "1", "$20", "$100", "20.0%", "-$642", "-$642"]
    choose(page, "b", ["ivy lund"])
    assert list(sums(page, "ct-group")) == ["Kuwait stopped"]
    choose(page, "b", ["ben ortega"])
    assert list(sums(page, "ct-group")) == ["Peru stopped"]
    choose(page, "b", ["zoe marsh"])
    expect(page.locator("#ct-body .ct-none")).to_have_text("No campaigns for this choice.")
    choose(page, "b", [])
    expect(page.locator('[data-ct-country="Peru"]')).to_have_attribute("aria-expanded", "true")
    assert not page.errors, page.errors


def test_show_more_from_the_keyboard_reaches_a_stopped_account(home):
    df = site.frame([(3, "Peru", f"Demo_{i:02}", 1, 500 - i, 9, 2) for i in range(25)] + [(3, "Peru", "Demo_Quiet", 1, 0, 4, 0)])
    df["$ Net"] = 10.0
    page = home(traffic=site.answer(df), accounts=[])
    page.get_by_role("button", name="Show 1 more", exact=True).press("Enter")
    assert page.evaluate("document.activeElement.innerText").split() == ["▸", "Demo_Quiet", "stopped"]    # ACL-3629: a button


def test_cpl_of_a_tile_is_the_cpl_of_the_list(home):
    page = home(traffic=late_money(), accounts=[])
    before = page.evaluate(TILES)
    assert tile_cpl(page) == sums(page, "ct-total")["Total"][4] == "$6"
    assert tile_cpl(page, "alex moor") == "$4" and tile_cpl(page, "nora vale") == "$20"
    assert [(t["ftds"], t["text"].split("CPA ")[1][:4]) for t in before if "CPA" in t["text"]] == [
        ("2 FTDs", "$100"), ("1 FTDs", "$100"), ("1 FTDs", "$100")]
    for who in ("alex moor", "nora vale"):
        choose(page, "b", [who])
        assert sums(page, "ct-total")["Total"][4] == tile_cpl(page, who)
        assert tile_cpl(page) == "$6", "All buyers does not follow the chosen buyer"
    choose(page, "b", [])
    page.locator('[data-ct-advice="check"]').click()
    assert tile_cpl(page) == "$6", "nor the chosen advice"


@pytest.mark.parametrize("advice", ["raise", "stop", "check"])
def test_an_advice_filter_sums_only_campaigns_with_that_advice(home, advice):
    data = late_money(more=[*((b, c, a, n + 6, *rest) for b, c, a, n, *rest in site.LAUNCHES),
                            (0, "Mexico", "Demo_AM07", 9, 130, 1, 0)])          # CPL above the limit of Mexico
    page = home(traffic=data)
    page.locator(f'[data-ct-advice="{advice}"]').click()
    want = [r for r in data["rows"] if r["advice"] == advice and (r["spend"] or r["ftds"])]
    assert want
    total = sums(page, "ct-total")["Total"]
    assert total[0] == f"{len(want)} campaign{'' if len(want) == 1 else 's'}"
    assert total[2] == f"{sum(r['leads'] for r in want):,}" and total[7] == site.money(sum(r["net"] for r in want))
    expect(page.locator("#ct-body .ct-stopped")).to_have_count(0)


def test_late_money_in_another_currency_is_not_added_up_and_spoils_nothing_else(home):
    page = home(traffic=late_money("EUR"), accounts=[])
    total = sums(page, "ct-total")["Total"]
    assert total[1:7] == ["$200", "37", "2", "$6", "$100", "5.4%"] and total[7:] == ["—", "—"]
    assert sums(page, "ct-acct")["Demo_BO11 stopped"][7] == "-EUR 80"


@pytest.mark.parametrize("font", FONTS)
@pytest.mark.parametrize("width", [1366, 1440, 1920])
def test_seven_digit_amounts_stand_whole_on_one_line(home, width, font):
    launches = [(0, "Peru", "Demo_AM01", 1, 1050000, 55000, 10500)]
    df = site.frame(launches)
    df["$ Net"] = -1050000.0
    page = home(width=width, traffic=site.answer(df), font=font)
    site.open_accounts(page)
    cells = total_row(page)
    assert cells[2:5] == ["$1,050,000", "55,000", "10,500"] and cells[8:10] == ["-$1,050,000", "-$100"]
    broken = page.evaluate(BROKEN)
    assert not broken, broken


def test_closed_countries_are_drawn_only_when_opened(home):
    page = home()
    expect(page.locator('#ct-body tr.ct-row:has-text("Demo_TM31")')).to_have_count(0)
    button = page.locator('[data-ct-country="Colombia"]')
    button.focus()
    page.keyboard.press("Enter")
    expect(button).to_have_attribute("aria-expanded", "true")
    expect(button).to_be_focused()                                   # focus survives the redraw
    page.get_by_role("button", name="Demo_TM31", exact=True).click()
    expect(page.locator('#ct-body tr.ct-row:has([data-account="Demo_TM31"])')).to_have_count(2)


def test_board_has_my_raise_and_stop_and_others_to_duplicate(home):
    page = home()
    page.locator('[data-ct-view="board"]').click()
    columns = page.locator("#ct-body .ct-col")
    expect(columns.locator("h3")).to_have_count(4)
    assert [t.rsplit(" ", 1)[0] for t in columns.locator("h3").all_text_contents()] == [
        "Raise my budget", "Stop", "Check", "Duplicate from others"]
    seen = page.evaluate("""() => [...document.querySelectorAll('#ct-body .ct-col')].map(c =>
      [...c.querySelectorAll('.ct-actions')].map(a => [a.dataset.mine, a.dataset.advice]))""")
    assert [set(map(tuple, column)) for column in seen] == [{("1", "raise")}, {("1", "stop")}, set(), {("0", "raise")}]
    rows = page.served.traffic["rows"]
    assert len(seen[3]) == sum(r["advice"] == "raise" and not r["mine"] for r in rows)


def test_my_campaigns_never_changes_with_the_top_of_the_page(home):
    page = home()
    expect(page.locator("#aov tr.ct-launch")).to_have_count(5)
    page.wait_for_timeout(500)                                       # the campaign tree has mounted
    before = page.locator("#amap-slot").inner_html()
    actions = [lambda: market(page, "GCC"), lambda: market(page, "Latam"), lambda: choose(page, "t", ["B"]),
               lambda: choose(page, "b", ["ivy lund"]), lambda: page.locator('.ct-tile[data-ct-who=""]').click(),
               lambda: page.locator('.ct-tile[data-ct-who="finn cole"]').click(),
               lambda: page.locator('[data-ct-advice="stop"]').click(),
               lambda: page.locator('[data-ct-view="board"]').click(), lambda: page.locator('[data-ct-view="list"]').click(),
               lambda: market(page, "All"), lambda: choose(page, "t", [])]
    for number, act in enumerate(actions):
        act()
        assert page.locator("#amap-slot").inner_html() == before, number
    assert not page.errors, page.errors


def test_my_campaigns_has_own_launches_under_each_account(home):
    page = home()
    row = page.locator('#aov tr.aov-row[data-search^="demo_am01"]')
    expect(row.locator(".ct-result")).to_have_text("1 raise")
    expect(row.locator(".ct-budget")).to_have_text("$70")
    launches = page.locator("#aov tr.ct-launch")
    expect(launches.filter(has_text="PE_Demo_Offer_")).to_have_count(2)
    expect(page.locator('#aov tr.aov-row[data-search^="demo_am05"] .ct-result')).to_have_text("No campaigns yet")
    expect(page.locator('#aov tr.aov-row[data-search^="demo_am03"] .ct-budget')).to_have_text("")
    toggle = row.locator(".ct-toggle")
    expect(toggle).to_have_attribute("aria-expanded", "true")
    toggle.focus()
    page.keyboard.press("Enter")
    expect(toggle).to_have_attribute("aria-expanded", "false")
    expect(toggle).to_be_focused()
    expect(launches.filter(has_text="PE_Demo_Offer_").first).to_be_hidden()
    expect(page.locator("#aov .ct-goal").first).to_contain_text("CPA goal $")
    expect(row.locator("button.amap-caret")).to_be_visible()          # the saved campaigns list stays
    expect(row.locator("[data-note-kind='account']")).to_be_visible()
    expect(row.locator("[data-aov-takeout]")).to_be_visible()
    expect(page.locator("#amap-new-country")).to_be_visible()
    expect(page.locator("#aov-expanded .aov-rm").first).to_be_visible()


@pytest.mark.parametrize("role", ["buyer", "team_lead", "admin"])
def test_every_role_gets_the_same_screen(home, role):
    page = home(role)
    for gone in ("#home-kpis", "#bg-own", "#bg-quiet"):
        expect(page.locator(gone)).to_have_count(0)
    expect(page.locator("#view-home")).not_to_contain_text("You vs Others")
    expect(page.locator("#ct-body .ct-tile")).to_have_count(1 + len(site.BUYERS))
    expect(page.locator("#aov tr.ct-launch")).to_have_count(5)
    expect(page.locator("#shared-goals")).to_be_hidden()
    page.get_by_role("button", name="Edit goals").click()
    expect(page.locator("#shared-goals .sg-pill").first).to_be_visible()
    assert not page.errors, page.errors


def test_desktop_edit_goals_opens_the_goal_chips(home):
    page = home()
    button = page.get_by_role("button", name="Edit goals")
    expect(page.locator(".gstrip")).to_be_hidden()
    button.click()
    expect(button).to_have_attribute("aria-expanded", "true")
    expect(page.locator(".gstrip .gchip-add")).to_be_visible()


@pytest.mark.parametrize("width", [1366, 390])
def test_the_page_never_scrolls_sideways_and_the_tables_do(home, width):
    page = home(width=width)
    for view in ("board", "list"):
        page.locator(f'[data-ct-view="{view}"]').click()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (width, view)
    for name in ("b", "t"):
        page.locator(f'[data-ct-pop="{name}"]').click()
        box = page.locator(".ct-pop").bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= width, (name, box)
        page.keyboard.press("Escape")
        expect(page.locator(f'[data-ct-pop="{name}"]')).to_be_focused()
    assert page.locator("#aov .aov-sheet").evaluate("e => e.scrollWidth >= 1040")


@pytest.mark.parametrize("font", FONTS)
@pytest.mark.parametrize("width", [1366, 1440, 1920])
def test_every_column_and_button_of_company_traffic_fits_without_scrolling(home, width, font):
    page = home(width=width, font=font)
    site.open_accounts(page)
    expect(page.locator("#ct-body .ct-row .ct-actions button").first).to_be_visible()
    assert page.locator("#ct-body .ct-scroll").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    cut = page.evaluate("""() => [...document.querySelectorAll('.ct-table th, .ct-table td')]
      .filter(e => e.scrollWidth > e.clientWidth + 1).map(e => e.innerText)""")
    assert not cut, cut


@pytest.mark.parametrize("width", [1366, 390])
def test_a_campaign_name_goes_on_to_a_second_line_in_a_wider_font(home, width):
    """The font of a Linux computer is wider than each one here, so the letters are spread."""
    page = home(width=width, font='Verdana, sans-serif')
    page.add_style_tag(content="#ct-root .ct-row b { letter-spacing: 1.5px; }")
    site.open_accounts(page)
    names = page.locator("#ct-body tr.ct-row td:first-child")
    expect(names.first).to_be_visible()
    assert names.evaluate_all("""all => all.filter(e => e.scrollWidth > e.clientWidth
      || e.querySelector('b').scrollHeight > e.querySelector('b').clientHeight + 1 && getComputedStyle(e.querySelector('b')).display !== 'inline')
      .map(e => e.innerText)""") == []


@pytest.mark.parametrize("font", FONTS)
@pytest.mark.parametrize("width", [1366, 1440, 1920])
@pytest.mark.parametrize("currency", ["USD", "EUR"])
def test_long_amounts_are_shown_whole(home, currency, width, font):
    df = site.frame([(0, "Peru", "Demo_AM01", 1, 14000, 10, 10)])
    df["$ Net"] = -14000.0
    traffic = site.answer(df)
    traffic["rows"][0].update(currency=currency, budget_day=1400.0)
    page = home(width=width, traffic=traffic, font=font)
    site.open_accounts(page)
    sign = "$" if currency == "USD" else "EUR "
    cells = page.locator("#ct-body tr.ct-row td")
    assert [" ".join(cells.nth(i).inner_text().split()) for i in (2, 5, 6, 8, 9, 10)] == [
        f"{sign}14,000", f"{sign}1,400", f"{sign}1,400", f"-{sign}14,000", f"-{sign}1,400", f"{sign}1,400"]
    cut = page.evaluate("""() => [...document.querySelectorAll('.ct-table td')]
      .filter(e => e.scrollWidth > e.clientWidth).map(e => e.innerText)""")
    assert not cut, cut
    if currency == "USD":
        assert page.evaluate(BROKEN) == []


def test_cr_is_a_dash_without_leads_and_zero_without_ftds(home):
    page = home(traffic=site.answer(site.frame([(0, "Peru", "Demo_AM01", 1, 240, 0, 2), (0, "Peru", "Demo_AM02", 2, 200, 12, 0)])))
    site.open_accounts(page)
    crs = page.locator("#ct-body tr.ct-row td:nth-child(8)")
    assert crs.all_inner_texts() == ["—", "0.0%"]


def test_a_phone_shows_the_numbers_under_the_name_without_scrolling(home):
    page = home(width=390)
    site.open_accounts(page)
    card = page.locator("#ct-body .ct-scroll")
    assert card.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    line = page.locator("#ct-body tr.ct-row .ct-nums").first
    expect(line).to_be_visible()
    expect(line).to_contain_text("58 leads · 7 FTDs · CR 12.1% · CPA $59 · Spend $410 · Net Deposit $1,300 · PV $186")
    wide = home(width=1440)
    site.open_accounts(wide)
    expect(wide.locator("#ct-body tr.ct-row .ct-nums").first).to_be_hidden()


def test_an_account_with_a_profile_has_open_at_the_end_of_its_row(home):
    page = home()
    button = page.locator('#aov [data-aov-open="Demo_AM01"]:visible')
    expect(button).to_have_text("Open")
    assert button.evaluate("b => b.closest('td') === [...b.closest('tr').cells].filter(c => !c.hidden).pop()")
    expect(page.locator(f'#aov [data-aov-open="{site.NO_PROFILE}"]')).to_have_count(0)


def test_names_are_text_and_never_markup(home):
    df = site.frame()
    df.loc[df.index[0], "Adset Name"] = site.EVIL
    df.loc[df.index[5], "Account Alias"] = site.EVIL
    people = site.teams()
    people["teams"][0]["name"] = site.EVIL
    page = home(traffic=site.answer(df, team_list=people))
    page.locator('[data-ct-pop="t"]').click()
    expect(page.locator(".ct-pop")).to_contain_text("<img")
    page.keyboard.press("Escape")
    expect(page.locator("#ct-body")).to_contain_text("<img")
    assert page.evaluate("window.__pwned") is None and page.locator("#ct-root img[onerror]").count() == 0


def test_missing_statistics_are_explained_and_come_with_the_next_report(home):
    page = home(traffic=site.answer(stats=False))
    expect(page.locator("#ct-body")).to_contain_text("Statistics are not loaded yet")
    expect(page.locator("#ct-body .ct-tile")).to_have_count(1 + len(site.BUYERS))
    expect(page.locator('#ct-body .ct-tile:not([data-tone="n"])')).to_have_count(0)
    assert "$0" not in page.locator("#ct-body").inner_text()
    expect(page.locator("#aov tr.aov-row")).to_have_count(len(site.MY_ACCOUNTS))
    asked = len(page.served.asked)
    page.wait_for_timeout(600)
    assert len(page.served.asked) == asked, "no polling"
    page.served.traffic = site.answer()
    page.evaluate("document.dispatchEvent(new CustomEvent('acl:report-refreshed'))")
    expect(page.locator("#aov tr.ct-launch")).to_have_count(5)
    expect(page.locator("#ct-body")).not_to_contain_text("Statistics are not loaded")


def test_no_teams_and_no_accounts(home):
    page = home(traffic=site.answer(team_list=site.teams(False)), accounts=[])
    expect(page.locator("#ct-body")).to_contain_text("Teams are not available")
    expect(page.locator('[data-ct-pop="t"]')).to_be_disabled()
    expect(page.locator("#amap-no-accounts")).to_be_visible()
    page.locator('[data-ct-view="board"]').click()
    expect(page.locator("#ct-body .ct-col")).to_have_count(4)
    assert not page.errors, page.errors


def test_a_failed_read_says_why_and_can_be_retried(home):
    page = home(traffic={"error": "Sign in to see company traffic."}, status=401)
    expect(page.locator("#ct-body .ct-bad")).to_contain_text("Sign in to see company traffic.")
    expect(page.locator("#aov tr.aov-row")).to_have_count(len(site.MY_ACCOUNTS))
    page.served.status, page.served.traffic = 200, site.answer()
    page.get_by_role("button", name="Try again").click()
    expect(page.locator("#ct-body .ct-tiles")).to_be_visible()


def test_the_action_boxes_can_be_filled_and_stay_filled(home):
    page = home()
    site.open_accounts(page)
    expect(page.locator("#ct-body tr.ct-row .ct-actions button").first).to_be_visible()     # ACL-3555 fills them
    page.evaluate("""() => window.aclCompanyTraffic.setActions((box, row) => {
      const b = document.createElement('button'); b.textContent = 'Go ' + row.adset; box.append(b); })""")
    expect(page.locator("#ct-body tr.ct-row .ct-actions button").first).to_be_visible()
    expect(page.locator("#aov tr.ct-launch .ct-actions button")).to_have_count(5)
    market(page, "GCC")
    page.locator('[data-ct-view="board"]').click()
    expect(page.locator("#ct-body .ct-item .ct-actions button").first).to_be_visible()
    box = page.locator("#ct-body .ct-item .ct-actions").first
    assert {k: box.get_attribute(f"data-{k}") is not None for k in ("account", "adset", "country", "mine", "advice")} == dict.fromkeys(
        ("account", "adset", "country", "mine", "advice"), True)


def test_forty_buyers_and_1500_launches_stay_quick(home):
    launches = [(i % 13, site.LAUNCHES[i % 25][1], f"Demo_{i}", i % 9 + 1, 100 + i % 700, 20, i % 8) for i in range(1500)]
    df = site.frame(launches)
    df["CM"] = [f"Buyer {i % 40}" for i in range(len(df))]
    page = home(traffic=site.answer(df))
    assert page.locator("#ct-body tr.ct-row").count() < 1500 / 3
    took = page.evaluate("""() => { const t = performance.now();
      document.querySelector('[data-ct-advice="stop"]').click(); document.querySelector('[data-ct-advice=""]').click();
      document.querySelector('[data-ct-view="board"]').click(); return performance.now() - t; }""")
    assert took < 2500, took
    assert page.locator("#ct-body .ct-item").count() <= 150


def test_launches_stay_when_the_account_map_is_redrawn_in_place(home):
    page = home()
    state = """() => ({launches: document.querySelectorAll('#aov tr.ct-launch').length,
      cells: [...document.querySelectorAll('#aov .ct-result, #aov .ct-budget')].map(c => c.textContent),
      goals: document.querySelectorAll('#aov .ct-goal').length,
      open: [...document.querySelectorAll('#aov [data-aov-open]')].filter(b => !b.hidden).length})"""
    expect(page.locator('#aov [data-aov-open="Demo_AM01"]:visible')).to_have_count(1)
    before = page.evaluate(state)
    assert before["launches"] and any(before["cells"]) and before["open"]
    fragment = page.evaluate("""html => new DOMParser().parseFromString(html, 'text/html')
      .getElementById('amap-slot').innerHTML""", page.served.html)
    page.route("**/account-map*", lambda r: r.fulfill(content_type="text/html", body=fragment))
    page.evaluate("document.querySelector('#aov').dataset.old = '1'")
    assert page.evaluate("window.aclRefreshHomeMap()")
    expect(page.locator("#aov[data-old]")).to_have_count(0)
    assert page.evaluate(state) == before


BOXES = """() => [...document.querySelectorAll('#ct-root, #ct-root :is(.ct-tile, .ct-filters, [data-ct-pop], .ct-adv button, th, .ct-card, .ct-col, .ct-item)')].map(e => {
  const r = e.getBoundingClientRect(); return [r.left, r.width, r.height].map(Math.round); })"""


@pytest.mark.parametrize("view", ["list", "board"])
@pytest.mark.parametrize("width", [390, 700, 1093, 1100, 1101, 1200, 1600, 1920])
def test_the_builder_covers_company_traffic_and_never_rearranges_it(home, width, view):
    page = home(width=width)
    page.locator(f'[data-ct-view="{view}"]').click()
    closed = page.evaluate(BOXES)
    assert len(closed) > 10
    page.evaluate("cbDrawer.toggle()")
    expect(page.locator("body.cbd-open")).to_have_count(1)
    seen = set()
    for _ in range(12):                                     # the handle, 40 px a step, up to its limit
        assert page.evaluate(BOXES) == closed
        seen.add(page.evaluate("getComputedStyle(document.body).getPropertyValue('--cbd-w')"))
        page.locator("#cbd-handle").press("ArrowLeft")
    assert len(seen) > 1 or width <= 1200
    if page.locator("#cbd-preset-wide").is_visible():
        page.locator("#cbd-preset-wide").click()
    assert page.evaluate(BOXES) == closed
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "the page must not scroll sideways"
    assert not page.errors, page.errors


def test_countries_and_campaigns_without_any_numbers_are_left_out(home):
    before = home()
    mine_before, tiles_before = before.locator("#aov").inner_text(), before.evaluate(TILES)
    traffic = site.answer()
    for row in traffic["rows"]:
        if row["country"] in ("Kuwait", "Chile"):
            row.update(spend=0, ftds=0, leads=0, net=0, advice=None)
        if row["country"] == "Mexico":
            row.update(spend=0, ftds=1, advice=None)
    page = home(traffic=traffic)
    top = page.locator("#ct-body").inner_text()
    assert "Kuwait" not in top and "Demo_IL31" not in top and "Demo_OH52" not in top   # Chile: only the own account of the map
    mexico = page.locator("#ct-body tr.ct-group", has_text="Mexico").locator("td").all_inner_texts()
    assert mexico[2] == "$0" and mexico[4] == "3" and "-0" not in top       # FTDs without spend stay
    left = sum(x[1] not in ("Kuwait", "Chile") for x in site.LAUNCHES)
    expect(page.locator('[data-ct-advice=""]')).to_have_text(f"All campaigns {left}")
    assert total_row(page)[1] == f"{left} campaigns"
    assert sorted(t["who"] for t in page.evaluate(TILES)) == sorted(t["who"] for t in tiles_before)   # every buyer keeps a tile
    assert "Chile" in page.locator("#aov").inner_text() and "Chile" in mine_before
    assert not page.errors, page.errors


def test_moving_the_builder_does_not_restyle_the_whole_page(home):
    """A step of the handle used to restyle every element of a long Home: 3 to 5 frames a second."""
    import json

    launches = [(i % 13, site.LAUNCHES[i % 25][1], f"Demo_{i}", i % 9 + 1, 100 + i % 700, 20, i % 8) for i in range(600)]
    page = home(traffic=site.answer(site.frame(launches)), width=1600)
    page.evaluate("cbDrawer.toggle()")
    expect(page.locator("body.cbd-open")).to_have_count(1)
    page.locator("#cbd-handle").press("ArrowLeft")
    page.wait_for_timeout(400)
    everything = page.evaluate("document.querySelectorAll('*').length")
    page.context.browser.start_tracing(page=page, categories=["devtools.timeline"])
    for _ in range(3):
        page.locator("#cbd-handle").press("ArrowLeft")
        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    events = json.loads(page.context.browser.stop_tracing())["traceEvents"]
    restyled = [e["args"]["elementCount"] for e in events if e["name"] == "UpdateLayoutTree" and "elementCount" in e.get("args", {})]
    assert restyled and max(restyled) < everything / 4, (restyled, everything)
    widths = page.evaluate("""() => [document.getElementById('cbd-panel').getBoundingClientRect().width,
      parseFloat(getComputedStyle(document.body).paddingRight) - 40]""")
    assert abs(widths[0] - widths[1]) <= 1 and widths[0] > 480, widths
    for name in (".ct-scroll", "#aov .aov-block"):
        assert page.locator(name).first.evaluate("e => getComputedStyle(e).contain") in ("layout paint", "content"), name


def test_a_long_country_shows_its_first_accounts_and_the_rest_on_request(home):
    launches = [(0 if i == 59 else 3, "Peru", f"Demo_{i}", 1, 1000 - i, 20, 3) for i in range(60)]
    page = home(traffic=site.answer(site.frame(launches)), accounts=[])
    accounts = page.locator("#ct-body tr.ct-acct")
    expect(accounts).to_have_count(25)
    assert "ct-mine" in accounts.first.get_attribute("class"), "the own account comes first, however small"
    assert total_row(page)[1] == "60 campaigns", "totals count every campaign"
    page.get_by_role("button", name="Show 35 more", exact=True).press("Enter")
    expect(accounts).to_have_count(60)
    assert page.evaluate("[...document.querySelectorAll('#ct-body tr.ct-acct')].indexOf(document.activeElement.closest('tr'))") == 25, \
        "from the keyboard the focus goes on to the first new row"
    expect(page.locator("#ct-body .ct-more")).to_have_count(0)
    assert not page.errors, page.errors
