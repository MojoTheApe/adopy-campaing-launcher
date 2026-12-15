"""ACL-3112 [Q1-A]: the Target root domain hint, the history note and the source-domain warning (browser, no network).

The warning is advisory: it never disables "Create landing pages" (R6). Domains are *.example.
"""
import json
import socket

import pytest
import requests

from tests.test_keitaro_link_3045 import CSS, PROD, TEMPLATE, Panel, _panel_page, _run

EMPTY_HINT = ("Enter this account's own root domain — the copies are created there. "
              "It is not the source landing's domain.")
HISTORY_NOTE = "Last used for this account."
WARNING = "This is the source landing's domain. Copies go to the account's own domain — check it."
NOTE = "document.querySelector('[data-lqa-domain-note]').textContent"
BAD = "document.querySelector('[data-lqa-domain-note]').classList.contains('cb-lqa-bad')"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("ACL-3112 tests must not reach the network")

    monkeypatch.setattr(requests, "request", refuse)
    monkeypatch.setattr(requests.Session, "request", refuse)
    real = socket.getaddrinfo

    def dns(host, *a, **kw):
        if host in (None, "localhost", "127.0.0.1", "::1"):
            return real(host, *a, **kw)
        raise AssertionError(f"ACL-3112 tests must not resolve {host}")

    monkeypatch.setattr(socket, "getaddrinfo", dns)


def _row(domain="", source="", meta_account_id=""):
    """The real Landings row of report.html with this account's domain and its source (B12)."""
    row = TEMPLATE[TEMPLATE.index("<div class=\"cb-preflight-row cb-landings\""):TEMPLATE.index("{# Account config row #}")]
    out = (row.replace("{{ acc_label | e }}", "Demo").replace("{{ c.country | e }}", "Chile").replace("{{ ck | e }}", "CL")
           .replace("{{ (pf.domain or '') | e }}", domain)
           .replace("{{ (pf.domain_source or '') | e }}", source)
           .replace("{{ (pf.meta_account_id or '') | e }}", meta_account_id)
           .replace("{{ '1' if limited_qa_enabled() else '' }}", "1"))
    assert "pf.domain" not in out
    return f"<div>{out}</div>"


class Fake(Panel):
    """No requests yet; the account's landings are `sources`; records sends and domain saves."""

    def __init__(self, sources=("https://lp.example/a",), save_ok=True, status="running", reject=False):
        super().__init__([])
        self.sources = list(sources)
        self.posted = _run(status=status)
        self.sent, self.saved = [], []
        self.save_ok = save_ok  # True / False ({ok:false}) / None (HTTP 500) / "abort" (network error)
        self.reject = reject
        self.canonical = None   # the root the server answers for a save (review N1)
        self.hold_send = False  # keep the send's answer until the test releases it (review N3)
        self.held = []
        self.log = []           # every ACL path asked, in order (review N4: settle on order, not time)

    def route(self, r):
        url, method = r.request.url, r.request.method
        self.log.append((method, url.split("acl.test", 1)[-1]))
        if url.endswith("/api/account-landings"):
            return r.fulfill(content_type="application/json", body=json.dumps(
                {"ok": True, "landings": [{"id": i, "url": u, "asset": ""} for i, u in enumerate(self.sources)]}))
        if url.endswith("/api/account-domain"):
            self.saved.append(r.request.post_data)
            if self.save_ok is None:
                return r.fulfill(status=500, content_type="text/html", body="<h1>Internal Server Error</h1>")
            if self.save_ok == "abort":
                return r.abort()
            return r.fulfill(content_type="application/json",
                             body=json.dumps({"ok": self.save_ok, "domain": self.canonical or ""}))
        if url.endswith("/api/limited-qa/requests") and method == "POST":
            self.sent.append(json.loads(r.request.post_data))
            if self.hold_send:
                self.held.append(r)
                return
            if self.reject:
                return r.fulfill(status=400, content_type="application/json",
                                 body=json.dumps({"error": "Target root domain is not valid."}))
        return super().route(r)


def _open(page, fake):
    page.get_by_role("button", name="Generate").click()
    if fake.sources:
        page.wait_for_function("document.querySelector('[data-lqa-urls]').value !== ''")


def _settle(page, js, tries=150):
    for _ in range(tries):
        if page.evaluate(js):
            return
        page.wait_for_timeout(20)
    raise AssertionError(f"not reached: {js}")


def _send(page, fake):
    page.click("[data-lqa-go]")
    _settle(page, "document.querySelector('[data-lqa-msg]').textContent === 'Request sent.'")
    return fake.sent[-1]


