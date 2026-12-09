"""ACL-3152: «+ Account» in the builder drawer keeps the chosen country after the reload.

Connecting an account reloads the page. ACL-2509 parks the drawer's country in
sessionStorage and the drawer foot comes back on it — but the router then
restores the view from the URL hash (`#country-<a>-manage`) and fires
`acl:viewchange`; the foot listener took that load-time restore for a user
navigation and moved the foot back to the page's country.

The whole page runs in offline Chromium (`_render_html`, every request answered
by the test). The "connect" is the click on «+ Account …» (it parks the pick),
then the document is swapped for one with the new account, then a reload.
"""
from __future__ import annotations

import os
import socket
import sys
from pathlib import Path
from urllib.parse import urlparse

import pytest
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.web import app as web  # noqa: E402

A, B = 'Chile', 'Peru'          # page country, drawer country
A_ID, B_ID = web._anchor_slug(A), web._anchor_slug(B)
STATIC = ROOT / 'src' / 'web'


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    real = socket.getaddrinfo

    def dns(host, *a, **kw):
        if host in (None, 'localhost', '127.0.0.1', '::1'):
            return real(host, *a, **kw)
        raise AssertionError(f'ACL-3152 tests must not resolve {host}')

    monkeypatch.setattr(socket, 'getaddrinfo', dns)


@pytest.fixture(autouse=True)
def _local_dir(tmp_path, monkeypatch):
    monkeypatch.setenv('ACL_CONFIG_DIR', str(tmp_path))


@pytest.fixture(scope='module')
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=os.environ.get('ACL_BROWSER_EXECUTABLE') or None)
        yield b
        b.close()


def render(a_accounts=('Demo',), b_accounts=('Other',), *, lazy=False):
    from test_web_drill import _MOCK_REPORT
    from test_acl2672_lazy_builder import _render
    base = _MOCK_REPORT['countries'][0]
    countries = [{**base, 'country': c, 'open_recs': {acc: [] for acc in accs}, 'close_recs': {}}
                 for c, accs in ((A, a_accounts), (B, b_accounts))]
    return _render({**_MOCK_REPORT, 'countries': countries}, lazy=lazy)


class Page:
    """One tab; `self.html` is what the next document load gets."""

    def __init__(self, browser, html, *, rep=None):
        self.html = html
        self.rep = rep
        self.hold_panel = False
        self.held: list = []
        self.panel_hits: list[str] = []
        self.errors: list[str] = []
        self.dialogs: list[str] = []
        self.ctx = browser.new_context()
        self.page = self.ctx.new_page()
        self.page.on('pageerror', lambda e: self.errors.append(str(e)))
        self.page.on('dialog', lambda d: (self.dialogs.append(d.message), d.accept()))
        self.page.route('**/*', self._route)

    def _route(self, r):
        url = urlparse(r.request.url)
        path = url.path
        if r.request.resource_type == 'document':
            r.fulfill(content_type='text/html', body=self.html)
        elif path.startswith('/static/'):
            fp = STATIC / path.lstrip('/')
            if fp.is_file():
                r.fulfill(path=str(fp))
            else:
                r.fulfill(status=404, body='')
        elif path == '/builder-panel' and self.rep is not None:
            cid = dict(p.split('=', 1) for p in url.query.split('&') if '=' in p).get('country', '')
            self.panel_hits.append(cid)
            country = next(c for c in self.rep['countries'] if web._anchor_slug(c['country']) == cid)
            body = web._render_builder_panel(country, report=self.rep, compare=None,
                                             account_preflight={}, draft_status={})
            if self.hold_panel:
                self.held.append((r, body))     # answered later by the test
                return
            r.fulfill(content_type='text/html', body=body)
        else:
            r.fulfill(json={'ok': True, 'files': [], 'texts': [], 'rows': [], 'profiles': [],
                            'waiting': False, 'docs': {}, 'accounts': []})

    def goto(self, hash_=''):
        self.page.goto('http://acl.test/' + hash_)
        self.open_drawer()

    def open_drawer(self):
        self.page.evaluate('cbDrawer.open()')
        self.page.wait_for_selector('#cbd-foot .cbd-pick-country')

    def foot(self):
        return self.page.evaluate('''() => {
          const f = document.querySelector('#cbd-foot');
          const c = f.querySelector('.cbd-pick-country'), a = f.querySelector('.cbd-pick-account');
          return {country: c && c.value, account: a && a.value,
                  accounts: a ? Array.from(a.options).map(o => o.value) : [],
                  msg: (f.querySelector('.cbd-new-msg') || {}).textContent || ''};
        }''')

    def page_country(self):
        return self.page.evaluate("(document.querySelector('.view-panel.active') || {dataset: {}}).dataset.country || ''")

    def pick(self, country):
        self.page.locator('#cbd-foot .cbd-pick-country').select_option(country)

    def connect_picked(self, next_html):
        """«+ Account in selected country», the account is connected, the page reloads."""
        self.page.locator('#cbd-foot [data-act="connect-picked"]').click()
        assert self.page.evaluate("sessionStorage.getItem('cbd-pick-after-connect')"), 'pick not parked'
        self.html = next_html
        self.page.reload()
        self.open_drawer()

    def close(self):
        self.ctx.close()


