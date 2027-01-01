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
            self.before_lifecycle = drafts.load().get('keep')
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
    page.evaluate("document.querySelectorAll('.cb-ad-row').forEach(r => cbSetAdType(r, 'Video'))")   # ACL-3527: тип файла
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
    assert [c['fields']['ad_0_creative_type'] for c in records] == ['Video', 'Video']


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

LATE_SAVE = """newAsset => {
  const original = window.fetch.bind(window);
  let injected = false;
  window.fetch = async (url, options) => {
    if (!injected && String(url).includes('/api/builder-state') && options &&
        options.method === 'POST' && JSON.parse(options.body).name === 'keep') {
      injected = true;
      const response = await original(url, options);
      const field = document.querySelector('.cb-slot [name$="_asset"]');
      field.value = newAsset;
      cbKeep.save();
      return response;
    }
    return original(url, options);
  };
}"""


def test_explicit_commit_confirms_new_generation_before_resolving(profiles):
    profile = profiles()
    page = profile.open()
    add(page)
    page.evaluate("cbKeep.save(); cbSrv.commit('keep')")
    page.evaluate(LATE_SAVE, 'Synthetic newer local generation')
    page.evaluate("""async () => {
      const field = document.querySelector('.cb-slot [name$="_asset"]');
      field.value = 'Synthetic earlier generation';
      cbKeep.save();
      await cbSrv.commit('keep');
    }""")
    assert 'Synthetic newer local generation' in json.dumps(drafts.load()['keep']['data'])


def test_archive_and_restore_wait_for_latest_generation(profiles):
    profile = profiles()
    page = profile.open()
    add(page, count=2)
    page.evaluate("cbKeep.save(); cbSrv.commit('keep')")
    page.evaluate(LATE_SAVE, 'Synthetic newer local generation')
    archive_first(page)
    expect(page.locator('.cb-slot')).to_have_count(1)
    # The archive snapshot must retain the edit made while the save was awaiting
    # its response. Restoring it proves the lifecycle request did not outrun it.
    assert 'Synthetic newer local generation' in json.dumps(drafts.load()['keep']['data'])
    page.evaluate(LATE_SAVE, 'Synthetic newer restore generation')
    page.locator('.cbd-archive summary').click()
    page.locator('[data-act="archive-restore"]').click()
    expect(page.locator('.cb-slot')).to_have_count(2)
    records = page.evaluate("Array.from(document.querySelectorAll('.cb-slot')).map(s=>cbKeep.readSlot(s))")
    assert {record['fields']['asset'] for record in records} == {
        'Synthetic newer local generation', 'Synthetic newer restore generation'}


def test_failed_confirmation_does_not_retry_or_archive(profiles):
    profile = profiles()
    page = profile.open()
    add(page)
    page.evaluate("cbKeep.save(); cbSrv.commit('keep')")
    page.evaluate("""() => {
      const original = window.fetch.bind(window);
      window.failedConfirmationCalls = 0;
      window.fetch = async (url, options) => {
        if (String(url).includes('/api/builder-state') && options &&
            options.method === 'POST' && JSON.parse(options.body).name === 'keep') {
          window.failedConfirmationCalls++;
          return new Response(JSON.stringify({ok:false}), {status:503});
        }
        return original(url, options);
      };
      const field = document.querySelector('.cb-slot [name$="_asset"]');
      field.value = 'Local unsaved content';
      cbKeep.save();
    }""")
    archive_first(page)
    expect(page.locator('.cbd-archive-message')).to_have_text(
        'The draft could not be confirmed. Save it before changing the archive.')
    expect(page.locator('.cb-slot')).to_have_count(1)
    assert page.evaluate("failedConfirmationCalls") == 1
    assert page.evaluate("cbKeep.readSlot(document.querySelector('.cb-slot')).fields.asset") == 'Local unsaved content'
    assert not drafts.load()['keep']['data'].get('lifecycle')


