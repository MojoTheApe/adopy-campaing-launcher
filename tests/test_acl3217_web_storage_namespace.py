"""ACL-3217 (ACL-3098 M7a): every web-mode employee has their own localStorage keys.

The browser test runs a real headless Chromium with no network. Pages are served through `page.route`
on one fake address, as with the shared public address of web mode.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from src.web.app import templates
from src.web.web_child import USER_ENV, user_namespace

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "src" / "web" / "templates"
USER_A = "user.a@example.com"
USER_B = "user.b@example.com"
ORIGIN = "https://acl.test"


def snippet(monkeypatch, user: str | None) -> str:
    if user is None:
        monkeypatch.delenv(USER_ENV, raising=False)
    else:
        monkeypatch.setenv(USER_ENV, user)
    return templates.env.from_string('<head>{% include "_web_storage.html" %}<meta charset="utf-8">').render()


# ── desktop: the keys stay as they are ──────────────────────────────────

def test_desktop_does_not_touch_the_storage(monkeypatch):
    for user in (None, "   "):
        html = snippet(monkeypatch, user)
        assert "localStorage" not in html and "data-acl-web-storage" not in html
        assert html.count("<script") == 1 and "data-acl-page-person" in html      # ACL-3603
    assert "data-acl-page-person" not in snippet(monkeypatch, USER_A)


def test_every_page_loads_the_namespace_before_anything_else():
    pages = [p for p in TEMPLATES.glob("*.html")
             if not p.name.startswith("_") and "<head" in p.read_text(encoding="utf-8")]
    assert {p.name for p in pages} >= {"report.html", "brief.html", "error.html", "loading.html",
                                       "limited_qa.html", "robot_health.html"}
    for page in pages:
        text = page.read_text(encoding="utf-8")
        head = text.index("<head>")
        assert text[head:].startswith('<head>{% include "_web_storage.html" %}'), page.name
        assert "localStorage" not in text[:head], page.name


UNSUPPORTED = re.compile(
    r"localStorage\s*\[|localStorage\.(?!(?:getItem|setItem|removeItem|key|length|clear)\b)\w"
    r"|\bin\s+(?:window\.)?localStorage\b|Object\.(?:keys|entries|values)\(\s*(?:window\.)?localStorage"
    r"|addEventListener\(\s*['\"]storage['\"]|\bonstorage\b|Storage\.prototype")


def test_pages_and_scripts_use_only_what_the_namespace_supports():
    """The wrapper has getItem/setItem/removeItem/key/length/clear. Anything else would silently miss
    the prefix (or lose data), so it must not appear outside the namespace partial itself."""
    files = [*(ROOT / "src" / "web" / "static").rglob("*.js"), *TEMPLATES.rglob("*.html")]
    bad = []
    for f in files:
        if f.name == "_web_storage.html":
            continue
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if UNSUPPORTED.search(line):
                bad.append(f"{f.name}:{n}: {line.strip()[:100]}")
    assert bad == []


@pytest.mark.parametrize("line", ["localStorage['k'] = 1", "localStorage.foo = 1", "'k' in localStorage",
                                  "Object.keys(window.localStorage)", "addEventListener('storage', f)"])
def test_unsupported_pattern_guard_catches(line):
    assert UNSUPPORTED.search(line)


# ── the email never shows ───────────────────────────────────────────────

@pytest.mark.parametrize("user", [USER_A, "Some.Person+tag@Company.example"])
def test_namespace_never_contains_the_email(monkeypatch, user):
    html = snippet(monkeypatch, user)
    ns = user_namespace(user)
    assert re.fullmatch(r"[0-9a-f]{16}", ns)
    assert f'"{ns}"' in html
    low = html.lower()
    for part in (user.lower(), user.split("@")[0].lower(), user.split("@")[1].lower(), "@"):
        assert part not in low


def test_namespaces_differ_between_employees_and_ignore_case():
    assert user_namespace(USER_A) != user_namespace(USER_B)
    assert user_namespace(USER_A.upper()) == user_namespace(USER_A)


# ── real browser ────────────────────────────────────────────────────────

PROBE = """<script>
  window.probe = {
    get: function (k) { return localStorage.getItem(k); },
    set: function (k, v) { localStorage.setItem(k, v); },
    keys: function () { var o = []; for (var i = 0; i < localStorage.length; i++) o.push(localStorage.key(i)); return o.sort(); },
    clear: function () { localStorage.clear(); }
  };
