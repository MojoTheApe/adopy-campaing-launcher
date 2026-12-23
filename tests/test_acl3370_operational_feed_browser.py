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
    return dict(BINDING, profile_id=BINDING["profile_id"] if index == 1 else f"{index:032x}", key=f"row-{index}", account_name=name, country="MX", canonical_id=str(100+index),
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
    for row in rows:
        row["user_email"] = who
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


def opened(browser,width,data, *, builder=False, report=None):
    context=browser.new_context(viewport={"width":width,"height":820})
    page=context.new_page()
    errors=[]; calls=[]; state={"data":data,"status":200}
    page.on("pageerror",lambda error:errors.append(str(error)))
    html='<!doctype html><html><head><meta charset="UTF-8"></head><body><input type="search" id="amap-search-all">'+templates.env.get_template("_operational_feed.html").render()+'</body></html>'
    if report is not None:
        html = report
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
        elif report is not None and r.request.resource_type=="script":
            r.fulfill(content_type="application/javascript",body="")
        elif report is not None: r.fulfill(json={"files":[],"profiles":[],"rows":[],"accounts":{},"waiting":False})
        else: r.fulfill(status=404,body="")
    page.route("**/*",route); page.goto("https://acl.test/")
    page.locator(".opf-country").first.wait_for()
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
        expect(own).to_be_visible()
        assert "USD 15" in own.inner_text() and "EUR 2" in own.inner_text()
        assert "2026-12-01 to 2026-12-07" in page.locator('#opf-period').inner_text()
        own.get_by_role("button",name="Own account").click()
        assert own.get_attribute("aria-current")=="true"
        own.get_by_role("button",name="Prepare Builder").click()
        page.get_by_text("Account prepared in the current workspace.").wait_for()
        own.get_by_role("button",name="Open",exact=True).click()
        page.get_by_text("Synthetic profile opened").wait_for()
        expect(own.get_by_role("button", name="Open", exact=True)).to_be_disabled()
        assert calls==[("prepare",{"assignment_ref":f"{1:064x}"}),
                       ("open", {"profile_id":[BINDING["profile_id"]],"folder_id":[BINDING["folder_id"]],
                                  "instance":["A"],"assignment_ref":[f"{1:064x}"]})]
        if role!="buyer":
            team=page.locator('[data-team="team:alpha"]')
            assert not team.evaluate("el => el.open")
            team.locator(":scope > summary").focus(); page.keyboard.press("Enter")
            assert team.evaluate("el => el.open")
            person=team.locator(".opf-person").first
            person.locator(":scope > summary").focus(); page.keyboard.press("Enter")
            expect(team.get_by_text("Team account",exact=True)).to_be_visible()
            assert team.get_by_role("button",name="Open",exact=True).first.is_disabled()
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
        assert page.locator('#aov.opf').evaluate("el => el.scrollWidth <= el.clientWidth + 2")
        row=page.locator('.opf-account').first
        assert row.evaluate("el => el.scrollWidth <= el.clientWidth + 2")
        page.locator('[data-opf-filter="ready"]').click()
        expect(page.locator('.opf-account')).to_have_count(1)
        screenshot(page,"opf-buyer-mobile.png")
        state["data"]={**payload("buyer"),"groups":[],"summary":summary([])}
        page.get_by_role("button",name="Refresh",exact=True).click()
        expect(page.get_by_text("No accounts match.")).to_be_visible()
        page.locator('[data-opf-filter="all"]').click()
        expect(page.get_by_text("No accounts are assigned in your current scope.")).to_be_visible()
        assert not errors,errors
    finally: context.close()


def test_full_report_web_includes_operational_and_readonly_analytics_desktop_keeps_original(monkeypatch):
    monkeypatch.delenv("ACL_WEB_USER",raising=False)
    desktop=_page_html("api")
    assert 'id="operational-feed"' not in desktop and 'id="buyer-feed"' in desktop
    monkeypatch.setenv("ACL_WEB_USER",EMAIL)
    web=_page_html("api")
    assert 'id="aov"' in web and 'id="opf-groups"' in web
    assert 'class="gstrip"' in desktop and '/static/buyer_feed.js' in desktop
    for removed in ('id="operational-feed"', 'id="buyer-feed"', 'Buyer analytics feed', 'Operational accounts',
                    '/static/buyer_feed.js', 'id="shared-goals"', 'class="gstrip"', 'id="opf-filters"'):
        assert removed not in web
    assert 'id="cbd-root"' in web and 'id="view-home"' in web


@pytest.mark.parametrize("width,role",[(1280,"admin"),(390,"buyer")])
def test_integrated_report_preview_uses_existing_theme(browser,monkeypatch,width,role,tmp_path):
    from src.web import account_links as links, app as web
    from tests._home_overview_site import build_amap
    from test_web_drill import _MOCK_REPORT, _render_html

    monkeypatch.setattr(links, "get_local_config_dir", lambda: str(tmp_path))
    monkeypatch.setattr(links, "get_ad_account_map_path", lambda: str(tmp_path / "synthetic.csv"))
    monkeypatch.setattr(web, "get_ad_account_map_path", lambda: str(tmp_path / "synthetic.csv"))
    amap = build_amap(web, links, monkeypatch, {"Mexico":[("Own account",15,"","",0)]})
    period = dict(date_from="2026-12-01",date_to="2026-12-07",span="custom")
    amap.update(period,dates=["2026-12-01"])
    comparison = {"you":dict(spend=15, leads=3, ftds=0), "others":dict(spend=22, leads=5, ftds=1),
                  "unattributed":{}}
    kpis = web._home_kpis({**_MOCK_REPORT,"countries":[{"workbench":{"slices":{"":{"compare":comparison}}}}]})
    for key, val in dict(account_map=amap, period=period, home_kpis=kpis,
                         campaign_table_api=lambda:True, shared_builder_enabled=lambda:True).items():
        monkeypatch.setitem(templates.env.globals,key,val)
    monkeypatch.setenv("ACL_WEB_USER",EMAIL)
    html=_render_html(_MOCK_REPORT, fb_backend="api")
    context=browser.new_context(viewport={"width":width,"height":900})
    page=context.new_page()
    data=payload(role)
    def route(r):
        from urllib.parse import urlparse
        path=urlparse(r.request.url).path
        if r.request.resource_type=="document": return r.fulfill(content_type="text/html",body=html)
        if path=="/api/operational-feed": return r.fulfill(json=data)
        if path.startswith("/static/"):
            asset=ROOT/"src/web/static"/Path(path).name
            if asset.is_file(): return r.fulfill(path=str(asset))
        if r.request.resource_type=="script": return r.fulfill(content_type="application/javascript",body="")
        return r.fulfill(json={"files":[],"profiles":[],"rows":[],"accounts":{},"waiting":False})
    try:
        page.route("**/*",route); page.goto("https://acl.test/")
        section=page.locator("#aov.opf")
        expect(section).to_be_visible()
        section.locator(".opf-country").first.wait_for()
        if role=="admin":
            team=section.locator('[data-team="team:alpha"]')
            team.locator(":scope > summary").click(); team.locator(".opf-person > summary").click()
        expect(page.locator("#work-identity")).to_contain_text(EMAIL)
        expect(page.locator("#home-kpis")).to_be_visible()
        expect(page.locator("#opf-add")).to_be_visible()
        expect(page.locator("#amap-new-country,#ual-add,#mb-root,#la-root,#buyer-feed,#shared-goals,#operational-feed")).to_have_count(0)
        expect(page.locator("#amap-slot .aov-table [data-opf-account='row-1']")).to_have_count(1)
        expect(section.get_by_role("button", name="Open", exact=True).last).to_be_enabled()
        section.scroll_into_view_if_needed()
        assert section.evaluate("el => el.scrollWidth <= el.clientWidth + 2")
        assert section.evaluate("""el => {
          const handle=document.getElementById('cbd-handle').getBoundingClientRect();
          return el.getBoundingClientRect().right <= handle.left + 1;
        }"""), "Feed actions must remain outside the fixed Builder strip"
        page.evaluate("() => { window.scrollTo({top:0,behavior:'instant'}); return new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))); }")
        assert page.locator(".sidebar").bounding_box()["y"] < 400
        folder=os.environ.get("ACL3370_SHOTS")
        if folder:
            path=Path(folder); path.mkdir(parents=True,exist_ok=True)
            page.screenshot(path=str(path/f"opf-integrated-{role}-{width}.png"), full_page=True)
        search = page.locator("#amap-search-all")
        expect(search).to_be_visible()
        search.fill("own account")
        expect(section.locator(".opf-account")).to_have_count(1)
        expect(section.locator(".opf-country > summary")).to_contain_text("1 account · Spend USD 15")
        for view in ("compact","expanded"):
            page.locator(f'[data-aov-view="{view}"]').click()
            expect(section).to_have_attribute("data-view", view)
            expect(section.locator('[data-opf-account="row-1"] [data-opf-action=open_profile]')).to_be_visible()
        search.press("Escape")
        expect(section.locator(".opf-account")).to_have_count(4 if role=="admin" else 1)
        if role == "admin":
            section.locator('[data-opf-filter="running"]').click()
            expect(section.locator(".opf-account")).to_have_count(1)
            expect(section.locator(".opf-country > summary")).to_contain_text("1 account · Analytics unavailable")
            section.locator("#opf-refresh").click()
            expect(section.locator('[data-opf-filter="running"]')).to_have_attribute("aria-pressed","true")
        section.get_by_role("button",name="Manage campaigns").click()
        expect(page.locator(".amap-inline[data-country-name=Mexico] .amap-grid")).to_be_visible()
        expect(page.locator(".amap-inline[data-country-name=Mexico] .amap-campaigns")).to_have_count(1)
    finally: context.close()


def test_builder_uses_current_feed_and_discards_revoked_controls(browser):
    context, page, state, calls, errors = opened(browser, 1280, payload("buyer"), builder=True)
    try:
        slot = page.locator(".acl-bh-slot")
        button = slot.locator('[data-opf-action="open_profile"]')
        expect(button).to_be_enabled()
        button.click()
        expect(button).to_be_disabled()
        assert [kind for kind, _ in calls] == ["open"]
        state["status"] = 403
        page.locator("#opf-refresh").click()
        expect(slot.locator("button")).to_have_count(0)
        assert not errors
    finally:
        context.close()


def test_partial_analytics_coverage(browser):
    data = payload("admin")
    wolves = [account(i, f"Missing {i}") for i in range(4, 42)]
    own = [account(i, f"Known {i}", "ready") for i in range(1, 4)]
    data["groups"] = [group("wolves", "Wolves", "team", "buyer@example.test", wolves),
                      group("admins", "Admin", "admin_owned", EMAIL, own)]
    data["summary"] = dict(summary(wolves + own), analytics_coverage="partial")
    context, page, _, _, errors = opened(browser, 1280, data)
    try:
        expect(page.locator(".opf-country > summary")).to_contain_text("Partial analytics (3 of 41 accounts) · Spend")
        expect(page.locator('[data-team="wolves"] > summary')).to_contain_text("Analytics unavailable")
        expect(page.locator('[data-team="admins"] > summary')).not_to_contain_text("Partial")
        assert not errors
    finally:
        context.close()

def test_empty_workbook_long_period_keeps_current_assignment_without_substituting_spend(browser,monkeypatch):
    from test_web_drill import _MOCK_REPORT, _render_html

    monkeypatch.setenv("ACL_WEB_USER", EMAIL)
    period = dict(date_from="2026-10-01", date_to="2026-12-07", span="custom")
    amap = dict(period, countries=[], dates=[], available=[], all_accounts=[])
    monkeypatch.setitem(templates.env.globals, "account_map", amap)
    monkeypatch.setitem(templates.env.globals, "period", period)
    report = _render_html({**_MOCK_REPORT, "countries":[]}, fb_backend="api")
    data = payload("buyer")
    row = data["groups"][0]["people"][0]["accounts"][0]
    row.update(country=None, stale=True)
    context, page, _, calls, errors = opened(browser,390,data,report=report)
    try:
        expect(page.locator("#opf-period")).to_contain_text("No matching daily metrics")
        expect(page.locator(".opf-country > summary")).to_contain_text("Without a country")
        expect(page.locator("#aov")).not_to_contain_text("USD 15")
        expect(page.locator(".opf-state")).to_contain_text("Stale observation")
        button = page.locator('[data-opf-action="open_profile"]')
        button.focus()
        page.keyboard.press("Enter")
        expect(page.locator("#opf-status")).to_contain_text("Synthetic profile opened")
        assert calls == [("open", {"profile_id":[BINDING["profile_id"]], "folder_id":[BINDING["folder_id"]],
                                  "instance":["A"],"assignment_ref":[row["assignment_ref"]]})]
        assert not errors, errors
    finally:
        context.close()


def test_admin_without_team_and_ambiguous_profile_never_open(browser):
    data = payload("admin")
    duplicate = account(5,"Duplicate", "ready")
    duplicate.update(profile_id=BINDING["profile_id"],country=None)
    data["groups"].append(group("without-team","Without a team","unassigned_team","another@example.test",[duplicate]))
    context,page,_,calls,errors = opened(browser,1280,data)
    try:
        expect(page.locator(".opf-country")).to_have_count(2)
        expect(page.locator('[data-team="without-team"]')).to_be_visible()
        page.get_by_role("searchbox").fill("Duplicate")
        expect(page.locator(".opf-state")).to_contain_text("Ambiguous assignment")
        expect(page.locator('[data-opf-action="open_profile"]')).to_be_disabled()
        page.get_by_role("searchbox").fill("Own account")
        expect(page.locator('[data-opf-action="open_profile"]')).to_be_disabled()
        assert not calls and not errors
    finally:
        context.close()
