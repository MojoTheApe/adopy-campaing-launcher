"""ACL-3177: the Keitaro link block of the Landings row, with ALL of the row's scripts and fake routes only.

LP duplication (n8n DEV) unconfigured, unconfirmed, failed or never answering must never hide or disable it;
typed landing URLs are never replaced by a later LP duplication result without the buyer pressing "Use".
No network, no DNS; hosts are *.example.
"""
import json
import socket
import uuid

import pytest
import requests

from tests.test_keitaro_link_3045 import LINK, PROD, RESULT, ROOT, ROW, T0, Panel, _panel_page, _run, _settle

KT_MSG = "document.querySelector('[data-keitaro-msg]').textContent"
URLS_BOX = "document.querySelector('[data-keitaro-urls]').value"
SOURCE = "document.querySelector('[data-keitaro-source]').textContent"
OPTIONS = "document.querySelectorAll('[data-keitaro-domains] option').length"
TYPED = "https://lp.typed.example/a\nhttps://lp.typed.example/b"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("ACL-3177 tests must not reach the network")

    monkeypatch.setattr(requests, "request", refuse)
    monkeypatch.setattr(requests.Session, "request", refuse)
    real = socket.getaddrinfo

    def dns(host, *a, **kw):
        if host in (None, "localhost", "127.0.0.1", "::1"):
            return real(host, *a, **kw)
        raise AssertionError(f"ACL-3177 tests must not resolve {host}")

    monkeypatch.setattr(socket, "getaddrinfo", dns)


class Fake(Panel):
    """The Generate fake plus the standalone Keitaro route; records every link body."""

    def __init__(self, rows):
        super().__init__(rows)
        self.links = []
        self.link_answers = []     # (status, body) answered in order; then a fresh link
        self.posts = []

    def route(self, r):
        url, method = r.request.url, r.request.method
        if url.endswith("/api/keitaro/tracking-link"):
            sent = json.loads(r.request.post_data)
            self.links.append(sent)
            if self.link_answers:
                status, body = self.link_answers.pop(0)
            else:
                status, body = 200, {**LINK, "name": "Campaign name", "manager": "Manager A",
                                     "existing": False, "note": ""}
            return r.fulfill(status=status, content_type="application/json", body=json.dumps(body))
        if url.endswith("/api/limited-qa/requests") and method == "POST":
            self.posts.append(json.loads(r.request.post_data))
        return super().route(r)


def _body(row=ROW, tracking=""):
    return (f"<div class='cb-preflight-body'><input type='url' name='tracking_link' value='{tracking}'>"
            f"<div>{row}</div></div>")


def _open_kt(page):
    page.get_by_role("button", name="Keitaro link").click()
    page.locator("[data-keitaro]").wait_for()


def _create(page, domain="t.example"):
    _settle(page, f"{OPTIONS} === 1")
    page.fill("[data-keitaro-domain]", domain)
    page.click("[data-keitaro-go]")


def _unknown(**changes):
    return _run(status="unknown", result_urls=[], error="The LP duplication automation (n8n DEV) did not answer "
                "within 35 s; it may still have received the request. Retry uses the same request ID.", **changes)


