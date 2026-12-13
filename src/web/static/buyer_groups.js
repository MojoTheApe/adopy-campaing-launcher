/* ACL-3252 (T7 of ACL-3163): a team lead's watched buyers under each country on Home, variant 1 in both layouts.

   Expanded: inside each country block, «My accounts» (the existing own rows, moved as they are) and then one collapsible
   block per watched buyer, in the hub's order, with the existing 9-column grid (read-only: Open and a campaigns ▸).
   Compact: in each country row, the lane «Mine» (existing tiles) and then one collapsible lane per buyer.

   Data: one GET /api/buyer-groups/overview for the Home period (server proxy to T5's /v1/team/overview; the user key
   stays on the server). Read on page open, tab visible, a period change (the map is re-rendered), acl:watch-changed
   (T8 picker) and acl:assignments-changed (T4 add flow). No timers. A newer read always wins over an older answer.
   Buyers' rows never touch the local map: no route here writes anything except Open (POST /mlx-profile-open).

   Collapse state: acl.amap.buyers.open (Expanded) and acl.aov.buyers.open (Compact), {"<CC>|<email>": 1|0}, plus
   "<CC>|me" (Expanded only) and "<CC>|_empty" (the fold of more than FOLD_AT buyers without accounts). A buyer's group
   starts collapsed; «My accounts» starts open. Keys of buyers no longer on the list are pruned at render.
   The existing keys acl.aov.open / acl.amap.open are never read or written here.

   Search and the state filter (report.html `aov*`): buyer rows are `tr.aov-row` / `.aov-tile`, so they are counted and
   filtered with the own ones; report.html calls afterApply() so a match inside a collapsed group opens it while the search
   is on, without changing the remembered state. Placeholders («Add accounts») are neither rows nor tiles. */
