"""Large synthetic working set through the real builder, with offline HTTP."""
import pytest
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_drawer_review_browser as drawer
from test_drawer_review_browser import browser, ui, add


@pytest.fixture(autouse=True)
def ten_accounts(monkeypatch):
    original = drawer._render
    monkeypatch.setattr(drawer, '_render', lambda _: original({f'Demo-{i}': [] for i in range(10)}))


def populate(page):
    for account in range(10):
        add(page, account=account, count=5)
    page.locator('.cbd-camp-row').first.click()


def test_input_handler_in_fifty_campaigns_stays_below_100ms(ui):
    page, _ = ui
    populate(page)
    samples = page.evaluate('''() => {
      const input=document.querySelector('.cb-in-drawer [name$="_asset"]');
      return Array.from({length:5}, (_,i)=> {
        const start=performance.now(); input.value='Offer edited '+i;
        input.dispatchEvent(new Event('input',{bubbles:true}));
        return performance.now()-start;
      }).sort((a,b)=>a-b);
    }''')
    assert samples[2] < 100, f'Input handler blocks at 10 accounts / 50 campaigns: {samples}'


def test_daily_campaigns_do_not_materialize_hidden_hour_grids(ui):
    page, _ = ui
    populate(page)
    assert page.locator('.cb-slot').count() == 50
    assert page.locator('.cb-sg-cell').count() == 0


def test_publish_receipt_follows_campaign_id_after_editor_is_recreated(ui):
    page, _ = ui
    add(page)
    result = page.evaluate('''() => {
      const slot=document.querySelector('.cb-slot'), form=slot.closest('form');
      const fd=cbCollectFormData(form), sentName=fd.get('camp_0_name');
      const record=cbKeep.readSlot(slot);
      slot.remove(); cbAddSlot(form);
      const replacement=form.querySelector('.cb-slot');
      cbKeep.writeSlot(replacement,record);
      cbMarkSent(fd);
      return {sentName, marked:replacement.querySelector('.cb-sent-as').value,
        retainsDOM:Array.isArray(fd._cbSlots)};
    }''')
    assert result['marked'] == result['sentName']
    assert not result['retainsDOM'], 'Publication snapshots must not retain editor elements'


def test_deleted_campaign_receipt_does_not_mark_its_replacement(ui):
    page, _ = ui
    add(page)
    result = page.evaluate('''() => {
      const slot=document.querySelector('.cb-slot'), form=slot.closest('form');
      const fd=cbCollectFormData(form);
      cbRemoveSlot(slot); cbAddSlot(form); cbMarkSent(fd);
      return {mark:form.querySelector('.cb-sent-as').value,
        reserved:!!form._cbSentNames[fd.get('camp_0_name')]};
    }''')
    assert result == {'mark': '', 'reserved': True}


def test_receipt_is_saved_for_record_without_a_mounted_editor(ui):
    page, _ = ui
    add(page)
    result = page.evaluate('''() => {
      const slot=document.querySelector('.cb-slot'), form=slot.closest('form');
      const fd=cbCollectFormData(form), ref=cbKeep.reference(slot);
      cbKeep.save(); slot.remove(); cbMarkSent(fd);
      const entry=cbKeep.all()[ref.key].campaigns.find(c=>c.id===ref.id);
      const saved=JSON.parse(localStorage.getItem('acl.builder.v2'+(window.ACL_BSFX||'')));
      return {expected:fd.get('camp_0_name'), actual:entry.fields.sent_as,
        persisted:saved.forms[ref.key].campaigns.find(c=>c.id===ref.id).fields.sent_as};
    }''')
    assert result['actual'] == result['persisted'] == result['expected']


def test_audit_badges_and_publish_gate_share_one_validation_pass(ui):
    page, _ = ui
    populate(page)
    calls = page.evaluate('''() => {
      const original=cbPreflight.lines; let calls=0;
      cbPreflight.lines=function() { calls++; return original.apply(this,arguments); };
      try { cbTree.refreshAudit(); return calls; }
      finally { cbPreflight.lines=original; }
    }''')
    assert calls == 50, 'Badge, gate and editor must not validate the same unchanged campaign repeatedly'


def test_two_dirty_accounts_are_saved_and_later_edit_preserves_the_other(ui):
    page, _ = ui
    add(page, account=0)
    add(page, account=1)
    page.evaluate('''() => {
      const fs=document.querySelectorAll('form.open-account-form');
      [0,1].forEach(i=> { const x=fs[i].querySelector('[name$="_asset"]');
        x.value='Saved account '+i; x.dispatchEvent(new Event('input',{bubbles:true})); });
    }''')
    page.wait_for_function('''() => {
      const entries=Object.values(cbKeep.all());
      return ['Saved account 0','Saved account 1'].every(name=>entries.some(e=>e.campaigns.some(c=>c.fields.asset===name)));
    }''')
    page.evaluate('''() => {const x=document.querySelector('form.open-account-form [name$="_asset"]');
      x.value='Changed again'; x.dispatchEvent(new Event('input',{bubbles:true}));}''')
    page.wait_for_function("Object.values(cbKeep.all()).some(e=>e.campaigns.some(c=>c.fields.asset==='Changed again'))")
    assert page.evaluate("Object.values(cbKeep.all()).some(e=>e.campaigns.some(c=>c.fields.asset==='Saved account 1'))")


def test_schedule_survives_unmounting_daily_and_remounting_lifetime(ui):
    page, _ = ui
    add(page)
    result = page.evaluate('''() => {
      window.ACL_FB_BACKEND='api';
      const slot=document.querySelector('.cb-slot');
      const type=slot.querySelector('[name$="_budget_type"]');
      const schedule=slot.querySelector('[name$="_schedule"]');
      const on=slot.querySelector('.cb-sched-on');
      type.value='lifetime'; on.checked=true;
      schedule.value=JSON.stringify([{days:[1,2],start_minute:540,end_minute:1020}]);
      cbLifetime.sync(slot);
      const before=Array.from(slot.querySelectorAll('.cb-sg-cell.is-on')).map(x=>x.dataset.d+':'+x.dataset.h);
      type.value='daily'; cbLifetime.sync(slot);
      const dailyCells=slot.querySelectorAll('.cb-sg-cell').length;
      const dailyPayload=Array.from(new FormData(slot.closest('form')).keys());
      type.value='lifetime'; cbLifetime.sync(slot);
      const after=Array.from(slot.querySelectorAll('.cb-sg-cell.is-on')).map(x=>x.dataset.d+':'+x.dataset.h);
      return {before,after,dailyCells,dailyPayload};
    }''')
    assert len(result['before']) == 16
    assert result['after'] == result['before']
    assert result['dailyCells'] == 0
    assert not any(k.endswith('_schedule') for k in result['dailyPayload'])
