"""ACL-3147: the Keitaro step pre-fills the Asset from the server's hint, says where it came from, and never
overwrites what the user typed or cleared.

Browser tests with the full PROD script set, the real Keitaro block of report.html and fake routes only
(no network). Placeholder assets and *.example domains.
"""
import json
import socket
import uuid

import pytest
import requests

from tests.test_acl3111_keitaro_manager_browser import READY, Fake, _go, _open, _ready_list
from tests.test_keitaro_link_3045 import LINK, PROD, ROW, T0, _at, _panel_page, _run, _settle, _until

BRAND = "document.querySelector('[data-keitaro-brand]').value"
NOTE = "document.querySelector('[data-keitaro-brand-note]').textContent"
ASSETS = "[...document.querySelectorAll('[data-keitaro-assets] option')].map(o => o.value)"
EMPTY = {"asset": "", "source": "", "candidates": []}


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("ACL-3147 tests must not reach the network")

    monkeypatch.setattr(requests, "request", refuse)
    monkeypatch.setattr(requests.Session, "request", refuse)
    real = socket.getaddrinfo

    def dns(host, *a, **kw):
        if host in (None, "localhost", "127.0.0.1", "::1"):
            return real(host, *a, **kw)
        raise AssertionError(f"ACL-3147 tests must not resolve {host}")

    monkeypatch.setattr(socket, "getaddrinfo", dns)


def _hint(asset, source="landing", candidates=None):
    return {"asset": asset, "source": source, "candidates": [asset] if candidates is None else candidates}


def _release(fake, page):
    for r, rid in fake.held_hints:
        fake.answer_hint(r, rid)
    fake.held_hints.clear()
    page.wait_for_timeout(300)


def _running_and_ready():
    """A newer request still runs (so the panel polls) while the Keitaro step shows the earlier ready one."""
    ready = _run(rid=str(uuid.uuid4()), **READY, created_at=_at(-600))
    running = _run(created_at=_at(-47))
    return running, ready


def _poll(page, fake, rid, ms):
    before = fake.count(rid)
    page.clock.run_for(ms)
    page.wait_for_timeout(100)
    _until(page, lambda: fake.count(rid) > before)
    page.wait_for_timeout(200)


@pytest.mark.parametrize("source, note", [("landing", "From the landing."),
                                          ("last_used", "Last used for this account.")])
def test_hint_fills_the_field_with_its_source_note(source, note):
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    fake.hint = _hint("AssetOne", source)
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _settle(page, f"{BRAND} === 'AssetOne'")
        assert page.evaluate(NOTE) == note
        assert not page.locator("[data-keitaro-brand-note]").evaluate("e => e.classList.contains('cb-lqa-bad')")
        assert page.evaluate(ASSETS) == ["AssetOne"]
        assert page.locator("[data-keitaro-brand]").is_enabled()
        # typing hides the note: it is the user's value now
        page.fill("[data-keitaro-brand]", "AssetOne Two")
        assert page.evaluate(NOTE) == ""
        assert not errors, errors
        browser.close()


def test_user_edit_wins_over_late_hint_and_polls():
    """R3, R6: typed and cleared values survive a late hint, poll repaints and reopening the panel."""
    sync_api = pytest.importorskip("playwright.sync_api")
    running, ready = _running_and_ready()
    fake = Fake([running, ready])
    fake.hold_hint = lambda rid: len(fake.hint_calls) == 1  # only the first answer comes late
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, clock_time=T0)
        _open(page)
        _until(page, lambda: len(fake.held_hints) == 1)
        page.fill("[data-keitaro-brand]", "Mine")
        _release(fake, page)
        assert page.evaluate(BRAND) == "Mine" and page.evaluate(NOTE) == ""
        _poll(page, fake, running["request_id"], 7100)
        assert page.evaluate(BRAND) == "Mine"
        page.fill("[data-keitaro-brand]", "")
        _poll(page, fake, running["request_id"], 15000)
        assert page.evaluate(BRAND) == ""
        # reopening asks again, but the answer is dropped: the user cleared the field
        page.click("[data-lqa-close]")
        page.get_by_role("button", name="Generate").click()
        _until(page, lambda: len(fake.hint_calls) == 2)
        page.wait_for_timeout(300)
        assert page.evaluate(BRAND) == "" and page.evaluate(NOTE) == ""
        assert fake.hint_calls == [ready["request_id"]] * 2
        assert not errors, errors
        browser.close()


