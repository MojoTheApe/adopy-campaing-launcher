"""ACL-3045: трекинговая ссылка Keitaro из записи Limited_QA и панель Generate в билдере (без сети)."""
import json
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.keitaro import client as keitaro  # noqa: E402
from src.web import account_landings  # noqa: E402
from src.web import app as web_app  # noqa: E402
from src.web import limited_qa  # noqa: E402
from tests.conftest import GENERIC_CM_NAMES, write_cm_map  # noqa: E402

# ACL-3164: Keitaro and DEV Campaign Manager names come from the generic BI map of tests/conftest.py.
pytestmark = pytest.mark.usefixtures("generic_cm_map")

RID = str(uuid.uuid4())
LINK = {"offer_id": 1, "offer_ids": [1], "campaign_id": 2, "alias": "AbCd1234",
        "tracking_url": "https://t.example/AbCd1234"}


@pytest.fixture
def config(monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    write_cm_map(GENERIC_CM_NAMES)  # ACL-3164: the map lives in the per-test config folder
    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "dev")
    monkeypatch.setenv("ACL_LIMITED_QA_INTAKE_URL", "https://n8n.maragents.cloud/webhook/acm-dev-0123456789abcdef")
    monkeypatch.setenv("ACL_LIMITED_QA_TOKEN", "t" * 48)


def _record(**changes):
    row = {"request_id": RID, "status": "succeeded", "result_urls": ["https://domain.com/a", "https://domain.com/b"],
           "target_domain": "domain.com", "country": "Chile", "facebook_account": "Doc533",
           "requester_id": "Alex Alpha", "created_at": "2026-12-02T10:00:00+00:00"}
    row.update(changes)
    return limited_qa.save_request(row)


def test_stats_cm_names_resolve_to_the_keitaro_manager_code():
    assert keitaro.manager("Alex Alpha")["id"] == "1005"
    assert keitaro.manager("blake bravo")["id"] == "1107"  # написание из книги статистики
    assert keitaro.manager("1005")["id"] == "1005"
    with pytest.raises(keitaro.ValidationError, match="no Keitaro setup"):
        keitaro.manager("Somebody Else")


def test_link_is_built_from_the_stored_record_once(config, monkeypatch):
    calls = []
    monkeypatch.setattr(keitaro, "create_tracking_link", lambda *a: calls.append(a) or dict(LINK))
    stale = _record()
    done = limited_qa.create_tracking_link(RID, "Ecopetrol", "230")
    assert done["keitaro"]["name"] == (
        "Facebook_DD_LATAM - Global - FacebookDoc533 - All Brands - ES - Ecopetrol - CL - All")
    assert calls == [("1005", "LATAM", done["keitaro"]["name"],  # ACL-3111: the manager's Keitaro code
                      ["https://domain.com/a", "https://domain.com/b"], "Doc533", 230)]
    # опрос статуса, начатый раньше, не стирает ссылку, и повтор не создаёт вторую кампанию
    limited_qa.save_request(limited_qa.merge_status(stale, {"status": "succeeded"}))
    assert limited_qa.create_tracking_link(RID, "Other", "230")["keitaro"]["campaign_id"] == 2
    assert len(calls) == 1


@pytest.mark.parametrize("changes, message", [
    ({"status": "running"}, "not ready"),
    ({"result_urls": []}, "not ready"),
    ({"facebook_account": None}, "Facebook account is required"),
    ({"requester_id": "Somebody Else"}, "no Keitaro setup"),
])
def test_link_is_refused_before_anything_is_created(config, monkeypatch, changes, message):
    monkeypatch.setattr(keitaro, "create_tracking_link", lambda *a: pytest.fail("must not create"))
    _record(**changes)
    with pytest.raises(keitaro.ValidationError, match=message):
        limited_qa.create_tracking_link(RID, "Ecopetrol", 230)


def test_unsaved_campaign_is_saved_later_not_created_twice(config, monkeypatch):
    calls = []
    monkeypatch.setattr(keitaro, "create_tracking_link", lambda *a: calls.append(a) or dict(LINK))
    monkeypatch.setattr(limited_qa.time, "sleep", lambda s: None)
    _record()
    real_save = limited_qa.save_request

    def broken(record):
        raise OSError("disk full")

    monkeypatch.setattr(limited_qa, "save_request", broken)
    with pytest.raises(keitaro.KeitaroError, match="Campaign 2 was created .*AbCd1234"):
        limited_qa.create_tracking_link(RID, "Ecopetrol", 230)
    monkeypatch.setattr(limited_qa, "save_request", real_save)
    assert limited_qa.create_tracking_link(RID, "Ecopetrol", 230)["keitaro"]["campaign_id"] == 2
    assert len(calls) == 1 and limited_qa.get_request(RID)["keitaro"]["campaign_id"] == 2


def test_endpoints_report_errors_and_stay_closed_outside_dev(config, monkeypatch):
    monkeypatch.delenv(keitaro.URL_ENV, raising=False)
    monkeypatch.delenv(keitaro.KEY_ENV, raising=False)
    client = TestClient(web_app.app, base_url="http://127.0.0.1")
    assert client.get("/api/keitaro/domains", params={"requester_id": "Alex Alpha"}).status_code == 503
    monkeypatch.setattr(keitaro, "create_tracking_link", lambda *a: dict(LINK))
    _record()
    url = f"/api/limited-qa/requests/{RID}/tracking-link"
    reply = client.post(url, json={"brand": "Ecopetrol", "domain_id": 230})
    assert reply.status_code == 200 and reply.json()["keitaro"]["tracking_url"] == LINK["tracking_url"]
    assert client.post(url, json=[1]).status_code == 400
    # ACL-3177 (R2): the stored record is enough; LP duplication switched off no longer closes Keitaro
    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "prod")
    assert client.post(url, json={"brand": "x", "domain_id": 230}).status_code == 200


def test_account_domain_is_remembered_as_a_root_domain(config):
    assert account_landings.set_domain("Demo", "https://lpa.Domain.com/") == {"ok": True, "domain": "domain.com"}
    assert account_landings.get_domain("Demo") == "domain.com"
    assert account_landings.set_domain("Demo", "a/b")["ok"] is False


