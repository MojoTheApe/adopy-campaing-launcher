/* ACL-3012: «Add accounts to my map» (машины без ключа владельца хаба). Check и Add говорят только с
   /api/user-assign/local-*: аккаунты попадают в карту этой машины и в страну на Home.
   ACL-3245: сервер шлёт новые строки в хаб ключом юзера. Занятые другим байером не добавляются («Already at …»),
   не дошедшие до хаба помечены «Not in the hub yet». Ответ, который обогнало более позднее нажатие, не рисуется.
   Разметка — _user_assign_local.html; обработчики делегированы на document (карта может перерисоваться). */
(function () {
  'use strict';
  var STATES = {
    found: 'Already in the map', add: 'Will be added', not_found: 'Not found', ambiguous: 'Several match',
    duplicate: 'Duplicate line', clash: 'Ad account clash', taken: 'Not added:'
  };
  var ualSeq = 0;
  function $(id) { return document.getElementById(id); }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function msg(text, bad) {
    var el = $('ual-msg'); if (!el) return;
    el.textContent = text || ''; el.className = 'amap-msg' + (bad ? ' bad' : '');
  }
  async function post(url, body) {
    var r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin', body: JSON.stringify(body) });
    var d = null; try { d = await r.json(); } catch (e) {}
    return d || { ok: false, error: 'Unexpected answer (HTTP ' + r.status + ').' };
  }
  function render(results) {
    var box = $('ual-results'); if (!box) return;
    box.innerHTML = (results || []).map(function (r) {
      var extra = '';
      if (r.state === 'ambiguous') extra = esc((r.candidates || []).join(', '));
      else if (r.state === 'duplicate') extra = r.duplicate_of
      ? 'Same account as ' + esc(r.duplicate_of) : esc(r.account_name) + ' is already in this list';
      else if (r.state === 'add') {
        extra = r.note ? esc(r.note) : '';
        if (r.added && r.hub === 'pending') extra += (extra ? ' · ' : '') + 'Not in the hub yet';
        else if (r.added && (r.hub === 'refused' || r.hub === 'not_queued'))
          extra += (extra ? ' · ' : '') + 'Not in the hub: only on this computer';
      }
      else if (r.state === 'taken') extra = esc(r.error || 'Already at another buyer');
      else if (r.error) extra = esc(r.error);
      // ACL-3498: in Web a colleague may have the same account. It was added; this is only a note.
      if (r.shared_with) extra += (extra ? ' · ' : '') + esc('Added. ' + r.shared_with + ' works with it too.');
      var label = r.state === 'add' ? (r.added ? 'Added to ' : 'Will be added to ') + (r.country || '')
        : r.state === 'not_found' ? 'Not found:' : (STATES[r.state] || r.state);
      var ready = (r.state === 'add' && r.added) || r.state === 'found';
      return '<div class="ua-line ua-' + esc(r.state) + '"' + (ready ? ' data-ual-name="' + esc(r.account_name) + '"' : '')
        + '><span class="ua-in">' + esc(r.input) + '</span> '
        + '<b>' + esc(label) + '</b> <span class="amap-note">' + extra + '</span>'
        + (ready ? ' <span class="ual-ready"></span>' : '') + '</div>';
    }).join('');
  }

  /* ACL-3031: после Add каждый аккаунт сам готовится к запуску — профиль Multilogin по названию, кабинет изнутри
     профиля. Аккаунты идут по одному, друг за другом, один раз; беда одного видна только на его строке. */
  function lineFor(name) {
    var lines = document.querySelectorAll('#ual-results [data-ual-name]');
    for (var i = 0; i < lines.length; i++) if (lines[i].getAttribute('data-ual-name') === name) return lines[i];
    return null;
  }
  function mark(ok, text) {
    return '<span class="' + (ok ? 'amap-ml-ok' : 'amap-ml-off') + '">' + esc(text) + '</span>';
  }
  function paintReady(name, d) {
    var line = lineFor(name); if (!line) return;
    var slot = line.querySelector('.ual-ready'); if (!slot) return;
    if (!d || !d.ok) { slot.innerHTML = mark(false, (d && d.error) || 'Could not check this account.'); return; }
    var rd = d.readiness || {}, p = d.profile || {}, a = d.ad_account || {}, parts = [];
    if (rd.profile) parts.push(mark(true, 'Profile ✓'));
    else if (p.state === 'several') {
      parts.push(mark(false, 'Profile: ' + (p.error || 'several match')) + ' <select class="ual-pick" data-kind="profile_id">'
        + (p.candidates || []).map(function (c) {
          return '<option value="' + esc(c.profile_id) + '">' + esc(c.name + ' · ' + c.instance + ' · '
            + String(c.profile_id).slice(0, 8)) + '</option>';
        }).join('') + '</select> <button type="button" class="amap-btn ual-use">Use</button>');
    } else parts.push(mark(false, 'Profile: ' + (p.error || 'not linked')));
    if (rd.ad_account) parts.push(mark(true, 'Ad account ✓ ' + (rd.act || '')));
    else if (a.state === 'choose') {
      parts.push(mark(false, 'Ad account: ' + (a.error || 'pick one')) + ' <select class="ual-pick" data-kind="act">'
        + (a.choices || []).map(function (c) {
          return '<option value="' + esc(c.act) + '">' + esc((c.name ? c.name + ' · ' : '') + c.act) + '</option>';
        }).join('') + '</select> <button type="button" class="amap-btn ual-use">Use</button>');
    } else if (rd.profile || a.state) parts.push(mark(false, 'Ad account: ' + (a.error || 'not set')));
    else parts.push(mark(false, 'Ad account: waits for the profile'));
    parts.push(rd.page ? mark(true, 'Page ✓') : '<span class="amap-note">Page: ' + esc(d.page_note || 'not set') + '</span>');
    slot.innerHTML = parts.join(' · ') + (rd.ready ? ' ' + mark(true, '— ready to launch') : '');
  }
  async function prepareOne(name, choice) {
    var line = lineFor(name), slot = line && line.querySelector('.ual-ready');
    if (slot) slot.innerHTML = '<span class="amap-note">Checking the profile and the ad account…</span>';
    var d;
    try { d = await post('/api/user-assign/local-ready', { account_name: name, choice: choice || null }); }
    catch (e) { d = { ok: false, error: String(e && e.message || e) }; }
    paintReady(name, d);
    return d;
  }
  async function prepareAll() {
    var names = Array.prototype.map.call(document.querySelectorAll('#ual-results [data-ual-name]'),
      function (el) { return el.getAttribute('data-ual-name'); });
    for (var i = 0; i < names.length; i++) await prepareOne(names[i]);
    if (names.length) await refreshMap();
  }
  /* Home показывает новые аккаунты на месте, без перезагрузки: карта перечитывается с сервера и подменяет #amap-slot
     (тот же фрагмент /account-map, что отдаёт страница). Текст, результаты и «открыто» этого блока переносятся в новую
     разметку. */
  /* Тот же адрес, что у страницы сейчас: выбранный период и сравнение не сбрасываются (как в amapRefreshCountryLines). */
  function mapUrl() {
    var per = typeof window.amapPeriod === 'function' ? window.amapPeriod() : {};
    var cmp = window._amapCmp || {};
    var q = [];
    if (per.from) q.push('date_from=' + encodeURIComponent(per.from));
    if (per.to) q.push('date_to=' + encodeURIComponent(per.to));
    if (per.span) q.push('span=' + encodeURIComponent(per.span));
    if (cmp.mode && per.span !== 'all') {
      q.push('compare=' + encodeURIComponent(cmp.mode));
      if (cmp.mode === 'custom') {
        q.push('cmp_from=' + encodeURIComponent(cmp.from || ''));
        q.push('cmp_to=' + encodeURIComponent(cmp.to || cmp.from || ''));
      }
    }
    return '/account-map' + (q.length ? '?' + q.join('&') : '');
  }
  /* `skip` (ACL-3514): спрашивается перед самой заменой, вдруг человек начал вводить. Тогда же не ставится карта без
     отметки аккаунтов: Hub не ответил, и она пустая. Ответ: отметка новой карты, если она заменена. */
  async function refreshMap(skip) {
    var slot = $('amap-slot'); if (!slot) return false;
    try {
      var r = await fetch(mapUrl(), { credentials: 'same-origin' });
      if (!r.ok) return false;
      var html = await r.text();
      var drawn = r.headers && r.headers.get('X-Accounts-Revision');
      if (typeof skip === 'function' && (!drawn || skip())) return false;
      var root = $('ual-root');
      var keep = root ? { open: root.open, text: ($('ual-text') || {}).value || '', res: ($('ual-results') || {}).innerHTML || '',
                          msg: ($('ual-msg') || {}).textContent || '' } : null;
      slot.innerHTML = html;
      if (keep && $('ual-root')) {
        $('ual-root').open = keep.open; $('ual-text').value = keep.text;
        $('ual-results').innerHTML = keep.res; $('ual-msg').textContent = keep.msg;
      }
      paintOffer(offerSaid[0], offerSaid[1]);
      var avail = slot.querySelector('.amap-available');
      if (avail && typeof window.amapAvailApplyInactive === 'function') window.amapAvailApplyInactive(avail);
      if (typeof window.amapWatchOpen === 'function') window.amapWatchOpen();
      if (typeof window.amapSearchApply === 'function') window.amapSearchApply();
      // ACL-3554: новые блоки пришли без фильтра, кнопок Open и строк запусков — дорисовать их.
      if (typeof window.aovApply === 'function') window.aovApply();
      if (window.aclWarmHome) window.aclWarmHome.paint();
      document.dispatchEvent(new CustomEvent('acl:home-swapped'));
      return drawn || true;
    } catch (e) { /* карта обновится при следующем открытии страницы */ }
    return false;
  }
  window.aclRefreshHomeMap = refreshMap;

  async function usePick(btn) {
    var line = btn.closest('[data-ual-name]'), pick = line && btn.previousElementSibling;
    if (!line || !pick || !pick.value) return;
    var choice = {}; choice[pick.getAttribute('data-kind')] = pick.value;
    btn.disabled = true;
    var d = await prepareOne(line.getAttribute('data-ual-name'), choice);
    if (d && d.ok) await refreshMap();
  }

  /* ACL-3603: accounts left on this computer, until the person adds or dismisses them. */
  var offer = null, answering = false, offerSaid = ['', false];
  function paintOffer(text, bad) {
    var box = $('ual-offer'); if (!box) return;
    offerSaid = [text, bad];
    box.innerHTML = (offer ? '<p class="amap-note">' + esc(offer.text)
        + ' <button type="button" class="amap-btn" data-ual-offer="add">Add to my accounts</button>'
        + ' <button type="button" class="amap-btn" data-ual-offer="dismiss">Dismiss</button></p>' : '')
      + (text ? '<p class="amap-msg' + (bad ? ' bad' : '') + '">' + esc(text) + '</p>' : '');
  }
  async function answerOffer(btn) {
    if (answering || !offer) return;
    answering = true; btn.disabled = true;
    try {
      var d;
      try { d = await post('/api/user-assign/local-offered', { action: btn.getAttribute('data-ual-offer'), accounts: offer.accounts }); }
      catch (e) { d = { ok: false, error: 'Could not reach the dashboard. Try again.' }; }
      if (d.offer !== undefined) offer = d.offer;
      paintOffer(d.ok ? d.message || '' : d.error || 'Could not add the accounts. Try again.',
        !d.ok || ['taken', 'refused', 'later'].some(function (k) { return (d[k] || []).length; }));
      if ((d.added || []).length) await refreshMap();
    } finally { answering = false; btn.disabled = false; }
  }

  document.addEventListener('click', async function (e) {
    var t = e.target;
    var btn = t && t.closest && t.closest('#ual-check, #ual-add');
    if (!btn) {
      var use = t && t.closest && t.closest('#ual-results .ual-use');
      if (use) { await usePick(use); return; }
      var on = t && t.closest && t.closest('[data-ual-offer]');
      if (on) await answerOffer(on);
      return;
    }
    var text = ($('ual-text') || {}).value || '';
    var mine = ++ualSeq;
    // Пока идёт один запрос, второй не начинается: иначе ответ Add (с «Already at …») перекрыл бы Check.
    var both = [$('ual-check'), $('ual-add')].filter(Boolean);
    if (both.some(function (b) { return b.disabled; })) return;
    both.forEach(function (b) { b.disabled = true; });
    btn.disabled = true;
    try {
      if (btn.id === 'ual-check') {
        msg('Checking…');
        var d = await post('/api/user-assign/local-preview', { text: text });
        if (mine !== ualSeq) return;
        if (!d.ok) { msg(d.error || 'Could not check the lines.', true); return; }
        msg(''); render(d.results);
      } else {
        msg('Adding…');
        var s = await post('/api/user-assign/local-add', { text: text });
        if (mine !== ualSeq) {
          // Более позднее нажатие уже рисует блок; добавленное всё равно должно появиться на карте Home.
          if (s.ok && (s.added || []).length) await refreshMap();
          return;
        }
        if (!s.ok) { if (s.results) render(s.results); msg(s.error || 'Could not add.', true); return; }
        render(s.results);
        msg('Added ' + (s.added || []).length + ' to the map.' + (s.hub_message ? ' ' + s.hub_message : ''),
          !!s.hub_message);
        if ((s.added || []).length) await refreshMap();
        await prepareAll();
      }
    } finally { btn.disabled = false; both.forEach(function (b) { b.disabled = false; }); }
  });

  /* ACL-3245: что хаб окончательно ответил на строки, досланные синхронизацией, — один раз, при загрузке блока. */
  // A period comparison (compare= in the address) is view-only. Taking the notes removes them,
  // so it is a write: skip it there, as user_accounts_sync.js skips sync. The notes wait for an ordinary load.
  function readOnlyView() {
    try { return new URLSearchParams(location.search).has('compare'); } catch (e) { return false; }
  }
  async function showHubNotes() {
    if (!$('ual-msg') || readOnlyView()) return;
    var d;
    try { d = await post('/api/user-assign/local-hub-notes', {}); } catch (e) { return; }
    if (!d || !d.ok) return;
    if ((d.notes || []).length) { msg(d.notes.join(' '), true); if ($('ual-root')) $('ual-root').open = true; }
    offer = d.offer || null;
    paintOffer('', false);
  }
  window.ualShowHubNotes = showHubNotes;
  showHubNotes();

})();