def test_landings_differ_shows_choices_and_leaves_empty():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    fake.hint = {"asset": "", "source": "landings_differ", "candidates": ["AssetOne", "AssetTwo", "AssetLast"],
                 "differ": ["AssetOne", "AssetTwo"]}
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _settle(page, f"{ASSETS}.length === 3")
        assert page.evaluate(ASSETS) == ["AssetOne", "AssetTwo", "AssetLast"]
        assert page.evaluate(BRAND) == ""
        assert page.evaluate(NOTE) == "The landings have different assets (AssetOne, AssetTwo). Choose one."
        assert page.locator("[data-keitaro-brand-note]").evaluate("e => e.classList.contains('cb-lqa-bad')")
        listed = page.evaluate("(() => { const i = document.querySelector('[data-keitaro-brand]');"
                               " return [i.getAttribute('list'), i.list && i.list.id]; })()")
        assert listed[0] and listed[0] == listed[1]
        # picking one is an ordinary input: the user's choice, the warning goes
        page.fill("[data-keitaro-brand]", "AssetTwo")
        assert page.evaluate(NOTE) == ""
        assert not page.locator("[data-keitaro-brand-note]").evaluate("e => e.classList.contains('cb-lqa-bad')")
        assert not errors, errors
        browser.close()


def _no_user_error(page):
    for sel in ("[data-lqa-msg]", "[data-keitaro-msg]"):
        text = page.locator(sel).inner_text()
        assert "not available" not in text and "hint" not in text.lower() and "fail" not in text.lower(), text
    assert not page.locator("[data-keitaro-msg]").evaluate("e => e.classList.contains('cb-lqa-bad')")