@pytest.fixture
def make(browser):
    made: list[Page] = []

    def factory(html, **kw):
        p = Page(browser, html, **kw)
        made.append(p)
        return p

    yield factory
    for p in made:
        p.close()
    for p in made:
        assert not p.errors, p.errors
        assert not p.dialogs, p.dialogs


def test_two_adds_in_country_b_while_page_shows_a(make):
    p = make(render())
    p.goto(f'#country-{A_ID}-manage')
    assert p.page_country() == A_ID
    assert p.foot()['country'] == A_ID, 'the foot follows the page before any add'
    p.pick(B_ID)
    p.connect_picked(render(b_accounts=('Other', 'NEW1')))
    f = p.foot()
    assert (f['country'], f['account']) == (B_ID, 'NEW1'), f
    assert f['msg'] == '', 'the account landed where it was asked: nothing to say'
    assert p.page_country() == A_ID, 'the main view stays on the page the buyer reads'
    p.connect_picked(render(b_accounts=('Other', 'NEW1', 'NEW2')))
    f = p.foot()
    assert (f['country'], f['account']) == (B_ID, 'NEW2'), f
    assert {'NEW1', 'NEW2'} <= set(f['accounts']), f
    assert f['msg'] == '', f
    assert p.page_country() == A_ID


def test_tree_plus_account_for_b_while_page_shows_a(make):
    p = make(render())
    p.goto(f'#country-{A_ID}-manage')
    # The tree lists a country only with a campaign in it: add one in B first.
    p.pick(B_ID)
    p.page.locator('#cbd-foot .cbd-pick-account').select_option('Other')
    p.page.locator('#cbd-foot [data-act="add-picked"]').click()
    add = p.page.locator(f'.cbd-country-add[data-country="{B_ID}"]')
    add.wait_for()
    p.pick(A_ID)                      # the foot is elsewhere; the tree row decides
    add.click()
    assert p.page.evaluate("sessionStorage.getItem('cbd-pick-after-connect')"), 'pick not parked'
    p.html = render(b_accounts=('Other', 'NEW1'))
    p.page.reload()
    p.open_drawer()
    f = p.foot()
    assert (f['country'], f['account']) == (B_ID, 'NEW1'), f


def test_navigation_after_reload_moves_foot(make):
    p = make(render())
    p.goto(f'#country-{A_ID}-manage')
    p.pick(B_ID)
    p.connect_picked(render(b_accounts=('Other', 'NEW1')))
    assert p.foot()['country'] == B_ID
    assert p.page_country() == A_ID
    # 1. Sidebar to B's Manage view (showView via click, replaceState, no hashchange).
    p.page.evaluate(f"document.querySelector('.sidebar-link[data-view=\"country-{B_ID}-manage\"]').click()")
    assert p.page_country() == B_ID
    assert p.foot()['country'] == B_ID
    # 2. Sidebar back to A: a user navigation still moves the foot.
    p.page.evaluate(f"document.querySelector('.sidebar-link[data-view=\"country-{A_ID}-manage\"]').click()")
    assert p.page_country() == A_ID
    assert p.foot()['country'] == A_ID, 'a sidebar click after the pick reload must move the foot'
    # 3. A real hashchange to B moves it too.
    p.page.evaluate(f"location.hash = '#country-{B_ID}-combos'")
    p.page.wait_for_function(f"(document.querySelector('.view-panel.active') || {{dataset: {{}}}}).dataset.country === '{B_ID}'")
    assert p.foot()['country'] == B_ID, 'a hashchange after the pick reload must move the foot'


