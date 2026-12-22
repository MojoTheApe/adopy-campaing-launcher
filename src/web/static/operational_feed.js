(function () {
  'use strict';
  const root = document.getElementById('operational-feed');
  if (!root) return;
  const form = root.querySelector('#opf-filters'), results = root.querySelector('#opf-groups');
  const summary = root.querySelector('#opf-summary'), status = root.querySelector('#opf-status');
  const syncStatus = root.querySelector('#opf-sync-status');
  const labels = { ready: 'Ready', running: 'Running', needs_attention: 'Needs attention', held_locally: 'Held locally',
    verifying: 'Verifying', unknown: 'Unknown', pending: 'Needs review' };
  const expanded = new Map();
  let data = null, selected = '', sequence = 0, loading = false;
  let etag = '', etagQuery = '', checkedAt = '', timer = null, controller = null, failures = 0;
  const ACTIVE_MS = 7000, IDLE_MS = 30000, MAX_RETRY_MS = 60000, READ_TIMEOUT_MS = 10000;
  let lastInteraction = Date.now();
  const pending = new Set();

  function el(tag, cls, content) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (content != null) node.textContent = content;
    return node;
  }
  function setNote(text) { status.textContent = text; }
  function value(n) { return typeof n === 'number' && Number.isFinite(n) ? n.toLocaleString('en-US', {maximumFractionDigits:2}) : '—'; }
  function analytics(metrics) {
    if (!metrics) return 'Analytics unavailable';
    const spend = (metrics.spend || []).map(row => row.currency + ' ' + value(row.value));
    if (metrics.unknown_spend) spend.push('unknown currency');
    return 'Spend ' + (spend.join(' + ') || '—') + ' · Leads ' + value(metrics.leads) + ' · FTD ' + value(metrics.ftd);
  }
  function summaryAnalytics(s) {
    if (!s.known_metrics || s.analytics_coverage === 'unavailable') return 'Analytics unavailable';
    const partial = s.analytics_coverage === 'partial' || s.known_metrics < s.accounts;
    const label = partial ? 'Partial analytics (' + s.known_metrics + ' of ' + s.accounts + ' accounts) · ' : '';
    return label + analytics(s.metrics);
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
  function currentRow(key) {
    return data?.groups.flatMap(group => group.people.flatMap(person => person.accounts)).find(row => row.key === key);
  }
  function currentAction(row) {
    const current = currentRow(row.key);
    return current && current.assignment_ref === row.assignment_ref && data.sync?.state_available !== false;
  }
  // The server binds capability and observations to the assigned employee,
  // enrolled device, profile and ownership epoch. A reservation is never a launch.
  function canAct(row, kind) {
    if (!row?.actions[kind] || pending.has(row.key) || data?.sync?.state_available === false) return false;
    if (kind === 'take') return ['server','uninitialized'].includes(row.handoff)
      && [undefined,'available','offline'].includes(row.managed_launch);
    return true;
  }
  function localNote(row) {
    const mode = row.managed_launch;
    if (mode === undefined) return '';
    if (data.sync?.state_available === false) return 'Device status unavailable. Wait for a fresh check.';
    if (['server','uninitialized'].includes(row.handoff)) {
      if (mode === 'available') return 'Automatic launch available on your enrolled PC.';
      if (mode === 'offline') return 'Agent offline. Manual reservation only. Wait for server stop confirmation.';
    }
    if (row.handoff === 'local' && row.actions.send_back) {
      if (mode === 'opened') return 'Launch confirmed by your enrolled PC. Close the profile there before returning it.';
      if (mode === 'pending') return 'Reserved. Waiting for launch confirmation. Do not start a second copy.';
      if (mode === 'failed') return 'Local launch failed. Check Multilogin on the enrolled PC and request a verified return before retrying.';
      if (mode === 'offline') return 'Agent offline. Launch unconfirmed. Reconnect the enrolled PC. Do not open another copy.';
      if (mode === 'closed') return 'Device reported closure. Request return and wait for server confirmation.';
      if (mode === 'closing') return 'Waiting for confirmed closure on your enrolled PC.';
    }
    if (row.handoff === 'returning' || row.handoff === 'receipt' || row.handoff === 'taking') return '';
    return 'Local status uncertain. Do not reopen. Ask your administrator to verify ownership.';
  }
  function updateActionButtons(key) {
    renderBuilderSlots();
    const current = currentRow(key);
    root.querySelectorAll('[data-opf-account]').forEach(item => {
      if (item.dataset.opfAccount !== key) return;
      item.querySelectorAll('[data-opf-action]').forEach(button => {
        button.disabled = !canAct(current,button.dataset.opfAction);
      });
    });
  }
  async function action(row, kind) {
    const current = currentRow(row.key);
    if (!currentAction(row) || !canAct(current,kind)) return;
    if (row.transfer?.epoch !== current.transfer?.epoch || row.managed_launch !== current.managed_launch) return;
    select(row.key);
    pending.add(row.key);
    updateActionButtons(row.key);
    const transfer = ['take','send_back','verify'].includes(kind);
    setNote(transfer ? (kind === 'take' ? 'Requesting server stop…' : 'Checking transfer…') : kind === 'prepare' ? 'Preparing the account…' : 'Opening the profile…');
    const deadline = transfer ? new AbortController() : null;
    const timeout = deadline && setTimeout(()=>deadline.abort(), 30000);
    try {
      const prepare = kind === 'prepare';
      const body = transfer ? JSON.stringify({account:row.account_name,assignment_ref:row.assignment_ref,
        action:kind,epoch:row.transfer.epoch,
        ...(kind === 'take' && row.managed_launch === 'available' ? {managed:true} : {})}) : prepare ? JSON.stringify({assignment_ref:row.assignment_ref}) : new URLSearchParams({
        profile_id:row.profile_id, folder_id:row.folder_id, instance:row.multilogin_instance, assignment_ref:row.assignment_ref});
      const response = await fetch(transfer ? '/api/operational-handoff' : prepare ? '/api/operational-projection' : '/mlx-profile-open', {
        method:'POST', credentials:'same-origin',
        signal:deadline?.signal, headers:transfer || prepare ? {'Content-Type':'application/json'} : {}, body:body
      });
      const payload = await response.json();
      if (!currentAction(row)) return;
      if (transfer) {
        await refresh(true);
        if (currentAction(row)) {
          const returned = kind === 'verify' && currentRow(row.key).handoff === 'server';
          if (!response.ok || !payload.ok) setNote(payload.error || 'Transfer not confirmed. Check the current owner before retrying.');
          else setNote(returned ? 'Verified return to server.' : 'Check the current transfer status in the account row.');
        }
        return;
      }
      if (!response.ok || !payload.ok) {
        if ([403,409].includes(response.status)) {
          await refresh(true);
          setNote(payload.error || payload.message || 'Account assignment changed. Select the current account.');
        } else setNote(payload.error || payload.message || 'The operation was refused.');
        return;
      }
      if (prepare) {
        setNote('Account prepared in the current workspace.');
        if (window.cbDrawer && window.cbDrawer.open) window.cbDrawer.open();
        if (payload.changed) window.location.reload();
      } else setNote(payload.message || 'Profile opened on the server.');
    } catch (_) {
      if (transfer) await refresh(true);
      if (currentAction(row)) setNote(transfer
        ? 'Transfer unconfirmed. Check ownership before opening or returning the profile.'
        : 'The operation could not be confirmed. Refresh before trying again.');
    } finally { clearTimeout(timeout); pending.delete(row.key); updateActionButtons(row.key); }
  }
  function appendControls(row, state, actions, controls) {
    const notes = {
      unavailable:'Manual device not enrolled. Contact your administrator.',
      taking:'Server closure pending. Do not open locally.',
      local:row.actions.send_back ? 'Reserved for manual use on your enrolled PC. No automatic launch. Close Multilogin there before returning.'
        : 'Held on a local device.',
      returning:'Waiting for trusted device closure. If offline, ask your administrator to verify the stop.',
      receipt:'Server receipt available. Verify return before use.',
      attention:'Transfer interrupted or expired. Do not reopen. Ask an administrator to reconcile.',
    };
    const note = localNote(row) || notes[row.handoff];
    if (note) state.appendChild(el('div','opf-meta opf-handoff',note));
    const takeLabel = row.managed_launch === 'available' ? 'Open on my PC' : 'Open on my PC (manual)';
    for (const [action, label] of [['take',takeLabel],['send_back','Request return to server'],['verify','Verify return']]) {
      if (action in row.actions) controls.push([action,label]);
    }
    for (const [kind, text] of controls) {
      const button = el('button','amap-btn',text); button.type = 'button';
      button.dataset.opfAction = kind;
      button.disabled = !canAct(row,kind);
      button.addEventListener('click', () => action(row,kind));
      actions.appendChild(button);
    }
  }

  // Builder and Home share the current Feed. Never fall back to a label-only hold request.
  function renderBuilderSlots() {
    const rows = new Map();
    if (data && data.sync?.state_available !== false) {
      for (const group of data.groups) for (const person of group.people) for (const row of person.accounts) {
        const name = row.account_name;
        rows.set(name, rows.has(name) ? null : row);
      }
    }
    document.querySelectorAll('.acl-bh-slot[data-bh-account]').forEach(slot => {
      const row = rows.get(slot.dataset.bhAccount);
      const focused = slot.contains(document.activeElement) && document.activeElement.dataset.opfAction;
      slot.replaceChildren();
      slot.dataset.bhState = 'unknown';
      if (!row?.assignment_ref || !row.actions) return;
      slot.dataset.bhState = row.handoff || 'server';
      appendControls(row, slot, slot, [['open_profile','Open profile']]);
      if (focused) {
        const replacement = Array.from(slot.querySelectorAll('button')).find(b => b.dataset.opfAction === focused);
        replacement?.focus({preventScroll:true});
      }
    });
  }
  window.aclBuyerHold?.useFeed?.(renderBuilderSlots);

  function account(row) {
    const item = el('div','opf-account');
    item.dataset.opfAccount = row.key;
    item.setAttribute('aria-current', String(selected === row.key));
    const identity = el('div','opf-identity');
    const name = el('button','opf-name',row.account_name); name.type = 'button';
    name.addEventListener('click', () => select(row.key));
    identity.append(name, el('div','opf-meta', (row.country || 'Country unknown') + (row.canonical_id ? ' · Account ' + row.canonical_id : '')));
    const state = el('div','opf-state',labels[row.status] || 'Unknown'); state.dataset.state = row.status;
    if (row.status === 'unknown' && row.status_reason) {
      const reason = {
        state_unavailable: 'Hub status unavailable',
        no_unique_match: 'No unique status for this assignment',
        partial: 'Last check incomplete',
        failed: 'Last check failed',
        unresolved: 'Hub could not determine status'
      }[row.status_reason];
      if (reason) state.appendChild(el('div','opf-meta',reason));
      if (row.latest_attempt_at && Date.parse(row.latest_attempt_at) !== Date.parse(row.observed_at)) {
        const attempt = new Date(row.latest_attempt_at);
        if (Number.isFinite(attempt.getTime())) state.appendChild(el('div','opf-meta','Last check ' + attempt.toLocaleString()));
      }
    }
    if (row.observed_at) {
      if (row.stale) state.appendChild(el('div','opf-meta','Stale observation'));
      const at = new Date(row.observed_at);
      if (Number.isFinite(at.getTime())) state.appendChild(el('div','opf-meta','Observed ' + at.toLocaleString()));
    } else if (!['state_unavailable', 'no_unique_match'].includes(row.status_reason)) {
      state.appendChild(el('div','opf-meta','No confirmed observation'));
    }
    if (row.locked && row.status !== 'pending') state.appendChild(el('div','opf-meta','Profile action locked'));
    const actions = el('div','opf-actions');
    const controls = [['prepare','Prepare Builder'],['open_profile','Open profile']];
    appendControls(row, state, actions, controls);
    item.append(identity,state,el('div','opf-metrics opf-meta',analytics(row.metrics)),actions);
    return item;
  }
  function render() {
    renderBuilderSlots();
    results.replaceChildren(); summary.replaceChildren();
    if (!data) return;
    const all = data.groups.flatMap(g => g.people.flatMap(p => p.accounts));
    if (selected && !all.some(row => row.key === selected)) selected = '';
    summary.append(el('strong','',summaryText(data.summary)), el('span','opf-meta',summaryAnalytics(data.summary)),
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
        : summaryText(group.summary) + ' · ' + summaryAnalytics(group.summary);
      const block = disclosure(group.id,group.label,groupInfo,group.kind === 'self',filterActive,'opf-group');
      for (const {person,rows} of found) {
        const personInfo = filterActive ? rows.length + ' matching'
          : summaryText(person.summary) + ' · ' + summaryAnalytics(person.summary);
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
  function noteSync(message) {
    if (syncStatus) syncStatus.textContent = message;
  }
  function markUnavailable(message) {
    data = null; etag = ''; etagQuery = ''; render();
    if (pending.size) setNote('An earlier operation has not been confirmed.');
    noteSync(message + (checkedAt ? ' · Last confirmed ' + new Date(checkedAt).toLocaleTimeString() : ''));
  }
  // Every connection starts with a fresh scoped snapshot. Hints have no payload
  // beyond a stream-local counter and never apply data or replay a mutation.
  let stream = null, retryAt = 0, pushMissed = false, pushFailures = 0;
  function stopPush() {
    if (stream) stream.close();
    stream = null;
    pushMissed = false;
  }
  function connectPush(response) {
    if (response.headers.get('X-ACL-Feed-Push') !== 'sse') { stopPush(); return; }
    if (!window.EventSource || stream || document.hidden || !navigator.onLine || Date.now() < retryAt) return;
    let source;
    try { source = new EventSource('/api/operational-events'); }
    catch (_) { return; }
    stream = source;
    let revision = 0;
    source.onmessage = event => {
      if (source !== stream) return;
      let next;
      try { next = JSON.parse(event.data).revision; } catch (_) { return; }
      if (!Number.isSafeInteger(next) || next <= revision) return;
      if (!revision || next !== revision + 1) etag = '';
      revision = next;
      pushFailures = 0;
      if (loading) pushMissed = true;
      else refresh(false);
    };
    source.addEventListener('reset', () => {
      if (source !== stream) return;
      stopPush();
      markUnavailable('Rechecking account access…');
      refresh(true);
    });
    source.onerror = () => {
      if (source !== stream) return;
      stopPush();
      pushFailures = Math.min(pushFailures + 1, 5);
      retryAt = Date.now() + Math.min(30000, 1000 * 2 ** pushFailures) + Math.random() * 1000;
      // Reauthenticate on the regular HTTP path. Do not reopen in a tight loop.
      if (revision) {
        etag = '';
        if (loading) pushMissed = true;
        else refresh(false);
      }
      // Use an authenticated GET for the next attempt even on otherwise idle tabs.
      const retry = retryAt;
      setTimeout(() => {
        if (!stream && retryAt === retry && !document.hidden && navigator.onLine && data) refresh(false);
      }, retry - Date.now() + 5);
    };
  }
  function stopTimer() { if (timer !== null) clearTimeout(timer); timer = null; }
  function schedule() {
    stopTimer();
    if (document.hidden || !navigator.onLine) return;
    const interval = Date.now() - lastInteraction < 60000 ? ACTIVE_MS : IDLE_MS;
    const delay = Math.min(MAX_RETRY_MS, interval * Math.pow(2, failures));
    timer = setTimeout(() => refresh(false), delay);
  }
  async function refresh(force = false) {
    stopTimer();
    if (document.hidden) return;
    if (!navigator.onLine) { markUnavailable('Offline; actions paused.'); return; }
    if (loading && !force) return;
    if (controller) controller.abort();
    controller = new AbortController();
    const mine = ++sequence; loading = true;
    const requestController = controller;
    const deadline = setTimeout(() => requestController.abort(), READ_TIMEOUT_MS);
    if (!data) noteSync('Loading current account assignments…');
    const query = new URLSearchParams({from:form.elements.from.value,to:form.elements.to.value}).toString();
    const headers = {};
    if (etag && etagQuery === query && data) headers['If-None-Match'] = etag;
    try {
      const response = await fetch('/api/operational-feed?' + query, {
        credentials:'same-origin', cache:'no-store', headers, signal:controller.signal
      });
      if (mine !== sequence) return;
      if (response.status === 304 && data && headers['If-None-Match']) {
        failures = 0;
      } else {
        const next = await response.json();
        if (mine !== sequence) return;
        if (!response.ok) {
          failures += 1;
          stopPush();
          markUnavailable(next.error || 'Operational Feed is unavailable.');
          return;
        }
        failures = 0;
        data = next;
        form.elements.from.value = data.period.from; form.elements.to.value = data.period.to;
        etag = response.headers.get('ETag') || '';
        etagQuery = new URLSearchParams({from:form.elements.from.value,to:form.elements.to.value}).toString();
        render();
      }
      connectPush(response);
      checkedAt = response.headers.get('X-ACL-Synced-At') || new Date().toISOString();
      const confirmed = 'Synced ' + new Date(checkedAt).toLocaleTimeString();
      noteSync(data.sync?.state_available === false ? confirmed + ' · Observations unavailable; actions paused' : confirmed);
    } catch (_) {
      if (mine !== sequence) return;
      failures += 1;
      markUnavailable('Operational Feed is unavailable.');
    } finally {
      clearTimeout(deadline);
      if (mine === sequence) {
        loading = false; controller = null;
        if (pushMissed && !failures) { pushMissed = false; refresh(false); }
        else schedule();
      }
    }
  }
  function suspend() {
    stopPush();
    stopTimer(); ++sequence; loading = false;
    if (controller) controller.abort();
    controller = null;
  }
  form.addEventListener('submit', event => { event.preventDefault(); refresh(true); });
  form.elements.search.addEventListener('input',render);
  form.elements.status.addEventListener('change',render);
  root.querySelector('#opf-refresh').addEventListener('click',() => refresh(true));
  for (const name of ['pointerdown', 'keydown']) {
    document.addEventListener(name, () => {
      const wasIdle = Date.now() - lastInteraction >= 60000;
      lastInteraction = Date.now();
      if (wasIdle && !loading && !document.hidden) refresh(false);
    }, {passive:true});
  }
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) suspend();
    else { lastInteraction = Date.now(); markUnavailable('Checking current assignments…'); refresh(true); }
  });
  window.addEventListener('offline', () => { suspend(); markUnavailable('Offline; actions paused.'); });
  window.addEventListener('online', () => { failures = 0; etag = ''; refresh(true); });
  refresh(true);
})();