def test_keitaro_link_from_typed_urls_while_lp_duplication_is_unknown():
    """The owner's state: the request is unknown and its resend failed; the Keitaro link still works."""
    sync_api = pytest.importorskip("playwright.sync_api")
    rec = _unknown()
    fake = Fake([rec])
    fake.posted = {**rec, "duplicate_of_existing": True,
                   "resend_error": "The LP duplication automation (n8n DEV) could not be reached (connection failed)."}
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_body(), clock_time=T0)
        page.get_by_role("button", name="Generate").click()
        _settle(page, f"{RESULT}.includes('Not confirmed by the automation')")
        result = page.evaluate(RESULT)
        assert rec["request_id"] in result and 'create the Keitaro link by hand with "Keitaro link"' in result
        page.click("[data-lqa-go]")
        _settle(page, "document.querySelector('[data-lqa-msg]').textContent.includes('could not be resent')")
        assert rec["request_id"] in page.locator("[data-lqa-msg]").inner_text()  # the full id, not 8 characters
        # the Keitaro link is enabled and takes typed URLs
        assert page.get_by_role("button", name="Keitaro link").is_enabled()
        _open_kt(page)
        _settle(page, f"{SOURCE} === 'Type the landing URLs, one per line.'")
        page.fill("[data-keitaro-urls]", TYPED)
        assert page.evaluate(SOURCE) == "Typed by hand"
        _create(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert fake.links == [{"account": "Demo", "country": "Chile",
                               "landing_urls": ["https://lp.typed.example/a", "https://lp.typed.example/b"],
                               "brand": "Ecopetrol", "domain_id": "230", "requester_id": "1005", "source": "manual"}]
        assert page.evaluate(KT_MSG).startswith("Tracking link created.")
        assert page.locator("[data-lqa-go]").is_enabled()
        assert not errors, errors
        browser.close()


def test_keitaro_link_prefills_from_ready_generate_record():
    sync_api = pytest.importorskip("playwright.sync_api")
    ready = _run(status="succeeded", result_urls=["https://root.example/a", "https://root.example/b"])
    fake = Fake([ready])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_body())
        _open_kt(page)
        _settle(page, f"{URLS_BOX} === 'https://root.example/a\\nhttps://root.example/b'")
        assert page.evaluate(SOURCE) == "From LP duplication request " + ready["request_id"]
        _create(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert [(b["source"], b.get("request_id"), b["landing_urls"]) for b in fake.links] == [
            ("generated", ready["request_id"], ready["result_urls"])]
        assert not errors, errors
        browser.close()


def test_typed_urls_are_never_replaced_by_a_later_lp_duplication_result():
    sync_api = pytest.importorskip("playwright.sync_api")
    running = _run()
    fake = Fake([running])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_body(), clock_time=T0)
        _open_kt(page)
        page.fill("[data-keitaro-urls]", TYPED)
        page.get_by_role("button", name="Generate").click()
        # n8n finishes: the Generate panel offers the landings; the typed ones stay, a button offers the others
        done = _run(status="succeeded", result_urls=["https://root.example/a"], estimate=None)
        fake.status[running["request_id"]] = done
        page.clock.run_for(16000)
        _settle(page, f"{RESULT}.startsWith('Done')")
        _settle(page, "!document.querySelector('[data-keitaro-use]').hidden")
        assert page.evaluate(URLS_BOX) == TYPED
        assert page.evaluate(SOURCE) == "Typed by hand"
        use = page.locator("[data-keitaro-use]")
        assert use.inner_text() == "Use the URLs of LP duplication request " + running["request_id"]
        use.click()
        assert page.evaluate(URLS_BOX) == "https://root.example/a"
        assert page.evaluate(SOURCE) == "From LP duplication request " + running["request_id"]
        assert use.is_hidden()
        assert not errors, errors
        browser.close()


def test_late_n8n_answer_fills_an_empty_box_end_to_end():
    """A11: unknown -> running -> succeeded on later polls; the open Keitaro panel then fills itself."""
    sync_api = pytest.importorskip("playwright.sync_api")
    rec = _unknown()
    fake = Fake([rec])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_body(), clock_time=T0)
        _open_kt(page)
        page.get_by_role("button", name="Generate").click()
        _settle(page, f"{RESULT}.includes('Not confirmed')")
        assert page.evaluate(URLS_BOX) == ""
        fake.status[rec["request_id"]] = _run(status="running")
        page.clock.run_for(61000)  # an unknown request is read once a minute
        _settle(page, f"{RESULT}.includes('In progress')")
        assert page.evaluate(URLS_BOX) == ""
        fake.status[rec["request_id"]] = _run(status="succeeded", result_urls=["https://root.example/a"], estimate=None)
        page.clock.run_for(31000)
        _settle(page, f"{RESULT}.startsWith('Done')")
        _settle(page, f"{URLS_BOX} === 'https://root.example/a'")
        assert page.evaluate(SOURCE) == "From LP duplication request " + rec["request_id"]
        assert not errors, errors
        browser.close()


