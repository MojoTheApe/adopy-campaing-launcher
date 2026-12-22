"""Real offline Chromium exercises the role hierarchy, actions and responsive Feed."""
from __future__ import annotations

from copy import deepcopy
import os
from pathlib import Path
from urllib.parse import parse_qs

import pytest
from playwright.sync_api import expect
from tests.test_acl1819_preflight_browser import browser, _page_html  # noqa: F401
from tests.test_acl3370_operational_feed import BINDING, EMAIL, feed_data
from src.web.app import templates

ROOT = Path(__file__).resolve().parents[1]


def account(index, name, status="unknown"):
    ready = status != "pending"
    return dict(BINDING, key=f"row-{index}", account_name=name, country="MX", canonical_id=str(100+index),
                assignment_ref=f"{index:064x}", ready=ready, status=status, stale=status=="running", observed_at="2026-12-03T12:00:00Z" if status in {"ready","running"} else "",
                locked=not ready or status=="running", actions={"prepare":ready,"open_profile":ready and status!="running"},
                metrics={"spend":[{"currency":"USD","value":15},{"currency":"EUR","value":2}],
                         "unknown_spend":False,"leads":3,"ftd":0} if status=="ready" else None)


def summary(rows):
    return {"accounts":len(rows),"ready":sum(row["ready"] for row in rows),"review":sum(not row["ready"] for row in rows),
            "known_metrics":sum(row["metrics"] is not None for row in rows),
            "metrics":{"spend":[{"currency":"USD","value":15},{"currency":"EUR","value":2}],
                       "unknown_spend":False,"leads":3,"ftd":0},"statuses":{}}


def group(id,label,kind,who,rows):
    return {"id":id,"label":label,"kind":kind,"summary":summary(rows),"people":[{"id":who,"label":who.split('@')[0],
            "role":"buyer" if who!=EMAIL else "team_lead","summary":summary(rows),"memberships":[],"accounts":rows}]}


def payload(role):
    own=[account(1,"Own account","ready")]
    other=[account(2,"Team account","running"),account(3,"Pending account","pending")]
    groups=[]
    if role=="admin":
        groups.append(group("team:alpha","Alpha team","team","teammate@example.test",other))
        groups.append(group("team:beta","Beta team","team","other@example.test",[account(4,"Other account")]))
        groups.append(group("admins","Admin accounts","admin_owned",EMAIL,own))
    else:
        groups.append(group("self","My accounts","self",EMAIL,own))
        if role!="buyer": groups.append(group("team:alpha","Alpha team","team","teammate@example.test",other))
    for g in groups:
        for person in g["people"]:
            if person["id"]==EMAIL: person["role"]=role
    return {**feed_data(role),"groups":groups,"summary":summary([row for g in groups for p in g["people"] for row in p["accounts"]])}


def opened(browser,width,data, *, builder=False):
    context=browser.new_context(viewport={"width":width,"height":820})
    page=context.new_page()
    errors=[]; calls=[]; state={"data":data,"status":200}
    page.on("pageerror",lambda error:errors.append(str(error)))
    html='<!doctype html><html><head><meta charset="UTF-8"></head><body>'+templates.env.get_template("_operational_feed.html").render()+'</body></html>'
    if builder:
        html = html.replace("</head>", templates.env.get_template("_buyer_hold.html").render() + "</head>")
        html = html.replace("<body>", '<body><span class="acl-bh-slot" data-bh-account="Own account"></span>')
    script=(ROOT/"src/web/static/operational_feed.js").read_text(encoding="utf-8")
    def route(r):
        url=r.request.url
        if r.request.resource_type=="document": r.fulfill(content_type="text/html",body=html)
        elif url.endswith("/static/operational_feed.js"): r.fulfill(content_type="application/javascript",body=script)
        elif "/api/operational-feed?" in url:
            r.fulfill(status=state["status"],json=state["data"] if state["status"]==200 else {"error":"Current scope revoked"})
        elif url.endswith("/api/operational-projection"):
            calls.append(("prepare",r.request.post_data_json)); r.fulfill(json={"ok":True,"changed":False})
        elif url.endswith("/mlx-profile-open"):
            calls.append(("open",parse_qs(r.request.post_data or ""))); r.fulfill(json={"ok":True,"message":"Synthetic profile opened"})
        else: r.fulfill(status=404,body="")
    page.route("**/*",route); page.goto("https://acl.test/")
    page.locator(".opf-group").first.wait_for()
    return context,page,state,calls,errors


def screenshot(page, name):
    folder=os.environ.get("ACL3370_SHOTS")
    if folder:
        path=Path(folder); path.mkdir(parents=True,exist_ok=True)
        page.screenshot(path=str(path/name),full_page=True)


