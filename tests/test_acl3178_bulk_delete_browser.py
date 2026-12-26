# -*- coding: utf-8 -*-
"""ACL-3178: «Remove selected (N)» in the Builder rail — the real page in offline Chromium.

The document and /builder-panel are rendered on every request from a copy of one report
passed through the real Builder filters (linked accounts, other buyers, «hidden in
builder»), so «reload → still gone» and lazy hydration prove the real server filter.
/api/builder-state is the real builder_drafts, /api/builder-hidden the real routes.
Owner defaults (ACL-3178-questions.md): publish ticks, confirmation with names, 10 s Undo,
cards of an account being built are skipped, nothing is ever sent to Meta.
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.web import app as web  # noqa: E402
from src.web import builder_drafts as bd  # noqa: E402
from src.web import builder_hidden as bh  # noqa: E402
from test_acl2672_lazy_builder import _render, _report  # noqa: E402
from test_drawer_review_browser import OFFLINE_FILES  # noqa: E402

A1, A2, A3 = "KLD_TST_901", "KLD_TST_902", "KLD_TST_903"
SERVER_PATHS = ("/api/builder-state", "/api/builder-hidden")
FORBIDDEN = ("/publish-jobs", "/publish-plan", "/api/publish-preflight", "/account-links",
             "/account-map-remove", "/api/accounts-hidden")
# The Builder's own readiness check (dry run, no Meta: app.py preview_publish) re-runs when cards change.
READINESS = ("/preview-publish",)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """Only the local Playwright driver pipe and asyncio's loopback pair; no DNS, no hosts."""
    attempts = []
    real_connect = socket.socket.connect

    def refuse(*a, **k):
        attempts.append("network attempt")
        raise AssertionError("network access attempted in an ACL-3178 test")

    def loopback_only(self, address, *a, **k):
        host = address[0] if isinstance(address, tuple) else ""
        if host not in ("127.0.0.1", "::1", "localhost"):
            refuse()
        return real_connect(self, address, *a, **k)

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket.socket, "connect", loopback_only)
    import requests
    monkeypatch.setattr(requests.sessions.Session, "request", refuse)
    yield
    assert attempts == [], "unexpected network attempt including swallowed failures"


