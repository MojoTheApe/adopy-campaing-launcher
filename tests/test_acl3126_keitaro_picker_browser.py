"""ACL-3126: the real picker with intercepted browser traffic only."""
import json
import uuid

import pytest

from tests.test_acl3111_keitaro_manager_browser import (
    Fake, KT_MSG, MANAGERS, OPTIONS, PROD, READY, _go, _no_network, _open,  # noqa: F401
    _panel_page, _ready_list, _reopen, _run, _settle,
)

MANAGER = "[data-keitaro-manager]"


@pytest.fixture
def panel():
    api = pytest.importorskip("playwright.sync_api")
    fake = Fake([_run(**READY)])
    fake.creates = []

    def route(r):
        if r.request.url.endswith("/tracking-link"):
            fake.creates.append(r)
            return
        return fake.route(r)

    with api.sync_playwright() as pw:
        browser, page, errors = _panel_page(api, pw, route, scripts=PROD)
        try:
            yield page, fake
            assert not errors
        finally:
            browser.close()


def _start(page):
    _open(page)
    _ready_list(page)
    page.fill("[data-keitaro-domain]", "tkr.lions.example")
    with page.expect_request("**/tracking-link"):
        _go(page)


def test_single_create_even_for_dispatched_events(panel):
    page, fake = panel
    _start(page)
    page.evaluate("""() => {
        const manager = document.querySelector('[data-keitaro-manager]');
        manager.value = '1005';
        manager.dispatchEvent(new Event('change'));
        document.querySelector('[data-keitaro-go]').dispatchEvent(new MouseEvent('click'));
    }""")
    assert page.locator(MANAGER).input_value() == "1101"
    fake.creates[0].fulfill(status=502, json={"error": "Rejected"})
    _settle(page, f"{KT_MSG} === 'Rejected'")
    assert len(fake.creates) == 1
    assert fake.domain_calls == [("1101", "1")]


def test_create_error_survives_domain_refresh_until_retry(panel):
    page, fake = panel
    _start(page)
    fake.creates[0].fulfill(status=502, json={"error": "Rejected"})
    _settle(page, f"{KT_MSG} === 'Rejected'")
    page.select_option(MANAGER, "1005")
    _settle(page, f"{OPTIONS}[0] === 'tkr.wolves.example'")
    assert "Rejected" in page.evaluate(KT_MSG)
    _go(page)
    _settle(page, f"{KT_MSG} === 'Creating…'")


def test_fallback_explains_requester_by_name(panel):
    page, fake = panel
    fake.managers.update(logged_as="missing", requester="1005")
    _open(page)
    _ready_list(page)
    assert "Manager A" in page.evaluate(KT_MSG)
    page.select_option(MANAGER, "1101")
    assert "Manager A" not in page.evaluate(KT_MSG)


@pytest.mark.parametrize("kind", ["managers", "domains"])
def test_old_answer_after_return_to_same_key(panel, kind):
    page, fake = panel
    held = getattr(fake, "held_" + kind)
    setattr(fake, "hold_" + kind, lambda who: not held)
    with page.expect_request("**/keitaro/" + kind + "?*"):
        _open(page)
    if kind == "managers":
        first = fake.rows[0]
        fake.rows = [_run(rid=str(uuid.uuid4()), **dict(READY, requester_id="second"))]
        _reopen(page)
        _ready_list(page)
        fake.rows = [first]
        fake.managers.update(logged_as="1005")
        _reopen(page)
        old = {"managers": MANAGERS, "logged_as": "1101"}
    else:
        page.select_option(MANAGER, "1005")
        _ready_list(page)
        page.select_option(MANAGER, "1101")
        old = {"domains": [{"id": 99, "name": "old.example"}]}
    expected = "1005" if kind == "managers" else "1101"
    _settle(page, f"{OPTIONS}[0] === 'tkr.{'wolves' if kind == 'managers' else 'lions'}.example'")
    with page.expect_event("requestfinished", predicate=lambda r: r == held[0].request):
        held[0].fulfill(content_type="application/json", body=json.dumps(old))
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    assert page.locator(MANAGER).input_value() == expected
    assert "old.example" not in page.evaluate(OPTIONS)


def test_forced_create_needs_confirmation_and_is_sent_once(panel):
    page, fake = panel
    _start(page)
    fake.creates[0].fulfill(status=409, json={"error": "May already exist", "can_force": True})
    _settle(page, f"{KT_MSG} === 'May already exist'")
    new = "[data-keitaro-new]"
    page.once("dialog", lambda d: d.dismiss())
    page.click(new)
    assert len(fake.creates) == 1
    assert "May already exist" in page.evaluate(KT_MSG)
    page.once("dialog", lambda d: d.accept())
    with page.expect_request("**/tracking-link"):
        page.click(new)
    page.evaluate("""() => {
        for (const sel of ['[data-keitaro-new]', '[data-keitaro-go]'])
            document.querySelector(sel).dispatchEvent(new MouseEvent('click'));
    }""")
    _settle(page, f"{KT_MSG} === 'Creating…'")
    assert [r.request.post_data_json.get("force", False) for r in fake.creates] == [False, True]
