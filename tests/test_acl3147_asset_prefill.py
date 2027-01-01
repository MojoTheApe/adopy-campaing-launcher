"""ACL-3147: the Keitaro step picks the Asset itself: from the picked landings, else this person's last used one.

What the person typed or cleared is never overwritten; "last used" lives in the signed-in person's own folder.
Fakes only: no Keitaro, no Hub, no network. Hosts are *.example.
"""
import json

import pytest
from fastapi.testclient import TestClient

from config import signed_in
from src.keitaro import client as keitaro
from src.web import app as web_app
from src.web import keitaro_links
from tests.test_acl3177_keitaro_link_browser import Fake, _body, _create, _open_kt
from tests.test_acl3177_keitaro_manual_link import FakeKeitaro, cfg  # noqa: F401 — the fixture
from tests.test_keitaro_link_3045 import LINK, PROD, _panel_page, _run, _settle

pytestmark = pytest.mark.usefixtures("generic_cm_map")

BRAND = "document.querySelector('[data-keitaro-brand]').value"
NOTE = "document.querySelector('[data-keitaro-brand-note]').textContent"
PICKED = "From the account’s picked landing."


# ---------------------------------------------------------------- server --

def _data(**changes):
    return {"account": "Demo", "country": "Chile", "landing_urls": ["https://lp.root.example/a"], "brand": "AssetOne",
            "domain_id": "230", "requester_id": "1005", "source": "manual", **changes}


def _hint(account="Demo"):
    client = TestClient(web_app.app, base_url="http://127.0.0.1")
    reply = client.post("/api/account-landings", data={"account_label": account, "op": "get"})
    assert reply.status_code == 200
    return reply.json().get("last_asset")


def test_a_created_link_is_remembered_for_its_account(cfg, monkeypatch):  # noqa: F811
    monkeypatch.setattr(keitaro, "create_tracking_link", FakeKeitaro())
    assert _hint() is None
    keitaro_links.create_link(_data())
    assert _hint() == "AssetOne" and _hint("FacebookDemo") == "AssetOne"
    assert _hint("Other") is None
    keitaro_links.create_link(_data(brand="AssetTwo", force=True))
    assert _hint() == "AssetTwo"
    # the saved link answers a repeat press: the asset it was made with is the last one used again
    keitaro_links.create_link(_data(account="Other"))
    keitaro_links.create_link(_data(account="Other", brand="AssetThree", landing_urls=["https://lp.root.example/b"]))
    keitaro_links.create_link(_data(account="Other"))
    assert _hint("Other") == "AssetOne"


def test_a_failed_link_is_not_remembered(cfg, monkeypatch):  # noqa: F811
    fake = FakeKeitaro()
    monkeypatch.setattr(keitaro, "create_tracking_link", fake)
    keitaro_links.create_link(_data())
    fake.fail = keitaro.KeitaroError("refused")
    with pytest.raises(keitaro.KeitaroError):
        keitaro_links.create_link(_data(brand="AssetTwo", force=True))
    assert _hint() == "AssetOne"


def test_last_used_belongs_to_the_signed_in_person(cfg, monkeypatch):  # noqa: F811
    monkeypatch.setattr(keitaro, "create_tracking_link", FakeKeitaro())
    first, second = "first@team.example", "second@team.example"
    (cfg / signed_in.LABEL_FILE).write_text(json.dumps({"person": signed_in.person_id(first)}), encoding="utf-8")
    with signed_in.person_scope(first):
        keitaro_links.create_link(_data())
        assert keitaro_links.last_asset("Demo") == "AssetOne"
    with signed_in.person_scope(second):
        assert keitaro_links.last_asset("Demo") == ""


def test_a_broken_hint_file_only_means_no_hint(cfg, monkeypatch):  # noqa: F811
    monkeypatch.setattr(keitaro, "create_tracking_link", FakeKeitaro())
    keitaro_links._last_asset_path().write_bytes(b"\xff not json")
    assert _hint() is None
    assert keitaro_links.create_link(_data())["tracking_url"]
    assert _hint() == "AssetOne"


# --------------------------------------------------------------- browser --

class Hints(Fake):
    def __init__(self, rows=(), landings=(), last=None):
        super().__init__(list(rows))
        self.landings, self.last = list(landings), last

    def route(self, r):
        if "/api/account-landings" in r.request.url:
            body = {"ok": True, "landings": self.landings}
            if self.last:
                body["last_asset"] = self.last
            return r.fulfill(content_type="application/json", body=json.dumps(body))
        return super().route(r)


def _landing(url, asset, lid=1):
    return {"id": lid, "url": url, "asset": asset}


@pytest.fixture
def panel():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        browsers = []

        def start(fake):
            browser, page, errors = _panel_page(sync_api, pw, fake.route, scripts=PROD, body=_body())
            browsers.append((browser, errors))
            _open_kt(page)
            return page

        yield start
        for browser, errors in browsers:
            assert not errors, errors
            browser.close()


def _shows(page, value, note):
    _settle(page, f"{BRAND} === {json.dumps(value)} && {NOTE} === {json.dumps(note)}")


