"""ACL-3080: the Library | Type switch of an ad card in the real builder drawer (offline Chromium).

Type mode gives three independent lists (up to 5 primary texts, headlines and descriptions) and a Text
name. Library mode and old drafts stay as they were: no new draft keys, nothing new in the form.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_builder_duplicate_buttons import _open_first, _slot, browser, page  # noqa: E402,F401

TYPED_KEY = re.compile(r"^ad_\d+_(t(body|head|desc)[1-5]|tname|text_mode)$")


def _row(p, n=0):
    return _slot(p).locator(".cb-ad-row").nth(n)


def _backend(p, value):
    p.evaluate("v => { window.ACL_FB_BACKEND = v; }", value)
    p.locator(".cbd-seg [data-level='campaign']").click()
    p.locator(".cbd-seg [data-level='ad']").click()
    p.wait_for_timeout(150)


def _type_mode(row):
    row.locator(".cb-text-mode [data-mode='typed']").click()


def _fill(row, kind, n, text):
    """Open line n of a list with «+» when needed and type into it like a person."""
    lst = row.locator(f".cb-typed-list[data-kind='{kind}']")
    item = lst.locator(f".cb-typed-item[data-n='{n}']")
    while not item.is_visible():
        lst.locator(".cb-typed-add").click()
    item.locator(".cb-typed-input").fill(text)


def _values(row, kind):
    return row.evaluate(f"r => cbTypedValues(r, '{kind}')")


def _form_entries(p):
    return p.evaluate("""() => {
      const f = document.querySelector('.cbd-host .cb-slot:not([hidden])').closest('form');
      return Array.from(new FormData(f).entries()).map(([k, v]) => [k, typeof v === 'string' ? v : '']);
    }""")


def _library(row, copy="T1"):
    row.evaluate("""(r, c) => {
      r.querySelector('input[name$="_copy"]').value = c;
      r.querySelector('.cb-adtitle-search').value = c;
      r.querySelector('input[name$="_copy2"]').value = 'T2';
      r.querySelector('.cb-text2-search').value = 'T2';
      r.querySelector('input[name$="_copy3"]').value = 'T3';
      r.querySelector('.cb-textx-sel-wrap[data-textx="3"] .cb-textx-search').value = 'T3';
    }""", copy)


# ───────────────────────── Library mode and old drafts unchanged ─────────────────────────

def test_a_library_card_adds_no_draft_keys_and_sends_no_new_form_fields(page):
    _open_first(page, "ad")
    _backend(page, "api")
    row = _row(page)
    _library(row)
    data = _slot(page).evaluate("s => cbKeep.readSlot(s)")
    assert not [k for k in data["fields"] if TYPED_KEY.match(k)], data["fields"]
    assert data["fields"]["ad_0_copy"] == "T1" and data["fields"]["ad_0_copy3"] == "T3"
    names = {k for k, _ in _form_entries(page)}
    assert not [k for k in names if re.search(r"_(t(body|head|desc)\d|tname|text_mode)$", k)], names
    assert row.get_attribute("data-text-mode") == "library"
    assert row.locator(".cb-adtitle-search").is_visible()
    assert not row.locator(".cb-typed-list[data-kind='body']").is_visible()


def test_old_v4_draft_opens_in_library_mode_unchanged(page):
    """A v4 draft (no Type keys) laid onto a card that was in Type mode: Library, Type lines empty."""
    _open_first(page, "ad")
    _backend(page, "api")
    row = _row(page)
    _library(row)
    _slot(page).evaluate('s => cbUpdateName(s)')
    old = _slot(page).evaluate("s => cbKeep.readSlot(s)")
    _type_mode(row)
    _fill(row, "body", 1, "Typed body")
    _fill(row, "head", 1, "Typed head")
    _slot(page).evaluate("(s, d) => cbKeep.writeSlot(s, d)", old)
    page.wait_for_timeout(100)
    assert row.get_attribute("data-text-mode") == "library"
    assert _values(row, "body") == [] and _values(row, "head") == []
    assert row.locator(".cb-adtitle-search").input_value() == "T1"
    assert row.locator(".cb-textx-label[data-textx='3']").is_visible()
    again = _slot(page).evaluate("s => cbKeep.readSlot(s)")
    assert again["fields"] == old["fields"]
    for key in ("ad_0_copy", "ad_0_copy2", "ad_0_copy3"):
        assert again["shown"][key] == old["shown"][key]


# ───────────────────────── Type mode ─────────────────────────

def test_type_mode_sends_typed_fields_and_hides_the_library_rows(page):
    _open_first(page, "ad")
    _backend(page, "api")
    row = _row(page)
    _library(row)
    _type_mode(row)
    assert row.get_attribute("data-text-mode") == "typed"
    assert not row.locator(".cb-adtitle-search").is_visible()
    assert not row.locator(".cb-textx-add").is_visible()
    for label in ("Primary text 1", "Primary text 2", "More primary texts"):
        assert not row.locator(".cb-label", has_text=label).is_visible(), label
    # Primary text and Headline show one line each, Description only its «+».
    assert row.locator(".cb-typed-list[data-kind='body'] .cb-typed-item:visible").count() == 1
    assert row.locator(".cb-typed-list[data-kind='head'] .cb-typed-item:visible").count() == 1
    assert row.locator(".cb-typed-list[data-kind='desc'] .cb-typed-item:visible").count() == 0
    _fill(row, "body", 1, "First body")
    _fill(row, "body", 2, "Second body")
    for n in (1, 2, 3):
        _fill(row, "head", n, f"Head {n}")
    entries = dict(_form_entries(page))
    assert entries["camp_0_ad_0_text_mode"] == "typed"
    assert entries["camp_0_ad_0_tbody1"] == "First body" and entries["camp_0_ad_0_tbody2"] == "Second body"
    assert [entries[f"camp_0_ad_0_thead{n}"] for n in (1, 2, 3)] == ["Head 1", "Head 2", "Head 3"]
    assert row.locator(".cb-typed-count[data-kind='head']").inner_text() == "3 / 5"
    assert row.locator(".cb-typed-count[data-kind='desc']").inner_text() == "0 / 5"


def test_switching_to_library_keeps_typed_values_but_sends_none(page):
    _open_first(page, "ad")
    _backend(page, "api")
    row = _row(page)
    _type_mode(row)
    _fill(row, "body", 1, "Kept body")
    _fill(row, "head", 1, "Kept head")
    row.locator(".cb-text-mode [data-mode='library']").click()
    names = {k for k, _ in _form_entries(page)}
    assert not [k for k in names if re.search(r"_(t(body|head|desc)\d|tname|text_mode)$", k)], names
    assert row.locator(".cb-adtitle-search").is_visible()
    _type_mode(row)
    assert _values(row, "body") == ["Kept body"] and _values(row, "head") == ["Kept head"]


def test_plus_link_stops_at_five_and_cross_clears_a_line(page):
    _open_first(page, "ad")
    _backend(page, "api")
    row = _row(page)
    _type_mode(row)
    for n in range(1, 6):
        _fill(row, "head", n, f"H{n}")
    add = row.locator(".cb-typed-list[data-kind='head'] .cb-typed-add")
    assert not add.is_visible(), "a 6th headline can't be added"
    assert row.locator(".cb-typed-list[data-kind='head'] .cb-typed-input").count() == 5
    row.locator(".cb-typed-list[data-kind='head'] .cb-typed-item[data-n='2'] .cb-typed-x").click()
    assert _values(row, "head") == ["H1", "H3", "H4", "H5"]
    assert row.locator(".cb-typed-list[data-kind='head'] .cb-typed-item:visible").count() == 4
    assert add.is_visible() and row.locator(".cb-typed-count[data-kind='head']").inner_text() == "4 / 5"


def test_text_name_autofills_until_edited(page):
    _open_first(page, "ad")
    _backend(page, "api")
    row = _row(page)
    _type_mode(row)
    name = row.locator(".cb-typed-name")
    _fill(row, "body", 1, "Buscas una segunda oportunidad hoy mismo")
    assert name.input_value() == "Buscas una segunda oportunidad"
    note = row.locator("[data-typed-name-note]").inner_text()
    assert note.startswith('Used in the ad name: "') and "Buscas una segunda oportunidad" in note
    name.fill("My promo")
    _fill(row, "body", 1, "Another text entirely")
    assert name.input_value() == "My promo"
    name.fill("")
    _fill(row, "body", 1, "Back to auto")
    assert name.input_value() == "Back to auto"


def test_duplicate_ad_copies_typed_texts(page):
    _open_first(page, "ad")
    _backend(page, "api")
    row = _row(page)
    _type_mode(row)
    _fill(row, "body", 1, "Body one")
    _fill(row, "head", 1, "H1")
    _fill(row, "head", 2, "H2")
    _fill(row, "desc", 1, "D1")
    row.locator(".cb-typed-name").fill("Own name")
    row.locator(".cb-dup-ad-btn").click()
    page.wait_for_timeout(150)
    copy = _row(page, 1)
    assert copy.evaluate("r => cbTextMode(r)") == "typed"
    assert _values(copy, "body") == ["Body one"]
    # The copy is Ad 2: its own headline/description fields are copied but hidden and not sent (Ad 1 sets them).
    own = copy.evaluate("""r => Array.from(r.querySelectorAll('.cb-typed-own .cb-typed-input')).map(
      i => [i.value, i.disabled]).filter(([v]) => v)""")
    assert own == [["H1", True], ["H2", True], ["D1", True]]
    assert _values(copy, "head") == [] and _values(copy, "desc") == []
    assert copy.locator(".cb-typed-name").input_value() == "Own name"
    assert copy.locator(".cb-typed-name").get_attribute("data-auto") == "0"
    entries = dict(_form_entries(page))
    assert entries["camp_0_ad_1_text_mode"] == "typed" and entries["camp_0_ad_1_tbody1"] == "Body one"
    assert not [k for k in entries if k.startswith("camp_0_ad_1_t") and ("head" in k or "desc" in k)], entries


def test_rpa_backend_disables_type_mode_with_a_reason(page):
    _open_first(page, "ad")
    _backend(page, "rpa")
    btn = _row(page).locator(".cb-text-mode [data-mode='typed']")
    assert btn.is_disabled()
    assert "API backend only" in btn.get_attribute("title")
    _backend(page, "api")
    assert btn.is_enabled()


def test_a_typed_ad_on_rpa_can_go_back_to_library(page):
    _open_first(page, "ad")
    _backend(page, "api")
    row = _row(page)
    _type_mode(row)
    _backend(page, "rpa")
    assert row.locator(".cb-text-mode [data-mode='typed']").is_enabled(), "the current mode stays readable"
    row.locator(".cb-text-mode [data-mode='library']").click()
    assert row.get_attribute("data-text-mode") == "library"
    _backend(page, "rpa")
    assert row.locator(".cb-text-mode [data-mode='typed']").is_disabled()


def test_ads_2_plus_show_inherited_headlines_from_a_typed_ad_1(page):
    _open_first(page, "ad")
    _backend(page, "api")
    one = _row(page)
    _type_mode(one)
    _fill(one, "body", 1, "Body one")
    for n, h in enumerate(["Consulta gratuita hoy", "Habla con un experto", "Respuesta en 24 h"], 1):
        _fill(one, "head", n, h)
    _fill(one, "desc", 1, "Desc one")
    _slot(page).locator(".cb-add-btn-sm").click()
    _backend(page, "api")
    two = _row(page, 1)
    _type_mode(two)
    _backend(page, "api")
    inherit = two.locator("[data-typed-inherit]")
    assert inherit.is_visible()
    assert inherit.inner_text() == ("From Ad 1: Consulta gratuita hoy · Habla con un experto · Respuesta en 24 h. "
                                    "Descriptions: Desc one")
    assert not two.locator(".cb-typed-list[data-kind='head']").is_visible()
    assert not two.locator(".cb-typed-list[data-kind='desc']").is_visible()
    assert two.locator(".cb-typed-list[data-kind='body']").is_visible()
    assert not one.locator("[data-typed-inherit]").is_visible()


def test_preview_shows_the_first_typed_text_and_headline(page):
    _open_first(page, "ad")
    _backend(page, "api")
    row = _row(page)
    _type_mode(row)
    _fill(row, "body", 1, "Preview body")
    _fill(row, "head", 1, "Preview head")
    page.wait_for_timeout(400)          # previews redraw 180 ms after an input
    bodies = page.evaluate("() => Array.from(document.querySelectorAll('.cbp-body')).map(e => e.textContent)")
    heads = page.evaluate("() => Array.from(document.querySelectorAll('.cbp-headline')).map(e => e.textContent)")
    assert "Preview body" in bodies and "Preview head" in heads, (bodies, heads)


def test_a_server_text_error_lands_on_the_typed_lists(page):
    _open_first(page, "ad")
    _backend(page, "api")
    row = _row(page)
    _type_mode(row)
    _fill(row, "head", 1, "H")
    page.evaluate("""() => cbMarkFields(document.querySelector('.cbd-host .cb-slot:not([hidden])'),
                                       ['Ad 1: headline 1 is 300 characters long, the limit is 255'])""")
    assert row.locator(".cb-typed-list[data-kind='head'] .cb-typed-input").first.get_attribute("aria-invalid") == "true"


# ───────────────────────── drafts: reload and the lazy builder ─────────────────────────

pw_sync = pytest.importorskip("playwright.sync_api")


def _fill_typed_campaign(p):
    """First card of the page: Type mode with 2 texts, 3 headlines and an own Text name."""
    p.evaluate("""() => {
      const row = document.querySelector('.cb-slot .cb-ad-row');
      row.querySelector('.cb-text-mode-val').value = 'typed';
      cbApplyTextMode(row);
      const set = (suffix, v) => { row.querySelector('[name$="_' + suffix + '"]').value = v; };
      set('tbody1', 'Body one'); set('tbody2', 'Body two');
      set('thead1', 'H1'); set('thead2', 'H2'); set('thead3', 'H3');
      set('tname', 'Saved name');
      row.querySelector('.cb-typed-name').dataset.auto = '0';
      cbSyncTypedRows(row, true);
      row.closest('form').dispatchEvent(new Event('input', {bubbles: true}));
      cbKeep.save();
    }""")


def _typed_state(p):
    return p.evaluate("""() => {
      cbEditors.mount(document.querySelector('.cb-slot'));
      const row = document.querySelector('.cb-slot .cb-ad-row');
      return {mode: cbTextMode(row), dataMode: row.dataset.textMode, body: cbTypedValues(row, 'body'),
              head: cbTypedValues(row, 'head'), name: row.querySelector('.cb-typed-name').value,
              auto: row.querySelector('.cb-typed-name').dataset.auto,
              bodyOn: !row.querySelector('[name$="_tbody1"]').disabled,
              shownHeads: row.querySelectorAll('.cb-typed-list[data-kind="head"] .cb-typed-item:not([hidden])').length};
    }""")


def test_type_mode_saves_and_restores_after_reload(browser, tmp_path, monkeypatch):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    from test_acl1681_server_drafts import Profile
    from test_builder_per_account import _render
    from test_drawer_review_browser import add

    prof = Profile(browser, "http://127.0.0.1:8000", _render({"Demo": [], "Other": []}))
    try:
        p = prof.open()
        add(p)
        _fill_typed_campaign(p)
        stored = json.loads(p.evaluate("localStorage.getItem('acl.builder.v2')"))
        fields = next(iter(stored["forms"].values()))["campaigns"][0]["fields"]
        assert fields["ad_0_text_mode"] == "typed" and fields["ad_0_thead3"] == "H3"
        assert "ad_0_tbody3" not in fields and "ad_0_tdesc1" not in fields, "empty Type fields are not stored"
        p.reload()
        p.wait_for_function("window.cbSrv && cbSrv.ready()", polling=100)
        p.wait_for_function("document.querySelectorAll('.cb-slot').length > 0")
        st = _typed_state(p)
        assert st == {"mode": "typed", "dataMode": "typed", "body": ["Body one", "Body two"],
                      "head": ["H1", "H2", "H3"], "name": "Saved name", "auto": "0", "bodyOn": True,
                      "shownHeads": 3}
        assert not prof.errors, prof.errors
    finally:
        prof.close()


def test_type_mode_survives_the_lazy_builder(browser, tmp_path, monkeypatch):
    """A country built on first open (`data-lazy-builder`): mode and values are back after hydration."""
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    from test_acl2672_lazy_builder_browser import Profile, _build, _campaigns_on_server, _two_countries, _until

    seed = Profile(browser, _two_countries(), eager=["mexico", "chile"])
    try:
        p = seed.open()
        _build(p, "mexico", "Demo", "Gold")
        p.evaluate("""() => {
          const f = Array.from(document.querySelectorAll('form.open-account-form'))
            .find(x => x.querySelector('[name="account_label"]').value === 'Demo');
          const row = f.querySelector('.cb-slot .cb-ad-row');
          row.querySelector('.cb-text-mode-val').value = 'typed';
          cbApplyTextMode(row);
          row.querySelector('[name$="_tbody1"]').value = 'Lazy body';
          row.querySelector('[name$="_thead1"]').value = 'Lazy H1';
          row.querySelector('[name$="_thead2"]').value = 'Lazy H2';
          f.dispatchEvent(new Event('input', {bubbles: true}));
          cbKeep.save();
        }""")
        _until(lambda: "Lazy H2" in json.dumps(__import__("src.web.builder_drafts", fromlist=["load"]).load()), p)
        assert sum(len(v) for v in _campaigns_on_server().values()) == 1
        assert not seed.errors, seed.errors
    finally:
        seed.close()

    fresh = Profile(browser, _two_countries(), eager=[])
    try:
        # The page builds a country with saved drafts by itself: listen from the very start.
        fresh.ctx.add_init_script("""window.__hydrated = [];
          document.addEventListener('acl:builder-hydrated', e => { window.__hydrated.push(e.detail.country); });""")
        q = fresh.open()
        assert q.evaluate("() => !!document.querySelector('[data-lazy-builder]')"), "the builder is lazy"
        q.evaluate("cid => aclBuilderLazy.ensure(cid)", "mexico")
        q.wait_for_function("window.__hydrated.indexOf('mexico') !== -1", timeout=10000)
        q.wait_for_function("""() => Array.from(document.querySelectorAll('form.open-account-form .cb-ad-row'))
          .some(r => r.querySelector('[name$="_thead2"]') && r.querySelector('[name$="_thead2"]').value === 'Lazy H2')""",
                            timeout=10000)
        st = q.evaluate("""() => {
          const row = Array.from(document.querySelectorAll('form.open-account-form .cb-ad-row'))
            .find(r => r.querySelector('[name$="_thead2"]').value === 'Lazy H2');
          return {mode: cbTextMode(row), dataMode: row.dataset.textMode, body: cbTypedValues(row, 'body'),
                  head: cbTypedValues(row, 'head'), on: !row.querySelector('[name$="_thead1"]').disabled,
                  libHidden: getComputedStyle(row.querySelector('.cb-adtitle-sel-wrap')).display === 'none'};
        }""")
        assert st == {"mode": "typed", "dataMode": "typed", "body": ["Lazy body"], "head": ["Lazy H1", "Lazy H2"],
                      "on": True, "libHidden": True}
        assert not fresh.errors, fresh.errors
    finally:
        fresh.close()


def test_the_typed_field_names_never_end_like_the_library_ones():
    """`auditInput`/`syncHost` read `[name$="_copy"]`, `_copy2..5`, `_creative_file`, `_cta`, `_form_id`."""
    tpl = (Path(__file__).resolve().parents[1] / "src/web/templates/report.html").read_text(encoding="utf-8")
    for suffix in ("tbody", "thead", "tdesc"):
        assert f"k.field + n" in tpl and f"field: '{suffix}'" in tpl
    for name in ("tbody1", "thead5", "tdesc3", "tname", "text_mode"):
        assert not re.search(r"_(copy[2-5]?|creative_file|cta|form_id)$", "camp_0_ad_0_" + name)


PLACEMENT_CASES = [
    ("", False),
    ({"mode": "advantage_plus"}, False),
    ({"mode": "manual", "facebook_positions": ["feed"], "instagram_positions": ["stream"]}, True),
    ({"mode": "manual", "facebook_positions": ["story"], "instagram_positions": ["story", "reels"]}, True),
    ({"mode": "manual", "facebook_positions": ["feed", "story"], "instagram_positions": []}, False),
]


def test_page_placement_helper_matches_the_creator_groups(page):
    """ACL-3080: `placement_one_group` of the Check plan input (Q3 BC-2) - same groups as `rule_positions`."""
    from src.fb_api import creator as cr

    raws = [c if isinstance(c, str) else json.dumps(c) for c, _o in PLACEMENT_CASES]
    got = page.evaluate("rs => rs.map(r => cbPlacementOneGroup(r))", raws)
    assert got == [o for _c, o in PLACEMENT_CASES]
    for c, one_group in PLACEMENT_CASES:
        if isinstance(c, dict) and c["mode"] == "manual":
            feed, vert = cr.CampaignCreator.rule_positions(c)
            assert (not feed or not vert) is one_group, c


def test_page_placement_auto_helper_matches_the_creator(page):
    """ACL-3047: `placement_auto` only for Advantage+; empty / broken = the legacy full manual list."""
    from src.fb_api import creator as cr

    cases = [("", False), ("not json", False), (json.dumps({"mode": "advantage_plus"}), True),
             (json.dumps({"mode": "manual", "facebook_positions": ["feed"], "instagram_positions": []}), False)]
    got = page.evaluate("rs => rs.map(r => cbPlacementAuto(r))", [r for r, _ in cases])
    assert got == [o for _r, o in cases]
    assert not cr.placement_targeting({"mode": "advantage_plus"})
    assert cr.placement_targeting(None), "no selection is the legacy full list, not Advantage+"


def test_ad_2_name_and_form_ignore_its_hidden_own_headlines(page):
    """Review (silent-failure-hunter, 2026-12-06): a duplicated Ad 2 without a primary text must not take its
    hidden headline for the ad name, and must not send it."""
    _open_first(page, "ad")
    _backend(page, "api")
    row = _row(page)
    _type_mode(row)
    _fill(row, "body", 1, "Body one")
    _fill(row, "head", 1, "Hidden headline")
    row.locator(".cb-dup-ad-btn").click()
    page.wait_for_timeout(150)
    two = _row(page, 1)
    two.locator(".cb-typed-list[data-kind='body'] .cb-typed-item[data-n='1'] .cb-typed-input").fill("")
    page.wait_for_timeout(150)
    assert two.locator(".cb-typed-name").input_value() == ""
    assert "Hidden headline" not in two.locator("[data-typed-name-note]").inner_text()
    entries = dict(_form_entries(page))
    assert "Hidden headline" not in [v for k, v in entries.items() if k.startswith("camp_0_ad_1_")]
    # A direct call without the Ad 1 row still knows Ad 1 (no flicker of the hidden lists).
    two.evaluate("r => cbSyncTypedRows(r, true)")
    assert two.get_attribute("data-typed-shared") == "1"
    assert not two.locator(".cb-typed-list[data-kind='head']").is_visible()