@pytest.mark.parametrize('page_id,other_id', [(A_ID, B_ID), (B_ID, A_ID)])
def test_plain_reload_on_a_page_opens_foot_on_a(make, page_id, other_id):
    # B is second in the list: with nothing parked the foot first paints on the
    # first country, so only the load-time restore brings it to B's page.
    p = make(render())
    p.goto(f'#country-{page_id}-manage')
    p.pick(other_id)
    p.page.reload()                   # no «+ Account»: nothing parked
    p.open_drawer()
    assert p.foot()['country'] == page_id


def test_account_landed_in_other_country_is_named(make):
    p = make(render())
    p.goto(f'#country-{A_ID}-manage')
    p.pick(B_ID)
    p.page.locator('#cbd-foot [data-act="connect-picked"]').click()
    p.html = render(a_accounts=('Demo', 'NEW1'))
    p.page.reload()
    p.open_drawer()
    f = p.foot()
    assert f['country'] == B_ID, f
    said = f'«NEW1» was added to {A}, not {B}.'
    assert f['msg'] == said, f
    # A campaign appears on the page (publication block): the foot is rebuilt, the note stays.
    p.page.evaluate('''() => { const f = document.querySelector('form.open-account-form');
      cbAddSlot(f); f.dispatchEvent(new Event('input', {bubbles: true})); cbTree.paint(); }''')
    p.page.wait_for_selector('#cbd-foot .cbd-publish-all')
    for _ in range(3):
        p.page.evaluate('cbTree.paint()')
    assert p.foot()['msg'] == said
    assert p.foot()['country'] == B_ID
    # The buyer's next step in the foot ends it.
    p.page.locator('#cbd-foot .cbd-new-country').click()    # a real (trusted) click in the foot
    p.pick(A_ID)
    p.page.evaluate('document.activeElement.blur(); cbTree.paint()')   # the foot repaints once left
    p.page.wait_for_function("document.querySelector('#cbd-foot .cbd-new-msg').textContent === ''", timeout=5000)
    assert p.foot()['country'] == A_ID


def test_only_the_drawer_foot_reads_the_restore_flag():
    # R5: every other acl:viewchange listener sees the same view/country as before.
    tpl = (ROOT / 'src' / 'web' / 'templates' / 'report.html').read_text(encoding='utf-8')
    assert tpl.count('detail.restore') == 1
    assert tpl.count('restore: restore === true') == 1
    assert tpl.count(', false, true)') == 2, 'only the two load-time calls mark a restore'


def test_late_builder_panel_and_poll_keep_b(make):
    from test_web_drill import _MOCK_REPORT
    base = _MOCK_REPORT['countries'][0]

    def rep(b_accounts):
        return {**_MOCK_REPORT, 'countries': [
            {**base, 'country': A, 'open_recs': {'Demo': []}, 'close_recs': {}},
            {**base, 'country': B, 'open_recs': {a: [] for a in b_accounts}, 'close_recs': {}}]}

    first = rep(('Other',))
    p = make(render(lazy=True), rep=first)
    p.goto(f'#country-{A_ID}-manage')
    p.pick(B_ID)
    after = rep(('Other', 'NEW1'))
    p.rep = after
    p.connect_picked(render(b_accounts=('Other', 'NEW1'), lazy=True))
    assert p.foot()['country'] == B_ID
    # A's builder is opened without a view change (the <details> toggle), its
    # /builder-panel answer arrives late, then the poll repaints.
    p.hold_panel = True
    p.page.evaluate(f"document.getElementById('manage-builder-{A_ID}').open = true")
    p.page.wait_for_function("aclBuilderLazy.building()", timeout=5000)
    p.page.wait_for_timeout(1500)
    for r, body in p.held:
        r.fulfill(content_type='text/html', body=body)
    p.page.wait_for_function(f"!aclBuilderLazy.isLazy('{A_ID}')", timeout=10000)
    for _ in range(5):
        p.page.evaluate('cbTree.paint()')
    f = p.foot()
    assert (f['country'], f['account']) == (B_ID, 'NEW1'), f
    assert A_ID in p.panel_hits