TEMPLATE = (ROOT / "src/web/templates/report.html").read_text(encoding="utf-8")
ROW = TEMPLATE[TEMPLATE.index("<div class=\"cb-preflight-row cb-landings\""):TEMPLATE.index("{# Account config row #}")]
ROW = (ROW.replace("{{ acc_label | e }}", "Demo").replace("{{ c.country | e }}", "Chile").replace("{{ ck | e }}", "CL")
       .replace("{{ (pf.domain or '') | e }}", "root.example")
       .replace("{{ '1' if limited_qa_enabled() else '' }}", "1")
       .replace("{{ '1' if keitaro_enabled() else '' }}", "1"))
CSS = "\n".join(line for line in TEMPLATE.splitlines() if line.lstrip().startswith(".cb-lqa"))


def test_generate_panel_sends_the_request_and_creates_the_tracking_link():
    sync_api = pytest.importorskip("playwright.sync_api")
    sent, linked = [], []
    record = {"request_id": RID, "status": "running", "target_domain": "root.example", "country": "Chile", "country_key": "CL",
              "facebook_account": "Demo", "requester_id": "Alex Alpha", "result_urls": []}
    state = {"rows": []}

    def route(r):
        url, method = r.request.url, r.request.method
        body = {}
        if url.endswith("/api/buyers"):
            body = {"buyers": ["Alex Alpha", "Casey Charlie"], "default": "Alex Alpha"}
        elif url.endswith("/api/keitaro/tracking-link"):  # ACL-3177: the standalone Keitaro link
            linked.append(json.loads(r.request.post_data))
            body = {**LINK, "name": "Campaign name", "existing": False, "note": ""}
        elif url.endswith("/api/limited-qa/requests") and method == "POST":
            sent.append(json.loads(r.request.post_data))
            state["rows"] = [record]
            body = record
        elif url.endswith("/api/limited-qa/requests"):
            body = {"requests": state["rows"]}
        elif url.endswith("/api/limited-qa/requests/" + RID):
            state["rows"] = [{**record, "status": "succeeded", "result_urls": ["https://root.example/a"]}]
            body = state["rows"][0]
        elif "/api/keitaro/domains" in url:
            body = {"domains": [{"id": 230, "name": "t.example"}]}
        elif url.endswith("/api/account-landings"):
            body = {"ok": True, "landings": [{"id": 1, "url": "https://lp.example/a", "asset": "Ecopetrol"}]}
        elif url == "http://acl.test/":
            return r.fulfill(content_type="text/html", body="<html></html>")
        r.fulfill(content_type="application/json", body=json.dumps(body))

    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except sync_api.Error as exc:
            pytest.skip(f"no browser: {exc}")
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/*", route)
        page.goto("http://acl.test/")
        page.set_content(f"<style>{CSS}</style><div>{ROW}</div>")
        page.add_script_tag(content=(ROOT / "src/web/static/account_limited_qa.js").read_text(encoding="utf-8"))
        page.add_script_tag(content=(ROOT / "src/web/static/account_keitaro_link.js").read_text(encoding="utf-8"))
        # ACL-3177: the Keitaro link is usable before any LP duplication request, in its own closed panel
        assert page.locator("[data-keitaro]").is_hidden()
        assert page.get_by_role("button", name="Keitaro link").is_enabled()
        page.get_by_role("button", name="Generate").click()
        page.wait_for_function("document.querySelector('[data-lqa-urls]').value === 'https://lp.example/a'")
        page.wait_for_function("document.querySelector('[data-lqa-manager]').value === 'Alex Alpha'")
        assert page.locator("[data-lqa-domain]").input_value() == "root.example"
        page.click("[data-lqa-go]")
        page.wait_for_function("document.querySelector('[data-lqa-msg]').textContent === 'Request sent.'")
        assert sent == [{"source_urls": ["https://lp.example/a"], "target_domain": "root.example",
                         "country": "Chile", "facebook_account": "Demo", "requester_id": "Alex Alpha"}]
        # reopening reads the status by id: the landings are ready and go to the Keitaro link block
        page.click("[data-lqa-close]")
        page.get_by_role("button", name="Generate").click()
        page.wait_for_function("document.querySelector('[data-lqa-result]').innerText.startsWith('Done')")
        page.get_by_role("button", name="Keitaro link").click()
        page.wait_for_function("document.querySelector('[data-keitaro-urls]').value === 'https://root.example/a'")
        assert page.locator("[data-keitaro-source]").inner_text() == "From LP duplication request " + RID
        page.wait_for_function("document.querySelectorAll('[data-keitaro-domains] option').length === 1")  # ACL-3111
        page.wait_for_function("document.querySelector('[data-keitaro-brand]').value === 'Ecopetrol'")
        page.fill("[data-keitaro-domain]", "t.example")
        page.click("[data-keitaro-go]")
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        # the managers list failed here (no route): the record's requester is the fallback (ACL-3111 B4)
        assert linked == [{"account": "Demo", "country": "Chile", "landing_urls": ["https://root.example/a"],
                           "brand": "Ecopetrol", "domain_id": "230", "requester_id": "Alex Alpha",
                           "source": "generated", "request_id": RID}]
        assert not errors, errors
        browser.close()


def test_generate_panel_smooth_path_acl3073():
    """ACL-3073: lazy builder, repeated press continues the original, a failed newer request hides nothing."""
    sync_api = pytest.importorskip("playwright.sync_api")
    old, new = str(uuid.uuid4()), str(uuid.uuid4())
    base = {"target_domain": "root.example", "country": "Chile", "country_key": "CL", "facebook_account": "Demo",
            "requester_id": "Alex Alpha", "result_items": []}
    done = {**base, "request_id": old, "status": "succeeded", "jira_issue_key": "MAR-1",
            "result_urls": ["https://root.example/a"], "created_at": "2026-12-06T07:57:00+00:00"}
    failed = {**base, "request_id": new, "status": "failed", "jira_issue_key": "MAR-2",
              "result_urls": [], "created_at": "2026-12-06T07:59:00+00:00"}
    state = {"rows": [failed, done], "posts": [], "linked": []}

    def route(r):
        url, method = r.request.url, r.request.method
        body = {}
        if url.endswith("/api/buyers"):
            body = {"buyers": ["Alex Alpha"], "default": "Alex Alpha"}
        elif url.endswith("/api/keitaro/tracking-link"):  # ACL-3177
            state["linked"].append(json.loads(r.request.post_data))
            body = {**LINK, "name": "Campaign name", "existing": False, "note": ""}
        elif url.endswith("/api/limited-qa/requests") and method == "POST":
            state["posts"].append(json.loads(r.request.post_data))
            body = {**done, "duplicate_of_existing": True}
        elif url.endswith("/api/limited-qa/requests"):
            body = {"requests": state["rows"]}
        elif "/api/keitaro/domains" in url:
            body = {"domains": [{"id": 230, "name": "t.example"}]}
        elif url.endswith("/api/account-landings"):
            body = {"ok": True, "landings": [{"id": 1, "url": "https://lp.example/a", "asset": "Ecopetrol"}]}
        elif url == "http://acl.test/":
            return r.fulfill(content_type="text/html", body="<html></html>")
        r.fulfill(content_type="application/json", body=json.dumps(body))

    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except sync_api.Error as exc:
            pytest.skip(f"no browser: {exc}")
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/*", route)
        page.goto("http://acl.test/")
        page.set_content(f"<style>{CSS}</style><div id='builder'></div>")
        page.add_script_tag(content=(ROOT / "src/web/static/account_limited_qa.js").read_text(encoding="utf-8"))
        page.add_script_tag(content=(ROOT / "src/web/static/account_keitaro_link.js").read_text(encoding="utf-8"))
        # (1) блок появился после загрузки (ленивый билдер): Generate включается по acl:builder-hydrated, один раз
        page.evaluate("(row) => { document.getElementById('builder').innerHTML = row;"
                      " document.dispatchEvent(new Event('acl:builder-hydrated'));"
                      " document.dispatchEvent(new Event('acl:builder-hydrated')); }", ROW)
        generate = page.get_by_role("button", name="Generate")
        assert generate.is_enabled()
        generate.click()
        assert page.locator("[data-lqa]").is_visible()  # один обработчик: панель открылась, а не открылась и закрылась
        # (3) новый запрос упал, старый готов: видны отказ и готовая копия, Keitaro — для старого запроса
        page.wait_for_function("document.querySelector('[data-lqa-result]').innerText.includes('Failed')")
        result = page.locator("[data-lqa-result]").inner_text()
        assert "Failed" in result and "https://root.example/a" in result
        # ACL-3177: the Keitaro link of a hydrated block works too (R5), with the older ready landings (R6)
        page.get_by_role("button", name="Keitaro link").click()
        page.wait_for_function("document.querySelector('[data-keitaro-urls]').value === 'https://root.example/a'")
        page.wait_for_function("document.querySelectorAll('[data-keitaro-domains] option').length === 1")  # ACL-3111
        page.fill("[data-keitaro-domain]", "t.example")
        page.click("[data-keitaro-go]")
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert [(b["source"], b["request_id"]) for b in state["linked"]] == [("generated", old)]
        # (2) повторное нажатие: без ошибки, продолжаем с оригиналом
        page.click("[data-lqa-go]")
        page.wait_for_function("document.querySelector('[data-lqa-msg]').textContent"
                               " === 'Already sent — continuing with request MAR-1.'")
        assert not page.locator("[data-lqa-msg]").evaluate("e => e.classList.contains('cb-lqa-bad')")
        assert len(state["posts"]) == 1
        assert not errors, errors
        browser.close()


def test_generate_button_waits_while_the_account_request_runs_acl3073():
    sync_api = pytest.importorskip("playwright.sync_api")
    running = {"request_id": RID, "status": "running", "target_domain": "root.example", "country": "Chile", "country_key": "CL",
               "facebook_account": "Demo", "requester_id": "Alex Alpha", "result_urls": [],
               "created_at": "2026-12-06T08:00:00+00:00"}
    state = {"status": "running", "posts": 0}

    def route(r):
        url, method = r.request.url, r.request.method
        body = {}
        if url.endswith("/api/buyers"):
            body = {"buyers": ["Alex Alpha"], "default": "Alex Alpha"}
        elif url.endswith("/api/limited-qa/requests") and method == "POST":
            state["posts"] += 1
            body = running
        elif url.endswith("/api/limited-qa/requests"):
            body = {"requests": [{**running, "status": state["status"]}]}
        elif url.endswith("/api/limited-qa/requests/" + RID):
            body = {**running, "status": state["status"],
                    "result_urls": ["https://root.example/a"] if state["status"] == "succeeded" else []}
        elif "/api/keitaro/domains" in url:
            body = {"domains": []}
        elif url.endswith("/api/account-landings"):
            body = {"ok": True, "landings": []}
        elif url == "http://acl.test/":
            return r.fulfill(content_type="text/html", body="<html></html>")
        r.fulfill(content_type="application/json", body=json.dumps(body))

    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except sync_api.Error as exc:
            pytest.skip(f"no browser: {exc}")
        page = browser.new_page()
        page.route("**/*", route)
        page.goto("http://acl.test/")
        page.set_content(f"<style>{CSS}</style><div>{ROW}</div>")
        page.add_script_tag(content=(ROOT / "src/web/static/account_limited_qa.js").read_text(encoding="utf-8"))
        page.get_by_role("button", name="Generate").click()
        page.wait_for_function("document.querySelector('[data-lqa-go]').disabled")
        assert page.locator("[data-lqa-msg]").inner_text() == "A request for this account and country is in progress."
        assert state["posts"] == 0
        # запрос закончился: повторное открытие снова разрешает отправку
        state["status"] = "succeeded"
        page.click("[data-lqa-close]")
        page.get_by_role("button", name="Generate").click()
        page.wait_for_function("!document.querySelector('[data-lqa-go]').disabled")
        assert page.locator("[data-lqa-msg]").inner_text() == ""
        browser.close()


