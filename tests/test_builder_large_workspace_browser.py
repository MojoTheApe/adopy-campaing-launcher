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


def test_only_one_complete_editor_and_projection_preserves_contract(ui):
    page, _ = ui
    populate(page)
    page.wait_for_function("document.querySelectorAll('.cb-slot:not([data-cb-compact])').length <= 1")
    result = page.evaluate('''() => {
      const slot=document.querySelector('.cb-slot[data-cb-compact]'), form=slot.closest('form');
      const before={draft:cbKeep.readSlot(slot), payload:Array.from(new FormData(form)), audit:cbAuditInput(slot)};
      cbEditors.mount(slot);
      const mounted={draft:cbKeep.readSlot(slot), payload:Array.from(new FormData(form)), audit:cbAuditInput(slot)};
      cbEditors.park(slot);
      const after={draft:cbKeep.readSlot(slot), payload:Array.from(new FormData(form)), audit:cbAuditInput(slot)};
      return {before,mounted,after};
    }''')
    assert result['before'] == result['mounted'] == result['after']


def test_multi_adset_typed_lifetime_projection_and_daily_stash(ui):
    page, _ = ui
    add(page, count=2)
    result = page.evaluate('''() => {
      window.ACL_FB_BACKEND='api';
      const slot=document.querySelector('.cb-slot'); cbEditors.select(slot);
      cbAddAdset(slot);
      const fields=slot.querySelectorAll('[name]');
      const put=(suffix,value)=>{const el=slot.querySelector('[name$="_'+suffix+'"]'); el.value=value;};
      put('budget_type','lifetime'); put('budget','150');
      put('schedule',JSON.stringify([{days:[1,2],start_minute:540,end_minute:1020}]));
      put('schedule_hand','1'); slot.querySelector('.cb-sched-on').checked=true;
      put('ad_0_text_mode','typed'); put('ad_0_tbody1','Typed body'); put('ad_0_thead1','Typed headline');
      put('ad_0_tdesc1','Typed description'); put('ad_0_tname','Typed custom name');
      slot.querySelector('.cb-name-override').value='Own name';
      slot.querySelectorAll('.cb-targeting-hint').forEach((h,i)=>h.textContent='Target hint '+i);
      cbApplyTextMode(slot.querySelector('.cb-ad-row')); cbLifetime.sync(slot); cbUpdateName(slot);
      const form=slot.closest('form');
      const snap=()=>({draft:cbKeep.readSlot(slot),payload:Array.from(new FormData(form)),audit:cbAuditInput(slot)});
      const before=snap(); cbEditors.park(slot); const parked=snap(); cbEditors.mount(slot); const after=snap();
      put('budget_type','daily'); cbLifetime.sync(slot);
      const schedule=slot.querySelector('[name$="_schedule"]').value;
      cbEditors.park(slot); cbEditors.mount(slot);
      put('budget_type','lifetime'); cbLifetime.sync(slot);
      return {before,parked,after,schedule,restored:slot.querySelector('[name$="_schedule"]').value,
        enabled:slot.querySelector('.cb-sched-on').checked,
        submitted:new FormData(form).get('camp_'+slot.dataset.idx+'_schedule')};
    }''')
    assert result['before'] == result['parked'] == result['after']
    assert result['schedule'] == result['restored']
    assert result['enabled']
    assert result['submitted'] == result['schedule']


def test_switching_editors_does_not_accumulate_detached_controls(ui):
    page, _ = ui
    add(page, count=3)
    page.evaluate("cbTree.open(cbKeep.slotId(document.querySelector('.cb-slot')))")
    session = page.context.new_cdp_session(page)

    def retained():
        page.wait_for_timeout(500)
        session.send('HeapProfiler.collectGarbage')
        return session.send('Memory.getDOMCounters')['nodes']

    before = retained()
    page.evaluate('''() => {
      const ids=Array.from(document.querySelectorAll('.cb-slot')).map(s=>cbKeep.slotId(s));
      for(let i=0;i<45;i++) cbTree.open(ids[i%ids.length]);
    }''')
    after = retained()
    assert after < before + 500, f'Detached DOM grew across editor switches: {before} -> {after}'
    assert page.locator('.cb-slot:not([data-cb-compact])').count() == 1


