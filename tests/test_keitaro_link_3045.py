"""ACL-3045: трекинговая ссылка Keitaro из записи Limited_QA и панель Generate в билдере (без сети)."""
import json
import sys
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.keitaro import client as keitaro  # noqa: E402
from src.web import account_landings  # noqa: E402
from src.web import app as web_app  # noqa: E402
from src.web import limited_qa  # noqa: E402

RID = str(uuid.uuid4())
LINK = {"offer_id": 1, "offer_ids": [1], "campaign_id": 2, "alias": "AbCd1234",
        "tracking_url": "https://t.example/AbCd1234"}


@pytest.fixture
def config(monkeypatch, tmp_path):
    monkeypatch.setenv("ACL_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "dev")
    monkeypatch.setenv("ACL_LIMITED_QA_INTAKE_URL", "https://n8n.maragents.cloud/webhook/acm-dev-0123456789abcdef")
    monkeypatch.setenv("ACL_LIMITED_QA_TOKEN", "t" * 48)


def _record(**changes):
    row = {"request_id": RID, "status": "succeeded", "result_urls": ["https://domain.com/a", "https://domain.com/b"],
           "target_domain": "domain.com", "country": "Chile", "facebook_account": "Doc533",
           "requester_id": "Dan Dicker", "created_at": "2026-12-02T10:00:00+00:00"}
    row.update(changes)
    return limited_qa.save_request(row)


def test_stats_cm_names_resolve_to_the_keitaro_manager_code():
    assert keitaro.manager("Dan Dicker")["id"] == "1005"
    assert keitaro.manager("yotam balteriski")["id"] == "1107"  # написание из книги статистики
    assert keitaro.manager("1106")["id"] == "1106"
    with pytest.raises(keitaro.ValidationError, match="no Keitaro setup"):
        keitaro.manager("Somebody Else")


def test_link_is_built_from_the_stored_record_once(config, monkeypatch):
    calls = []
    monkeypatch.setattr(keitaro, "create_tracking_link", lambda *a: calls.append(a) or dict(LINK))
    stale = _record()
    done = limited_qa.create_tracking_link(RID, "Ecopetrol", "230")
    assert done["keitaro"]["name"] == (
        "Facebook_DD_LATAM - Global - FacebookDoc533 - All Brands - ES - Ecopetrol - CL - All")
    assert calls == [("Dan Dicker", "LATAM", done["keitaro"]["name"],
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
    assert client.get("/api/keitaro/domains", params={"requester_id": "Dan Dicker"}).status_code == 503
    monkeypatch.setattr(keitaro, "create_tracking_link", lambda *a: dict(LINK))
    _record()
    url = f"/api/limited-qa/requests/{RID}/tracking-link"
    reply = client.post(url, json={"brand": "Ecopetrol", "domain_id": 230})
    assert reply.status_code == 200 and reply.json()["keitaro"]["tracking_url"] == LINK["tracking_url"]
    assert client.post(url, json=[1]).status_code == 400
    monkeypatch.setenv("ACL_LIMITED_QA_ENV", "prod")
    assert client.post(url, json={"brand": "x", "domain_id": 230}).status_code == 503


def test_account_domain_is_remembered_as_a_root_domain(config):
    assert account_landings.set_domain("Demo", "https://lpa.Domain.com/") == {"ok": True, "domain": "domain.com"}
    assert account_landings.get_domain("Demo") == "domain.com"
    assert account_landings.set_domain("Demo", "a/b")["ok"] is False


TEMPLATE = (ROOT / "src/web/templates/report.html").read_text(encoding="utf-8")
ROW = TEMPLATE[TEMPLATE.index("<div class=\"cb-preflight-row cb-landings\""):TEMPLATE.index("{# Account config row #}")]
ROW = (ROW.replace("{{ acc_label | e }}", "Demo").replace("{{ c.country | e }}", "Chile")
       .replace("{{ (pf.domain or '') | e }}", "root.example")
       .replace("{{ '1' if limited_qa_enabled() else '' }}", "1"))
CSS = "\n".join(line for line in TEMPLATE.splitlines() if line.lstrip().startswith(".cb-lqa"))


def test_generate_panel_sends_the_request_and_creates_the_tracking_link():
    sync_api = pytest.importorskip("playwright.sync_api")
    sent, linked = [], []
    record = {"request_id": RID, "status": "running", "target_domain": "root.example", "country": "Chile",
              "facebook_account": "Demo", "requester_id": "Dan Dicker", "result_urls": []}
    state = {"rows": []}

    def route(r):
        url, method = r.request.url, r.request.method
        body = {}
        if url.endswith("/api/buyers"):
            body = {"buyers": ["Dan Dicker", "Udi Levin"], "default": "Dan Dicker"}
        elif url.endswith("/tracking-link"):
            linked.append(json.loads(r.request.post_data))
            body = {**state["rows"][0], "keitaro": {**LINK, "name": "Campaign name"}}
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
        assert not page.locator("[data-keitaro]").is_visible()
        page.get_by_role("button", name="Generate").click()
        page.wait_for_function("document.querySelector('[data-lqa-urls]').value === 'https://lp.example/a'")
        page.wait_for_function("document.querySelector('[data-lqa-manager]').value === 'Dan Dicker'")
        assert page.locator("[data-lqa-domain]").input_value() == "root.example"
        page.click("[data-lqa-go]")
        page.wait_for_function("document.querySelector('[data-lqa-msg]').textContent === 'Request sent.'")
        assert sent == [{"source_urls": ["https://lp.example/a"], "target_domain": "root.example",
                         "country": "Chile", "facebook_account": "Demo", "requester_id": "Dan Dicker"}]
        # повторное открытие читает статус по id: лендинги готовы, появляется блок Keitaro
        page.click("[data-lqa-close]")
        page.get_by_role("button", name="Generate").click()
        page.locator("[data-keitaro]").wait_for()
        page.wait_for_function("document.querySelectorAll('[data-keitaro-domain] option').length === 2")
        assert page.locator("[data-keitaro-brand]").input_value() == "Ecopetrol"
        page.select_option("[data-keitaro-domain]", "230")
        page.click("[data-keitaro-go]")
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert linked == [{"brand": "Ecopetrol", "domain_id": "230"}]
        assert not errors, errors
        browser.close()


def test_generate_panel_smooth_path_acl3073():
    """ACL-3073: lazy builder, repeated press continues the original, a failed newer request hides nothing."""
    sync_api = pytest.importorskip("playwright.sync_api")
    old, new = str(uuid.uuid4()), str(uuid.uuid4())
    base = {"target_domain": "root.example", "country": "Chile", "facebook_account": "Demo",
            "requester_id": "Dan Dicker", "result_items": []}
    done = {**base, "request_id": old, "status": "succeeded", "jira_issue_key": "MAR-1",
            "result_urls": ["https://root.example/a"], "created_at": "2026-12-06T07:57:00+00:00"}
    failed = {**base, "request_id": new, "status": "failed", "jira_issue_key": "MAR-2",
              "result_urls": [], "created_at": "2026-12-06T07:59:00+00:00"}
    state = {"rows": [failed, done], "posts": [], "linked": []}

    def route(r):
        url, method = r.request.url, r.request.method
        body = {}
        if url.endswith("/api/buyers"):
            body = {"buyers": ["Dan Dicker"], "default": "Dan Dicker"}
        elif url.endswith("/tracking-link"):
            state["linked"].append(url)
            body = {**done, "keitaro": {**LINK, "name": "Campaign name"}}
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
        # (1) блок появился после загрузки (ленивый билдер): Generate включается по acl:builder-hydrated, один раз
        page.evaluate("(row) => { document.getElementById('builder').innerHTML = row;"
                      " document.dispatchEvent(new Event('acl:builder-hydrated'));"
                      " document.dispatchEvent(new Event('acl:builder-hydrated')); }", ROW)
        generate = page.get_by_role("button", name="Generate")
        assert generate.is_enabled()
        generate.click()
        assert page.locator("[data-lqa]").is_visible()  # один обработчик: панель открылась, а не открылась и закрылась
        # (3) новый запрос упал, старый готов: видны отказ и готовая копия, Keitaro — для старого запроса
        page.locator("[data-keitaro]").wait_for()
        result = page.locator("[data-lqa-result]").inner_text()
        assert "Failed" in result and "https://root.example/a" in result
        page.wait_for_function("document.querySelectorAll('[data-keitaro-domain] option').length === 2")
        page.select_option("[data-keitaro-domain]", "230")
        page.click("[data-keitaro-go]")
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert state["linked"] == [f"http://acl.test/api/limited-qa/requests/{old}/tracking-link"]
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
    running = {"request_id": RID, "status": "running", "target_domain": "root.example", "country": "Chile",
               "facebook_account": "Demo", "requester_id": "Dan Dicker", "result_urls": [],
               "created_at": "2026-12-06T08:00:00+00:00"}
    state = {"status": "running", "posts": 0}

    def route(r):
        url, method = r.request.url, r.request.method
        body = {}
        if url.endswith("/api/buyers"):
            body = {"buyers": ["Dan Dicker"], "default": "Dan Dicker"}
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
        assert page.locator("[data-lqa-msg]").inner_text() == "A request for this account is in progress."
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
    base = {"target_domain": "root.example", "country": "Chile", "facebook_account": "Demo",
            "requester_id": "Dan Dicker", "result_items": [], "result_urls": []}
    original = {**base, "request_id": orig, "status": "running", "jira_issue_key": "MAR-1",
                "created_at": "2026-12-06T07:57:00+00:00"}
    failed = {**base, "request_id": newer, "status": "failed", "jira_issue_key": "MAR-2",
              "created_at": "2026-12-06T07:59:00+00:00", "error": "Newer request failed."}
    state = {"polled": []}

    def route(r):
        url, method = r.request.url, r.request.method
        body = {}
        if url.endswith("/api/buyers"):
            body = {"buyers": ["Dan Dicker"], "default": "Dan Dicker"}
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


def _panel_page(sync_api, pw, route, scripts=("account_limited_qa.js",)):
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
    for name in scripts:
        page.add_script_tag(content=(ROOT / "src/web/static" / name).read_text(encoding="utf-8"))
    return browser, page, errors


def test_newer_running_request_keeps_the_button_waiting_and_failures_are_shown_acl3073():
    """Review N1/N3/N4 + N6: the row's scripts together; focused older original while a newer
    request runs; a failed resend is shown; a failed read keeps polling."""
    sync_api = pytest.importorskip("playwright.sync_api")
    orig, newer = str(uuid.uuid4()), str(uuid.uuid4())
    base = {"target_domain": "root.example", "country": "Chile", "facebook_account": "Demo",
            "requester_id": "Dan Dicker", "result_items": [], "result_urls": []}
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
            body = {"buyers": ["Dan Dicker"], "default": "Dan Dicker"}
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
