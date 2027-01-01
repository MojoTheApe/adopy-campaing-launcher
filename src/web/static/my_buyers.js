/* ACL-3246 (T8 of ACL-3163): «Мои байеры».
   Team lead: search the company buyers, tick who to watch, Save sends only the difference (add / remove).
   Admin: one row per person (variant 1 «Таблица людей»): role Тимлид / Байер, the lead's buyers as chips with ✕ and
   «+ байер», «в списке у: …» for a buyer, account count, «Открыть» (fires acl:assign-open; T4 handles it later).
   Everything goes through /api/my-buyers/* on this dashboard; the hub key stays on the server.
   The list is re-read when the page opens, when the tab comes back, and once after another block reports a 403
   not_on_your_list (event acl:not-on-your-list). No timers. After a saved change it fires acl:watch-changed. */
(function () {
  'use strict';
  if (window.__aclMyBuyers) return;

  var COLORS = ['#202a39', '#be185d', '#7c3aed', '#b45309', '#0e7490', '#4d7c0f', '#334155', '#245ace'];
  var ROLE_LABEL = { team_lead: 'Team lead', buyer: 'Buyer', admin: 'Admin' };
  var GONE = 'removed from the company';
  var NOT_BUYER = 'no longer a buyer';

  var S = {
    counts: {}, pendingCounts: {}, againCounts: {},
    data: null,        // last good answer of /api/my-buyers/state
    reading: false,    // a read is running: another trigger does not start a second one
    picked: {},        // lead: email -> true/false the user set and has not saved yet
    rowErr: {},        // email -> text shown on that row
    adding: '',        // admin: the lead whose «+ байер» picker is open
    search: '',
    busy: false,
    open: false,
    current: null,     // the running read (a promise); a trigger during it asks for one more read
    again: false,
    loaded: false,     // a read has run in this page
    msg: '', bad: false
  };

  /* --- pure helpers (also used by tests/my_buyers_harness.cjs) --- */
  function colorFor(email) {
    var s = String(email || '').toLowerCase(), h = 0;
    for (var i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
    return COLORS[h % COLORS.length];
  }
  function initial(name, email) {
    var s = String(name || '').trim() || String(email || '').trim();
    return s ? s.charAt(0).toUpperCase() : '?';
  }
  function filterCompany(list, q) {
    var needle = String(q || '').trim().toLowerCase();
    if (!needle) return list.slice();
    return list.filter(function (b) {
      return String(b.name || '').toLowerCase().indexOf(needle) >= 0 ||
        String(b.email || '').toLowerCase().indexOf(needle) >= 0;
    });
  }
  /* watch: the saved list [{email}], picked: {email: bool}. Only real changes are sent. */
  function diff(watch, picked) {
    var on = {};
    (watch || []).forEach(function (w) { on[String(w.email).toLowerCase()] = true; });
    var add = [], remove = [];
    Object.keys(picked || {}).sort().forEach(function (e) {
      var k = e.toLowerCase();
      if (picked[e] && !on[k]) add.push(k);
      if (!picked[e] && on[k]) remove.push(k);
    });
    return { add: add, remove: remove };
  }

  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function avatar(name, email) {
    return '<span class="mb-av" aria-hidden="true" style="background:' + colorFor(email) + '">' +
      esc(initial(name, email)) + '</span>';
  }
  function who(name, email) {
    return '<span class="mb-who">' + avatar(name, email) + '<span>' + esc(name || email) +
      '<small>' + esc(email) + '</small></span></span>';
  }
  function msg(text, bad) {
    S.msg = text || ''; S.bad = !!bad;
    var m = $('mb-msg'); if (!m) return;
    m.textContent = S.msg; m.className = 'amap-msg' + (S.bad ? ' bad' : '');
  }
  function fire(name, detail) {
    try { document.dispatchEvent(new CustomEvent(name, { detail: detail })); } catch (e) { /* old engine */ }
  }

  async function call(method, url, body) {
    var opt = { method: method, credentials: 'same-origin', headers: {} };
    if (body !== undefined) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
    var r = await fetch(url, opt), d = null;
    try { d = await r.json(); } catch (e) { d = null; }
    return { status: r.status, data: d || {} };
  }

  /* --- lead --- */
  function onList(email) {
    var w = ((S.data || {}).watch || []);
    for (var i = 0; i < w.length; i++) if (String(w[i].email).toLowerCase() === email.toLowerCase()) return true;
    return false;
  }
  function ticked(email) {
    return Object.prototype.hasOwnProperty.call(S.picked, email) ? S.picked[email] : onList(email);
  }
  function leadRows() {
    var d = S.data, seen = {}, rows = [];
    filterCompany(d.company || [], S.search).forEach(function (b) {
      seen[b.email.toLowerCase()] = true; rows.push({ email: b.email, name: b.name, gone: '' });
    });
    (d.watch || []).forEach(function (w) {
      if (seen[w.email.toLowerCase()]) return;
      if (filterCompany([w], S.search).length === 0) return;
      // on the list but not pickable: removed from the company, or no longer a buyer
      rows.push({ email: w.email, name: w.name, gone: w.disabled ? GONE : NOT_BUYER });
    });
    return rows;
  }
  function renderLead() {
    var d = diff(S.data.watch, S.picked), changes = d.add.length + d.remove.length;
    var html = '<div class="mb-tools"><input type="search" id="mb-search" aria-label="Find a buyer" ' +
      'placeholder="Find a buyer" value="' + esc(S.search) + '">' +
      '<button type="button" class="mb-btn" id="mb-save"' + (changes && !S.busy ? '' : ' disabled') + '>Save' +
      (changes ? ' (' + changes + ')' : '') + '</button></div>';
    if (!(S.data.watch || []).some(function (buyer) { return countable(buyer.email); })) {
      html += '<div class="mb-in">Select buyers and save to open their accounts here.</div>';
    }
    var rows = leadRows();
    html += '<div class="mb-box mb-lead"><div class="mb-hd"><span></span><span>Buyer</span><span>Accounts</span></div>';
    if (!rows.length) html += '<div class="mb-r"><span></span><span class="mb-in">Nobody found.</span><span></span></div>';
    rows.forEach(function (r) {
      var on = ticked(r.email), err = S.rowErr[r.email.toLowerCase()];
      html += '<div class="mb-r' + (r.gone ? ' mb-gone' : '') + '" data-mb-email="' + esc(r.email) + '">';
      if (r.gone) {
        html += '<span></span>' + who(r.name, r.email).replace('</small>', '</small><small class="mb-gone-note">' +
          esc(r.gone) + '</small>') +
          (on ? '<button type="button" class="mb-btn" data-mb-remove="' + esc(r.email) + '">Remove</button>'
              : '<span class="mb-in">will be removed on Save</span>');
      } else {
        html += '<input type="checkbox" data-mb-pick="' + esc(r.email) + '"' + (on ? ' checked' : '') +
          ' aria-label="' + esc(r.name || r.email) + '">' + who(r.name, r.email);
        html += '<span class="mb-account-actions">';
        if (countable(r.email)) {
          var count = S.counts[r.email.toLowerCase()];
          html += '<span data-mb-accounts>' + esc(count == null ? '—' : count) + '</span>';
          html += '<button type="button" class="mb-btn" data-mb-open="' + esc(r.email) +
            '" aria-label="Open accounts for ' + esc(r.name || r.email) + '">Open accounts</button>';
        }
        html += '</span>';
      }
      if (err) html += '<span class="mb-err">' + esc(err) + '</span>';
      html += '</div>';
    });
    html += '</div>';
    return html;
  }

  async function saveLead() {
    var d = diff(S.data.watch, S.picked);
    if (!d.add.length && !d.remove.length || S.busy) return;
    S.busy = true; draw(); msg('Saving…');
    var res;
    try { res = await call('POST', '/api/my-buyers/watch', d); }
    catch (e) { S.busy = false; draw(); msg('Could not reach this dashboard. Nothing was saved.', true); return; }
    S.busy = false;
    if (!res.data.ok) {
      // the user's ticks stay: nothing was saved
      if (res.status === 403) await load();
      draw(); msg(res.data.error || 'Not saved.', true);
      return;
    }
    S.rowErr = {};
    (res.data.errors || []).forEach(function (e) { S.rowErr[String(e.email).toLowerCase()] = e.message || e.error; });
    var failed = Object.keys(S.rowErr);
    // saved rows leave «picked»; a refused row keeps the user's tick so the error sits next to what was asked
    var keep = {};
    Object.keys(S.picked).forEach(function (e) { if (S.rowErr[e.toLowerCase()]) keep[e] = S.picked[e]; });
    S.picked = keep;
    if (res.data.added || res.data.removed) fire('acl:watch-changed', { lead_email: (S.data || {}).me || '' });
    if (failed.length) S.search = '';                 // a refused row must be on screen, not filtered away
    var fresh = await load();
    if (!fresh) { msg('Saved, but the list could not be read again: ' + (S.msg || 'the hub did not answer.'), true); return; }
    msg(failed.length ? 'Saved. Not saved: ' + failed.join(', ') + ' (see the row).' : 'Saved.', !!failed.length);
  }

  /* --- admin --- */
  function renderAdmin() {
    var people = S.data.people || [];
    var html = '<div class="mb-box mb-admin"><div class="mb-hd"><span>Person</span><span>Role</span>' +
      '<span>Sees buyers</span><span>Accounts</span><span></span></div>';
    people.forEach(function (p) {
      var err = S.rowErr[p.email.toLowerCase()];
      html += '<div class="mb-r" data-mb-person="' + esc(p.email) + '">' + who(p.name, p.email);
      if (p.role === 'team_lead' || p.role === 'buyer') {
        html += '<select class="mb-sel" data-mb-role="' + esc(p.email) + '" aria-label="Role: ' + esc(p.name) + '"' +
          (S.busy ? ' disabled' : '') + '>' +
          '<option value="team_lead"' + (p.role === 'team_lead' ? ' selected' : '') + '>Team lead</option>' +
          '<option value="buyer"' + (p.role === 'buyer' ? ' selected' : '') + '>Buyer</option></select>';
      } else {
        html += '<span class="mb-in">' + esc(ROLE_LABEL[p.role] || p.role) + '</span>';
      }
      html += '<span class="mb-cell-watch">' + watchCell(p) + '</span>';
      html += '<span data-mb-accounts>' + esc(p.accounts) + '</span>';
      html += '<button type="button" class="mb-btn" data-mb-open="' + esc(p.email) + '">Open</button>';
      if (err) html += '<span class="mb-err">' + esc(err) + '</span>';
      html += '</div>';
    });
    return html + '</div>';
  }
  function watchCell(p) {
    if (p.role === 'team_lead') {
      if (p.watch_error) return '<span class="mb-in">' + esc(p.watch_error) + '</span>';
      var html = '<span class="mb-chips">';
      (p.watch || []).forEach(function (w) {
        var gone = w.disabled ? GONE : (w.manageable === false ? NOT_BUYER : '');
        html += '<span class="mb-chip' + (gone ? ' mb-gone' : '') + '" data-mb-chip="' + esc(w.email) + '"' +
          (gone ? ' title="' + esc(gone) + '"' : '') + '>' + esc(w.name || w.email) +
          (gone ? ' · ' + esc(gone) : '') +
          '<button type="button" data-mb-unwatch="' + esc(w.email) + '" data-mb-lead="' + esc(p.email) + '"' +
          (S.busy ? ' disabled' : '') + ' aria-label="' + 'Remove ' + esc(w.name || w.email) +
          '">✕</button></span>';
      });
      if (S.adding === p.email) {
        var on = {};
        (p.watch || []).forEach(function (w) { on[w.email.toLowerCase()] = true; });
        var opts = (S.data.candidates || []).filter(function (c) {
          return !on[c.email.toLowerCase()] && c.email.toLowerCase() !== p.email.toLowerCase();
        });
        html += '<select class="mb-sel" id="mb-add-pick" aria-label="Buyer for ' + esc(p.name) + '">' +
          opts.map(function (c) {
            return '<option value="' + esc(c.email) + '">' + esc(c.name) + ' · ' + esc(c.email) + '</option>';
          }).join('') + '</select>' +
          '<button type="button" class="mb-btn" data-mb-add-go="' + esc(p.email) + '"' +
          (opts.length && !S.busy ? '' : ' disabled') + '>Add</button>' +
          '<button type="button" class="mb-x" data-mb-add-cancel>Cancel</button>';
      } else {
        html += '<button type="button" class="mb-add" data-mb-add="' + esc(p.email) + '"' +
          (S.busy ? ' disabled' : '') + '>+ buyer</button>';
      }
      return html + '</span>';
    }
    if (p.role === 'buyer') {
      return '<span class="mb-in">watched by: ' + (p.watched_by && p.watched_by.length
        ? esc(p.watched_by.join(', ')) : 'nobody') + '</span>';
    }
    return '';
  }

  async function adminWatch(lead, change) {
    if (S.busy) return;
    S.busy = true; delete S.rowErr[lead.toLowerCase()]; draw(); msg('Saving…');
    var res;
    try { res = await call('POST', '/api/my-buyers/watch', Object.assign({ lead_email: lead }, change)); }
    catch (e) { S.busy = false; S.rowErr[lead.toLowerCase()] = 'Could not reach this dashboard. Nothing changed.'; draw(); msg(''); return; }
    S.busy = false;
    if (!res.data.ok) {
      if (res.status === 403) await load();
      S.rowErr[lead.toLowerCase()] = res.data.error || 'Not saved.';
      draw(); msg('');
      return;
    }
    var errs = (res.data.errors || []).map(function (e) { return (e.email ? e.email + ': ' : '') + (e.message || e.error); });
    if (errs.length) S.rowErr[lead.toLowerCase()] = errs.join(' ');
    S.adding = '';
    if (res.data.added || res.data.removed) fire('acl:watch-changed', { lead_email: lead });
    var fresh = await load();
    if (!fresh) { msg('Saved, but the list could not be read again: ' + (S.msg || 'the hub did not answer.'), true); return; }
    msg(errs.length ? '' : 'Saved.');
  }

  async function adminRole(email, role) {
    if (S.busy) return;
    S.busy = true; delete S.rowErr[email.toLowerCase()]; draw(); msg('Saving…');
    var res;
    try { res = await call('POST', '/api/my-buyers/role', { email: email, role: role }); }
    catch (e) { res = { status: 0, data: { ok: false, error: 'Could not reach this dashboard. Nothing changed.' } }; }
    S.busy = false;
    if (!res.data.ok) {
      if (res.status === 403) await load();
      S.rowErr[email.toLowerCase()] = res.data.error || 'Role not changed.';
      draw(); msg('');             // the select goes back to the role the hub still has
      return;
    }
    fire('acl:watch-changed', { lead_email: email });
    var fresh = await load();
    if (!fresh) { msg('Saved, but the list could not be read again: ' + (S.msg || 'the hub did not answer.'), true); return; }
    msg('Saved.');
  }

  /* Assignment events name the affected people. Read each once through T4's existing canManage-checked route;
     never reload the picker or emit watch-changed for a count update. */
  function countable(email) {
    var d = S.data;
    if (!d || !d.ok) return false;
    var rows = d.role === 'admin' ? d.people : d.role === 'team_lead' ? d.watch : [];
    return (rows || []).some(function (p) {
      return String(p.email).toLowerCase() === email.toLowerCase() && !p.disabled && p.manageable !== false;
    });
  }
  function paintCount(email, count) {
    S.counts[email] = count;
    ((S.data || {}).people || []).forEach(function (p) {
      if (String(p.email).toLowerCase() === email) p.accounts = count;
    });
    var body = $('mb-body');
    if (!body) return;
    Array.prototype.forEach.call(body.querySelectorAll('[data-mb-person], [data-mb-email]'), function (row) {
      var who = row.getAttribute('data-mb-person') || row.getAttribute('data-mb-email');
      if (String(who).toLowerCase() !== email) return;
      var cell = row.querySelector('[data-mb-accounts]');
      if (cell) cell.textContent = count;
    });
  }
  async function refreshCount(email) {
    if (!countable(email)) return;
    if (S.pendingCounts[email]) { S.againCounts[email] = true; return; }
    S.pendingCounts[email] = true;
    try {
      do {
        S.againCounts[email] = false;
        var data = S.data, res;
        try { res = await call('GET', '/api/lead-assign/accounts?user_email=' + encodeURIComponent(email)); }
        catch (e) { res = { data: {} }; }
        if (!countable(email)) break;
        if (data !== S.data) continue;
        if (res.data.ok && Array.isArray(res.data.accounts)) paintCount(email, res.data.accounts.length);
        else msg('Could not refresh account counts. Open the accounts to try again.', true);
      } while (S.againCounts[email]);
    } finally { delete S.pendingCounts[email]; delete S.againCounts[email]; }
  }
  function refreshCounts(emails) {
    var seen = {};
    (Array.isArray(emails) ? emails : []).forEach(function (email) {
      if (typeof email !== 'string') return;
      email = email.trim().toLowerCase();
      if (!email || seen[email]) return;
      seen[email] = true;
      refreshCount(email);
    });
  }

  /* --- drawing and reading --- */
  function draw() {
    var root = $('mb-root'), body = $('mb-body');
    if (!root || !body) return;
    // The person's open/closed choice lives on the element and changes at once on a click; the toggle event that
    // copies it into S.open comes later. Take it from the element, so a redraw right after opening keeps it open.
    // A new, never drawn element (the map was replaced) gets the remembered state instead.
    if (root.__mbDrawn) S.open = !!root.open;
    root.__mbDrawn = true;
    var d = S.data;
    if (!d || !d.ok) { root.hidden = true; return; }
    root.hidden = false;
    root.open = S.open;
    var t = $('mb-title'); if (t) t.textContent = d.role === 'admin' ? 'People and buyers' : 'My buyers';
    var n = $('mb-note');
    if (n) n.textContent = d.role === 'admin' ? 'roles, who sees whom, accounts'
      : ((d.watch || []).length + ' on your list');
    var focus = document.activeElement && document.activeElement.id === 'mb-search';
    body.innerHTML = d.role === 'admin' ? renderAdmin() : renderLead();
    if (focus && $('mb-search')) {
      var s = $('mb-search'); s.focus();
      try { s.setSelectionRange(s.value.length, s.value.length); } catch (e) { /* type=search */ }
    }
    msg(S.msg, S.bad);
  }

  /* The last role this computer saw, so that a lead or admin whose first read finds the hub down still sees why the
     list is missing. A buyer never gets the block, so nothing is shown to them. */
  function lastRole(v) {
    try {
      if (v === undefined) return window.localStorage.getItem('acl.mybuyers.role') || '';
      if (v) window.localStorage.setItem('acl.mybuyers.role', v); else window.localStorage.removeItem('acl.mybuyers.role');
    } catch (e) { /* storage off */ }
    return '';
  }
  function problem(text) {
    // keep what was shown (if anything) and say why it is not fresh
    if (S.data) { draw(); msg(text, true); return; }
    var r = lastRole();
    if (r !== 'team_lead' && r !== 'admin') return;       // nothing known: stay hidden
    var root = $('mb-root'), body = $('mb-body');
    if (!root || !body) return;
    root.__mbDrawn = true; root.hidden = false;
    body.innerHTML = ''; msg(text, true);
  }
  /* One read. true when the list on screen is now fresh. */
  var identityEpoch = 0;
  async function readOnce() {
    var epoch = identityEpoch;
    var res;
    try { res = await call('GET', '/api/my-buyers/state'); }
    catch (e) { res = { status: 0, data: { ok: false, reason: 'dashboard', message: 'Could not reach this dashboard.' } }; }
    if (epoch !== identityEpoch) return false;
    var d = res.data || {};
    S.loaded = true;
    if (res.status === 403 || d.role === 'buyer') {
      S.data = null; lastRole('');
      var root = $('mb-root'); if (root && root.parentNode) root.parentNode.removeChild(root);
      return false;
    }
    if (d.ok) {
      S.data = d; S.counts = {}; lastRole(d.role);
      if (S.bad) { S.msg = ''; S.bad = false; }        // an old problem line goes with fresh data
      draw();
      if (d.role === 'team_lead') refreshCounts((d.watch || []).map(function (p) { return p.email; }));
      return true;
    }
    if (d.reason === 'signed_out' && !d.message) { S.data = null; draw(); return false; }   // never signed in here
    if (!d.reason && res.status >= 500) { problem('Dashboard error: the list could not be read (status ' + res.status + ').'); return false; }
    problem(d.message || 'The hub is not answering.');
    return false;
  }
  /* Reads are coalesced: a trigger while a read runs asks for exactly one more read after it, so a change made
     meanwhile is not missed; any number of triggers during one read give one follow-up, not one each. */
  function load() {
    if (S.current) { S.again = true; return S.current; }
    S.reading = true;
    S.current = (async function () {
      var fresh = false;
      try {
        do { S.again = false; fresh = await readOnce(); } while (S.again);
      } finally { S.current = null; S.reading = false; }
      return fresh;
    })();
    return S.current;
  }

  function onClick(ev) {
    var t = ev.target;
    if (!t || !t.closest || !t.closest('#mb-root')) return;
    var el;
    if ((el = t.closest('#mb-save'))) { saveLead(); return; }
    if ((el = t.closest('[data-mb-remove]'))) { S.picked[el.getAttribute('data-mb-remove')] = false; draw(); return; }
    if ((el = t.closest('[data-mb-unwatch]'))) {
      adminWatch(el.getAttribute('data-mb-lead'), { remove: [el.getAttribute('data-mb-unwatch')] }); return;
    }
    if ((el = t.closest('[data-mb-add]'))) { S.adding = el.getAttribute('data-mb-add'); draw(); return; }
    if ((el = t.closest('[data-mb-add-cancel]'))) { S.adding = ''; draw(); return; }
    if ((el = t.closest('[data-mb-add-go]'))) {
      var pick = $('mb-add-pick');
      if (pick && pick.value) adminWatch(el.getAttribute('data-mb-add-go'), { add: [pick.value] });
      return;
    }
    if ((el = t.closest('[data-mb-open]'))) { fire('acl:assign-open', { buyer_email: el.getAttribute('data-mb-open') }); }
  }
  function onChange(ev) {
    var t = ev.target;
    if (!t || !t.closest || !t.closest('#mb-root')) return;
    if (t.hasAttribute('data-mb-pick')) {
      var e = t.getAttribute('data-mb-pick');
      if (t.checked === onList(e)) delete S.picked[e]; else S.picked[e] = t.checked;
      delete S.rowErr[e.toLowerCase()];
      draw();
    } else if (t.hasAttribute('data-mb-role')) {
      adminRole(t.getAttribute('data-mb-role'), t.value);
    }
  }
  function onInput(ev) {
    var t = ev.target;
    if (t && t.id === 'mb-search') { S.search = t.value; draw(); }
  }

  document.addEventListener('click', onClick);
  document.addEventListener('change', onChange);
  document.addEventListener('input', onInput);
  document.addEventListener('toggle', function (ev) {
    if (ev.target && ev.target.id === 'mb-root') S.open = ev.target.open;
  }, true);
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'visible') load();
  });
  document.addEventListener('acl:google-session-changed', function () {
    identityEpoch += 1;
    S.data = null;
    lastRole('');
    var body = $('mb-body'); if (body) body.replaceChildren();
    draw();
    load();
  });
  // another block (T4/T7) got 403 not_on_your_list: the list here is stale, read it again once
  document.addEventListener('acl:not-on-your-list', function () { load(); });
  document.addEventListener('acl:assignments-changed', function (ev) {
    refreshCounts((ev.detail || {}).buyer_emails);
  });
  // the account map can be replaced (#amap-slot): the new empty block is drawn again from what is known
  if (typeof MutationObserver === 'function' && document.body) {
    new MutationObserver(function () {
      var root = $('mb-root');
      if (root && !root.__mbDrawn) { if (S.loaded) draw(); else if (!S.current) load(); }   // first shown after a comparison
    }).observe(document.body, { childList: true, subtree: true });
  }

  window.__aclMyBuyers = {
    colorFor: colorFor, initial: initial, filterCompany: filterCompany, diff: diff,
    reread: load, state: S
  };
  if ($('mb-root')) load();
})();
