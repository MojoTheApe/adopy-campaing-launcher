"""ACL-3111 [Q3-A]: the Generate panel preselects "Logged as", not the machine's .env owner (browser, no network)."""
import json
import socket

import pytest
import requests

from tests.test_keitaro_link_3045 import PROD, Panel, _panel_page, _run

MANAGERS = ["Manager A", "Manager B"]


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("ACL-3111 tests must not reach the network")

    monkeypatch.setattr(requests, "request", refuse)
    monkeypatch.setattr(requests.Session, "request", refuse)
    real = socket.getaddrinfo

    def dns(host, *a, **kw):
        if host in (None, "localhost", "127.0.0.1", "::1"):
            return real(host, *a, **kw)
        raise AssertionError(f"ACL-3111 tests must not resolve {host}")

    monkeypatch.setattr(socket, "getaddrinfo", dns)


class BuyersPanel(Panel):
    """The 3045 fake with our own /api/buyers answer; records the send bodies."""

    def __init__(self, buyers):
        super().__init__([])
        self.buyers = buyers
        self.posted = _run(status="running")
        self.sent = []

    def route(self, r):
        url, method = r.request.url, r.request.method
        if url.endswith("/api/buyers"):
            return r.fulfill(content_type="application/json", body=json.dumps(self.buyers))
        if url.endswith("/api/limited-qa/requests") and method == "POST":
            self.sent.append(json.loads(r.request.post_data))
        return super().route(r)


def _wait_manager(page, value):
    page.wait_for_function("document.querySelectorAll('[data-lqa-manager] option').length > 1")
    page.wait_for_function(f"document.querySelector('[data-lqa-manager]').value === {json.dumps(value)}")


def _send(page, fake):
    page.click("[data-lqa-go]")
    page.wait_for_function("document.querySelector('[data-lqa-msg]').textContent === 'Request sent.'")
    return fake.sent[-1]


def test_panel_preselects_logged_as():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = BuyersPanel({"buyers": MANAGERS, "selected": "Manager B", "default": "Manager A"})
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        page.get_by_role("button", name="Generate").click()
        _wait_manager(page, "Manager B")
        page.wait_for_function("document.querySelector('[data-lqa-urls]').value !== ''")
        assert _send(page, fake)["requester_id"] == "Manager B"
        assert not errors, errors
        browser.close()


def test_panel_keeps_manual_choice_until_reload():
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = BuyersPanel({"buyers": MANAGERS, "selected": "Manager B", "default": "Manager A"})
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        page.get_by_role("button", name="Generate").click()
        _wait_manager(page, "Manager B")
        page.select_option("[data-lqa-manager]", "Manager A")
        page.click("[data-lqa-close]")
        page.get_by_role("button", name="Generate").click()
        page.wait_for_timeout(200)  # answers of the reopen have landed
        assert page.locator("[data-lqa-manager]").input_value() == "Manager A"
        assert page.evaluate("document.querySelectorAll('[data-lqa-manager] option').length") == 3
        assert not errors, errors
        browser.close()


def test_manual_choice_survives_a_send_and_is_what_is_sent():
    """Review N8: a non-default manual choice is sent and is still selected after the send."""
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = BuyersPanel({"buyers": MANAGERS + ["Manager C"], "selected": "Manager B", "default": "Manager A"})
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        page.get_by_role("button", name="Generate").click()
        _wait_manager(page, "Manager B")
        page.select_option("[data-lqa-manager]", "Manager C")
        page.wait_for_function("document.querySelector('[data-lqa-urls]').value !== ''")
        assert _send(page, fake)["requester_id"] == "Manager C"
        page.wait_for_timeout(200)  # the repaint after the send has landed
        assert page.locator("[data-lqa-manager]").input_value() == "Manager C"
        assert not errors, errors
        browser.close()


@pytest.mark.parametrize("buyers, expected", [
    ({"buyers": MANAGERS, "default": "Manager A"}, "Manager A"),                          # today's stub shape
    ({"buyers": MANAGERS, "selected": "Not In Stats", "default": "Manager A"}, "Manager A"),
    ({"buyers": MANAGERS, "selected": "Nobody", "default": "Nobody Either"}, ""),
])
def test_panel_without_known_selected_uses_default(buyers, expected):
    sync_api = pytest.importorskip("playwright.sync_api")
    fake = BuyersPanel(buyers)
    with sync_api.sync_playwright() as pw:
        browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD)
        page.get_by_role("button", name="Generate").click()
        _wait_manager(page, expected)
        assert not errors, errors
        browser.close()