@pytest.mark.parametrize("failure", [503, 404, 500, "null", "notjson", "abort"])
def test_hint_failure_keeps_keitaro_usable(failure):
    """R4: no hint leaves the field empty and enabled; a typed asset is sent; no error for the user."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    fake.hint_fail = failure
    fake.hold_hint = lambda rid: True  # review F1: the failure lands last, after managers and domains
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _ready_list(page)
        _until(page, lambda: len(fake.held_hints) == 1)
        page.wait_for_timeout(300)
        _release(fake, page)
        assert page.evaluate(BRAND) == "" and page.locator("[data-keitaro-brand]").is_enabled()
        assert page.evaluate(NOTE) == ""
        _no_user_error(page)  # review F1: right after the failed hint, before anything overwrites the message
        page.fill("[data-keitaro-brand]", "AssetOne")
        page.fill("[data-keitaro-domain]", "tkr.lions.example")
        _go(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert fake.linked == [{"brand": "AssetOne", "domain_id": "4", "requester_id": "1101"}]
        for sel in ("[data-lqa-msg]", "[data-keitaro-msg]"):
            text = page.locator(sel).inner_text()
            assert "not available" not in text and "hint" not in text.lower(), text
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("second, expected", [(_hint("AssetTwo", "last_used"), "AssetTwo"), (EMPTY, "")])
def test_hint_is_asked_once_per_record(second, expected):
    """D4, R7: poll repaints never ask again; a new ready record does, and an untouched field follows it."""
    sync_api = pytest.importorskip("playwright.sync_api")
    running, ready = _running_and_ready()
    fake = Fake([running, ready])
    fake.hints = {ready["request_id"]: _hint("AssetOne"), running["request_id"]: second}
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, clock_time=T0)
        _open(page)
        _settle(page, f"{BRAND} === 'AssetOne'")
        for ms in (7100, 15000, 15000):
            _poll(page, fake, running["request_id"], ms)
        assert fake.hint_calls == [ready["request_id"]]
        assert page.evaluate(BRAND) == "AssetOne"
        # the newer request finishes: the Keitaro step moves to it
        fake.status[running["request_id"]] = {**running, "status": "succeeded",
                                               "result_urls": ["https://root.example/b"]}
        _poll(page, fake, running["request_id"], 15000)
        _until(page, lambda: len(fake.hint_calls) == 2)
        _settle(page, f"{BRAND} === {json.dumps(expected)}")
        assert fake.hint_calls == [ready["request_id"], running["request_id"]]
        assert page.evaluate(NOTE) == ("Last used for this account." if expected else "")
        assert not errors, errors
        browser.close()


def test_a_touched_field_keeps_its_text_for_the_next_record():
    sync_api = pytest.importorskip("playwright.sync_api")
    running, ready = _running_and_ready()
    fake = Fake([running, ready])
    fake.hints = {ready["request_id"]: _hint("AssetOne"), running["request_id"]: _hint("AssetTwo")}
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, clock_time=T0)
        _open(page)
        _settle(page, f"{BRAND} === 'AssetOne'")
        page.fill("[data-keitaro-brand]", "Mine")
        fake.status[running["request_id"]] = {**running, "status": "succeeded",
                                               "result_urls": ["https://root.example/b"]}
        _poll(page, fake, running["request_id"], 7100)
        _until(page, lambda: len(fake.hint_calls) == 2)
        page.wait_for_timeout(300)
        assert page.evaluate(BRAND) == "Mine" and page.evaluate(NOTE) == ""
        assert not errors, errors
        browser.close()


def test_sent_brand_is_exactly_the_field():
    """R10: the server gets the field's text at click time, not the hint."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _ready_list(page)
        _settle(page, f"{BRAND} === 'AssetOne'")
        page.fill("[data-keitaro-brand]", "AssetOne X")
        page.fill("[data-keitaro-domain]", "tkr.lions.example")
        _go(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert fake.linked == [{"brand": "AssetOne X", "domain_id": "4", "requester_id": "1101"}]
        assert not errors, errors
        browser.close()


def test_hint_answer_during_create_does_not_touch_the_field():
    """Review F2 (plan review F6): a hint that lands while the link is being created is dropped."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    fake.hold_hint = lambda rid: len(fake.hint_calls) == 2  # the reopened panel's answer comes late
    held = []
    real = fake.route

    def route(r):
        if r.request.url.endswith("/tracking-link") and not held:
            held.append(r)
            return
        return real(r)

    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, route, scripts=PROD)
        _open(page)
        _ready_list(page)
        _settle(page, f"{BRAND} === 'AssetOne'")  # untouched field holds this record's hint
        page.click("[data-lqa-close]")
        page.get_by_role("button", name="Generate").click()
        _until(page, lambda: len(fake.held_hints) == 1)
        assert page.evaluate(BRAND) == "AssetOne"
        fake.hint = _hint("AssetLate", "last_used")
        page.fill("[data-keitaro-domain]", "tkr.lions.example")
        _go(page)
        _until(page, lambda: len(held) == 1)
        assert page.locator("[data-keitaro-brand]").is_disabled()
        assert json.loads(held[0].request.post_data)["brand"] == "AssetOne"
        _release(fake, page)  # the late hint arrives while Create runs
        assert page.evaluate(BRAND) == "AssetOne"
        held[0].fulfill(status=502, content_type="application/json", body=json.dumps({"error": "Keitaro said no."}))
        _settle(page, "!document.querySelector('[data-keitaro-brand]').disabled")
        page.wait_for_timeout(300)
        assert page.evaluate(BRAND) == "AssetOne"
        assert page.evaluate(NOTE) != "Last used for this account."
        assert page.evaluate(ASSETS) == ["AssetOne"]
        assert fake.hint_calls == [fake.rows[0]["request_id"]] * 2
        assert not errors, errors
        browser.close()


def test_a_record_with_a_link_asks_no_hint():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY, keitaro={**LINK, "name": "Campaign name", "manager": "Manager B"})])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        page.wait_for_timeout(300)
        assert fake.hint_calls == []
        assert page.locator("[data-keitaro-brand]").is_disabled()
        assert not errors, errors
        browser.close()


def test_older_template_without_note_and_datalist():
    """R9: a page without the new elements still pre-fills and creates the link."""
    sync_api = pytest.importorskip("playwright.sync_api")
    row = ROW.replace("<datalist data-keitaro-assets></datalist>", "").replace(
        '<span class="cb-field-status" data-keitaro-brand-note></span>', "")
    assert "data-keitaro-assets" not in row and "data-keitaro-brand-note" not in row
    fake = Fake([_run(**READY)])
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=f"<div>{row}</div>")
        _open(page)
        _ready_list(page)
        _settle(page, f"{BRAND} === 'AssetOne'")
        page.fill("[data-keitaro-domain]", "tkr.lions.example")
        _go(page)
        page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
        assert fake.linked == [{"brand": "AssetOne", "domain_id": "4", "requester_id": "1101"}]
        assert not errors, errors
        browser.close()


def test_rehydrated_block_gets_its_own_hint():
    """Two account blocks keep their own lists and values; a block the lazy builder rebuilt asks again."""
    sync_api = pytest.importorskip("playwright.sync_api")
    first = _run(**READY)
    other = _run(rid=str(uuid.uuid4()), account="Demo2", **READY)
    fake = Fake([first, other])
    fake.hints = {first["request_id"]: _hint("AssetOne"), other["request_id"]: _hint("AssetTwo")}
    row2 = ROW.replace('data-landings-account="Demo"', 'data-landings-account="Demo2"')
    body = f"<div id='a'>{ROW}</div><div id='b'>{row2}</div>"
    ids_js = ("[...document.querySelectorAll('[data-keitaro-brand]')].map(i => [i.getAttribute('list'),"
              " i.closest('[data-keitaro]').querySelector('[data-keitaro-assets]').id,"
              " i.closest('[data-keitaro]').querySelector('[data-keitaro-domains]').id])")
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=body)
        ids = page.evaluate(ids_js)
        assert all(a and a == b for a, b, _ in ids), ids
        assert len({x for row in ids for x in row}) == 4, ids  # two asset lists and two domain lists
        page.locator("#a").get_by_role("button", name="Generate").click()
        page.locator("#b").get_by_role("button", name="Generate").click()
        _settle(page, "document.querySelector('#a [data-keitaro-brand]').value === 'AssetOne'"
                      " && document.querySelector('#b [data-keitaro-brand]').value === 'AssetTwo'")
        assert page.evaluate("[...document.querySelectorAll('#b [data-keitaro-assets] option')].map(o => o.value)") \
            == ["AssetTwo"]
        page.evaluate("(row) => { document.getElementById('a').innerHTML = row;"
                      " document.dispatchEvent(new Event('acl:builder-hydrated')); }", ROW)
        page.locator("#a").get_by_role("button", name="Generate").click()
        _settle(page, "document.querySelector('#a [data-keitaro-brand]').value === 'AssetOne'")
        assert fake.hint_calls.count(first["request_id"]) == 2
        new_ids = page.evaluate(ids_js)
        assert new_ids[0][0] == new_ids[0][1] and new_ids[0][0] not in {x for row in ids for x in row}
        assert not errors, errors
        browser.close()


def test_late_hint_for_a_record_no_longer_shown_is_dropped():
    """R6 with an untouched field: the earlier record's answer arrives after the newer record's one."""
    sync_api = pytest.importorskip("playwright.sync_api")
    running, ready = _running_and_ready()
    fake = Fake([running, ready])
    fake.hints = {ready["request_id"]: _hint("AssetOne", candidates=["AssetOne", "AssetOld"]),
                  running["request_id"]: _hint("AssetTwo", "last_used")}
    fake.hold_hint = lambda rid: rid == ready["request_id"]
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, clock_time=T0)
        _open(page)
        _until(page, lambda: len(fake.held_hints) == 1)
        fake.status[running["request_id"]] = {**running, "status": "succeeded",
                                               "result_urls": ["https://root.example/b"]}
        _poll(page, fake, running["request_id"], 7100)
        _settle(page, f"{BRAND} === 'AssetTwo'")
        _release(fake, page)
        assert page.evaluate(BRAND) == "AssetTwo"
        assert page.evaluate(NOTE) == "Last used for this account."
        assert page.evaluate(ASSETS) == ["AssetTwo"]
        assert not errors, errors
        browser.close()


def test_landings_differ_without_a_differ_list_names_the_candidates():
    """An older server sends no ``differ``: the note lists the candidates instead."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    fake.hint = {"asset": "", "source": "landings_differ", "candidates": ["AssetOne", "AssetTwo"]}
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        _open(page)
        _settle(page, f"{NOTE} !== ''")
        assert page.evaluate(NOTE) == "The landings have different assets (AssetOne, AssetTwo). Choose one."
        assert page.evaluate(BRAND) == ""
        assert not errors, errors
        browser.close()