def test_commit_waits_for_latest_background_post_after_debounce(profiles):
    profile = profiles()
    page = profile.open()
    add(page)
    page.evaluate("cbKeep.save(); cbSrv.commit('keep')")
    count = page.evaluate("""async () => {
      const original = window.fetch.bind(window);
      const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
      let requested = 0, completed = 0;
      window.fetch = async (url, options) => {
        if (!String(url).includes('/api/builder-state') || !options ||
            options.method !== 'POST' || JSON.parse(options.body).name !== 'keep') {
          return original(url, options);
        }
        const request = ++requested;
        const response = await original(url, options);
        if (request === 1) {
          const field = document.querySelector('.cb-slot [name$="_asset"]');
          field.value = 'Synthetic newer background draft';
          cbKeep.save();
          await wait(900); // let the ordinary autosave deadline expire while the first request is pending
        } else {
          await wait(100);
        }
        completed++;
        return response;
      };
      document.querySelector('.cb-slot [name$="_asset"]').value = 'Synthetic older draft';
      cbKeep.save();
      await Promise.all([cbSrv.commit('keep'), cbSrv.commit('keep')]);
      return {requested, completed};
    }""")
    assert count['requested'] == count['completed'] == 2
    assert 'Synthetic newer background draft' in json.dumps(drafts.load()['keep']['data'])


def test_continuous_new_edits_stop_bounded_commit_without_discarding_draft(profiles):
    page = profiles().open()
    add(page)
    page.evaluate("cbKeep.save(); cbSrv.commit('keep')")
    result = page.evaluate("""async () => {
      const original = window.fetch.bind(window);
      let requests = 0;
      window.fetch = async (url, options) => {
        if (!String(url).includes('/api/builder-state') || !options ||
            options.method !== 'POST' || JSON.parse(options.body).name !== 'keep') {
          return original(url, options);
        }
        const response = await original(url, options);
        document.querySelector('.cb-slot [name$="_asset"]').value = 'Continued local edit ' + (++requests);
        cbKeep.save();
        return response;
      };
      let message;
      try { await cbSrv.commit('keep'); } catch (error) { message = error.message; }
      window.fetch = original;
      return {message, requests, latest: cbKeep.readSlot(document.querySelector('.cb-slot')).fields.asset};
    }""")
    assert result == {
        'message': 'The draft could not be confirmed. Save it before changing the archive.',
        'requests': 6, 'latest': 'Continued local edit 6'}
    expect(page.locator('.cb-slot')).to_have_count(1)
    page.evaluate("cbSrv.commit('keep')")
    assert 'Continued local edit 6' in json.dumps(drafts.load()['keep']['data'])


def test_repeated_rejected_snapshot_cannot_confirm_unsaved_local_campaign(profiles):
    page = profiles().open()
    add(page)
    page.evaluate("cbKeep.save(); cbSrv.commit('keep')")
    prior = drafts.load()['keep']
    add(page)
    page.evaluate("""prior => {
      const original = window.fetch.bind(window);
      window.fetch = async (url, options) => {
        if (String(url).includes('/api/builder-state') && options &&
            options.method === 'POST' && JSON.parse(options.body).name === 'keep') {
          return new Response(JSON.stringify({ok:true, accepted:false, doc:prior}), {status:200});
        }
        return original(url, options);
      };
      cbKeep.save();
    }""", prior)
    archive_first(page)
    expect(page.locator('.cbd-archive-message')).to_have_text(
        'The draft could not be confirmed. Save it before changing the archive.')
    expect(page.locator('.cb-slot')).to_have_count(2)
    assert not drafts.load()['keep']['data'].get('lifecycle')


