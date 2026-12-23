"""Synthetic Web synchronization, revision validators and two independent browser sessions."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from time import monotonic

from fastapi.testclient import TestClient
from playwright.sync_api import expect

from src.web import app as web, my_buyers, operational_auth
from src.web.web_child import WebChildGuard
from tests.test_acl3370_operational_feed import EMAIL, current, rows  # noqa: F401
from tests.test_acl3370_operational_feed_browser import browser, payload  # noqa: F401


def test_conditional_fetch_never_reuses_revoked_scope_or_unavailable_state(current):
    state, calls = current
    state["state_status"] = 200
    guard = WebChildGuard(web.app, secret="synthetic-gateway", user=EMAIL)
    client = TestClient(guard, base_url="http://127.0.0.1:9090", headers={
        "x-acl-gateway": "synthetic-gateway", "x-acl-web-user": EMAIL, "x-acl-web-role": "buyer"})
    first = client.get("/api/operational-feed")
    tag = first.headers["etag"]
    same = client.get("/api/operational-feed", headers={"If-None-Match": tag})
    assert same.status_code == 304 and not same.content and same.headers["x-acl-synced-at"]
    assert len(calls) == 4  # Both current Hub reads are still required for each authorization decision.
    state["state_status"] = 503
    stalled = client.get("/api/operational-feed", headers={"If-None-Match": tag})
    assert stalled.status_code == 200 and stalled.headers["etag"] != tag
    assert stalled.json()["sync"]["state_available"] is False
    assert not any(rows(stalled.json())[0]["actions"].values())
    state["feed_status"] = 403
    revoked = client.get("/api/operational-feed", headers={"If-None-Match": tag})
    assert revoked.status_code == 403 and "groups" not in revoked.json()


def test_web_assignment_retry_uses_stable_actor_scoped_receipt_key(current, monkeypatch):
    sent = []
    def call(http, method, path, key, body):
        assert method == "POST" and path == "/v1/operational-assignment"
        sent.append(body)
        return 200, {"ok": True}
    monkeypatch.setattr(my_buyers, "_call", call)
    operation = {"action": "remove", "assignment_ref": "1" * 64}
    assert operational_auth.change_assignment(operation)[0] == 200
    operational_auth.change_assignment(dict(reversed(list(operation.items()))))
    operational_auth.change_assignment({**operation, "assignment_ref": "2" * 64})
    assert sent[0]["idempotency_key"] == sent[1]["idempotency_key"]
    assert sent[0]["idempotency_key"] != sent[2]["idempotency_key"]
    assert "idempotency_key" not in operation


def test_two_independent_sessions_sync_without_reload_then_revoke(browser):
    html = '<!doctype html><html><body>' + web.templates.env.get_template("_operational_feed.html").render() + '</body></html>'
    script = (Path(__file__).resolve().parents[1] / "src/web/static/operational_feed.js").read_text(encoding="utf-8")
    source = {"revision": 1, "payload": payload("buyer"), "status": 200}
    seen = [[], []]
    contexts, pages = [], []
    def handler(index):
        def route(r):
            url = r.request.url
            if r.request.resource_type == "document":
                return r.fulfill(content_type="text/html", body=html)
            if url.endswith("/static/operational_feed.js"):
                return r.fulfill(content_type="application/javascript", body=script)
            if "/api/operational-feed?" not in url:
                return r.fulfill(status=404, body="")
            tag = f'"fixture-{source["revision"]}"'
            incoming = r.request.headers.get("if-none-match")
            seen[index].append((monotonic(), incoming))
            if source["status"] != 200:
                return r.fulfill(status=source["status"], json={"error": "Current scope revoked"})
            if incoming == tag:
                return r.fulfill(status=304, headers={"etag": tag})
            return r.fulfill(json=source["payload"], headers={"etag": tag})
        return route
    try:
        for index in range(2):
            context = browser.new_context()
            contexts.append(context)
            page = context.new_page(); pages.append(page)
            page.route("**/*", handler(index)); page.goto("https://acl.test/")
            expect(page.get_by_text("Own account", exact=True)).to_be_visible()
        # Change the synthetic confirmed scoped snapshot after both clients have read it.
        source["revision"] = 2
        changed = deepcopy(source["payload"])
        changed["groups"][0]["people"][0]["accounts"][0]["account_name"] = "Confirmed transfer"
        source["payload"] = changed
        started = monotonic()
        latencies = []
        for page in pages:
            expect(page.get_by_text("Confirmed transfer", exact=True)).to_be_visible(timeout=10000)
            latencies.append(monotonic() - started)
        assert max(latencies) <= 10
        assert all(any(tag == '"fixture-1"' for _, tag in entries) for entries in seen)
        source["revision"] = 3
        source["status"] = 403
        for page in pages:
            expect(page.locator(".opf-account")).to_have_count(0, timeout=10000)
            expect(page.locator("#opf-sync-status")).to_contain_text("Current scope revoked")
        assert all(len(entries) <= 5 for entries in seen), seen
        print(f"synthetic sync p95 (n=2, conservative max) {max(latencies):.3f}s; requests {[len(e) for e in seen]}")
    finally:
        for context in contexts:
            context.close()


def test_reconnect_full_snapshot_and_late_reply_cannot_override_current_scope(browser):
    html = '<!doctype html><html><body>' + web.templates.env.get_template("_operational_feed.html").render() + '</body></html>'
    script = (Path(__file__).resolve().parents[1] / "src/web/static/operational_feed.js").read_text(encoding="utf-8")
    source = {"payload": payload("buyer"), "revision": 1}
    received = []
    context = browser.new_context()
    page = context.new_page()
    # Hold an already received response past a later refresh to reproduce completion reordering.
    page.add_init_script("""(() => {
      const original = window.fetch.bind(window);
      window.fetch = async (...args) => {
        const hold = window.holdNext === true;
        window.holdNext = false;
        const response = await original(...args);
        if (hold) await new Promise(resolve => { window.releaseDeferred = resolve; });
        return response;
      };
    })();""")
    def route(r):
        url = r.request.url
        if r.request.resource_type == "document":
            return r.fulfill(content_type="text/html", body=html)
        if url.endswith("/static/operational_feed.js"):
            return r.fulfill(content_type="application/javascript", body=script)
        if "/api/operational-feed?" in url:
            received.append(r.request.headers.get("if-none-match"))
            return r.fulfill(json=source["payload"], headers={"etag": f'"fixture-{source["revision"]}"'})
        return r.fulfill(status=404, body="")
    def rename(name, revision):
        new = deepcopy(source["payload"])
        new["groups"][0]["people"][0]["accounts"][0]["account_name"] = name
        source.update(payload=new, revision=revision)
    try:
        page.route("**/*", route); page.goto("https://acl.test/")
        expect(page.get_by_text("Own account", exact=True)).to_be_visible()
        rename("Delayed older account", 2)
        page.evaluate("window.holdNext = true")
        page.get_by_role("button", name="Refresh", exact=True).click()
        page.wait_for_function("typeof window.releaseDeferred === 'function'")
        rename("Current account", 3)
        page.get_by_role("button", name="Refresh", exact=True).click()
        expect(page.get_by_text("Current account", exact=True)).to_be_visible()
        page.evaluate("window.releaseDeferred()")
        expect(page.get_by_text("Delayed older account", exact=True)).to_have_count(0)
        context.set_offline(True)
        expect(page.locator("#opf-sync-status")).to_contain_text("Offline")
        expect(page.locator(".opf-account")).to_have_count(0)
        rename("Recovered account", 4)
        context.set_offline(False)
        expect(page.get_by_text("Recovered account", exact=True)).to_be_visible(timeout=10000)
        assert received[-1] is None  # Reconnect asks for a full scoped snapshot.
        # Hidden page stops the active timer; revisit immediately refreshes the current snapshot.
        page.evaluate("Object.defineProperty(document, 'hidden', {configurable:true,get:()=>true}); document.dispatchEvent(new Event('visibilitychange'));")
        before = len(received)
        page.wait_for_timeout(7200)
        assert len(received) == before
        rename("Foreground account", 5)
        page.evaluate("Object.defineProperty(document, 'hidden', {configurable:true,get:()=>false}); document.dispatchEvent(new Event('visibilitychange'));")
        expect(page.get_by_text("Foreground account", exact=True)).to_be_visible(timeout=10000)
        assert received[-1] is None
    finally:
        context.close()


def test_pending_external_action_does_not_suspend_sync_or_restore_revoked_rows(browser):
    html = '<!doctype html><html><body>' + web.templates.env.get_template("_operational_feed.html").render() + '</body></html>'
    script = (Path(__file__).resolve().parents[1] / "src/web/static/operational_feed.js").read_text(encoding="utf-8")
    source = {"revoked": False, "revision": 1, "reads": 0}
    context = browser.new_context(); page = context.new_page()
    page.add_init_script("""(() => {
      const original = window.fetch.bind(window);
      window.fetch = (...args) => {
        if (String(args[0]).includes('mlx-profile-open')) {
          return new Promise(resolve => {
            window.completeOldAction = () => resolve(new Response(JSON.stringify({ok:true,message:'Old action completed'}), {status:200}));
          });
        }
        return original(...args);
      };
    })();""")
    def route(r):
        url = r.request.url
        if r.request.resource_type == "document":
            return r.fulfill(content_type="text/html", body=html)
        if url.endswith("/static/operational_feed.js"):
            return r.fulfill(content_type="application/javascript", body=script)
        if "/api/operational-feed?" in url:
            source["reads"] += 1
            if source["revoked"]:
                return r.fulfill(status=403, json={"error": "Current scope revoked"})
            data = payload("buyer")
            if source["revision"] == 2:
                data["groups"][0]["people"][0]["accounts"][0]["actions"]["open_profile"] = False
            elif source["revision"] == 3:
                # A new confirmed ready observation releases the previous successful Open.
                data["groups"][0]["people"][0]["accounts"][0]["observed_at"] = "2026-12-03T12:04:00Z"
            return r.fulfill(json=data, headers={"etag": f'"fixture-{source["revision"]}"'})
        return r.fulfill(status=404, body="")
    try:
        page.route("**/*", route); page.goto("https://acl.test/")
        expect(page.get_by_text("Own account", exact=True)).to_be_visible()
        page.get_by_role("button", name="Open", exact=True).click()
        page.wait_for_function("typeof window.completeOldAction === 'function'")
        expect(page.get_by_role("button", name="Prepare Builder")).to_be_disabled()
        source["revision"] = 2
        expect(page.locator("#opf-sync-status")).to_contain_text("Checked Hub")
        page.wait_for_function("document.querySelector('[data-opf-action=open_profile]').disabled")
        # Polling continues automatically while the provider action remains unresolved.
        page.wait_for_timeout(7300)
        assert source["reads"] >= 2
        expect(page.get_by_role("button", name="Open", exact=True)).to_be_disabled()
        expect(page.get_by_role("button", name="Prepare Builder")).to_be_disabled()
        page.evaluate("window.completeOldAction()")
        expect(page.get_by_role("button", name="Prepare Builder")).to_be_enabled()
        expect(page.get_by_role("button", name="Open", exact=True)).to_be_disabled()
        # A newer scoped policy may permit a new action; its later outcome is ignored after revocation.
        source["revision"] = 3
        page.get_by_role("button", name="Refresh", exact=True).click()
        expect(page.get_by_role("button", name="Open", exact=True)).to_be_enabled()
        page.evaluate("window.completeOldAction = null")
        page.get_by_role("button", name="Open", exact=True).click()
        page.wait_for_function("typeof window.completeOldAction === 'function'")
        source["revoked"] = True
        expect(page.locator(".opf-account")).to_have_count(0, timeout=10000)
        expect(page.locator("#opf-sync-status")).to_contain_text("Current scope revoked")
        page.evaluate("window.completeOldAction()")
        expect(page.get_by_text("Old action completed", exact=True)).to_have_count(0)
        expect(page.locator(".opf-account")).to_have_count(0)
    finally:
        context.close()
