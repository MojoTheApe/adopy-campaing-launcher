"""Exercise a Web budget change in the ordinary Home bulk dialog with a synthetic Graph transport."""
import json
from urllib.parse import urlparse

from src.web import staging_budgets as budgets
from tests.test_acl2457_bulk_edit_browser import (
    BulkSite, C1, C2, fill_panel, open_page, tick, world,  # noqa: F401
)
from tests.test_acl3485_staging_budgets import env  # noqa: F401


def test_staging_budget_dialog(open_page, world, env, monkeypatch):
    setup, _ = env
    setup(world)
    monkeypatch.setattr(budgets.auth, "scope", lambda: {"accounts": [{"account_name": name, "ready": True} for name in ("Acc", "Fresh")]})
    handle = BulkSite.handle

    def staging(self, route):
        req = route.request
        path = urlparse(req.url).path
        if not path.startswith("/campaign-commands/"):
            return handle(self, route)
        denied = budgets.web_child.web_refusal(path, req.method, "buyer")
        if denied:
            return route.fulfill(status=denied[0], json={"error": denied[1]})
        if path.endswith("/availability"):
            return route.fulfill(json=budgets.api.availability())
        name = path.rsplit("/", 1)[-1]
        action = "bulk" if path.endswith("/bulk/preview") else "status" if name.startswith("op_") else name
        data, code = budgets.dispatch(action, json.loads(req.post_data) if req.post_data else {"op_id": name})
        return route.fulfill(status=code, json=data)

    monkeypatch.setattr(BulkSite, "handle", staging)
    page, _ = open_page()
    tick(page, C1)
    tick(page, C2)
    page.click(".hc-bulk-go", timeout=5000)
    # Web offers the same bulk fields as Desktop; only the budget is changed here.
    assert page.locator("dialog.acm-edit [data-acm-field]").count() > 1
    fill_panel(page, budget="60")
    page.wait_for_selector("dialog.acm-confirm[open]", timeout=5000)
    assert not world.meta.posts
    page.click('dialog.acm-confirm [data-acm="confirm"]')
    page.wait_for_selector("dialog.acm-result[open]", timeout=10000)
    assert page.inner_text("dialog.acm-result").count("Saved - confirmed by readback") == 2
    assert len(world.meta.posts) == 2 and not page.errors
