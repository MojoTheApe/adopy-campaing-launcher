"""Offline test of the Web-only panel. Set PLAYWRIGHT_BROWSERS_PATH to the test browser cache."""
from pathlib import Path
from playwright.sync_api import sync_playwright


def main():
    root = Path(__file__).resolve().parents[1] / "src/web"
    markup = (root / "templates/_web_onboarding.html").read_text(encoding="utf-8")
    script = (root / "static/web_onboarding.js").read_text(encoding="utf-8")
    calls, errors = [], []

    def route(r):
        if r.request.url == "https://test.invalid/static/web_onboarding.js":
            return r.fulfill(body=script, content_type="application/javascript")
        if r.request.url == "https://test.invalid/api/operational-scope":
            return r.fulfill(json={"actor": {"email": "admin@example.test", "role": "admin"},
                                   "users": [{"role": "buyer", "email": "buyer@example.test"}]})
        if r.request.url == "https://test.invalid/api/web-onboarding":
            body = r.request.post_data_json
            calls.append(body)
            if body["query"] == "missing":
                return r.fulfill(status=404, json={"error": "Ask a team lead."})
            if body["action"] == "preview":
                return r.fulfill(json={"account_name": "SyntheticDoc968", "country": "CL", "instance": "B",
                                       "target": "buyer@example.test", "ref": "a" * 64})
            return r.fulfill(json={"ok": True})
        if r.request.url.split("#")[0] == "https://test.invalid/":
            return r.fulfill(body=markup, content_type="text/html")
        return r.abort()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", route)
        page.goto("https://test.invalid/#accounts")
        page.select_option("select[name=target]", "buyer@example.test")
        assert page.locator("select[name=instance]").count() == 0
        query = page.locator("input")
        submit = page.get_by_text("Search", exact=True)
        confirm = page.get_by_text("Confirm assignment")
        query.fill("missing")
        submit.click()
        page.get_by_text("Ask a team lead.", exact=True).wait_for()
        assert not confirm.is_visible()
        query.fill("968")
        submit.click()
        confirm.wait_for()
        assert "SyntheticDoc968" in page.get_by_role("status").inner_text()
        query.fill("969")
        assert not confirm.is_visible()
        query.fill("968")
        submit.click()
        confirm.click()
        page.wait_for_url("**/#home")
        assert [x["action"] for x in calls] == ["preview", "preview", "preview", "confirm"]
        assert calls[-1]["ref"] == "a" * 64 and all("instance" not in call for call in calls)
        assert all(x["target"] == "buyer@example.test" for x in calls)
        assert not errors, errors
        browser.close()
    print("Offline Web onboarding UI passed")


if __name__ == "__main__":
    main()