def test_already_sent_keeps_the_panel_on_the_original_acl3073():
    """ACL-3073 review: when the returned original is not the account's newest request, the panel
    shows and polls the original, not the newest one."""
    sync_api = pytest.importorskip("playwright.sync_api")
    orig, newer = str(uuid.uuid4()), str(uuid.uuid4())
    base = {"target_domain": "root.example", "country": "Chile", "country_key": "CL", "facebook_account": "Demo",
            "requester_id": "Alex Alpha", "result_items": [], "result_urls": []}
    original = {**base, "request_id": orig, "status": "running", "jira_issue_key": "MAR-1",
                "created_at": "2026-12-06T07:57:00+00:00"}
    failed = {**base, "request_id": newer, "status": "failed", "jira_issue_key": "MAR-2",
              "created_at": "2026-12-06T07:59:00+00:00", "error": "Newer request failed."}
    state = {"polled": []}

    def route(r):
        url, method = r.request.url, r.request.method
        body = {}
        if url.endswith("/api/buyers"):
            body = {"buyers": ["Alex Alpha"], "default": "Alex Alpha"}
        elif url.endswith("/api/limited-qa/requests") and method == "POST":
            body = {**original, "duplicate_of_existing": True}
        elif url.endswith("/api/limited-qa/requests"):
            body = {"requests": [failed, original]}
        elif "/api/limited-qa/requests/" in url:
            state["polled"].append(url.rsplit("/", 1)[1])
            body = original
        elif "/api/keitaro/domains" in url:
            body = {"domains": []}
        elif url.endswith("/api/account-landings"):
            body = {"ok": True, "landings": [{"id": 1, "url": "https://lp.example/a", "asset": ""}]}
        elif url == "http://acl.test/":
            return r.fulfill(content_type="text/html", body="<html></html>")
        r.fulfill(content_type="application/json", body=json.dumps(body))

    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except sync_api.Error as exc:
            pytest.skip(f"no browser: {exc}")
        page = browser.new_page()
        page.route("**/*", route)
        page.goto("http://acl.test/")
        page.set_content(f"<style>{CSS}</style><div>{ROW}</div>")
        page.add_script_tag(content=(ROOT / "src/web/static/account_limited_qa.js").read_text(encoding="utf-8"))
        page.get_by_role("button", name="Generate").click()
        page.wait_for_function("document.querySelector('[data-lqa-result]').innerText.includes('Failed')")
        page.click("[data-lqa-go]")
        page.wait_for_function("document.querySelector('[data-lqa-result]').innerText.startsWith('In progress')")
        result = page.locator("[data-lqa-result]").inner_text()
        assert "Newer request failed." not in result
        assert page.locator("[data-lqa-msg]").inner_text() == "Already sent — continuing with request MAR-1."
        assert page.locator("[data-lqa-go]").is_disabled()
        assert state["polled"] and set(state["polled"]) == {orig}
        browser.close()