(function () {
  'use strict';
  var EX_KEY = 'acl.amap.buyers.open', CO_KEY = 'acl.aov.buyers.open';
  var FOLD_AT = 5;                 // more empty buyers than this in a country fold into one line
  var STALE_H = 24;
  var NO_COUNTRY = '--';
  var UNAVAILABLE = "Buyers' accounts unavailable.";
  var NOT_ON_LIST = 'No longer on your list.';
  var NO_PROFILE = 'No Multilogin profile is linked to this account in the hub, so it cannot be opened from here.';
  var GLYPH = { active: '●', issue: '▲', dead: '✕', new: '✦', unknown: '?' };
  var LABEL = { active: 'Active', issue: 'Issue', dead: 'Dead', new: 'New', unknown: 'Unknown' };
  var COLORS = ['#3b6fd8', '#2f9e6e', '#c2552d', '#8a4fd0', '#b07d10', '#1f8fa3', '#c2407a', '#5f6b7a'];
  var S = { data: null, seq: 0, pending: 0, loaded: false, period: '', aov: null, camps: {}, campOpen: {}, msg: {},
            hadGroups: false };

  /* ── helpers ── */
  function lsGet(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (e) {} }
  function store(layout) { return layout === 'compact' ? CO_KEY : EX_KEY; }
  function states(layout) {
    try { var o = JSON.parse(lsGet(store(layout)) || '{}'); return o && typeof o === 'object' && !Array.isArray(o) ? o : {}; }
    catch (e) { return {}; }
  }
  function isOpen(layout, key) {
    var o = states(layout);
    if (Object.prototype.hasOwnProperty.call(o, key)) return !!o[key];
    return /\|me$/.test(key);                        // «My accounts» starts open, every other group collapsed
  }
  function setOpen(layout, key, v) { var o = states(layout); o[key] = v ? 1 : 0; lsSet(store(layout), JSON.stringify(o)); }
  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function num(v) { var n = Number(v); return isFinite(n) ? n : 0; }
  function money(v) { return '$' + Math.ceil(num(v)).toLocaleString('en-US'); }
  function per(a, b) { return num(b) > 0 ? money(num(a) / num(b)) : '—'; }
  function plural(n, one) { return n + ' ' + one + (n === 1 ? '' : 's'); }
  function colorFor(key) { var h = parseInt(String(key || '').slice(0, 8), 16); return COLORS[(isFinite(h) ? h : 0) % COLORS.length]; }
  /* the wording of read_ago (account_state.py) */
  function agoText(h) {
    var m = Math.max(0, Math.floor(h * 60));
    if (m < 1) return 'just now';
    if (m < 60) return m + 'm ago';
    return Math.floor(m / 60) + 'h ago';
  }
  function staleText(at) {
    var t = Date.parse(at || '');
    if (!isFinite(t)) return '';
    var h = (Date.now() - t) / 3600000;
    return h > STALE_H ? 'data from ' + agoText(h) : '';
  }
  function fire(name, detail) {
    var ev;
    try { ev = new CustomEvent(name, { detail: detail }); } catch (e) { ev = document.createEvent('CustomEvent'); ev.initCustomEvent(name, false, false, detail); }
    document.dispatchEvent(ev);
  }
  function period() {
    var p = window._amapPick || {};
    if (p.span === 'all' || !p.from) return { from: '', to: '' };
    return { from: p.from, to: p.to || p.from };
  }
  function ownSums() {
    var n = document.getElementById('bg-own');
    if (!n) return {};
    try { return JSON.parse(n.textContent || '{}') || {}; } catch (e) { return {}; }
  }
  function ccOf(key) { return String(key || '').trim().toUpperCase(); }
  function countryLabel(cc) { return cc === NO_COUNTRY ? 'No country' : cc; }

  /* ── reading ── */
  function done() { S.pending = Math.max(0, S.pending - 1); }
  function getJson(url) {
    return fetch(url, { credentials: 'same-origin', headers: { Accept: 'application/json' } }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) { return { status: r.status, data: d || {} }; });
    });
  }
  function load() {
    var seq = ++S.seq, p = period();
    S.pending++;
    var q = p.from ? '?from=' + encodeURIComponent(p.from) + '&to=' + encodeURIComponent(p.to) : '';
    return getJson('/api/buyer-groups/overview' + q).then(function (res) {
      return res.status === 200 ? res.data : { ok: false, reason: 'error', message: UNAVAILABLE, lead: false };
    }, function () {
      return { ok: false, reason: 'hub_down', message: UNAVAILABLE, lead: false };
    }).then(function (d) {
      if (seq !== S.seq) return;                      // an older answer: a newer read is already on its way
      if (d && d.ok) S.hadGroups = !!d.groups;
      if (d && d.reason === 'signed_out') S.hadGroups = false;
      S.data = d;
      S.loaded = true;
      S.period = p.from + '|' + p.to;
      render();
    }).then(done, function (e) { done(); throw e; });
  }

  /* ── rendering ── */
  function unrender() {
    Array.prototype.forEach.call(document.querySelectorAll('.bg-mine'), function (g) {
      var body = g.querySelector('.bg-body');
      while (body && body.firstChild) g.parentNode.insertBefore(body.firstChild, g);
    });
    Array.prototype.forEach.call(document.querySelectorAll('.bg-made'), function (n) { if (n.parentNode) n.parentNode.removeChild(n); });
    Array.prototype.forEach.call(document.querySelectorAll('[data-bg-orig]'), function (n) {
      n.textContent = n.getAttribute('data-bg-orig');
      n.removeAttribute('data-bg-orig');
    });
    Array.prototype.forEach.call(document.querySelectorAll('.bg-laned'), function (n) { n.classList.remove('bg-laned'); });
  }

  function setText(node, text) {
    if (!node.hasAttribute('data-bg-orig')) node.setAttribute('data-bg-orig', node.textContent);
    node.textContent = text;
  }

  function prune(buyers) {
    var keep = {};
    buyers.forEach(function (b) { keep[b.email] = 1; });
    ['expanded', 'compact'].forEach(function (layout) {
      var o = states(layout), changed = false;
      Object.keys(o).forEach(function (k) {
        var who = k.slice(k.indexOf('|') + 1);
        if (who !== 'me' && who !== '_empty' && !keep[who]) { delete o[k]; changed = true; }
      });
      if (changed) lsSet(store(layout), JSON.stringify(o));
    });
  }

  /* [{b, g}] for one country: every watched buyer in the hub's order; a buyer with no accounts here gets g = null
     (a placeholder), except in the no-country block. */
  function groupsFor(cc, country, buyers) {
    var real = {};
    ((country && country.buyers) || []).forEach(function (g) { real[g.buyer_email] = g; });
    return buyers.map(function (b) { return { b: b, g: real[b.email] || null }; })
      .filter(function (x) { return x.g || cc !== NO_COUNTRY; });
  }

  function groupShell(layout, key, cls, buyer) {
    var g = el('div', 'bg-group bg-made' + (cls ? ' ' + cls : ''));
    g.setAttribute('data-bg-key', key);
    if (buyer) g.setAttribute('data-bg-buyer', buyer);
    return g;
  }
  function header(g, parts, toggles) {
    var h = el(toggles ? 'button' : 'div', 'bg-gh' + (toggles ? '' : ' bg-static'));
    if (toggles) { h.type = 'button'; h.appendChild(el('span', 'bg-caret', '▸')); }
    parts.forEach(function (p) { h.appendChild(p); });
    if (toggles) { var c = el('span', 'bg-coll', 'collapsed'); h.appendChild(c); }
    g.appendChild(h);
    var body = el('div', 'bg-body');
    g.appendChild(body);
    return body;
  }
  function avatar(b) {
    var a = el('span', 'bg-av', (b.initial || (b.name || b.email || '?').charAt(0) || '?').toUpperCase());
    a.style.background = colorFor(b.color_key);
    a.setAttribute('aria-hidden', 'true');
    return a;
  }
  function paintOpen(g, open) {
    var h = g.querySelector(':scope > .bg-gh'), body = g.querySelector(':scope > .bg-body');
    if (body) body.hidden = !open;
    if (!h || h.classList.contains('bg-static')) return;
    h.setAttribute('aria-expanded', open ? 'true' : 'false');
    var c = h.querySelector('.bg-caret'), coll = h.querySelector('.bg-coll');
    if (c) c.textContent = open ? '▾' : '▸';
    if (coll) coll.hidden = open;
  }
  function placeholder(b, cc, origKey, tile) {
    var ph = el('button', 'bg-ph' + (tile ? ' bg-ph-tile' : ''), 'Add accounts');
    ph.type = 'button';
    ph.setAttribute('data-bg-add', b.email);
    ph.setAttribute('data-bg-country', origKey || cc);
    ph.title = 'Add accounts for ' + (b.name || b.email) + ' in ' + countryLabel(cc);
    return ph;
  }
  function openButton(a, buyer) {
    var btn = el('button', 'aov-btn bg-open', 'Open');
    btn.type = 'button';
    btn.setAttribute('data-bg-open', a.profile_id || '');
    btn.setAttribute('data-bg-folder', a.folder_id || '');
    btn.setAttribute('data-bg-instance', a.multilogin_instance || '');
    btn.setAttribute('data-bg-name', a.account_name || '');
    btn.setAttribute('data-bg-owner', buyer || '');
    if (!a.profile_id) { btn.disabled = true; btn.title = NO_PROFILE; } else btn.title = 'Open the profile of ' + a.account_name;
    return btn;
  }

  var HEADS = [['State', ''], ['Account', ''], ['Spend', 'num'], ['Leads', 'num'], ['CPL', 'num'], ['FTDs', 'num'], ['CPA', 'num'], ['Notes', ''], ['', 'aov-xh']];
  function table(rows, email) {
    var wrap = el('div', 'aov-scroll'), t = el('table', 'aov-table bg-table');
    var cg = el('colgroup');
    ['c1', '', 'c3', 'c4', 'c3', 'c6', 'c3', 'c10', 'cx'].forEach(function (c) { var col = el('col'); if (c) col.className = c; cg.appendChild(col); });
    t.appendChild(cg);
    var thead = el('thead'), tr = el('tr');
    HEADS.forEach(function (hd) { var th = el('th', hd[1], hd[0]); tr.appendChild(th); });
    thead.appendChild(tr);
    t.appendChild(thead);
    var tb = el('tbody');
    rows.forEach(function (a) { tb.appendChild(row(a, email)); });
    t.appendChild(tb);
    wrap.appendChild(t);
    return wrap;
  }
  function row(a, email) {
    var k = LABEL[a.state] ? a.state : 'unknown';
    var tr = el('tr', 'aov-row bg-row s-' + k);
    tr.setAttribute('data-state', k);
    tr.setAttribute('data-search', ((a.account_name || '') + ' ' + (a.ad_account_id || '')).toLowerCase());
    tr.setAttribute('data-bg-acc', a.account_name || '');
    tr.setAttribute('data-bg-owner', email);
    var st = el('td'), chip = el('span', 'aov-st ' + k);
    chip.appendChild(el('span', '', GLYPH[k])).setAttribute('aria-hidden', 'true');
    chip.appendChild(document.createTextNode(' ' + LABEL[k]));
    if (a.state_reason) chip.title = a.state_reason;
    st.appendChild(chip);
    if (a.state_reason) st.appendChild(el('small', 'aov-stline', a.state_reason));
    var stale = staleText(a.snapshot_at);
    if (stale) st.appendChild(el('small', 'aov-stline stale', stale));
    tr.appendChild(st);
    var accTd = el('td', 'acc amap-acc');
    accTd.title = (a.account_name || '') + (a.ad_account_id ? ' · ' + a.ad_account_id : '');
    var caret = el('button', 'bg-camp-btn', '▸');
    caret.type = 'button';
    caret.setAttribute('data-bg-camp', a.account_name || '');
    caret.setAttribute('aria-expanded', 'false');
    caret.setAttribute('aria-label', 'Campaigns of ' + (a.account_name || ''));
    accTd.appendChild(caret);
    var accrow = el('span', 'aov-accrow'), name = el('span', 'aov-acc');
    name.appendChild(el('span', 'aov-nm', a.account_name || ''));
    if (a.ad_account_id) name.appendChild(el('small', 'aov-act', a.ad_account_id));
    accrow.appendChild(name);
    var acts = el('span', 'aov-acts bg-acts');
    acts.appendChild(openButton(a, email));
    var m = el('small', 'bg-open-msg'); m.setAttribute('role', 'status'); m.setAttribute('aria-live', 'polite');
    acts.appendChild(m);
    accrow.appendChild(acts);
    accTd.appendChild(accrow);
    tr.appendChild(accTd);
    [money(a.spend), String(num(a.leads)), per(a.spend, a.leads), String(num(a.ftd)), per(a.spend, a.ftd)].forEach(function (v) {
      tr.appendChild(el('td', 'num', v));
    });
    tr.appendChild(el('td', 'aov-note empty'));
    tr.appendChild(el('td', 'aov-x-cell'));
    return tr;
  }

  function tile(a, b, cc) {
    var k = LABEL[a.state] ? a.state : 'unknown';
    var t = el('button', 'aov-tile bg-tile ' + k);
    t.type = 'button';
    t.setAttribute('aria-haspopup', 'dialog');
    var stale = staleText(a.snapshot_at);
    var data = { state: k, 'search-tile': ((a.account_name || '') + ' ' + (a.ad_account_id || '')).toLowerCase(),
      name: a.account_name || '', country: countryLabel(cc), label: LABEL[k], key: k, spend: money(a.spend),
      leads: String(num(a.leads)), cpl: per(a.spend, a.leads), ftd: String(num(a.ftd)), cpa: per(a.spend, a.ftd),
      why: a.state_reason || '', read: stale, 'bg-buyer': b.email, 'bg-buyer-name': b.name || b.email,
      'bg-profile': a.profile_id || '', 'bg-folder': a.folder_id || '', 'bg-instance': a.multilogin_instance || '' };
    Object.keys(data).forEach(function (n) { t.setAttribute('data-' + n, data[n]); });
    t.title = (a.account_name || '') + ' · ' + LABEL[k] + (a.state_reason ? ' · ' + a.state_reason : '') + ' · ' + (b.name || b.email);
    var n = el('span', 'n');
    n.appendChild(el('span', '', GLYPH[k])).setAttribute('aria-hidden', 'true');
    n.appendChild(document.createTextNode(' ' + String(a.account_name || '').replace('Facebook_', '')));
    t.appendChild(n);
    var v, w;
    if (k === 'active' || k === 'new') {
      v = money(a.spend) + ' · ' + num(a.leads) + ' leads';
      w = num(a.ftd) > 0 ? num(a.ftd) + ' FTD · CPA ' + per(a.spend, a.ftd) : 'CPL ' + per(a.spend, a.leads);
    } else {
      v = a.state_reason || (k === 'dead' ? 'disabled' : LABEL[k]);
      w = money(a.spend) + ' · ' + num(a.leads) + ' leads';
    }
    t.appendChild(el('span', 'v', v));
    t.appendChild(el('span', 'w' + (stale ? ' stale' : ''), stale || w));
    return t;
  }

  function buyerMeta(c, compact) {
    var s = num(c.accounts) + ' · ' + money(c.spend);
    return compact ? s : s + ' · ' + num(c.issue) + ' issue';
  }

  function buyerGroup(layout, cc, origKey, x) {
    var b = x.b, g = x.g, compact = layout === 'compact';
    var c = (g && g.counters) || { accounts: 0, spend: 0, issue: 0 };
    var grp = groupShell(layout, cc + '|' + b.email, (compact ? 'bg-lane' : '') + (g ? '' : ' bg-empty'), b.email);
    var body = header(grp, [avatar(b), el('b', 'bg-name', b.name || b.email), el('span', 'bg-meta', buyerMeta(c, compact))], true);
    if (compact) body.classList.add('bg-tiles');
    var rows = (g && g.accounts) || [];
    if (!rows.length) body.appendChild(placeholder(b, cc, origKey, compact));
    else if (compact) rows.forEach(function (a) { body.appendChild(tile(a, b, cc)); });
    else body.appendChild(table(rows, b.email));
    var msg = el('div', 'bg-msg', S.msg[b.email] || '');
    msg.setAttribute('role', 'status');
    body.appendChild(msg);
    paintOpen(grp, isOpen(layout, cc + '|' + b.email));
    return grp;
  }

  function buyerGroups(layout, cc, origKey, list) {
    var real = list.filter(function (x) { return x.g; }), empty = list.filter(function (x) { return !x.g; });
    var out = [];
    if (empty.length > FOLD_AT) {
      real.forEach(function (x) { out.push(buyerGroup(layout, cc, origKey, x)); });
      var fold = groupShell(layout, cc + '|_empty', 'bg-fold' + (layout === 'compact' ? ' bg-lane' : ''));
      var body = header(fold, [el('b', 'bg-name', '+' + empty.length + ' buyers without accounts here')], true);
      empty.forEach(function (x) { body.appendChild(buyerGroup(layout, cc, origKey, x)); });
      paintOpen(fold, isOpen(layout, cc + '|_empty'));
      out.push(fold);
    } else {
      list.forEach(function (x) { out.push(buyerGroup(layout, cc, origKey, x)); });
    }
    return out;
  }

  function sumOf(country) {
    var t = (country && country.totals) || {};
    return { accounts: num(t.accounts), active: num(t.active), issue: num(t.issue), spend: num(t.spend), leads: num(t.leads) };
  }

  function decorateExpanded(blk, cc, origKey, country, buyers) {
    var list = groupsFor(cc, country, buyers);
    if (!list.length) return;
    var bh = blk.querySelector(':scope > .aov-bh');
    var own = blk.querySelectorAll('tr.aov-row');
    var ownActive = 0, ownIssue = 0;
    Array.prototype.forEach.call(own, function (tr) {
      var s = tr.getAttribute('data-state');
      if (s === 'active') ownActive++;
      if (s === 'issue') ownIssue++;
    });
    var t = sumOf(country);
    if (bh) {
      var total = el('span', 'bg-total bg-made', plural(own.length + t.accounts, 'account') + ' · ' + (ownActive + t.active) +
        ' active · ' + (ownIssue + t.issue) + ' issue');
      var sp = bh.querySelector('.aov-sp');
      bh.insertBefore(total, sp || null);
    }
    var mine = groupShell('expanded', cc + '|me', 'bg-mine');
    var body = header(mine, [el('b', 'bg-name', 'My accounts'), el('span', 'bg-meta', String(own.length))], true);
    var kids = Array.prototype.slice.call(blk.childNodes).filter(function (n) { return n !== bh; });
    blk.appendChild(mine);
    kids.forEach(function (n) { body.appendChild(n); });
    if (!own.length && !body.querySelector('.aov-empty, .aov-warn')) body.appendChild(el('div', 'aov-empty bg-made', 'No accounts of yours in ' + countryLabel(cc) + '.'));
    paintOpen(mine, isOpen('expanded', cc + '|me'));
    buyerGroups('expanded', cc, origKey, list).forEach(function (g) { blk.appendChild(g); });
  }

  function decorateCompact(row, cc, origKey, country, buyers, own) {
    var list = groupsFor(cc, country, buyers);
    if (!list.length) return;
    var tiles = row.querySelector(':scope > .aov-tiles'), who = row.querySelector(':scope > .aov-who');
    if (!tiles) return;
    var ownTiles = tiles.querySelectorAll('.aov-tile');
    var ownActive = Array.prototype.filter.call(ownTiles, function (x) { return x.getAttribute('data-state') === 'active'; }).length;
    var t = sumOf(country), o = own[cc] || own[origKey] || { spend: 0, leads: 0 };
    if (who) {
      var smalls = who.querySelectorAll(':scope > small');
      var line = smalls[0], cash = who.querySelector(':scope > small.num');
      var activeText = (ownActive + t.active) + ' of ' + (ownTiles.length + t.accounts) + ' active';
      var cashText = money(num(o.spend) + t.spend) + ' · ' + (num(o.leads) + t.leads) + ' leads';
      if (line && line !== cash) setText(line, activeText); else who.insertBefore(el('small', 'bg-made', activeText), who.querySelector('button'));
      if (cash) setText(cash, cashText); else who.insertBefore(el('small', 'num bg-made', cashText), who.querySelector('button'));
    }
    tiles.classList.add('bg-laned');
    var mine = groupShell('compact', cc + '|me', 'bg-mine bg-lane');
    var me = el('span', 'bg-av bg-me', 'Me'); me.setAttribute('aria-hidden', 'true');
    var body = header(mine, [me, el('b', 'bg-name', 'Mine'), el('span', 'bg-meta', String(ownTiles.length))], false);
    body.classList.add('bg-tiles');
    var kids = Array.prototype.slice.call(tiles.childNodes);
    tiles.appendChild(mine);
    kids.forEach(function (n) { body.appendChild(n); });
    if (!ownTiles.length && !body.querySelector('.aov-empty')) body.appendChild(el('span', 'aov-empty bg-made', 'No accounts of yours here.'));
    buyerGroups('compact', cc, origKey, list).forEach(function (g) { tiles.appendChild(g); });
  }

  /* a country that only the hub knows: an empty own part, then the groups */
  function hubOnlyBlocks(ex, co, cc) {
    var blk = el('section', 'aov-block bg-made bg-hubonly');
    blk.setAttribute('data-aov-country', cc);
    var bh = el('div', 'aov-bh');
    bh.appendChild(el('b', '', countryLabel(cc)));
    bh.appendChild(el('span', 'aov-sp'));
    blk.appendChild(bh);
    var row = el('div', 'aov-crow bg-made bg-hubonly');
    row.setAttribute('data-aov-country', cc);
    var who = el('div', 'aov-who');
    who.appendChild(el('b', '', countryLabel(cc)));
    row.appendChild(who);
    row.appendChild(el('div', 'aov-tiles'));
    if (ex) ex.insertBefore(blk, ex.querySelector(':scope > .aov-empty'));
    if (co) co.appendChild(row);
    return [blk, row];
  }

  function render() {
    var aov = document.getElementById('aov');
    S.aov = aov;
    if (!aov) return;
    unrender();
    var d = S.data, quiet = document.getElementById('bg-quiet');
    /* The quiet line is for a known team lead only (the server knows the role, or this page had groups). A buyer, a
       machine without a key and an unknown role keep today's Home exactly. */
    var down = !!(d && d.ok === false && d.reason !== 'signed_out' && (d.lead === true || S.hadGroups));
    if (quiet) { quiet.hidden = !down; quiet.textContent = down ? (d.message || UNAVAILABLE) : ''; }
    var buyers = (d && d.buyers || []).filter(function (b) { return b && b.email; });
    if (d && d.ok && d.role === 'team_lead' && Array.isArray(d.buyers)) prune(buyers);
    if (d && d.ok && d.groups) {
      var countries = d.countries || {};
      var own = ownSums();
      Object.keys(S.msg).forEach(function (e) { if (!buyers.some(function (b) { return b.email === e; })) delete S.msg[e]; });
      var ex = document.getElementById('aov-expanded'), co = document.getElementById('aov-compact');
      var seen = {};
      Array.prototype.forEach.call(aov.querySelectorAll('.aov-block[data-aov-country]'), function (blk) {
        var key = blk.getAttribute('data-aov-country'), cc = ccOf(key);
        seen[cc] = true;
        decorateExpanded(blk, cc, key, countries[cc], buyers);
      });
      Array.prototype.forEach.call(aov.querySelectorAll('.aov-crow[data-aov-country]'), function (row) {
        var key = row.getAttribute('data-aov-country'), cc = ccOf(key);
        seen[cc] = true;
        decorateCompact(row, cc, key, countries[cc], buyers, own);
      });
      Object.keys(countries).filter(function (cc) { return !seen[cc]; })
        .sort(function (a, b) { return (a === NO_COUNTRY) - (b === NO_COUNTRY) || (a < b ? -1 : a > b ? 1 : 0); })
        .forEach(function (cc) {
          var pair = hubOnlyBlocks(ex, co, cc);
          decorateExpanded(pair[0], cc, cc, countries[cc], buyers);
          decorateCompact(pair[1], cc, cc, countries[cc], buyers, own);
        });
      reopenCampaigns();
    }
    if (typeof window.aovApply === 'function') window.aovApply(); else afterApply(window.__aov || { filter: 'all', words: [] });
  }

  /* called by report.html apply(): groups with a match open while the search or filter is on */
  function afterApply(st) {
    var searching = !!st && (st.filter !== 'all' || (st.words || []).length > 0);
    Array.prototype.forEach.call(document.querySelectorAll('#aov [data-bg-key]'), function (g) {
      var layout = g.closest('#aov-compact') ? 'compact' : 'expanded';
      var key = g.getAttribute('data-bg-key');
      var stored = g.querySelector(':scope > .bg-gh.bg-static') ? true : isOpen(layout, key);
      if (!searching) { g.hidden = false; paintOpen(g, stored); return; }
      var hits = layout === 'compact'
        ? g.querySelectorAll('.aov-tile:not([hidden]):not(.dim)').length
        : g.querySelectorAll('tr.aov-row:not([hidden])').length;
      g.hidden = hits === 0;
      paintOpen(g, hits > 0 ? true : stored);
    });
    Array.prototype.forEach.call(document.querySelectorAll('#aov tr.bg-camp-row'), function (tr) {
      var prev = tr.previousElementSibling;
      tr.hidden = !!(prev && prev.hidden);
    });
  }

  /* ── campaigns (one load per buyer) ── */
  function campaigns(email) {
    if (!S.camps[email]) {
      S.pending++;
      S.camps[email] = getJson('/api/buyer-groups/campaigns?user_email=' + encodeURIComponent(email)).then(function (res) {
        done();
        if (res.status !== 200) delete S.camps[email];
        return res;
      }, function () { done(); delete S.camps[email]; return { status: 0, data: {} }; });
    }
    return S.camps[email];
  }
  function fillCampaigns(box, res, account) {
    box.textContent = '';
    if (res.status !== 200) {
      box.textContent = res.status === 403 ? NOT_ON_LIST : ((res.data && res.data.message) || 'Campaigns could not be read from the hub.');
      return;
    }
    var mine = (res.data.campaigns || []).filter(function (c) { return String(c.account_name || '').toLowerCase() === account.toLowerCase(); });
    if (!mine.length) { box.textContent = 'No published campaigns in the last 14 days.'; return; }
    var ul = el('ul', 'bg-camp-list');
    mine.forEach(function (c) {
      var li = el('li');
      li.appendChild(el('b', '', c.campaign || ''));
      li.appendChild(document.createTextNode(' · ' + (c.outcome || '') + (c.finished_at ? ' · ' + String(c.finished_at).slice(0, 10) : '')));
      ul.appendChild(li);
    });
    box.appendChild(ul);
  }
  function showCampaigns(tr, open) {
    var email = tr.getAttribute('data-bg-owner'), account = tr.getAttribute('data-bg-acc');
    var btn = tr.querySelector('[data-bg-camp]'), next = tr.nextElementSibling;
    var id = email + '|' + account;
    if (next && next.classList.contains('bg-camp-row')) next.parentNode.removeChild(next);
    if (btn) { btn.setAttribute('aria-expanded', open ? 'true' : 'false'); btn.textContent = open ? '▾' : '▸'; }
    if (!open) { delete S.campOpen[id]; return; }
    S.campOpen[id] = 1;
    var cr = el('tr', 'bg-camp-row'), td = el('td');
    td.colSpan = 9;
    var box = el('div', 'bg-camps', 'Loading campaigns…');
    td.appendChild(box);
    cr.appendChild(td);
    tr.parentNode.insertBefore(cr, tr.nextSibling);
    campaigns(email).then(function (res) {
      fillCampaigns(box, res, account);
      if (res.status === 403) {
        delete S.campOpen[id];                        // a redraw must not ask again: one re-read per 403, no loop
        S.msg[email] = NOT_ON_LIST;
        Array.prototype.forEach.call(document.querySelectorAll('[data-bg-buyer="' + email.replace(/"/g, '') + '"] > .bg-body > .bg-msg'),
          function (m) { m.textContent = NOT_ON_LIST; });
        load();
      }
    });
  }
  function reopenCampaigns() {
    Array.prototype.forEach.call(document.querySelectorAll('#aov-expanded tr.bg-row'), function (tr) {
      if (S.campOpen[tr.getAttribute('data-bg-owner') + '|' + tr.getAttribute('data-bg-acc')]) showCampaigns(tr, true);
    });
  }

  /* ── Open ── */
  function openProfile(btn) {
    if (btn.disabled || btn.getAttribute('data-bg-busy')) return;
    var msg = btn.parentNode.querySelector('.bg-open-msg');
    btn.setAttribute('data-bg-busy', '1');
    btn.disabled = true;
    if (msg) msg.textContent = 'Opening…';
    var body = new URLSearchParams();
    body.append('profile_id', btn.getAttribute('data-bg-open'));
    body.append('folder_id', btn.getAttribute('data-bg-folder') || '');
    body.append('instance', btn.getAttribute('data-bg-instance') || 'A');
    body.append('name', btn.getAttribute('data-bg-name') || '');
    fetch('/mlx-profile-open', { method: 'POST', body: body, credentials: 'same-origin' }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        var ok = r.ok && d && d.ok;
        if (msg) msg.textContent = (d && d.message) || (ok ? 'Opened.' : 'Could not open this profile.');
      });
    }, function () {
      if (msg) msg.textContent = 'The dashboard did not answer.';
    }).then(function () { btn.removeAttribute('data-bg-busy'); btn.disabled = false; });
  }

  /* the Compact popover of a buyer tile (report.html openPop): Open only, no own-account actions */
  function popActions(p, t) {
    var d = t.dataset;
    p.appendChild(el('div', 'sub bg-pop-who', 'Buyer: ' + (d.bgBuyerName || d.bgBuyer)));
    var wrap = el('span', 'aov-acts bg-acts');
    var btn = openButton({ profile_id: d.bgProfile, folder_id: d.bgFolder, multilogin_instance: d.bgInstance, account_name: d.name }, d.bgBuyer);
    btn.textContent = 'Open profile';
    wrap.appendChild(btn);
    var m = el('small', 'bg-open-msg'); m.setAttribute('role', 'status'); m.setAttribute('aria-live', 'polite');
    wrap.appendChild(m);
    p.appendChild(wrap);
    return btn;
  }

  /* ── events ── */
  document.addEventListener('click', function (e) {
    var t = e.target && e.target.closest ? e.target : e.target && e.target.parentNode;
    if (!t || !t.closest) return;
    var b;
    if ((b = t.closest('[data-bg-open]'))) { e.preventDefault(); openProfile(b); return; }
    if ((b = t.closest('[data-bg-add]'))) {
      fire('acl:assign-open', { buyer_email: b.getAttribute('data-bg-add'), country: b.getAttribute('data-bg-country') });
      return;
    }
    if ((b = t.closest('[data-bg-camp]'))) {
      var tr = b.closest('tr');
      if (tr) showCampaigns(tr, b.getAttribute('aria-expanded') !== 'true');
      return;
    }
    var h = t.closest('button.bg-gh');
    if (h && h.parentNode && h.parentNode.hasAttribute('data-bg-key')) {
      var g = h.parentNode, layout = g.closest('#aov-compact') ? 'compact' : 'expanded', key = g.getAttribute('data-bg-key');
      var body = g.querySelector(':scope > .bg-body');
      var now = !(body && !body.hidden);
      setOpen(layout, key, now);
      paintOpen(g, now);
    }
  });
  document.addEventListener('visibilitychange', function () { if (document.visibilityState === 'visible') load(); });
  document.addEventListener('acl:watch-changed', function () { load(); });
  document.addEventListener('acl:assignments-changed', function () { load(); });

  /* The map is re-rendered on a period change (#amap-slot is replaced): draw again, and read again for a new period. */
  function swapped() {
    var aov = document.getElementById('aov');
    if (!aov || aov === S.aov) return;
    var p = period();
    if (S.loaded && p.from + '|' + p.to === S.period) render(); else { S.aov = aov; load(); }
  }
  if (window.MutationObserver) {
    var queued = false;
    new MutationObserver(function () {
      if (queued) return;
      queued = true;
      setTimeout(function () { queued = false; swapped(); }, 0);
    }).observe(document.documentElement, { childList: true, subtree: true });
  }

  window.aclBuyerGroups = {
    afterApply: afterApply, popActions: popActions, reread: load,
    idle: function () { return S.loaded && S.pending === 0; },
    _helpers: { money: money, per: per, agoText: agoText, colorFor: colorFor }
  };
  function start() { S.aov = document.getElementById('aov'); if (S.aov) load(); }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})();
