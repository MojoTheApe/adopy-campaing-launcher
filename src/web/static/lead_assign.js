/* ACL-3251 (T4 of ACL-3163): a team lead adds, removes and transfers accounts for the buyers on his list; an admin
   (or the owner key) does it for anyone. Markup: _lead_assign.html. The page talks only to /api/lead-assign/*; the
   dashboard talks to the hub with this machine's key, and the hub's canManage decides.

   Events:
   - in:  acl:assign-open {buyer_email, country?} — open the block for that person, target locked. With a country
          (T7's «Add accounts» placeholder) lines without their own country go to it; without one (the admin
          table's «Открыть») it shows that person's accounts with Remove and «Передать…».
   - out: acl:assignments-changed {buyer_emails} after any successful add, remove or transfer (T7 re-reads).
   - out: acl:not-on-your-list {buyer_email} when the hub says a person is no longer on the lead's list (T8 re-reads
          its list); this block re-reads its own person list once. Nothing is retried.
   No timers: reads happen on page load, on opening the block and when the tab comes back. */
(function () {
  'use strict';
  if (window.__aclLeadAssign) return;

  var S = { role: '', me: '', targets: [], target: '', lock: null, accounts: null, busy: false, loaded: false };

  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function msg(text, bad) {
    var el = $('la-msg'); if (!el) return;
    el.textContent = text || ''; el.className = 'amap-msg' + (bad ? ' bad' : '');
  }
  function fire(name, detail) {
    try { document.dispatchEvent(new CustomEvent(name, { detail: detail })); } catch (e) { /* old engine */ }
  }
  /* Never throws: a dashboard that does not answer is an ordinary {ok:false} with a message, so every caller shows
     it and re-enables its button through the same path. */
  async function call(method, url, body) {
    var opt = { method: method, credentials: 'same-origin', headers: {} };
    if (body !== undefined) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
    var r, d = null;
    try { r = await fetch(url, opt); } catch (e) {
      return { status: 0, data: { ok: false, reason: 'dashboard', message: 'Could not reach this dashboard.' } };
    }
    try { d = await r.json(); } catch (e) { /* not JSON */ }
    return { status: r.status, data: d || { ok: false, message: 'Unexpected answer (HTTP ' + r.status + ').' } };
  }
  function nameOf(email) {
    for (var i = 0; i < S.targets.length; i++) if (S.targets[i].email === email) return S.targets[i].name;
    return email;
  }
  function changed(emails) {
    var list = (emails || []).filter(Boolean);
    if (list.length) fire('acl:assignments-changed', { buyer_emails: list });
  }
  /* The hub refused a person who is not (any more) on the lead's list: say so, let T8 re-read, re-read ours once. */
  function offList(d, email, also) {
    msg(d.message || ((email || 'This buyer') + ' is no longer on your list.'), true);
    fire('acl:not-on-your-list', { buyer_email: email || '', buyer_emails: [email].concat(also || []).filter(Boolean) });
    readState(true);
  }

  function drawTargets() {
    var sel = $('la-target'); if (!sel) return;
    var opts = S.targets.slice();
    if (S.target && !opts.some(function (t) { return t.email === S.target; })) opts.unshift({ email: S.target, name: S.target });
    sel.innerHTML = '<option value="">Choose a person…</option>' + opts.map(function (t) {
      return '<option value="' + esc(t.email) + '"' + (t.email === S.target ? ' selected' : '') + '>'
        + esc(t.self ? 'Me (' + t.email + ')' : t.name + (t.name !== t.email ? ' · ' + t.email : '')) + '</option>';
    }).join('');
    sel.disabled = !!S.lock;
    var lock = $('la-lock'), unlock = $('la-unlock'), country = $('la-country');
    if (lock) { lock.hidden = !S.lock; lock.textContent = S.lock ? 'Fixed: ' + nameOf(S.lock.email) : ''; }
    if (unlock) unlock.hidden = !S.lock;
    if (country) country.textContent = S.lock && S.lock.country ? 'Lines without a country go to ' + S.lock.country + '.' : '';
  }

  function others() {
    return S.targets.filter(function (t) { return t.email !== S.target; });
  }
  function drawAccounts() {
    var box = $('la-list'); if (!box) return;
    if (!S.target || !S.accounts) { box.innerHTML = ''; return; }
    if (!S.accounts.length) { box.innerHTML = '<div class="la-row la-head">No active accounts on the hub.</div>'; return; }
    var moveTo = others();
    box.innerHTML = '<div class="la-row la-head">' + esc(nameOf(S.target)) + ' · ' + S.accounts.length + ' active</div>'
      + S.accounts.map(function (a) {
        var pick = a.moving ? '<select class="la-sel" data-la-move-to="' + esc(a.account_name) + '">'
          + '<option value="">To…</option>' + moveTo.map(function (t) {
            return '<option value="' + esc(t.email) + '">' + esc(t.self ? 'Me' : t.name) + '</option>';
          }).join('') + '</select>' : '';
        return '<div class="la-row" data-la-account="' + esc(a.account_name) + '"><span class="la-name">'
          + esc(a.account_name) + (a.country ? ' <small>' + esc(a.country) + '</small>' : '') + '</span>'
          + (moveTo.length && !a.gone ? '<button type="button" class="amap-btn" data-la-transfer="' + esc(a.account_name) + '">Передать…</button>' : '')
          + (a.gone ? '' : pick)
          + (a.gone ? '' : '<button type="button" class="amap-btn danger" data-la-remove="' + esc(a.account_name) + '">Remove</button>')
          + (a.error ? '<span class="la-err">' + esc(a.error) + '</span>' : '') + '</div>';
      }).join('');
  }

  function drawResults(results) {
    var box = $('la-results'); if (!box) return;
    box.innerHTML = (results || []).map(function (r, i) {
      var text;
      if (r.state === 'taken') {
        text = r.now_at ? 'at ' + esc(r.now_at) + ' → move to ' + esc(nameOf(S.target)) : 'at another buyer';
        if (r.from_email && r.now_at) {
          text += ' <button type="button" class="amap-btn" data-la-take="' + i + '">Move here</button>';
        }
        if (r.error) text += '<span class="la-err">' + esc(r.error) + '</span>';
        else if (r.moved) text = '<span class="la-ok">moved here</span>';
      } else if (r.sent) text = '<span class="la-ok">assigned</span>' + (r.country ? ' <small>' + esc(r.country) + '</small>' : '');
      else if (r.state === 'found' || r.state === 'add') text = 'not sent';
      else text = esc(r.error || (r.state === 'ambiguous' ? 'Several match: ' + (r.candidates || []).join(', ')
        : r.state === 'duplicate' ? 'Duplicate line' : 'Not found'));
      return '<div class="la-row"><span class="la-name">' + esc(r.account_name || r.input) + '</span> ' + text + '</div>';
    }).join('');
    S.results = results || [];
  }

  async function readAccounts() {
    S.accounts = null; drawAccounts();
    if (!S.target) return;
    var who = S.target;
    var res = await call('GET', '/api/lead-assign/accounts?user_email=' + encodeURIComponent(who));
    if (who !== S.target) return;           // the person changed while this was loading
    var d = res.data;
    if (d.reason === 'not_on_your_list') { S.accounts = []; drawAccounts(); offList(d, who); return; }
    if (!d.ok) { S.accounts = null; drawAccounts(); msg(d.message || 'Could not read the accounts.', true); return; }
    S.accounts = d.accounts || []; drawAccounts();
  }

  /* One read of the person list. `quiet` keeps the current message (used after a not_on_your_list). */
  async function readState(quiet) {
    var res = await call('GET', '/api/lead-assign/state');
    var d = res.data, root = $('la-root');
    S.loaded = true;
    S.failed = !d.ok && res.status !== 403 && d.reason !== 'signed_out';
    if (res.status === 403 || d.role === 'buyer') {
      if (root && root.parentNode) root.parentNode.removeChild(root);
      return;
    }
    if (!d.ok) {
      if (d.reason === 'signed_out' && !S.role) return d;   // never signed in here: stay hidden
      if (!quiet) msg(d.message || 'Could not read the list.', true);
      return d;
    }
    S.role = d.role; S.me = d.me || ''; S.targets = d.targets || [];
    if (root) root.hidden = false;
    var title = $('la-title'), note = $('la-note');
    if (title) title.textContent = d.role === 'team_lead' ? 'Accounts of my buyers' : 'Accounts of a person';
    if (note) note.textContent = d.role === 'team_lead' ? 'you and ' + Math.max(0, S.targets.length - 1) + ' on your list'
      : 'anyone in the company';
    drawTargets(); drawAccounts();
    return d;
  }

  async function sendLines() {
    if (!S.target) { msg('Choose a person first.', true); return; }
    var text = ($('la-text') || {}).value || '';
    if (!text.trim()) { msg('Paste at least one account.', true); return; }
    var who = S.target, btn = $('la-send');
    if (btn) btn.disabled = true;
    msg('Sending…');
    try {
      var res = await call('POST', '/api/lead-assign/send',
        { target: who, text: text, country: S.lock && S.lock.email === who ? (S.lock.country || '') : '' });
      var d = res.data;
      if (d.results) drawResults(d.results);
      if (d.reason === 'not_on_your_list') { offList(d, who); return; }
      if (!d.ok) { msg(d.message || 'Could not assign.', true); return; }
      var taken = (d.results || []).filter(function (r) { return r.state === 'taken'; }).length;
      var n = (d.assigned || []).length;
      msg('Assigned ' + n + ' to ' + nameOf(who) + '.'
        + (taken ? ' ' + taken + ' already at another person — see the rows.' : ''), !n);
      changed(d.changed);
      if ((d.assigned || []).length) readAccounts();
    } finally { if (btn) btn.disabled = false; }
  }

  async function transfer(name, from, to, onRow) {
    var res = await call('POST', '/api/lead-assign/transfer', { account_name: name, from_email: from, to_email: to });
    var d = res.data;
    if (d.reason === 'not_on_your_list') { offList(d, to, [from]); return false; }
    if (!d.ok) { onRow(d.message || 'Could not move the account.'); return d.reason === 'moved' ? 'moved' : false; }
    msg('Moved ' + name + ' from ' + nameOf(from) + ' to ' + nameOf(to) + '.');
    changed(d.changed);
    return true;
  }

  async function onClick(e) {
    var t = e.target, el;
    if (!t || !t.closest || S.busy) return;
    if (t.closest('#la-send')) { sendLines(); return; }
    if (t.closest('#la-unlock')) { S.lock = null; drawTargets(); msg(''); return; }
    if ((el = t.closest('[data-la-transfer]'))) {
      var n = el.getAttribute('data-la-transfer');
      (S.accounts || []).forEach(function (a) { a.moving = a.account_name === n ? !a.moving : false; });
      drawAccounts();
      return;
    }
    if ((el = t.closest('[data-la-remove]'))) {
      var name = el.getAttribute('data-la-remove'), who = S.target;
      S.busy = true; el.disabled = true;
      try {
        var res = await call('POST', '/api/lead-assign/remove', { user_email: who, account_names: [name] });
        var d = res.data;
        if (d.reason === 'not_on_your_list') { offList(d, who); return; }
        if (!d.ok) { rowError(name, d.message || 'Could not remove.'); return; }
        msg('Removed ' + name + ' from ' + nameOf(who) + '.');
        changed(d.changed);
        readAccounts();
      } finally { S.busy = false; }
      return;
    }
    if ((el = t.closest('[data-la-take]'))) {
      var r = (S.results || [])[+el.getAttribute('data-la-take')];
      if (!r) return;
      S.busy = true; el.disabled = true;
      try {
        var ok = await transfer(r.account_name, r.from_email, S.target, function (text) { r.error = text; });
        if (ok === true) { r.moved = true; r.error = ''; readAccounts(); }
        drawResults(S.results);
      } finally { S.busy = false; }
    }
  }
  function rowError(name, text, gone) {
    (S.accounts || []).forEach(function (a) {
      if (a.account_name !== name) return;
      if (text !== null) a.error = text;
      if (gone) { a.gone = true; a.moving = false; }
    });
    drawAccounts();
  }

  async function onChange(e) {
    var t = e.target;
    if (!t) return;
    if (t.id === 'la-target') {
      S.target = t.value; S.lock = null; drawResults([]); msg(''); drawTargets(); readAccounts();
      return;
    }
    var name = t.getAttribute && t.getAttribute('data-la-move-to');
    if (name && t.value && !S.busy) {
      var to = t.value, from = S.target;
      S.busy = true; t.disabled = true;
      try {
        var ok = await transfer(name, from, to, function (text) { rowError(name, text); });
        if (ok === true) readAccounts();
        // 409 moved: the account already left this person. The row stays with the reason and without buttons
        // (nothing else changes); the next read of this person drops it.
        else if (ok === 'moved') rowError(name, null, true);
      } finally { S.busy = false; }
    }
  }

  /* acl:assign-open {buyer_email, country?}: open this block for that person, target fixed to them. A person not on
     the lead's list is still shown: the hub's 403 is what the lead sees, and nothing is written. */
  async function onOpen(ev) {
    var det = (ev && ev.detail) || {};
    var email = String(det.buyer_email || '').trim().toLowerCase();
    if (!email) return;
    var d = (!S.loaded || !S.role) ? await readState() : null;
    var root = $('la-root');
    if (root && root.hidden && S.failed) {
      // The hub or the dashboard did not answer: whoever asked to open us must see why, not a dead click.
      root.hidden = false; root.open = true;
      msg((d && d.message) || 'Could not read the list.', true);
      return;
    }
    if (!root || root.hidden) return;              // a buyer, or signed out: nothing to open
    S.target = email; S.lock = { email: email, country: String(det.country || '').trim() };
    root.open = true;
    drawTargets(); drawResults([]); msg('');
    var box = $('la-text'); if (box && S.lock.country) box.focus();
    try { root.scrollIntoView({ block: 'nearest' }); } catch (e) { /* old engine */ }
    readAccounts();
  }

  document.addEventListener('click', onClick);
  document.addEventListener('change', onChange);
  document.addEventListener('acl:assign-open', onOpen);
  document.addEventListener('toggle', function (ev) {
    if (ev.target && ev.target.id === 'la-root' && ev.target.open && S.role) readState(true);
  }, true);
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'visible' && (S.role || S.failed)) readState(true);
  });

  window.__aclLeadAssign = { state: S, read: readState };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', function () { readState(); });
  else readState();
})();
