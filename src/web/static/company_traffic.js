/* ACL-3554: Home — «Company traffic» (top) and the launches inside «My campaigns» (below).

   One answer of /api/company-traffic is loaded; market, teams, buyers, tiles, advice buttons and List/Board/Compact
   filter it here. ACL-3627: the viewer's own accounts and their states come from the account map (the JSON island
   #ct-own-accounts in _account_map.html), other buyers' accounts without spend from the answer.
   The account map below is filled from the viewer's own rows only and never follows the top filters.
   Names come from people: every one goes through esc().

   Actions (ACL-3555): every launch row and card has <div class="ct-actions" data-account data-adset data-country
   data-mine data-advice>. window.aclCompanyTraffic.setActions(function (box, row) {...}) fills them, now and after
   every redraw. Without it the boxes stay empty. */
(function () {
  'use strict';
  var ADVICE = [['raise', 'Raise'], ['stop', 'Stop'], ['check', 'Check']];
  var STATES = [['active', 'Active'], ['issue', 'Issue'], ['dead', 'Dead'], ['nospend', 'No spend'], ['new', 'New'], ['unknown', 'Unknown']];
  var RARE = ['new', 'unknown'];        // their «My accounts» buttons stand only when there is such an account
  var CARDS = 50;                       // cards a Board column shows before "Show more"
  var ROWS = 25;                        // accounts of a country, campaigns of an account before «Show N more»
  var AT_ONCE = 60, PORTION = 100;      // table rows drawn with the click and then per idle step (ACL-3596)

  var S = {
    data: null, error: '', seq: 0,
    market: 'All', teams: new Set(), picked: new Set(), advice: '', view: 'list', popup: '',
    open: new Set(), openSet: false, allClosed: savedClosed(), flipped: new Set(), more: {}, fill: null,
    openAccounts: new Set(), shut: new Set(), later: [], pending: 0,
    own: '', accounts: [], island: null, ownMap: { available: true, items: [] },
    why: new Set()                      // campaigns whose Check reason is open (ACL-3627)
  };

  /* My campaigns: `allClosed` is the last Expand all / Collapse all, kept in this browser; `flipped` holds the
     accounts opened or closed one by one since then. */
  function savedClosed() { try { return localStorage.getItem('acl.home.campaigns') === 'closed'; } catch (e) { return false; } }
  function isClosed(id) { return S.allClosed !== S.flipped.has(id); }

  function foldAll(closed) {
    S.allClosed = closed;
    S.flipped.clear();
    try { localStorage.setItem('acl.home.campaigns', closed ? 'closed' : 'open'); } catch (e) { /* no storage */ }
    // Collapse all also closes the lists opened with «Ads». Expand all leaves them: opening one asks Meta to read it.
    if (closed) document.querySelectorAll('#aov .hc').forEach(function (host) { if (host._hc) host._hc.closeAccounts(); });
    mine();
  }

  function root() { return document.getElementById('ct-root'); }
  function body() { return document.getElementById('ct-body'); }
  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function fold(v) { return String(v || '').trim().toLowerCase(); }

  /* -- numbers ------------------------------------------------------------- */

  function money(n, cur) {
    if (n == null || !isFinite(n)) return '—';
    n = (n < 0 ? Math.round(n) : Math.ceil(n - 1e-6)) || 0;        // || 0: never "-0"
    var s = Math.abs(n).toLocaleString('en-US'), sign = n < 0 ? '-' : '';
    return sign + (!cur || cur === 'USD' ? '$' : esc(cur) + ' ') + s;
  }
  /* Money of different currencies is never added up: spend and net null. */
  function sum(rows) {
    var t = { spend: 0, leads: 0, ftds: 0, net: 0, cur: '' };
    rows.forEach(function (r) {
      if (!t.cur) t.cur = r.currency; else if (t.cur !== r.currency) t.mixed = true;
      t.spend += r.spend; t.leads += r.leads; t.ftds += r.ftds; t.net += r.net;
    });
    if (t.mixed) t.spend = t.net = null;
    return t;
  }
  function per(t, n) { return t.spend > 0 && n > 0 ? money(t.spend / n, t.cur) : '—'; }
  function cr(t) { return t.leads > 0 ? (t.ftds / t.leads * 100).toFixed(1) + '%' : '—'; }
  /* Player value: net deposit per FTD. */
  function playerValue(t) { return t.net != null && t.ftds > 0 ? money(t.net / t.ftds, t.cur) : '—'; }
  /* The sums of the listed campaigns and of the stopped ones (`late`). Net of another currency is not added up. */
  function sumAll(rows, late) {
    var t = sum(rows);
    (late || []).forEach(function (r) {
      t.leads += r.leads;
      if (!r.net) return;
      if (!t.cur) t.cur = r.currency;                              // only stopped ones here
      t.net = t.net == null || r.currency !== t.cur ? null : t.net + r.net;
    });
    if (!t.cur && late && late.length) t.cur = late[0].currency;
    return t;
  }
  /* CPL and CPA have narrow columns: a long amount is drawn smaller, never broken inside the number. */
  function whole(text) { return text.length > 7 ? '<span class="ct-long">' + text + '</span>' : text; }
  function numbers(rows, late) {
    var t = sumAll(rows, late);
    return '<td>' + [money(t.spend, t.cur), t.leads.toLocaleString('en-US'), t.ftds.toLocaleString('en-US'), whole(per(t, t.leads)), whole(per(t, t.ftds)), cr(t),
      money(t.net, t.cur), playerValue(t)].join('<td>');
  }

  function goalOf(row) {
    var c = S.countries[row.country];
    return c ? c.goal : null;
  }
  /* g at or below the goal, y up to 30% above, r more than that or no FTDs, e not enough spend to judge,
     n nothing spent. */
  function ratioTone(spend, goalSum) {
    spend = Math.round(spend * 100);
    var goal = Math.round(goalSum * 100);
    return !goal ? 'r' : spend <= goal ? 'g' : spend * 10 <= goal * 13 ? 'y' : 'r';
  }
  function tone(rows) {
    if (!rows.some(function (r) { return r.spend > 0; })) return 'n';
    var judged = rows.filter(function (r) { return r.judged; });
    if (judged.every(function (r) { return r.early; })) return 'e';
    var spend = 0, goals = 0;
    judged.forEach(function (r) { spend += r.spend; goals += goalOf(r) * r.ftds; });
    return ratioTone(spend, goals);
  }
  /* The words of My campaigns and of a Raise or Stop card. */
  function result(row) {
    if (!row.judged) {
      var why = !row.matched ? 'Not matched to an ad set' : goalOf(row) == null ? 'No CPA goal for this country'
        : 'No advice for this currency';
      return { tone: 'e', text: '—', why: why };
    }
    if (row.early) return { tone: 'e', text: 'Too early' };
    if (!row.ftds) return { tone: 'r', text: 'No FTDs' };
    var d = Math.round(row.vs_goal_pct);
    return {
      tone: ratioTone(row.spend, goalOf(row) * row.ftds),
      text: d > 0 ? d + '% above goal' : d < 0 ? -d + '% below goal' : 'at goal'
    };
  }
  function count(rows, advice) { return rows.filter(function (r) { return r.advice === advice; }).length; }
  /* My campaigns counts raise and stop; a buyer card counts check too. */
  function counts(rows, withCheck) {
    var up = count(rows, 'raise'), down = count(rows, 'stop'), check = withCheck ? count(rows, 'check') : 0;
    return (up ? '<span class="ct-up">' + up + ' raise</span>' : '') + (down ? (withCheck ? ' ' : '') + '<span class="ct-down">' + down + ' stop</span>' : '') +
      (check ? ' <span class="ct-warn">' + check + ' check</span>' : '');
  }
  /* Why a campaign is marked Check. */
  function checkReason(r) {
    return 'CPL ' + money(r.cpl, r.currency) + ' is above the ' + money(S.countries[r.country].max_cpl, r.currency) + ' limit';
  }
  /* A budget total only when every launch in it has a known budget. */
  function budget(rows) {
    if (!rows.length || rows.some(function (r) { return r.budget_day == null; })) return '';
    var cur = rows[0].currency;
    if (rows.some(function (r) { return r.currency !== cur; })) return '';
    return money(rows.reduce(function (n, r) { return n + r.budget_day; }, 0), cur);
  }

  /* -- filters ------------------------------------------------------------- */

  function inTeams(key) {
    if (!S.teams.size) return true;
    return (S.data.teams.members[key] || []).some(function (t) { return S.teams.has(t); });
  }
  function inMarket(row) { return S.market === 'All' || (S.countries[row.country] || {}).market === S.market; }
  /* A launch with neither spend nor FTDs in the period says nothing here; My campaigns still lists it. */
  function ran(r) { return r.spend > 0 || r.ftds > 0; }
  function inFilters(r) { return inMarket(r) && inTeams(r.buyer); }
  function isPicked(r) { return !S.picked.size || S.picked.has(r.buyer); }
  function scope() { return S.data.rows.filter(function (r) { return ran(r) && inFilters(r); }); }
  function base() { return scope().filter(isPicked); }
  function listed() { return base().filter(function (r) { return !S.advice || r.advice === S.advice; }); }
  /* Stopped campaigns whose players still pay in, take out or arrive as leads in this period (ACL-3612). They are not
     listed or counted, but are in the sums of the list and in CPL of the tiles. A chosen advice is about campaigns
     that run, so the list leaves them out then. */
  function lateScope() { return S.data.rows.filter(function (r) { return !ran(r) && (r.net || r.leads) && inFilters(r); }); }
  function late() { return S.advice ? [] : lateScope().filter(isPicked); }

  /* -- accounts (ACL-3627) ------------------------------------------------- */

  function islandText() { var n = document.getElementById('ct-own-accounts'); return n ? n.textContent : ''; }
  function readIsland() {
    var text = islandText();
    if (text === S.island) return;
    S.island = text;
    try { S.ownMap = text ? JSON.parse(text) : { available: true, items: [] }; } catch (e) { S.ownMap = { available: false, items: [] }; }
  }
  /* Every account of the feed per country and buyer, before any filter: `rows` run, `late` are its stopped campaigns.
     Own accounts are the ones of the account map, matched to the traffic as My campaigns below does. */
  function buildAccounts() {
    var countries = {}, ids = {}, map = new Map(), own = {}, states = {};
    var meKey = (S.data.buyers.find(function (b) { return b.me; }) || {}).key || '';
    function idOf(code, name) { return code ? code.toUpperCase() : fold(name); }
    function place(c, name) {
      var id = idOf(c.code, name);
      if (!(id in ids)) {
        ids[id] = name;
        countries[name] = countries[name] || { name: name, code: c.code, market: c.market, goal: null };
      }
      return ids[id];
    }
    S.data.countries.forEach(function (c) { countries[c.name] = c; if (!(idOf(c.code, c.name) in ids)) ids[idOf(c.code, c.name)] = c.name; });
    function entry(country, buyer, account, mine) {
      var key = JSON.stringify([country, buyer, account]);
      if (!map.has(key)) map.set(key, { key: key, country: country, account: account, buyer: buyer, mine: mine, rows: [], late: [], keys: [], map: [], tips: [], alias: '', fits: [] });
      return map.get(key);
    }
    S.ownMap.items.forEach(function (a) {
      var country = place(a, a.country), e = entry(country, meKey, a.account, true);
      e.keys = a.keys; e.alias = a.alias; e.map.push(a.state); if (a.status) e.tips.push(a.status);
      var id = idOf(a.code, a.country);
      (own[id] = own[id] || []).push(e);
    });
    /* The own account a traffic row means: by its name or statistics name, else the only one of its key. "X SA" and
       "X PE" share a key, so traffic of a plain "X" is of neither for certain: it stays under its own name, says which
       accounts it `fits` and is not counted as one more account. */
    function meant(list, r) {
      if (!fold(r.account)) return { one: null, fits: [] };
      var named = list.filter(function (x) { return fold(x.account) === fold(r.account) || fold(x.alias) === fold(r.account); });
      if (!named.length) named = list.filter(function (x) { return x.keys.indexOf(r.account_key) !== -1; });
      var names = Array.from(new Set(named.map(function (x) { return x.account; })));
      return { one: names.length === 1 ? named[0] : null, fits: names.length > 1 ? names.sort() : [] };
    }
    S.data.rows.forEach(function (r) {
      if (!ran(r) && !r.net && !r.leads) return;
      var c = countries[r.country] || {}, e;
      if (r.mine) {
        var here = meant(own[idOf(c.code, r.country)] || [], r), known = here.one || here.fits.length ? here : meant(S.ownMap.items, r);
        if (here.one) e = here.one;
        else if (known.one) { e = entry(r.country, r.buyer, known.one.account, true); e.alias = known.one.alias; }   // on the map in another country
        else if (known.fits.length) { e = entry(r.country, r.buyer, r.account, true); e.fits = known.fits; }
      }
      e = e || entry(r.country, r.buyer, r.account, r.mine);
      (ran(r) ? e.rows : e.late).push(r);
    });
    var others = S.data.accounts_without_spend;
    var seen = new Set(Array.from(map.values(), function (e) { return JSON.stringify([e.country, e.buyer, fold(e.account)]); }));
    ((others && others.items) || []).forEach(function (a) {
      if (a.mine) return;                               // own ones: the account map decides
      var country = place(a, a.country);
      if (!seen.has(JSON.stringify([country, a.buyer, fold(a.account)]))) entry(country, a.buyer, a.account, false);
    });
    S.countries = countries;
    // One state per account of a buyer, in whatever countries it stands.
    var list = Array.from(map.values());
    function who(e) { return JSON.stringify([e.buyer, fold(e.account)]); }
    list.forEach(function (e) {
      var s = states[who(e)] = states[who(e)] || { map: [], spent: false };
      s.map = s.map.concat(e.map);
      s.spent = s.spent || e.rows.some(function (r) { return r.spend > 0; });
    });
    list.forEach(function (e) {
      var s = states[who(e)];
      function said(k) { return s.map.indexOf(k) !== -1; }
      var spend = s.spent ? 'active' : 'nospend';
      if (said('dead')) e.state = 'dead';
      else if (said('issue')) e.state = 'issue';
      else if (said('active')) e.state = S.data.stats_available ? spend : 'active';
      else if (said('new')) e.state = 'new';
      else if (said('unknown')) e.state = 'unknown';
      else e.state = S.data.stats_available ? spend : 'unknown';
    });
    return list;
  }
  /* Accounts of the chosen market, teams and buyers; only theirs under «My accounts», only matching ones under an advice. */
  function accountsShown() {
    var out = [];
    S.accounts.forEach(function (e) {
      if (!inMarket(e) || !inTeams(e.buyer) || !isPicked(e)) return;
      if (S.own && !(e.mine && (S.own === 'all' || e.state === S.own && !e.fits.length))) return;
      var rows = S.advice ? e.rows.filter(function (r) { return r.advice === S.advice; }) : e.rows;
      if (S.advice && !rows.length) return;
      out.push(Object.assign({}, e, { rows: rows, late: S.advice ? [] : e.late, spend: sum(rows).spend || 0,
        spent: rows.some(function (r) { return r.spend > 0; }) }));
    });
    return out;
  }
  /* The words of an account's state; of traffic that fits several own accounts, which ones. */
  function stateWords(e) { return e.fits.length ? 'could be ' + e.fits.join(' or ') : stateName(e.state); }
  function counted(e) { return !e.fits.length; }
  function stateName(k) { return STATES.find(function (s) { return s[0] === k; })[1]; }
  function dot(k) { return '<span class="ct-dot" data-state="' + k + '" aria-hidden="true"></span>'; }
  /* One dot per own account, and how many of the accounts of the country are own. */
  function ownOf(accounts) {
    var mine = accounts.filter(function (e) { return e.mine && counted(e); }), words = [], dots = '';
    STATES.forEach(function (s) {
      var n = mine.filter(function (e) { return e.state === s[0]; }).length;
      if (n) { words.push(n + ' ' + s[1]); dots += new Array(n + 1).join(dot(s[0])); }
    });
    var said = words.length ? 'Your accounts: ' + words.join(', ') : '';
    return (dots ? '<span class="ct-ownd" role="img" aria-label="' + said + '" title="' + said + '">' + dots + '</span> ' : '') +
      '<span class="ct-ownn"><b>' + mine.length + '</b> <span class="ct-muted">my / ' + accounts.filter(counted).length + '</span></span>';
  }
  function accountNotes() {
    var out = [], others = S.data.accounts_without_spend;
    if (!S.ownMap.available) out.push('Your accounts could not be loaded.');
    if (!others || !others.available) out.push('Other buyers’ accounts without spend could not be loaded.');
    return out;
  }

  /* -- pieces -------------------------------------------------------------- */

  function flag(country) {
    var code = ((S.countries && S.countries[country]) || {}).code;
    return code ? '<img class="ct-flag" src="/static/flags/' + esc(code.toLowerCase()) + '.svg" alt="">' : '';
  }
  function pressed(on) { return ' aria-pressed="' + (on ? 'true' : 'false') + '"'; }
  function seg(label, attr, items, chosen) {
    return '<span class="ct-seg" role="group" aria-label="' + label + '">' + items.map(function (i) {
      return '<button type="button" data-ct-' + attr + '="' + i[0] + '" data-f="' + attr + ':' + i[0] + '"' + pressed(chosen === i[0]) + '>' + i[1] + '</button>';
    }).join('') + '</span>';
  }
  function summary(set, all, name, many) {
    if (!set.size) return all;
    return set.size < 3 ? Array.from(set).map(name).join(', ') : set.size + ' ' + many;
  }
  function dropdown(kind, title, label, set, options, disabled) {
    var open = S.popup === kind;
    var html = '<span class="ct-dd"><button type="button" data-ct-pop="' + kind + '" data-f="pop:' + kind + '" aria-expanded="' + open + '"' +
      (set.size ? ' class="ct-chosen"' : '') + (disabled ? ' disabled' : '') + ' aria-label="' + title + ': ' + esc(label) + '">' + esc(label) + '</button>';
    if (open) {
      html += '<span class="ct-pop" role="group" aria-label="' + title + '">' + options.map(function (o) {
        return '<label><input type="checkbox" data-ct-ck="' + kind + '" value="' + esc(o[0]) + '" data-f="ck:' + kind + ':' + esc(o[0]) + '"' +
          (o[2] ? ' checked' : '') + '>' + esc(o[1]) + '</label>';
      }).join('') + '</span>';
    }
    return html + '</span>';
  }
  function buyerName(key) {
    var b = S.data.buyers.find(function (x) { return x.key === key; });
    return b ? b.name : key;
  }
  function teamName(id) {
    var t = S.data.teams.items.find(function (x) { return x.id === id; });
    return t ? t.name : id;
  }

  function filters() {
    var d = S.data;
    var teams = dropdown('t', 'Teams', summary(S.teams, 'All teams', teamName, 'teams'), S.teams,
      [['', 'All teams', !S.teams.size]].concat(d.teams.items.map(function (t) { return [t.id, t.name, S.teams.has(t.id)]; })),
      !d.teams.items.length);
    var people = d.buyers.filter(function (b) { return inTeams(b.key); }).sort(function (a, b) {
      return b.me - a.me || a.name.localeCompare(b.name);
    });
    var buyers = dropdown('b', 'Buyers', summary(S.picked, 'All buyers', buyerName, 'buyers'), S.picked,
      [['', 'All buyers', !S.picked.size]].concat(people.map(function (b) {
        return [b.key, b.name + (b.me ? ' (me)' : ''), S.picked.has(b.key)];
      })), !d.buyers.length);
    return seg('Market', 'market', [['All', 'All'], ['Latam', 'Latam'], ['GCC', 'GCC']], S.market) + teams + buyers;
  }

  function tile(key, name, rows, late, on, me) {
    var t = sum(rows), how = tone(rows), spent = rows.some(function (r) { return r.spend > 0; });
    var line = !S.data.stats_available ? 'No statistics' : !spent ? 'No spend'
      : 'CPL ' + per(t, sumAll(rows, late).leads) + ' · CPA ' + per(t, t.ftds);
    return '<button type="button" class="ct-tile" data-ct-who="' + esc(key) + '" data-f="who:' + esc(key) + '" data-tone="' + how + '"' + pressed(on) + '>' +
      '<span class="ct-name"><span class="ct-n">' + esc(name) + '</span>' + (me ? ' <span class="ct-me">Me</span>' : '') + '</span>' +
      '<b>' + (S.data.stats_available ? t.ftds : '—') + ' FTDs</b><span class="ct-sub">' + line + '</span>' +
      '<span>' + (counts(rows, true) || '&nbsp;') + '</span></button>';
  }
  function tiles() {
    var rows = scope(), rest = lateScope(), by = {};
    rows.forEach(function (r) { (by[r.buyer] = by[r.buyer] || []).push(r); });
    var people = S.data.buyers.filter(function (b) { return inTeams(b.key); }).map(function (b) {
      var own = by[b.key] || [], t = sum(own);
      return { b: b, rows: own, ftds: t.ftds, spend: t.spend || 0 };
    }).sort(function (a, b) {
      return b.b.me - a.b.me || b.ftds - a.ftds || b.spend - a.spend || a.b.name.localeCompare(b.b.name);
    });
    return '<div class="ct-tiles">' + tile('', summary(S.teams, 'All buyers', teamName, 'teams'), rows, rest, !S.picked.size, false) +
      people.map(function (p) {
        return tile(p.b.key, p.b.name, p.rows, rest.filter(function (r) { return r.buyer === p.b.key; }), S.picked.has(p.b.key), p.b.me);
      }).join('') + '</div>';
  }

  function actions(row) {
    return '<div class="ct-actions" data-i="' + S.data.rows.indexOf(row) + '" data-account="' + esc(row.account) + '" data-adset="' + esc(row.adset) +
      '" data-country="' + esc(row.country) + '" data-mine="' + (row.mine ? '1' : '0') + '" data-advice="' + esc(row.advice || '') + '"></div>';
  }
  function launchName(row) { return row.matched ? row.adset : 'Not matched to an ad set'; }
  function resultCell(row) {
    var r = result(row);
    return '<td class="ct-l ct-res" data-tone="' + r.tone + '"' + (r.why ? ' title="' + esc(r.why) + '"' : '') + '>' + r.text;
  }

  /* The line under a name on a phone, where the number columns do not fit. */
  function phoneLine(who, rows, late) {
    if (!rows.length && !(late && late.length)) return '<span class="ct-nums"><span class="ct-muted">' + who + '</span></span>';
    var t = sumAll(rows, late);
    return '<span class="ct-nums"><span class="ct-muted">' + who + '</span><span>' + t.leads.toLocaleString('en-US') + ' leads · ' + t.ftds.toLocaleString('en-US') + ' FTDs · CR ' + cr(t) +
      ' · CPA ' + per(t, t.ftds) + ' · Spend ' + money(t.spend, t.cur) + ' · Net Deposit ' + money(t.net, t.cur) + ' · PV ' + playerValue(t) + '</span></span>';
  }

  function columns(first, second) {
    return '<colgroup>' + '<col>'.repeat(12) +     // the widths are in _company_traffic.html
      '</colgroup><thead><tr><th scope="col" class="ct-l">' + first + '<th scope="col" class="ct-l">' + second +
      '<th scope="col">Spend<th scope="col">Leads<th scope="col">FTDs<th scope="col">CPL<th scope="col">CPA<th scope="col">CR' +
      '<th scope="col">Net Deposit<th scope="col" title="Player value: net deposit per FTD">PV' +
      '<th scope="col">Budget / day<th scope="col"><span class="ct-sr">Actions</span></tr></thead>';
  }
  /* Countries with campaigns that run by spend, then the others by name. */
  function byCountry(accounts) {
    var map = new Map();
    accounts.forEach(function (e) {
      if (!map.has(e.country)) map.set(e.country, { country: e.country, accounts: [], rows: [], late: [] });
      var g = map.get(e.country);
      g.accounts.push(e);
      g.rows = g.rows.concat(e.rows);
      g.late = g.late.concat(e.late);
    });
    var groups = Array.from(map.values());
    groups.forEach(function (g) { g.spend = sum(g.rows).spend || 0; });
    return groups.sort(function (a, b) {
      return !a.rows.length - !b.rows.length || b.spend - a.spend || a.country.localeCompare(b.country);
    });
  }
  var STOPPED = ' <span class="ct-stopped" title="No spend and no FTDs in this period, but late leads, deposits or withdrawals">stopped</span>';
  function plural(n, word) { return n + ' ' + word + (n === 1 ? '' : 's'); }
  var NONE = new Array(9).join('<td>');          // the eight number cells of a line without traffic

  /* Own accounts first; then by spend, those without spend last, then by name (ACL-3627). */
  function sortAccounts(list) {
    return list.sort(function (a, b) {
      return b.mine - a.mine || b.spent - a.spent || b.spend - a.spend || a.account.localeCompare(b.account) || a.buyer.localeCompare(b.buyer);
    });
  }
  function who(mine, buyer) { return mine ? '<span class="ct-me">Me</span>' : esc(buyerName(buyer)); }
  function mineClass(mine) { return mine ? ' ct-mine' : ''; }
  function moreRow(key, left, cls) {
    return '<tr class="ct-rest' + cls + '"><td class="ct-l' + (cls ? ' ct-in' : '') + '" colspan="12"><button type="button" class="ct-more" data-ct-more="' +
      esc(key) + '" data-f="more:' + esc(key) + '">Show ' + left + ' more</button></td></tr>';
  }
  function accountRow(g, open) {
    var name = esc(g.account || 'No account name'), key = esc(g.key);
    var title = name + (g.alias && fold(g.alias) !== fold(g.account) ? esc(' · statistics: ' + g.alias) : '');
    var head = g.rows.length ? '<button type="button" class="ct-x" data-ct-account="' + key + '" data-f="account:' + key + '" aria-expanded="' + open +
      '" title="' + title + '"><span aria-hidden="true">' + (open ? '▾' : '▸') + '</span><span class="ct-acct-name">' + name + '</span></button>'
      : '<span class="ct-still" tabindex="-1" data-ct-late="' + key + '" data-f="account:' + key + '" title="' + title + '"><span class="ct-acct-name">' + name + '</span>' +
        (g.late.length ? STOPPED : '') + '</span>';
    var state = '<span class="ct-state"' + (g.fits.length ? ' title="The statistics name fits more than one of your accounts, so this traffic is not added to any of them"'
      : g.tips.length ? ' title="' + esc(g.tips[0]) + '"' : '') + '>' + (g.fits.length ? '' : dot(g.state)) + esc(stateWords(g)) + '</span>';
    var owner = who(g.mine, g.buyer) + ' ' + state;
    return '<tr class="ct-acct' + mineClass(g.mine) + '"><td class="ct-l ct-in">' + head + phoneLine(owner, g.rows, g.late) +
      '<td class="ct-l ct-owner">' + owner + (g.rows.length || g.late.length ? numbers(g.rows, g.late) : NONE) + '<td><td></tr>';
  }
  function campaignRow(r) {
    return '<tr class="ct-row' + mineClass(r.mine) + '"><td class="ct-l ct-in" title="' + esc(launchName(r) + ' · ' + r.account) + '"><b>' +
      esc(launchName(r)) + '</b>' + phoneLine(who(r.mine, r.buyer), [r]) + '<td class="ct-l">' +
      who(r.mine, r.buyer) + numbers([r]) +
      '<td>' + (r.budget_day == null ? '' : money(r.budget_day, r.currency)) + '<td class="ct-last">' +
      (r.advice === 'check' ? checkChip(r) + ' ' : '') + actions(r) + (S.why.has(whyKey(r)) && r.advice === 'check' ? whyLine(r) : '') + '</tr>';
  }
  /* A phone has no hover: a press on «Check CPL» says why under it. */
  function whyKey(r) { return JSON.stringify([r.country, r.buyer, r.account, r.adset, r.currency]); }
  function whyLine(r) { return '<span class="ct-why">' + checkReason(r) + '</span>'; }
  function checkChip(r) {
    var key = esc(whyKey(r));
    return '<button type="button" class="ct-chk" data-ct-why="' + key + '" data-f="why:' + key + '" aria-expanded="' + S.why.has(whyKey(r)) +
      '" title="' + checkReason(r) + '">Check CPL</button>';
  }
  function toggleWhy(button) {
    var key = button.getAttribute('data-ct-why'), cell = button.closest('td'), box = cell.querySelector('.ct-actions');
    flip(S.why, key);
    var open = S.why.has(key), old = cell.querySelector('.ct-why');
    button.setAttribute('aria-expanded', open);
    if (old) old.remove();
    var row = open && box && S.data.rows[Number(box.getAttribute('data-i'))];
    if (row) cell.insertAdjacentHTML('beforeend', whyLine(row));
  }

  /* One table row that is not built yet: its data-f and how to make its HTML. */
  function line(f, make) { return { f: f, make: make }; }

  /* The table rows of one open country. Closed accounts have no campaign rows. */
  function countryRows(country, accounts) {
    var out = [], groups = sortAccounts(accounts), key = 'in:' + country, shown = S.more[key] ? groups.length : ROWS;
    groups.slice(0, shown).forEach(function (g) {
      var open = S.advice ? !S.shut.has(g.key) : S.openAccounts.has(g.key);
      out.push(line('account:' + g.key, function () { return accountRow(g, open); }));
      if (!open || !g.rows.length) return;
      var more = 'acct:' + g.key, first = S.more[more] ? g.rows.length : ROWS;
      g.rows.slice().sort(function (a, b) { return b.spend - a.spend; }).slice(0, first).forEach(function (r) {
        // the name of a Check row lets a redraw build it at once when its chip has the focus
        out.push(line(r.advice === 'check' ? 'why:' + whyKey(r) : '', function () { return campaignRow(r); }));
      });
      if (g.rows.length > first) out.push(line('more:' + more, function () { return moreRow(more, g.rows.length - first, ' ct-deep'); }));
    });
    if (groups.length > shown) out.push(line('more:' + key, function () { return moreRow(key, groups.length - shown, ''); }));
    return out;
  }

  /* The advice buttons and «My accounts»: choosing in one of them clears the other. */
  function buttons() {
    var acts = [['', 'All campaigns', base().length]].concat(ADVICE.map(function (a) { return [a[0], a[1], count(base(), a[0])]; })).map(function (a) {
      return '<button type="button" class="ct-act ' + a[0] + '" data-ct-advice="' + a[0] + '" data-f="advice:' + a[0] + '"' +
        pressed(S.advice === a[0] && !S.own) + '>' + a[1] + ' ' + a[2] + '</button>';
    }).join('');
    var html = '<div class="ct-acts"><span class="ct-set" role="group" aria-label="Show campaigns by advice">' + acts + '</span>';
    if (S.ownMap.available) {
      var mine = S.accounts.filter(function (e) { return e.mine && counted(e) && inMarket(e) && inTeams(e.buyer) && isPicked(e); });
      var names = function (k) { return new Set(mine.filter(function (e) { return k === 'all' || e.state === k; }).map(function (e) { return fold(e.account); })).size; };
      html += '<span class="ct-set" role="group" aria-label="My accounts"><span class="ct-muted ct-setname" aria-hidden="true">My accounts</span>' +
        [['all', 'All']].concat(STATES).map(function (k) {
          var n = names(k[0]);
          if (!n && RARE.indexOf(k[0]) !== -1 && S.own !== k[0]) return '';
          return '<button type="button" class="ct-own" data-ct-own="' + k[0] + '" data-f="own:' + k[0] + '"' + pressed(S.own === k[0]) + '>' +
            (k[0] === 'all' ? '' : dot(k[0])) + k[1] + ' ' + n + '</button>';
        }).join('') + '</span>';
    }
    return html + '</div>';
  }

  function list() {
    var accounts = accountsShown();
    if (!accounts.length) return buttons() + '<div class="ct-card ct-none">' + emptyWords() + '</div>';
    var groups = byCountry(accounts), rows = [], rest = [];
    groups.forEach(function (g) { rows = rows.concat(g.rows); rest = rest.concat(g.late); });
    if (!S.openSet && rows.length) { S.openSet = true; S.open.add(groups[0].country); }
    var lines = [];
    groups.forEach(function (g) {
      var country = g.country, own = g.rows, open = !!(S.advice || S.own) || S.open.has(country);
      lines.push(line('country:' + country, function () {
        var mine = ownOf(g.accounts), traffic = own.length || g.late.length;
        return '<tr class="ct-group"><td class="ct-l"><button type="button" class="ct-x" data-ct-country="' + esc(country) + '" data-f="country:' + esc(country) +
          '" aria-expanded="' + open + '">' + (open ? '▾' : '▸') + '&nbsp; ' + flag(country) + esc(country) + '</button>' + (own.length || !g.late.length ? '' : STOPPED) +
          phoneLine(mine, own, g.late) + '<td class="ct-l ct-owner">' + mine + (traffic ? numbers(own, g.late) : NONE) + '<td>' + budget(own) +
          '<td class="ct-last">' + counts(own, true) + '</tr>';
      }));
      if (open) lines = lines.concat(countryRows(country, g.accounts));     // closed countries are not drawn at all
    });
    S.later = lines;                                                  // draw() puts them into the table
    // The totals are there at once and at the end of the table, whatever is still being drawn above them.
    var total = !rows.length && !rest.length ? '' : '<tfoot><tr class="ct-total"><td class="ct-l">Total' + phoneLine(plural(rows.length, 'campaign'), rows, rest) +
      '<td class="ct-l">' + plural(rows.length, 'campaign') + numbers(rows, rest) + '<td>' + budget(rows) + '<td></tr></tfoot>';
    return buttons() + '<div class="ct-card ct-scroll" tabindex="0" role="region" aria-label="Company campaigns by country"><table class="ct-table">' +
      columns('Country', 'Buyer') + '<tbody></tbody>' + total + '</table></div>';
  }

  /* -- compact: a line per country, a chip per account (ACL-3627) ----------- */

  function chip(e) {
    var t = sum(e.rows), name = e.account || 'No account name';
    return '<button type="button" class="ct-chip' + mineClass(e.mine) + '" data-state="' + e.state + '" data-ct-chip="' + esc(e.key) + '" data-f="chip:' + esc(e.key) +
      '" title="' + esc(name) + ' · ' + esc(stateWords(e)) + '">' + (e.mine ? '' : esc(buyerName(e.buyer).split(' ')[0]) + ' · ') + '<b>' + esc(name) + '</b> ' +
      (e.spent ? money(t.spend, t.cur) + ' · ' + t.ftds + ' FTD<span class="ct-sr">, ' + esc(stateWords(e)) + '</span>' : esc(stateWords(e))) + '</button>';
  }
  function compact() {
    var accounts = accountsShown();
    if (!accounts.length) return buttons() + '<div class="ct-card ct-none">' + emptyWords() + '</div>';
    return buttons() + '<div class="ct-card ct-compact">' + byCountry(accounts).map(function (g) {
      var t = sumAll(g.rows, g.late);
      return '<div class="ct-cline" data-country="' + esc(g.country) + '"><div class="ct-cwho"><b>' + flag(g.country) + esc(g.country) + ' <span class="ct-muted">' + g.accounts.filter(counted).length +
        '</span></b><span class="ct-muted">' + (g.spend > 0 || t.mixed ? money(t.spend, t.cur) + ' · ' + t.ftds + ' FTDs · CPA ' + per(t, t.ftds) : 'No spend') +
        '</span></div><div class="ct-chips">' + sortAccounts(g.accounts).map(chip).join('') + '</div></div>';
    }).join('') + '</div>';
  }
  /* A chip opens its account in the List: country and account open, the row in sight and in focus. */
  function openInList(key) {
    var e = S.accounts.find(function (x) { return x.key === key; });
    if (!e) return;
    S.view = 'list';
    S.open.add(e.country);
    S.more['in:' + e.country] = true;
    if (S.advice) S.shut.delete(key); else S.openAccounts.add(key);
    draw();
    var find = function () { return document.querySelector('#ct-body [data-f="' + CSS.escape('account:' + key) + '"]'); };
    var at = find();
    while (!at && S.later.length) { drawRows(PORTION); at = find(); }
    if (!at) return;
    at.scrollIntoView({ block: 'center' });
    at.focus({ preventScroll: true });
  }

  /* -- a long table in portions (ACL-3596) --------------------------------- */

  /* A chosen result opens every account: thousands of rows. The first screen comes with the click, the rest in idle
     portions right after it, so page search, print and a screen reader soon have them all. */
  function drawRows(n) {
    var tbody = body().querySelector('.ct-table tbody');
    if (!tbody || !S.later.length) return;
    var had = tbody.rows.length;
    tbody.insertAdjacentHTML('beforeend', S.later.splice(0, n).map(function (l) { return l.make(); }).join(''));
    for (var i = had; i < tbody.rows.length; i++) fillActions(tbody.rows[i]);
  }
  var soon = window.requestIdleCallback ? function (step) { return window.requestIdleCallback(step, { timeout: 100 }); }
    : function (step) { return window.setTimeout(step, 0); };
  var never = window.cancelIdleCallback || window.clearTimeout;
  function buildRest() {
    S.pending = soon(function () {
      drawRows(PORTION);
      if (S.later.length) buildRest();
    });
  }
  /* `y` is where the page stood before the redraw, `key` what had the focus: both must still be there at once. */
  function firstRows(y, key) {
    var tbody = body().querySelector('.ct-table tbody');
    if (!tbody) return;
    var at = key ? S.later.findIndex(function (l) { return l.f === key; }) : -1;
    drawRows(Math.max(AT_ONCE, at + 1));
    while (y && S.later.length && tbody.getBoundingClientRect().bottom + window.scrollY < y + 2 * window.innerHeight) drawRows(PORTION);
    if (S.later.length) buildRest();
  }

  function emptyWords() {
    if (S.own) return 'No accounts for this choice.';
    return S.data.stats_available ? 'No campaigns for this choice.' : 'Campaigns appear here once statistics are loaded.';
  }

  function card(r) {
    var t = sum([r]), res = result(r);
    var note = r.advice === 'check' ? '<span class="ct-chk">' + checkReason(r) + '</span>'
      : '<span class="ct-res" data-tone="' + res.tone + '">' + res.text + '</span>';
    return '<li class="ct-item' + (r.mine ? ' ct-mine' : '') + '"><div class="ct-line">' + flag(r.country) + '<b>' + esc(launchName(r)) + '</b><span class="ct-muted">' +
      esc((r.mine ? '' : buyerName(r.buyer) + ' · ') + r.account) + '</span></div><div class="ct-line"><span>' + r.ftds + ' FTDs · CPA ' + per(t, t.ftds) +
      '</span>' + note + actions(r) + '</div></li>';
  }
  function column(key, title, rows) {
    var shown = S.more[key] ? rows : rows.slice(0, CARDS);
    return '<section class="ct-card ct-col" data-column="' + key + '"><h3>' + title + ' <span class="ct-muted">' + rows.length + '</span></h3>' +
      (rows.length ? '<ul>' + shown.map(card).join('') + '</ul>' : '<div class="ct-none">Nothing here.</div>') +
      (rows.length > shown.length ? '<button type="button" class="ct-more" data-ct-more="' + key + '" data-f="more:' + key + '">Show ' + (rows.length - shown.length) + ' more</button>' : '') +
      '</section>';
  }
  function board() {
    function ratio(r) { return r.ftds ? r.spend / r.ftds / goalOf(r) : 9e9; }
    function pick(advice, mine) {
      return base().filter(function (r) { return r.advice === advice && r.mine === mine; }).sort(function (a, b) { return ratio(a) - ratio(b); });
    }
    var check = base().filter(function (r) { return r.advice === 'check'; }).sort(function (a, b) { return b.mine - a.mine || b.spend - a.spend; });
    return '<div class="ct-board">' + column('raise', 'Raise my budget', pick('raise', true)) + column('stop', 'Stop', pick('stop', true)) +
      column('check', 'Check', check) + column('others', 'Duplicate from others', pick('raise', false)) + '</div>';
  }

  function notes() {
    var d = S.data, out = [];
    if (!d.stats_available) out.push('Statistics are not loaded yet. Numbers appear after the next refresh.');
    if (!d.teams.available) out.push('Teams are not available right now, so the team filter is off.');
    if (d.countries.some(function (c) { return c.goal_source === 'unavailable'; })) out.push('Your CPA goals could not be read, so there is no Raise or Stop advice.');
    return out.concat(accountNotes()).map(function (t) { return '<p class="ct-note" role="status">' + t + '</p>'; }).join('');
  }

  /* -- drawing ------------------------------------------------------------- */

  function focusKey() {
    var at = document.activeElement;
    return at && at.closest && at.closest('#ct-root, #aov') ? at.getAttribute('data-f') : '';
  }
  function keepFocus(draw) {
    var at = document.activeElement, key = focusKey();
    var y = window.scrollY;
    draw();
    if (key && !document.contains(at)) {
      var next = document.querySelector('[data-f="' + CSS.escape(key) + '"]');
      if (next) next.focus({ preventScroll: true });
    }
    window.scrollTo(window.scrollX, y);
  }

  function fillActions(scopeEl) {
    if (!S.fill || !S.data) return;
    scopeEl.querySelectorAll('.ct-actions').forEach(function (box) {
      var row = S.data.rows[Number(box.getAttribute('data-i'))];
      if (row) { box.textContent = ''; S.fill(box, row); }
    });
  }

  function draw() {
    var r = root();
    if (!r) return;
    var key = focusKey(), y = window.scrollY;
    never(S.pending);                                   // the portions of the drawing before this one
    S.later = [];
    if (S.data) {
      readIsland();
      if (!S.ownMap.available) S.own = '';
      S.accounts = buildAccounts();
    }
    keepFocus(function () {
      var view = document.getElementById('ct-view'), filterBox = document.getElementById('ct-filters');
      view.hidden = !S.data;
      view.querySelectorAll('button').forEach(function (b) { b.setAttribute('aria-pressed', b.getAttribute('data-ct-view') === S.view ? 'true' : 'false'); });
      filterBox.innerHTML = S.data ? filters() : '';
      var fail = S.error ? '<p class="ct-note ct-bad" role="alert">' + esc(S.error) + ' <button type="button" data-ct-retry data-f="retry">Try again</button></p>' : '';
      body().innerHTML = !S.data ? (fail || '<p class="ct-note" role="status">Loading company traffic…</p>')
        : fail + notes() + tiles() + (S.view === 'board' ? board() : S.view === 'compact' ? compact() : list());
      fillActions(body());
      if (S.later.length) firstRows(y, key);
    });
  }

  /* -- My campaigns: the viewer's launches inside the account map ----------- */

  function accountLaunches(row) {
    var block = row.closest('.aov-block'), table = row.closest('table');
    var names = [fold(table && table.getAttribute('data-country-name')), fold(block && block.getAttribute('data-aov-country'))];
    var keys = JSON.parse(row.getAttribute('data-ct-keys') || '[]');
    return S.data.rows.filter(function (r) {
      var c = S.countries[r.country] || {};
      return r.mine && keys.indexOf(r.account_key) !== -1 && (names.indexOf(fold(r.country)) !== -1 || names.indexOf(fold(c.code)) !== -1);
    }).sort(function (a, b) { return b.spend - a.spend; });
  }

  function cells(html) { var t = document.createElement('tbody'); t.innerHTML = html; return Array.from(t.children); }

  function syncLaunches() {
    document.querySelectorAll('#aov tr.ct-launch').forEach(function (tr) {
      var own = tr._account;
      tr.hidden = !own || own.hidden || isClosed(own._ctId);
    });
  }

  function mine() {
    var aov = document.getElementById('aov');
    if (!aov || !S.data) return;
    keepFocus(function () {
      aov.querySelectorAll('tr.ct-launch').forEach(function (tr) { tr.remove(); });
      aov.querySelectorAll('.ct-goal').forEach(function (n) { n.remove(); });
      aov.querySelectorAll('.aov-block').forEach(function (block) {
        var table = block.querySelector('table'), head = block.querySelector('.aov-bh > b');
        var name = fold(table && table.getAttribute('data-country-name'));
        var c = S.data.countries.find(function (x) { return fold(x.name) === name; });
        if (head && c && c.goal != null) {
          var goal = document.createElement('span');
          goal.className = 'ct-goal'; goal.textContent = 'CPA goal $' + Math.round(c.goal).toLocaleString('en-US');
          head.after(goal);
        }
      });
      aov.querySelectorAll('tr.aov-row[data-ct-keys]').forEach(function (row) {
        var rows = accountLaunches(row), res = row.querySelector('.ct-result'), bud = row.querySelector('.ct-budget');
        var name = row.querySelector('.aov-nm'), old = row.querySelector('.ct-toggle');
        row._ctId = row.closest('.aov-block').getAttribute('data-aov-country') + '|' + (name ? name.textContent : '');
        var open = !isClosed(row._ctId);
        if (res) res.innerHTML = !S.data.stats_available ? '' : rows.length ? counts(rows) : '<span class="ct-muted">No campaigns yet</span>';
        if (bud) bud.textContent = budget(rows).replace(/&[a-z#0-9]+;/g, '');
        if (old) { old.before(name); old.remove(); }
        if (!rows.length || !name) return;
        var toggle = document.createElement('button');
        toggle.type = 'button'; toggle.className = 'ct-x ct-toggle'; toggle.setAttribute('data-f', 'acc:' + row._ctId);
        toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
        toggle.title = (open ? 'Hide' : 'Show') + ' campaigns';
        toggle.innerHTML = '<span aria-hidden="true">' + (open ? '▾' : '▸') + '</span>';
        name.before(toggle);
        toggle.appendChild(name);
        var after = row.nextElementSibling && row.nextElementSibling.classList.contains('hc-acct-child') ? row.nextElementSibling : row;
        var made = cells(rows.map(function (r) {
          return '<tr class="ct-launch"><td class="ct-in" title="' + esc(launchName(r)) + '">' + esc(launchName(r)) + '<td>' +
            '<td class="num">' + money(r.spend, r.currency) + '<td class="num">' + r.ftds + '<td class="num">' + per(sum([r]), r.leads) +
            '<td class="num">' + per(sum([r]), r.ftds) + resultCell(r) + '<td class="num">' + (r.budget_day == null ? '' : money(r.budget_day, r.currency)) +
            '<td colspan="2">' + actions(r) + '</tr>';
        }).join(''));
        made.forEach(function (tr) { tr._account = row; });
        after.after.apply(after, made);
      });
      syncLaunches();
      fillActions(aov);
    });
  }

  /* -- loading ------------------------------------------------------------- */

  function load() {
    if (!root()) return Promise.resolve();
    var seq = ++S.seq, p = typeof window.amapPeriod === 'function' ? window.amapPeriod() : {};
    var q = new URLSearchParams();
    if (p.from) q.set('date_from', p.from);
    if (p.to) q.set('date_to', p.to);
    if (p.span) q.set('span', p.span);
    return fetch('/api/company-traffic?' + q.toString(), { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) {
          if (!r.ok || !j.rows || !j.buyers || !j.countries) throw new Error(j.error || 'Company traffic could not be read.');
          return j;
        });
      })
      .then(function (data) {
        if (seq !== S.seq) return;
        data.teams = data.teams || { available: false, items: [], members: {} };
        data.rows.forEach(function (r) {
          var b = data.buyers.find(function (x) { return x.key === r.buyer; });
          r.buyer_name = b ? b.name : r.buyer;
        });
        S.data = data; S.error = '';
        S.countries = {};
        data.countries.forEach(function (c) { S.countries[c.name] = c; });
        var known = new Set(data.teams.items.map(function (t) { return t.id; }));
        S.teams.forEach(function (t) { if (!known.has(t)) S.teams.delete(t); });
        draw(); mine();
      })
      .catch(function (e) {
        if (seq !== S.seq) return;
        S.error = e && e.message && !(e instanceof TypeError) ? e.message : 'Company traffic could not be read.';
        draw();
      });
  }

  /* -- events -------------------------------------------------------------- */

  function flip(set, value) { if (set.has(value)) set.delete(value); else set.add(value); }

  function editGoals(button) {
    var box = document.getElementById('ct-goals');
    box.hidden = !box.hidden;
    button.setAttribute('aria-expanded', box.hidden ? 'false' : 'true');
  }

  /* The pressed button is gone afterwards: from the keyboard the focus goes on to the first new row. */
  function showMore(key, byKeyboard) {
    var ROW = '#ct-body [data-ct-account], #ct-body [data-ct-late], #ct-body .ct-actions';
    function idOf(n) { return n.getAttribute('data-ct-account') || n.getAttribute('data-ct-late') || n.getAttribute('data-i'); }
    var had = new Set(Array.from(document.querySelectorAll(ROW), idOf));
    S.more[key] = true;
    draw();
    if (!byKeyboard) return;
    function fresh() { return Array.from(document.querySelectorAll(ROW)).find(function (n) { return !had.has(idOf(n)); }); }
    var first = fresh();
    while (!first && S.later.length) { drawRows(PORTION); first = fresh(); }
    var next = first && (first.matches('button, [data-ct-late]') ? first : first.querySelector('button'));
    if (next) next.focus({ preventScroll: true });
  }

  document.addEventListener('click', function (e) {
    var t = e.target.closest ? e.target.closest('button') : null;
    var closed = false;
    if (S.popup && !(e.target.closest && e.target.closest('.ct-dd'))) { S.popup = ''; closed = true; }
    if (t && t.classList.contains('ct-toggle')) {
      flip(S.flipped, t.closest('tr')._ctId);
      mine();
    } else if (t && t.dataset.aovFold) {
      foldAll(t.dataset.aovFold === 'closed');
    } else if (t && t.closest('#ct-root') && !t.closest('.ct-actions') && !t.closest('#ct-goals')) {
      var d = t.dataset;
      if (t.id === 'ct-edit-goals') editGoals(t);
      else if ('ctRetry' in d) { load(); return; }
      else if (d.ctPop) S.popup = S.popup === d.ctPop ? '' : d.ctPop;
      else if (d.ctView) S.view = d.ctView;
      else if (d.ctWho !== undefined) { if (d.ctWho === '') S.picked.clear(); else flip(S.picked, d.ctWho); }
      else if (d.ctMarket) S.market = d.ctMarket;
      else if (d.ctAdvice !== undefined) { S.advice = S.advice === d.ctAdvice ? '' : d.ctAdvice; S.own = ''; S.shut.clear(); }   // a chosen result starts opened; again = All
      else if (d.ctOwn) { S.own = S.own === d.ctOwn ? '' : d.ctOwn; S.advice = ''; }
      else if (d.ctChip) { openInList(d.ctChip); return; }
      else if (d.ctWhy) { toggleWhy(t); if (!closed) return; }
      else if (d.ctCountry !== undefined) flip(S.open, d.ctCountry);
      else if (d.ctAccount !== undefined) flip(S.advice ? S.shut : S.openAccounts, d.ctAccount);
      else if (d.ctMore) { showMore(d.ctMore, e.detail === 0); return; }
      else if (!closed) return;
      if (t.id !== 'ct-edit-goals' || closed) draw();
      return;
    }
    if (closed) draw();
  });

  document.addEventListener('change', function (e) {
    var box = e.target;
    var kind = box.dataset && box.dataset.ctCk;
    if (!kind) return;
    var set = kind === 't' ? S.teams : S.picked;
    if (box.value === '') set.clear(); else flip(set, box.value);
    if (kind === 't') {
      // All of several teams = no team filter. The only team is a choice: it leaves out people in no team (ACL-3596).
      if (S.teams.size > 1 && S.teams.size === S.data.teams.items.length) S.teams.clear();
      S.picked.forEach(function (key) { if (!inTeams(key)) S.picked.delete(key); });
    }
    draw();
  });

  document.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape' || !S.popup) return;
    var kind = S.popup;
    S.popup = '';
    draw();
    var button = document.querySelector('[data-ct-pop="' + kind + '"]');
    if (button) button.focus();
  });

  window.addEventListener('beforeprint', function () { never(S.pending); drawRows(S.later.length); });
  document.addEventListener('acl:aov-applied', syncLaunches);
  /* The account map was redrawn: the feed follows when its accounts or their states changed. */
  function accountsChanged() { if (S.data && islandText() !== S.island) draw(); }
  /* A part of the map was redrawn from the fragment `fresh`: its accounts come with it. */
  function takeAccounts(fresh) {
    var now = fresh.querySelector('#ct-own-accounts'), cur = document.getElementById('ct-own-accounts');
    if (now && cur) cur.textContent = now.textContent;
    accountsChanged();
  }
  document.addEventListener('acl:home-swapped', function () { accountsChanged(); mine(); });   // a country block was redrawn from the server
  document.addEventListener('acl:report-refreshed', load);      // fresh statistics arrived without a page reload
  document.addEventListener('acl:goals-changed', load);

  window.aclCompanyTraffic = {
    setActions: function (fill) {
      S.fill = fill;
      if (body()) fillActions(body());
      var aov = document.getElementById('aov');
      if (aov) fillActions(aov);
    },
    reload: load,
    takeAccounts: takeAccounts
  };
  document.dispatchEvent(new Event('acl:company-traffic-ready'));

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', load); else load();
})();
