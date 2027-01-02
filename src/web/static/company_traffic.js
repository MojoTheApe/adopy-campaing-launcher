/* ACL-3554: Home — «Company traffic».

   One answer of /api/company-traffic is loaded; market, teams, buyers, tiles, advice buttons and List/Board/Compact
   filter it here. ACL-3627: the viewer's own accounts and their states come from the account map (the JSON island
   #ct-own-accounts in _account_map.html), other buyers' accounts without spend from the answer.

   ACL-3629: an account the person opens shows its campaigns, ad sets and ads in tabs, read from
   /api/company-traffic/account. Accounts opened by Expand all or a chosen advice show the feed's rows and ask nothing.

   ACL-3759: an own account the person opens also asks for a read of its campaigns ('attention', as the lower list did;
   the server leaves a fresh or a held one alone). Nothing else asks: no redraw, search, filter or Expand all.
   Names come from people: every one goes through esc().

   ACL-3630: an own account line has a note, "Open" / a green dot and icons; a country line has a menu; search, Add
   account and Add country stand above the list. All of them call the handlers of warm_sessions.js and report.html. The controls of a line are kept as elements of their own and put back after every redraw, so that a
   running "Open", an error and the focus stay.

   ACL-3636: the page brings the own accounts with it, so they are drawn and can be managed before the traffic is read
   and when it cannot be read (`offline`).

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
  var STEP = 100;                       // rows one press on «Show N more» adds inside an account
  var NAMED = 3;                        // ad sets named under one of several campaigns of one name
  var WAIT_MS = 60000;                  // the longest wait for the traffic; the server itself gives the Hub 30 s
  var TEAM = 'Team accounts';           // the group of a lead's team accounts while their countries are not known
  var ASKS = 3;                         // account contents read at once (ACL-3629)
  var TABS = [['campaigns', 'Campaigns'], ['adsets', 'Ad sets'], ['ads', 'Ads']];
  var UNNAMED = { campaigns: 'Campaign name not known', adsets: 'Ad set name not known', ads: 'Ad name not known' };
  var NO_NUMBERS = 'Traffic with this name can belong to another ad set, account or buyer, so the numbers are not known.';
  var SOME_NUMBERS = 'There can be more traffic than shown: some with this name can belong to another ad set, account or buyer.';

  var S = {
    data: null, error: '', seq: 0, loading: false, reads: {}, retried: new Set(), asking: new Set(), unread: {}, readsView: null, lost: false, report: 0, listAt: null, lineSeq: {}, noteSeq: 0, noted: {},
    market: 'All', teams: new Set(), picked: new Set(), advice: '', view: 'list', popup: '',
    open: new Set(), openSet: false, more: {}, fill: null,
    openAccounts: new Map(), shut: new Set(), reopened: new Set(), later: [], pending: 0,
    /* ACL-3629: `openAccounts` and, under an advice, `shut` / `reopened` say how an account is open; `got` keeps the
       answers of one data set, `queue` and `busy` limit the reading, `tab` is the chosen tab of an account. */
    got: new Map(), queue: [], busy: 0, tab: new Map(), refocus: '',   // focus inside an account that is loading again
    tree: new Map(),                    // account -> its campaigns and ad sets opened (true) or closed (false) by hand (ACL-3682)
    own: '', accounts: [], island: null, ownMap: { available: true, items: [] },
    why: new Set(),                     // campaigns whose Check reason is open (ACL-3627)
    q: [],                              // words of the account search (ACL-3630)
    acts: new Map(), cnodes: new Map(), menu: '',
    team: { asked: false, seq: 0, items: [], error: '' }        // ACL-3635: a lead's team accounts, asked once and on fresh statistics
  };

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
  /* The words of a Raise or Stop card. */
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
  /* A country counts raise and stop; a buyer card counts check too. */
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
  function inMarket(row) { return row.country === TEAM || S.market === 'All' || (S.countries[row.country] || {}).market === S.market; }
  /* A launch with neither spend nor FTDs in the period says nothing here. */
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
  function countryId(name) { var c = S.countries[name] || {}; return c.code ? c.code.toUpperCase() : fold(name); }
  function sameCountry(x, name) { return (x.code ? x.code.toUpperCase() : fold(x.country)) === countryId(name); }

  /* Every account of the feed per country and buyer, before any filter: `rows` run, `late` are its stopped campaigns.
     Own accounts are the ones of the account map, matched to the traffic by name or key. */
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
      if (!map.has(key)) map.set(key, { key: key, team: null, country: country, account: account, buyer: buyer, mine: mine, rows: [], late: [], keys: [], map: [], tips: [], alias: '', fits: [] });
      return map.get(key);
    }
    S.empty = (S.ownMap.countries || []).filter(function (c) { return !c.count; }).map(function (c) { return place(c, c.country); });
    S.reading = (S.ownMap.reading || []).map(function (c) { return place(c, c.country); });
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
    // the traffic says where a team account runs; without it the lead's accounts stand together
    if (S.data.offline) S.team.items.forEach(function (t) { if (t.buyer) { place({ code: '', market: '' }, TEAM); entry(TEAM, t.buyer, t.account_name, false); } });
    S.countries = countries;
    map.forEach(function (e) {
      e.team = e.mine ? null : teamItem(e);
      e.rows.forEach(function (r) { r.team = e.team; });
      if (e.team && e.team.state.line) e.tips.push(e.team.state.line);
    });
    // One state per account of a buyer, in whatever countries it stands.
    var list = Array.from(map.values());
    function who(e) { return JSON.stringify([e.buyer, fold(e.account)]); }
    list.forEach(function (e) {
      var s = states[who(e)] = states[who(e)] || { map: [], spent: false };
      s.map = s.map.concat(e.map);
      // a list nobody has read says nothing: the state then comes from the traffic, as for any other buyer
      if (e.team && ['dead', 'issue', 'active'].indexOf(e.team.state.key) !== -1) s.map.push(e.team.state.key);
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
  function spelled(name) { return fold(String(name || '').trim().replace(/\s+/g, ' ')); }
  /* ACL-3635: the team account a line of another buyer means: by its full name. A line that stops at its number ("Elf191")
     also means the only account of that number; one with a tail of its own ("Elf191 SA") never means "Elf191 PE".
     The server checks the same (`short_name_of`). */
  function teamItem(e) {
    var line = spelled(e.account), short = /^(?:[^0-9 ]+ )*[^ ]*[0-9][^ ]*$/.test(line), row = e.rows.concat(e.late)[0];
    var theirs = S.team.items.filter(function (t) { return t.buyer && t.buyer === e.buyer; });
    var named = theirs.filter(function (t) { return spelled(t.account_name) === line; });
    if (!named.length && short) {
      named = theirs.filter(function (t) {
        return spelled(t.account_name).indexOf(line + ' ') === 0 || line.indexOf(' ') === -1 && !!row && !!row.account_key && t.key === row.account_key;
      });
    }
    return named.length === 1 ? named[0] : null;
  }
  /* Before the traffic is read the page itself says it. */
  function isLead() { return !!(S.data || S.ownMap).lead; }
  function loadTeam() {
    if (!isLead()) { S.team.items = []; S.team.error = ''; return; }
    var seq = ++S.team.seq;
    S.team.asked = true;
    fetch('/api/team-accounts', { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) {
          if (!r.ok || !Array.isArray(j.accounts)) throw new Error(j.error || '');
          return j;
        });
      })
      .then(function (j) {
        if (seq !== S.team.seq) return;
        S.team.items = j.accounts.filter(function (t) { return !t.own; });
        S.team.error = '';
        draw();
      }, function (e) {
        if (seq !== S.team.seq) return;
        S.team.error = e && e.message && !(e instanceof TypeError) ? e.message : 'Team accounts could not be loaded.';
        draw();
      });
  }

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
      '<span class="ct-ownn"><b>' + mine.length + '</b> <span class="ct-muted">my' + (S.data.offline ? '' : ' / ' + accounts.filter(counted).length) + '</span></span>';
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

  /* `sets`: how many ad sets the campaign has, of which this row is one (ACL-3632). `place`: the item under an opened
     campaign: the row can stand on the campaign too, and the focus tells the two apart. */
  /* `quiet`: the box of a campaign with the row of one of its ad sets; what is said about that ad set stands at the ad set. */
  function actions(row, only, sets, place, quiet) {
    return '<div class="ct-actions"' + (place ? ' data-place="' + esc(place) + '"' : '') + (quiet ? ' data-quiet="1"' : '') + (only ? ' data-only="' + only + '"' : '') + (sets > 1 ? ' data-sets="' + sets + '"' : '') + ' data-i="' + S.data.rows.indexOf(row) + '" data-account="' + esc(row.account) + '" data-adset="' + esc(row.adset) +
      '" data-country="' + esc(row.country) + '" data-mine="' + (row.mine ? '1' : '0') + '" data-advice="' + esc(row.advice || '') + '"></div>';
  }
  function launchName(row) { return row.matched ? row.adset : 'Not matched to an ad set'; }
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
  /* ACL-3636: a country the person has added but put no account into; it stays in sight, or it could not be filled or removed. */
  function emptyCountries() {
    var me = (S.data.buyers.find(function (b) { return b.me; }) || {}).key || '';
    if (S.advice || S.own || S.q.length || !inTeams(me) || !isPicked({ buyer: me })) return [];
    return S.empty.concat(S.reading).filter(function (name) { return inMarket({ country: name }); });
  }
  function notOnMap(name) { return S.reading.indexOf(name) !== -1; }
  /* Countries with campaigns that run by spend, then the others by name. */
  function byCountry(accounts) {
    var map = new Map();
    emptyCountries().forEach(function (name) { map.set(name, { country: name, accounts: [], rows: [], late: [] }); });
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
  function noAccounts(country) { return '<span class="ct-muted">' + (notOnMap(country) ? 'Not on your map' : 'No accounts yet') + '</span>'; }
  var NONE = new Array(9).join('<td>');          // the eight number cells of a line without traffic

  /* Own accounts first; then by spend, those without spend last, then by name (ACL-3627). */
  function sortAccounts(list) {
    return list.sort(function (a, b) {
      return b.mine - a.mine || !!b.team - !!a.team || b.spent - a.spent || b.spend - a.spend || a.account.localeCompare(b.account) || a.buyer.localeCompare(b.buyer);
    });
  }
  function who(x) {
    return x.mine ? '<span class="ct-me">Me</span>' : (x.team ? '<span class="ct-teamtag">Team</span> ' : '') + esc(buyerName(x.buyer));
  }
  function mineClass(x) { return x.mine ? ' ct-mine' : x.team ? ' ct-team' : ''; }
  function moreRow(key, left, cls) {
    return '<tr class="ct-rest' + cls + '"><td class="ct-l' + (cls ? ' ct-in' : '') + '" colspan="12"><button type="button" class="ct-more" data-ct-more="' +
      esc(key) + '" data-f="more:' + esc(key) + '">Show ' + left + ' more</button></td></tr>';
  }
  function accountRow(g, mode) {
    var name = esc(g.account || 'No account name'), key = esc(g.key), open = !!mode;
    var title = name + (g.alias && fold(g.alias) !== fold(g.account) ? esc(' · statistics: ' + g.alias) : '');
    var stopped = !g.rows.length && g.late.length ? STOPPED : '';
    var head = expandable(g) ? '<button type="button" class="ct-x" data-ct-account="' + key + '" data-f="account:' + key + '" aria-expanded="' + open +
      '" title="' + title + '"><span aria-hidden="true">' + (open ? '▾' : '▸') + '</span><span class="ct-acct-name">' + name + '</span>' + stopped + '</button>'
      : '<span class="ct-still" tabindex="-1" data-ct-late="' + key + '" data-f="account:' + key + '" title="' + title + '"><span class="ct-acct-name">' + name + '</span>' +
        stopped + '</span>';
    var state = '<span class="ct-state' + (g.fits.length ? ' ct-fits" title="' + esc(stateWords(g)) + '. The statistics name fits more than one of your accounts, so this traffic is not added to any of them"'
      : '"' + (g.tips.length ? ' title="' + esc(g.tips[0]) + '"' : '')) + '>' + (g.fits.length ? '' : dot(g.state)) + esc(stateWords(g)) + '</span>';
    var owner = who(g) + ' ' + state;
    var full = mode === 'rows' && readable(g) ? '<button type="button" class="ct-full" data-ct-full="' + key + '" data-f="full:' + key +
      '" aria-label="Show campaigns, ad sets and ads of ' + name + '">Show details</button>' : '';
    var cells = (g.rows.length || g.late.length ? numbers(g.rows, g.late) : NONE);
    var end = '<td><td class="ct-last">' + full;
    if (g.mine && !g.fits.length && S.ownMap.available) {
      // the budget cell of an account line is empty: the controls of an own account take its room too
      end = '<td class="ct-last ct-has-acts" colspan="2">' + (mapItems(g.account).length ? '<span data-ct-acts="' + key + '"></span>'
        : '<span class="ct-muted ct-offmap" title="Add the account to your map to manage it here">Not on your map</span>') + full;
    } else if (g.team) end = '<td class="ct-last ct-has-acts" colspan="2"><span data-ct-acts="' + key + '"></span>' + full;
    return '<tr class="ct-acct' + mineClass(g) + '"><td class="ct-l ct-in">' + head + phoneLine(owner, g.rows, g.late) +
      '<td class="ct-l ct-owner">' + owner + cells + end + '</tr>';
  }

  /* Why an own or a team account is red: in words, a phone has no tooltip. `next` says what to do, "Retry" reads it again. */
  function reasonOf(g) {
    if (g.fits.length || g.state !== 'issue' && g.state !== 'dead') return null;
    if (g.team) return g.team.state.line ? { why: g.team.state.line } : null;
    return g.mine ? mapItems(g.account).find(function (a) { return a.why || a.next; }) || null : null;
  }
  function reasonRow(g, r) {
    var busy = !!S.reads[r.account];
    return '<tr class="ct-reason' + mineClass(g) + '"><td class="ct-l" colspan="12"><b>' + esc(r.why) + '</b>' + (r.next ? ' ' + esc(r.next) : '') +
      (r.held && window.aclAccountRefresh ? ' <button type="button" data-ct-reread="' + esc(r.account) + '" data-f="reread:' + esc(g.key) + '" aria-label="Retry ' + esc(r.account) + '"' +
        (busy ? ' disabled' : '') + '>' + (busy ? 'Reading…' : 'Retry') + '</button>' +
        (S.unread[r.account] && !busy ? ' <span class="ct-unread">' + esc(S.unread[r.account]) + '</span>' : '') : '') + '</td></tr>';
  }
  /* "Retry": one queued read of the status. When it is over, the page takes the new states. */
  function reread(account) {
    S.retried.add(account);
    readAccount(account, 'retry');
    draw();
  }
  function readAccount(account, trigger) {
    S.reads[account] = true;
    S.asking.add(account);
    delete S.unread[account];
    window.aclAccountRefresh.request(account, trigger).then(function (result) {
      S.asking.delete(account);
      if (result.error) {
        S.retried.delete(account);
        delete S.reads[account];
        S.unread[account] = 'Not read: ' + result.error;
        draw();
      } else if (result.queued === false && result.reason !== 'running') {    // ACL-3759: fresh or held: nothing was read
        S.retried.delete(account);
        delete S.reads[account];
        if (result.read) readsChanged(S.readsView);
        draw();
      } else if (result.read) readsChanged(S.readsView);
      else if (S.lost) readsLost();
    });
  }
  /* ACL-3759: the name on the map of an own account, which can be read; '' for any other line. */
  function ownName(e) {
    var item = e && e.mine && !e.fits.length && S.ownMap.available ? mapItems(e.account)[0] : null;
    return item ? item.account : '';
  }
  /* The person opened this account: one read of its campaigns, unless one is on its way. */
  function askRead(key) {
    var name = ownName(entryOf(key));
    if (name && window.aclAccountRefresh && !S.reads[name]) readAccount(name, 'attention');
  }
  /* What an opened own account says about its campaigns: being read, why not read, or nothing. */
  function readLine(e, data) {
    var name = ownName(e);
    if (!name || !data.mine) return '';
    var view = S.readsView || {}, row = (view.rows || {})[name] || {}, hold = (view.holds || {})[name];
    if (S.reads[name]) return '<p class="ct-note" role="status">Reading the campaigns of this account…</p>';
    var why = row.state === 'failed' ? row.error || 'unknown reason' : data.listed === false && hold ? hold.reason : '';
    var text = S.unread[name] || (why ? 'The campaigns were not read: ' + firstLine(why)
      : data.listed === false ? 'The campaigns of this account are not read yet.' : '');
    if (!text) return '';
    return '<p class="ct-note' + (why || S.unread[name] ? ' ct-bad' : '') + '" role="status"' + (why ? ' title="' + esc(why) + '"' : '') + '>' + esc(text) +
      (window.aclAccountRefresh ? ' <button type="button" data-ct-reread="' + esc(name) + '" data-f="reread:in:' + esc(e.key) +
        '" aria-label="Retry reading the campaigns of ' + esc(name) + '">Retry</button>' : '') + '</p>';
  }
  function readsSaid() {
    var view = S.readsView || {}, rows = view.rows || {};
    return JSON.stringify([Object.keys(S.reads).sort(), S.unread, view.holds,
      Object.keys(rows).map(function (a) { return rows[a].state === 'failed' ? [a, rows[a].error] : 0; })]);
  }
  /* A read renames rows and moves ad sets to their campaigns. What was in sight is found again by the ad set name. */
  function openNames(account, data) {
    var hand = S.tree.get(account) || new Map(), out = { shown: new Set(), opened: new Set() };
    data.campaigns.forEach(function (c) {
      if (hand.has(c.key) ? !hand.get(c.key) : c.name != null) return;
      data.adsets.forEach(function (a) { if (a.parent === c.key && a.name != null) out.shown.add(a.name); });
    });
    data.adsets.forEach(function (a) { if (a.name != null && hand.get(a.key)) out.opened.add(a.name); });
    return out;
  }
  function keepOpen(account, keep, data) {
    if (!S.tree.has(account)) S.tree.set(account, new Map());
    var hand = S.tree.get(account);
    data.adsets.forEach(function (a) {
      if (keep.shown.has(a.name)) hand.set(a.parent, true);
      if (keep.opened.has(a.name)) hand.set(a.key, true);
    });
  }
  /* A read is over: the opened accounts it belongs to are asked again. What they show stays until the answer. */
  function askAgain(names) {
    S.got.forEach(function (g, key) {
      if (names.indexOf(ownName(entryOf(g.account))) === -1) return;
      S.got.set(key, { state: 'wait', ask: g.ask, account: g.account, asked: g.asked, data: g.data, keep: g.data && openNames(g.account, g.data) });
      if (g.state === 'busy' && g.stop) g.stop.abort();
      S.queue.push(key);
    });
    pump();
  }
  function readsChanged(view) {
    var now = {}, was = S.reads, over = false, said = readsSaid();
    S.readsView = view; S.lost = false;
    (view.queued || []).forEach(function (q) { now[q.account] = true; });
    (view.reading || (view.running ? [view.running] : [])).forEach(function (a) { now[a] = true; });
    S.asking.forEach(function (a) { now[a] = true; });      // not queued yet: this answer can be from before the click
    var rows = view.rows || {}, seen = S.listAt;            // ACL-3759: ended, or read between two questions
    var read = Object.keys(Object.assign({}, was, rows)).filter(function (a) {
      return !now[a] && (was[a] || !!seen && !!(rows[a] || {}).list_at && seen[a] !== rows[a].list_at);
    });
    takeRead(view, was, now);                               // before `retried` forgets the ones that ended
    S.retried.forEach(function (a) { delete S.unread[a]; if (!now[a]) { S.retried.delete(a); over = true; } });
    S.reads = now;
    if (read.length) askAgain(read);
    if (S.data && (document.querySelector('#ct-body tr.ct-inside') && readsSaid() !== said ||
        document.querySelector('#ct-body [data-ct-reread]') && Object.keys(Object.assign({}, was, now)).some(function (a) { return !was[a] !== !now[a]; }))) draw();
    if (over && window.aclWarmHome) window.aclWarmHome.repaint();
    if (over) showWarm();
  }
  /* ACL-3746: a read can leave the profile open: the feed (green dot) and the rows of Manage ask which are. */
  function showWarm() {
    if (window.aclWarmHome) window.aclWarmHome.refresh();
    if (window.aclWarmRefresh) window.aclWarmRefresh();
  }
  /* ACL-3737: a read of an own account is over - its lines of the account map are asked for again, only these. Over =
     it left the queue, or its saved list is newer than the one seen before (a read between two questions). A failed
     one leaves the line as it is; "Retry" takes the whole map by itself. */
  function takeRead(view, was, now) {
    var rows = view.rows || {}, seen = S.listAt, ended = [];
    S.listAt = {};
    Object.keys(rows).forEach(function (a) { S.listAt[a] = rows[a].list_at || ''; });
    Object.keys(Object.assign({}, was, seen ? S.listAt : {})).forEach(function (a) {
      if (now[a] || S.retried.has(a) || (rows[a] || {}).state === 'failed' || !mapItems(a).length) return;
      if (was[a] || seen && seen[a] !== S.listAt[a]) ended.push(a);
    });
    if (ended.length) { takeLines(ended); showWarm(); }
  }
  function takeLines(accounts) {
    var p = pagePeriod(), q = new URLSearchParams(), asked = {}, noted = S.noteSeq;
    if (p.from) q.set('date_from', p.from);
    if (p.to) q.set('date_to', p.to);
    if (p.span) q.set('span', p.span);
    accounts.forEach(function (a) { q.append('account', a); asked[a] = S.lineSeq[a] = (S.lineSeq[a] || 0) + 1; });
    fetch('/api/company-traffic/own?' + q.toString(), { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : Promise.reject(); })
      .then(function (j) {
        readIsland();
        var changed = false;
        (j.items || []).forEach(function (item) {
          if (asked[item.account] !== S.lineSeq[item.account]) return;      // asked again meanwhile
          S.ownMap.items.forEach(function (old, i) {
            if (old.account !== item.account || old.country !== item.country) return;
            if ((S.noted[item.account.trim()] || 0) > noted) item.note = old.note;   // saved after this was asked
            if (JSON.stringify(old) === JSON.stringify(item)) return;
            S.ownMap.items[i] = item;
            changed = true;
          });
        });
        if (!changed) return;
        var node = document.getElementById('ct-own-accounts');
        if (node) S.island = node.textContent = JSON.stringify(S.ownMap);   // the page keeps what is drawn
        draw();
      })
      .catch(function () { /* the line stays as it is until the map is drawn again */ });
  }
  /* The state of the reads cannot be loaded. A read that was asked for stays in `retried`: a later answer ends it. */
  function readsLost() {
    S.lost = true;
    S.reads = {};
    S.asking.forEach(function (a) { S.reads[a] = true; });
    S.retried.forEach(function (a) { if (!S.asking.has(a)) S.unread[a] = 'It is not known whether the account was read.'; });
    if (S.data && document.querySelector('#ct-body [data-ct-reread], #ct-body tr.ct-inside')) draw();
  }

  /* -- own accounts and countries (ACL-3630) -------------------------------- */

  function mapItems(account) { return S.ownMap.items.filter(function (a) { return fold(a.account) === fold(account); }); }
  var ICONS = {
    laptop: '<rect x="5" y="5" width="14" height="10" rx="1"/><path d="M2.5 19h19"/>',
    unlink: '<path d="M12 21s-7-6-7-11a7 7 0 0 1 14 0c0 5-7 11-7 11z"/><path d="M9.5 10h5"/>',
    bin: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>'
  };
  function icon(kind, title, account, cls) {
    return '<button type="button" class="ct-ic' + (cls || '') + '" data-ct-' + kind + ' data-f="own:' + kind + ':' + esc(account) +
      '" title="' + esc(title) + '" aria-label="' + esc(title + ': ' + account) + '"><svg viewBox="0 0 24 24" aria-hidden="true">' +
      ICONS[kind] + '</svg></button>';
  }
  function firstLine(text) { var l = String(text).split('\n')[0].trim(); return l.length > 60 ? l.slice(0, 60) + '…' : l; }

  /* The controls of one own account line. Built again only when what they act on changes. */
  function noteField(kind, key, name, f) {
    return '<span class="amap-acct-note ct-notef" role="button" tabindex="0" data-note-kind="' + kind + '" data-account="' + esc(name.trim()) + '"' +
      (key ? ' data-key="' + esc(key) + '"' : '') + ' data-f="note:' + esc(f) + '" aria-label="Note for ' + esc(name) + '"><span class="amap-note-box"></span></span>';
  }
  function openControl(name, f) {
    return '<span class="aov-open-wrap ct-openw"><button type="button" class="ct-open" data-aov-open="' + esc(name) + '" data-ct-open data-aov-label="Open" data-f="open:' +
      esc(f) + '" hidden>Open</button><span class="ct-opened" role="img" aria-label="Opened" title="Opened" hidden></span>' +
      '<small class="aov-open-msg" role="status" aria-live="polite"></small></span>';
  }
  /* ACL-3635: an account of the lead's team: every control of an own one but the two removals, which are its buyer's. */
  function teamNode(entry) {
    var item = entry.team, sig = JSON.stringify(['team', item.assignment_ref, item.account_name, item.ready]), node = S.acts.get(entry.key);
    if (!node || node._sig !== sig) {
      node = document.createElement('span');
      node.className = 'ct-own-acts';
      node.setAttribute('data-key', entry.key);
      node.innerHTML = noteField('team', item.assignment_ref, item.account_name, entry.key) + (item.ready ? openControl(item.account_name, entry.key) : '') +
        (item.ready && window.aclBuyerHold ? '<span class="ct-icons">' + icon('laptop', 'Open on my laptop', item.account_name) + '</span>' : '') +
        '<small class="ct-nerr" role="alert" hidden></small><small class="ct-ndoubt" hidden></small>';
      node._sig = sig; node._account = item.account_name; node._ref = item.assignment_ref;
      S.acts.set(entry.key, node);
    }
    node._item = item;
    paintNote(node);
    return node;
  }
  var DOUBTS = {
    similar: 'The buyer may not see this note: a similar account name is on their Home, and it is not proven to be the same account.',
    unread: 'The buyer may not see this note: their Home has not read this account yet, so its name there is not known.'
  };

  function actsNode(entry) {
    if (entry.team) return teamNode(entry);
    var items = mapItems(entry.account), item = items[0];
    if (!item) return null;
    var here = items.find(function (a) { return a.key && sameCountry(a, entry.country); });
    var profile = items.some(function (a) { return a.has_profile; });
    var sig = JSON.stringify([item.account, here ? [here.key, here.country] : null, profile]);
    var node = S.acts.get(entry.key);
    if (node && node._sig === sig) { node._item = item; node._here = here; paintNote(node); return node; }
    var name = item.account, open = !profile ? '' : openControl(name, entry.key);
    var laptop = profile && window.aclBuyerHold ? icon('laptop', 'Open on my laptop', name) : '';
    // an account without a profile keeps the room of what it lacks, so the note fields stand in one line
    if (!profile) open = '<span class="ct-gap ct-gap-open"></span>' + (window.aclBuyerHold ? '<span class="ct-gap ct-gap-ic"></span>' : '');
    node = document.createElement('span');
    node.className = 'ct-own-acts';
    node.setAttribute('data-key', entry.key);
    node.innerHTML = noteField('account', '', name, entry.key) + open +
      '<span class="ct-icons">' + laptop + (here ? icon('unlink', 'Remove from ' + here.country, name) : '') +
      icon('bin', 'Remove from ACM', name, ' ct-bin') + '</span>' +
      '<small class="ct-nerr" role="alert" hidden></small>';
    node._sig = sig; node._item = item; node._here = here; node._account = name;
    S.acts.set(entry.key, node);
    paintNote(node);
    return node;
  }
  /* The saved note, or the text that could not be saved with the reason. */
  function paintNote(node) {
    var field = node.querySelector('.ct-notef'), item = node._item;
    var notes = window.aclAccountNotes, bad = notes && (node._ref ? notes.failed(node._ref, 'team') : notes.failed(node._account.trim()));
    var saved = item.note || '', shown = bad && bad.text != null ? bad.text : saved;
    field.setAttribute('data-note', saved);
    field.title = shown;
    field.classList.toggle('empty', !shown);
    field.querySelector('.amap-note-box').textContent = shown ? firstLine(shown) : '';
    var line = node.querySelector('.ct-nerr');
    line.hidden = !node._noteError && !bad;
    line.textContent = bad ? 'Note not saved: ' + bad.error : node._noteError || '';
    var doubt = node.querySelector('.ct-ndoubt');
    if (doubt) { doubt.textContent = saved ? DOUBTS[item.note_doubt] || '' : ''; doubt.hidden = !doubt.textContent; }
  }
  function noteChanged(e) {
    var d = e.detail;
    if (d.kind === 'team') {
      S.team.items.forEach(function (t) { if (t.assignment_ref === d.key && d.text != null && !d.error) t.note = d.text; });
      S.acts.forEach(function (node) { if (node._ref === d.key) { node._noteError = d.error || ''; paintNote(node); } });
      return;
    }
    if (d.kind !== 'account') return;
    if (d.text != null && !d.error) {
      S.noted[d.key] = ++S.noteSeq;
      S.ownMap.items.forEach(function (a) { if (a.account.trim() === d.key) a.note = d.text; });
    }
    S.acts.forEach(function (node) {
      if (node._ref || node._account.trim() !== d.key) return;
      node._item = mapItems(node._account)[0] || node._item;
      node._noteError = d.error || '';
      paintNote(node);
    });
  }

  /* Green dot when the profile is open, "Open" otherwise: the local state of warm_sessions.js. */
  function paintWarm(avail) {
    var on = !!(avail && avail.available);
    S.acts.forEach(function (node) {
      var button = node.querySelector('[data-ct-open]');
      if (!button) return;
      var info = on && avail.accounts && avail.accounts[node._account];
      var opened = !!info && (info.state === 'warm' || info.state === 'open') && button.getAttribute('data-aov-busy') !== '1';
      button.hidden = !on || opened;
      var line = node.querySelector('.aov-open-msg');
      if (node._opened && on && !opened) line.textContent = line.title = '';   // closed since: "Opened." is over
      node._opened = opened;
      node.querySelector('.ct-opened').hidden = !opened;
    });
  }
  function profileAccounts() {
    readIsland();
    return S.ownMap.items.filter(function (a) { return a.has_profile; }).map(function (a) { return a.account; })
      .concat(S.team.items.filter(function (t) { return t.ready; }).map(function (t) { return t.account_name; }));
  }

  /* The running daily budget of an account as the feed knows it; '' when a budget of a running launch is not known. */
  function runningBudget(account) {
    var rows = [];
    S.accounts.forEach(function (e) {
      if (e.mine && !e.fits.length && fold(e.account) === fold(account)) rows = rows.concat(e.rows.filter(function (r) { return !r.stopped; }));
    });
    return budget(rows).replace(/&[a-z#0-9]+;/g, '');
  }
  function unlinkAccount(node, button) {
    var here = node._here;
    window.amapUnlink(here.account, 'country', here.key, button, function () { return window.aclWarmHome.afterTakeOut(); }, here.country);
  }
  function removeAccount(node, button) {
    window.amapRemoveFromAcl(node._account, button, { spending: runningBudget(node._account) });
  }
  /* «Open on my laptop» is the «Open on my PC» of the web site (ACL-3173): the same slot and the same take. */
  function openOnLaptop(node, button) {
    var slot = node.querySelector('.ct-bh'), line = node.querySelector('.ct-aerr');
    if (!slot) {
      slot = window.aclBuyerHold.slot(node._account);
      slot.classList.add('ct-bh');
      if (node._ref) slot.setAttribute('data-bh-team', '1');
      line = document.createElement('small');
      line.className = 'ct-aerr';
      line.setAttribute('role', 'alert');
      node.append(slot, line);
    }
    line.textContent = '';
    button.disabled = true;
    function fail(text) { line.textContent = text; button.disabled = false; }
    window.aclBuyerHold.refresh().then(function (states) {
      var st = states[node._account];
      if (!st || !(st.known || st.coordinated)) return fail('This account cannot be opened on your laptop right now.');
      if (node._ref && st.coordinated && !st.note && !(st.buttons || []).length) return fail('Only the buyer of this account can open it on a laptop.');
      // coordinated by the server, or already taken: the slot shows its own note and buttons
      if (st.coordinated || st.held) { if (st.held) slot.setAttribute('data-bh-open', '1'); window.aclBuyerHold.render(slot, st); button.disabled = false; return null; }
      return window.aclBuyerHold.act(slot, 'take').then(function (data) {
        if (data && data.cancelled) return fail('');
        if (!data || !data.ok) return fail((data && data.error) || 'Transfer unconfirmed. Check ownership before opening the profile.');
        button.disabled = false;
        return null;
      });
    }).catch(function () { fail('Could not reach the dashboard.'); });
  }

  /* The country on the person's map that the feed's country line means. */
  function mapCountry(name) { return (S.ownMap.countries || []).find(function (c) { return sameCountry(c, name); }); }
  function countryNode(name) {
    var node = S.cnodes.get(name);
    if (!node) {
      node = document.createElement('span');
      node.className = 'ct-cnode';
      node.setAttribute('data-country', name);
      node.innerHTML = '<button type="button" class="ct-ic ct-dots" data-ct-menu="' + esc(name) + '" data-f="menu:' + esc(name) +
        '" aria-haspopup="menu" aria-expanded="false" title="Country actions" aria-label="Actions for ' + esc(name) + '">⋯</button>' +
        '<span class="ct-cmsg"><small class="warm-msg" role="status"></small><span class="ct-anchor"></span></span>';
      S.cnodes.set(name, node);
    }
    node.firstChild.setAttribute('aria-expanded', S.menu === name ? 'true' : 'false');
    return node;
  }
  /* Puts the kept controls into the rows just drawn. */
  function attach(scopeEl) {
    var any = false;
    scopeEl.querySelectorAll('[data-ct-acts]').forEach(function (slot) {
      var entry = entryOf(slot.getAttribute('data-ct-acts')), node = entry && actsNode(entry);
      if (node) { slot.replaceWith(node); any = true; }
    });
    scopeEl.querySelectorAll('[data-ct-cm]').forEach(function (slot) { slot.replaceWith(countryNode(slot.getAttribute('data-ct-cm'))); });
    return any;
  }

  /* The accounts of the lead's team in a country that can be opened. */
  function teamIn(name) {
    return S.accounts.filter(function (e) { return e.team && e.team.ready && e.country === name; })
      .map(function (e) { return e.team.account_name; });
  }
  function menuItems(name) {
    var info = mapCountry(name), out = [], avail = window.aclWarmHome && window.aclWarmHome.avail();
    var mine = S.ownMap.items.filter(function (a) { return sameCountry(a, name); });
    var profiles = mine.filter(function (a) { return a.has_profile; }).map(function (a) { return a.account; });
    if (profiles.length && avail && avail.available) {
      var why = !avail.actions ? avail.reason || 'Not available on this computer'
        : window.aclWarmHome.busy() ? 'Profiles are being opened or closed' : '';
      out.push({ label: 'Open profiles for today', why: why, run: function (sink) { window.aclWarmHome.openProfiles(profiles, sink); } });
      out.push({ label: 'Close profiles', why: why, run: function (sink) { window.aclWarmHome.closeProfiles(profiles, sink); } });
    }
    var team = teamIn(name), closable = team.filter(function (t) {
      var state = avail && avail.accounts && avail.accounts[t];
      return state && state.closable;
    });
    if (team.length) {
      var no = !avail || !avail.available || !avail.actions ? (avail && avail.reason) || 'Not available on this computer'
        : window.aclWarmHome.busy() ? 'Profiles are being opened or closed' : closable.length ? '' : 'You have no profile of your team open here';
      out.push({ label: 'Close team profiles', why: no, run: function (sink) { window.aclWarmHome.closeProfiles(closable, sink); } });
    }
    if (!info) return out;
    var link = document.querySelector('.sidebar-link[data-view="country-' + info.slug + '-manage"]');
    if (link && !S.ownMap.other_buyer) out.push({ label: 'Manage', why: '', run: function () { link.click(); } });
    out.push({ label: 'Remove country', danger: true,
      why: S.ownMap.other_buyer ? OTHER_BUYER + ' to remove a country' : '',
      run: function (sink, anchor) { window.amapClose('country', info.key, info.country, info.count, info.elsewhere, anchor); } });
    return out;
  }
  function menuBox() {
    var box = document.getElementById('ct-menu');
    if (!box) {
      box = document.createElement('div');
      box.id = 'ct-menu';
      box.setAttribute('role', 'menu');
      box.hidden = true;
      document.body.appendChild(box);
      box.addEventListener('keydown', menuKey);
    }
    return box;
  }
  function placeMenu() {
    var box = menuBox(), at = document.querySelector('#ct-body [data-ct-menu="' + CSS.escape(S.menu) + '"]');
    if (!at) return closeMenu(false);
    var r = at.getBoundingClientRect();
    box.style.top = (r.bottom + window.scrollY + 4) + 'px';
    box.style.left = Math.max(8, Math.min(r.right, document.documentElement.clientWidth - 8) - box.offsetWidth) + window.scrollX + 'px';
    at.setAttribute('aria-expanded', 'true');
  }
  function openMenu(name) {
    closeMenu(false);
    var items = menuItems(name), box = menuBox();
    if (!items.length) return;
    S.menu = name;
    box.setAttribute('aria-label', 'Actions for ' + name);
    box.textContent = '';
    items.forEach(function (item) {
      var b = document.createElement('button');
      b.type = 'button'; b.setAttribute('role', 'menuitem'); b.tabIndex = -1;
      b.textContent = item.label;
      if (item.danger) b.className = 'ct-danger';
      if (item.why) {
        b.setAttribute('aria-disabled', 'true');
        var small = document.createElement('small'); small.textContent = item.why; b.appendChild(small);
      }
      b.addEventListener('click', function () {
        if (item.why) return;
        var node = countryNode(name), anchor = node.querySelector('.ct-anchor');
        closeMenu(true);
        window.aclInlineError && window.aclInlineError(anchor, '');
        item.run({ warmMsg: function () { return node.querySelector('.warm-msg'); } }, anchor);
      });
      box.appendChild(b);
    });
    box.hidden = false;
    placeMenu();
    box.firstChild.focus({ preventScroll: true });
  }
  function closeMenu(refocus) {
    var name = S.menu, box = document.getElementById('ct-menu');
    S.menu = '';
    if (box) box.hidden = true;
    var node = S.cnodes.get(name);
    if (!node) return;
    node.firstChild.setAttribute('aria-expanded', 'false');
    if (refocus && node.isConnected) node.firstChild.focus({ preventScroll: true });
  }
  function menuKey(e) {
    var items = Array.from(menuBox().children), n = items.indexOf(document.activeElement);
    var to = { ArrowDown: n + 1, ArrowUp: n - 1 + items.length, Home: 0, End: items.length - 1 }[e.key];
    if (to !== undefined) { e.preventDefault(); items[to % items.length].focus(); }
    else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeMenu(true); }
    else if (e.key === 'Tab') closeMenu(true);
  }

  /* -- search and the row above the list (ACL-3630) ------------------------- */

  /* Own accounts by name and profile (the statistics name), every other account by name. */
  function found(e) {
    if (!S.q.length) return true;
    var names = [e.account];
    if (e.mine) {
      mapItems(e.account).forEach(function (a) { names.push(a.alias); });
      names.push(e.alias);
      e.rows.concat(e.late).forEach(function (r) { names.push(r.account); });
    }
    var hay = fold(names.join(' '));
    return S.q.every(function (w) { return hay.indexOf(w) !== -1; });
  }
  function search(value) {
    S.q = fold(value).split(/\s+/).filter(Boolean);
    // Search opens countries. An account whose contents were never read shows the feed's rows: search asks nothing.
    var unread = function (key) { var e = entryOf(key); return !e || !asksOf(e).every(function (a) { return S.got.has(a.key); }); };
    S.openAccounts.forEach(function (mode, key) { if (mode === 'full' && unread(key)) S.openAccounts.set(key, 'rows'); });
    S.reopened.forEach(function (key) { if (unread(key)) S.reopened.delete(key); });
    draw();
  }
  function hiddenByFilters() {
    var who = function (e) { return JSON.stringify([e.buyer, fold(e.account)]); };
    var seen = new Set(accountsShown().filter(found).map(who));
    return new Set(S.accounts.filter(found).map(who).filter(function (k) { return !seen.has(k); })).size;
  }
  function showAllFound() {
    S.market = 'All'; S.teams.clear(); S.picked.clear(); S.advice = ''; S.own = '';
    draw();
    var box = document.getElementById('ct-search');
    if (box) box.focus({ preventScroll: true });
  }

  /* The server adds and removes for the buyer chosen in Workspace, and this list is of the person's own accounts. */
  var OTHER_BUYER = 'Choose your own name in Workspace';
  var tools = null;
  function toolsNode() {
    if (tools) return tools;
    tools = document.createElement('div');
    tools.className = 'ct-acts ct-tools';
    tools.innerHTML = '<input type="search" id="ct-search" data-f="search" placeholder="Find account or profile" aria-label="Find account or profile" autocomplete="off" spellcheck="false">' +
      '<button type="button" data-ct-add data-f="add">Add account</button>' +
      '<button type="button" data-ct-newcountry data-f="newcountry" aria-expanded="false" aria-controls="ct-addc">Add country</button>' +
      '<span class="ct-addc" id="ct-addc" hidden><input type="text" id="ct-new-country" data-f="new-country" placeholder="New country" aria-label="New country">' +
      '<select id="ct-new-country-acc" data-f="new-country-acc" aria-label="Account for the new country"></select>' +
      '<button type="button" data-ct-savecountry data-f="save-country">Add</button><span class="amap-msg" id="ct-new-msg" role="status"></span></span>' +
      '<button type="button" data-ct-fold="open" data-f="fold:open">Expand all</button>' +
      '<button type="button" data-ct-fold="closed" data-f="fold:closed">Collapse all</button>' +
      '<small class="ct-muted ct-otherb" id="ct-otherb" hidden>' + OTHER_BUYER + ' to add accounts and countries.</small>' +
      '<p class="ct-found" role="status"></p>';
    var box = tools.querySelector('#ct-search');
    box.addEventListener('input', function () { search(box.value); });
    box.addEventListener('keydown', function (e) { if (e.key === 'Escape' && box.value) { box.value = ''; search(''); } });
    tools.querySelector('#ct-addc').addEventListener('keydown', function (e) {
      if (e.key === 'Enter' && e.target.tagName === 'INPUT') saveCountry();
      if (e.key === 'Escape') { toggleCountry(false); tools.querySelector('[data-ct-newcountry]').focus(); }
    });
    return tools;
  }
  function paintTools() {
    var node = toolsNode(), map = S.ownMap;
    node.hidden = S.view !== 'list';
    node.querySelector('[data-ct-add]').hidden = !map.available || !document.querySelector('#ual-root, #ua-root');
    var canAdd = map.available && !(window.ACL_WEB && map.empty);
    node.querySelector('[data-ct-newcountry]').hidden = !canAdd;
    if (!canAdd || map.other_buyer) toggleCountry(false);
    ['add', 'newcountry'].forEach(function (what) {
      var b = node.querySelector('[data-ct-' + what + ']');
      b.disabled = !!map.other_buyer;
      if (map.other_buyer) b.setAttribute('aria-describedby', 'ct-otherb'); else b.removeAttribute('aria-describedby');
    });
    node.querySelector('.ct-otherb').hidden = !map.other_buyer || !canAdd;
    var select = node.querySelector('#ct-new-country-acc'), choices = JSON.stringify(map.choices || []);
    if (select._choices !== choices) {
      var chosen = select.value;
      select._choices = choices;
      select.textContent = '';
      select.add(new Option('no account yet', ''));
      (map.choices || []).forEach(function (a) { select.add(new Option(a, a)); });
      select.value = chosen;
      if (select.selectedIndex < 0) select.value = '';
    }
    var hidden = S.q.length ? hiddenByFilters() : 0, line = node.querySelector('.ct-found');
    var html = hidden ? plural(hidden, 'matching account') + (hidden === 1 ? ' is' : ' are') +
      ' hidden by the filters. <button type="button" data-ct-unfilter data-f="unfilter">Show all</button>' : '';
    if (line.innerHTML !== html) line.innerHTML = html;
    line.hidden = !html;
  }
  function toggleCountry(open) {
    var box = tools.querySelector('#ct-addc');
    box.hidden = !open;
    tools.querySelector('[data-ct-newcountry]').setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) tools.querySelector('#ct-new-country').focus();
  }
  function saveCountry() {
    window.amapAddCountry({ name: tools.querySelector('#ct-new-country'), acc: tools.querySelector('#ct-new-country-acc'),
      msg: tools.querySelector('#ct-new-msg') });
  }
  function campaignRow(r) {
    return '<tr class="ct-row' + mineClass(r) + '"><td class="ct-l ct-in" title="' + esc(launchName(r) + ' · ' + r.account) + '"><b>' +
      esc(launchName(r)) + '</b>' + phoneLine(who(r), [r]) + '<td class="ct-l">' +
      who(r) + numbers([r]) +
      '<td>' + (r.budget_day == null ? '' : money(r.budget_day, r.currency)) + '<td class="ct-last">' +
      (r.advice === 'check' ? checkChip(r) + ' ' : '') + actions(r) + (S.why.has(whyKey(r)) && r.advice === 'check' ? whyLine(r) : '') + '</tr>';
  }
  /* A phone has no hover: a press on «Check CPL» says why under it. */
  function whyKey(r) { return JSON.stringify([r.country, r.buyer, r.account, r.adset, r.currency]); }
  function whyLine(r) { return '<span class="ct-why">' + checkReason(r) + '</span>'; }
  function checkChip(r, place) {
    var id = whyKey(r) + (place || ''), key = esc(id);
    return '<button type="button" class="ct-chk" data-ct-why="' + key + '" data-f="why:' + key + '" aria-expanded="' + S.why.has(id) +
      '" title="' + checkReason(r) + '">Check CPL</button>';
  }
  function toggleWhy(button) {
    var key = button.getAttribute('data-ct-why'), cell = button.closest('td');
    flip(S.why, key);
    var open = S.why.has(key), old = cell.querySelector('.ct-why');
    button.setAttribute('aria-expanded', open);
    if (old) old.remove();
    if (open) cell.insertAdjacentHTML('beforeend', '<span class="ct-why">' + esc(button.title) + '</span>');
  }

  /* -- inside an account (ACL-3629) ---------------------------------------- */

  /* Something to show: traffic, or an own account, which can have saved campaigns. */
  function expandable(g) { return !!(g.rows.length || g.late.length || ((g.mine || g.team) && readable(g))); }
  /* The server is asked by account and buyer names; a line without one of them shows the feed's rows only. */
  function readable(g) { return !!(g.account && g.buyer); }
  /* '' closed, 'rows' the campaign rows of the feed (nothing is asked), 'full' opened by the person: the tabs. */
  function modeOf(g) {
    var mode = !S.advice ? S.openAccounts.get(g.key) || '' : S.shut.has(g.key) ? '' : S.reopened.has(g.key) ? 'full' : 'rows';
    return mode === 'full' && !readable(g) ? 'rows' : mode;
  }
  function openAs(key, mode) {
    if (S.advice) {
      if (mode) S.shut.delete(key); else S.shut.add(key);
      if (mode === 'full') S.reopened.add(key); else S.reopened.delete(key);
    } else if (mode) S.openAccounts.set(key, mode); else S.openAccounts.delete(key);
  }
  function entryOf(key) { return S.accounts.find(function (x) { return x.key === key; }); }
  /* One request per statistics name (and country) the account's traffic stands under, mostly one. */
  function asksOf(e) {
    var seen = new Map();
    e.rows.concat(e.late).forEach(function (r) { seen.set(JSON.stringify([e.buyer, r.account, r.country]), [r.account, e.buyer, r.country]); });
    var country = e.country === TEAM ? '' : e.country;
    if (!seen.size) seen.set(JSON.stringify([e.buyer, e.account, country]), [e.account, e.buyer, country]);
    var asks = Array.from(seen, function (x) { return { key: x[0], account: x[1][0], buyer: x[1][1], country: x[1][2] }; });
    // The names read together: traffic under one of them is on the screen, so it makes no number of another doubtful.
    asks.forEach(function (a) {
      a.also = asks.filter(function (b) { return b !== a && b.country === a.country; }).map(function (b) { return b.account; });
      a.ref = e.team ? e.team.assignment_ref : '';
      a.key = JSON.stringify([a.key, a.also, a.ref]);
    });
    return asks;
  }
  /* What is known about the account now; asks for what is missing. Called only while its tabs are drawn. */
  function contents(e) {
    var parts = asksOf(e).map(function (ask) {
      var got = S.got.get(ask.key);
      if (!got) {
        got = { state: 'wait', ask: ask, account: e.key, asked: askedFor() };
        S.got.set(ask.key, got);
        S.queue.push(ask.key);
        pump();
      }
      return got;
    });
    // ACL-3759: a part that is being asked again keeps showing its last answer
    var bad = parts.find(function (p) { return p.state === 'error' && !p.data; });
    if (bad) return { state: 'error', error: bad.error };
    if (parts.some(function (p) { return !p.data; })) return { state: 'busy' };
    return { state: 'ok', data: parts.length === 1 ? parts[0].data : merged(parts.map(function (p) { return p.data; })) };
  }
  function pump() {
    while (S.busy < ASKS && S.queue.length) {
      var key = S.queue.shift(), got = S.got.get(key);
      if (!got || got.state !== 'wait') continue;
      // closed again while it was waiting for its turn: not asked
      if ((S.advice ? !S.reopened.has(got.account) : S.openAccounts.get(got.account) !== 'full')) { S.got.delete(key); continue; }
      ask(key, got);
    }
  }
  function ask(key, got) {
    var period = S.data.period || {}, seq = S.seq;
    var q = new URLSearchParams({ account: got.ask.account, buyer: got.ask.buyer, country: got.ask.country });
    got.ask.also.forEach(function (name) { q.append('also', name); });
    if (got.ask.ref) q.set('ref', got.ask.ref);
    if (period.from) q.set('date_from', period.from);
    if (period.to) q.set('date_to', period.to);
    if (period.span) q.set('span', period.span);
    got.state = 'busy';
    got.stop = window.AbortController ? new AbortController() : null;
    S.busy++;
    fetch('/api/company-traffic/account?' + q.toString(), { credentials: 'same-origin', cache: 'no-store', signal: got.stop ? got.stop.signal : undefined })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) {
          if (!r.ok || !j.campaigns || !j.adsets || !j.ads) throw new Error(j.error || '');
          return j;
        });
      })
      .then(function (data) {
        got.state = 'ok'; got.data = data;
        if (got.keep && S.got.get(key) === got) keepOpen(got.account, got.keep, data);
      },
        function (e) {
          got.state = 'error';
          got.error = e && e.message && !(e instanceof TypeError) ? e.message : 'The account could not be read.';
        })
      .then(function () {
        S.busy--;
        if (S.got.get(key) === got) {
          // the feed is being read again: an answer for the data before it is never drawn
          if (seq !== S.seq) S.got.delete(key); else draw();
        }
        pump();
      });
  }
  /* What an answer for an account belongs to: the chosen days and the report that is on the page. */
  function askedFor() { return JSON.stringify([S.report, pagePeriod()]); }
  /* Without the traffic no new feed data comes to replace the answers: those of other days or an older report go. */
  function forgetOld() {
    S.got.forEach(function (g, key) {
      if (g.asked === askedFor()) return;
      S.got.delete(key);
      if (g.state === 'busy' && g.stop) g.stop.abort();
    });
  }
  /* New feed data: every kept answer and every waiting request belongs to the old one. An account that was opened
     before the first traffic (`first`) keeps its answer when it is of the same days and the same report. */
  function forgetContents(first, data) {
    var old = Array.from(S.got.values()), days = data.period || {};
    S.got.forEach(function (g, key) {
      var p = g.state === 'ok' && g.data.period;
      if (!(first && p && p.from === days.from && p.to === days.to && g.asked === askedFor() && g.data.stats_available === data.stats_available &&
          (g.data.stats_time || null) === (data.stats_time || null))) S.got.delete(key);
    });
    S.queue = [];
    old.forEach(function (g) { if (g.state === 'busy' && g.stop) g.stop.abort(); });
  }
  /* Answers for several statistics names of one account: the same saved item is one row, its numbers added up. */
  function merged(list) {
    function every(field) { return list.every(function (d) { return d[field]; }); }
    // an account under two statistics names is still managed: each command goes to the saved account of its item
    var out = { names: 'ok', mine: every('mine'), team: every('team'), listed: list.some(function (d) { return d.listed !== false; }), saved_partial: list.some(function (d) { return d.saved_partial; }),
      team_error: (list.find(function (d) { return d.team_error; }) || {}).team_error || '' };
    ['incomplete', 'unavailable'].forEach(function (state) { if (list.some(function (d) { return d.names === state; })) out.names = state; });
    TABS.forEach(function (t) {
      var items = new Map();
      list.forEach(function (d) {
        d[t[0]].forEach(function (item) {
          var had = items.get(item.key);
          if (!had) return items.set(item.key, Object.assign({}, item));
          if (had.currency !== item.currency && had.spend && item.spend) had.spend = had.net = null, had.mixed = true;
          else if (!had.spend && item.spend) had.currency = item.currency;
          ['spend', 'leads', 'ftds', 'net'].forEach(function (f) {
            if (item[f] != null && !(had.mixed && (f === 'spend' || f === 'net'))) had[f] = (had[f] || 0) + item[f];
          });
          had.unsure = had.unsure || item.unsure;
          if (item.goal != null && had.goal != null && item.goal !== had.goal) had.goals = true;
          had.goal = had.goals ? null : had.goal == null ? item.goal : had.goal;   // two goals: none is judged by, whatever comes next
          had.cpl = had.spend > 0 && had.leads > 0 ? had.spend / had.leads : null;
          had.cpa = had.spend > 0 && had.ftds > 0 ? had.spend / had.ftds : null;
        });
      });
      out[t[0]] = Array.from(items.values()).sort(function (a, b) { return (a.name == null) - (b.name == null) || (b.spend || 0) - (a.spend || 0); });
    });
    return out;
  }

  /* An ad set name as the server compares it with the saved list: spaces collapsed, cut at 160. */
  function plain(name) { return String(name || '').replace(/\s+/g, ' ').trim().slice(0, 160).trim(); }
  /* Which ad set of the answer each campaign row of the feed means: its actions go there. `left` have no ad set. */
  function actionRows(e, data) {
    var at = new Map(), left = [], names = new Map();
    function better(a) { return (a.key.indexOf('s:name:') === 0 ? 2 : 0) + (a.spend > 0 ? 1 : 0); }
    function keep(name, a) {
      var had = names.get(name);
      if (!had || better(a) > better(had)) names.set(name, a);
    }
    // The exact name first ("="); the shortened one only among the ad sets no other row means exactly.
    var exact = new Set(e.rows.filter(function (r) { return r.matched; }).map(function (r) { return r.adset; }));
    data.adsets.forEach(function (a) {
      if (a.name != null) keep('=' + a.name, a);
      if (a.name == null || !exact.has(a.name)) keep(a.name == null ? '' : '~' + plain(a.name), a);
    });
    e.rows.forEach(function (r) {
      var item = r.matched ? names.get('=' + r.adset) || names.get('~' + plain(r.adset)) : names.get('');
      if (!item) { left.push(r); return; }
      var list = at.get(item.key) || [];
      // one set of buttons per ad set name; of two currencies the one with an advice
      var same = list.findIndex(function (x) { return x.adset === r.adset; });
      if (same === -1) list.push(r); else if (!list[same].advice) list[same] = r;
      at.set(item.key, list);
    });
    return { at: at, left: left };
  }

  function chipWhy(key, label, why) {
    var id = esc(key);
    return '<button type="button" class="ct-chk" data-ct-why="' + id + '" data-f="why:' + id + '" aria-expanded="' + S.why.has(key) +
      '" title="' + why + '">' + label + '</button>' + (S.why.has(key) ? '<span class="ct-why">' + why + '</span>' : '');
  }
  function itemNumbers(x) {
    function amount(n) { return n == null ? '—' : money(n, x.currency); }
    return [amount(x.spend), x.leads == null ? '—' : x.leads.toLocaleString('en-US'), x.ftds == null ? '—' : x.ftds.toLocaleString('en-US'),
      amount(x.cpl), amount(x.cpa), x.leads > 0 && x.ftds != null ? (x.ftds / x.leads * 100).toFixed(1) + '%' : '—', amount(x.net),
      amount(x.net != null && x.ftds > 0 ? x.net / x.ftds : null)];
  }
  function itemLine(x) {
    var n = itemNumbers(x);
    return '<span class="ct-nums"><span>' + n[1] + ' leads · ' + n[2] + ' FTDs · CR ' + n[5] + ' · CPL ' + n[3] + ' · CPA ' + n[4] +
      ' · Spend ' + n[0] + ' · Net Deposit ' + n[6] + ' · PV ' + n[7] + '</span></span>';
  }
  function ownBudget(x) {
    var b = x.budget;
    if (!b || b.amount == null || (b.kind !== 'daily' && b.kind !== 'lifetime')) return '';
    return money(b.amount, b.currency) + (b.kind === 'lifetime' ? ' <span class="ct-muted">lifetime</span>' : '');
  }
  function paused(x) { return /PAUSED/.test(x.status + ' ' + x.effective_status) ? ' <span class="ct-stopped">Paused</span>' : ''; }

  /* The muted line under a name: where the item stands; campaigns of one name are told apart by their ad sets. */
  function underName(kind, x, data, nested) {
    if (nested) return '';                                    // its campaign or ad set is the row above
    if (kind === 'campaigns') {
      var same = data.campaigns.filter(function (c) { return c.name === x.name; });
      if (x.name == null || same.length < 2) return '';
      var sets = data.adsets.filter(function (a) { return a.parent === x.key; }).map(function (a) { return a.name == null ? UNNAMED.adsets : a.name; });
      return (same.indexOf(x) + 1) + ' of ' + same.length + ' with this name · ' + (!sets.length ? 'No ad sets'
        : 'Ad sets: ' + sets.slice(0, NAMED).join(', ') + (sets.length > NAMED ? ' and ' + (sets.length - NAMED) + ' more' : ''));
    }
    var above = kind === 'adsets' ? 'campaigns' : 'adsets';
    var parent = data[above].find(function (p) { return p.key === x.parent; });
    return !parent ? '' : (kind === 'adsets' ? 'Campaign: ' : 'Ad set: ') + (parent.name == null ? 'name not known' : parent.name);
  }

  /* ACL-3682: the rows of a tab from top to bottom. On Campaigns an opened campaign is followed by its ad sets and an
     opened ad set by its ads, found by the key of the parent; `rest` is the button for more of them.
     A campaign without a known name says nothing by itself, so it starts opened: the names of its ad sets are seen at once. */
  function rowsOf(e, kind, data) {
    var out = [], tree = kind === 'campaigns', hand = S.tree.get(e.key) || new Map(), under = new Map();
    if (tree) data.adsets.concat(data.ads).forEach(function (x) {
      if (under.has(x.parent)) under.get(x.parent).push(x); else under.set(x.parent, [x]);
    });
    function add(level, items, depth, more) {
      var shown = S.more[more] || ROWS;
      items.slice(0, shown).forEach(function (x) {
        var kids = tree && level !== 'ads' ? under.get(x.key) || [] : null;
        var node = { kind: level, x: x, depth: depth, kids: kids && kids.length, open: !!(kids && kids.length) &&
          (hand.has(x.key) ? hand.get(x.key) : level === 'campaigns' && x.name == null) };
        out.push(node);
        if (node.open) add(level === 'campaigns' ? 'adsets' : 'ads', kids, depth + 1, 'in:' + e.key + x.key);
      });
      if (depth && items.length > shown) out.push({ rest: items.length - shown, more: more, depth: depth });
    }
    add(kind, data[kind], 0, 'tab:' + e.key + kind);
    return out;
  }
  function moreItems(more, left) {
    return '<button type="button" class="ct-more" data-ct-items="' + esc(more) + '" data-f="more:' + esc(more) + '">Show ' +
      (left > STEP ? STEP + ' more of ' + left.toLocaleString('en-US') : left + ' more') + '</button>';
  }
  function arrow(e, node) {
    if (node.kids == null) return '';
    if (!node.kids) return '<span class="ct-branch"></span>';
    var name = node.x.name == null ? UNNAMED[node.kind] : node.x.name;
    return '<button type="button" class="ct-branch" data-ct-tree="' + esc(node.x.key) + '" data-ct-of="' + esc(e.key) + '" data-f="' + esc('tree:' + e.key + node.x.key) +
      '" aria-expanded="' + node.open + '" aria-label="' + esc((node.kind === 'campaigns' ? 'Ad sets of the campaign ' : 'Ads of the ad set ') + name) + '">' +
      '<span aria-hidden="true">' + (node.open ? '▾' : '▸') + '</span></button>';
  }

  function itemRow(e, node, data, found, manage) {
    var kind = node.kind, x = node.x, place = node.depth ? '|' + x.key : '', rows = [], elsewhere = [], many = 0, budgetCell = ownBudget(x), end = '';
    if (kind === 'adsets') rows = found.at.get(x.key) || [];
    if (kind === 'campaigns') {
      var sets = data.adsets.filter(function (a) { return a.parent === x.key; });
      var theirs = [];
      many = sets.length;
      sets.forEach(function (a) { theirs = theirs.concat(found.at.get(a.key) || []); });
      // a campaign of one ad set is that ad set: its buttons stand here too
      if (x.name != null && sets.length === 1 && theirs.length === 1) { rows = theirs; budgetCell = budgetCell || ownBudget(sets[0]); }
      else elsewhere = theirs;
    }
    if (!budgetCell && rows.length && rows[0].budget_day != null) budgetCell = money(rows[0].budget_day, rows[0].currency);
    // ACL-3631: an own saved item is switched, raised and stopped by its id; the statistics row gives Duplicate only.
    // Statistics with a short name can bring items of another own account here: those get no controls.
    var foreign = manage && x.id && !manage.own(x), only = manage && x.id ? 'duplicate' : '';
    // Ad sets of an unknown campaign can be of several campaigns: each is copied on Ad sets, not together here.
    var mixed = x.name == null && many > 1;
    if (manage) manage.rows(x, mixed ? [] : rows.concat(elsewhere), many);
    rows.forEach(function (r) {
      end += (r.advice === 'check' ? checkChip(r, place) + ' ' : '') + actions(r, only, 0, place) + (r.advice === 'check' && S.why.has(whyKey(r) + place) ? whyLine(r) : '');
    });
    if (elsewhere.length) {
      // under an opened campaign its ad sets stand with their buttons
      end = (node.open ? '' : '<button type="button" class="ct-link" data-ct-tab="adsets" data-ct-of="' + esc(e.key) + '" data-f="to:' + esc(e.key + x.key) + '">' +
        (counts(elsewhere, true) || 'Actions') + ' <span class="ct-muted">on Ad sets</span></button>') +
        (mixed ? '' : actions(elsewhere[0], 'duplicate', many, '', true));              // Raise and Stop stay on Ad sets
    }
    if (manage) { end = manage.actions(x, rows.concat(elsewhere)) + end; budgetCell = manage.budget(x, budgetCell); }
    var name = x.name == null ? UNNAMED[kind] : x.name, under = underName(kind, x, data, node.depth);
    var doubt = !x.unsure ? '' : ' ' + chipWhy('unsure:' + e.key + x.key, x.spend == null ? 'Numbers unknown' : 'May be more', x.spend == null ? NO_NUMBERS : SOME_NUMBERS);
    return '<tr class="ct-it' + (node.depth ? ' ct-d' + node.depth : '') + '" tabindex="-1" data-key="' + esc(x.key) + '"><td class="ct-l" title="' + esc(name) + '"><div class="ct-hang"><span>' +
      (manage ? manage.lead(x, arrow(e, node)) : arrow(e, node)) + '</span><div><b>' + esc(name) + '</b>' + paused(x) +
      (node.kids ? ' <span class="ct-muted ct-kids">' + plural(node.kids, kind === 'campaigns' ? 'ad set' : 'ad') + '</span>' : '') +
      (foreign ? '<span class="ct-under">In another account: ' + esc(x.account) + '. Manage it there.</span>' : '') +
      (under ? '<span class="ct-under">' + esc(under) + '</span>' : '') +
      (x.key === 's:unknown' && x.spend !== 0 ? '<span class="ct-under">The statistics do not name the ad set of this spend.</span>' : '') + changedBy(x) + doubt + (manage ? manage.note(x) : '') + '</div></div>' + itemLine(x) +
      itemNumbers(x).map(function (n, i) { return (n === '—' && x.unsure ? '<td title="' + NO_NUMBERS + '">' : '<td>') + (i === 3 || i === 4 ? whole(n) : n); }).join('') +
      '<td>' + budgetCell + '<td class="ct-last">' + end + '</tr>';
  }

  /* ACL-3656: the last change of a row, when another person made it. */
  function changedBy(x) {
    if (!x.changed) return '';
    var at = new Date(x.changed.at);
    return '<span class="ct-under">Changed by ' + esc(x.changed.by) +
      (isNaN(at) ? '' : ', ' + at.toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })) + '</span>';
  }

  /* ACL-3631: the viewer's own account that is on the map is managed here (feed_manage.js); ACL-3635: a lead's team account. */
  function managed(e, data) {
    if (e.team) return !!(window.aclFeedManage && data.team && e.team.ready);
    return !!(window.aclFeedManage && e.mine && data.mine && !e.fits.length && S.ownMap.available && mapItems(e.account).length);
  }
  function panel(e, kind, data, manage, nodes) {
    var items = data[kind], more = 'tab:' + e.key + kind, shown = S.more[more] || ROWS;
    var found = actionRows(e, data);
    var html = !items.length ? '<p class="ct-note">No ' + TABS.find(function (t) { return t[0] === kind; })[1].toLowerCase() + ' for this period.</p>'
      : '<table class="ct-items"><colgroup>' + '<col>'.repeat(11) + '</colgroup><thead><tr><th scope="col" class="ct-l">Name<th scope="col">Spend<th scope="col">Leads' +
        '<th scope="col">FTDs<th scope="col">CPL<th scope="col">CPA<th scope="col">CR<th scope="col">Net Deposit<th scope="col">PV<th scope="col">Budget / day' +
        '<th scope="col"><span class="ct-sr">Actions</span></tr></thead><tbody>' +
        nodes.map(function (n) {
          return n.rest ? '<tr class="ct-d' + n.depth + '"><td class="ct-l" colspan="11">' + moreItems(n.more, n.rest) + '</tr>' : itemRow(e, n, data, found, manage);
        }).join('') + '</tbody></table>';
    if (items.length > shown) html += moreItems(more, items.length - shown);
    // A feed row whose ad set the answer does not have keeps its buttons.
    if (kind === 'adsets' && found.left.length) {
      html += found.left.map(function (r) {
        return '<div class="ct-left"><span><b>' + esc(launchName(r)) + '</b> <span class="ct-muted">from statistics</span></span>' +
          (r.advice === 'check' ? checkChip(r) : '') + actions(r) + '</div>';
      }).join('');
    }
    return html;
  }

  /* The full-width row under an account the person opened. */
  function inside(e, got) {
    var key = esc(e.key), n = S.accounts.indexOf(e), html;
    if (got.state === 'busy') html = '<p class="ct-note" role="status">Loading campaigns, ad sets and ads…</p>';
    else if (got.state === 'error') {
      html = '<p class="ct-note ct-bad" role="alert">' + esc(got.error) + ' <button type="button" data-ct-again="' + key + '" data-f="again:' + key + '">Retry</button></p>';
    } else {
      var data = got.data, chosen = S.tab.get(e.key) || 'campaigns', words = [];
      if (S.advice) words.push('Everything in this account is shown, not only ' + ADVICE.find(function (a) { return a[0] === S.advice; })[1] + '.');
      if (data.names === 'incomplete') words.push('The campaign history is incomplete: older campaigns are not loaded. Some campaign names could not be checked; those ad sets are under “Campaign name not known”.');
      if (data.names === 'unavailable') words.push('Campaign names could not be loaded. Ad sets and ads are shown.');
      if (e.team && data.team_error) words.push('This account cannot be managed here now: ' + esc(data.team_error));
      if (data.saved_partial) words.push('The saved campaign list of this account is not complete.');
      var nodes = rowsOf(e, chosen, data);
      var manage = managed(e, data) ? window.aclFeedManage.panel(e.key, data, nodes.filter(function (n) { return n.x; })) : null;
      var table = panel(e, chosen, data, manage, nodes);                 // drawn first: the bar counts the rows on the screen
      html = readLine(e, data) + words.map(function (w) { return '<p class="ct-note">' + w + '</p>'; }).join('') +
        '<div class="ct-fm-top"><div class="ct-tabs" role="tablist" aria-label="Contents of ' + esc(e.account) + '">' + TABS.map(function (t) {
          var on = chosen === t[0];
          return '<button type="button" role="tab" id="ct-tab-' + n + '-' + t[0] + '" aria-controls="ct-panel-' + n + '-' + t[0] + '" aria-selected="' + on +
            '" tabindex="' + (on ? 0 : -1) + '" data-ct-tab="' + t[0] + '" data-ct-of="' + key + '" data-f="tab:' + t[0] + ':' + key + '">' +
            t[1] + ' ' + data[t[0]].length + '</button>';
        }).join('') + '</div>' + (manage ? manage.bar() : '') + '</div>' + TABS.map(function (t) {
          return '<div role="tabpanel" id="ct-panel-' + n + '-' + t[0] + '" aria-labelledby="ct-tab-' + n + '-' + t[0] + '"' +
            (chosen === t[0] ? '>' + table : ' hidden>') + '</div>';
        }).join('');
    }
    return '<tr class="ct-inside" data-of="' + key + '"><td class="ct-l ct-cell" colspan="12">' + html + '</tr>';
  }
  function chooseTab(key, tab) {
    S.tab.set(key, tab);
    draw();
    var at = document.querySelector('#ct-body [data-f="' + CSS.escape('tab:' + tab + ':' + key) + '"]');
    if (at) at.focus({ preventScroll: true });
  }

  /* One table row that is not built yet: its data-f and how to make its HTML. */
  function line(f, make) { return { f: f, make: make }; }
  /* «Add account» in an empty country: there and off exactly when the one above the list is. */
  function addButton(country) {
    if (!S.ownMap.available || !document.querySelector('#ual-root, #ua-root')) return 'Put an account here from Available accounts below.';
    var add = '<button type="button" data-ct-add data-f="add:' + esc(country) + '"' + (S.ownMap.other_buyer ? ' disabled aria-describedby="ct-otherb"' : '') + '>Add account</button>';
    return notOnMap(country) ? '<span class="ct-muted">' + esc(country) + ' is not on your map, but your accounts recorded spend here for these dates.</span> ' + add : add;
  }

  /* The table rows of one open country. Closed accounts have no campaign rows. */
  function countryRows(country, accounts) {
    var out = [], groups = sortAccounts(accounts), key = 'in:' + country, shown = S.more[key] || S.q.length ? groups.length : ROWS;
    groups.slice(0, shown).forEach(function (g) {
      var mode = expandable(g) ? modeOf(g) : '';
      out.push(line('account:' + g.key, function () { return accountRow(g, mode); }));
      var red = reasonOf(g);
      if (red) out.push(line('reread:' + g.key, function () { return reasonRow(g, red); }));
      if (!mode) return;
      if (mode === 'full') {
        var entry = entryOf(g.key), got = contents(entry);
        out.push(line('inside:' + g.key, function () { return inside(entry, got); }));
        if (got.state === 'ok') return;          // until then the rows of the feed stay where they were
      }
      if (!g.rows.length) return;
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
    var html = '<div class="ct-acts">' + (S.data.offline ? '' : '<span class="ct-set" role="group" aria-label="Show campaigns by advice">' + acts + '</span>');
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
    var accounts = accountsShown().filter(found);
    var groups = byCountry(accounts), rows = [], rest = [];
    if (!groups.length) return '<div class="ct-card ct-none">' + emptyWords() + '</div>';
    groups.forEach(function (g) { rows = rows.concat(g.rows); rest = rest.concat(g.late); });
    // a country opened before the traffic came is the person's choice
    if (!S.openSet && rows.length) { S.openSet = true; if (!S.open.size) S.open.add(groups[0].country); }
    var lines = [], bare = emptyCountries();
    groups.forEach(function (g) {
      var country = g.country, own = g.rows, open = !!(S.advice || S.own || S.q.length) || S.open.has(country);
      lines.push(line('country:' + country, function () {
        var mine = g.accounts.length ? ownOf(g.accounts) : noAccounts(country), traffic = own.length || g.late.length;
        return '<tr class="ct-group"><td class="ct-l"><button type="button" class="ct-x" data-ct-country="' + esc(country) + '" data-f="country:' + esc(country) +
          '" aria-expanded="' + open + '">' + (open ? '▾' : '▸') + '&nbsp; ' + flag(country) + esc(country) + '</button>' + (own.length || !g.late.length ? '' : STOPPED) +
          phoneLine(mine, own, g.late) + '<td class="ct-l ct-owner">' + mine + (traffic ? numbers(own, g.late) : NONE) + '<td>' + budget(own) +
          '<td class="ct-last">' + counts(own, true) + (menuItems(country).length || mapCountry(country) ? '<span data-ct-cm="' + esc(country) + '"></span>' : '') + '</tr>';
      }));
      if (open) lines = lines.concat(countryRows(country, g.accounts));     // closed countries are not drawn at all
      if (open && (!g.accounts.length || notOnMap(country) && bare.indexOf(country) !== -1)) {
        lines.push(line('', function () {
          return '<tr class="ct-rest"><td class="ct-l ct-in" colspan="12">' + addButton(country) + '</td></tr>';
        }));
      }
    });
    S.later = lines;                                                  // draw() puts them into the table
    // The totals are there at once and at the end of the table, whatever is still being drawn above them.
    var total = !rows.length && !rest.length ? '' : '<tfoot><tr class="ct-total"><td class="ct-l">Total' + phoneLine(plural(rows.length, 'campaign'), rows, rest) +
      '<td class="ct-l">' + plural(rows.length, 'campaign') + numbers(rows, rest) + '<td>' + budget(rows) + '<td></tr></tfoot>';
    return '<div class="ct-card ct-scroll" tabindex="0" role="region" aria-label="Company campaigns by country"><table class="ct-table">' +
      columns('Country', 'Buyer') + '<tbody></tbody>' + total + '</table></div>';
  }

  /* -- compact: a line per country, a chip per account (ACL-3627) ----------- */

  function chip(e) {
    var t = sum(e.rows), name = e.account || 'No account name';
    return '<button type="button" class="ct-chip' + mineClass(e) + '" data-state="' + e.state + '" data-ct-chip="' + esc(e.key) + '" data-f="chip:' + esc(e.key) +
      '" title="' + esc(name) + ' · ' + esc(stateWords(e)) + '">' + (e.mine ? '' : esc(buyerName(e.buyer).split(' ')[0]) + ' · ') + '<b>' + esc(name) + '</b> ' +
      (e.spent ? money(t.spend, t.cur) + ' · ' + t.ftds + ' FTD<span class="ct-sr">, ' + esc(stateWords(e)) + '</span>' : esc(stateWords(e))) + '</button>';
  }
  function compact() {
    var accounts = accountsShown();
    var groups = byCountry(accounts);
    if (!groups.length) return '<div class="ct-card ct-none">' + emptyWords() + '</div>';
    return '<div class="ct-card ct-compact">' + groups.map(function (g) {
      var t = sumAll(g.rows, g.late);
      return '<div class="ct-cline" data-country="' + esc(g.country) + '"><div class="ct-cwho"><b>' + flag(g.country) + esc(g.country) + ' <span class="ct-muted">' + g.accounts.filter(counted).length +
        '</span></b><span class="ct-muted">' + (g.spend > 0 || t.mixed ? money(t.spend, t.cur) + ' · ' + t.ftds + ' FTDs · CPA ' + per(t, t.ftds) : !g.accounts.length ? noAccounts(g.country) : S.data.stats_available ? 'No spend' : '') +
        '</span></div><div class="ct-chips">' + sortAccounts(g.accounts).map(chip).join('') + '</div></div>';
    }).join('') + '</div>';
  }
  /* Expand all and Collapse all of the feed. Accounts opened this way show the rows the page has: nothing is asked. */
  function foldFeed(closed) {
    S.openSet = true;
    if (closed) { S.open.clear(); S.openAccounts.clear(); S.reopened.clear(); }
    accountsShown().filter(found).forEach(function (e) {
      if (closed) { if (S.advice) S.shut.add(e.key); return; }
      S.open.add(e.country);
      S.shut.delete(e.key);
      if (!S.advice && e.rows.length && !S.openAccounts.has(e.key)) S.openAccounts.set(e.key, 'rows');
    });
  }
  /* A chip opens its account in the List: country and account open, the row in sight and in focus. */
  function openInList(key) {
    var e = S.accounts.find(function (x) { return x.key === key; });
    if (!e) return;
    S.view = 'list';
    if (!found(e)) { S.q = []; toolsNode().querySelector('#ct-search').value = ''; }
    S.open.add(e.country);
    S.more['in:' + e.country] = true;
    if (expandable(e)) { openAs(key, 'full'); askRead(key); }
    draw();
    var find = function () { return document.querySelector('#ct-body [data-f="' + CSS.escape('account:' + key) + '"]'); };
    var at = find();
    while (!at && S.later.length) { drawRows(PORTION); at = find(); }
    if (!at) return;
    at.scrollIntoView({ block: 'center' });
    at.focus({ preventScroll: true });
  }

  /* ACL-3636: an own account, in its country of `country`; the filters that hide it are taken off. False = not in the feed. */
  function openAccount(account, country) {
    var want = fold(account);
    var own = S.data ? S.accounts.filter(function (e) { return e.mine && !e.fits.length && (fold(e.account) === want || fold(e.alias) === want); }) : [];
    var e = own.find(function (x) { return fold(x.country) === fold(country); }) || own[0];
    if (!e) return false;
    if (!accountsShown().some(function (x) { return x.key === e.key; })) {
      S.market = 'All'; S.teams.clear(); S.picked.clear(); S.advice = ''; S.own = '';
    }
    openInList(e.key);
    return true;
  }

  /* -- a long table in portions (ACL-3596) --------------------------------- */

  /* A chosen result opens every account: thousands of rows. The first screen comes with the click, the rest in idle
     portions right after it, so page search, print and a screen reader soon have them all. */
  function drawRows(n) {
    var tbody = body().querySelector('.ct-table tbody');
    if (!tbody || !S.later.length) return;
    var had = tbody.rows.length;
    tbody.insertAdjacentHTML('beforeend', S.later.splice(0, n).map(function (l) { return l.make(); }).join(''));
    var mine = false;
    for (var i = had; i < tbody.rows.length; i++) { fillActions(tbody.rows[i]); mine = attach(tbody.rows[i]) || mine; }
    if (mine && window.aclWarmHome) window.aclWarmHome.paint();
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
    if (S.q.length) return 'No account matches “' + esc(S.q.join(' ')) + '”.';
    if (S.own || S.data.offline && S.ownMap.items.length) return 'No accounts for this choice.';
    if (S.data.offline) return 'You have no accounts on your map yet.';
    return S.data.stats_available ? 'No campaigns for this choice.' : 'Campaigns appear here once statistics are loaded.';
  }

  function card(r) {
    var t = sum([r]), res = result(r);
    var note = r.advice === 'check' ? '<span class="ct-chk">' + checkReason(r) + '</span>'
      : '<span class="ct-res" data-tone="' + res.tone + '">' + res.text + '</span>';
    return '<li class="ct-item' + mineClass(r) + '"><div class="ct-line">' + flag(r.country) + '<b>' + esc(launchName(r)) + '</b><span class="ct-muted">' +
      (r.team ? '<span class="ct-teamtag">Team</span> ' : '') + esc((r.mine ? '' : buyerName(r.buyer) + ' · ') + r.account) + '</span></div><div class="ct-line"><span>' + r.ftds + ' FTDs · CPA ' + per(t, t.ftds) +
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
    if (S.data.offline) return '<div class="ct-card ct-none">Campaigns to raise, stop or duplicate appear here once company traffic is read.</div>';
    function ratio(r) { return r.ftds ? r.spend / r.ftds / goalOf(r) : 9e9; }
    function pick(advice, mine) {
      return base().filter(function (r) { return r.advice === advice && !!(r.mine || r.team) === mine; }).sort(function (a, b) { return b.mine - a.mine || ratio(a) - ratio(b); });
    }
    var check = base().filter(function (r) { return r.advice === 'check'; }).sort(function (a, b) { return b.mine - a.mine || !!b.team - !!a.team || b.spend - a.spend; });
    return '<div class="ct-board">' + column('raise', S.team.items.length ? 'Raise budget' : 'Raise my budget', pick('raise', true)) + column('stop', 'Stop', pick('stop', true)) +
      column('check', 'Check', check) + column('others', 'Duplicate from others', pick('raise', false)) + '</div>';
  }

  function teamNote() {
    return S.team.error ? '<p class="ct-note ct-bad" role="alert">' + esc(S.team.error) + ' <button type="button" data-ct-teamagain data-f="teamagain">Try again</button></p>' : '';
  }
  function notes() {
    var d = S.data, out = [];
    var team = teamNote();
    var below = S.ownMap.items.length ? 'Your accounts' : S.team.items.length ? 'The team accounts' : '';
    if (d.offline) return (S.loading ? '<p class="ct-note" role="status">Loading company traffic…' + (below && ' ' + below + ' are below, the numbers follow.') + '</p>' : '') + team;
    if (!d.stats_available) out.push('Statistics are not loaded yet. Numbers appear after the next refresh.');
    if (!d.teams.available) out.push('Teams are not available right now, so the team filter is off.');
    if (d.countries.some(function (c) { return c.goal_source === 'unavailable'; })) out.push('Your CPA goals could not be read, so there is no Raise or Stop advice.');
    return out.concat(accountNotes()).map(function (t) { return '<p class="ct-note" role="status">' + t + '</p>'; }).join('') + team;
  }

  /* -- drawing ------------------------------------------------------------- */

  function focusKey() {
    var at = document.activeElement;
    return at && at.closest && at.closest('#ct-root') ? at.getAttribute('data-f') : '';
  }
  function keepFocus(draw) {
    var at = document.activeElement, key = focusKey();
    var y = window.scrollY;
    draw();
    if (key && (!document.contains(at) || document.activeElement !== at)) {
      // a kept control is the same element, taken out of its row and put back
      var kept = document.contains(at) && at.closest('.ct-own-acts, .ct-cnode');
      var next = kept ? at : document.querySelector('[data-f="' + CSS.escape(key) + '"]');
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

  /* ACL-3636: the traffic is not read, or not yet. The person's own accounts come with the page, so they can be used
     without numbers; a lead's team accounts have a request of their own. */
  function offline() {
    var me = S.ownMap.me;
    return { offline: true, stats_available: false, period: pagePeriod(), lead: !!S.ownMap.lead, rows: [], countries: [], accounts_without_spend: null,
      buyers: me ? [{ key: me.key, name: me.name, me: true }] : [], teams: { available: false, items: [], members: {} } };
  }
  function pagePeriod() { return typeof window.amapPeriod === 'function' ? window.amapPeriod() : {}; }

  function draw() {
    var r = root();
    if (!r) return;
    var key = focusKey(), y = window.scrollY;
    var at = key && document.activeElement.closest('tr.ct-inside');
    var kept = key && document.activeElement.closest('.ct-own-acts, .ct-cnode');
    // the row of a kept control has to be there at once, not in a later portion
    var row = !kept ? '' : kept.hasAttribute('data-key') ? 'account:' + kept.getAttribute('data-key') : 'country:' + kept.getAttribute('data-country');
    never(S.pending);                                   // the portions of the drawing before this one
    S.later = [];
    readIsland();
    // on the website a person without accounts has one message with its button, under the feed (ACL-3526); a lead has the team's
    if (!S.data || S.data.offline) S.data = S.island && S.ownMap.available && (!window.ACL_WEB || !S.ownMap.empty || S.team.items.length) ? offline() : null;
    if (S.data) {
      if (!S.ownMap.available) S.own = '';
      S.accounts = buildAccounts();
    }
    keepFocus(function () {
      var view = document.getElementById('ct-view'), filterBox = document.getElementById('ct-filters');
      view.hidden = !S.data;
      view.querySelectorAll('button').forEach(function (b) { b.setAttribute('aria-pressed', b.getAttribute('data-ct-view') === S.view ? 'true' : 'false'); });
      filterBox.innerHTML = S.data ? filters() : '';
      var fail = S.error ? '<p class="ct-note ct-bad" role="alert">' + esc(S.error) + ' <button type="button" data-ct-retry data-f="retry">Try again</button></p>' : '';
      if (!S.data) body().innerHTML = (fail || '<p class="ct-note" role="status">Loading company traffic…</p>') + teamNote();
      else {
        // the row with the search stays in the page, so typing is never interrupted
        var box = body().querySelector(':scope > .ct-part-main');
        if (!box) {
          body().innerHTML = '<div class="ct-part-top"></div><div class="ct-part-main"></div>';
          box = body().lastChild;
          body().insertBefore(toolsNode(), box);
        }
        box.previousSibling.previousSibling.innerHTML = fail + notes() + (S.data.offline ? '' : tiles()) + (S.view === 'board' ? '' : buttons());
        box.innerHTML = S.view === 'board' ? board() : S.view === 'compact' ? compact() : list();
        paintTools();
      }
      fillActions(body());
      if (attach(body()) && window.aclWarmHome) window.aclWarmHome.paint();
      if (S.later.length) firstRows(y, at ? 'inside:' + at.getAttribute('data-of') : row || key);
    });
    if (S.menu) placeMenu();
    if (window.aclDuplicatePanel) window.aclDuplicatePanel.refresh();
    if (window.aclFeedManage) window.aclFeedManage.drawn();
    if (S.data && window.aclWarmHome) window.aclWarmHome.ensure();
    // The tabs are gone while their account is read again: the focus goes back to its place when they return.
    if (document.activeElement && document.activeElement !== document.body) S.refocus = '';
    else {
      if (at) S.refocus = key;
      var back = S.refocus && document.querySelector('#ct-body [data-f="' + CSS.escape(S.refocus) + '"]');
      if (back) { back.focus({ preventScroll: true }); S.refocus = ''; }
    }
  }

  /* A lead's team accounts stand together until the traffic says their countries: one that is open stays open there. */
  function openedTeam() {
    return S.accounts.filter(function (e) { return e.country === TEAM && e.team && S.openAccounts.has(e.key); })
      .map(function (e) { return { key: e.key, ref: e.team.assignment_ref, mode: S.openAccounts.get(e.key), tab: S.tab.get(e.key), tree: S.tree.get(e.key), shown: S.open.has(TEAM) }; });
  }
  function reopenTeam(opened) {
    S.open.delete(TEAM);
    if (!opened.length) return;
    var accounts = buildAccounts();
    opened.forEach(function (was) {
      var e = accounts.filter(function (x) { return x.team && x.team.assignment_ref === was.ref; })
        .sort(function (a, b) { return (sum(b.rows).spend || 0) - (sum(a.rows).spend || 0); })[0];
      S.openAccounts.delete(was.key);
      if (!e) return;
      S.openAccounts.set(e.key, was.mode);
      if (was.tab) S.tab.set(e.key, was.tab);
      if (was.tree) S.tree.set(e.key, was.tree);
      if (was.shown) S.open.add(e.country);
    });
  }

  /* -- loading ------------------------------------------------------------- */

  function load() {
    if (!root()) return Promise.resolve();
    var seq = ++S.seq, p = pagePeriod(), late = false;
    var q = new URLSearchParams();
    if (p.from) q.set('date_from', p.from);
    if (p.to) q.set('date_to', p.to);
    if (p.span) q.set('span', p.span);
    S.loading = true;
    if (!S.data || S.data.offline) {
      S.error = '';
      forgetOld();
      draw();
      if (isLead() && !S.team.asked) loadTeam();
    }
    var stop = window.AbortController ? new AbortController() : null;
    var timer = setTimeout(function () { late = true; if (stop) stop.abort(); }, WAIT_MS);
    return fetch('/api/company-traffic?' + q.toString(), { credentials: 'same-origin', cache: 'no-store', signal: stop ? stop.signal : undefined })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) {
          if (!r.ok || !j.rows || !j.buyers || !j.countries) throw new Error(j.error || 'Company traffic could not be read.');
          return j;
        });
      })
      .then(function (data) {
        clearTimeout(timer);
        if (seq !== S.seq) return;
        S.loading = false;
        data.teams = data.teams || { available: false, items: [], members: {} };
        data.rows.forEach(function (r) {
          var b = data.buyers.find(function (x) { return x.key === r.buyer; });
          r.buyer_name = b ? b.name : r.buyer;
        });
        var first = !!(S.data && S.data.offline), opened = first ? openedTeam() : [];
        S.data = data; S.error = '';
        forgetContents(first, data);
        S.countries = {};
        data.countries.forEach(function (c) { S.countries[c.name] = c; });
        var known = new Set(data.teams.items.map(function (t) { return t.id; }));
        S.teams.forEach(function (t) { if (!known.has(t)) S.teams.delete(t); });
        if (first) reopenTeam(opened);
        draw();
        if (!S.team.asked || !data.lead) loadTeam();
      })
      .catch(function (e) {
        clearTimeout(timer);
        if (seq !== S.seq) return;
        S.loading = false;
        S.error = late ? 'Company traffic did not answer in time.' : e && e.message && !(e instanceof TypeError) ? e.message : 'Company traffic could not be read.';
        // the old data stay: an account read before this attempt is asked again, its answer would be dropped
        S.got.forEach(function (g, k) { if (g.state === 'busy') { S.got.delete(k); if (g.stop) g.stop.abort(); } });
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
    if (S.menu && !(e.target.closest && e.target.closest('#ct-menu, [data-ct-menu]'))) closeMenu(false);
    if (S.popup && !(e.target.closest && e.target.closest('.ct-dd'))) { S.popup = ''; closed = true; }
    if (t && t.closest('#ct-root') && !t.closest('.ct-actions') && !t.closest('#ct-goals')) {
      var d = t.dataset, node = t.closest('.ct-own-acts');
      if ('ctLaptop' in d) { openOnLaptop(node, t); return; }
      if ('ctUnlink' in d) { unlinkAccount(node, t); return; }
      if ('ctBin' in d) { removeAccount(node, t); return; }
      if (d.ctMenu !== undefined) { if (S.menu === d.ctMenu) closeMenu(true); else openMenu(d.ctMenu); return; }
      if ('ctAdd' in d) { window.amapOpenAdd(); return; }
      if ('ctNewcountry' in d) { toggleCountry(t.getAttribute('aria-expanded') !== 'true'); return; }
      if ('ctSavecountry' in d) { saveCountry(); return; }
      if ('ctUnfilter' in d) { showAllFound(); return; }
      if (t.id === 'ct-edit-goals') editGoals(t);
      else if ('ctRetry' in d) { load(); return; }
      else if (d.ctReread) { reread(d.ctReread); return; }
      else if ('ctTeamagain' in d) { loadTeam(); return; }
      else if (d.ctPop) S.popup = S.popup === d.ctPop ? '' : d.ctPop;
      else if (d.ctView) S.view = d.ctView;
      else if (d.ctWho !== undefined) { if (d.ctWho === '') S.picked.clear(); else flip(S.picked, d.ctWho); }
      else if (d.ctMarket) S.market = d.ctMarket;
      else if (d.ctAdvice !== undefined) { S.advice = S.advice === d.ctAdvice ? '' : d.ctAdvice; S.own = ''; S.shut.clear(); S.reopened.clear(); }   // a chosen result starts opened; again = All
      else if (d.ctOwn) { S.own = S.own === d.ctOwn ? '' : d.ctOwn; S.advice = ''; }
      else if (d.ctChip) { openInList(d.ctChip); return; }
      else if (d.ctWhy) { toggleWhy(t); if (!closed) return; }
      else if (d.ctCountry !== undefined) flip(S.open, d.ctCountry);
      else if (d.ctAccount !== undefined) {
        var open = modeOf(entryOf(d.ctAccount));
        openAs(d.ctAccount, open ? '' : 'full');
        if (!open) askRead(d.ctAccount);
        // a failed read is tried again when the account is opened again
        if (open) S.got.forEach(function (g, k) { if (g.account === d.ctAccount && g.state === 'error') S.got.delete(k); });
      }
      else if (d.ctFull) {
        openAs(d.ctFull, 'full');
        askRead(d.ctFull);
        draw();
        var head = document.querySelector('#ct-body [data-f="' + CSS.escape('account:' + d.ctFull) + '"]');
        if (head) head.focus({ preventScroll: true });
        return;
      }
      else if (d.ctAgain) {
        S.got.forEach(function (g, k) { if (g.account === d.ctAgain && g.state === 'error') S.got.delete(k); });
        draw();
        var acct = document.querySelector('#ct-body [data-f="' + CSS.escape('account:' + d.ctAgain) + '"]');
        if (acct) acct.focus({ preventScroll: true });
        return;
      }
      else if (d.ctTree) {
        if (!S.tree.has(d.ctOf)) S.tree.set(d.ctOf, new Map());
        S.tree.get(d.ctOf).set(d.ctTree, t.getAttribute('aria-expanded') !== 'true');
      }
      else if (d.ctTab) { chooseTab(d.ctOf, d.ctTab); return; }
      else if (d.ctItems) {
        var id = t.closest('[role="tabpanel"]').id;
        var lines = function () { return Array.from(document.querySelectorAll('#' + id + ' tr.ct-it')); };
        var had = new Set(lines().map(function (n) { return n.dataset.key; }));
        S.more[d.ctItems] = (S.more[d.ctItems] || ROWS) + STEP;
        draw();
        // the pressed button is gone: from the keyboard the focus goes on to the first new row
        var next = e.detail === 0 && lines().find(function (n) { return !had.has(n.dataset.key); });
        if (next) next.focus({ preventScroll: true });
        return;
      }
      else if (d.ctFold) foldFeed(d.ctFold === 'closed');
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
    var tab = e.target.matches && e.target.matches('#ct-body [role="tab"]') ? e.target : null;
    if (tab && !e.altKey && !e.ctrlKey && !e.metaKey) {
      var n = TABS.findIndex(function (t) { return t[0] === tab.dataset.ctTab; });
      var to = { ArrowLeft: (n + TABS.length - 1) % TABS.length, ArrowRight: (n + 1) % TABS.length, Home: 0, End: TABS.length - 1 }[e.key];
      if (to !== undefined) { e.preventDefault(); chooseTab(tab.dataset.ctOf, TABS[to][0]); return; }
    }
    if (e.key !== 'Escape' || !S.popup) return;
    var kind = S.popup;
    S.popup = '';
    draw();
    var button = document.querySelector('[data-ct-pop="' + kind + '"]');
    if (button) button.focus();
  });

  window.addEventListener('beforeprint', function () { never(S.pending); drawRows(S.later.length); });
  /* The account map was redrawn: the feed follows when its accounts or their states changed. */
  function accountsChanged() { if (islandText() !== S.island) draw(); }
  /* A part of the map was redrawn from the fragment `fresh`: its accounts come with it. */
  function takeAccounts(fresh) {
    var now = fresh.querySelector('#ct-own-accounts'), cur = document.getElementById('ct-own-accounts');
    if (now && cur) cur.textContent = now.textContent;
    accountsChanged();
  }
  document.addEventListener('acl:home-swapped', accountsChanged);     // the account map was redrawn from the server
  document.addEventListener('acl:note-state', noteChanged);                     // a note was saved, or could not be
  // fresh statistics arrived without a page reload: the team accounts are read again too, not after a command (the question is heavy)
  document.addEventListener('acl:report-refreshed', function () { S.team.asked = false; S.report++; load(); });
  document.addEventListener('acl:goals-changed', function () { S.report++; load(); });

  /* ACL-3631: what the controls of an opened own account need from the feed. */
  if (window.aclFeedManage) window.aclFeedManage.connect({
    redraw: draw,
    entry: entryOf,
    /* Commands of a line go to this account only; ACL-3635: a team account by its name in the Hub. */
    account: function (key) { var e = entryOf(key) || {}; return (e.team ? e.team.account_name : e.account) || ''; },
    pending: function () { return S.later.length > 0; },
    answers: function () { return Array.from(S.got.values()).filter(function (g) { return g.data; }).map(function (g) { return g.data; }); },
    reload: function (key) {                          // the campaign table can have changed the account: read it again
      S.got.forEach(function (g, k) { if (g.account === key) S.got.delete(k); });
      draw();
    }
  });
  window.aclCompanyTraffic = {
    setActions: function (fill) {
      S.fill = fill;
      if (body()) fillActions(body());
    },
    reload: load,
    takeAccounts: takeAccounts,
    ownAccounts: function () {            // ACL-3632: the accounts of the account map, with the states of the feed
      return S.accounts.filter(function (e) { return e.map.length; })
        .map(function (e) { return { account: e.account, country: e.country, state: e.state, note: e.tips[0] || '' }; });
    },
    /* Why nothing opens in Builder: its blocks are of the buyer chosen in Workspace. */
    otherBuyer: function () { return S.ownMap.other_buyer ? OTHER_BUYER : ''; },
    builderSlug: function (account, country) {     // ACL-3636: of this country when the account stands there
      var found = mapItems(account), same = found.find(function (a) { return sameCountry(a, country); }) || found[0];
      return same ? same.slug : '';
    },
    openAccount: openAccount,
    paintWarm: paintWarm,                 // ACL-3630: called by warm_sessions.js
    profileAccounts: profileAccounts
  };
  if (window.aclAccountRefresh) window.aclAccountRefresh.subscribe(readsChanged, readsLost);
  document.dispatchEvent(new Event('acl:company-traffic-ready'));

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', load); else load();
})();