def _panel_page(sync_api, pw, route, scripts=("account_limited_qa.js",), clock_time=None, body=None):
    try:
        browser = pw.chromium.launch()
    except sync_api.Error as exc:
        pytest.skip(f"no browser: {exc}")
    page = browser.new_page()
    if clock_time is not None:
        # ACL-3081 (S1): the page's clock is fake from the start and stands still at clock_time.
        page.clock.install(time=clock_time - timedelta(seconds=1))
        page.clock.pause_at(clock_time)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route("**/*", route)
    page.goto("http://acl.test/")
    page.set_content(f"<style>{CSS}</style>" + (body if body is not None else f"<div>{ROW}</div>"))
    page.add_script_tag(content=LISTEN)
    for name in scripts:
        if name.endswith(".js"):
            page.add_script_tag(content=(ROOT / "src/web/static" / name).read_text(encoding="utf-8"))
        else:
            page.add_script_tag(content=name)  # inline code (a broken progress module)
    return browser, page, errors


def test_newer_running_request_keeps_the_button_waiting_and_failures_are_shown_acl3073():
    """Review N1/N3/N4 + N6: the row's scripts together; focused older original while a newer
    request runs; a failed resend is shown; a failed read keeps polling."""
    sync_api = pytest.importorskip("playwright.sync_api")
    orig, newer = str(uuid.uuid4()), str(uuid.uuid4())
    base = {"target_domain": "root.example", "country": "Chile", "country_key": "CL", "facebook_account": "Demo",
            "requester_id": "Alex Alpha", "result_items": [], "result_urls": []}
    original = {**base, "request_id": orig, "status": "unknown", "jira_issue_key": "MAR-1",
                "created_at": "2026-12-06T07:57:00+00:00"}
    running = {**base, "request_id": newer, "status": "running", "jira_issue_key": "MAR-2",
               "created_at": "2026-12-06T07:59:00+00:00"}
    # another tab/machine started a newer request after this panel was painted
    state = {"list_fail": False, "lists": 0, "polled": [], "posted": False}

    def route(r):
        url, method = r.request.url, r.request.method
        body, status = {}, 200
        if url.endswith("/api/buyers"):
            body = {"buyers": ["Alex Alpha"], "default": "Alex Alpha"}
        elif url.endswith("/api/limited-qa/requests") and method == "POST":
            state["posted"] = True
            body = {**original, "duplicate_of_existing": True, "resend_error": "The automation is not reachable."}
        elif url.endswith("/api/limited-qa/requests"):
            state["lists"] += 1
            if state["list_fail"]:
                body, status = {"error": "Temporarily unavailable."}, 503
            else:
                body = {"requests": [running, original] if state["posted"] else [original]}
        elif "/api/limited-qa/requests/" in url:
            state["polled"].append(url.rsplit("/", 1)[1])
            body = running if url.endswith(newer) else original
        elif "/api/keitaro/domains" in url:
            body = {"domains": []}
        elif "/api/account-landings" in url:
            body = {"ok": True, "landings": [{"id": 1, "url": "https://lp.example/a", "asset": ""}]}
        elif url == "http://acl.test/":
            return r.fulfill(content_type="text/html", body="<html></html>")
        r.fulfill(status=status, content_type="application/json", body=json.dumps(body))

    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, route,
                                            scripts=("account_landings.js", "account_limited_qa.js"))
        page.clock.install()

        def until(js, *, step_ms=100, tries=100):
            # the page's clock is fake: advance it while waiting, never sleep on real timers
            for _ in range(tries):
                if page.evaluate(js):
                    return
                page.clock.run_for(step_ms)
                page.wait_for_timeout(20)
            raise AssertionError(f"not reached: {js}")

        page.get_by_role("button", name="Generate").click()
        until("document.querySelector('[data-lqa-result]').innerText.startsWith('Needs attention')")
        page.click("[data-lqa-go]")
        until("document.querySelector('[data-lqa-msg]').textContent.includes('could not be resent')")
        assert page.locator("[data-lqa-msg]").evaluate("e => e.classList.contains('cb-lqa-bad')")
        until("document.querySelector('[data-lqa-result]').innerText.includes('Newer request')")
        result = page.locator("[data-lqa-result]").inner_text()
        assert result.startswith("Needs attention") and "In progress" in result
        assert page.locator("[data-lqa-go]").is_disabled()  # the newer request still holds the account
        assert newer in state["polled"]
        # a failed list read does not stop polling
        state["list_fail"] = True
        before = state["lists"]
        page.clock.run_for(21000)
        until(f"true")
        page.clock.run_for(21000)
        until("true")
        state["list_fail"] = False
        page.clock.run_for(21000)
        until("document.querySelector('[data-lqa-result]').innerText.includes('Newer request')")
        assert state["lists"] >= before + 3
        assert not errors, errors
        browser.close()


