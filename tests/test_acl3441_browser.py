from pathlib import Path

from playwright.sync_api import sync_playwright


def test_shared_picker():
    web = Path(__file__).resolve().parents[1] / "src/web"
    html = (web / "templates/report.html").read_text(encoding="utf8")
    start = html.index('<dialog id="builder-account-dialog"')
    dialog = html[start:html.index("</dialog>", start)+9]
    sent = []

    def serve(route):
        req = route.request
        if req.url.endswith("/api/builder/accounts"):
            if req.method == "POST":
                sent.append(req.post_data_json)
                return route.fulfill(status=409, json={"ok": False})
            return route.fulfill(json={"accounts": [{"name": "Demo 101", "ref": "first"},
                                                     {"name": "Demo 202", "ref": "second"}]})
        return route.fulfill(content_type="text/html", body=dialog)

    with sync_playwright() as pw:
        import os

        browser = pw.chromium.launch(executable_path=os.environ.get("ACL_BROWSER_EXECUTABLE") or None)
        page = browser.new_page()
        page.route("**/*", serve)
        page.goto("https://builder.example/")
        page.add_script_tag(path=str(web / "static/builder_accounts.js"))
        page.evaluate("window.aclPickBuilderAccount('Chile')")
        page.fill("input", "202")
        assert page.locator("option").count() == 1
        assert page.locator("[data-use]").is_disabled()
        page.select_option("select", "second")
        page.click("[data-use]")
        page.get_by_text("Could not prepare", exact=False).wait_for(timeout=3000)
        assert sent == [{"ref": "second", "country": "Chile"}]
        browser.close()