def test_confirmation_deadline_invalidates_hung_request_for_safe_retry(profiles):
    page = profiles().open()
    add(page)
    page.evaluate("cbKeep.save(); cbSrv.commit('keep')")
    result = page.evaluate("""async () => {
      const original = window.fetch.bind(window);
      const originalTimeout = window.setTimeout;
      window.setTimeout = (callback, delay, ...args) =>
        originalTimeout(callback, delay === 15000 ? 50 : delay, ...args);
      let aborted = false;
      window.fetch = (url, options) => {
        if (String(url).includes('/api/builder-state') && options &&
            options.method === 'POST' && JSON.parse(options.body).name === 'keep') {
          options.signal.addEventListener('abort', () => { aborted = true; });
          return new Promise(() => {});
        }
        return original(url, options);
      };
      document.querySelector('.cb-slot [name$="_asset"]').value = 'Synthetic retained on timeout';
      cbKeep.save();
      let message;
      try { await cbSrv.commit('keep'); } catch (error) { message = error.message; }
      window.fetch = original;
      window.setTimeout = originalTimeout;
      await cbSrv.commit('keep');
      return {message, aborted};
    }""")
    assert result == {
        'message': 'The draft could not be confirmed. Save it before changing the archive.', 'aborted': True}
    assert 'Synthetic retained on timeout' in json.dumps(drafts.load()['keep']['data'])


def test_debounced_input_is_durable_at_lifecycle_dispatch(profiles):
    profile = profiles()
    page = profile.open()
    add(page, count=2)
    page.evaluate("cbKeep.save(); cbSrv.commit('keep')")
    page.evaluate("""() => {
      const original = window.fetch.bind(window);
      let injected = false;
      window.fetch = async (url, options) => {
        if (!injected && String(url).includes('/api/builder-state') && options &&
            options.method === 'POST' && JSON.parse(options.body).name === 'keep') {
          injected = true;
          const response = await original(url, options);
          const field = document.querySelector('.cb-slot [name$="_asset"]');
          field.value = 'Synthetic pending input';
          field.dispatchEvent(new Event('input', {bubbles:true}));
          return response;
        }
        return original(url, options);
      };
    }""")
    archive_first(page)
    expect(page.locator('.cb-slot')).to_have_count(1)
    assert 'Synthetic pending input' in json.dumps(profile.before_lifecycle['data'])


MESSAGE = '.cbd-archive-message'


def redraw_bottom_block(page):
    """ACL-3613: the delayed tree redraw, with a bottom block that differs from the painted one."""
    page.evaluate("window.oldMessageNode = document.querySelector('.cbd-archive-message')")
    last = page.locator('.cbd-tick-box').last
    last.set_checked(not last.is_checked())    # the publish label is part of the block's markup
    page.evaluate("cbTree.paint()")
    assert page.evaluate("oldMessageNode.isConnected") is False


def test_archive_refusal_survives_redraw_and_is_replaced_by_the_next_attempt(profiles):
    profile = profiles()
    page = profile.open()
    add(page, count=3)
    profile.fail_archive = True
    archive_first(page)
    expect(page.locator(MESSAGE)).to_have_text('Offline archive')
    redraw_bottom_block(page)
    expect(page.locator(MESSAGE)).to_have_text('Offline archive')

    profile.fail_archive = False
    page.locator('[data-act="archive-selected"]').click()
    expect(page.locator(MESSAGE)).to_have_text('Archived. You can restore it here.')
    page.evaluate("cbTree.paint()")
    expect(page.locator(MESSAGE)).to_have_text('Archived. You can restore it here.')


HELD_REFUSAL = """() => {
  const original = window.fetch.bind(window);
  window.fetch = (url, options) => String(url).includes('/api/builder-lifecycle')
    ? new Promise(resolve => { window.answerArchive = () => resolve(new Response(
        JSON.stringify({ok:false, error:'Held refusal'}), {status:409})); })
    : original(url, options);
}"""


def held_archive(profiles, count=3):
    page = profiles().open()
    add(page, count=count)
    page.evaluate(HELD_REFUSAL)
    archive_first(page)
    page.wait_for_function("!!window.answerArchive")
    return page


