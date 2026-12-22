"""Responsive Web preflight and profile details in a real offline Chromium."""
from __future__ import annotations

import pytest
from tests.test_acl1819_preflight_browser import LIBRARY, _fill_valid, _first, _page_html, _settled_name, browser  # noqa: F401

LONG_ERROR = "Synthetic profile verification failed: " + "unbroken-error-detail-" * 20
LONG_PROFILE = "Synthetic profile " + "unbroken-profile-identity-" * 10


def _assert_no_overlap(card):
    violations = card.evaluate("""card => {
      const errors = [];
      const within = parent => {
        const outer = parent.getBoundingClientRect();
        const children = Array.from(parent.children).filter(el => {
          const r = el.getBoundingClientRect();
          return r.width > 0 && r.height > 0;
        });
        for (const el of children) {
          const r = el.getBoundingClientRect();
          if (r.left < outer.left - 1 || r.right > outer.right + 1)
            errors.push('outside: ' + el.className);
          if (el.clientWidth > 0 && el.scrollWidth > el.clientWidth + 2)
            errors.push('overflow: ' + el.className);
        }
        for (let i = 0; i < children.length; i++) {
          const a = children[i].getBoundingClientRect();
          for (let j = i + 1; j < children.length; j++) {
            const b = children[j].getBoundingClientRect();
            if (Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1 &&
                Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1)
              errors.push('overlap: ' + children[i].className + ' / ' + children[j].className);
          }
        }
      };
      const selectors = ['.cbd-pf-meta', '.cbd-pf-meta .acl-bh-slot', '.acl-bh-panel', '.acl-bh-row', '.cbd-pf-line'];
      for (const el of card.querySelectorAll(selectors.join(','))) {
        if (el.getBoundingClientRect().width > 0) within(el);
      }
      if (card.scrollWidth > card.clientWidth + 2) errors.push('audit card overflow');
      return errors;
    }""")
    assert not violations, violations


@pytest.mark.parametrize("width,wide", [(1280, False), (1920, True)])
@pytest.mark.parametrize("feed", [False, True], ids=["legacy-panel", "named-feed"])
def test_web_preflight_controls_and_long_profile_details_do_not_overlap(browser, monkeypatch, width, wide, feed):
    from tests.test_acl3370_operational_feed_browser import payload

    current = payload("buyer")
    row = current["groups"][0]["people"][0]["accounts"][0]
    row.update(account_name="Demo", handoff="server", managed_launch="available", transfer={"epoch": 1})
    row["actions"]["take"] = True
    monkeypatch.setenv("ACL_WEB_USER", "buyer@example.test")
    html = _page_html("api")
    if not feed:
        # Standalone legacy panel, with a synthetic long profile, before Feed integration.
        html = html.replace('<script src="/static/operational_feed.js" defer></script>', "")
    assert "data-acl-buyer-hold" in html, "The actual Web profile control must render"
    context = browser.new_context(viewport={"width": width, "height": 900})
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    state = {"checks": 0}
    hold = {"known": True, "held": True, "mine": True, "account": "Demo",
            "by": "synthetic-buyer", "until": "18:30", "profile": {
                "account": LONG_PROFILE, "workspace": "Synthetic workspace", "name": LONG_PROFILE,
                "profile_id": "synthetic-" + "identity" * 16, "folder_id": "folder-" + "identity" * 16},
            "problem": {"problem_reason": LONG_ERROR, "done": 0, "total": 1}}

    def route(r):
        url = r.request.url
        if r.request.resource_type == "document":
            r.fulfill(content_type="text/html", body=html)
        elif "/api/operational-feed?" in url:
            r.fulfill(json=current)
        elif "/api/buyer-holds?" in url:
            assert not feed
            r.fulfill(json={"accounts": {"Demo": hold}})
        elif "/publish-plan/cached" in url:
            r.fulfill(json={"results": []})
        elif "/publish-plan" in url:
            state["checks"] += 1
            r.fulfill(json={"account": "Demo", "results": [], "error": LONG_ERROR, "error_kind": "not_checked", "account_audit": None})
        elif "/api/ad-copy" in url:
            r.fulfill(json={"rows": LIBRARY})
        elif "/preview-publish" in url:
            r.fulfill(json={"plan": []})
        else:
            r.fulfill(json={"files": [], "texts": [], "rows": [], "profiles": [], "waiting": False})

    try:
        page.route("**/*", route)
        page.goto("http://acl.test/")
        page.evaluate("cbDrawer.open()")
        if wide:
            page.locator("#cbd-preset-wide").click()
        _first(page)
        _fill_valid(page)
        _settled_name(page)
        card = page.locator(".cbd-pf:not([hidden])")
        if feed:
            take = card.locator('[data-opf-action="take"]')
            take.wait_for(timeout=5000)
            assert take.inner_text() == "Open on my PC"
            take.focus()
            page.evaluate("() => window.aclBuyerHold.refresh()")
            assert take.evaluate("el => document.activeElement === el")
        else:
            details = card.locator('[data-bh-act="details"]')
            details.wait_for()
            details.focus()
            page.keyboard.press("Enter")
            card.locator(".acl-bh-panel").wait_for()
            assert details.evaluate("el => document.activeElement === el")
            page.evaluate("() => window.aclBuyerHold.refresh()")
            assert details.evaluate("el => document.activeElement === el")
            assert LONG_PROFILE in card.inner_text()
        _assert_no_overlap(card)
        check = card.locator(".cbd-pf-check")
        check.focus()
        page.keyboard.press("Enter")
        page.wait_for_function("document.querySelector('.cbd-pf-meta-failed')")
        assert state["checks"] == 1
        assert LONG_ERROR in card.inner_text()
        # Audit refresh may recreate the hold slot, so expose its details again (without provider calls).
        if feed:
            take.wait_for(timeout=5000)
        elif not card.locator(".acl-bh-panel").is_visible():
            details.wait_for()
            details.click()
        _assert_no_overlap(card)
        assert card.locator(".cbd-pf-check").inner_text() == "Retry"
        if wide:
            page.set_viewport_size({"width": 1280, "height": 900})
            _assert_no_overlap(card)
        assert not errors, errors
    finally:
        context.close()