@pytest.fixture(autouse=True)
def _local_dir(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("ACL_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("META_AD_ACCOUNT_MAP_PATH", str(cfg / "ad_account_map.csv"))
    return cfg


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=os.environ.get("ACL_BROWSER_EXECUTABLE") or None)
        yield b
        b.close()


def _base_report():
    rep = _report(["Mexico", "Chile"], 0)
    rep["countries"][0]["open_recs"] = {A1: [], A2: [], A3: []}
    rep["countries"][1]["open_recs"] = {A1: [], A3: []}
    return rep


class _Req:
    def __init__(self, body):
        self._body = body

    async def json(self):
        return self._body


_POOL = ThreadPoolExecutor(max_workers=1)


def _run(coro):
    """The real async route, on its own loop (Playwright's sync handler owns this thread)."""
    return _POOL.submit(asyncio.run, coro).result()


class Site:
    def __init__(self, browser, *, hide_mode="ok"):
        self.base = _base_report()
        self.hide_mode = hide_mode          # 'ok' | 'fail' | ('delay', seconds)
        self.requests: list[tuple[str, str]] = []
        self.errors: list[str] = []
        self.held: list = []
        self.ctx = browser.new_context()
        self.page = self.ctx.new_page()
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on("request", lambda r: self.requests.append((r.method, r.url)))
        self.page.route("**/*", self._route)

    def report(self):
        rep = deepcopy(self.base)
        web._add_linked_accounts_to_builder(rep)
        web._drop_other_buyers_builder_rows(rep)
        web._drop_builder_hidden_rows(rep)
        return rep

    def _route(self, r):
        url = urlparse(r.request.url)
        path = url.path
        if r.request.resource_type == "document":
            r.fulfill(content_type="text/html",
                      body=_render(self.report(), lazy=True, eager=web._eager_builder_ids()))
        elif r.request.resource_type == "script":
            r.fulfill(content_type="application/javascript", body="")
        elif path == "/builder-panel":
            cid = parse_qs(url.query).get("country", [""])[0]
            rep = self.report()
            country = next((c for c in rep["countries"] if web._anchor_slug(c["country"]) == cid), None)
            if country is None:
                r.fulfill(status=404, body="not in the report")
            else:
                r.fulfill(content_type="text/html", body=web._render_builder_panel(
                    country, report=rep, compare=None, account_preflight={}, draft_status={}))
        elif path == "/api/builder-state" and r.request.method == "GET":
            r.fulfill(json={"ok": True, "docs": bd.load()})
        elif path == "/api/builder-state":
            body = json.loads(r.request.post_data)
            accepted, doc = bd.save(body["name"], body["saved_at"], body["data"], body.get("base"))
            r.fulfill(json={"ok": True, "accepted": accepted, "doc": doc})
        elif path == "/api/builder-hidden" and r.request.method == "GET":
            res = _run(web.api_builder_hidden_list(country=parse_qs(url.query).get("country", [""])[0]))
            r.fulfill(status=res.status_code, content_type="application/json", body=res.body)
        elif path == "/api/builder-hidden":
            body = json.loads(r.request.post_data)
            if self.hide_mode == "fail" and body.get("action") == "hide":
                r.fulfill(status=500, json={"ok": False, "error": "disk is full"})
                return
            if isinstance(self.hide_mode, tuple) and body.get("action") == "hide":
                self.held.append((r, body))
                return
            res = _run(web.api_builder_hidden_edit(_Req(body)))
            r.fulfill(status=res.status_code, content_type="application/json", body=res.body)
        elif path == "/api/publish-preflight":
            r.fulfill(json={"accounts": []})
        else:
            r.fulfill(json={"files": OFFLINE_FILES, "texts": [], "rows": [], "profiles": [], "waiting": False})

    def release_held(self):
        for r, body in self.held:
            res = _run(web.api_builder_hidden_edit(_Req(body)))
            r.fulfill(status=res.status_code, content_type="application/json", body=res.body)
        self.held = []

    def open(self):
        self.page.goto("http://127.0.0.1:8000/")
        self.page.wait_for_function("window.cbSrv && cbSrv.ready()", polling=100)
        self.page.evaluate("cbDrawer.open()")
        return self.page

    def reload(self):
        self.page.reload()
        self.page.wait_for_function("window.cbSrv && cbSrv.ready()", polling=100)
        self.page.evaluate("cbDrawer.open()")
        return self.page

    def close(self):
        self.ctx.close()


@pytest.fixture
def make(browser):
    made: list[Site] = []

    def factory(**kw):
        site = Site(browser, **kw)
        made.append(site)
        return site

    yield factory
    for site in made:
        site.close()
    for site in made:
        assert not site.errors, site.errors


def _until(cond, page, timeout_s=10.0, what="condition"):
    deadline = time.monotonic() + timeout_s
    while not cond() and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    assert cond(), "waited for " + what


FORM_JS = """(account) => Array.from(document.querySelectorAll('form.open-account-form'))
  .find(x => x.querySelector('[name="account_label"]').value === account)"""


def _seed(page, cid, plan):
    """Build country `cid` and add cards: plan = {account: [asset, ...]}."""
    page.evaluate("cid => aclBuilderLazy.ensure(cid)", cid)
    page.wait_for_function(
        "cid => !document.getElementById('manage-builder-' + cid).hasAttribute('data-lazy-builder')", arg=cid)
    page.evaluate("""([plan]) => {
      for (const [account, assets] of Object.entries(plan)) {
        const f = (""" + FORM_JS + """)(account);
        assets.forEach((asset, i) => {
          cbAddSlot(f);
          const s = f.querySelector('.cb-slot:last-child');
          s.querySelector('[name$="_asset"]').value = asset;
          s.querySelector('[name$="_ad_0_creative_file"]').value = 'offline-' + i + '.png';
          cbUpdateName(s);
        });
        f.dispatchEvent(new Event('input', {bubbles: true}));
      }
      cbTree.paint();
    }""", [plan])
    total = sum(len(v) for v in plan.values())
    page.wait_for_function("n => document.querySelectorAll('#cbd-body .cbd-camp').length >= n", arg=total)


def _cards(page, account):
    """[id, name] of the account's cards in form order."""
    return page.evaluate("""(a) => { const f = (""" + FORM_JS + """)(a);
      return f ? Array.from(f.querySelectorAll('.cb-slot')).map(s =>
        [s.dataset.cbdId || '', s.querySelector('.cb-name-hidden').value]) : null; }""", account)


def _tick(page, account, n):
    page.evaluate("""([a, n]) => { const s = (""" + FORM_JS + """)(a).querySelectorAll('.cb-slot')[n];
      const card = document.querySelector('#cbd-body .cbd-camp[data-camp="' + CSS.escape(s.dataset.cbdId) + '"]');
      card.querySelector('.cbd-tick-box').click(); }""", [account, n])


def _remove_btn(page):
    return page.locator("#cbd-foot .cbd-remove-selected")


def _dialog(page):
    page.wait_for_selector("dialog.acl-dlg[open]")
    return page.evaluate("""() => { const d = document.querySelector('dialog.acl-dlg[open]');
      return {title: d.querySelector('.acl-dlg-title').textContent, body: d.querySelector('.acl-dlg-body').innerText,
              ok: d.querySelector('.acl-dlg-primary').textContent, cancel: d.querySelector('.acl-dlg-quiet').textContent}; }""")


def _answer(page, ok=True):
    page.locator("dialog.acl-dlg[open] " + (".acl-dlg-primary" if ok else ".acl-dlg-quiet")).click()
    page.wait_for_timeout(50)


def _server_ids():
    doc = bd.load().get("keep")
    forms = ((doc or {}).get("data") or {}).get("forms") or {}
    return {k: [c.get("id") for c in (e.get("campaigns") or [])] for k, e in forms.items()}


def _saved(page):
    page.evaluate("cbKeep.save(); cbSrv.flush()")
    page.wait_for_timeout(300)


def _rows(page, cid="mexico"):
    return page.evaluate("""cid => Array.from(document.querySelectorAll(
        '#manage-builder-' + cid + ' .cb-acc-row[data-acc-label]')).map(r => r.dataset.accLabel)""", cid)


def _toast(page):
    return page.evaluate("""() => { const t = document.querySelector('.cbd-remove-toast');
      return t && !t.hidden ? t.innerText : ''; }""")


# ── Task 3: selection, button, confirmation ─────────────────────────────

def test_remove_many_across_accounts(make):
    site = make()
    p = site.open()
    _seed(p, "mexico", {A1: ["Alpha", "Beta"], A2: ["Gamma", "Delta"]})
    keep_id, keep_name = _cards(p, A1)[1]
    assert not _remove_btn(p).is_visible(), "button shown with nothing ticked"
    _tick(p, A1, 0)
    _tick(p, A2, 0)
    _tick(p, A2, 1)
    assert _remove_btn(p).text_content() == "Remove selected (3)"
    _remove_btn(p).click()
    d = _dialog(p)
    assert d["title"] == "Remove 3 campaigns from the builder?" and d["ok"] == "Remove"
    _answer(p, True)
    d = _dialog(p)   # A2 is ticked whole: second question, default = campaigns only
    assert d["title"] == "Also remove this account from the builder?" and A2 in d["body"]
    assert d["cancel"] == "Campaigns only"
    _answer(p, False)
    _until(lambda: _cards(p, A2) == [] and len(_cards(p, A1)) == 1, p, what="cards removed")
    assert _cards(p, A1) == [[keep_id, keep_name]], "the untouched card changed"
    assert p.evaluate("(" + FORM_JS + ")('" + A1 + "').querySelector('.cb-slot').dataset.idx") == "0"
    assert A2 in _rows(p), "«Campaigns only» removed the account"
    rail = p.evaluate("Array.from(document.querySelectorAll('#cbd-body .cbd-camp')).map(c => c.dataset.camp)")
    assert rail == [keep_id]
    assert not _remove_btn(p).is_visible()
    assert "Removed 3 campaigns" in _toast(p)
    _saved(p)
    _until(lambda: sum(len(v) for v in _server_ids().values()) == 1, p, what="server drafts")


def test_dialog_lists_count_and_names(make):
    site = make()
    p = site.open()
    _seed(p, "mexico", {A1: ["Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot", "Golf", "Hotel", "India"]})
    names = [n for _, n in _cards(p, A1)]
    p.evaluate("cbTree.paint()")
    p.locator("#cbd-body .cbd-acc-tick-box").first.click()
    assert _remove_btn(p).text_content() == "Remove selected (9)"
    _remove_btn(p).click()
    d = _dialog(p)
    assert d["title"] == "Remove 9 campaigns from the builder?"
    for n in names[:8]:
        assert n in d["body"]
    assert len(set(names)) == 9, names
    assert names[8] not in d["body"] and "and 1 more" in d["body"]
    assert "Nothing is changed in Meta." in d["body"]
    _answer(p, False)


def test_cancel_changes_nothing(make):
    site = make()
    p = site.open()
    _seed(p, "mexico", {A1: ["Alpha", "Beta"]})
    before = _cards(p, A1)
    _tick(p, A1, 0)
    _remove_btn(p).click()
    _dialog(p)
    p.keyboard.press("Escape")
    p.wait_for_timeout(200)
    assert _cards(p, A1) == before
    assert _remove_btn(p).is_enabled() and _toast(p) == ""


def test_mixed_busy_account_skipped(make):
    site = make()
    p = site.open()
    _seed(p, "mexico", {A1: ["Alpha"], A2: ["Gamma", "Delta"]})
    _tick(p, A1, 0)
    _tick(p, A2, 0)
    busy = _cards(p, A1)
    p.evaluate("""(a) => { const key = cbFormKey((""" + FORM_JS + """)(a));
      const real = window.cbAccountBusy; window.cbAccountBusy = k => k === key || real(k); cbTree.paint(); }""", A1)
    assert _remove_btn(p).text_content() == "Remove selected (1)"
    _remove_btn(p).click()
    d = _dialog(p)
    assert d["title"] == "Remove 1 campaign from the builder?"
    assert "Skipped" in d["body"] and "being built now — wait for the run or press Stop" in d["body"]
    assert busy[0][1] in d["body"]
    _answer(p, True)
    _until(lambda: len(_cards(p, A2)) == 1, p, what="the free card removed")
    assert _cards(p, A1) == busy, "a card of the account being built was removed"
    # Publish is as it was: the ticked card of the account being built is not sent; untick it → Publish all.
    reason = p.locator("#cbd-foot .cbd-publication-reason").inner_text()
    assert reason in ("", "These campaigns are already being built. Change the selection or wait for a run to finish.")
    _tick(p, A1, 0)
    assert p.locator("#cbd-foot .cbd-publish-all").is_enabled(), "Publish disabled after the removal"


def test_published_note(make):
    site = make()
    p = site.open()
    _seed(p, "mexico", {A1: ["Alpha", "Beta"]})
    p.evaluate("""() => { const real = cbBuild.dot; cbBuild.dot = (slot, name) =>
      slot.querySelector('.cb-name-hidden').value.indexOf('_Alp_') !== -1
        ? {state: 'build-ok', sign: '', why: 'ready'} : real(slot, name); }""")
    _tick(p, A1, 0)
    _remove_btn(p).click()
    d = _dialog(p)
    assert "1 campaign is already created in Meta: it stays there; edit it in Meta." in d["body"]
    _answer(p, False)


def test_remove_button_repeat_press(make):
    site = make()
    p = site.open()
    _seed(p, "mexico", {A1: ["Alpha", "Beta"]})
    _tick(p, A1, 0)
    p.evaluate("() => { const b = document.querySelector('#cbd-foot .cbd-remove-selected'); b.click(); b.click(); }")
    p.wait_for_timeout(200)
    assert p.locator("dialog.acl-dlg[open]").count() == 1
    _answer(p, True)
    p.wait_for_timeout(300)
    assert p.locator("dialog.acl-dlg[open]").count() == 0
    assert len(_cards(p, A1)) == 1


# ── Task 4: hiding accounts ─────────────────────────────────────────────

def _remove_account(p, account, *, confirm_account=True, cid="mexico"):
    p.locator('#cbd-body .cbd-acc[data-acc="%s|%s"] .cbd-acc-tick-box' % (cid, account)).click()
    _remove_btn(p).click()
    _dialog(p)
    _answer(p, True)
    _dialog(p)
    _answer(p, confirm_account)


def test_remove_account_hides_row_and_drafts(make):
    site = make()
    p = site.open()
    _seed(p, "mexico", {A1: ["Alpha"], A2: ["Gamma", "Delta"]})
    _remove_account(p, A2)
    _until(lambda: A2 not in _rows(p), p, what="account row gone")
    assert bh.labels_in(None, "Mexico") == [A2]
    p.evaluate("() => { const b = document.querySelector(\"[data-act='foot-add']\"); if (b.getAttribute('aria-expanded') !== 'true') b.click(); }")
    note = p.locator("#cbd-foot .cbd-hidden-note")
    _until(lambda: note.is_visible(), p, what="hidden counter")
    assert "Hidden in builder: 1" in note.inner_text()
    _saved(p)
    p = site.reload()
    _seed(p, "mexico", {})
    assert A2 not in _rows(p) and A1 in _rows(p), "the hidden account came back after a reload"
    assert not any(A2 in k for k, v in _server_ids().items() if v), "its drafts survived"
    assert "KLD_TST_902" not in p.evaluate("Array.from(document.querySelectorAll('#cbd-body .cbd-acc')).map(x => x.dataset.acc).join()")
    # «show» brings it back after the panel reloads.
    p.evaluate("() => { const b = document.querySelector(\"[data-act='foot-add']\"); if (b.getAttribute('aria-expanded') !== 'true') b.click(); }")
    note = p.locator("#cbd-foot .cbd-hidden-note")
    _until(lambda: note.is_visible(), p, what="hidden counter after reload")
    with p.expect_navigation():
        note.locator("button").click()
    p.wait_for_function("window.cbSrv && cbSrv.ready()", polling=100)
    p.evaluate("cid => aclBuilderLazy.ensure(cid)", "mexico")
    _until(lambda: A2 in _rows(p), p, what="account back after show")
    assert bh.labels_in(None, "Mexico") == []


def test_hide_failure_isolated(make):
    site = make(hide_mode="fail")
    p = site.open()
    _seed(p, "mexico", {A1: ["Alpha"], A2: ["Gamma"]})
    _remove_account(p, A2)
    msg = p.locator("#cbd-foot .cbd-remove-msg")
    _until(lambda: msg.is_visible(), p, what="hide error")
    assert "Could not hide the account in the builder: disk is full" in msg.inner_text()
    assert _cards(p, A2) == [], "campaigns must be removed even when the hide fails"
    assert A2 in _rows(p), "the account row went away although the hide failed"
    assert p.locator("#cbd-foot .cbd-publish-all").is_enabled()
    assert "Could not hide an account" in _toast(p), "the toast claims the account was removed"
    _tick(p, A1, 0)
    assert _remove_btn(p).is_enabled(), "the remove button stayed blocked after a failed hide"


def test_lazy_country_stays_hidden(make):
    site = make()
    p = site.open()
    _seed(p, "chile", {A1: ["Alpha"]})
    _remove_account(p, A1, cid="chile")
    _until(lambda: bh.labels_in(None, "Chile") == [A1], p, what="server hide")
    _saved(p)
    p = site.reload()
    assert p.evaluate("aclBuilderLazy.isLazy('chile')"), "Chile should be lazy again (no drafts)"
    assert _rows(p, "chile") == [A3], "the lazy stub lists the hidden account"
    p.evaluate("cid => aclBuilderLazy.ensure(cid)", "chile")
    p.wait_for_function("!document.getElementById('manage-builder-chile').hasAttribute('data-lazy-builder')")
    assert _rows(p, "chile") == [A3], "hydration brought the hidden account back"
    assert A1 in _rows(p, "mexico"), "hidden in Chile only"


# ── Task 5: Undo ────────────────────────────────────────────────────────

def _undo(p):
    p.locator(".cbd-remove-toast .cbm-undo").click()
    p.wait_for_timeout(300)


def test_undo_restores_cards_with_new_ids(make):
    site = make()
    p = site.open()
    _seed(p, "mexico", {A1: ["Alpha", "Beta", "Gamma"]})
    before = _cards(p, A1)
    _saved(p)
    _tick(p, A1, 0)
    _tick(p, A1, 2)
    _remove_btn(p).click()
    _dialog(p)
    _answer(p, True)
    _until(lambda: len(_cards(p, A1)) == 1, p, what="removed")
    _saved(p)
    _undo(p)
    after = _cards(p, A1)
    assert [n for _, n in after] == [n for _, n in before], "order not restored"
    assert after[1][0] == before[1][0]
    assert after[0][0] != before[0][0] and after[2][0] != before[2][0], "restored under the old (tombstoned) id"
    assert "Restored 2 campaigns" in _toast(p)
    _saved(p)
    p = site.reload()
    _seed(p, "mexico", {})
    again = _cards(p, A1)
    assert sorted(n for _, n in again) == sorted(n for _, n in before), "a restored card vanished or doubled"


def test_undo_double_click_restores_once(make):
    site = make()
    p = site.open()
    _seed(p, "mexico", {A1: ["Alpha", "Beta"]})
    _tick(p, A1, 0)
    _remove_btn(p).click()
    _dialog(p)
    _answer(p, True)
    _until(lambda: len(_cards(p, A1)) == 1, p, what="removed")
    p.evaluate("() => { const u = document.querySelector('.cbd-remove-toast .cbm-undo'); u.click(); u.click(); }")
    p.wait_for_timeout(400)
    assert len(_cards(p, A1)) == 2


def test_undo_expires_after_10s(make):
    site = make()
    p = site.open()
    _seed(p, "mexico", {A1: ["Alpha", "Beta"]})
    p.clock.install()
    _tick(p, A1, 0)
    _remove_btn(p).click()
    _dialog(p)
    _answer(p, True)
    _until(lambda: len(_cards(p, A1)) == 1, p, what="removed")
    assert _toast(p)
    p.clock.run_for(10500)
    assert _toast(p) == "", "toast still offers Undo after 10 s"
    assert p.evaluate("cbdBulkRemove.undo()") is False
    assert len(_cards(p, A1)) == 1


def test_reload_during_undo_keeps_removal(make):
    site = make()
    p = site.open()
    _seed(p, "mexico", {A1: ["Alpha", "Beta"]})
    _saved(p)
    _tick(p, A1, 0)
    _remove_btn(p).click()
    _dialog(p)
    _answer(p, True)
    _until(lambda: len(_cards(p, A1)) == 1, p, what="removed")
    _saved(p)
    p = site.reload()
    _seed(p, "mexico", {})
    assert len(_cards(p, A1)) == 1 and _toast(p) == ""


def test_undo_before_hide_answer(make):
    site = make(hide_mode=("delay", 2))
    p = site.open()
    _seed(p, "mexico", {A1: ["Alpha"], A2: ["Gamma"]})
    _remove_account(p, A2)
    _until(lambda: site.held, p, what="hide request held")
    _undo(p)
    site.release_held()
    p.wait_for_timeout(800)
    _until(lambda: "Restored" in _toast(p), p, what="undo finished")
    assert A2 in _rows(p), "the account is not visible after Undo"
    assert len(_cards(p, A2)) == 1
    assert bh.labels_in(None, "Mexico") == [], "the server still hides the account"


def test_undo_account_after_panel_rerender(make):
    site = make()
    p = site.open()
    _seed(p, "mexico", {A1: ["Alpha"], A2: ["Gamma"]})
    _remove_account(p, A2)
    _until(lambda: A2 not in _rows(p), p, what="hidden")
    # The panel content is replaced meanwhile (a re-render): the old parent is gone.
    p.evaluate("() => { const t = document.querySelector('#manage-builder-mexico .open-tree'); t.replaceWith(t.cloneNode(true)); }")
    _undo(p)
    _until(lambda: "Restored" in _toast(p), p, what="undo finished")
    assert "comes back in the builder after a reload" in _toast(p)
    assert bh.labels_in(None, "Mexico") == []


def test_undo_blocked_when_account_busy(make):
    site = make()
    p = site.open()
    _seed(p, "mexico", {A1: ["Alpha", "Beta"]})
    _tick(p, A1, 0)
    _remove_btn(p).click()
    _dialog(p)
    _answer(p, True)
    _until(lambda: len(_cards(p, A1)) == 1, p, what="removed")
    p.evaluate("""(a) => { const key = cbFormKey((""" + FORM_JS + """)(a));
      window.cbAccountBusy = k => k === key; }""", A1)
    _undo(p)
    assert "Cannot undo" in _toast(p)
    assert len(_cards(p, A1)) == 1, "half-restored while the account is being built"


# ── Task 6: nothing reaches Meta or publishing ──────────────────────────

def test_bulk_delete_makes_no_meta_or_publish_call(make):
    site = make()
    p = site.open()
    _seed(p, "mexico", {A1: ["Alpha"], A2: ["Gamma"]})
    site.requests.clear()
    _tick(p, A1, 0)
    _remove_account(p, A2)
    _until(lambda: A2 not in _rows(p), p, what="hidden")
    _undo(p)
    _until(lambda: "Restored" in _toast(p), p, what="undo finished")
    _saved(p)
    paths = [urlparse(u).path for _, u in site.requests]
    hosts = {urlparse(u).hostname for _, u in site.requests}
    assert hosts <= {"127.0.0.1"}, hosts
    assert not [x for x in paths if x.startswith(FORBIDDEN)], paths
    posts = {urlparse(u).path for m, u in site.requests if m != "GET"}
    assert posts <= set(SERVER_PATHS + READINESS), posts


def test_build_started_while_dialog_open(make):
    """The account starts building while the confirmation is open: nothing of it is removed or hidden."""
    site = make()
    p = site.open()
    _seed(p, "mexico", {A1: ["Alpha"], A2: ["Gamma"]})
    before = _cards(p, A1)
    _tick(p, A2, 0)
    p.locator('#cbd-body .cbd-acc[data-acc="mexico|%s"] .cbd-acc-tick-box' % A1).click()
    _remove_btn(p).click()
    _dialog(p)
    p.evaluate("""(a) => { const key = cbFormKey((""" + FORM_JS + """)(a));
      const real = window.cbAccountBusy; window.cbAccountBusy = k => k === key || real(k); }""", A1)
    _answer(p, True)
    d = _dialog(p)                      # A1 was whole when the dialog opened
    assert A1 in d["body"]
    _answer(p, True)
    _until(lambda: A2 not in _rows(p), p, what="the free account removed")
    p.wait_for_timeout(300)
    assert _cards(p, A1) == before, "a card of an account that started building was removed"
    assert A1 in _rows(p) and bh.labels_in(None, "Mexico") == [A2], "an account that started building was hidden"
    p.evaluate("window.cbAccountBusy = () => false; cbTree.paint()")   # the run ends
    assert p.locator("#cbd-foot .cbd-publish-all").is_enabled()


def test_undo_with_hung_hide_restores_cards_at_once(make):
    site = make(hide_mode=("delay", 0))
    p = site.open()
    _seed(p, "mexico", {A1: ["Alpha", "Beta"], A2: ["Gamma"]})
    _tick(p, A1, 0)
    _remove_account(p, A2)
    _until(lambda: site.held, p, what="hide request held")
    assert "Hiding 1 account" in _toast(p) and "and 1 account" not in _toast(p)
    _undo(p)
    assert len(_cards(p, A1)) == 2, "Undo waited for the hung hide before restoring cards"
    assert "Bringing the accounts back" in _toast(p)
    site.release_held()
    _until(lambda: "and 1 account" in _toast(p), p, what="accounts back")
    assert A2 in _rows(p) and len(_cards(p, A2)) == 1
    assert bh.labels_in(None, "Mexico") == []


def test_empty_account_picker_remove_and_undo_without_meta(make):
    site = make()
    p = site.open()
    _seed(p, 'mexico', {A1: ['Alpha']})
    p.locator("[data-act='foot-add']").click()
    p.locator('#cbd-foot .cbd-pick-country').select_option('mexico')
    p.locator('#cbd-foot .cbd-pick-account').select_option(A2)
    site.requests.clear()
    button = p.locator('#cbd-foot [data-act="remove-picked-empty"]')
    button.wait_for(timeout=2000)
    button.click()
    d = _dialog(p)
    assert A2 in d['body'] and 'Mexico' in d['body']
    _answer(p, True)
    _until(lambda: A2 not in _rows(p), p, what='empty row hidden')
    assert bh.labels_in(None, 'Mexico') == [A2]
    assert len(_cards(p, A1)) == 1
    _undo(p)
    _until(lambda: A2 in _rows(p) and bh.labels_in(None, 'Mexico') == [], p, what='empty row restored')
    _until(lambda: 'Restored 1 account' in _toast(p), p, what='account-only undo message')
    paths = [urlparse(u).path for _, u in site.requests]
    assert not [x for x in paths if x.startswith(FORBIDDEN)]
    assert {urlparse(u).hostname for _, u in site.requests} <= {'127.0.0.1'}


def test_empty_account_removal_cancel_keeps_row(make):
    site = make()
    p = site.open()
    _seed(p, 'mexico', {A1: ['Alpha']})
    p.locator("[data-act='foot-add']").click()
    p.locator('#cbd-foot .cbd-pick-account').select_option(A2)
    button = p.locator('#cbd-foot [data-act="remove-picked-empty"]')
    button.wait_for(timeout=2000)
    button.click()
    _dialog(p)
    _answer(p, False)
    assert A2 in _rows(p)
    assert bh.labels_in(None, 'Mexico') == []


def test_empty_account_gaining_campaign_during_confirmation_is_kept(make):
    site = make()
    p = site.open()
    _seed(p, 'mexico', {A1: ['Alpha']})
    p.locator("[data-act='foot-add']").click()
    p.locator('#cbd-foot .cbd-pick-account').select_option(A2)
    p.locator('#cbd-foot [data-act="remove-picked-empty"]').click()
    _dialog(p)
    _seed(p, 'mexico', {A2: ['Beta']})
    _answer(p, True)
    assert A2 in _rows(p)
    assert len(_cards(p, A2)) == 1
    assert bh.labels_in(None, 'Mexico') == []
    assert 'Nothing was removed' in p.locator('#cbd-foot .cbd-remove-msg').inner_text()


def test_empty_account_busy_is_kept(make):
    site = make()
    p = site.open()
    _seed(p, 'mexico', {A1: ['Alpha']})
    p.locator("[data-act='foot-add']").click()
    p.locator('#cbd-foot .cbd-pick-account').select_option(A2)
    p.evaluate("""a => { const key=cbFormKey((""" + FORM_JS + """)(a)); window.cbAccountBusy = k => k === key; }""", A2)
    p.locator('#cbd-foot [data-act="remove-picked-empty"]').click()
    p.wait_for_function("document.querySelector('#cbd-foot .cbd-remove-msg').textContent.includes('not being built')")
    assert A2 in _rows(p)
    assert bh.labels_in(None, 'Mexico') == []