def _reopen(page):
    page.click("[data-keitaro-close]")
    with page.expect_response("**/api/account-landings"):
        _open_kt(page)
    page.wait_for_timeout(100)


def test_the_landing_wins_over_the_last_used_asset(panel):
    page = panel(Hints(landings=[_landing("https://lp.example/a", "AssetOne"),
                                 _landing("https://lp.example/b", "assetone ", 2)], last="AssetOld"))
    _shows(page, "AssetOne", PICKED)
    page.fill("[data-keitaro-urls]", "https://lp.typed.example/other")   # typed by hand: not "the landing"
    _shows(page, "AssetOne", PICKED)
    page.fill("[data-keitaro-urls]", "https://lp.example/a")
    _shows(page, "AssetOne", "From the landing.")


def test_the_last_used_asset_is_filled_when_no_landing_has_one(panel):
    page = panel(Hints(landings=[_landing("https://lp.example/a", None)], last="AssetOld"))
    _shows(page, "AssetOld", "Last used by you for this account.")


def test_nothing_known_leaves_the_field_empty_and_create_works(panel):
    fake = Hints()
    page = panel(fake)
    page.fill("[data-keitaro-urls]", "https://lp.typed.example/a")
    _shows(page, "", "")
    page.fill("[data-keitaro-brand]", "Typed asset")
    _create(page)
    page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
    assert [b["brand"] for b in fake.links] == ["Typed asset"]


def test_different_assets_fill_nothing_until_the_used_landing_is_known(panel):
    page = panel(Hints(landings=[_landing("https://lp.example/a", "AssetOne"),
                                 _landing("https://lp.example/b", "AssetTwo", 2)], last="AssetOld"))
    differ = "The landings have different assets (AssetOne, AssetTwo). Choose one."
    _shows(page, "", differ)
    assert page.eval_on_selector_all("[data-keitaro-assets] option", "n => n.map(o => o.value)") == [
        "AssetOne", "AssetTwo"]
    # the typed URL is one of the picked landings, written a little differently
    page.fill("[data-keitaro-urls]", "http://LP.example/b/")
    _shows(page, "AssetTwo", "From the landing.")
    page.fill("[data-keitaro-urls]", "https://lp.example/other")
    _shows(page, "", differ)


def test_the_landing_used_by_the_lp_duplication_request_decides(panel):
    ready = _run(status="succeeded", result_urls=["https://root.example/copy"],
                 source_urls=["https://lp.example/b"])
    page = panel(Hints(rows=[ready], landings=[_landing("https://lp.example/a", "AssetOne"),
                                               _landing("https://lp.example/b", "AssetTwo", 2)]))
    _shows(page, "AssetTwo", "From the landing.")


@pytest.mark.parametrize("typed", ["My own", ""])
def test_what_the_person_typed_or_cleared_is_never_overwritten(panel, typed):
    fake = Hints(landings=[_landing("https://lp.example/a", "AssetOne")])
    page = panel(fake)
    _shows(page, "AssetOne", PICKED)
    page.fill("[data-keitaro-brand]", typed)
    fake.landings = [_landing("https://lp.example/a", "AssetNew")]
    _reopen(page)
    page.fill("[data-keitaro-urls]", "https://lp.example/a")
    assert page.evaluate(BRAND) == typed and page.evaluate(NOTE) == ""


def test_an_older_answer_does_not_replace_a_newer_one(panel):
    # ACL-3670: closed and opened again before the first read of the landings answered.
    held = []

    class Slow(Hints):
        def route(self, r):
            if "/api/account-landings" in r.request.url and not held:
                return held.append(r)
            return super().route(r)

    page = panel(Slow(landings=[_landing("https://lp.example/a", "AssetNew")]))
    _reopen(page)
    _shows(page, "AssetNew", PICKED)
    held[0].fulfill(content_type="application/json",
                    body=json.dumps({"ok": True, "landings": [_landing("https://lp.example/a", "AssetStale")]}))
    page.wait_for_timeout(200)
    assert page.evaluate(BRAND) == "AssetNew"


def test_an_older_link_made_with_another_asset_is_not_remembered(cfg, monkeypatch):  # noqa: F811
    monkeypatch.setattr(keitaro, "create_tracking_link", FakeKeitaro())
    keitaro_links.create_link(_data())
    keitaro_links.create_link(_data(brand="AssetTwo", landing_urls=["https://lp.root.example/b"]))
    got = keitaro_links.create_link(_data(brand="AssetThree"))   # the link made with AssetOne is returned
    assert got["existing"] and got["note"]
    assert _hint() == "AssetTwo"


def test_the_prefilled_asset_is_sent_and_a_failed_read_changes_nothing(panel):
    fake = Hints(landings=[_landing("https://lp.example/a", "AssetOne")])
    page = panel(fake)
    _shows(page, "AssetOne", PICKED)
    fake.landings = None  # the next answer has no list
    _reopen(page)
    assert page.evaluate(BRAND) == "AssetOne"
    page.fill("[data-keitaro-urls]", "https://lp.example/a")
    _create(page)
    page.get_by_role("link", name=LINK["tracking_url"]).wait_for()
    assert [b["brand"] for b in fake.links] == ["AssetOne"]