@pytest.mark.parametrize("role",["admin","team_lead","buyer"])
def test_role_render_search_keyboard_and_fresh_selection(browser,role):
    context,page,state,calls,errors=opened(browser,1280,payload(role))
    try:
        own=page.locator('[data-opf-account="row-1"]')
        if role=="admin":
            admin_group=page.locator('[data-opf-group="admins"]')
            admin_group.locator(":scope > summary").click()
            admin_group.locator(".opf-person > summary").click()
        expect(own).to_be_visible()
        assert "USD 15" in own.inner_text() and "EUR 2" in own.inner_text()
        assert "2026-12-01 to 2026-12-07" in page.locator('#opf-summary').inner_text()
        own.get_by_role("button",name="Own account").click()
        assert own.get_attribute("aria-current")=="true"
        own.get_by_role("button",name="Prepare Builder").click()
        page.get_by_text("Account prepared in the current workspace.").wait_for()
        own.get_by_role("button",name="Open profile").click()
        page.get_by_text("Synthetic profile opened").wait_for()
        assert calls==[("prepare",{"assignment_ref":f"{1:064x}"}),
                       ("open", {"profile_id":[BINDING["profile_id"]],"folder_id":[BINDING["folder_id"]],
                                  "instance":["A"],"assignment_ref":[f"{1:064x}"]})]
        if role!="buyer":
            team=page.locator('[data-opf-group="team:alpha"]')
            assert not team.evaluate("el => el.open")
            team.locator(":scope > summary").focus(); page.keyboard.press("Enter")
            assert team.evaluate("el => el.open")
            person=team.locator(".opf-person").first
            person.locator(":scope > summary").focus(); page.keyboard.press("Enter")
            expect(team.get_by_text("Team account",exact=True)).to_be_visible()
            assert team.get_by_role("button",name="Open profile").first.is_disabled()
            assert "Stale observation" in team.inner_text()
            page.get_by_role("searchbox").fill("Pending")
            expect(page.locator('[data-opf-account="row-3"]')).to_be_visible()
            expect(page.locator('[data-opf-account="row-1"]')).to_have_count(0)
            page.get_by_role("searchbox").fill("")
            expect(own).to_be_visible()
            assert team.evaluate("el => el.open")
        else:
            expect(page.get_by_text("Alpha team",exact=True)).to_have_count(0)
        with page.expect_response(lambda response:'/api/operational-feed?' in response.url):
            page.get_by_role("button",name="Refresh",exact=True).click()
        expect(own).to_have_attribute("aria-current","true")
        if role=="admin": screenshot(page,"opf-admin-desktop.png")
        state["status"]=403
        page.get_by_role("button",name="Refresh",exact=True).click()
        page.get_by_text("Current scope revoked").wait_for()
        expect(page.locator(".opf-account")).to_have_count(0)
        assert not errors,errors
    finally: context.close()


def test_mobile_long_names_large_list_and_empty_scope(browser):
    rows=[account(i,"Long synthetic account " + "unbrokenidentity"*5, "ready" if i==1 else "unknown") for i in range(1,151)]
    data={**payload("buyer"),"groups":[group("self","My accounts","self",EMAIL,rows)],"summary":summary(rows)}
    context,page,state,_,errors=opened(browser,375,data)
    try:
        expect(page.locator('.opf-account')).to_have_count(150)
        assert page.locator('#operational-feed').evaluate("el => el.scrollWidth <= el.clientWidth + 2")
        row=page.locator('.opf-account').first
        assert row.evaluate("el => el.scrollWidth <= el.clientWidth + 2")
        page.get_by_label("Status").select_option("ready")
        expect(page.locator('.opf-account')).to_have_count(1)
        screenshot(page,"opf-buyer-mobile.png")
        state["data"]={**payload("buyer"),"groups":[],"summary":summary([])}
        page.get_by_role("button",name="Refresh",exact=True).click()
        expect(page.get_by_text("No accounts match.")).to_be_visible()
        page.get_by_label("Status").select_option("all")
        expect(page.get_by_text("No accounts are assigned in your current scope.")).to_be_visible()
        assert not errors,errors
    finally: context.close()


def test_full_report_web_includes_operational_and_readonly_analytics_desktop_keeps_original(monkeypatch):
    monkeypatch.delenv("ACL_WEB_USER",raising=False)
    desktop=_page_html("api")
    assert 'id="operational-feed"' not in desktop and 'id="buyer-feed"' in desktop
    monkeypatch.setenv("ACL_WEB_USER",EMAIL)
    web=_page_html("api")
    assert 'id="operational-feed"' in web and 'id="buyer-feed"' in web
    assert "Buyer analytics feed" in web


