"""Offline Web pilot. No Hub, Drive or campaign provider calls."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sys

import httpx
import pytest
from fastapi import FastAPI
from playwright.sync_api import expect

from src.analysis_agent import team_library, targeting_registry
from src.web import app as web, shared_goals as shared, operational_auth, web_child

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_builder_duplicate_buttons import browser  # noqa: E402,F401

ROW = {"country": "Example", "ftd": 5, "code": "EX", "market": "Test", "cpa": 12,
       "cr": 4, "leads_per_day": 15, "assets": {"Test": {"cpa": 20, "cr": None}}}


@pytest.fixture
def pilot(tmp_path, monkeypatch):
    monkeypatch.setenv("ACL_SHARED_ENV", str(tmp_path / "shared.env"))
    monkeypatch.setattr(web_child, "is_web_child", lambda: True)
    state = {"actor": "lead", "member": True}

    def scope():
        actor = state["actor"]
        if actor == "offline":
            raise operational_auth.Denied(503, "Unavailable")
        if actor == "disabled":
            raise operational_auth.Denied(403, "Revoked")
        role = {"admin": "admin", "lead": "team_lead"}.get(actor, "buyer")
        names = [actor]
        if actor == "admin":
            names += ["outside", "lead", "buyer"]
        elif actor == "lead" and state["member"]:
            names.append("buyer")
        return {"actor": {"email": actor, "role": role}, "users": [
            {"email": n, "name": n.title(), "role": "team_lead" if n == "lead" else "buyer"} for n in names]}

    monkeypatch.setattr(operational_auth, "scope", scope)
    return state


def write(revision, op="a", cm="buyer", **values):
    return shared.endpoint(body={"action": "save", "cm": cm, "operation": op * 32,
                                 "revision": revision, "goal": {**ROW, **values}})


def test_scope_retry_conflict_and_revocation(pilot, monkeypatch):
    monkeypatch.setenv("ACL_TEAM_LEAD", "1")
    assert write(0, cm="outside").status_code == 403
    assert shared.endpoint("outside").status_code == 403
    assert write(0).status_code == write(0).status_code == 200
    assert write(0, ftd=17).status_code == 409
    assert write(0, "b").status_code == 409
    pilot["actor"] = "buyer"
    assert write(1, "c", cm="lead").status_code == 403
    assert write(1, "c", ftd=9, assets=None).status_code == 200
    pilot["actor"] = "lead"
    response = shared.endpoint("buyer")
    assert json.loads(response.body)["goals"] == [{**ROW, "ftd": 9}]
    tag = response.headers["etag"]
    assert shared.endpoint("buyer", etag=tag).status_code == 304
    pilot["member"] = False
    assert shared.endpoint("buyer", etag=tag).status_code == 403
    assert write(0).status_code == 403
    pilot["actor"] = "disabled"
    assert shared.endpoint().status_code == 403
    pilot["actor"] = "offline"
    assert write(2).status_code == 503
    with closing(shared._connect()) as db:
        assert db.execute("SELECT count(*) FROM goal_history").fetchone() == (2,)


def test_legacy_atomic_import_history_and_dry_run(pilot, tmp_path):
    pilot["actor"] = "admin"
    legacy = {"First": [ROW], "Unknown": [ROW], "Second": [{**ROW, "ftd": 21}]}
    mapping = {"First": ["buyer"], "Unknown": ["lead", "buyer"], "Second": ["outside"]}
    plan = shared.import_legacy(legacy, mapping)
    assert plan == {"First": "import", "Second": "import", "Unknown": "unresolved"}
    assert not (tmp_path / "kpi-planning.sqlite").exists()
    with pytest.raises(ValueError):
        shared.import_legacy({**legacy, "Second": [{}]}, mapping, apply=True)
    assert shared.import_legacy(legacy, mapping) == plan
    assert shared.import_legacy(legacy, mapping, apply=True) == plan
    assert write(1, ftd=42).status_code == 200
    assert shared.import_legacy(legacy, mapping, apply=True)["First"] == "already imported"
    with closing(shared._connect()) as db:
        history = db.execute("SELECT snapshot FROM goal_history WHERE manager='buyer' ORDER BY revision").fetchall()
        assert [json.loads(row[0]) for row in history] == [[ROW], [{**ROW, "ftd": 42}]]


MARKUP = (Path(web.__file__).parent / "templates" / "_shared_goals.html").read_text(encoding="utf8").split("-#}", 1)[1]


class Pages:
    """Pages of different people against the real /goals routes."""

    def __init__(self, browser, pilot, app):
        self.browser, self.pilot, self.app = browser, pilot, app
        self.contexts, self.errors, self.posts = [], [], []

    def open(self, actor, *, before="", **viewport):
        ctx = self.browser.new_context(**({"viewport": viewport} if viewport else {}))
        self.contexts.append(ctx)
        page = ctx.new_page()
        page.on("pageerror", lambda exc: self.errors.append(str(exc)))
        guard = web_child.WebChildGuard(self.app, secret="synthetic", user=actor)

        def route(handler):
            req = handler.request
            if req.resource_type == "document":
                handler.fulfill(content_type="text/html; charset=utf-8", body="<!doctype html>" + before + MARKUP)
                return
            if req.method == "POST":
                self.posts.append(req.post_data_json)
            self.pilot["actor"] = actor

            async def handle():
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=guard)) as client:
                    return await client.request(req.method, req.url, content=req.post_data_buffer,
                                                headers={**req.headers, "x-acl-web-user": actor,
                                                         "x-acl-gateway": "synthetic"})

            with ThreadPoolExecutor(max_workers=1) as pool:
                result = pool.submit(asyncio.run, handle()).result()
            handler.fulfill(status=result.status_code, headers=dict(result.headers), body=result.content)

        page.route("**/*", route)
        page.goto("http://acl.test/")
        return page


@pytest.fixture
def pages(pilot, browser):
    app = FastAPI()
    app.get("/goals")(web.goals_read)
    app.post("/goals")(web.goals_write)
    made = Pages(browser, pilot, app)
    yield made
    for ctx in made.contexts:
        ctx.close()
    assert not made.errors


def test_two_scoped_sessions_and_existing_team_preset_library(pilot, pages, tmp_path, monkeypatch):
    pages.app.post("/api/targeting-profiles")(web.api_edit_targeting_profile)
    monkeypatch.setattr(targeting_registry, "_store", lambda: tmp_path / "targets.json")
    for key in ("ACL_LIBRARY_REPO", "ACL_LIBRARY_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    backend = team_library.MemoryBackend()
    backend.put("targets.json", team_library._dump(targeting_registry.snapshot()), None, "seed")
    team_library.use_backend(backend)
    try:
        lead = pages.open("lead")
        lead.locator("select").select_option("buyer")
        expect(lead.locator("select")).to_have_value("buyer")
        buyer = pages.open("buyer")
        buyer.locator("[data-new]").click()
        buyer.locator("[name=country]").fill("Example")
        buyer.locator("[name=ftd]").fill("16")
        buyer.get_by_role("button", name="Save").click()
        expect(buyer.locator("[data-rows]")).to_contain_text("16 FTD")
        expect(lead.locator("[data-rows]")).to_contain_text("16 FTD", timeout=20000)
        pilot["member"] = False
        lead.evaluate("window.dispatchEvent(new Event('online'))")
        expect(lead.locator("[data-rows]")).to_be_empty()

        for action in ["add", "update", "delete", "restore"]:
            response = buyer.evaluate("""action=>fetch('/api/targeting-profiles', {
              method:'POST', headers:{'Content-Type':'application/json'},
              body:JSON.stringify({action,name:'Test',interests:action==='add'?'Finance':'Travel'})
            }).then(r=>r.json())""", action)
            assert response["ok"] and response["scope"] == "team", (action, response)
        assert response["profile"]["interests"] == "Travel"
    finally:
        team_library.use_backend(None)


# ── ACL-3526: one line of pills and a small form beside them ─────────────

def stored(manager="buyer"):
    with closing(shared._connect()) as db:
        return shared._latest(db, manager)[1]


def test_pills_name_only_what_is_set_and_an_empty_list_needs_no_words(pages, pilot):
    page = pages.open("buyer")
    expect(page.locator("[data-new]")).to_be_visible()
    expect(page.locator("[role=status]")).to_have_text("")
    expect(page.locator(".sg-pill")).to_have_count(0)
    expect(page.locator("select")).to_be_hidden()          # one person: nobody to choose
    expect(page.locator("form")).to_be_hidden()
    pilot["actor"] = "lead"
    assert write(0).status_code == 200
    assert write(1, "b", country="Peru", ftd=60, cpa=None, cr=None, leads_per_day=None).status_code == 200
    assert write(2, "c", country="Chile", ftd=0, cpa=None, cr=3, leads_per_day=45).status_code == 200
    lead = pages.open("lead")
    expect(lead.locator("select")).to_be_visible()
    lead.locator("select").select_option("buyer")
    expect(lead.locator(".sg-pill")).to_have_text(["Chile CR 3% · 45 leads / day", "Example 5 FTD · CPA $12", "Peru 60 FTD"])
    text = lead.locator("#shared-goals").inner_text()
    assert "Code" not in text and "Market" not in text


def test_an_edit_keeps_what_the_form_does_not_show(pages, pilot):
    assert write(0).status_code == 200
    page = pages.open("buyer")
    page.locator(".sg-pill").click()
    form = page.locator("form")
    expect(form.locator("#sg-title")).to_have_text("Example")
    expect(form.locator("[name=country]")).to_be_hidden()
    expect(form.locator("[name=ftd]")).to_be_focused()
    form.locator("[name=ftd]").fill("16")
    form.get_by_role("button", name="Save").click()
    expect(page.locator(".sg-pill")).to_have_text("Example 16 FTD · CPA $12")
    expect(page.locator(".sg-pill")).to_be_focused()
    assert stored() == [{**ROW, "ftd": 16}]


@pytest.mark.parametrize("country,code,market", [("Chile", "CL", "Latam"), ("Austria", "AT", "Other"), ("Atlantis", "", "Other")])
def test_a_new_country_gets_its_code_and_market_from_the_apps_own_tables(pages, country, code, market):
    page = pages.open("buyer")
    page.locator("[data-new]").click()
    form = page.locator("form")
    expect(form.locator("[name=country]")).to_be_focused()
    expect(form.locator("[data-remove]")).to_be_hidden()
    form.locator("[name=country]").fill(f" {country} ")
    form.locator("[name=ftd]").fill("7")
    form.get_by_role("button", name="Save").click()
    expect(page.locator(".sg-pill")).to_have_text(f"{country} 7 FTD")
    assert [(g["country"], g["code"], g["market"], g["ftd"]) for g in stored()] == [(country, code, market, 7)]


def test_an_older_page_without_code_and_market_does_not_wipe_them(pilot):
    assert write(0).status_code == 200
    assert write(1, "b", code="", market="", ftd=6).status_code == 200
    assert stored() == [{**ROW, "ftd": 6}]


def test_adding_a_country_that_has_a_goal_does_not_replace_it(pages, pilot):
    assert write(0).status_code == 200
    page = pages.open("buyer")
    page.locator("[data-new]").click()
    page.locator("[name=country]").fill("example")
    page.locator("form").get_by_role("button", name="Save").click()
    expect(page.locator("[role=status]")).to_contain_text("already has a goal")
    assert stored() == [ROW] and pages.posts == []


def test_a_goal_changed_elsewhere_is_not_overwritten_and_the_typed_values_stay(pages, pilot):
    assert write(0).status_code == 200
    page = pages.open("buyer")
    page.locator(".sg-pill").click()
    page.locator("[name=ftd]").fill("99")
    pilot["actor"] = "lead"
    assert write(1, "b", ftd=8).status_code == 200
    page.locator("form").get_by_role("button", name="Save").click()
    expect(page.locator("[role=status]")).to_contain_text("Goals changed")
    expect(page.locator("[role=status]")).to_be_visible()
    expect(page.locator("[name=ftd]")).to_have_value("99")
    assert stored() == [{**ROW, "ftd": 8}]


def test_a_refused_save_and_lost_access_are_said_in_the_line(pages, pilot):
    page = pages.open("buyer")
    page.locator("[data-new]").click()
    page.locator("[name=country]").fill("Peru")
    page.route("**/goals", lambda r: r.fulfill(status=503, json={"ok": False, "error": "Shared goals are unavailable."})
               if r.request.method == "POST" else r.fallback())
    save = page.locator("form").get_by_role("button", name="Save")
    save.click()
    expect(page.locator("[role=status]")).to_have_text("Shared goals are unavailable.")
    expect(page.locator("[name=country]")).to_have_value("Peru")
    page.unroute("**/goals")
    page.route("**/goals*", lambda r: r.fulfill(status=403, json={"ok": False, "error": "no"}))
    save.click()
    expect(page.locator("[role=status]")).to_have_text("Access changed.")
    # Without the right to read or edit nothing to edit with is left on the page.
    expect(page.locator("[data-new]")).to_be_hidden()
    expect(page.locator("form")).to_be_hidden()
    expect(page.locator(".sg-pill")).to_have_count(0)


def test_delete_asks_first_and_escape_and_cancel_return_the_focus(pages, pilot):
    assert write(0).status_code == 200
    page = pages.open("buyer")
    pill, form = page.locator(".sg-pill"), page.locator("form")
    for leave in ("Escape", "Cancel"):
        pill.click()
        form.locator("[name=cpa]").fill("77")
        page.keyboard.press("Escape") if leave == "Escape" else form.get_by_role("button", name="Cancel").click()
        expect(form).to_be_hidden()
        expect(pill).to_be_focused()
    assert stored() == [ROW]
    page.once("dialog", lambda d: d.accept())
    pill.click()
    form.get_by_role("button", name="Delete").click()
    expect(pill).to_have_count(0)
    assert stored() == []


def test_a_click_outside_closes_only_an_untouched_form(pages, pilot):
    assert write(0).status_code == 200
    page = pages.open("buyer")
    pill, form = page.locator(".sg-pill"), page.locator("form")
    pill.click()
    page.mouse.click(700, 600)
    expect(form).to_be_hidden()
    pill.click()
    form.locator("[name=ftd]").fill("21")
    page.mouse.click(700, 600)
    expect(form).to_be_visible()
    expect(form.locator("[name=ftd]")).to_have_value("21")


@pytest.mark.parametrize("width,drawer", [(1280, 0), (390, 0), (1280, 480)])
def test_twelve_countries_wrap_and_the_form_stays_inside(pages, pilot, width, drawer):
    names = ["Argentina", "Brazil", "Chile", "Colombia", "Costa Rica", "Dominican Republic", "Ecuador", "Guatemala",
             "Mexico", "Panama", "Peru", "United Arab Emirates"]
    for i, name in enumerate(names):
        assert write(i, "0123456789ab"[i], country=name, ftd=10 + i, cpa=500).status_code == 200
    # The page gives the block what the Builder drawer leaves; the drawer itself lies over the right side.
    before = (f'<style>body{{margin:16px;padding-right:{drawer}px}}.cbd-root{{position:fixed;top:0;right:0;bottom:0;width:{drawer}px}}</style>'
              f'<div class="cbd-root"></div><script>addEventListener("DOMContentLoaded",()=>document.body.classList.toggle("cbd-open",{str(bool(drawer)).lower()}))</script>')
    page = pages.open("buyer", before=before, width=width, height=900)
    pills = page.locator(".sg-pill")
    expect(pills).to_have_count(12)
    edge = width - drawer
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    for button in [*pills.all(), page.locator("[data-new]")]:
        button.click()
        box = page.locator("form").bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= edge, box
        at = page.evaluate("""name => { const all = [...document.querySelectorAll('.sg-pill, .sg-add')];
          const r = all.find(b => b.dataset.country === name || (!name && b.matches('.sg-add'))).getBoundingClientRect();
          return [r.left, r.right, r.bottom]; }""", page.locator("form [name=country]").input_value())
        assert at[0] >= 0 and at[1] <= edge, at
        assert 0 <= box["y"] - at[2] <= 20, "the form is beside its button"
        page.keyboard.press("Escape")


def test_complete_dashboard_in_both_modes(monkeypatch):
    from test_web_drill import _MOCK_REPORT, _render_html
    for namespace in ("", "synthetic"):
        monkeypatch.setitem(web.templates.env.globals, "web_storage_ns", lambda: namespace)
        html = _render_html(_MOCK_REPORT, fb_backend="api")
        assert ('id="shared-goals"' in html) == bool(namespace)
        assert ('class="gstrip"' in html) == (not namespace)
        assert 'id="cbd-root"' in html and 'id="view-home"' in html
        # ACL-3526: the menu and Home stay for an empty report; a person without accounts gets one message, no goals.
        empty = _render_html({**_MOCK_REPORT, "countries": []}, fb_backend="api")
        assert 'id="view-home"' in empty and ('id="shared-goals"' in empty) == bool(namespace)