def test_keitaro_link_works_when_lp_duplication_is_not_configured():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(status="succeeded", result_urls=["https://root.example/a"])])
    row = ROW.replace('data-lqa-enabled="1"', 'data-lqa-enabled=""')
    assert 'data-lqa-enabled=""' in row
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_body(row))
        assert page.get_by_role("button", name="Generate").is_disabled()
        _open_kt(page)
        page.fill("[data-keitaro-urls]", "https://lp.typed.example/a")
        _create(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert fake.lists == 0  # LP duplication is not asked at all
        assert fake.links[0]["source"] == "manual"
        assert not errors, errors
        browser.close()


def test_keitaro_button_waits_for_keitaro_config_only():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([])
    row = ROW.replace('data-keitaro-enabled="1"', 'data-keitaro-enabled=""')
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_body(row))
        button = page.get_by_role("button", name="Keitaro link")
        assert button.is_disabled() and button.get_attribute("title") == "Available when Keitaro is configured on this machine"
        assert page.get_by_role("button", name="Generate").is_enabled()
        assert not errors, errors
        browser.close()


def test_keitaro_link_inits_after_builder_hydration():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body="<div id='builder'></div>")
        page.evaluate("(row) => { document.getElementById('builder').innerHTML = row;"
                      " document.dispatchEvent(new Event('acl:builder-hydrated'));"
                      " document.dispatchEvent(new Event('acl:builder-hydrated')); }", ROW)
        button = page.get_by_role("button", name="Keitaro link")
        assert button.is_enabled()
        button.click()
        assert page.locator("[data-keitaro]").is_visible()  # one handler: opened, not opened and closed
        page.fill("[data-keitaro-urls]", "https://lp.typed.example/a")
        _create(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert len(fake.links) == 1
        assert not errors, errors
        browser.close()


def test_failed_newer_lqa_record_keeps_older_ready_urls():
    sync_api = pytest.importorskip("playwright.sync_api")
    older = _run(rid=str(uuid.uuid4()), status="succeeded", result_urls=["https://root.example/a"],
                 created_at="2026-12-06T07:57:00+00:00")
    failed = _run(status="failed", error="Newer request failed.", created_at="2026-12-06T07:59:00+00:00")
    unknown = _unknown(rid=str(uuid.uuid4()), created_at="2026-12-06T08:01:00+00:00")
    fake = Fake([unknown, failed, older])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_body())
        _open_kt(page)
        _settle(page, f"{URLS_BOX} === 'https://root.example/a'")
        assert page.evaluate(SOURCE) == "From LP duplication request " + older["request_id"]
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("response, message", [
    ({"error": "Keitaro is unreachable (ConnectTimeout)."}, "Keitaro is unreachable (ConnectTimeout)."),
    ({}, "No confirmation received. Check Keitaro before trying again."),
])
def test_keitaro_failure_leaves_generate_usable(response, message):
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([])
    fake.link_answers = [(502, response)]
    fake.posted = _run(rid=str(uuid.uuid4()))
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_body())
        _open_kt(page)
        page.fill("[data-keitaro-urls]", "https://lp.typed.example/a")
        _create(page)
        _settle(page, f"{KT_MSG} === '{message}'")
        assert page.locator("[data-keitaro-go]").is_enabled()  # pressing again is allowed
        page.get_by_role("button", name="Generate").click()
        _settle(page, "document.querySelector('[data-lqa-urls]').value !== ''")
        page.click("[data-lqa-go]")
        _settle(page, "document.querySelector('[data-lqa-msg]').textContent === 'Request sent.'")
        assert len(fake.posts) == 1
        assert not errors, errors
        browser.close()


