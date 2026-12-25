# -*- coding: utf-8 -*-
"""ACL-2672: билдер страны строится при первом открытии — настоящая страница в Chromium.

Сеть подменена: документ и /builder-panel отдаёт настоящий шаблон, /api/builder-state —
настоящий модуль builder_drafts (один «сервер» на все профили). Проверяется главное правило
владельца: черновик не стирается сам — страна, которую не открывали, не читается как «пустая»
и не затирает свои кампании при сохранении; Publish all видит кампании каждой страны.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.web import app as web  # noqa: E402
from src.web import builder_drafts as bd  # noqa: E402
from test_acl2672_lazy_builder import _render, _report  # noqa: E402
from test_drawer_review_browser import OFFLINE_FILES, fields  # noqa: E402

PAGE_ERRORS_OK = ()


@pytest.fixture(autouse=True)
def _local_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=os.environ.get("ACL_BROWSER_EXECUTABLE") or None)
        yield b
        b.close()


def _two_countries():
    """Mexico с аккаунтом Demo и Chile с аккаунтом Other."""
    rep = _report(["Mexico", "Chile"], 0)
    rep["countries"][0]["open_recs"] = {"Demo": []}
    rep["countries"][1]["open_recs"] = {"Other": []}
    return rep


class Profile:
    """Один профиль Chrome: свой localStorage, общий «сервер» (builder_drafts)."""

    def __init__(self, browser, rep, *, eager=(), panel="ok", tz=None, clock=None):
        self.rep = rep
        self.html = _render(rep, lazy=True, eager=eager)
        self.panel = panel                  # 'ok' | 'fail' | {cid: 'fail'}
        self.panel_hits: list[str] = []
        self.hung: list = []
        self.keep_posts: list[dict] = []
        self.jobs_posts: list[dict] = []
        self.errors: list[str] = []
        # ACL-3200: часовой пояс и стартовое время страницы (часы дальше идут сами).
        self.ctx = browser.new_context(timezone_id=tz) if tz else browser.new_context()
        if clock is not None:
            self.ctx.clock.set_system_time(clock)
        self.page = self.ctx.new_page()
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on("dialog", lambda d: d.accept())
        self.page.route("**/*", self._route)

    def _panel_mode(self, cid):
        return self.panel.get(cid, "ok") if isinstance(self.panel, dict) else self.panel

    def _route(self, r):
        url = urlparse(r.request.url)
        path = url.path
        if r.request.resource_type == "document":
            r.fulfill(content_type="text/html", body=self.html)
        elif r.request.resource_type == "script":
            r.fulfill(content_type="application/javascript", body="")
        elif path == "/builder-panel":
            cid = dict(p.split("=", 1) for p in url.query.split("&") if "=" in p).get("country", "")
            self.panel_hits.append(cid)
            country = next((c for c in self.rep["countries"] if web._anchor_slug(c["country"]) == cid), None)
            if self._panel_mode(cid) == "hang":
                self.hung.append(r)          # не отвечаем никогда
                return
            if self._panel_mode(cid) == "fail" or country is None:
                r.fulfill(status=503, body="down")
            else:
                r.fulfill(content_type="text/html", body=web._render_builder_panel(
                    country, report=self.rep, compare=None, account_preflight={}, draft_status={}))
        elif path == "/api/builder-state" and r.request.method == "GET":
            r.fulfill(json={"ok": True, "docs": bd.load()})
        elif path == "/api/builder-state":
            body = json.loads(r.request.post_data)
            if body["name"] == "keep":
                self.keep_posts.append(body)
            accepted, doc = bd.save(body["name"], body["saved_at"], body["data"], body.get("base"))
            r.fulfill(json={"ok": True, "accepted": accepted, "doc": doc})
        elif path == "/publish-jobs" and r.request.method == "POST":
            self.jobs_posts.append(fields(r.request))
            r.fulfill(json={"job_id": "job-%d" % len(self.jobs_posts)})
        elif path.startswith("/publish-jobs/"):
            r.fulfill(json={"status": "running", "publishable": False, "results": [], "errors": [], "done_count": 0, "total": 1})
        elif path == "/preview-publish":
            f = fields(r.request)
            r.fulfill(json={"plan": [{"Campaign Name": f["camp_%d_name" % i], "errors": [], "warnings": [], "_ads_raw": []}
                                     for i in range(int(f["camp_count"]))],
                            "review": {f["camp_%d_name" % i]: "fp-%d" % i for i in range(int(f["camp_count"]))}})
        elif path == "/api/publish-preflight":
            r.fulfill(json={"accounts": []})
        else:
            r.fulfill(json={"files": OFFLINE_FILES, "texts": [], "rows": [], "profiles": [], "waiting": False})

    def open(self):
        self.page.goto("http://127.0.0.1:8000/")
        self.page.wait_for_function("window.cbSrv && cbSrv.ready()", polling=100)
        return self.page

    def close(self):
        self.ctx.close()


@pytest.fixture
def make(browser):
    made: list[Profile] = []

    def factory(rep=None, **kw):
        prof = Profile(browser, rep or _two_countries(), **kw)
        made.append(prof)
        return prof

    yield factory
    for prof in made:
        prof.close()
    for prof in made:
        assert not prof.errors, prof.errors


def _until(cond, page, timeout_s=10.0):
    deadline = time.monotonic() + timeout_s
    while not cond() and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    assert cond(), "ждали-ждали — не дождались"


def _campaigns_on_server():
    """{ключ формы: [id кампаний]} из файла черновиков."""
    doc = bd.load().get("keep")
    forms = ((doc or {}).get("data") or {}).get("forms") or {}
    return {k: [c.get("id") for c in (e.get("campaigns") or [])] for k, e in forms.items()}


def _total(campaigns):
    return sum(len(v) for v in campaigns.values())


def _build(page, cid, account, asset):
    """Построить страну, завести кампанию в форме аккаунта и дождаться, пока сохранится."""
    page.evaluate("cid => aclBuilderLazy.ensure(cid)", cid)
    page.wait_for_function(
        "([cid]) => !document.getElementById('manage-builder-' + cid).hasAttribute('data-lazy-builder')", arg=[cid])
    page.evaluate("""([account, asset]) => {
      const f = Array.from(document.querySelectorAll('form.open-account-form'))
        .find(x => x.querySelector('[name="account_label"]').value === account);
      cbAddSlot(f);
      const s = f.querySelector('.cb-slot:last-child');
      const a = s.querySelector('[name$="_asset"]');
      a.value = asset; a.dispatchEvent(new Event('input', {bubbles: true}));
      s.querySelector('[name$="_ad_0_creative_file"]').value = 'offline-0.png';
      f.dispatchEvent(new Event('input', {bubbles: true}));
    }""", [account, asset])


def _two_profiles_drafts(make):
    """Серверные черновики в обеих странах, как оставил бы прошлый сеанс."""
    seed = make(eager=["mexico", "chile"])
    p = seed.open()
    _build(p, "mexico", "Demo", "Gold")
    _build(p, "chile", "Other", "Silver")
    _until(lambda: _total(_campaigns_on_server()) == 2, p)
    seed.close()
    return _campaigns_on_server()


# ── главное правило: файл черновиков не уменьшается сам ──────────────────

def test_drafts_file_never_shrinks_when_one_country_is_edited_and_the_other_never_opens(make):
    """Chile не открывали (её /builder-panel не отвечает), в Mexico правят — Chile на месте."""
    before = _two_profiles_drafts(make)
    assert _total(before) == 2

    fresh = make(eager=[], panel={"chile": "fail", "mexico": "ok"})   # чистый localStorage, Chile не построится
    p = fresh.open()
    # серверные черновики подтянулись: Mexico и Chile построены по ним, у Chile сервер не отвечает
    p.wait_for_function("document.querySelectorAll('form.open-account-form .cb-slot').length >= 1", timeout=8000)
    sizes = []
    for i in range(3):
        p.evaluate("""() => {
          const f = Array.from(document.querySelectorAll('form.open-account-form'))
            .find(x => x.querySelector('[name="account_label"]').value === 'Demo');
          const s = f.querySelector('.cb-slot:last-child');
          const a = s.querySelector('[name$="_asset"]');
          a.value = a.value + '+'; a.dispatchEvent(new Event('input', {bubbles: true}));
        }""")
        p.wait_for_timeout(700)
        sizes.append(_total(_campaigns_on_server()))
    assert all(n >= _total(before) for n in sizes), "файл черновиков стал меньше без вычёркивания: %s" % sizes
    assert "chile|Other" in _campaigns_on_server() and _campaigns_on_server()["chile|Other"], \
        "кампания страны, которую не открывали, пропала"
    # и каждая отправленная копия содержит Chile — недостроенная страна не читается как пустая
    for post in fresh.keep_posts:
        forms = post["data"].get("forms", {})
        assert "chile|Other" in forms and forms["chile|Other"]["campaigns"], "в отправленной копии нет Chile"
    local = json.loads(p.evaluate("localStorage.getItem('acl.builder.v2')"))
    assert local["forms"]["chile|Other"]["campaigns"]


def test_a_reload_after_editing_one_country_keeps_every_country(make):
    before = _two_profiles_drafts(make)
    prof = make(eager=["mexico"])        # Mexico построена сразу, Chile — по сохранённому в фоне
    p = prof.open()
    p.wait_for_function("document.querySelectorAll('form.open-account-form .cb-slot').length === 2", timeout=8000)
    p.evaluate("""() => {
      const f = Array.from(document.querySelectorAll('form.open-account-form'))
        .find(x => x.querySelector('[name="account_label"]').value === 'Demo');
      const a = f.querySelector('.cb-slot [name$="_asset"]');
      a.value = 'Gold 2'; a.dispatchEvent(new Event('input', {bubbles: true}));
    }""")
    p.wait_for_timeout(900)
    p.reload()
    p.wait_for_function("window.cbSrv && cbSrv.ready()", polling=100)
    p.wait_for_function("document.querySelectorAll('form.open-account-form .cb-slot').length === 2", timeout=8000)
    after = _campaigns_on_server()
    assert sorted(after) == sorted(before)
    assert {k: len(v) for k, v in after.items()} == {k: len(v) for k, v in before.items()}


# ── страны без черновиков строятся по открытию ───────────────────────────

def test_a_country_is_built_when_it_is_opened_and_only_once(make):
    prof = make(eager=[])
    p = prof.open()
    assert p.evaluate("document.querySelectorAll('form.open-account-form').length") == 0
    # открыли дважды подряд — один запрос, одна форма на аккаунт
    p.evaluate("Promise.all([aclBuilderLazy.ensure('chile'), aclBuilderLazy.ensure('chile')])")
    p.wait_for_function("document.querySelectorAll('form.open-account-form').length === 1")
    p.evaluate("aclBuilderLazy.ensure('chile')")
    p.wait_for_timeout(200)
    assert prof.panel_hits == ["chile"]
    assert p.evaluate("document.querySelectorAll('form.open-account-form').length") == 1
    assert p.evaluate("document.getElementById('manage-builder-chile').hasAttribute('data-lazy-builder')") is False


def test_opening_the_details_builds_the_country(make):
    prof = make(eager=[])
    p = prof.open()
    p.evaluate("document.getElementById('manage-builder-mexico').open = true")
    p.wait_for_function("document.querySelectorAll('#manage-builder-mexico form.open-account-form').length === 1")
    assert prof.panel_hits == ["mexico"]


def test_a_failed_load_is_said_in_the_panel_and_does_not_reload_the_page(make):
    prof = make(eager=[], panel="fail")
    p = prof.open()
    p.evaluate("window.__marker = 1; document.getElementById('manage-builder-chile').open = true")
    p.wait_for_function("document.querySelector('#manage-builder-chile .empty-hint').textContent.indexOf('Could not load') === 0")
    assert p.evaluate("window.__marker") == 1, "страница перезагрузилась"
    # закрыть и открыть снова — повтор
    prof.panel = "ok"
    p.evaluate("const d = document.getElementById('manage-builder-chile'); d.open = false;")
    p.wait_for_timeout(100)
    p.evaluate("document.getElementById('manage-builder-chile').open = true")
    p.wait_for_function("document.querySelectorAll('#manage-builder-chile form.open-account-form').length === 1")


def test_the_overlay_adds_a_campaign_in_a_country_that_was_not_built(make):
    prof = make(eager=[])
    p = prof.open()
    p.evaluate("cbDrawer.open()")
    p.wait_for_function("document.querySelector('.cbd-pick-country')")
    p.locator("[data-act='foot-add']").click()
    p.select_option(".cbd-pick-country", "chile")
    p.wait_for_function("document.querySelector('.cbd-pick-account').value === 'Other'")
    p.locator("[data-act='add-picked']").click()
    # заведённую открывают в ящике — форма гостит там, поэтому считаем карточки по всей странице
    p.wait_for_function("document.querySelectorAll('.cb-slot').length === 1")
    assert prof.panel_hits == ["chile"]
    p.wait_for_function("document.querySelectorAll('.cbd-camp').length === 1")


def test_a_save_while_a_panel_is_loading_keeps_the_drafts_of_that_country(make):
    before = _two_profiles_drafts(make)
    # Chile не отвечает долго: пока запрос висит, правят Mexico и идёт сохранение
    prof = make(eager=["mexico"], panel={"chile": "ok"})
    held = []
    orig = prof._route

    def slow(r):
        if urlparse(r.request.url).path == "/builder-panel" and "chile" in r.request.url:
            held.append(r)           # не отвечаем, пока тест не скажет
            return
        orig(r)
    prof.page.unroute("**/*")
    prof.page.route("**/*", slow)
    p = prof.open()
    p.wait_for_function("document.querySelectorAll('#manage-builder-mexico .cb-slot').length === 1", timeout=8000)
    _until(lambda: bool(held), p)
    p.evaluate("""() => {
      const a = document.querySelector('#manage-builder-mexico .cb-slot [name$="_asset"]');
      a.value = 'Gold while loading'; a.dispatchEvent(new Event('input', {bubbles: true}));
    }""")
    p.wait_for_timeout(900)
    mid = _campaigns_on_server()
    assert mid.get("chile|Other"), "пока Chile строилась, её кампания пропала с сервера"
    assert _total(mid) >= _total(before)
    orig(held[0])                    # теперь отвечаем
    p.wait_for_function("document.querySelectorAll('#manage-builder-chile .cb-slot').length === 1", timeout=8000)
    assert _total(_campaigns_on_server()) >= _total(before)


# ── Publish all видит кампании каждой страны ─────────────────────────────

def test_open_one_country_publish_all_sends_every_countrys_campaigns(make):
    _two_profiles_drafts(make)
    prof = make(eager=[])              # обе страны со страницы — без форм; черновики на сервере и в cbKeep
    p = prof.open()
    p.evaluate("aclBuilderLazy.ensure('mexico')")       # человек открыл одну страну
    p.wait_for_function("document.querySelectorAll('form.open-account-form .cb-slot').length === 2", timeout=8000)
    p.evaluate("cbDrawer.open()")
    p.wait_for_function("document.querySelectorAll('.cbd-camp').length === 2")
    p.wait_for_function("Array.from(document.querySelectorAll('.cb-slot')).every(s => s._drawerResult && s._drawerResult.state === 'ok')",
                        timeout=15000)
    p.locator(".cbd-publish-all").click()
    p.locator("#sfc-ok").click()
    _until(lambda: len(prof.jobs_posts) >= 2, p, timeout_s=15)
    assert sorted(f["account_label"] for f in prof.jobs_posts) == ["Demo", "Other"], prof.jobs_posts
    sent = {f["account_label"]: f["camp_0_asset"] for f in prof.jobs_posts if "camp_0_asset" in f}
    assert sent.get("Demo") == "Gold" and sent.get("Other") == "Silver"


# ── странные входы ───────────────────────────────────────────────────────

def test_a_page_with_no_countries_loads_without_errors(make):
    prof = make(rep=_report([], 0), eager=[])
    p = prof.open()
    assert p.evaluate("document.querySelectorAll('details.manage-builder').length") == 0
    assert p.evaluate("aclBuilderLazy.anyLazy()") is False
    p.evaluate("aclBuilderLazy.ensureAll()")


def test_a_country_without_drafts_stays_unbuilt_after_load(make):
    prof = make(eager=[])
    p = prof.open()
    p.wait_for_timeout(500)
    assert prof.panel_hits == [], "страну без черновиков построили без повода"
    assert p.evaluate("document.querySelectorAll('form.open-account-form').length") == 0


# ── fix round 1: сбой или зависание загрузки не замораживает страницу ────

def test_a_hung_load_gives_up_and_says_so_on_that_country_only(make):
    prof = make(eager=[], panel={"chile": "hang"})
    prof.ctx.add_init_script("window.ACL_BUILDER_LOAD_LIMIT_MS = 600;")
    p = prof.open()
    p.evaluate("document.getElementById('manage-builder-chile').open = true")
    p.wait_for_function(
        "document.querySelector('#manage-builder-chile .empty-hint').textContent.indexOf(\"Could not load this country's builder. Open it again to retry.\") === 0",
        timeout=5000)
    assert p.evaluate("aclBuilderLazy.building()") is False, "зависший запрос остался в работе"
    # другая страна по-прежнему строится
    p.evaluate("aclBuilderLazy.ensure('mexico')")
    p.wait_for_function("document.querySelectorAll('#manage-builder-mexico form.open-account-form').length === 1")
    assert "Could not load" not in p.evaluate("document.getElementById('manage-builder-mexico').textContent")
    # повтор — при следующем открытии: теперь страна отвечает
    prof.panel = "ok"
    p.evaluate("aclBuilderLazy.ensure('chile')")
    p.wait_for_function("document.querySelectorAll('#manage-builder-chile form.open-account-form').length === 1")


def test_publish_all_goes_on_without_a_country_that_failed_and_names_it(make):
    before = _two_profiles_drafts(make)
    prof = make(eager=[], panel={"chile": "fail"})
    p = prof.open()
    p.wait_for_function("document.querySelectorAll('.cb-slot').length === 1", timeout=8000)
    p.evaluate("cbDrawer.open()")
    p.wait_for_function("document.querySelectorAll('.cbd-camp').length === 1")
    p.wait_for_function("Array.from(document.querySelectorAll('.cb-slot')).every(s => s._drawerResult && s._drawerResult.state === 'ok')",
                        timeout=15000)
    p.locator(".cbd-publish-all").click()
    p.locator("#sfc-ok").click()
    _until(lambda: len(prof.jobs_posts) >= 1, p, timeout_s=15)
    p.wait_for_timeout(500)
    assert [f["account_label"] for f in prof.jobs_posts] == ["Demo"]
    assert "Not included: Chile" in p.evaluate("document.body.innerText")
    # черновики упавшей страны не тронуты
    assert _campaigns_on_server().get("chile|Other") == before["chile|Other"]


def test_move_to_menu_builds_only_the_chosen_country(make):
    seed = make(eager=["mexico"])
    sp = seed.open()
    _build(sp, "mexico", "Demo", "Gold")          # черновик только у Mexico
    _until(lambda: _total(_campaigns_on_server()) == 1, sp)
    seed.close()
    prof = make(eager=["mexico"])
    p = prof.open()
    p.wait_for_function("document.querySelectorAll('.cb-slot').length >= 1", timeout=8000)
    p.wait_for_timeout(800)
    prof.panel_hits.clear()
    assert p.evaluate("aclBuilderLazy.isLazy('chile')") is True
    p.evaluate("cbDrawer.open()")
    p.wait_for_function("document.querySelectorAll('.cbd-camp').length >= 1")
    p.evaluate("cbTree.open(document.querySelector('.cb-slot').dataset.cbdId)")
    p.wait_for_function("document.querySelector('.cb-in-drawer .cbm-moveto[data-cbm=\"ad\"]')")
    p.locator('.cb-in-drawer .cbm-moveto[data-cbm="ad"]').first.evaluate("b => b.click()")
    expect(p.locator(".cbm-menu")).to_contain_text("not opened yet")
    assert prof.panel_hits == [], "меню построило страны, которых никто не выбирал"
    p.locator(".cbm-menu").get_by_text("Other").click()
    p.wait_for_function("document.querySelectorAll('#manage-builder-chile form.open-account-form').length === 1")
    assert prof.panel_hits == ["chile"]