def _past_the_save(page, fake):
    """Review N4: a save starts before the panel's next read, so once a read after the send has been
    asked, any save of that send has been asked too (no fixed sleep before a negative assert)."""
    sends = [i for i, (m, p) in enumerate(fake.log) if m == "POST" and p.endswith("/api/limited-qa/requests")]
    for _ in range(200):
        if any(m == "GET" for m, _p in fake.log[sends[-1] + 1:]):
            return
        page.wait_for_timeout(20)
    raise AssertionError(f"no read after the send: {fake.log}")


def test_empty_domain_shows_own_domain_hint():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake()
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_row())
        _open(page, fake)
        assert page.evaluate(NOTE) == EMPTY_HINT and not page.evaluate(BAD)
        page.fill("[data-lqa-domain]", "own.example")
        assert page.evaluate(NOTE) == ""
        page.fill("[data-lqa-domain]", "")
        assert page.evaluate(NOTE) == EMPTY_HINT
        assert not errors, errors
        browser.close()


def test_history_domain_prefilled_with_note():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake()
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD,
                                            body=_row("hist.example", "history"))
        _open(page, fake)
        assert page.locator("[data-lqa-domain]").input_value() == "hist.example"
        assert page.evaluate(NOTE) == HISTORY_NOTE
        page.fill("[data-lqa-domain]", "other.example")
        assert page.evaluate(NOTE) == ""
        page.fill("[data-lqa-domain]", "hist.example")
        assert page.evaluate(NOTE) == HISTORY_NOTE
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("source", ["saved", "map", "bogus", "{{ x }}"])
def test_other_sources_show_no_history_note(source):
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake()
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD,
                                            body=_row("acc.example", source))
        _open(page, fake)
        assert page.locator("[data-lqa-domain]").input_value() == "acc.example"
        assert page.evaluate(NOTE) == ""
        assert not errors, errors
        browser.close()


def test_sending_a_history_domain_saves_it_once():
    """B9: the remembered domain becomes permanent on the first accepted send."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake()
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD,
                                            body=_row("hist.example", "history"))
        _open(page, fake)
        assert _send(page, fake)["target_domain"] == "hist.example"
        _settle(page, "document.querySelector('.cb-landings').getAttribute('data-landings-domain-source') === 'saved'")
        assert len(fake.saved) == 1 and "hist.example" in fake.saved[0]
        assert page.evaluate(NOTE) == ""  # no longer "last used": it is the saved domain now
        assert not errors, errors
        browser.close()


SOURCE = "document.querySelector('.cb-landings').getAttribute('data-landings-domain-source')"
DOMAIN = "document.querySelector('.cb-landings').getAttribute('data-landings-domain')"


def test_a_rejected_send_saves_nothing():
    """B9: only an accepted send saves; a refused one leaves the history domain as it was."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake(reject=True)
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD,
                                            body=_row("hist.example", "history"))
        _open(page, fake)
        page.click("[data-lqa-go]")
        _settle(page, "document.querySelector('[data-lqa-msg]').textContent.indexOf('not valid') >= 0")
        page.wait_for_timeout(200)
        assert len(fake.sent) == 1 and fake.saved == []
        assert page.evaluate(SOURCE) == "history" and page.evaluate(NOTE) == HISTORY_NOTE
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("save_ok", [False, None])
def test_a_failed_save_of_a_new_domain_is_tried_again(save_ok):
    """History account, another domain typed: the save carries it; a failed save leaves the row
    as it was (no "Last used" for the new domain) and the next accepted send saves again."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake(save_ok=save_ok, status="succeeded")
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD,
                                            body=_row("hist.example", "history"))
        _open(page, fake)
        page.fill("[data-lqa-domain]", "new.example")
        page.click("[data-lqa-go]")
        _settle(page, "document.querySelector('[data-lqa-go]').disabled === false")
        _past_the_save(page, fake)
        page.wait_for_timeout(100)  # its failed answer has landed
        assert len(fake.saved) == 1 and "new.example" in fake.saved[0]
        assert page.evaluate(SOURCE) == "history" and page.evaluate(DOMAIN) == "hist.example"
        assert page.evaluate(NOTE) == ""
        fake.save_ok = True
        page.click("[data-lqa-go]")
        for _ in range(150):
            if page.evaluate(SOURCE) == "saved":
                break
            page.wait_for_timeout(20)
        assert len(fake.sent) == 2 and len(fake.saved) == 2
        assert page.evaluate(SOURCE) == "saved" and page.evaluate(DOMAIN) == "new.example"
        assert errors == [], errors
        browser.close()


def test_a_history_domain_is_saved_only_once_over_two_sends():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake(status="succeeded")
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD,
                                            body=_row("hist.example", "history"))
        _open(page, fake)
        page.click("[data-lqa-go]")
        _settle(page, f"{SOURCE} === 'saved'")
        _settle(page, "document.querySelector('[data-lqa-go]').disabled === false")
        page.click("[data-lqa-go]")
        for _ in range(150):
            if len(fake.sent) == 2:
                break
            page.wait_for_timeout(20)
        _past_the_save(page, fake)
        assert len(fake.sent) == 2 and len(fake.saved) == 1
        assert not errors, errors
        browser.close()


def test_a_network_error_on_save_keeps_history_and_the_next_send_saves():
    """Review N4: an aborted save of an unchanged history domain is tried again on the next accepted send."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake(save_ok="abort", status="succeeded")
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD,
                                            body=_row("hist.example", "history"))
        _open(page, fake)
        page.click("[data-lqa-go]")
        _settle(page, "document.querySelector('[data-lqa-go]').disabled === false")
        _past_the_save(page, fake)
        page.wait_for_timeout(100)
        assert len(fake.saved) == 1
        assert page.evaluate(SOURCE) == "history" and page.evaluate(NOTE) == HISTORY_NOTE
        fake.save_ok = True
        page.click("[data-lqa-go]")
        _settle(page, f"{SOURCE} === 'saved'")
        assert len(fake.sent) == 2 and len(fake.saved) == 2 and "hist.example" in fake.saved[1]
        assert not errors, errors
        browser.close()


