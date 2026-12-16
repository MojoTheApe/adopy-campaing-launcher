"""ACL-3115: «From library» and «Save to library» in Type mode, in the real builder drawer (offline Chromium).

`/api/ad-text-sets` is a fake in-memory server in this test; every other request gets the shared
fixture's empty answer. Page errors fail every test (fixture `page`).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_acl3080_typed_texts_browser import (  # noqa: E402
    _backend, _fill, _form_entries, _row, _type_mode, _values)
from test_builder_duplicate_buttons import _open_first, _slot, browser, page  # noqa: E402,F401
from test_drawer_review_browser import add  # noqa: E402

LIB_OK = {"connected": True, "ok": True, "error": "", "synced_at": "2026-12-12 10:00:00 UTC"}


class FakeSets:
    """The text set server: GET lists, POST add/delete/restore. Requests can be held and released later."""

    def __init__(self, p, sets=None, scope="team", library=None):
        self.sets = list(sets or [])
        self.removed: dict = {}
        self.scope, self.library = scope, library or dict(LIB_OK)
        self.gets = 0
        self.posts: list[dict] = []
        self.get_status = 200
        self.hold_get = self.hold_post = False
        self.post_error = ""
        self.post_abort = False
        self.held: list = []
        p.route("**/api/ad-text-sets*", self.handle)    # after the fixture's route: this one wins

    def listing(self):
        return {"ok": True, "sets": json.loads(json.dumps(self.sets)), "library": self.library, "scope": self.scope}

    def handle(self, route):
        req = route.request
        if req.method == "GET":
            self.gets += 1
            if self.get_status != 200:
                route.fulfill(status=self.get_status, json={"ok": False, "error": "Text sets are down for a test."})
            elif self.hold_get:
                self.held.append((route, self.listing()))
            else:
                route.fulfill(json=self.listing())
            return
        body = json.loads(req.post_data or "{}")
        self.posts.append(body)
        if self.post_abort:
            route.abort()
        elif self.post_error:
            route.fulfill(status=400, json={"ok": False, "error": self.post_error})
        elif self.hold_post:
            self.held.append((route, body))
        else:
            route.fulfill(json=self.apply(body))

    def apply(self, body):
        name = body["name"]
        if body["action"] == "add":
            rec = {"name": name, "bodies": body["bodies"], "headlines": body["headlines"],
                   "descriptions": body["descriptions"], "added_by": "Synthetic buyer", "added_at": "now"}
            same = next((s for s in self.sets if s["name"].lower() == name.lower()), None)
            if same:
                return {"ok": True, "set": same, "already": True, "scope": self.scope}
            self.sets.append(rec)
            return {"ok": True, "set": rec, "already": False, "scope": self.scope}
        if body["action"] == "delete":
            rec = next(s for s in self.sets if s["name"] == name)
            self.sets.remove(rec)
            self.removed[name] = rec
            return {"ok": True, "removed": name, "scope": self.scope}
        rec = self.removed.pop(name)
        self.sets.append(rec)
        return {"ok": True, "set": rec, "already": False, "scope": self.scope}

    def release(self):
        held, self.held = self.held, []
        for route, data in held:
            route.fulfill(json=self.apply(data) if "action" in data else data)


SET_A = {"name": "Spring set", "bodies": ["Spring body one", "Spring body two"], "headlines": ["Spring head"],
         "descriptions": ["Spring desc"], "added_by": "Synthetic buyer", "added_at": "x"}


AD_COPY = [{"ad_title": "Promo lib", "headline": "Library headline", "body": "Library body",
            "description": "Library description", "asset": "", "language": ""}]


def _serve_ad_copy(p):
    """The ad-text library (`/api/ad-copy`) answers one record; the page reloads it now."""
    p.route("**/api/ad-copy*", lambda r: r.fulfill(json={"rows": AD_COPY}))
    with p.expect_response("**/api/ad-copy*"):
        p.evaluate("document.dispatchEvent(new CustomEvent('acl:adtextschange'))")


def _pick_library(row, title):
    box = row.locator(".cb-adtitle-search")
    box.click()
    box.fill(title[:5])
    opt = row.locator(f".cb-adtitle-sel-wrap .cb-sel-opt[data-val='{title}']")
    opt.wait_for(state="visible")
    opt.evaluate("e => e.dispatchEvent(new MouseEvent('mousedown', {bubbles: true, cancelable: true}))")


def _typed_row(p, n=0):
    _open_first(p, "ad")
    _backend(p, "api")
    row = _row(p, n)
    _type_mode(row)
    return row


def _line(row):
    return row.locator(".cb-tset-line")


def _open_list(row):
    row.locator(".cb-tset-search").click()
    dd = row.locator(".cb-tset-dd")
    dd.wait_for(state="visible")
    return dd


def _pick(row, name):
    dd = _open_list(row)
    dd.locator("[data-tset-i]", has_text=name).first.wait_for()
    dd.locator("[data-tset-i]", has_text=name).first.dispatch_event("mousedown")


def _until(p, cond, ms=5000):
    waited = 0
    while not cond() and waited < ms:
        p.wait_for_timeout(50)
        waited += 50
    assert cond()


# ───────────────────────── Save ─────────────────────────

def test_save_typed_set_and_pick_it_in_another_ad(page):
    srv = FakeSets(page)
    row = _typed_row(page)
    _fill(row, "body", 1, "Body one")
    _fill(row, "body", 2, "Body two")
    _fill(row, "head", 1, "Head one")
    _fill(row, "head", 2, "Head two")
    _fill(row, "desc", 1, "Desc one")
    row.locator(".cb-tset-save").click()
    _until(page, lambda: _line(row).inner_text() == "Saved for the team as “Body one”.")
    assert srv.posts == [{"action": "add", "name": "Body one", "bodies": ["Body one", "Body two"],
                          "headlines": ["Head one", "Head two"], "descriptions": ["Desc one"]}]
    before = {k: _values(row, k) for k in ("body", "head", "desc")}
    add(page)                                          # a second campaign
    page.locator(".cbd-camp-row").nth(1).click()
    page.locator(".cbd-seg [data-level='ad']").click()
    other = _row(page)
    assert other.evaluate("r => r.closest('.cb-slot') !== null") and _values(other, "body") == []
    _type_mode(other)
    _pick(other, "Body one")
    assert {k: _values(other, k) for k in ("body", "head", "desc")} == before
    assert other.locator(".cb-typed-name").input_value() == "Body one"
    assert other.locator(".cb-typed-name").get_attribute("data-auto") == "1"   # equals the automatic name
    assert not other.locator(".cb-tset-dd").is_visible()
    assert other.locator(".cb-tset-search").input_value() == ""


def test_picking_a_named_set_keeps_its_name_as_typed(page):
    FakeSets(page, [SET_A])
    row = _typed_row(page)
    page.evaluate("""() => { window.__inputs = [];
      document.addEventListener('input', e => { if (e.target.name) window.__inputs.push(e.target.name); }); }""")
    _pick(row, "Spring set")
    # One bubbling input from the card: cbKeep saves the draft, preview and Check plan refresh.
    assert page.evaluate("window.__inputs") == ["camp_0_ad_0_tbody1"]
    assert _values(row, "body") == SET_A["bodies"] and _values(row, "head") == SET_A["headlines"]
    assert _values(row, "desc") == SET_A["descriptions"]
    assert row.locator(".cb-typed-name").input_value() == "Spring set"
    assert row.locator(".cb-typed-name").get_attribute("data-auto") == "0"
    entries = dict(_form_entries(page))
    assert entries["camp_0_ad_0_tbody2"] == "Spring body two" and entries["camp_0_ad_0_tname"] == "Spring set"


def test_saved_only_on_this_computer_message_when_not_connected(page):
    FakeSets(page, scope="local")
    row = _typed_row(page)
    _fill(row, "body", 1, "Local body")
    row.locator(".cb-tset-save").click()
    _until(page, lambda: _line(row).inner_text().startswith("Saved only on this computer"))
    assert _line(row).inner_text() == ("Saved only on this computer as “Local body”; "
                                       "it is shared when the team library is connected.")


def test_save_error_is_shown_and_the_button_comes_back(page):
    srv = FakeSets(page)
    row = _typed_row(page)
    _fill(row, "body", 1, "Body one")
    srv.post_error = "The name “Body one” is already taken by another set. Change the Text name."
    row.locator(".cb-tset-save").click()
    _until(page, lambda: "already taken" in _line(row).inner_text())
    assert row.locator(".cb-tset-save").is_enabled()
    assert _values(row, "body") == ["Body one"]
    srv.post_error, srv.post_abort = "", True
    row.locator(".cb-tset-save").click()
    _until(page, lambda: _line(row).inner_text().startswith("Could not reach the dashboard"))
    assert _line(row).inner_text().endswith("Nothing was saved.")
    assert row.locator(".cb-tset-save").is_enabled()
    assert _values(row, "body") == ["Body one"]


def test_empty_type_fields_save_nothing(page):
    srv = FakeSets(page)
    row = _typed_row(page)
    _fill(row, "desc", 1, "Only a description")
    row.locator(".cb-tset-save").click()
    assert _line(row).inner_text() == "Type a primary text or a headline first."
    assert srv.posts == []


def test_repeat_presses_send_one_request(page):
    srv = FakeSets(page)
    srv.hold_post = True
    row = _typed_row(page)
    _fill(row, "body", 1, "Body one")
    btn = row.locator(".cb-tset-save")
    btn.click()
    assert btn.is_disabled() and _line(row).inner_text() == "Saving…"
    for _ in range(2):
        btn.dispatch_event("click")
    page.wait_for_timeout(200)
    assert len(srv.posts) == 1
    srv.release()
    _until(page, lambda: btn.is_enabled())
    assert len(srv.posts) == 1 and _line(row).inner_text().startswith("Saved for the team")


def test_already_saved_on_second_save(page):
    FakeSets(page)
    row = _typed_row(page)
    _fill(row, "body", 1, "Body one")
    row.locator(".cb-tset-save").click()
    _until(page, lambda: _line(row).inner_text().startswith("Saved"))
    row.locator(".cb-tset-save").click()
    _until(page, lambda: _line(row).inner_text() == "Already in the library as “Body one”.")


# ───────────────────────── The list ─────────────────────────

def test_stale_list_response_does_not_replace_a_newer_one(page):
    srv = FakeSets(page, [SET_A])
    row = _typed_row(page)
    dd = _open_list(row)
    _until(page, lambda: dd.locator("[data-tset-i]").count() == 1)       # the cache holds the old list
    page.keyboard.press("Escape")
    srv.hold_get = True
    page.locator("body").click(position={"x": 5, "y": 5})
    _open_list(row)                                    # this answer is held with the old list
    _until(page, lambda: len(srv.held) == 1)
    page.keyboard.press("Escape")
    _fill(row, "body", 1, "New body")
    row.locator(".cb-tset-save").click()
    _until(page, lambda: _line(row).inner_text().startswith("Saved"))
    srv.release()                                      # the old answer arrives after the save
    page.wait_for_timeout(200)
    dd = _open_list(row)                               # held again: only the cache is on screen
    assert dd.locator("[data-tset-i]", has_text="New body").count() == 1
    assert dd.locator("[data-tset-i]", has_text="Spring set").count() == 1
    srv.hold_get = False
    srv.release()


def test_list_is_fetched_on_every_open_so_another_tab_sees_new_sets(page):
    srv = FakeSets(page, [SET_A])
    row = _typed_row(page)
    dd = _open_list(row)
    _until(page, lambda: dd.locator("[data-tset-i]").count() == 1)
    page.keyboard.press("Escape")
    srv.sets.append({**SET_A, "name": "From another tab", "bodies": ["Other tab body"]})
    page.locator("body").click(position={"x": 5, "y": 5})
    dd = _open_list(row)
    _until(page, lambda: dd.locator("[data-tset-i]", has_text="From another tab").count() == 1)
    assert srv.gets == 2


def test_search_filters_by_name_and_first_text(page):
    FakeSets(page, [SET_A, {**SET_A, "name": "Autumn", "bodies": ["Leaves fall"], "headlines": ["Cosy"]}])
    row = _typed_row(page)
    dd = _open_list(row)
    _until(page, lambda: dd.locator("[data-tset-i]").count() == 2)
    row.locator(".cb-tset-search").fill("leaves")
    _until(page, lambda: dd.locator("[data-tset-i]").count() == 1)
    assert "Autumn" in dd.locator("[data-tset-i]").first.inner_text()
    row.locator(".cb-tset-search").fill("nothing like this")
    _until(page, lambda: dd.locator("[data-tset-i]").count() == 0)
    assert "No matching text sets" in dd.inner_text()


def test_sets_endpoint_down_keeps_library_search_and_type_mode_working(page):
    srv = FakeSets(page)
    srv.get_status = 500
    _serve_ad_copy(page)
    row = _typed_row(page)
    dd = _open_list(row)
    _until(page, lambda: "Text sets are down for a test." in dd.inner_text())
    page.keyboard.press("Escape")
    _fill(row, "body", 1, "Still typing")
    assert _values(row, "body") == ["Still typing"]
    row.locator(".cb-tset-save").click()
    _until(page, lambda: _line(row).inner_text().startswith("Saved for the team"))
    # R7: the Primary text 1 library search still lists /api/ad-copy records after the sets answered 500.
    row.locator(".cb-text-mode [data-mode='library']").click()
    _pick_library(row, "Promo lib")
    assert row.locator("input[name$='_ad_0_copy']").input_value() == "Promo lib"
    assert srv.gets >= 1 and srv.get_status == 500


def test_offline_team_library_warning_line_in_the_list(page):
    lib = {"connected": True, "ok": False, "error": "GitHub is unreachable: timed out.",
           "synced_at": "2026-12-11 09:00:00 UTC"}
    FakeSets(page, [SET_A], library=lib)
    row = _typed_row(page)
    dd = _open_list(row)
    _until(page, lambda: dd.locator("[data-tset-i]").count() == 1)
    assert ("Team library not refreshed: GitHub is unreachable: timed out. "
            "Showing the copy from 2026-12-11 09:00:00 UTC.") in dd.inner_text()


def test_set_list_is_fully_visible_in_the_drawer(page):
    many = [{**SET_A, "name": f"Set {i:02d}", "bodies": [f"Body {i}"]} for i in range(12)]
    FakeSets(page, many)
    row = _typed_row(page)
    dd = _open_list(row)
    _until(page, lambda: dd.locator("[data-tset-i]").count() == 12)
    assert dd.evaluate("e => getComputedStyle(e).position") == "static"
    last = dd.locator("[data-tset-i]").last
    last.scroll_into_view_if_needed()
    # Every scrolling box around the item (the list itself and the drawer column) shows it whole.
    clipped = last.evaluate("""e => {
      const r = e.getBoundingClientRect(), out = [];
      for (let p = e.parentElement; p; p = p.parentElement) {
        const st = getComputedStyle(p);
        if (!/(auto|scroll|hidden)/.test(st.overflowY)) continue;
        const b = p.getBoundingClientRect();
        if (r.top < b.top - 1 || r.bottom > b.bottom + 1) out.push(p.className);
      }
      return r.height > 0 && r.bottom <= innerHeight + 1 ? out : ['viewport'];
    }""")
    assert clipped == [], clipped
    last.click()                                       # a real click: hit-testing reaches the last set
    assert _values(row, "body") == ["Body 11"]


# ───────────────────────── Picking ─────────────────────────

def test_picking_a_set_replaces_fields_and_sets_the_name(page):
    FakeSets(page, [SET_A])
    row = _typed_row(page)
    for n in range(1, 5):
        _fill(row, "body", n, f"Old {n}")
    _pick(row, "Spring set")
    assert _values(row, "body") == SET_A["bodies"]
    lst = row.locator(".cb-typed-list[data-kind='body']")
    assert lst.locator(".cb-typed-item:visible").count() == 2
    assert row.locator(".cb-typed-count[data-kind='body']").inner_text() == "2 / 5"


def test_pick_on_ad_2_copies_only_primary_texts(page):
    FakeSets(page, [SET_A])
    row = _typed_row(page)
    _fill(row, "body", 1, "Ad 1 body")
    _fill(row, "head", 1, "Ad 1 head")
    row.locator(".cb-dup-ad-btn").click()
    page.wait_for_timeout(150)
    two = _row(page, 1)
    assert two.get_attribute("data-typed-shared") == "1"
    for kind in ("head", "desc"):
        two.locator(f".cb-typed-list[data-kind='{kind}'] .cb-typed-input").evaluate_all(
            "els => els.forEach(e => { e.value = ''; })")
    _pick(two, "Spring set")
    assert _values(two, "body") == SET_A["bodies"]
    hidden = two.evaluate("""r => Array.from(r.querySelectorAll('[name*="_thead"], [name*="_tdesc"]'))
                                .map(e => e.value).filter(Boolean)""")
    assert hidden == []
    assert _line(two).inner_text() == "Headlines come from Ad 1; the set's headlines were not copied."
    assert _values(row, "head") == ["Ad 1 head"]


def test_save_on_ad_2_saves_ad_1_headlines(page):
    srv = FakeSets(page)
    row = _typed_row(page)
    _fill(row, "body", 1, "Ad 1 body")
    _fill(row, "head", 1, "Ad 1 head")
    _fill(row, "desc", 1, "Ad 1 desc")
    row.locator(".cb-dup-ad-btn").click()
    page.wait_for_timeout(150)
    two = _row(page, 1)
    two.locator(".cb-typed-list[data-kind='body'] .cb-typed-item[data-n='1'] .cb-typed-input").fill("Ad 2 body")
    two.locator(".cb-tset-save").click()
    _until(page, lambda: len(srv.posts) == 1)
    assert srv.posts[0]["bodies"] == ["Ad 2 body"]
    assert srv.posts[0]["headlines"] == ["Ad 1 head"] and srv.posts[0]["descriptions"] == ["Ad 1 desc"]


def test_save_on_ad_2_after_a_library_ad_1_saves_the_library_headline(page):
    """Q2a/D6: Ad 1 in Library mode gives its record's headline and description to Ad 2's saved set."""
    srv = FakeSets(page)
    _open_first(page, "ad")
    _backend(page, "api")
    _serve_ad_copy(page)
    one = _row(page)
    _pick_library(one, "Promo lib")
    _slot(page).locator(".cb-add-btn-sm").click()
    _backend(page, "api")
    two = _row(page, 1)
    _type_mode(two)
    _backend(page, "api")
    assert two.get_attribute("data-typed-shared") == "1"
    _fill(two, "body", 1, "Ad 2 body")
    two.locator(".cb-tset-save").click()
    _until(page, lambda: len(srv.posts) == 1)
    assert srv.posts[0]["bodies"] == ["Ad 2 body"]
    assert srv.posts[0]["headlines"] == ["Library headline"]
    assert srv.posts[0]["descriptions"] == ["Library description"]


def test_result_after_the_ad_was_removed_does_not_throw(page):
    srv = FakeSets(page)
    srv.hold_post = True
    row = _typed_row(page)
    _fill(row, "body", 1, "Body one")
    row.locator(".cb-dup-ad-btn").click()
    page.wait_for_timeout(150)
    two = _row(page, 1)
    two.locator(".cb-tset-save").click()
    _until(page, lambda: len(srv.held) == 1)
    page.evaluate("""() => { const rows = document.querySelectorAll('.cbd-host .cb-slot:not([hidden]) .cb-ad-row');
                             rows[1].remove(); }""")
    srv.release()
    page.wait_for_timeout(300)        # the fixture fails the test on any page error
    assert _line(row).inner_text() == ""                       # the answer did not land on Ad 1
    assert row.locator(".cb-tset-save").is_enabled()


def test_new_controls_add_nothing_to_the_form_or_the_draft(page):
    FakeSets(page, [SET_A])
    row = _typed_row(page)
    before = {k for k, _ in _form_entries(page)}
    _pick(row, "Spring set")
    row.locator(".cb-tset-search").fill("spr")
    row.locator(".cb-tset-save").click()
    _until(page, lambda: _line(row).inner_text().startswith(("Saved", "Already")))
    names = {k for k, _ in _form_entries(page)}
    assert names == before, names ^ before             # the same phase-1 keys, only their values changed
    assert dict(_form_entries(page))["camp_0_ad_0_tbody2"] == "Spring body two"
    assert not [k for k in names if "tset" in k]
    data = _slot(page).evaluate("s => cbKeep.readSlot(s)")
    assert not [k for k in list(data["fields"]) + list(data.get("shown", {})) if "tset" in k]
    assert row.locator(".cb-tset [name], .cb-tset-save[name], .cb-tset-line [name]").count() == 0


def test_a_library_card_draft_is_unchanged_by_the_new_controls(page):
    FakeSets(page)
    _open_first(page, "ad")
    _backend(page, "api")
    # add() assigns asset directly; finish its derived name before the baseline.
    _slot(page).evaluate("s => cbUpdateName(s)")
    before = _slot(page).evaluate("s => cbKeep.readSlot(s)")
    _row(page).locator(".cb-tset-search").evaluate("e => e.dispatchEvent(new Event('input', {bubbles: true}))")
    assert _slot(page).evaluate("s => cbKeep.readSlot(s)") == before


def test_draft_restores_a_picked_set(page):
    FakeSets(page, [SET_A])
    row = _typed_row(page)
    _pick(row, "Spring set")
    saved = _slot(page).evaluate("s => cbKeep.readSlot(s)")
    row.locator(".cb-text-mode [data-mode='library']").click()
    for n in (1, 2):
        row.locator(f".cb-typed-list[data-kind='body'] .cb-typed-item[data-n='{n}'] .cb-typed-input").evaluate(
            "e => { e.value = ''; }")
    _slot(page).evaluate("(s, d) => cbKeep.writeSlot(s, d)", saved)
    page.wait_for_timeout(100)
    assert row.get_attribute("data-text-mode") == "typed"
    assert _values(row, "body") == SET_A["bodies"]
    assert row.locator(".cb-typed-name").input_value() == "Spring set"


def test_remove_and_undo_in_the_picker(page):
    srv = FakeSets(page, [SET_A])
    row = _typed_row(page)
    dd = _open_list(row)
    _until(page, lambda: dd.locator("[data-tset-del]").count() == 1)
    assert dd.locator("[data-tset-del]").get_attribute("aria-label") == "Remove set Spring set"
    dd.locator("[data-tset-del]").dispatch_event("mousedown")
    _until(page, lambda: _line(row).inner_text().startswith("Removed “Spring set” for the team."))
    assert srv.sets == [] and srv.posts[-1] == {"action": "delete", "name": "Spring set"}
    _until(page, lambda: dd.locator("[data-tset-i]").count() == 0)
    _line(row).locator(".cb-tset-undo").click()
    _until(page, lambda: _line(row).inner_text() == "Restored “Spring set”.")
    assert [s["name"] for s in srv.sets] == ["Spring set"]
    dd = _open_list(row)
    _until(page, lambda: dd.locator("[data-tset-i]").count() == 1)


def test_team_shared_text_is_shown_as_text_never_as_html(page):
    evil = '<img src=x onerror="window.__x=1">"'
    lib = {"connected": True, "ok": False, "error": "<b>down</b>", "synced_at": "<i>then</i>"}
    srv = FakeSets(page, [{**SET_A, "name": evil, "bodies": ["<b>bold</b> body"]}], library=lib)
    row = _typed_row(page)
    dd = _open_list(row)
    _until(page, lambda: dd.locator("[data-tset-i]").count() == 1)
    assert evil in dd.inner_text() and "<b>bold</b> body" in dd.inner_text()
    assert "Team library not refreshed: <b>down</b>. Showing the copy from <i>then</i>." in dd.inner_text()
    assert dd.locator("img, b, i").count() == 0
    assert dd.locator("[data-tset-del]").get_attribute("aria-label") == "Remove set " + evil
    dd.locator("[data-tset-del]").dispatch_event("mousedown")
    _until(page, lambda: _line(row).locator(".cb-tset-undo").count() == 1)
    _line(row).locator(".cb-tset-undo").click()
    _until(page, lambda: srv.posts[-1] == {"action": "restore", "name": evil})
    assert page.evaluate("window.__x") is None


def test_a_second_cross_while_removing_sends_one_request_and_keeps_undo(page):
    srv = FakeSets(page, [SET_A])
    row = _typed_row(page)
    dd = _open_list(row)
    _until(page, lambda: dd.locator("[data-tset-del]").count() == 1)
    srv.hold_post = True
    dd.locator("[data-tset-del]").dispatch_event("mousedown")
    _until(page, lambda: len(srv.held) == 1)
    dd.locator("[data-tset-del]").dispatch_event("mousedown")
    page.wait_for_timeout(150)
    assert len(srv.posts) == 1
    srv.hold_post = False
    srv.release()
    _until(page, lambda: _line(row).locator(".cb-tset-undo").count() == 1)
    assert _line(row).inner_text().startswith("Removed “Spring set” for the team.")


def test_rpa_backend_hides_the_set_controls(page):
    FakeSets(page)
    row = _typed_row(page)
    _fill(row, "body", 1, "Typed on api")
    assert row.locator(".cb-tset-search").is_visible() and row.locator(".cb-tset-save").is_visible()
    _backend(page, "rpa")
    assert row.get_attribute("data-text-mode") == "typed"      # the row stays in Type on RPA
    assert not row.locator(".cb-tset-search").is_visible()
    assert not row.locator(".cb-tset-save").is_visible()


def test_set_controls_are_hidden_in_library_mode(page):
    FakeSets(page)
    _open_first(page, "ad")
    _backend(page, "api")
    row = _row(page)
    assert not row.locator(".cb-tset-search").is_visible()
    assert not row.locator(".cb-tset-save").is_visible()


# ───────────────────────── The lazy country builder ─────────────────────────

def test_pick_and_save_work_in_a_lazily_built_builder(browser, tmp_path, monkeypatch):  # noqa: F811
    """A country built on first open (`data-lazy-builder`): the delegated handlers reach its cards."""
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    from test_acl2672_lazy_builder_browser import Profile, _build, _two_countries

    prof = Profile(browser, _two_countries())
    try:
        p = prof.open()
        srv = FakeSets(p, [SET_A])
        p.evaluate("() => { window.ACL_FB_BACKEND = 'api'; }")
        assert p.evaluate("() => !!document.querySelector('[data-lazy-builder]')"), "the builder is lazy"
        _build(p, "mexico", "Demo", "Gold")
        p.evaluate("cbEditors.select(document.querySelector('#manage-builder-mexico .cb-slot:last-child'))")
        row = p.locator("#manage-builder-mexico form.open-account-form .cb-slot:last-child .cb-ad-row").first
        row.evaluate("""r => { r.querySelector('.cb-text-mode-val').value = 'typed'; cbApplyTextMode(r);
                               cbSyncTypedRows(r, true); }""")
        assert row.get_attribute("data-text-mode") == "typed"
        row.locator(".cb-tset-search").dispatch_event("focusin")
        _until(p, lambda: row.locator(".cb-tset-dd [data-tset-i]").count() == 1)
        row.locator(".cb-tset-dd [data-tset-i]").first.dispatch_event("mousedown")
        assert row.evaluate("r => cbTypedValues(r, 'body')") == SET_A["bodies"]
        row.locator(".cb-tset-save").dispatch_event("click")
        _until(p, lambda: len(srv.posts) == 1)
        assert srv.posts[0]["name"] == "Spring set" and srv.posts[0]["bodies"] == SET_A["bodies"]
        _until(p, lambda: row.locator(".cb-tset-line").inner_text().startswith("Already in the library"))
        assert not prof.errors, prof.errors
    finally:
        prof.close()