def test_archive_progress_survives_redraw(profiles):
    page = held_archive(profiles)
    redraw_bottom_block(page)
    expect(page.locator(MESSAGE)).to_have_text('Saving…')
    page.evaluate("answerArchive()")
    expect(page.locator(MESSAGE)).to_have_text('Held refusal')
    # The button of the rebuilt block is usable again, so a new attempt can start.
    expect(page.locator('[data-act="archive-selected"]')).to_be_enabled()


def test_archive_refusal_is_shown_when_one_campaign_of_the_attempt_was_removed(profiles):
    page = profiles().open()
    add(page, count=3)
    page.locator('.cbd-tick-box').nth(1).check()
    page.evaluate(HELD_REFUSAL)
    archive_first(page)
    page.wait_for_function("!!window.answerArchive")
    page.evaluate("cbRemoveSlot(document.querySelector('.cb-slot')); cbTree.paint()")
    page.evaluate("answerArchive()")
    expect(page.locator(MESSAGE)).to_have_text('Held refusal')


def change_elsewhere(page, campaign, state):
    """A second client moves the first campaign; this tab learns it from its next save."""
    data = drafts.load()['keep']['data']
    key, record = next((k, r) for k, r in life.records(data) if r['id'] == campaign)
    revision = (data.get('lifecycle') or {}).get(key + '#' + record['id'], {}).get('revision', 0)
    life.change('Alice', [{'key': key, 'id': campaign, 'revision': revision}], state, is_busy=lambda: False)
    page.evaluate("cbKeep.save(); cbSrv.commit('keep')")


def test_archived_message_is_dropped_when_restored_elsewhere(profiles):
    page = profiles().open()
    add(page, count=2)
    ticked = page.evaluate("cbKeep.slotId(document.querySelector('.cb-slot'))")
    archive_first(page)
    expect(page.locator(MESSAGE)).to_have_text('Archived. You can restore it here.')
    change_elsewhere(page, ticked, 'active')
    expect(page.locator('.cb-slot')).to_have_count(2)
    expect(page.locator(MESSAGE)).to_have_text('')


def test_restored_message_is_dropped_when_archived_elsewhere(profiles):
    page = profiles().open()
    add(page, count=2)
    ticked = page.evaluate("cbKeep.slotId(document.querySelector('.cb-slot'))")
    archive_first(page)
    expect(page.locator('.cb-slot')).to_have_count(1)
    page.locator('.cbd-archive summary').click()
    page.locator('[data-act="archive-restore"]').click()
    expect(page.locator(MESSAGE)).to_have_text('Restored to the working set.')
    change_elsewhere(page, ticked, 'archived')
    expect(page.locator('.cb-slot')).to_have_count(1)
    expect(page.locator(MESSAGE)).to_have_text('')


def test_refusal_is_dropped_when_archived_elsewhere(profiles):
    profile = profiles()
    page = profile.open()
    add(page, count=2)
    ticked = page.evaluate("cbKeep.slotId(document.querySelector('.cb-slot'))")
    page.evaluate("cbKeep.save(); cbSrv.commit('keep')")
    profile.fail_archive = True
    archive_first(page)
    expect(page.locator(MESSAGE)).to_have_text('Offline archive')
    change_elsewhere(page, ticked, 'archived')
    expect(page.locator('.cb-slot')).to_have_count(1)
    expect(page.locator(MESSAGE)).to_have_text('')


@pytest.mark.parametrize('change', [
    "window.ACL_BUILDER_BUYER = {name:'Bob'}",
    "cbRemoveSlot(document.querySelector('.cb-slot'))",
], ids=['another-buyer', 'another-draft'])
def test_archive_refusal_is_not_carried_to_another_buyer_or_draft(profiles, change):
    profile = profiles()
    page = profile.open()
    add(page, count=2)
    profile.fail_archive = True
    archive_first(page)
    expect(page.locator(MESSAGE)).to_have_text('Offline archive')
    page.evaluate(change)
    page.evaluate("cbTree.paint()")
    expect(page.locator(MESSAGE)).to_have_text('')
