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
        if req.url.endswith("/api/builder/onboard"):
            body = req.post_data_json
            sent.append(body)
            if body["query"] == "202":
                return route.fulfill(json={"existing": {"name": "Demo 202", "ref": "second"}})
            if body["action"] == "confirm":
                return route.fulfill(status=409, json={"detail": "Account approval changed."})
            return route.fulfill(json={"account_name": "Demo968", "country": "CL",
                                       "target": "owner@example.test", "ref": "a"*64})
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
        page.click("[data-add]")
        page.get_by_text("Already assigned", exact=False).wait_for(timeout=3000)
        assert page.locator("[data-use]").is_enabled()
        page.fill("input", "968")
        page.click("[data-add]")
        confirm = page.get_by_text("Confirm and use", exact=True)
        confirm.wait_for(timeout=3000)
        assert "owner@example.test" in page.locator("[role=status]").inner_text()
        page.fill("input", "969")
        assert not confirm.is_visible()
        page.fill("input", "968")
        page.click("[data-add]")
        confirm.click()
        page.get_by_text("Account approval changed.").wait_for(timeout=3000)
        assert sent[-1] == {"action":"confirm", "query":"968", "country":"Chile", "ref":"a"*64}
        browser.close()