# ── ACL-3081: steps and timer while n8n works, 15 s polling aligned to n8n's minute check ──

T0 = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
EST = {"samples": 3, "low_s": 90, "high_s": 150, "median_s": 119}
PROD = ("account_landings.js", "lqa_progress.js", "account_limited_qa.js", "account_keitaro_link.js")
# ACL-3177: the Generate panel only offers ready landings to the Keitaro link block (acl:lqa-ready)
ANNOUNCED = "(window.__lqaReady || [])"
LISTEN = ("document.addEventListener('acl:lqa-ready', function (e) {"
          " (window.__lqaReady = window.__lqaReady || []).push(e.detail.record.request_id); });")


def _at(seconds):
    return (T0 + timedelta(seconds=seconds)).isoformat()


def _run(rid=RID, account="Demo", **changes):
    # ACL-3225 review T1 (§7a.1): the server sends country_key with every row and the template always sets
    # the block's key, so the fakes do both (an empty key is the no-key path production never takes).
    row = {"request_id": rid, "status": "running", "target_domain": "root.example", "country": "Chile",
           "country_key": "CL", "facebook_account": account, "requester_id": "Alex Alpha", "result_urls": [], "result_items": [],
           "created_at": _at(-47), "sent_at": _at(-45), "jira_issue_key": "MAR-1",
           "jira_issue_url": "https://mar.example/browse/MAR-1", "jira_status": "In Progress",
           "dispatch_state": "dispatched", "estimate": EST}
    row.update(changes)
    return row


class Panel:
    """Fake ACL routes for the Generate panel; counts status reads per request id."""

    def __init__(self, rows):
        self.rows = list(rows)
        self.status = {}          # request id -> the next status answer
        self.calls = []           # request ids of status reads, in order
        self.lists = 0
        self.hold = None          # predicate(rid, n) -> keep this status answer for later
        self.held = []
        self.hold_list = None     # predicate(n) -> keep this list answer for later
        self.held_lists = []
        self.fail = set()         # request ids whose status read answers 502
        self.posted = None        # answer to the send (POST)
        self.list_fail = None     # "502" or "abort": the list read fails

    def route(self, r):
        url, method = r.request.url, r.request.method
        body = {}
        if url.endswith("/api/buyers"):
            body = {"buyers": ["Alex Alpha"], "default": "Alex Alpha"}
        elif url.endswith("/api/keitaro/tracking-link"):  # ACL-3177
            body = {**LINK, "name": "Campaign name", "existing": False, "note": ""}
        elif url.endswith("/tracking-link"):
            body = {**self.rows[0], "keitaro": {**LINK, "name": "Campaign name"}}
        elif url.endswith("/api/limited-qa/requests") and method == "POST":
            body = self.posted or self.rows[0]
        elif url.endswith("/api/limited-qa/requests"):
            self.lists += 1
            if self.hold_list and self.hold_list(self.lists):
                self.held_lists.append(r)
                return
            if self.list_fail == "abort":
                return r.abort()
            if self.list_fail:
                return r.fulfill(status=502, content_type="application/json",
                                 body=json.dumps({"error": "Could not read the requests."}))
            body = {"requests": self.rows}
        elif "/api/limited-qa/requests/" in url:
            rid = url.rsplit("/", 1)[1]
            self.calls.append(rid)
            if self.hold and self.hold(rid, len(self.calls)):
                self.held.append(r)
                return
            if rid in self.fail:
                return r.fulfill(status=502, content_type="application/json",
                                 body=json.dumps({"error": "Could not read the DEV automation status."}))
            body = self.status.get(rid) or next(row for row in self.rows if row["request_id"] == rid)
        elif "/api/keitaro/managers" in url:  # ACL-3111: the Keitaro manager select (B3)
            body = {"managers": [{"id": "1005", "name": "Manager A", "team": "Wolves"}],
                    "logged_as": "1005", "requester": "1005"}
        elif "/api/keitaro/domains" in url:
            body = {"domains": [{"id": 230, "name": "t.example", "group": "Wolves", "own": True}]}
        elif "/api/account-landings" in url:
            body = {"ok": True, "landings": [{"id": 1, "url": "https://lp.example/a", "asset": "Ecopetrol"}]}
        elif url == "http://acl.test/":
            return r.fulfill(content_type="text/html", body="<html></html>")
        r.fulfill(content_type="application/json", body=json.dumps(body))

    def count(self, rid=RID):
        return self.calls.count(rid)


def _settle(page, js, tries=100):
    """Wait for network answers without moving the page's (paused) clock."""
    for _ in range(tries):
        if page.evaluate(js):
            return
        page.wait_for_timeout(20)
    raise AssertionError(f"not reached: {js}")


STEPS = "document.querySelector('[data-lqa-steps]')"
RESULT = "document.querySelector('[data-lqa-result]').innerText"


def _steps_text(page):
    return page.evaluate(f"{STEPS} && !{STEPS}.hidden ? {STEPS}.innerText : ''")


def test_generate_panel_shows_steps_then_result_acl3081():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Panel([_run()])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, clock_time=T0)
        page.get_by_role("button", name="Generate").click()
        _settle(page, f"{RESULT}.includes('elapsed')")
        steps = _steps_text(page)
        assert "Sent" in steps and "Jira MAR-1 · In Progress" in steps and "Creating landing pages" in steps
        assert "0:47 elapsed · usually 1.5–2.5 min" in steps
        assert page.get_by_role("link", name="Jira MAR-1").get_attribute("href") == "https://mar.example/browse/MAR-1"
        # the steps sit above the status line, which stays
        assert page.evaluate(f"{RESULT}.indexOf('Sent') < {RESULT}.indexOf('In progress · root.example · Chile')")
        page.clock.run_for(1000)
        assert "0:48 elapsed" in _steps_text(page)
        # n8n finished: on the next slot (:07) the steps go, Done, links and Keitaro appear
        fake.status[RID] = _run(status="succeeded", result_urls=["https://root.example/a"], estimate=None)
        page.clock.run_for(6200)
        _settle(page, f"{RESULT}.startsWith('Done')")
        assert _steps_text(page) == ""
        assert RID in page.evaluate(ANNOUNCED)  # ACL-3177: the ready landings go to the Keitaro link block
        assert page.locator("[data-keitaro]").is_hidden()  # ... which Generate never opens or hides
        assert page.get_by_role("link", name="https://root.example/a").is_visible()
        assert page.locator("[data-lqa-go]").is_enabled()
        assert not errors, errors
        browser.close()


