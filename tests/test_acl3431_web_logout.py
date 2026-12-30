"""ACL-3431: Log out ends one browser's sign-in, keeps drafts and never shows the old page again. No network."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from urllib.parse import urlparse

import pytest

from tests.test_acl3098_gateway_trust import KEY_A, PUBLIC, claims, gw  # noqa: F401
from tests.test_acl1819_preflight_browser import _page_html, browser  # noqa: F401

STATIC = Path(__file__).resolve().parent.parent / "src/web/static"
EMAIL = "user.a@example.com"
SAME = {"Origin": f"https://{PUBLIC}"}


def _auth(token, **extra):
    return {"Cf-Access-Jwt-Assertion": token, **extra}


def test_logout_ends_only_this_sign_in(gw):  # noqa: F811
    mine, other_browser, colleague = (KEY_A.sign(claims(jti="1")), KEY_A.sign(claims(jti="2")),
                                      KEY_A.sign(claims(jti="3", email="user.b@example.com")))
    assert gw.client.get("/", headers=_auth(mine)).status_code == 200
    out = gw.client.post("/web-logout", headers=_auth(mine, **SAME), follow_redirects=False)
    assert (out.status_code, out.headers["location"]) == (303, "/cdn-cgi/access/logout")
    assert out.headers["clear-site-data"] == '"cache"', "drafts in browser storage must survive"
    assert out.headers["cache-control"] == "no-store"
    again = gw.client.get("/api/anything", headers=_auth(mine))
    assert again.status_code == 401 and "Signed out" in again.text and EMAIL not in again.text
    for token in (other_browser, colleague):
        assert gw.client.get("/", headers=_auth(token)).status_code == 200


def test_another_site_cannot_log_a_person_out(gw):  # noqa: F811
    token = KEY_A.sign(claims())
    for headers in ({"Origin": "https://evil.example"}, {"Origin": "null", "Sec-Fetch-Site": "cross-site"}, {}):
        assert gw.client.post("/web-logout", headers=_auth(token, **headers), follow_redirects=False).status_code == 403
    assert gw.client.get("/", headers=_auth(token)).status_code == 200


def test_an_expired_sign_in_can_still_log_out(gw):  # noqa: F811
    out = gw.client.post("/web-logout", headers=_auth(KEY_A.sign(claims(exp=1)), **SAME), follow_redirects=False)
    assert out.status_code == 303


def test_desktop_has_no_log_out(monkeypatch):
    monkeypatch.delenv("ACL_WEB_USER", raising=False)
    html = _page_html("api")
    assert 'action="/web-logout"' not in html and "/static/web_logout.js" not in html


@pytest.mark.parametrize("width", [1280, 390])
def test_button_saves_then_leaves_and_covers_other_tabs(browser, monkeypatch, width):  # noqa: F811
    monkeypatch.setenv("ACL_WEB_USER", EMAIL)
    html, calls = _page_html("api"), []
    context = browser.new_context(viewport={"width": width, "height": 900})

    def route(r):
        path = urlparse(r.request.url).path
        if path == "/web-logout":
            calls.append(("logout", r.request.method))
            return r.fulfill(content_type="text/html", body="<h1>Signed out</h1>")
        if path == "/api/builder-state":
            if r.request.method == "POST":
                body = json.loads(r.request.post_data)
                calls.append(("save", body["name"]))
                return r.fulfill(json={"ok": True, "accepted": True, "doc": {"saved_at": body["saved_at"], "data": body["data"]}})
            return r.fulfill(json={"ok": True, "docs": {}})
        if r.request.resource_type == "document":
            return r.fulfill(content_type="text/html", body=html)
        asset = STATIC / Path(path).name
        if path.startswith("/static/") and asset.is_file():
            return r.fulfill(path=str(asset))
        if r.request.resource_type == "script":
            return r.fulfill(content_type="application/javascript", body="")
        return r.fulfill(json={"files": [], "profiles": [], "rows": [], "accounts": {}, "waiting": False,
                               "identity": {"email": EMAIL, "role": "buyer"}, "buyers": [], "groups": []})

    try:
        context.route("**/*", route)
        page, other = context.new_page(), context.new_page()
        for tab in (page, other):
            tab.goto("https://acl.test/")
        button = page.get_by_role("button", name="Log out", exact=True)
        button.wait_for()
        page.wait_for_function("() => window.cbSrv && cbSrv.ready()")
        page.locator("#work-identity").evaluate("el => { el.textContent = 'long.employee.name@example.com · Team lead'; }")
        box, name = button.bounding_box(), page.locator("#work-identity").bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= width
        assert name and abs((box["y"] + box["height"] / 2) - (name["y"] + name["height"] / 2)) < 60
        if width == 1280:
            assert box["x"] >= name["x"] + name["width"], "beside the email, not under it"
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        page.evaluate("""() => { window._d = {n: 1};
          cbSrv.register('test-doc', {snapshot: () => window._d, legacyAt: () => 0, apply: () => {}});
          window._d = {n: 2}; cbSrv.note('test-doc'); }""")
        if os.environ.get("ACL3431_SHOTS"):
            page.screenshot(path=os.path.join(os.environ["ACL3431_SHOTS"], f"logout-{width}.png"))
        # The other tab must be covered as soon as it hears of the log out, and it reloads itself 1.5 s later,
        # so a busy machine can miss the covered state. A second listener, added after the product's own and
        # therefore called after it, records what it finds, in storage that survives the reload.
        other.evaluate("""() => { new BroadcastChannel('acl-logout').onmessage = () => sessionStorage.setItem(
          'test-covered', document.documentElement.style.visibility === 'hidden' ? '1' : '0'); }""")
        assert other.evaluate("sessionStorage.getItem('test-covered')") is None
        calls.clear()
        button.focus()
        with page.expect_navigation():
            page.keyboard.press("Enter")
        assert calls.index(("save", "test-doc")) < calls.index(("logout", "POST"))
        assert [c for c in calls if c[0] == "logout"] == [("logout", "POST")]
        # Read in the same step as the wait: the tab may reload right after it.
        covered = other.wait_for_function("() => sessionStorage.getItem('test-covered')", timeout=15000)
        assert covered.json_value() == "1", "covered when the message arrives"
    finally:
        context.close()


def test_a_failed_save_does_not_block_leaving_and_keeps_the_browser_copy():
    code = (STATIC / "web_logout.js").read_text(encoding="utf-8")
    assert ".catch(function () {})" in code
    assert not re.search(r"localStorage\s*\.\s*(clear|removeItem)", code)


def test_log_out_follows_cloudflare_to_another_address_under_the_page_policy(browser):  # noqa: F811
    """Chrome blocks a form whose redirect leaves the site when the page says form-action 'self'."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    seen = []

    class Site(BaseHTTPRequestHandler):
        def _answer(self, status, body=b"", **headers):
            self.send_response(status)
            for name, value in {"Content-Length": str(len(body)), **headers}.items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            seen.append(("POST", self.path))
            self._answer(303, Location="/cdn-cgi/access/logout")

        def do_GET(self):
            seen.append(("GET", self.path))
            if self.path == "/":
                page = (b"<form id='work-logout' method='post' action='/web-logout'><button>Log out</button></form>"
                        b"<script src='/static/web_logout.js'></script>")
                return self._answer(200, page, Content_Type="text/html",
                                    Content_Security_Policy="default-src 'self'; form-action 'self'")
            if self.path.startswith("/static/"):
                return self._answer(200, (STATIC / "web_logout.js").read_bytes(), Content_Type="application/javascript")
            if self.path == "/cdn-cgi/access/logout":
                return self._answer(302, Location=f"http://localhost:{self.server.server_port}/signed-out")
            return self._answer(200, b"<h1>Signed out</h1>", Content_Type="text/html")

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    page = browser.new_page()
    try:
        page.goto(f"http://127.0.0.1:{server.server_port}/")
        page.get_by_role("button", name="Log out").click()
        page.wait_for_url("http://localhost:*/signed-out", timeout=8000)
        assert ("POST", "/web-logout") in seen
    finally:
        page.close()
        server.shutdown()
        server.server_close()
