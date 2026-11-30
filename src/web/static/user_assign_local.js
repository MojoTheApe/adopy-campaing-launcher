/* ACL-3012: «Add accounts to my map» (машины без ключа владельца хаба). Check и Add говорят только с
   /api/user-assign/local-*: аккаунты попадают в карту этой машины и в страну на Home, хаб не вызывается.
   Разметка — _user_assign_local.html; обработчики делегированы на document (карта может перерисоваться). */
(function () {
  'use strict';
  var STATES = {
    found: 'Already in the map', add: 'Will be added', not_found: 'Not found', ambiguous: 'Several match',
    duplicate: 'Duplicate line', clash: 'Ad account clash'
  };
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
      else if (r.state === 'duplicate') extra = esc(r.account_name) + ' is already in this list';
      else if (r.state === 'add') extra = r.note ? esc(r.note) : '';
      else if (r.error) extra = esc(r.error);
      var label = r.state === 'add' ? (r.added ? 'Added to ' : 'Will be added to ') + (r.country || '')
        : r.state === 'not_found' ? 'Not found:' : (STATES[r.state] || r.state);
      return '<div class="ua-line ua-' + esc(r.state) + '"><span class="ua-in">' + esc(r.input) + '</span> '
        + '<b>' + esc(label) + '</b> <span class="amap-note">' + extra + '</span></div>';
    }).join('');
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
  async function refreshMap() {
    var slot = $('amap-slot'); if (!slot) return;
    try {
      var r = await fetch(mapUrl(), { credentials: 'same-origin' });
      if (!r.ok) return;
      var html = await r.text();
      var root = $('ual-root');
      var keep = root ? { open: root.open, text: ($('ual-text') || {}).value || '', res: ($('ual-results') || {}).innerHTML || '',
                          msg: ($('ual-msg') || {}).textContent || '' } : null;
      slot.innerHTML = html;
      if (keep && $('ual-root')) {
        $('ual-root').open = keep.open; $('ual-text').value = keep.text;
        $('ual-results').innerHTML = keep.res; $('ual-msg').textContent = keep.msg;
      }
      if (typeof window.amapWatchOpen === 'function') window.amapWatchOpen();
      if (typeof window.amapSearchApply === 'function') window.amapSearchApply();
    } catch (e) { /* карта обновится при следующем открытии страницы */ }
  }
  window.aclRefreshHomeMap = refreshMap;

  document.addEventListener('click', async function (e) {
    var t = e.target;
    var btn = t && t.closest && t.closest('#ual-check, #ual-add');
    if (!btn) return;
    var text = ($('ual-text') || {}).value || '';
    btn.disabled = true;
    try {
      if (btn.id === 'ual-check') {
        msg('Checking…');
        var d = await post('/api/user-assign/local-preview', { text: text });
        if (!d.ok) { msg(d.error || 'Could not check the lines.', true); return; }
        msg(''); render(d.results);
      } else {
        msg('Adding…');
        var s = await post('/api/user-assign/local-add', { text: text });
        if (!s.ok) { if (s.results) render(s.results); msg(s.error || 'Could not add.', true); return; }
        render(s.results);
        msg('Added ' + (s.added || []).length + ' to the map.');
        if ((s.added || []).length) await refreshMap();
      }
    } finally { btn.disabled = false; }
  });
})();