def test_generate_panel_shows_stage_from_n8n_acl3081():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Panel([_run(stage="copying_landing")])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, clock_time=T0)
        page.get_by_role("button", name="Generate").click()
        _settle(page, f"{RESULT}.includes('Copying landing')")
        assert "Creating landing pages" not in _steps_text(page)
        fake.status[RID] = _run(stage="checking_links")
        page.clock.run_for(7100)
        _settle(page, f"{RESULT}.includes('checking links')")
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("created, expected", [
    (-180, "3:00 elapsed · taking a bit longer than usual"),
    (+30, "0:00 elapsed · usually 1.5–2.5 min"),
])
def test_longer_than_usual_and_never_negative_acl3081(created, expected):
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Panel([_run(created_at=_at(created))])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, clock_time=T0)
        page.get_by_role("button", name="Generate").click()
        _settle(page, f"{RESULT}.includes('elapsed')")
        assert expected in _steps_text(page)
        assert not errors, errors
        browser.close()


def _until(page, ready):
    """Playwright answers routes only while Python waits: poll the fake's counters with a deadline."""
    for _ in range(250):
        if ready():
            return
        page.wait_for_timeout(20)
    raise AssertionError("the fake API did not see the expected requests in time")


def _track_reads(page):
    """Count the request reads the page has not taken in yet, in window.__reads."""
    page.evaluate("""() => { const real = window.fetch; window.__reads = 0;
      window.fetch = function (url, opts) {
        const answer = real.apply(this, arguments);
        if ((opts && opts.method) || !String(url).startsWith('/api/limited-qa/requests')) return answer;
        window.__reads += 1;
        return answer.then((r) => { const json = r.json.bind(r);
          r.json = () => json().finally(() => { window.__reads -= 1; });
          return r; }, (e) => { window.__reads -= 1; throw e; });
      }; }""")


def _answered(page):
    """The next poll is scheduled only once the previous answer is in: wait before moving the clock."""
    _settle(page, "window.__reads === 0", tries=500)


def test_polling_is_15s_aligned_and_stops_on_close_and_finish_acl3081():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Panel([_run()])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, clock_time=T0)
        _track_reads(page)
        page.get_by_role("button", name="Generate").click()
        _settle(page, f"{RESULT}.includes('elapsed')")
        assert fake.count() == 1                    # on opening (:00)
        page.clock.run_for(6900)
        page.wait_for_timeout(100)
        assert fake.count() == 1
        page.clock.run_for(200)                     # :07
        _settle(page, "true")
        page.wait_for_timeout(100)
        _until(page, lambda: fake.count() >= 2)
        _answered(page)
        assert fake.count() == 2
        page.clock.run_for(14800)
        page.wait_for_timeout(100)
        assert fake.count() == 2
        page.clock.run_for(200)                     # :22
        page.wait_for_timeout(100)
        _until(page, lambda: fake.count() >= 3)
        _answered(page)
        assert fake.count() == 3
        # closed: no more reads and no tick
        page.click("[data-lqa-close]")
        lists = fake.lists
        page.clock.run_for(120000)
        page.wait_for_timeout(100)
        assert (fake.count(), fake.lists) == (3, lists)
        # finished: polling stops
        fake.rows = [_run(status="succeeded", result_urls=["https://root.example/a"])]
        page.get_by_role("button", name="Generate").click()
        _settle(page, f"{RESULT}.startsWith('Done')")
        lists = fake.lists
        page.clock.run_for(120000)
        page.wait_for_timeout(100)
        assert (fake.count(), fake.lists) == (3, lists)
        assert not errors, errors
        browser.close()


def test_late_stale_status_does_not_undo_done_acl3081():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Panel([_run()])
    fake.hold = lambda rid, n: n == 1          # the first status answer comes late
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, clock_time=T0)
        page.get_by_role("button", name="Generate").click()
        _settle(page, "true")
        page.wait_for_timeout(200)
        _until(page, lambda: len(fake.held) >= 1)
        assert len(fake.held) == 1
        # second refresh (Close → Generate): n8n says done
        fake.status[RID] = _run(status="succeeded", result_urls=["https://root.example/a"])
        page.click("[data-lqa-close]")
        page.get_by_role("button", name="Generate").click()
        _settle(page, f"{RESULT}.startsWith('Done')")
        # the old "running" answer arrives now: it must not repaint
        fake.held[0].fulfill(content_type="application/json", body=json.dumps(_run()))
        page.wait_for_timeout(300)
        page.clock.run_for(2000)
        page.wait_for_timeout(100)
        assert page.evaluate(RESULT).startswith("Done")
        assert page.locator("[data-lqa-go]").is_enabled()
        assert RID in page.evaluate(ANNOUNCED)
        assert _steps_text(page) == ""
        assert not errors, errors
        browser.close()


def test_two_account_panels_and_rehydrated_block_stop_their_own_polling_acl3081():
    sync_api = pytest.importorskip("playwright.sync_api")
    other = str(uuid.uuid4())
    fake = Panel([_run(), _run(rid=other, account="Other", jira_issue_key="MAR-2")])
    second = ROW.replace('data-landings-account="Demo"', 'data-landings-account="Other"')
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(
            sync_api, pw, fake.route, scripts=PROD, clock_time=T0,
            body=f"<div id='builder'>{ROW}</div><div>{second}</div>")
        _track_reads(page)
        page.get_by_role("button", name="Generate").nth(0).click()
        page.get_by_role("button", name="Generate").nth(1).click()
        _settle(page, "document.querySelectorAll('[data-lqa-steps]:not([hidden])').length === 2")
        assert "MAR-2" in page.locator("[data-lqa-steps]").nth(1).inner_text()
        page.clock.run_for(7100)
        _settle(page, "true")
        page.wait_for_timeout(100)
        _until(page, lambda: fake.count(RID) >= 2 and fake.count(other) >= 2)
        _answered(page)
        assert (fake.count(RID), fake.count(other)) == (2, 2)
        # the lazy builder rebuilds the first account: the old block is detached
        page.evaluate("(row) => { document.getElementById('builder').innerHTML = row;"
                      " document.dispatchEvent(new Event('acl:builder-hydrated')); }", ROW)
        for reads in (3, 4, 5, 6):                  # a minute in four polls, each after the previous answer
            page.clock.run_for(15000)
            _until(page, lambda: fake.count(other) >= reads)
            _answered(page)
        page.wait_for_timeout(200)
        assert fake.count(RID) == 2                 # nothing from the detached block
        _until(page, lambda: fake.count(other) >= 6)
        assert fake.count(other) == 6               # :22 :37 :52 :07
        assert not errors, errors
        browser.close()