</script></head><body>probe</body></html>"""


@pytest.fixture
def browser_pages(monkeypatch):
    sync_api = pytest.importorskip("playwright.sync_api")
    pages = {"desktop": snippet(monkeypatch, None), "a": snippet(monkeypatch, USER_A),
             "b": snippet(monkeypatch, USER_B)}
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as exc:  # pragma: no cover - a machine without the Playwright browser
            pytest.skip(f"Chromium is not available: {exc}")
        context = browser.new_context()            # one browser profile for every "employee"
        context.route("**/*", lambda route: route.fulfill(
            status=200, content_type="text/html",
            body="<!doctype html><html>" + pages[route.request.url.rsplit("/", 1)[1]] + PROBE))
        page = context.new_page()

        def open_as(who: str):
            page.goto(f"{ORIGIN}/{who}")
            return lambda js, *args: page.evaluate(f"(args) => window.probe.{js}(...args)", list(args))

        yield open_as, page
        browser.close()


def test_two_web_users_in_one_browser_profile_never_see_each_others_drafts(browser_pages):
    open_as, page = browser_pages
    desk = open_as("desktop")
    desk("set", "acl.builder.draft", "old-unprefixed")       # left over from before web mode

    a = open_as("a")
    assert a("get", "acl.builder.draft") is None               # the old key does not carry over
    assert a("keys") == []
    a("set", "acl.builder.draft", "A-draft")
    a("set", "acl.theme", "dark")

    b = open_as("b")
    assert b("get", "acl.builder.draft") is None
    assert b("get", "acl.theme") is None
    assert b("keys") == []
    b("set", "acl.builder.draft", "B-draft")
    b("clear")                                                 # B's clear leaves A's keys alone
    b("set", "acl.builder.draft", "B-draft-2")

    a = open_as("a")
    assert a("get", "acl.builder.draft") == "A-draft"
    assert a("keys") == ["acl.builder.draft", "acl.theme"]

    desk = open_as("desktop")
    assert desk("get", "acl.builder.draft") == "old-unprefixed"
    stored = desk("keys")
    assert "acl.builder.draft" in stored
    assert not any(USER_A in k or USER_B in k or "example.com" in k for k in stored)
    assert f"acl.u.{user_namespace(USER_A)}.acl.builder.draft" in stored
    assert f"acl.u.{user_namespace(USER_B)}.acl.builder.draft" in stored


def test_desktop_page_reads_and_writes_the_same_keys_as_before(browser_pages):
    open_as, _ = browser_pages
    desk = open_as("desktop")
    desk("set", "acl.theme", "light")
    desk("set", "acl.builder.draft", "{}")
    assert desk("keys") == ["acl.builder.draft", "acl.theme"]
    assert desk("get", "acl.theme") == "light"


def test_remove_item_touches_only_the_employees_own_key(browser_pages):
    open_as, _ = browser_pages
    desk = open_as("desktop")
    desk("set", "acl.builder.draft", "old")
    open_as("a")("set", "acl.builder.draft", "A")
    b = open_as("b")
    b("set", "acl.builder.draft", "B")
    _, page = browser_pages
    page.evaluate("() => localStorage.removeItem('acl.builder.draft')")
    assert open_as("b")("get", "acl.builder.draft") is None
    assert open_as("a")("get", "acl.builder.draft") == "A"
    assert open_as("desktop")("get", "acl.builder.draft") == "old"


def test_when_local_storage_cannot_be_replaced_its_methods_still_get_the_prefix(monkeypatch):
    sync_api = pytest.importorskip("playwright.sync_api")
    pages = {"desktop": snippet(monkeypatch, None), "a": snippet(monkeypatch, USER_A),
             "b": snippet(monkeypatch, USER_B)}
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as exc:  # pragma: no cover
            pytest.skip(f"Chromium is not available: {exc}")
        context = browser.new_context()
        # A browser where window.localStorage cannot be redefined.
        context.add_init_script("Object.defineProperty(window, 'localStorage', "
                                "{configurable: false, value: window.localStorage});")
        context.route("**/*", lambda route: route.fulfill(
            status=200, content_type="text/html",
            body="<!doctype html><html>" + pages[route.request.url.rsplit("/", 1)[1]] + PROBE))
        page = context.new_page()
        errors: list[str] = []
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

        def open_as(who):
            page.goto(f"{ORIGIN}/{who}")
            return lambda js, *args: page.evaluate(f"(args) => window.probe.{js}(...args)", list(args))

        open_as("desktop")("set", "acl.builder.draft", "old")
        a = open_as("a")
        assert a("get", "acl.builder.draft") is None
        a("set", "acl.builder.draft", "A")
        b = open_as("b")
        assert b("get", "acl.builder.draft") is None and b("keys") == []
        b("clear")
        assert open_as("a")("get", "acl.builder.draft") == "A"
        assert open_as("desktop")("get", "acl.builder.draft") == "old"
        assert any("could not be replaced" in e for e in errors)
        browser.close()


def _real_error_page(monkeypatch, user):
    if user is None:
        monkeypatch.delenv(USER_ENV, raising=False)
    else:
        monkeypatch.setenv(USER_ENV, user)
    return templates.get_template("error.html").render(title="Test", message="Test message")


def test_a_real_page_reads_the_employees_own_theme(monkeypatch):
    sync_api = pytest.importorskip("playwright.sync_api")
    pages = {"a": _real_error_page(monkeypatch, USER_A), "desktop": _real_error_page(monkeypatch, None)}
    with sync_api.sync_playwright() as p:
        try:
            browser = p.chromium.launch()
        except Exception as exc:  # pragma: no cover
            pytest.skip(f"Chromium is not available: {exc}")
        context = browser.new_context(color_scheme="light")
        context.route("**/*", lambda route: route.fulfill(
            status=200, content_type="text/html", body=pages.get(route.request.url.rsplit("/", 1)[1], "")))
        page = context.new_page()
        page.goto(f"{ORIGIN}/desktop")
        page.evaluate("() => localStorage.setItem('acl.theme', 'dark')")    # someone else's choice
        page.goto(f"{ORIGIN}/a")
        assert page.evaluate("() => document.documentElement.getAttribute('data-theme')") == "light"
        page.evaluate("() => localStorage.setItem('acl.theme', 'dark')")
        page.goto(f"{ORIGIN}/a")
        assert page.evaluate("() => document.documentElement.getAttribute('data-theme')") == "dark"
        page.goto(f"{ORIGIN}/desktop")
        raw = page.evaluate("() => { var o = {}; for (var i = 0; i < localStorage.length; i++) {"
                            " var k = localStorage.key(i); o[k] = localStorage.getItem(k); } return o; }")
        assert raw == {"acl.theme": "dark", f"acl.u.{user_namespace(USER_A)}.acl.theme": "dark"}
        browser.close()


# ── a report page saved before this change ──────────────────────────────

def test_a_saved_report_page_gets_the_namespace_once(monkeypatch):
    from src.web import report_store, web_child

    old = "<!doctype html><html><head><meta charset=\"utf-8\"></head><body><p>report</p></body></html>"
    monkeypatch.setenv(USER_ENV, USER_A)
    page = web_child.with_web_storage(old)
    assert page.startswith("<!doctype html><html><head>\n  <script data-acl-web-storage>")
    assert f'"{user_namespace(USER_A)}"' in page and USER_A not in page
    assert web_child.with_web_storage(page) == page                 # already there: unchanged
    stored = report_store.StoredPage(html=old, saved_at=0.0)
    assert "data-acl-web-storage" in report_store.decorate(stored)
    monkeypatch.delenv(USER_ENV)
    assert web_child.with_web_storage(old) == old                    # desktop: untouched
    assert "data-acl-web-storage" not in report_store.decorate(stored)
