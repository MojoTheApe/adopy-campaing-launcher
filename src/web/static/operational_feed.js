(function () {
  'use strict';
  const root = document.getElementById('operational-feed');
  if (!root) return;
  const form = root.querySelector('#opf-filters'), results = root.querySelector('#opf-groups');
  const summary = root.querySelector('#opf-summary'), status = root.querySelector('#opf-status');
  const labels = { ready: 'Ready', running: 'Running', needs_attention: 'Needs attention', held_locally: 'Held locally',
    verifying: 'Verifying', unknown: 'Unknown', pending: 'Needs review' };
  const expanded = new Map();
  let data = null, selected = '', sequence = 0, loading = false;
  const pending = new Set();

  function el(tag, cls, content) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (content != null) node.textContent = content;
    return node;
  }
  function setNote(text) { status.textContent = text; }
  function value(n) { return typeof n === 'number' && Number.isFinite(n) ? n.toLocaleString('en-US', {maximumFractionDigits:2}) : '—'; }
  function analytics(metrics, known) {
    if (!metrics || known === 0) return 'Analytics unavailable';
    const spend = (metrics.spend || []).map(row => row.currency + ' ' + value(row.value));
    if (metrics.unknown_spend) spend.push('unknown currency');
    return 'Spend ' + (spend.join(' + ') || '—') + ' · Leads ' + value(metrics.leads) + ' · FTD ' + value(metrics.ftd);
  }
  function summaryText(s) {
    const states = Object.entries(s.statuses || {}).filter(([, n]) => n > 0).map(([k,n]) => (labels[k] || 'Unknown') + ' ' + n);
    return s.accounts + ' account' + (s.accounts === 1 ? '' : 's') + (states.length ? ' · ' + states.join(' · ') : '');
  }
  function select(key) {
    selected = key;
    root.querySelectorAll('[data-opf-account]').forEach(row => row.setAttribute('aria-current', String(row.dataset.opfAccount === key)));
  }
  function disclosure(id, label, info, defaultOpen, filterActive, cls) {
    const details = el('details', cls);
    details.dataset.opfGroup = id;
    details.open = filterActive || (expanded.has(id) ? expanded.get(id) : defaultOpen);
    const title = el('summary', '', label);
    title.appendChild(el('span', 'opf-summary-text', info));
    details.appendChild(title);
    title.addEventListener('click', () => {
      if (!form.elements.search.value.trim() && form.elements.status.value === 'all') expanded.set(id, !details.open);
    });
    return details;
  }
  async function action(row, kind, button) {
    if (pending.has(row.key)) return;
    select(row.key);
    pending.add(row.key);
    button.disabled = true;
    setNote(kind === 'prepare' ? 'Preparing the account…' : 'Opening the profile…');
    try {
      const prepare = kind === 'prepare';
      const body = prepare ? JSON.stringify({assignment_ref:row.assignment_ref}) : new URLSearchParams({
        profile_id:row.profile_id, folder_id:row.folder_id, instance:row.multilogin_instance, assignment_ref:row.assignment_ref});
      const response = await fetch(prepare ? '/api/operational-projection' : '/mlx-profile-open', {
        method:'POST', credentials:'same-origin',
        headers:prepare ? {'Content-Type':'application/json'} : {}, body:body
      });
      const payload = await response.json();
      if (!response.ok || !payload.ok) {
        if ([403,409].includes(response.status)) {
          await refresh();
          setNote(payload.error || payload.message || 'Account assignment changed. Select the current account.');
        } else setNote(payload.error || payload.message || 'The operation was refused.');
        return;
      }
      if (prepare) {
        setNote('Account prepared in the current workspace.');
        if (window.cbDrawer && window.cbDrawer.open) window.cbDrawer.open();
        if (payload.changed) window.location.reload();
      } else setNote(payload.message || 'Profile opened on the server.');
    } catch (_) { setNote('The operation could not be confirmed. Refresh before trying again.'); }
    finally { pending.delete(row.key); button.disabled = false; }
  }
  function account(row) {
    const item = el('div','opf-account');
    item.dataset.opfAccount = row.key;
    item.setAttribute('aria-current', String(selected === row.key));
    const identity = el('div','opf-identity');
    const name = el('button','opf-name',row.account_name); name.type = 'button';
    name.addEventListener('click', () => select(row.key));
    identity.append(name, el('div','opf-meta', (row.country || 'Country unknown') + (row.canonical_id ? ' · Account ' + row.canonical_id : '')));
    const state = el('div','opf-state',labels[row.status] || 'Unknown'); state.dataset.state = row.status;
    if (row.stale) state.appendChild(el('div','opf-meta','Stale observation'));
    if (row.observed_at) {
      const at = new Date(row.observed_at);
      if (Number.isFinite(at.getTime())) state.appendChild(el('div','opf-meta','Observed ' + at.toLocaleString()));
    } else state.appendChild(el('div','opf-meta','No confirmed observation'));
    if (row.locked && row.status !== 'pending') state.appendChild(el('div','opf-meta','Profile action locked'));
    const actions = el('div','opf-actions');
    for (const [kind, text] of [['prepare','Prepare Builder'],['open_profile','Open profile']]) {
      const button = el('button','amap-btn',text); button.type = 'button';
      button.disabled = !row.actions[kind] || pending.has(row.key);
      button.addEventListener('click', () => action(row,kind,button));
      actions.appendChild(button);
    }
    item.append(identity,state,el('div','opf-metrics opf-meta',analytics(row.metrics)),actions);
    return item;
  }
  function render() {
    results.replaceChildren(); summary.replaceChildren();
    if (!data) return;
    const all = data.groups.flatMap(g => g.people.flatMap(p => p.accounts));
    if (selected && !all.some(row => row.key === selected)) selected = '';
    summary.append(el('strong','',summaryText(data.summary)), el('span','opf-meta',analytics(data.summary.metrics,data.summary.known_metrics)),
      el('span','opf-meta','Daily analytics ' + data.period.from + ' to ' + data.period.to));
    const query = form.elements.search.value.trim().toLowerCase(), filter = form.elements.status.value;
    const filterActive = !!query || filter !== 'all';
    let visible = 0;
    for (const group of data.groups) {
      const found = [];
      for (const person of group.people) {
        const rows = person.accounts.filter(row => (filter === 'all' || row.status === filter)
          && (!query || [group.label,person.label,row.account_name,row.country,row.canonical_id].some(v => String(v || '').toLowerCase().includes(query))));
        if (rows.length || !filterActive) found.push({person,rows});
      }
      if (!found.length && filterActive) continue;
      const groupInfo = filterActive ? found.reduce((n,p) => n+p.rows.length,0) + ' matching'
        : summaryText(group.summary) + ' · ' + analytics(group.summary.metrics,group.summary.known_metrics);
      const block = disclosure(group.id,group.label,groupInfo,group.kind === 'self',filterActive,'opf-group');
      for (const {person,rows} of found) {
        const personInfo = filterActive ? rows.length + ' matching'
          : summaryText(person.summary) + ' · ' + analytics(person.summary.metrics,person.summary.known_metrics);
        const detail = disclosure(group.id + '/' + person.id,person.label + (person.id === data.actor.email ? ' (you)' : '') + ' · ' + person.role.replace('_',' '),
          personInfo,group.kind === 'self',filterActive,'opf-person');
        const meta = el('div','opf-meta opf-summary-text', (person.memberships || []).map(m=>m.name).join(' · '));
        if (meta.textContent) detail.appendChild(meta);
        const items = el('div','opf-accounts');
        for (const row of rows) { items.appendChild(account(row)); visible += 1; }
        if (!rows.length) items.appendChild(el('p','opf-note','No assigned accounts.'));
        detail.appendChild(items); block.appendChild(detail);
      }
      if (!found.length) block.appendChild(el('p','opf-note','No current members or accounts.'));
      results.appendChild(block);
    }
    if (!visible) results.appendChild(el('p','opf-note',filterActive ? 'No accounts match.' : 'No accounts are assigned in your current scope.'));
  }
  async function refresh() {
    const mine = ++sequence; loading = true;
    setNote('Loading current account assignments…');
    const query = new URLSearchParams({from:form.elements.from.value,to:form.elements.to.value});
    try {
      const response = await fetch('/api/operational-feed?' + query,{credentials:'same-origin',cache:'no-store'});
      const next = await response.json();
      if (mine !== sequence) return;
      if (!response.ok) { data = null; render(); setNote(next.error || 'Operational Feed is unavailable.'); return; }
      data = next;
      form.elements.from.value = data.period.from; form.elements.to.value = data.period.to;
      render(); setNote('');
    } catch (_) {
      if (mine === sequence) { data = null; render(); setNote('Operational Feed is unavailable.'); }
    } finally { if (mine === sequence) loading = false; }
  }
  form.addEventListener('submit', event => { event.preventDefault(); refresh(); });
  form.elements.search.addEventListener('input',render);
  form.elements.status.addEventListener('change',render);
  root.querySelector('#opf-refresh').addEventListener('click',refresh);
  document.addEventListener('visibilitychange', () => { if (!document.hidden && !loading) refresh(); });
  refresh();
})();