@pytest.mark.parametrize("width,role",[(1280,"admin"),(390,"buyer")])
def test_integrated_report_preview_uses_existing_theme(browser,monkeypatch,width,role):
    monkeypatch.setenv("ACL_WEB_USER",EMAIL)
    html=_page_html("api")
    context=browser.new_context(viewport={"width":width,"height":900})
    page=context.new_page()
    data=payload(role)
    periods = []
    def route(r):
        from urllib.parse import urlparse
        path=urlparse(r.request.url).path
        if r.request.resource_type=="document": return r.fulfill(content_type="text/html",body=html)
        if path=="/api/operational-feed":
            periods.append(parse_qs(urlparse(r.request.url).query))
            return r.fulfill(json=data)
        if path.startswith("/static/"):
            asset=ROOT/"src/web/static"/Path(path).name
            if asset.is_file(): return r.fulfill(path=str(asset))
        if r.request.resource_type=="script": return r.fulfill(content_type="application/javascript",body="")
        return r.fulfill(json={"files":[],"profiles":[],"rows":[],"accounts":{},"waiting":False})
    try:
        page.route("**/*",route); page.goto("https://acl.test/")
        section=page.locator("#operational-feed")
        expect(section).to_be_visible()
        expect(section.locator(".opf-country").first).to_be_visible(timeout=15000)
        expect(section.locator("input[type=date]:visible")).to_have_count(0)
        assert periods and periods[0]["from"] and periods[0]["to"]
        expect(page.locator("#amap-slot .amap #operational-feed")).to_have_count(1)
        if width > 699:
            expect(section.locator("table.aov-table")).not_to_have_count(0)
            expect(section.locator('[data-opf-account="row-1"] td.num')).to_have_text(
                ["USD 15 + EUR 2", "3", "—", "0", "—", "0%"]
            )
        section.locator(".opf-group").first.wait_for()
        if role=="admin":
            team=section.locator('[data-opf-group="team:alpha"]')
            team.locator(":scope > summary").click(); team.locator(".opf-person > summary").click()
        section.scroll_into_view_if_needed()
        assert section.evaluate("el => el.scrollWidth <= el.clientWidth + 2")
        assert section.evaluate("""el => {
          const handle=document.getElementById('cbd-handle').getBoundingClientRect();
          return el.getBoundingClientRect().right <= handle.left + 1;
        }"""), "Feed actions must remain outside the fixed Builder strip"
        folder=os.environ.get("ACL3370_SHOTS")
        if folder:
            path=Path(folder); path.mkdir(parents=True,exist_ok=True)
            section.screenshot(path=str(path/f"opf-integrated-{role}-{width}.png"))
    finally: context.close()


def test_country_first_separates_totals_and_missing_country(browser):
    data = payload("team_lead")
    data["groups"][0]["people"][0]["accounts"][0]["country"] = "Japan"
    for row in data["groups"][1]["people"][0]["accounts"]:
        row["country"] = None
    context, page, _, _, errors = opened(browser, 390, data)
    try:
        countries = page.locator("#opf-groups > .opf-country")
        expect(countries).to_have_count(2)
        expect(countries.first.locator(":scope > summary")).to_contain_text("Japan")
        expect(countries.first.locator(":scope > summary")).to_contain_text("USD 15")
        expect(countries.last.locator(":scope > summary")).to_contain_text("Unassigned country")
        expect(countries.last.locator(":scope > summary")).to_contain_text("Analytics unavailable")
        expect(countries.last.locator("[data-opf-account]")).to_have_count(2)
        assert not errors
    finally: context.close()


def test_builder_uses_current_feed_and_discards_revoked_controls(browser):
    context, page, state, calls, errors = opened(browser, 1280, payload("buyer"), builder=True)
    try:
        slot = page.locator(".acl-bh-slot")
        button = slot.locator('[data-opf-action="open_profile"]')
        expect(button).to_be_enabled()
        button.click()
        page.wait_for_function("() => !!document.querySelector('.acl-bh-slot button:not(:disabled)')")
        assert [kind for kind, _ in calls] == ["open"]
        state["status"] = 403
        page.locator("#opf-refresh").click()
        expect(slot.locator("button")).to_have_count(0)
        assert not errors
    finally:
        context.close()

def test_admin_sees_two_leads_and_filtered_totals_without_switching(browser):
    data = payload("admin")
    for index, team in enumerate(data["groups"][:2]):
        member = team["people"][0]
        lead = {"id": f"lead-{index}", "label": ("West lead", "East lead")[index], "role": "team_lead",
                "accounts": [], "memberships": [{"id": team["id"].split(":")[1], "role": "lead",
                                                  "name": team["label"]}]}
        team["people"].insert(0, lead)
        for row in member["accounts"]:
            row["metrics"] = {"spend": [{"currency": "USD", "value": 60}], "leads": 4, "ftd": 1}
    first = data["groups"][0]["people"][1]["accounts"]
    first[1]["metrics"] = {"spend": [{"currency": "USD", "value": 40}], "leads": 6, "ftd": 4}
    first.append(deepcopy(first[0]))
    context, page, _, _, errors = opened(browser, 1280, data)
    try:
        expect(page.locator(".opf-country .opf-leads")).to_have_count(2)
        expect(page.locator(".opf-account")).to_have_count(4)
        section = page.locator('[data-opf-group="team:alpha"]')
        section.locator(":scope > summary").click()
        lead = section.locator(".opf-leads > summary")
        for text in ("West lead", "USD 100", "CPL USD 10", "CPA USD 20", "CR 50%"):
            expect(lead).to_contain_text(text)
        page.get_by_role("searchbox").fill("East lead")
        expect(page.locator(".opf-leads")).to_have_count(1)
        expect(page.locator("#opf-summary")).to_contain_text("USD 60")
        expect(page.locator('[data-opf-account="row-2"]')).to_have_count(0)
        assert not errors
    finally:
        context.close()