def test_a_link_in_progress_is_not_shown_under_a_newer_landing():
    # ACL-3670: Create, close, reopen with a newer ready request: the answer belongs to the first landing.
    sync_api = pytest.importorskip("playwright.sync_api")
    first = _run(status="succeeded", result_urls=["https://root.example/first"])
    newer = _run(rid=str(uuid.uuid4()), status="succeeded", result_urls=["https://root.example/newer"])
    fake = Fake([first])
    held = []
    route = fake.route

    def hold(r):
        if r.request.url.endswith("/api/keitaro/tracking-link"):
            return held.append(r)
        return route(r)

    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, hold, scripts=PROD, body=_body())
        _open_kt(page)
        _settle(page, f"{URLS_BOX} === 'https://root.example/first'")
        page.fill("[data-keitaro-brand]", "Ecopetrol")
        _create(page)
        _settle(page, f"{KT_MSG} === 'Creating…'")
        page.click("[data-keitaro-close]")
        fake.rows = [newer, first]
        with page.expect_response("**/api/limited-qa/requests"):
            _open_kt(page)
        page.get_by_role("button", name="Use the URLs of LP duplication request").wait_for()
        assert page.evaluate(URLS_BOX) == "https://root.example/first"
        held[0].fulfill(content_type="application/json", body=json.dumps({**LINK, "existing": False, "note": ""}))
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert page.evaluate(URLS_BOX) == "https://root.example/first"
        page.get_by_role("button", name="Use the URLs of LP duplication request").click()
        assert page.evaluate(URLS_BOX) == "https://root.example/newer"
        assert page.get_by_role("link", name=LINK["tracking_url"]).count() == 0
        assert not errors, errors
        browser.close()


def test_new_link_fills_only_an_empty_tracking_link_field():
    """R8 [Q5-A, A9]: an empty field is filled (Save is still the buyer's); another link is never overwritten."""
    sync_api = pytest.importorskip("playwright.sync_api")
    field = "document.querySelector('[name=tracking_link]').value"
    with sync_api.sync_playwright() as pw:
        fake = Fake([])
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_body())
        _open_kt(page)
        page.fill("[data-keitaro-urls]", "https://lp.typed.example/a")
        _create(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert page.evaluate(field) == LINK["tracking_url"]
        assert "press Save there" in page.evaluate(KT_MSG)
        assert page.locator("[data-keitaro-fill]").count() == 0
        browser.close()

        saved = "https://tkr.example/Saved001"
        fake = Fake([])
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_body(tracking=saved))
        _open_kt(page)
        page.fill("[data-keitaro-urls]", "https://lp.typed.example/a")
        _create(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert page.evaluate(field) == saved
        page.get_by_role("button", name="Use this link").click()
        assert page.evaluate(field) == LINK["tracking_url"]
        assert "press Save there" in page.evaluate(KT_MSG)
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("removed", [False, True])
def test_a_late_answer_fills_only_the_field_create_was_pressed_from(removed):
    # ACL-3670: Create from campaign 1's link field, move to campaign 2's before the answer.
    sync_api = pytest.importorskip("playwright.sync_api")
    form = "<form>" + _body() + "".join(
        f"<div class='cb-slot'><input class='cb-camp-link' name='camp_{i}_tracking_link' id='c{i}'></div>"
        for i in (1, 2)) + "</form>"
    script = (ROOT / "src/web/templates/_campaign_link.html").read_text(encoding="utf-8")
    script = script.split("<script>")[1].split("</script>")[0]
    fake = Fake([_run(status="succeeded", result_urls=["https://root.example/first"])])
    held = []

    def hold(r):
        if r.request.url.endswith("/api/keitaro/tracking-link"):
            return held.append(r)
        return fake.route(r)

    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, hold, scripts=PROD, body=form)
        page.add_script_tag(content=script)
        page.focus("#c1")
        _open_kt(page)
        _settle(page, f"{URLS_BOX} === 'https://root.example/first'")
        page.fill("[data-keitaro-brand]", "Ecopetrol")
        _create(page)
        _settle(page, f"{KT_MSG} === 'Creating…'")
        page.focus("#c2")
        if removed:
            page.evaluate("document.querySelector('#c1').remove()")
        held[0].fulfill(content_type="application/json", body=json.dumps({**LINK, "existing": False, "note": ""}))
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert page.input_value("#c2") == "" and page.input_value("[name=tracking_link]") == ""
        if not removed:
            assert page.input_value("#c1") == LINK["tracking_url"]
        assert not errors, errors
        browser.close()


