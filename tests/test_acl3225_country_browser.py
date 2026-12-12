"""ACL-3225 (T6): the Generate and Keitaro blocks of one account work per country.

Two builder country blocks (Mexico, Germany) of one account on one page, the real row markup and scripts;
every route is a stub. Made-up account, example domains.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = (ROOT / "src/web/templates/report.html").read_text(encoding="utf-8")
_ROW = TEMPLATE[TEMPLATE.index("<div class=\"cb-preflight-row cb-landings\""):TEMPLATE.index("{# Account config row #}")]
CSS = "\n".join(line for line in TEMPLATE.splitlines() if line.lstrip().startswith(".cb-lqa"))
SCRIPTS = ("lqa_progress.js", "lqa_landing.js", "account_limited_qa.js", "account_keitaro_link.js")

A_ID, B_ID = str(uuid.uuid4()), str(uuid.uuid4())
A_LINK, B_LINK = "https://tkr.example/MxLink01", "https://tkr.example/DeLink01"
BUSY = "A request for this account and country is in progress."


def _row(country, key, lqa="1"):
    return (_ROW.replace("{{ acc_label | e }}", "Demo").replace("{{ c.country | e }}", country)
            .replace("{{ ck | e }}", key).replace("{{ (pf.domain or '') | e }}", "root.example")
            .replace("{{ (pf.domain_source or '') | e }}", "")
            .replace("{{ '1' if limited_qa_enabled() else '' }}", lqa)
            .replace("{{ '1' if keitaro_enabled() else '' }}", "1"))


def _rec(rid, country, key, status="succeeded", link=None, created="2026-12-12T08:00:00+00:00"):
    rec = {"request_id": rid, "status": status, "target_domain": "root.example", "country": country,
           "country_key": key, "facebook_account": "Demo", "requester_id": "Dan Dicker", "jira_issue_key": "MAR-1",
           "result_urls": ["https://root.example/" + key.lower()] if status == "succeeded" else [],
           "result_items": [], "created_at": created}
    if link:
        rec["keitaro"] = {"tracking_url": link, "campaign_id": 1, "name": "Campaign " + key}
    return rec


class Page:
    """One page with the MX and DE blocks; ``rows`` is what the request list answers."""

    def __init__(self, rows, lqa="1", preflight=None):
        self.rows = list(rows)
        self.posts = []
        self.list_reads = 0
        self.link_posts = []
        self.mark = 0
        self.lqa = lqa
        self.preflight = preflight or {}

    def route(self, r):
        url, method = r.request.url, r.request.method
        body = {}
        if url == "http://acl.test/":
            return r.fulfill(content_type="text/html", body="<html></html>")
        if url.endswith("/api/buyers"):
            body = {"buyers": ["Dan Dicker"], "default": "Dan Dicker"}
        elif url.endswith("/api/limited-qa/requests") and method == "POST":
            sent = json.loads(r.request.post_data)
            self.posts.append(sent)
            rec = _rec(str(uuid.uuid4()), sent["country"], "DE" if sent["country"] == "Germany" else "MX", "running")
            self.rows.insert(0, rec)
            return r.fulfill(status=202, content_type="application/json", body=json.dumps(rec))
        elif url.endswith("/api/limited-qa/requests"):
            self.list_reads += 1
            body = {"requests": self.rows}
        elif "/api/limited-qa/requests/" in url:
            rid = url.rsplit("/", 1)[1]
            body = next((x for x in self.rows if x["request_id"] == rid), {"error": "unknown"})
        elif url.endswith("/api/keitaro/tracking-link"):
            self.link_posts.append(json.loads(r.request.post_data))
            return r.fulfill(status=409, content_type="application/json", body=json.dumps(
                {"error": "Keitaro already has a campaign or offer named «Campaign DE». Your existing link is kept.",
                 "name_taken": True}))
        elif "/api/keitaro/managers" in url:
            body = {"managers": [{"id": "1005", "name": "Dan Dicker", "team": "Team"}], "logged_as": "1005",
                    "requester": "1005"}
        elif "/api/keitaro/domains" in url:
            body = {"domains": [{"id": 230, "name": "t.example"}]}
        elif url.endswith("/api/account-landings"):
            body = {"ok": True, "landings": [{"id": 1, "url": "https://lp.example/a", "asset": "AssetOne"}]}
        r.fulfill(content_type="application/json", body=json.dumps(body))

    def __enter__(self):
        self.sync_api = pytest.importorskip("playwright.sync_api")
        self.pw = self.sync_api.sync_playwright().start()
        try:
            self.browser = self.pw.chromium.launch()
        except self.sync_api.Error as exc:
            self.pw.stop()
            pytest.skip(f"no browser: {exc}")
        self.page = self.browser.new_page()
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.route("**/*", self.route)
        self.page.goto("http://acl.test/")
        self.page.set_content(f"<style>{CSS}</style><div id=mx>{_row('Mexico', 'MX', self.lqa)}</div>"
                              f"<div id=de>{_row('Germany', 'DE', self.lqa)}</div>")
        self.page.evaluate("pf => { window.ACCOUNT_PREFLIGHT = pf; }", self.preflight)
        for name in SCRIPTS:
            self.page.add_script_tag(content=(ROOT / "src/web/static" / name).read_text(encoding="utf-8"))
        return self

    def __exit__(self, *exc):
        self.browser.close()
        self.pw.stop()

    def block(self, key):
        return self.page.locator("#mx" if key == "MX" else "#de")

    def js(self, key, expr):
        return self.page.evaluate(f"(() => {{ const b = document.querySelector('#{key.lower()}'); return {expr}; }})()")

    def wait(self, key, expr):
        self.page.wait_for_function(f"(() => {{ const b = document.querySelector('#{key.lower()}'); return {expr}; }})()")

    def open_generate(self, key):
        self.mark = self.list_reads
        self.block(key).get_by_role("button", name="Generate").click()
        self.wait(key, "b.querySelector('[data-lqa-manager]').value === 'Dan Dicker'")

    def open_keitaro(self, key):
        self.mark = self.list_reads
        self.block(key).get_by_role("button", name="Keitaro link").click()
        self.wait(key, "!b.querySelector('[data-keitaro]').hidden")


def _settle(p):
    """Wait until the block read the request list after the last open, then let it paint."""
    for _ in range(100):
        if p.list_reads > p.mark:
            break
        p.page.wait_for_timeout(50)
    assert p.list_reads > p.mark, "the request list was never read"
    p.page.wait_for_timeout(200)


def test_country_b_block_is_not_locked_by_country_a_finished_request():
    with Page([_rec(A_ID, "Mexico", "MX", link=A_LINK)]) as p:
        p.open_generate("DE")
        _settle(p)
        assert p.js("DE", "b.querySelector('[data-lqa-result]').innerText") == ""
        assert p.js("DE", "b.querySelector('[data-lqa-go]').disabled") is False
        assert p.js("DE", "b.querySelector('[data-lqa-msg]').textContent") != BUSY
        p.open_keitaro("DE")
        _settle(p)
        assert p.js("DE", "b.querySelector('[data-keitaro-urls]').value") == ""
        assert p.js("DE", "b.querySelector('[data-keitaro-source]').textContent") == "Type the landing URLs, one per line."
        assert p.js("DE", "b.querySelector('[data-keitaro-urls]').disabled") is False
        assert p.js("DE", "b.querySelector('[data-keitaro-result]').innerText") == ""
        # the MX link is only listed, read-only
        assert p.js("DE", "b.querySelector('[data-keitaro-other-country]').textContent") == A_LINK
        assert p.js("DE", "b.querySelector('[data-keitaro-others]').querySelectorAll('button').length") == 0
        # the MX block still shows its own request
        p.open_generate("MX")
        p.wait("MX", "b.querySelector('[data-lqa-result]').innerText.startsWith('Done')")
        assert not p.errors, p.errors


def test_running_country_a_does_not_busy_country_b():
    with Page([_rec(A_ID, "Mexico", "MX", status="running")]) as p:
        p.open_generate("MX")
        p.wait("MX", f"b.querySelector('[data-lqa-msg]').textContent === {json.dumps(BUSY)}")
        p.open_generate("DE")
        _settle(p)
        assert p.js("DE", "b.querySelector('[data-lqa-msg]').textContent") != BUSY
        assert p.js("DE", "b.querySelector('[data-lqa-go]').disabled") is False
        p.block("DE").locator("[data-lqa-go]").click()
        p.wait("DE", "b.querySelector('[data-lqa-msg]').textContent === 'Request sent.'")
        assert [x["country"] for x in p.posts] == ["Germany"]
        assert not p.errors, p.errors


def test_country_block_shows_only_its_own_request_and_link():
    rows = [_rec(B_ID, "Germany", "DE", link=B_LINK, created="2026-12-12T09:00:00+00:00"),
            _rec(A_ID, "Mexico", "MX", link=A_LINK)]
    with Page(rows) as p:
        for key, own, other in (("MX", A_LINK, B_LINK), ("DE", B_LINK, A_LINK)):
            p.open_keitaro(key)
            p.wait(key, f"b.querySelector('[data-keitaro-result]').innerText.includes({json.dumps(own)})")
            assert other not in p.js(key, "b.querySelector('[data-keitaro-result]').innerText")
            assert p.js(key, "b.querySelector('[data-keitaro-source]').textContent").endswith(
                A_ID if key == "MX" else B_ID)
            others = p.js(key, "[...b.querySelectorAll('[data-keitaro-other-country]')].map(a => [a.textContent, a.href, a.target, a.rel])")
            assert others == [[other, other, "_blank", "noopener noreferrer"]]
            assert p.js(key, "b.querySelector('[data-keitaro-others]').querySelectorAll('button').length") == 0
        assert not p.errors, p.errors


def test_other_country_links_shown_when_lp_duplication_off():
    pf = {"Demo": {"link": "", "links": {"MX": A_LINK, "DE": B_LINK}, "links_status": {"MX": "tracking"}}}
    with Page([], lqa="", preflight=pf) as p:
        p.open_keitaro("DE")
        p.wait("DE", "!b.querySelector('[data-keitaro-others]').hidden")
        lines = p.js("DE", "[...b.querySelectorAll('[data-keitaro-other-country]')].map(a => a.getAttribute('data-keitaro-other-country') + ' ' + a.textContent)")
        assert lines == ["MX " + A_LINK]
        assert p.js("DE", "b.querySelector('[data-keitaro-urls]').value") == ""
        assert not p.errors, p.errors


def test_other_countries_list_hidden_when_empty_and_escapes_text():
    bad = "javascript:alert(1)"
    rows = [_rec(A_ID, "<b>Mexico</b>", "MX", link=bad)]
    with Page(rows) as p:
        p.open_keitaro("DE")
        p.wait("DE", "!b.querySelector('[data-keitaro-others]').hidden")
        assert p.js("DE", "b.querySelector('[data-keitaro-others] b')") is None
        assert p.js("DE", "b.querySelector('[data-keitaro-other-country]').hasAttribute('href')") is False
    with Page([]) as p:
        p.open_keitaro("DE")
        _settle(p)
        assert p.js("DE", "b.querySelector('[data-keitaro-others]').hidden") is True


def test_late_mx_refresh_does_not_change_de_block():
    with Page([_rec(B_ID, "Germany", "DE", status="running")]) as p:
        p.open_generate("DE")
        p.wait("DE", "b.querySelector('[data-lqa-result]').innerText.includes('Germany')")
        line = "[...b.querySelector('[data-lqa-result]').innerText.split('\\n')].filter(t => t.includes(' · '))"
        shown = p.js("DE", line)
        # a newer MX request (ready, then a late list answer) shows up; DE keeps its own request
        p.rows.insert(0, _rec(A_ID, "Mexico", "MX", link=A_LINK, created="2026-12-12T10:00:00+00:00"))
        p.block("DE").locator("[data-lqa-close]").click()
        p.open_generate("DE")
        _settle(p)
        assert p.js("DE", line) == shown and shown and all("Germany" in t for t in shown)
        assert "Mexico" not in p.js("DE", "b.querySelector('[data-lqa-result]').innerText") and p.js("DE", "b.querySelector('[data-lqa-msg]').textContent") == BUSY
        assert not p.errors, p.errors


def test_ready_event_of_another_country_is_not_offered():
    with Page([]) as p:
        p.open_keitaro("DE")
        p.page.evaluate("""rec => document.querySelector('#de .cb-landings')
            .dispatchEvent(new CustomEvent('acl:lqa-ready', {detail: {record: rec}}))""",
                        _rec(A_ID, "Mexico", "MX", link=A_LINK))
        _settle(p)
        assert p.js("DE", "b.querySelector('[data-keitaro-urls]').value") == ""
        assert p.js("DE", "b.querySelector('[data-keitaro-result]').innerText") == ""


def test_name_refusal_on_new_link_keeps_the_shown_link():
    with Page([_rec(B_ID, "Germany", "DE", link=B_LINK)]) as p:
        p.open_keitaro("DE")
        p.wait("DE", f"b.querySelector('[data-keitaro-result]').innerText.includes({json.dumps(B_LINK)})")
        p.wait("DE", "!b.querySelector('[data-keitaro-new]').hidden")
        p.wait("DE", "b.querySelectorAll('[data-keitaro-domains] option').length === 1")
        p.block("DE").locator("[data-keitaro-domain]").fill("t.example")
        p.page.on("dialog", lambda d: d.accept())
        p.block("DE").locator("[data-keitaro-new]").click()
        p.wait("DE", "b.querySelector('[data-keitaro-msg]').textContent.includes('existing link is kept')")
        assert p.link_posts and p.link_posts[0].get("force") is True and p.link_posts[0]["country"] == "Germany"
        assert B_LINK in p.js("DE", "b.querySelector('[data-keitaro-result]').innerText")
        assert not p.errors, p.errors
