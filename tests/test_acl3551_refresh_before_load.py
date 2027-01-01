"""ACL-3551: a build refresh that comes while the page is still loading is kept, not thrown away."""
from __future__ import annotations

from tests.test_acl1681_server_drafts import _render, browser  # noqa: F401  (browser is a fixture)

#: Right after `window.cbTree` exists and long before the script that defines cbFormKey: run the queued frame at once.
EARLY = """<script>
window.probe = { early: typeof cbFormKey, seen: [] };
(function () {
  var real = window.requestAnimationFrame, frame = null;
  window.requestAnimationFrame = function (f) { frame = f; return 1; };
  window.cbTree.queueBuildRefresh('zz-probe|key', true);
  window.requestAnimationFrame = real;
  try { frame(); } catch (e) { window.probe.error = String(e); }
})();
</script>"""

#: After every script of the page, before DOMContentLoaded: note which changed keys reach the forms.
SPY = """<script>
(function () {
  var real = window.cbKeyMatches;
  window.cbKeyMatches = function (key, want) { window.probe.seen.push(want); return real(key, want); };
})();
</script>"""


def test_a_build_refresh_before_the_page_is_ready_is_applied_after_load(browser):  # noqa: F811
    html = _render({"Demo": []})
    end = html.index("</script>", html.index("queueBuildRefresh: queueBuildRefresh,")) + len("</script>")
    body = html.rindex("</body>")
    html = html[:end] + EARLY + html[end:body] + SPY + html[body:]
    page = browser.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))

    def route(r):
        if r.request.resource_type == "document":
            r.fulfill(content_type="text/html", body=html)
        else:
            r.fulfill(json={"files": [], "texts": [], "rows": [], "profiles": [], "waiting": False, "docs": {}})

    page.route("**/*", route)
    page.goto("http://acl.test/")
    probe = page.evaluate("window.probe")
    assert probe["early"] == "undefined", "the event must come before cbFormKey is defined"
    assert "error" not in probe, probe["error"]
    page.wait_for_function("window.probe.seen.indexOf('zz-probe|key') !== -1", polling=100)
    assert not errors, errors
    page.close()