def test_unknown_or_expired_request_shows_no_progress_acl3081():
    sync_api = pytest.importorskip("playwright.sync_api")
    unknown = _run(status="unknown", jira_issue_key=None, sent_at=None, estimate=None)
    fake = Panel([unknown])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, clock_time=T0)
        page.get_by_role("button", name="Generate").click()
        _settle(page, f"{RESULT}.includes('Not confirmed by the automation')")
        assert _steps_text(page) == ""
        assert page.evaluate("document.querySelectorAll('[data-lqa-steps]').length") == 0
        # an unknown request is read again only after a minute
        assert fake.count() == 1
        page.clock.run_for(59000)
        page.wait_for_timeout(100)
        assert fake.count() == 1
        page.clock.run_for(1500)
        page.wait_for_timeout(100)
        _until(page, lambda: fake.count() >= 2)
        assert fake.count() == 2
        # an "accepted" request that never got an answer for 3 minutes shows no progress either
        fake.rows = [_run(status="accepted", created_at=_at(-180), sent_at=None, jira_issue_key=None,
                          dispatch_state="pending")]
        page.click("[data-lqa-close]")
        page.get_by_role("button", name="Generate").click()
        _settle(page, f"{RESULT}.startsWith('Starting')")
        assert _steps_text(page) == ""
        assert not errors, errors
        browser.close()


def test_generate_works_without_progress_module_acl3081():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Panel([_run()])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, clock_time=T0,
                                            scripts=("account_landings.js", "account_limited_qa.js"))
        page.get_by_role("button", name="Generate").click()
        _settle(page, f"{RESULT}.startsWith('In progress · root.example · Chile')")
        assert page.locator("[data-lqa-go]").is_disabled()
        assert page.evaluate("document.querySelectorAll('[data-lqa-steps]').length") == 0
        fake.status[RID] = _run(status="succeeded", result_urls=["https://root.example/a"])
        page.clock.run_for(14900)
        page.wait_for_timeout(100)
        assert fake.count() == 1                    # a plain 15 s rhythm without the module
        page.clock.run_for(200)
        _settle(page, f"{RESULT}.startsWith('Done')")
        assert RID in page.evaluate(ANNOUNCED) and page.locator("[data-lqa-go]").is_enabled()
        assert not errors, errors
        browser.close()


BROKEN_MODULE = ("window.aclLqaProgress = {render: function () { throw new Error('broken render'); },"
                 " nextPollDelay: function () { throw new Error('broken delay'); }};")


def test_generate_survives_a_broken_progress_module_acl3081():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Panel([_run()])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, clock_time=T0,
                                            scripts=("account_landings.js", BROKEN_MODULE, "account_limited_qa.js",
                                                     "account_keitaro_link.js"))
        page.get_by_role("button", name="Generate").click()
        _settle(page, f"{RESULT}.startsWith('In progress · root.example · Chile')")
        assert _steps_text(page) == ""
        assert page.locator("[data-lqa-go]").is_disabled()
        fake.rows = [_run(status="succeeded", result_urls=["https://root.example/a"])]
        fake.status[RID] = fake.rows[0]
        page.clock.run_for(15100)                   # falls back to 15 s
        _settle(page, f"{RESULT}.startsWith('Done')")
        assert RID in page.evaluate(ANNOUNCED) and page.locator("[data-lqa-go]").is_enabled()
        # ACL-3177: a broken progress module touches neither the offer nor the Keitaro link
        page.get_by_role("button", name="Keitaro link").click()
        _settle(page, "document.querySelector('[data-keitaro-urls]').value === 'https://root.example/a'")
        _settle(page, "document.querySelectorAll('[data-keitaro-domains] option').length === 1")  # ACL-3111
        page.fill("[data-keitaro-domain]", "t.example")
        page.click("[data-keitaro-go]")
        _settle(page, "document.querySelector('[data-keitaro-result] a') !== null")
        assert not errors, errors
        browser.close()



def test_failed_status_read_says_so_instead_of_a_running_timer_acl3081():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Panel([_run()])
    fake.fail.add(RID)
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, clock_time=T0)
        page.get_by_role("button", name="Generate").click()
        _settle(page, f"{RESULT}.includes('Status not available right now')")
        steps = _steps_text(page)
        assert "Could not read the DEV automation status." in steps and "elapsed" not in steps
        fake.fail.clear()                            # n8n is back: the timer returns on the next slot
        page.clock.run_for(7100)
        _settle(page, f"{RESULT}.includes('elapsed')")
        assert "Status not available" not in _steps_text(page)
        assert not errors, errors
        browser.close()