def test_the_row_takes_the_canonical_root_the_server_saved():
    """Review N1: typing www.new.example saves new.example; the row shows what was saved."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake()
    fake.canonical = "new.example"
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_row())
        _open(page, fake)
        page.fill("[data-lqa-domain]", "WWW.New.example")
        _send(page, fake)
        _settle(page, f"{SOURCE} === 'saved'")
        assert page.evaluate(DOMAIN) == "new.example"
        assert not errors, errors
        browser.close()


def test_text_typed_during_the_send_is_not_what_gets_saved():
    """Review N3: the domain is taken when the button is pressed, not when the answer arrives."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake()
    fake.hold_send = True
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_row())
        _open(page, fake)
        page.fill("[data-lqa-domain]", "first.example")
        page.click("[data-lqa-go]")
        for _ in range(150):
            if fake.held:
                break
            page.wait_for_timeout(20)
        page.fill("[data-lqa-domain]", "second.example")
        fake.held.pop().fulfill(content_type="application/json", body=json.dumps(fake.posted))
        _settle(page, f"{SOURCE} === 'saved'")
        assert len(fake.saved) == 1 and "first.example" in fake.saved[0] and "second.example" not in fake.saved[0]
        assert page.evaluate(DOMAIN) == "first.example"
        assert not errors, errors
        browser.close()


def test_history_note_ignores_case_and_spaces():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake()
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD,
                                            body=_row("hist.example", "history"))
        _open(page, fake)
        page.fill("[data-lqa-domain]", "  HIST.Example ")
        assert page.evaluate(NOTE) == HISTORY_NOTE
        assert not errors, errors
        browser.close()


def test_a_saved_domain_is_not_saved_again_and_a_failed_save_keeps_history():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake(save_ok=False)
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD,
                                            body=_row("hist.example", "history"))
        _open(page, fake)
        _send(page, fake)
        _past_the_save(page, fake)
        page.wait_for_timeout(100)  # the failed answer has landed
        assert len(fake.saved) == 1
        assert page.evaluate("document.querySelector('.cb-landings').getAttribute('data-landings-domain-source')") == "history"
        assert not errors, errors
        browser.close()
    fake = Fake()
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD,
                                            body=_row("acc.example", "saved"))
        _open(page, fake)
        _send(page, fake)
        _past_the_save(page, fake)
        assert fake.saved == []
        assert not errors, errors
        browser.close()


def test_source_root_warning_is_shown_and_go_stays_enabled():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake(sources=["https://test.src.example/x"])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_row())
        _open(page, fake)
        page.fill("[data-lqa-domain]", "src.example")
        assert page.evaluate(NOTE) == WARNING and page.evaluate(BAD)
        assert page.locator("[data-lqa-go]").is_enabled()
        assert _send(page, fake)["target_domain"] == "src.example"  # advisory only
        assert not errors, errors
        browser.close()