def test_unfinished_form_and_local_cover_survive_switch(ui):
    page, _ = ui
    add(page, count=2)
    result = page.evaluate('''() => {
      const slots=Array.from(document.querySelectorAll('.cb-slot'));
      cbTree.open(cbKeep.slotId(slots[0]));
      const row=slots[0].querySelector('.cb-ad-row');
      cbFormCreateOpen(row.querySelector('[onclick="cbFormCreateOpen(this)"]'));
      const panel=row.querySelector('.cb-form-create');
      panel.querySelector('.cb-fc-name').value='Unfinished template';
      const file=panel.querySelector('input[type=file]'), dt=new DataTransfer();
      dt.items.add(new File(['image data'],'cover.png',{type:'image/png'}));
      file.files=dt.files; file.dispatchEvent(new Event('change',{bubbles:true}));
      cbTree.open(cbKeep.slotId(slots[1])); cbTree.open(cbKeep.slotId(slots[0]));
      const restored=slots[0].querySelector('.cb-form-create');
      return {name:restored.querySelector('.cb-fc-name').value, file:restored.querySelector('input[type=file]').files[0].name,
        pending:restored._cover.pending(), visible:!restored.hidden,
        editors:document.querySelectorAll('.cb-slot:not([data-cb-compact])').length};
    }''')
    assert result == {'name': 'Unfinished template', 'file': 'cover.png', 'pending': True, 'visible': True, 'editors': 1}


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


def test_typing_and_delayed_preview_validate_only_the_changed_account(ui):
    from src.fb_api.preflight_rules import export_rules
    page, _ = ui
    populate(page)
    page.wait_for_timeout(1000)
    page.evaluate('rules=>{window.CB_PREFLIGHT_RULES=rules;}', export_rules())
    page.evaluate('''() => {
      const form=document.querySelector('.cb-in-drawer');
      document.querySelectorAll('.cb-slot').forEach(s=>s.querySelector('[name$="_budget"]').value=s.closest('form')===form?'111':'222');
      cbTree.refreshAudit();
      window.auditBudgets=[]; const original=cbPreflight.lines;
      cbPreflight.lines=function(input) { auditBudgets.push(input.budget); return original.apply(this,arguments); };
      const x=form.querySelector('[name$="_asset"]'); x.value='Edited account only';
      x.dispatchEvent(new Event('input',{bubbles:true}));
    }''')
    page.wait_for_timeout(1000)  # Includes deferred editor audit and preview response.
    budgets = page.evaluate('auditBudgets')
    assert budgets and set(budgets) == {'111'}, budgets
    result = page.evaluate('''() => {
      const other=Array.from(document.querySelectorAll('.cb-slot')).find(s=>!s.closest('.cb-in-drawer'));
      other.querySelector('[name$="_budget"]').value='';
      auditBudgets.length=0;
      const gate=cbTree.gateState(); // The public pre-submit path reads fresh inputs.
      return {blocked:gate.bad.some(c=>c.slot===other), budgets:auditBudgets};
    }''')
    assert result['blocked'], 'Display summaries must never bypass the fresh publication gate'
    assert '222' in result['budgets'] and None in result['budgets']


def test_global_rule_refresh_invalidates_display_summaries_for_every_account(ui):
    from src.fb_api.preflight_rules import export_rules
    page, _ = ui
    populate(page)
    page.wait_for_timeout(700)
    result = page.evaluate('''rules => {
      window.CB_PREFLIGHT_RULES={rules:[]}; cbTree.refreshAudit();
      const before=CB_PF_GATE.blocked;
      const other=Array.from(document.querySelectorAll('.cb-slot')).find(s=>!s.closest('.cb-in-drawer'));
      other.querySelector('[name$="_budget"]').value='';
      window.CB_PREFLIGHT_RULES=rules;
      // Library and shared-rule refreshes use the unscoped editor refresh.
      cbTree.refreshEditor();
      const card=document.querySelector('.cbd-camp[data-camp="'+cbKeep.slotId(other)+'"]');
      return {before,blocked:CB_PF_GATE.bad.some(c=>c.slot===other),badge:card.querySelector('.cbd-pf-tree').textContent};
    }''', export_rules())
    assert not result['before']
    assert result['blocked'] and result['badge'].startswith('errors: ')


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
    page.locator('.cbd-camp-row').first.click()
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
