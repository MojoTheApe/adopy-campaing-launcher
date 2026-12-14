"""Real draft persistence and two offline browser clients sharing an archive."""
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest
from playwright.sync_api import expect

from test_acl2669_drafts_never_shrink_browser import Profile, browser, _render, _until
from test_drawer_review_browser import add
from src.web import builder_drafts as drafts, builder_lifecycle as life


class ArchiveProfile(Profile):
    fail_archive = False

    def _route(self, route):
        if urlparse(route.request.url).path == '/api/builder-lifecycle':
            if self.fail_archive:
                route.fulfill(status=503, json={'ok': False, 'error': 'Offline archive'})
                return
            body = json.loads(route.request.post_data)
            try:
                doc = life.change(body['buyer'], body['campaigns'], body['state'], is_busy=lambda: False)
                route.fulfill(json={'ok': True, 'doc': doc})
            except life.Conflict as exc:
                route.fulfill(status=409, json={'ok': False, 'error': str(exc)})
        else:
            super()._route(route)

    def open(self):
        page = super().open()
        page.evaluate("window.ACL_BUILDER_BUYER={name:'Alice'}; cbDrawer.open()")
        return page


@pytest.fixture
def profiles(browser, tmp_path, monkeypatch):
    monkeypatch.setenv('ACL_CONFIG_DIR', str(tmp_path))
    monkeypatch.setattr('src.web.buyer.default_cm', lambda: 'Alice')
    monkeypatch.setattr('src.web.buyer.get_selected_cm', lambda: 'Alice')
    made = []

    def make():
        p = ArchiveProfile(browser, 'http://acl.test', _render({'Demo': [], 'Other': []}))
        made.append(p)
        return p

    yield make
    for p in made:
        assert not p.errors, p.errors
        p.close()


def archive_first(page):
    page.locator('.cbd-tick-box').first.check()
    page.locator('[data-act="archive-selected"]').click()


def test_archive_reload_restore_retains_identity_and_content(profiles):
    profile = profiles()
    page = profile.open()
    add(page, count=2)
    before = page.evaluate("Array.from(document.querySelectorAll('.cb-slot')).map(s=>cbKeep.readSlot(s))")
    archive_first(page)
    expect(page.locator('.cb-slot')).to_have_count(1)
    page.reload()
    page.evaluate("window.ACL_BUILDER_BUYER={name:'Alice'}; cbDrawer.open()")
    expect(page.locator('.cb-slot')).to_have_count(1)
    page.locator('.cbd-archive summary').click()
    page.locator('[data-act="archive-restore"]').click()
    expect(page.locator('.cb-slot')).to_have_count(2)
    records = page.evaluate("Array.from(document.querySelectorAll('.cb-slot')).map(s=>cbKeep.readSlot(s))")
    assert {c['id']: c['fields']['asset'] for c in records} == {c['id']: c['fields']['asset'] for c in before}


def test_stale_tab_edit_does_not_restore_archived_campaign(profiles):
    first = profiles()
    page = first.open()
    add(page, count=2)
    page.evaluate("cbKeep.save(); cbSrv.commit('keep')")
    second = profiles()
    stale = second.open()
    expect(stale.locator('.cb-slot')).to_have_count(2)
    archive_first(page)
    expect(page.locator('.cb-slot')).to_have_count(1)
    stale.evaluate('''() => {
      const input=document.querySelector('.cb-slot [name$="_asset"]');
      input.value='Edit from old tab'; input.dispatchEvent(new Event('input',{bubbles:true})); cbKeep.save();
    }''')
    _until(lambda: 'Edit from old tab' in json.dumps(drafts.load()), stale)
    expect(stale.locator('.cb-slot')).to_have_count(1)
    assert list(drafts.load()['keep']['data']['lifecycle'].values())[0]['state'] == 'archived'


def test_failed_archive_keeps_working_campaign_and_reports_error(profiles):
    profile = profiles()
    page = profile.open()
    add(page)
    profile.fail_archive = True
    archive_first(page)
    expect(page.locator('.cbd-archive-message')).to_have_text('Offline archive')
    expect(page.locator('.cb-slot')).to_have_count(1)
    assert not drafts.load()['keep']['data'].get('lifecycle')


def test_archive_does_not_discard_an_unfinished_instant_form(profiles):
    page = profiles().open()
    add(page)
    page.evaluate('''() => {
      const s=document.querySelector('.cb-slot'); cbTree.open(cbKeep.slotId(s));
      cbFormCreateOpen(s.querySelector('[onclick="cbFormCreateOpen(this)"]'));
      s.querySelector('.cb-fc-name').value='Unsaved form';
    }''')
    archive_first(page)
    expect(page.locator('.cbd-archive-message')).to_contain_text('Finish or cancel')
    expect(page.locator('.cb-slot')).to_have_count(1)
    expect(page.locator('.cb-fc-name')).to_have_value('Unsaved form')


def test_remote_archive_retains_local_unfinished_form_and_file_until_restore(profiles):
    first = profiles().open()
    add(first)
    first.evaluate("cbKeep.save(); cbSrv.commit('keep')")
    second = profiles().open()
    expect(second.locator('.cb-slot')).to_have_count(1)
    second.evaluate('''() => {
      const s=document.querySelector('.cb-slot'); cbTree.open(cbKeep.slotId(s));
      cbFormCreateOpen(s.querySelector('[onclick="cbFormCreateOpen(this)"]'));
      const p=s.querySelector('.cb-form-create'); p.querySelector('.cb-fc-name').value='Local unfinished';
      const file=p.querySelector('input[type=file]'), dt=new DataTransfer();
      dt.items.add(new File(['image data'],'local.png',{type:'image/png'}));
      file.files=dt.files; file.dispatchEvent(new Event('change',{bubbles:true}));
    }''')
    archive_first(first)
    expect(first.locator('.cb-slot')).to_have_count(0)
    second.evaluate("cbKeep.save(); cbSrv.commit('keep')")
    expect(second.locator('.cb-slot')).to_have_count(0)
    second.locator('.cbd-archive summary').click()
    second.locator('[data-act="archive-restore"]').click()
    expect(second.locator('.cb-slot')).to_have_count(1)
    second.evaluate("cbTree.open(cbKeep.slotId(document.querySelector('.cb-slot')))")
    expect(second.locator('.cb-fc-name')).to_have_value('Local unfinished')
    assert second.evaluate("document.querySelector('.cb-form-create input[type=file]').files[0].name") == 'local.png'


def test_archive_reconciles_when_content_timestamp_does_not_advance(profiles):
    first = profiles()
    page = first.open()
    add(page, count=2)
    page.evaluate("cbKeep.save(); cbSrv.commit('keep')")
    doc = drafts.load()['keep']
    drafts.save('keep', 9999999999999, doc['data'])
    second = profiles()
    stale = second.open()
    expect(stale.locator('.cb-slot')).to_have_count(2)
    # Another client changes lifecycle without changing the draft content clock.
    # Archive's UI deliberately commits content first, which may advance it.
    before = drafts.load()['keep']
    key, record = next(life.records(before['data']))
    life.change('Alice', [{'key': key, 'id': record['id'], 'revision': 0}],
                'archived', is_busy=lambda: False)
    assert drafts.load()['keep']['saved_at'] == before['saved_at']
    stale.reload()
    expect(stale.locator('.cb-slot')).to_have_count(1)