def test_warning_follows_the_source_list_and_restores_the_right_note():
    """B11: re-checked after the async landings fill and on urls input; a cleared warning restores the note."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake(sources=["https://test.src.example/x"])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD,
                                            body=_row("src.example", "history"))
        _open(page, fake)
        _settle(page, f"{NOTE} === {json.dumps(WARNING)}")
        page.fill("[data-lqa-urls]", "https://other.example/a")
        assert page.evaluate(NOTE) == HISTORY_NOTE and not page.evaluate(BAD)
        page.fill("[data-lqa-urls]", "https://www.SRC.example/b?x=1")
        assert page.evaluate(NOTE) == WARNING
        page.fill("[data-lqa-domain]", "")
        assert page.evaluate(NOTE) == EMPTY_HINT
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("url, typed, warned", [
    ("https://lp.acl-demo.co.uk/x", "acl-demo.co.uk", True),
    ("https://lp.acl-demo.co.uk/x", "co.uk", False),
    ("https://lp.acl-demo.com.br/p", "https://ACL-DEMO.com.br/", True),
    ("https://deep.lp.src.example/p", "lpa.src.example", True),
    ("https://src.example", "src.example.", True),
    ("https://u@lp.src.example:8080/x", "src.example", True),
    ("HTTP://LP.SRC.EXAMPLE", "src.example", True),
    # Known limit: second-level suffixes outside the list (me.uk, ltd.uk) share a "root"; advisory only.
    ("https://lp.y.me.uk/x", "x.me.uk", True),
])
def test_cctld_root(url, typed, warned):
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake(sources=[url])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_row())
        _open(page, fake)
        page.fill("[data-lqa-domain]", typed)
        assert (page.evaluate(NOTE) == WARNING) is warned
        assert not errors, errors
        browser.close()


def test_no_warning_for_other_domain():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake(sources=["https://test.src.example/x", "https://lp.other.example/y"])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_row())
        _open(page, fake)
        page.fill("[data-lqa-domain]", "own.example")
        assert page.evaluate(NOTE) == "" and not page.evaluate(BAD)
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("urls", ["not a url\nhttps://[bad", "ftp://x.example/\n\n   \nhttps://", "javascript:alert(1)"])
def test_odd_source_text_never_breaks_the_panel(urls):
    """R6: no page error, no warning, and "Create landing pages" stays enabled."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake(sources=[])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_row())
        page.get_by_role("button", name="Generate").click()
        page.fill("[data-lqa-urls]", urls)
        page.fill("[data-lqa-domain]", "x.example")
        assert page.evaluate(NOTE) == ""
        assert page.locator("[data-lqa-go]").is_enabled()
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("mode", ["jira", "manual", "missing", "ambiguous"])
def test_accs_domain_prefill_keeps_manual_edits_and_fallback(mode):
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake()
    lookups = []

    def route(request):
        if "/api/limited-qa/accs-domain?" in request.request.url:
            lookups.append(request)
            return
        return fake.route(request)

    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, route, scripts=PROD,
                                            body=_row("hist.example", "history", "act_1234567890123456"))
        # Observe completion after the client's promise chain has processed the response,
        # including when the response intentionally leaves the DOM unchanged.
        page.evaluate("""() => {
            const read = Response.prototype.json;
            Response.prototype.json = function () {
                return read.call(this).then(data => {
                    if (this.url.includes('/accs-domain?')) {
                        setTimeout(() => { window.accsLookupComplete = true; }, 0);
                    }
                    return data;
                });
            };
        }""")
        _open(page, fake)
        field = page.locator("[data-lqa-domain]")
        assert field.input_value() == "hist.example"
        for _ in range(100):
            if lookups:
                break
            page.wait_for_timeout(20)
        assert len(lookups) == 1
        assert lookups[0].request.url.endswith("meta_account_id=act_1234567890123456")
        assert page.evaluate(NOTE) == "Checking Jira ACCS. Enter a domain to override."
        page.click("[data-lqa-go]")
        assert field.evaluate("(el) => el === document.activeElement")
        assert not fake.sent
        if mode == "manual":
            field.fill("manual.example")
            assert _send(page, fake)["target_domain"] == "manual.example"
        lookups[0].fulfill(json={"domain": "jira.example" if mode in {"jira", "manual"} else "",
                                 "ambiguous": mode == "ambiguous"})
        page.wait_for_function("window.accsLookupComplete === true")
        assert field.input_value() == {"jira": "jira.example", "manual": "manual.example",
                                       "missing": "hist.example", "ambiguous": ""}[mode]
        if mode == "ambiguous":
            assert page.evaluate(NOTE) == "Jira ACCS has conflicting matches. Enter the target domain."
            page.click("[data-lqa-go]")
            assert field.evaluate("(el) => el === document.activeElement")
            assert not fake.sent
        if mode == "jira":
            assert page.evaluate(NOTE) == "From Jira ACCS."
            field.fill("override.example")
            assert _send(page, fake)["target_domain"] == "override.example"
        assert not errors, errors
        browser.close()