def test_existing_link_and_create_a_new_link_with_confirm():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([])
    note = "A link for these landings already exists (Campaign name). Press 'Create a new link' to make another."
    fake.link_answers = [(200, {**LINK, "name": "Campaign name", "existing": True, "note": note})]
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_body())
        _open_kt(page)
        page.fill("[data-keitaro-urls]", "https://lp.typed.example/a")
        _create(page)
        _settle(page, f"{KT_MSG}.startsWith('A link for these landings already exists')")
        assert page.locator("[data-keitaro-go]").is_disabled()
        new = page.locator("[data-keitaro-new]")
        assert new.is_visible()
        page.once("dialog", lambda d: d.dismiss())
        new.click()
        page.wait_for_timeout(200)
        assert len(fake.links) == 1  # dismissed: nothing sent
        page.once("dialog", lambda d: d.accept())
        new.click()
        _settle(page, f"{KT_MSG}.startsWith('Tracking link created.')")
        assert len(fake.links) == 2 and fake.links[1]["force"] is True and "force" not in fake.links[0]
        assert not errors, errors
        browser.close()


def test_maybe_exists_answer_offers_a_new_link():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([])
    warn = ("This link may already exist in Keitaro (campaign name Campaign name). Check Keitaro, then press "
            "'Create a new link' if it is not there.")
    fake.link_answers = [(409, {"error": warn, "can_force": True})]
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_body())
        _open_kt(page)
        page.fill("[data-keitaro-urls]", "https://lp.typed.example/a")
        _create(page)
        _settle(page, f"{KT_MSG} === {json.dumps(warn)}")
        assert page.locator("[data-keitaro-new]").is_visible()
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("typed, said", [
    ("", "Enter between 1 and 10 landing URLs, one per line."),
    ("\n".join(f"https://lp.typed.example/{i}" for i in range(11)), "Enter between 1 and 10 landing URLs"),
    ("javascript:alert(1)", "Not an http(s) landing URL: javascript:alert(1)"),
    ("lp.typed.example/a", "Not an http(s) landing URL: lp.typed.example/a"),
    ("https://lp.typed.example:8443/a", "Not an http(s) landing URL"),
])
def test_typed_urls_are_checked_before_sending(typed, said):
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_body())
        _open_kt(page)
        page.fill("[data-keitaro-urls]", typed)
        _create(page)
        _settle(page, f"{KT_MSG}.startsWith({json.dumps(said)})")
        assert fake.links == []
        assert not errors, errors
        browser.close()


def test_link_text_from_the_server_renders_as_text():
    sync_api = pytest.importorskip("playwright.sync_api")
    evil = "<img src=x onerror=window.__pwned=1>"
    fake = Fake([])
    fake.link_answers = [(200, {**LINK, "tracking_url": "javascript:alert(1)", "name": evil, "manager": evil,
                                "existing": False, "note": ""})]
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_body())
        _open_kt(page)
        page.fill("[data-keitaro-urls]", "https://lp.typed.example/a")
        _create(page)
        _settle(page, "document.querySelector('[data-keitaro-result] a') !== null")
        assert page.evaluate("document.querySelector('[data-keitaro-result] a').getAttribute('href')") == "#"
        assert page.evaluate("document.querySelectorAll('[data-keitaro] img').length") == 0
        assert page.evaluate("window.__pwned") is None
        assert not errors, errors
        browser.close()