def test_send_answer_is_not_overwritten_by_an_older_refresh_acl3081():
    sync_api = pytest.importorskip("playwright.sync_api")
    old = _run(rid=str(uuid.uuid4()), status="succeeded", result_urls=["https://root.example/a"],
               jira_issue_key="MAR-0", created_at=_at(-3600))
    new = _run(jira_issue_key="MAR-5")
    fake = Panel([old])
    fake.posted = new
    fake.hold_list = lambda n: n == 1                # the list read on opening comes late
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, clock_time=T0)
        page.get_by_role("button", name="Generate").click()
        _settle(page, "document.querySelector('[data-lqa-manager]').value === 'Alex Alpha'"
                      " && document.querySelector('[data-lqa-urls]').value !== ''")
        assert len(fake.held_lists) == 1
        fake.rows = [new, old]
        page.click("[data-lqa-go]")
        _settle(page, f"{RESULT}.includes('MAR-5')")
        # the old list answer (only the finished request) arrives after the send answer
        fake.held_lists[0].fulfill(content_type="application/json", body=json.dumps({"requests": [old]}))
        page.wait_for_timeout(300)
        assert "MAR-5" in page.evaluate(RESULT) and page.locator("[data-lqa-go]").is_disabled()
        before = fake.count(old["request_id"])
        page.clock.run_for(60000)
        page.wait_for_timeout(100)
        _until(page, lambda: fake.count(RID) >= 4)
        assert fake.count(old["request_id"]) == before and fake.count(RID) >= 4
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("how", ["close", "detach"])
def test_tick_stops_on_close_and_detach_acl3081(how):
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Panel([_run()])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, clock_time=T0,
                                            body=f"<div id='builder'>{ROW}</div>")
        page.evaluate("() => { const set = window.setInterval, clear = window.clearInterval; window.__ticks = new Set();"
                      " window.setInterval = (f, ms) => { const id = set(f, ms); window.__ticks.add(id); return id; };"
                      " window.clearInterval = (id) => { window.__ticks.delete(id); clear(id); }; }")
        page.get_by_role("button", name="Generate").click()
        _settle(page, f"{RESULT}.includes('0:47 elapsed')")
        assert page.evaluate("window.__ticks.size") == 1
        page.evaluate(f"window.__box = {STEPS}")
        if how == "close":
            page.click("[data-lqa-close]")
        else:
            page.evaluate("(row) => { document.getElementById('builder').innerHTML = row;"
                          " document.dispatchEvent(new Event('acl:builder-hydrated')); }", ROW)
        page.clock.run_for(3000)
        page.wait_for_timeout(50)
        assert page.evaluate("window.__ticks.size") == 0
        assert "0:47 elapsed" in page.evaluate("window.__box.innerText")
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("how", ["502", "abort"])
def test_failed_list_read_says_so_in_the_steps_acl3081(how):
    """Review F1: a failed list read must not leave the timer ticking as if n8n answered."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Panel([_run()])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, clock_time=T0)
        page.get_by_role("button", name="Generate").click()
        _settle(page, f"{RESULT}.includes('0:47 elapsed')")
        fake.list_fail = how
        page.clock.run_for(7100)                     # :07
        _settle(page, "%s.includes('Status not available right now')" % RESULT)
        assert "elapsed" not in _steps_text(page)
        page.clock.run_for(3000)                     # the tick keeps the mark
        assert "Status not available right now" in _steps_text(page)
        fake.list_fail = None
        page.clock.run_for(12000)                    # :22 — a good read clears it
        _settle(page, f"{RESULT}.includes('elapsed')")
        assert "Status not available" not in _steps_text(page)
        assert not errors, errors
        browser.close()


def test_late_failed_list_read_after_reopening_is_ignored_acl3081():
    """Review gap: the refresh .catch seq guard. An old read that fails after Close → Generate is ignored."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Panel([_run()])
    fake.hold_list = lambda n: n == 1                # the list read on the first opening hangs
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, clock_time=T0)
        warnings = []
        page.on("console", lambda m: warnings.append(m.text) if m.type == "warning" else None)
        page.get_by_role("button", name="Generate").click()
        _until(page, lambda: len(fake.held_lists) == 1)
        page.click("[data-lqa-close]")
        page.get_by_role("button", name="Generate").click()
        _settle(page, f"{RESULT}.includes('0:47 elapsed')")
        assert fake.count() == 1
        fake.held_lists[0].abort()                   # the old read fails only now
        page.wait_for_timeout(300)
        assert not [w for w in warnings if "refresh failed" in w], warnings
        assert "Status not available" not in _steps_text(page)
        page.clock.run_for(6800)
        page.wait_for_timeout(100)
        assert fake.count() == 1                     # no extra read from the old refresh
        page.clock.run_for(300)                      # :07
        _until(page, lambda: fake.count() >= 2)
        page.wait_for_timeout(100)
        assert fake.count() == 2
        assert not errors, errors
        browser.close()


def test_finished_duplicate_answer_is_not_undone_by_a_late_list_acl3081():
    """Review gap: seq++ on the send answer. A finished duplicate starts no refresh of its own."""
    sync_api = pytest.importorskip("playwright.sync_api")
    running = _run()
    finished = _run(status="succeeded", result_urls=["https://root.example/a"], duplicate_of_existing=True)
    fake = Panel([running])
    fake.posted = finished
    fake.hold_list = lambda n: n == 1                # the list read on opening comes late
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, clock_time=T0)
        page.get_by_role("button", name="Generate").click()
        _settle(page, "document.querySelector('[data-lqa-manager]').value === 'Alex Alpha'"
                      " && document.querySelector('[data-lqa-urls]').value !== ''")
        _until(page, lambda: len(fake.held_lists) == 1)
        page.click("[data-lqa-go]")
        _settle(page, f"{RESULT}.startsWith('Done')")
        assert fake.lists == 1                       # the finished answer started no refresh
        # the old list answer (the request still running) arrives after the send answer
        fake.held_lists[0].fulfill(content_type="application/json", body=json.dumps({"requests": [running]}))
        page.wait_for_timeout(300)
        page.clock.run_for(20000)
        page.wait_for_timeout(100)
        assert page.evaluate(RESULT).startswith("Done")
        assert fake.count() == 0
        assert page.locator("[data-lqa-go]").is_enabled()
        assert RID in page.evaluate(ANNOUNCED)
        assert not errors, errors
        browser.close()


def test_block_without_a_country_key_keeps_the_account_wide_requests_acl3225():
    """ACL-3225 review T1: every other test here runs a block keyed "CL" with rows keyed "CL", as production
    does. This one keeps the no-key path explicit: a block whose country has no key (``country_key`` gives
    "") shows the account's requests whatever their key, as before ACL-3225."""
    sync_api = pytest.importorskip("playwright.sync_api")
    row = ROW.replace('data-landings-country-key="CL"', 'data-landings-country-key=""')
    assert row != ROW
    fake = Panel([_run(status="succeeded", result_urls=["https://root.example/a"], country="Mexico",
                       country_key="MX")])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, clock_time=T0,
                                            body=f"<div>{row}</div>")
        page.get_by_role("button", name="Generate").click()
        _settle(page, f"{RESULT}.includes('https://root.example/a')")
        assert not errors, errors
        browser.close()
