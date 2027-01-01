/* ACL-3631: an own account opened in Company traffic is managed there: on/off, budget window, Stop and bulk actions.

   Every change is the ordinary campaign command (acmCommands: preview, confirmation, result), always by Meta id.
   The bid is set for the ticked ad sets. Rules and sorting by rejected ads are the campaign table of the account map,
   mounted in a window together with the history of commands.
   company_traffic.js draws the rows and asks here for the controls; an item without a saved id gets none. */
(function () {
  'use strict';

  var LEVEL = { campaigns: 'campaign', adsets: 'adset', ads: 'ad' };
  var WORD = { campaign: 'campaign', adset: 'ad set', ad: 'ad' };
  var feed = null;                      // { redraw(), entry(key), answers() } of company_traffic.js
  var avail = null, asked = false;
  var ticks = new Set();                // entry + item of the ticked rows
  var notes = Object.create(null);      // entry + item -> { text, tone }: what the last command said
  var busy = new Set();
  var shown = Object.create(null);      // entry -> { items, kinds, data } as drawn last; kinds: key -> campaigns, adsets or ads
  var pop = null;                       // the budget window: what it was opened for and what is typed in it
  var tools = new Map();                // account -> its window with the campaign table

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function el(tag, text, cls) {
    var n = document.createElement(tag);
    if (text != null) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  }
  function money(n, cur) {
    return (!cur || cur === 'USD' ? '$' : cur + ' ') + Number(n).toLocaleString('en-US', { maximumFractionDigits: 2 });
  }
  function id(entry, key) { return JSON.stringify([entry, key]); }
  function name(x) { return x.name == null ? 'without a name' : x.name; }
  function on(x) { return x.status === 'ACTIVE'; }
  function hasBudget(x) { var b = x && x.budget; return !!b && b.amount > 0 && (b.kind === 'daily' || b.kind === 'lifetime'); }
  function zeroDecimal(cur) { return window.acmCommands.kit.isZeroDecimal(cur); }
  function round(n, cur) { return zeroDecimal(cur) ? Math.round(n) : Math.round(n * 100) / 100; }

  function availability() {
    if (asked || !window.acmCommands) return;
    asked = true;
    check().then(function () { if (avail) feed.redraw(); });
  }
  /* A question that got no answer says nothing about the commands: it is asked again, and nothing is switched off. */
  function check() {
    return window.acmCommands.home.availability().then(function (a) {
      avail = a.failed ? null : a;
      asked = !!avail;
      return a;
    });
  }
  /* Why commands cannot be sent now; '' when they can, or while it is not known yet. */
  function off() {
    if (!window.acmCommands) return 'Commands unavailable: the command helper did not load';
    return avail && !avail.available ? 'Commands unavailable' + (avail.reason ? ': ' + avail.reason : '') : '';
  }
  /* `target`: what the button changes. A campaign and its only ad set below it can change the same one (ACL-3682). */
  function disabled(key, target) {
    var why = off();
    // a busy button keeps the focus, its presses do nothing
    return why ? ' disabled title="' + esc(why) + '"' : busy.has(key) || (target && busy.has('id:' + target.id)) ? ' aria-disabled="true" aria-busy="true"' : '';
  }
  function plainName(v) { return String(v || '').trim().toLowerCase(); }
  /* A saved item of the account of its line. Only these are managed: each command goes to the account it is shown in. */
  function own(entry, x) { return !!x.id && plainName(x.account) === plainName(feed.account(entry)); }

  /* Where the budget of a row is set: on itself, on its campaign, or on the only ad set of its campaign. */
  function owner(x, kind, data) {
    if (kind === 'ads' || !x.id) return null;
    if (hasBudget(x)) return { x: x, level: LEVEL[kind] };
    if (kind === 'adsets') {
      var c = x.budget && x.budget.kind === 'inherited' && data.campaigns.find(function (p) { return p.key === x.parent; });
      return c && c.id && hasBudget(c) ? { x: c, level: 'campaign', shared: true } : null;
    }
    var one = onlySet(x, data);
    return one && hasBudget(one) ? { x: one, level: 'adset' } : null;
  }
  function onlySet(campaign, data) {
    var sets = data.adsets.filter(function (a) { return a.parent === campaign.key; });
    return sets.length === 1 && sets[0].id ? sets[0] : null;
  }
  /* What «Stop» pauses: a campaign of one ad set is stopped by its ad set (ACL-3555). */
  function stops(x, kind, data) {
    var one = kind === 'campaigns' && onlySet(x, data);
    return one ? { x: one, level: 'adset' } : { x: x, level: LEVEL[kind] };
  }
  /* The raise that the numbers of the item with the budget support; none above the goal, without FTDs or stopped. */
  function suggestion(x) {
    if (!x.goal || !x.cpa || !(x.ftds > 0) || x.unsure || /PAUSED/.test(x.status + ' ' + x.effective_status)) return null;
    var pct = x.cpa * 100 < x.goal * 80 ? 20 : x.cpa <= x.goal ? 10 : 0;
    var gap = Math.round(Math.abs(1 - x.cpa / x.goal) * 100);
    return { pct: pct, text: pct ? 'Suggested +' + pct + '%: CPA is ' + (gap ? gap + '% below goal' : 'at goal')
      : 'CPA is above goal: raising is not suggested' };
  }

  /* -- what the rows get ---------------------------------------------------- */

  /* The controls of one tab of an own account. `nodes`: its rows, { kind, x }; on Campaigns they can be of all levels. */
  function panel(entry, data, nodes) {
    availability();
    var items = nodes.map(function (n) { return n.x; }), kinds = {};
    nodes.forEach(function (n) { kinds[n.x.key] = n.kind; });
    var drawnTab = shown[entry] = { items: items, kinds: kinds, data: data, rows: {}, sets: {} };
    function attrs(what, x) {
      return ' data-fm="' + what + '" data-fm-of="' + esc(entry) + '" data-fm-key="' + esc(x.key) + '" data-f="fm:' + what + ':' + esc(id(entry, x.key)) + '"';
    }
    function button(what, x, target, text, cls, title) {
      return '<button type="button" class="ha-b' + cls + '"' + attrs(what, x) + disabled(id(entry, x.key), target) +
        (off() ? '' : ' title="' + esc(title) + '"') + ' aria-label="' + esc(text + ': ' + title) + '">' + text + '</button>';
    }
    return {
      own: function (x) { return own(entry, x); },
      /* `arrow` opens the row: it stands between the checkbox and the switch. */
      lead: function (x, arrow) {
        if (!own(entry, x)) return arrow;
        var key = id(entry, x.key), words = 'the ' + WORD[LEVEL[kinds[x.key]]] + ' ' + name(x);
        var box = '<input type="checkbox" class="ct-fm-tick"' + attrs('tick', x) + (ticks.has(key) ? ' checked' : '') +
          ' aria-label="' + esc('Tick ' + words) + '">' + arrow;
        if (!on(x) && x.status !== 'PAUSED') return box;
        var say = (on(x) ? 'Turn off ' : 'Turn on ') + words;
        return box + '<button type="button" role="switch" class="ct-fm-sw"' + attrs('switch', x) + ' aria-checked="' + on(x) + '" aria-label="' + esc(say) +
          '"' + disabled(key, x) + (off() ? '' : ' title="' + esc(say) + '"') + '></button>';
      },
      note: function (x) {
        var n = notes[id(entry, x.key)];
        return n ? '<span class="ct-fm-said" data-tone="' + n.tone + '" role="status">' + esc(n.text) + '</span>' : '';
      },
      budget: function (x, plain) {
        if (!own(entry, x)) return plain;
        var o = owner(x, kinds[x.key], data);
        if (!o) return plain || (x.budget && x.budget.kind === 'ad_sets' ? '<span class="ct-muted">ad sets</span>' : '');
        if (o.shared) return '<span class="ct-muted ct-fm-bud" title="The budget is set on the campaign">campaign</span>';
        var b = o.x.budget;
        return '<button type="button" class="ct-fm-bud"' + attrs('budget', x) + disabled(id(entry, x.key), o.x) + (off() ? '' : ' title="Change the budget"') +
          ' aria-label="' + esc('Budget ' + money(b.amount, b.currency) + ' of the ' + WORD[o.level] + ' ' + name(o.x) + ', change') + '">' +
          money(b.amount, b.currency) + (b.kind === 'lifetime' ? ' <span class="ct-muted">lifetime</span>' : '') + ' <span aria-hidden="true">✎</span></button>';
      },
      actions: function (x, rows) {
        var kind = kinds[x.key];
        if (!own(entry, x) || kind === 'ads') return '';
        var html = '', o = owner(x, kind, data), t = stops(x, kind, data);
        function advised(a) { return rows.some(function (r) { return r.advice === a; }); }
        if (o && on(x)) {
          html += button('raise', x, o.x, 'Raise budget', advised('raise') ? ' ha-go' : '',
            'Raises the budget of the ' + WORD[o.level] + ' ' + name(o.x));
        }
        if (on(t.x)) html += button('stop', x, t.x, 'Stop', advised('stop') ? ' ha-no' : '', 'Stops the ' + WORD[t.level] + ' ' + name(t.x));
        return html && '<span class="ct-fm-acts">' + html + '</span>';
      },
      /* The statistics rows that stand on a drawn item: Duplicate copies from them. */
      rows: function (x, rows, sets) {
        if (rows.length) { drawnTab.rows[x.key] = rows; drawnTab.sets[x.key] = sets; }
      },
      /* The bar beside the tabs, asked after the rows: only rows that are on the screen count. */
      bar: function () {
        var picked = ticked(entry), n = picked.length;
        var sets = ofKind(entry, picked, 'adsets').length, ads = ofKind(entry, picked, 'ads').length;
        var html = '<span class="ct-fm-bar">';
        function act(what, text, why) {
          return '<button type="button" data-fm="' + what + '" data-fm-of="' + esc(entry) + '" data-f="fm:' + what + ':' + esc(entry) + '"' +
            (why || off() ? ' disabled title="' + esc(why || off()) + '"' : '') + '>' + text + '</button>';
        }
        if (!n) html += items.some(function (x) { return own(entry, x); }) ? '<span class="ct-muted">Tick rows to change several at once</span>' : '';
        else {
          var copies = withTraffic(entry, picked).length;
          html += '<span class="ct-muted" role="status">' + n + ' ticked' + (waiting === entry ? '. Still being changed: wait for the result' : '') + '</span>' + act('on', 'Turn on') + act('off', 'Turn off') +
            (ads === n ? '' : act('bulkraise', 'Raise budget')) + (sets ? act('bid', 'Set bid') : '') +
            (ads === n ? '' : act('duplicate', 'Duplicate', copies ? '' : 'The ticked rows have no traffic to copy'));
        }
        // ACL-3635: rules are each person's own, so a lead has only the history of a team account
        var team = (feed.entry(entry) || {}).team;
        return html + '<button type="button" class="ct-fm-tools" data-fm="tools" data-fm-of="' + esc(entry) + '" data-f="fm:tools:' + esc(entry) +
          '" title="' + (team ? 'The history of changes of this account">History' : 'Rules, sorting by rejected ads and the history of changes of this account">Rules and history') + '</button></span>';
      }
    };
  }
  function ticked(entry) {
    var s = shown[entry];
    return s ? s.items.filter(function (x) { return own(entry, x) && ticks.has(id(entry, x.key)); }) : [];
  }
  function ofKind(entry, picked, kind) { return picked.filter(function (x) { return shown[entry].kinds[x.key] === kind; }); }
  /* The ticked rows that have a Duplicate button: only those with traffic. */
  function withTraffic(entry, picked) {
    return picked.filter(function (x) { return shown[entry].rows[x.key]; });
  }

  /* -- commands ------------------------------------------------------------- */

  /* A copy of a row for the command helpers: they change what they are given. */
  function row(entry, t, at) {
    return { key: id(entry, at.key), id: String(t.x.id), level: t.level, account: t.x.account };
  }
  function reason(text) {
    var out = window.acmCommands.explain(text, 'warn');
    if (!out.raw) return out.text;
    return out.text === window.acmCommands.FRIENDLY.unknown || out.raw.indexOf(out.text) === 0 ? out.raw : out.text;
  }
  function say(rows, text, tone) {
    rows.forEach(function (r) { if (text) notes[r.key] = { text: text, tone: tone }; else delete notes[r.key]; });
  }
  /* Where the keyboard was: after a dialog and after a redraw the pressed control is a new element, or gone. */
  function focusOf(entry, x) {
    var at = document.activeElement, f = at && at.getAttribute && at.getAttribute('data-f');
    return function () {
      var now = document.activeElement;
      if (now && now !== document.body && document.contains(now)) return;
      var next = f && document.querySelector('#ct-body [data-f="' + CSS.escape(f) + '"]:not([disabled])');
      if (!next && x) next = document.querySelector('#ct-body tr.ct-inside[data-of="' + CSS.escape(entry) + '"] tr.ct-it[data-key="' + CSS.escape(x) + '"]');
      if (next) next.focus({ preventScroll: true });
    };
  }
  function firstOf(rows) { return JSON.parse(rows[0].key); }
  function hold(rows, yes) {
    rows.forEach(function (r) { [r.key, 'id:' + r.id].forEach(function (k) { if (yes) busy.add(k); else busy.delete(k); }); });
  }
  function taken(r) { return busy.has(r.key) || busy.has('id:' + r.id); }
  /* Every ticked row is being changed already: the bar says so until a result comes or the ticks change. */
  var waiting = '';
  function wait(entry) { waiting = entry; feed.redraw(); }
  /* `s`: the rows `x` was ticked in. An open window keeps its own: a refresh can take the row away. */
  function raising(entry, x, s) {
    var o = owner(x, s.kinds[x.key], s.data);
    return busy.has(id(entry, x.key)) || !!(o && busy.has('id:' + o.x.id));
  }

  /* Only what Meta confirmed changes on the screen. */
  function apply(res) {
    feed.answers().forEach(function (data) {
      ['campaigns', 'adsets', 'ads'].forEach(function (list) {
        data[list].forEach(function (x) {
          res.applied.forEach(function (a) {
            if (String(x.id) !== String(a.id)) return;
            // ACL-3656: now the last change of this row and of those above it is the viewer's own
            for (var up = x; up; up = data.adsets.concat(data.campaigns).find(function (p) { return p.key === up.parent; })) delete up.changed;
            if (a.field === 'status') x.status = x.effective_status = a.saved;
            else if (x.budget && (a.field === 'daily_budget' || a.field === 'lifetime_budget')) x.budget.amount = a.saved / a.unit;
          });
        });
      });
    });
  }
  function told(rows, res) {
    var out = window.acmCommands.home.settle(rows.map(function (r) { return Object.assign({}, r); }), res);
    var skipped = (res.op && res.op.skipped) || [];
    rows.forEach(function (r) {
      var n = out[r.key], left = skipped.find(function (s) { return String(s.id) === r.id; });
      if (left) notes[r.key] = { text: 'Skipped: ' + left.reason, tone: 'warn' };
      else if (res.kind === 'cancelled') delete notes[r.key];
      else if (res.kind === 'unknown') notes[r.key] = { text: UNKNOWN, tone: 'warn' };
      else if (res.kind === 'nothing') notes[r.key] = { text: reason(res.message || 'Nothing to change.'), tone: 'warn' };
      else if (n) notes[r.key] = { text: n.tone === 'ok' ? 'Saved' : reason(n.text), tone: n.tone };
    });
  }
  var UNKNOWN = 'The result is not known. Look at the history of this account or in Meta before trying again.';
  /* `sent`: the person has confirmed. Then only a refusal of the server (it has a status) means that nothing was sent. */
  function failed(rows, e, sent) {
    if (sent && !(e && e.status)) say(rows, UNKNOWN, 'warn');
    else say(rows, 'Not sent: ' + reason(String((e && e.message) || e)), 'bad');
  }
  function done(rows, results) {
    hold(rows, false);
    waiting = '';                                     // the account can also stand in the line of another country
    if (results.some(function (r) { return r && r.applied.length; }) && window.aclAccountRefresh) window.aclAccountRefresh.load();
    feed.redraw();
  }

  /* One command of one account: `note` says in the confirmation what it does. */
  function command(rows, request, note) {
    var home = window.acmCommands.home;
    if (rows.length && rows.every(taken)) { wait(firstOf(rows)[0]); return; }
    rows = rows.filter(function (r) { return !taken(r); });
    if (!rows.length) return;
    var at = firstOf(rows), refocus = focusOf(at[0], at[1]), sent = false;
    hold(rows, true); say(rows, 'Previewing…', 'busy'); feed.redraw(); refocus();
    (avail ? Promise.resolve(avail) : check()).then(function (known) {
      var plan = home.batchPlan(rows, known);
      if (!plan.ok) { say(rows, plan.reason, 'warn'); done(rows, []); return null; }
      var req = Object.assign({ account: plan.account, actor: home.actor(), targets: plan.targets }, request);
      return home.flow(req, {
        onState: function (text) { say(rows, text, 'busy'); feed.redraw(); },
        confirm: function (op) { return window.aclHomeActions.ask(op, note).then(function (yes) { refocus(); sent = !!yes; return yes; }); }
      }).then(function (res) { apply(res); told(rows, res); done(rows, [res]); });
    }).catch(function (e) { failed(rows, e, sent); done(rows, []); }).then(refocus);
  }

  /* Budgets: each amount is its own command. All are previewed first, then one confirmation shows every change.
     `jobs`: [{ rows, account, level, id, amount (shown now), value (new) }]. */
  function budgets(jobs, note) {
    var A = window.acmCommands, home = A.home, all = [];
    jobs.forEach(function (j) { all = all.concat(j.rows); });
    if (new Set(jobs.map(function (j) { return j.account; })).size > 1) {
      say(all, 'Not sent: these budgets are in two accounts. Change them one account at a time.', 'warn'); feed.redraw(); return;
    }
    var at = firstOf(all), refocus = focusOf(at[0], at[1]), sent = false;
    hold(all, true); say(all, 'Previewing…', 'busy'); feed.redraw(); refocus();
    var groups = new Map();
    jobs.forEach(function (j) {
      var key = JSON.stringify([j.account, j.value]);
      if (!groups.has(key)) groups.set(key, { account: j.account, value: j.value, jobs: [] });
      groups.get(key).jobs.push(j);
    });
    var list = Array.from(groups.values()), chain = Promise.resolve();
    list.forEach(function (g) {
      chain = chain.then(function () {
        g.req = { account: g.account, actor: home.actor(), command: 'set_budget', value: String(g.value),
          targets: g.jobs.map(function (j) { return { level: j.level, id: j.id }; }) };
        return A.preview(g.req).then(function (op) { g.op = op; }, function (e) { g.error = e; });
      });
    });
    chain.then(function () {
      var ready = list.filter(function (g) { return g.op; });
      list.forEach(function (g) { if (g.error) g.jobs.forEach(function (j) { failed(j.rows, g.error); }); });
      if (!ready.length) return [];
      var whole = Object.assign({}, ready[0].op, { affected: [], skipped: [] }), why = '';
      ready.forEach(function (g) {
        whole.affected = whole.affected.concat(g.op.affected || []);
        whole.skipped = whole.skipped.concat(g.op.skipped || []);
        g.jobs.forEach(function (j) {
          var a = (g.op.affected || []).find(function (x) { return String(x.id) === j.id; });
          if (a && Number(a.before) / (g.op.unit || 100) !== j.amount) {
            why = 'The budget of "' + a.name + '" is ' + a.before_display + ' now, so nothing was changed. Refresh the account.';
          }
        });
      });
      list.forEach(function (g) {
        if (!g.error) return;
        g.jobs.forEach(function (j) {
          whole.skipped.push({ level: j.level, id: j.id, name: j.name, reason: 'not sent. ' + reason(String(g.error.message || g.error)) });
        });
      });
      return window.aclHomeActions.ask(whole, note, why).then(function (yes) {
        refocus();
        sent = !!yes;
        var results = [], next = Promise.resolve();
        ready.forEach(function (g) {
          var rows = [];
          g.jobs.forEach(function (j) { rows = rows.concat(j.rows); });
          if (!yes) { say(rows, why, 'bad'); if (!why) told(rows, { kind: 'cancelled', op: g.op, applied: [], notes: {} }); return; }
          next = next.then(function () {
            return home.flow(g.req, { op: g.op, confirm: function () { return Promise.resolve(true); },
              onState: function (text) { say(rows, text, 'busy'); feed.redraw(); } })
              .then(function (res) {
                results.push(res); apply(res);
                told(rows, res);
                feed.redraw();
              }).catch(function (e) { failed(rows, e, true); });
          });
        });
        return next.then(function () { return results; });
      });
    }).then(function (results) { done(all, results); }, function (e) { failed(all, e, sent); done(all, []); }).then(refocus);
  }

  /* -- the budget window ----------------------------------------------------- */

  function amountOk(value, cur) {
    var v = String(value).trim();
    return zeroDecimal(cur) ? /^[1-9][0-9]{0,11}$/.test(v) : /^[0-9]{1,12}(\.[0-9]{1,2})?$/.test(v) && Number(v) > 0;
  }
  function percentOf(value, now) { return Math.round((value / now - 1) * 1000) / 10; }

  function box() {
    var node = document.getElementById('ct-bud');
    if (node) return node;
    node = el('div');
    node.id = 'ct-bud';
    node.setAttribute('role', 'dialog');
    node.hidden = true;
    node.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(true); }
      else if (e.key === 'Enter' && e.target.tagName === 'INPUT') { e.preventDefault(); node.querySelector('[data-fm-save]').click(); }
    });
    document.body.appendChild(node);
    return node;
  }
  function anchor() { return pop && document.querySelector('#ct-body [data-f="' + CSS.escape(pop.anchor) + '"]'); }
  function place() {
    var at = anchor(), node = box();
    if (!at) return false;
    var cell = at.getClientRects().length ? at : at.closest('tr'), r = cell.getBoundingClientRect();
    node.style.top = (r.bottom + window.scrollY + 4) + 'px';
    node.style.left = Math.max(8, Math.min(r.left, document.documentElement.clientWidth - 8 - node.offsetWidth)) + window.scrollX + 'px';
    return true;
  }
  function close(refocus) {
    var at = anchor();
    pop = null;
    box().hidden = true;
    if (refocus && at) at.focus({ preventScroll: true });
  }
  function chips(set) {
    var line = el('div', null, 'ct-fm-line');
    [10, 20, 30, 50].forEach(function (q) {
      var b = el('button', '+' + q + '%');
      b.type = 'button'; b.setAttribute('data-fm-pct', q);
      b.addEventListener('click', function () { set(q); });
      line.appendChild(b);
    });
    return line;
  }
  function field(label, cls) {
    var input = el('input', null, cls);
    input.type = 'text'; input.setAttribute('inputmode', 'decimal'); input.setAttribute('aria-label', label); input.autocomplete = 'off';
    return input;
  }
  function start(node, state, title) {
    pop = state;
    node.textContent = '';
    node.setAttribute('aria-label', title);
    node.hidden = false;
  }
  function save(node) {
    var b = el('button', null, 'ct-fm-save');
    b.type = 'button'; b.setAttribute('data-fm-save', '');
    node.appendChild(b);
    return b;
  }
  function openBudget(entry, x, anchorKey) {
    var s = shown[entry], o = s && owner(x, s.kinds[x.key], s.data);
    if (!o) return;
    var b = o.x.budget, now = b.amount, cur = b.currency, tip = suggestion(o.x), node = box();
    var every = b.kind === 'daily' ? ' a day' : ' lifetime';
    start(node, { entry: entry, key: x.key, anchor: anchorKey }, 'Budget of the ' + WORD[o.level] + ' ' + name(o.x));
    node.appendChild(el('div', (o.level === 'campaign' ? 'Campaign' : 'Ad set') + ' budget: ' + name(o.x) + (o.shared ? ' (shared by its ad sets)' : ''), 'ct-fm-what'));
    var line = el('div', null, 'ct-fm-line'), amount = field('New ' + (b.kind === 'daily' ? 'daily' : 'lifetime') + ' budget'), change = el('b', null, 'ct-fm-change');
    line.append(el('span', 'Now', 'ct-fm-muted'), el('span', money(now, cur), 'ct-fm-big'), el('span', '→', 'ct-fm-muted'), amount, change);
    node.appendChild(line);
    if (o.x.unsure) {
      node.appendChild(el('div', (o.x.spend == null ? 'The numbers of this ' + WORD[o.level] + ' are not known' : 'This ' + WORD[o.level] + ' can have more traffic than shown') +
        ', so no raise is suggested.', 'ct-fm-tip ct-fm-none'));
    }
    if (tip) node.appendChild(el('div', tip.text, 'ct-fm-tip' + (tip.pct ? '' : ' ct-fm-none')));
    var percent = field('Change in percent', 'ct-fm-pct');
    function set(q) { percent.value = q; amount.value = round(now * (1 + q / 100), cur); paint(); }
    node.appendChild(chips(set));
    var label = el('label', '% ', 'ct-fm-line');
    label.appendChild(percent);
    node.appendChild(label);
    var go = save(node);
    function paint() {
      var ok = amountOk(amount.value, cur), value = Number(amount.value), same = ok && value === now;
      var pct = ok ? percentOf(value, now) : null;
      change.textContent = pct === null ? '' : (pct >= 0 ? '+' + pct + '%' : pct + '% lower');
      change.classList.toggle('ct-fm-less', pct < 0);
      amount.setAttribute('aria-invalid', String(!ok));
      node.querySelectorAll('[data-fm-pct]').forEach(function (c) { c.setAttribute('aria-pressed', String(Number(c.getAttribute('data-fm-pct')) === pct)); });
      go.disabled = !ok || same;
      go.textContent = !ok ? (zeroDecimal(cur) ? 'Enter a whole positive amount' : 'Enter a positive amount') : same ? 'Enter a new amount'
        : (value < now ? 'Lower to ' : 'Save ') + money(value, cur) + every;
    }
    amount.addEventListener('input', function () {
      percent.value = amountOk(amount.value, cur) ? percentOf(Number(amount.value), now) : '';
      paint();
    });
    percent.addEventListener('input', function () {
      var p = percent.value.trim();
      amount.value = /^[+-]?[0-9]+(\.[0-9]+)?$/.test(p) && Number(p) > -100 ? round(now * (1 + Number(p) / 100), cur) : '';
      paint();
    });
    go.addEventListener('click', function () {
      if (go.disabled) return;
      var value = amount.value.trim(), r = row(entry, o, x);
      close(true);
      budgets([{ rows: [r], account: r.account, level: o.level, id: r.id, name: name(o.x), amount: now, value: value }],
        (Number(value) < now ? 'Lowers' : 'Raises') + ' the budget of the ' + WORD[o.level] + ' ' + name(o.x) + '.' +
        (o.shared ? ' It is shared by the ad sets of the campaign.' : ''));
    });
    if (tip && tip.pct) set(tip.pct); else { amount.value = now; percent.value = 0; paint(); }
    place();
    amount.focus({ preventScroll: true });
    amount.select();
  }
  /* A percent for every ticked row; one budget shared by several of them is raised once. */
  function openBulkRaise(entry, anchorKey) {
    var s = shown[entry], picked = ticked(entry), node = box();
    if (!picked.length) return;
    if (picked.every(function (x) { return raising(entry, x, s); })) { wait(entry); return; }
    start(node, { entry: entry, anchor: anchorKey }, 'Raise budget of the ticked rows');
    node.appendChild(el('div', 'Raise the budget of ' + picked.length + ' ticked by', 'ct-fm-what'));
    var percent = field('Raise in percent', 'ct-fm-pct'), go;
    function paint() {
      var p = percent.value.trim(), ok = /^[0-9]{1,4}(\.[0-9]+)?$/.test(p) && Number(p) > 0;
      node.querySelectorAll('[data-fm-pct]').forEach(function (c) { c.setAttribute('aria-pressed', String(c.getAttribute('data-fm-pct') === p)); });
      go.disabled = !ok;
      go.textContent = ok ? 'Review +' + Number(p) + '%' : 'Enter a percent above 0';
    }
    node.appendChild(chips(function (q) { percent.value = q; paint(); }));
    var label = el('label', '% ', 'ct-fm-line');
    label.appendChild(percent);
    node.appendChild(label);
    go = save(node);
    percent.addEventListener('input', paint);
    go.addEventListener('click', function () {
      if (go.disabled) return;
      var p = Number(percent.value), jobs = new Map(), shared = [];
      close(true);
      picked.forEach(function (x) {
        if (raising(entry, x, s)) return;                   // a command for it or for its budget is still running
        var o = owner(x, s.kinds[x.key], s.data);
        if (!o) { say([{ key: id(entry, x.key) }], 'Skipped: no budget to raise here', 'warn'); return; }
        var r = row(entry, o, x), had = jobs.get(r.id);
        if (o.shared && shared.indexOf(name(o.x)) === -1) shared.push(name(o.x));
        if (had) had.rows.push(r);
        else jobs.set(r.id, { rows: [r], account: r.account, level: o.level, id: r.id, name: name(o.x), amount: o.x.budget.amount,
          value: String(round(o.x.budget.amount * (1 + p / 100), o.x.budget.currency)) });
      });
      if (jobs.size) budgets(Array.from(jobs.values()), 'Raises each budget by ' + p + '%.' +
        (shared.length ? ' The budget of ' + shared.join(', ') + ' is the campaign budget, shared by all its ad sets.' : '')); else feed.redraw();
    });
    paint();
    place();
    percent.focus({ preventScroll: true });
  }

  /* -- rules, rejected ads and history ---------------------------------- */

  function historyInto(list, account) {
    list.textContent = 'Loading the history…';
    fetch('/campaign-commands/history?account=' + encodeURIComponent(account), { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) { return r.json().then(function (j) { if (!r.ok || !j.ok) throw new Error(j.error || ''); return j; }); })
      .then(function (j) {
        var entries = j.entries;
        list.textContent = entries.length || j.others_unread ? '' : 'Nothing has been changed in this account from here.';
        entries.forEach(function (e) {
          var when = new Date(typeof e.created_at === 'number' ? e.created_at * 1000 : e.created_at);
          // ACL-3656: a name only for another person's change, never the label of «Logged as»
          list.appendChild(el('li', [isNaN(when) ? e.created_at : when.toLocaleString('en-GB'), e.summary || e.command, e.state, e.message, e.by && 'by ' + e.by]
            .filter(Boolean).join(' · ')));
        });
        if (j.others_unread) list.appendChild(el('li', 'Changes made by other people could not be read.'));
      }).catch(function () { list.textContent = 'The history could not be read.'; });
  }
  /* The campaign table of the account map (_campaign_table.html) for this one account. Built once, kept. */
  function campaignTable(host, account, country) {
    var tpl = document.getElementById('hc-scoped-tpl');
    if (!window.hcMount || !window.amapCampaignTree || !tpl || !window.AMAP_CAMPAIGN_TABLE) {
      host.textContent = 'The campaign table is not available on this page.';
      return;
    }
    host.appendChild(tpl.content.cloneNode(true));
    var grid = el('table', null, 'ct-fm-grid');
    grid.innerHTML = '<tbody><tr><td class="amap-acc"></td><td class="amap-list"><span></span></td><td class="amap-actions"></td></tr></tbody>';
    grid.querySelector('.amap-acc').textContent = account;
    grid.querySelector('.amap-list').setAttribute('data-account', account);
    host.appendChild(grid);
    var period = typeof window.amapPeriod === 'function' ? window.amapPeriod() : {};
    host.dataset.periodFrom = period.from || '';
    host.dataset.periodTo = period.to || '';
    host.dataset.periodSpan = period.span || '';
    var table = window.hcMount(host, { seed: [{ country: country, accounts: [account] }], rows: window.amapCampaignTree(grid, [account]) });
    Promise.resolve(table.init()).then(function () {
      table.state.acctOpen[account] = true;       // shown from the saved list; a read is asked only by what is pressed in it
      table.render();
    });
  }
  function openTools(entry) {
    var e = feed.entry(entry);
    if (!e) return;
    var account = feed.account(entry);
    var made = tools.get(account);
    if (!made) {
      var d = el('dialog', null, 'ct-fm-window');
      d.setAttribute('aria-label', (e.team ? 'History of ' : 'Rules and history of ') + account);
      var head = el('div', null, 'ct-fm-head'), shut = el('button', 'Close');
      shut.type = 'button';
      shut.addEventListener('click', function () { d.close(); });
      head.append(el('h2', account), shut);
      var host = el('div'), title = el('h3', 'History of changes'), list = el('ul', null, 'ct-fm-history');
      d.append(head, host, title, list);
      d.addEventListener('close', function () { feed.reload(entry); });
      document.body.appendChild(d);
      made = { dialog: d, list: list };
      tools.set(account, made);
      d.showModal();
      if (!e.team) campaignTable(host, account, e.country);
    } else made.dialog.showModal();
    historyInto(made.list, account);
  }

  /* -- events ---------------------------------------------------------------- */

  function itemOf(entry, key) {
    var s = shown[entry];
    return s && s.items.find(function (x) { return x.key === key; });
  }
  function switchMany(entry, value) {
    var s = shown[entry], rows = ticked(entry).map(function (x) { return row(entry, { x: x, level: LEVEL[s.kinds[x.key]] }, x); });
    command(rows, { command: 'set_status', value: value }, (value === 'ACTIVE' ? 'Turns on ' : 'Turns off ') + 'the ticked rows.');
  }
  function bid(entry) {
    var picked = ofKind(entry, ticked(entry), 'adsets'), rows = picked.map(function (x) { return row(entry, { x: x, level: 'adset' }, x); });
    if (rows.length && rows.every(taken)) { wait(entry); return; }
    var currency = (picked.find(function (x) { return x.budget; }) || {}).budget;
    window.acmCommands.home.editValue({ title: 'Set bid', label: 'New bid', currency: (currency && currency.currency) || picked[0].currency || 'USD',
      value: '', hint: rows.length + ' ad sets. Ad sets without a manual bid are skipped.' }).then(function (v) {
      if (v !== null) command(rows, { command: 'set_bid', value: v }, 'Sets the bid of the ticked ad sets.');
    });
  }
  /* One row of the statistics per ticked item: the server finds the whole campaign by it. */
  function duplicate(entry, opener) {
    var rows = withTraffic(entry, ticked(entry)).map(function (x) {
      return Object.assign({}, shown[entry].rows[x.key][0], { ad_sets: shown[entry].sets[x.key] });
    });
    if (rows.length) window.aclDuplicatePanel.open(rows, opener);
  }

  document.addEventListener('click', function (event) {
    var t = event.target.closest ? event.target.closest('[data-fm]') : null;
    if (pop && !(event.target.closest && event.target.closest('#ct-bud'))) {
      var same = t && t.getAttribute('data-f') === pop.anchor;
      close(false);
      if (same) return;
    }
    if (!t || !feed || t.disabled || t.getAttribute('aria-disabled') === 'true') return;
    var entry = t.getAttribute('data-fm-of'), key = t.getAttribute('data-fm-key'), what = t.getAttribute('data-fm');
    var x = key && itemOf(entry, key), s = shown[entry];
    if (x && what !== 'tick' && !own(entry, x)) { feed.redraw(); return; }      // drawn before the line got another account
    if (what === 'tick') {
      waiting = '';
      if (t.checked) ticks.add(id(entry, key)); else ticks.delete(id(entry, key));
      feed.redraw();
    } else if (what === 'switch' && x) {
      var level = LEVEL[s.kinds[key]], next = on(x) ? 'PAUSED' : 'ACTIVE';
      command([row(entry, { x: x, level: level }, x)], { command: 'set_status', value: next },
        (next === 'ACTIVE' ? 'Turns on the ' : 'Turns off the ') + WORD[level] + ' ' + name(x) + '.');
    } else if (what === 'stop' && x) {
      var target = stops(x, s.kinds[key], s.data);
      command([row(entry, target, x)], { command: 'set_status', value: 'PAUSED' }, 'Stops the ' + WORD[target.level] + ' ' + name(target.x) + '.' +
        (target.x === x ? '' : ' The switch of the campaign ' + name(x) + ' is not changed.'));
    } else if ((what === 'budget' || what === 'raise') && x) {
      // under the amount; a row without one of its own opens it under its button
      var amount = 'fm:budget:' + id(entry, key);
      openBudget(entry, x, document.querySelector('#ct-body [data-f="' + CSS.escape(amount) + '"]') ? amount : t.getAttribute('data-f'));
    } else if (what === 'on') switchMany(entry, 'ACTIVE');
    else if (what === 'off') switchMany(entry, 'PAUSED');
    else if (what === 'bulkraise') openBulkRaise(entry, t.getAttribute('data-f'));
    else if (what === 'bid') bid(entry);
    else if (what === 'duplicate') duplicate(entry, t);
    else if (what === 'tools') openTools(entry);
  });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && pop) { e.preventDefault(); close(true); }
  });
  window.addEventListener('resize', function () { if (pop) place(); });

  /* After every drawing of the feed: the window follows its amount, and goes when its row is gone. */
  function drawn() {
    if (!pop || place() || feed.pending()) return;
    // while the account is being read again the window waits for its row
    if (!document.querySelector('#ct-body tr.ct-inside[data-of="' + CSS.escape(pop.entry) + '"] [role="status"].ct-note')) close(false);
  }

  var css = el('style');
  css.textContent =
    '#ct-root .ct-fm-tick { width: 15px; height: 15px; margin: 0 8px 0 0; vertical-align: -2px; accent-color: var(--adopy-primary); }'
    + '#ct-root .ct-fm-sw { width: 32px; height: 18px; min-height: 18px; padding: 0; border: 0; border-radius: 9px; background: var(--ct-nk); position: relative; margin-right: 9px; vertical-align: -4px; }'
    + '#ct-root .ct-fm-sw::after { content: ""; position: absolute; top: 2px; left: 2px; width: 14px; height: 14px; border-radius: 50%; background: #fff; }'
    + '#ct-root .ct-fm-sw[aria-checked="true"] { background: var(--adopy-primary); } #ct-root .ct-fm-sw[aria-checked="true"]::after { left: 16px; }'
    + '#ct-root [data-fm][aria-disabled="true"] { opacity: .55; cursor: default; }'
    + '#ct-root button.ct-fm-bud { border-style: dashed; background: none; padding: 2px 7px; min-height: 28px; white-space: nowrap; }'
    + '.ct-items td:has(> .ct-fm-bud) { overflow: visible; } .ct-items span.ct-fm-bud { font-size: 12px; white-space: nowrap; }'
    + '.ct-fm-said { display: block; font-size: 12.5px; font-weight: 400; color: var(--adopy-text-muted); white-space: normal; overflow-wrap: anywhere; }'
    + '.ct-fm-said[data-tone="ok"] { color: var(--ct-gk); } .ct-fm-said[data-tone="bad"] { color: var(--ct-rk); } .ct-fm-said[data-tone="warn"] { color: var(--ct-yk); }'
    + '.ct-fm-acts { display: inline-flex; flex-wrap: wrap; gap: 4px; justify-content: flex-end; vertical-align: middle; margin-right: 4px; }'
    + '.ct-fm-acts + .ct-actions, .ct-fm-acts ~ .ct-actions { display: inline-flex; vertical-align: middle; }'
    + '#ct-root .ct-items .ha-b.ha-go { background: var(--ct-g); border-color: transparent; color: var(--ct-gk); font-weight: 600; }'
    + '#ct-root .ct-items .ha-b.ha-no { background: var(--ct-r); border-color: transparent; color: var(--ct-rk); font-weight: 600; }'
    + '.ct-fm-top { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 12px; }'
    + '.ct-fm-bar { display: flex; flex-wrap: wrap; align-items: center; justify-content: flex-end; gap: 5px; margin: 0 0 4px auto; padding-right: 8px; }'
    + '#ct-root .ct-fm-bar button { font-size: 12.5px; padding: 2px 9px; min-height: 30px; }'
    + '#ct-bud { position: absolute; z-index: var(--adopy-z-popover, 20); width: 330px; max-width: calc(100vw - 16px); padding: 12px 14px; background: var(--adopy-surface-raised); color: var(--adopy-text); border: 1px solid var(--adopy-border-strong); border-radius: 9px; box-shadow: var(--adopy-shadow-popover); }'
    + '#ct-bud[hidden] { display: none; }'
    + '#ct-bud { --ct-g: #dcf1e4; --ct-gk: #17703f; --ct-y: #fdedc4; --ct-yk: #7a5000; --ct-rk: #b3261e; }'
    + ':root[data-theme="dark"] #ct-bud { --ct-g: #18432c; --ct-gk: #8ee0ae; --ct-y: #4a3a0c; --ct-yk: #f3cf6b; --ct-rk: #ffaca4; }'
    + '#ct-bud .ct-fm-line { display: flex; flex-wrap: wrap; align-items: center; gap: 7px; margin: 0 0 10px; }'
    + '#ct-bud .ct-fm-what { font-size: 12.5px; color: var(--adopy-text-muted); margin-bottom: 8px; overflow-wrap: anywhere; }'
    + '#ct-bud .ct-fm-muted { color: var(--adopy-text-muted); font-size: 13px; } #ct-bud .ct-fm-big { font-size: 20px; font-weight: 600; }'
    + '#ct-bud input { font: inherit; font-size: 16px; color: inherit; width: 96px; min-height: 34px; padding: 4px 9px; background: var(--adopy-surface); border: 1px solid var(--adopy-control-border); border-radius: var(--adopy-radius-sm); }'
    + '#ct-bud input.ct-fm-pct { width: 72px; } #ct-bud input[aria-invalid="true"] { border-color: var(--ct-rk); }'
    + '#ct-bud .ct-fm-change { color: var(--ct-gk); } #ct-bud .ct-fm-change.ct-fm-less { color: var(--ct-rk); }'
    + '#ct-bud .ct-fm-tip { background: var(--ct-g); color: var(--ct-gk); border-radius: var(--adopy-radius-sm); padding: 6px 10px; font-size: 13px; font-weight: 600; margin-bottom: 10px; }'
    + '#ct-bud .ct-fm-tip.ct-fm-none { background: var(--ct-y); color: var(--ct-yk); }'
    + '#ct-bud button { font: inherit; cursor: pointer; min-height: 34px; padding: 4px 11px; color: var(--adopy-text); background: var(--adopy-surface); border: 1px solid var(--adopy-control-border); border-radius: var(--adopy-radius-sm); }'
    + '#ct-bud button[aria-pressed="true"] { background: var(--adopy-selected-bg); border-color: var(--adopy-primary); color: var(--adopy-selected-text); font-weight: 600; }'
    + '#ct-bud .ct-fm-save { background: var(--adopy-primary); border-color: var(--adopy-primary); color: var(--adopy-on-primary); font-weight: 600; }'
    + '#ct-bud button:disabled { opacity: .55; cursor: default; }'
    + '.ct-fm-window { width: min(1500px, 96vw); max-height: 92vh; padding: 14px 16px; border: 1px solid var(--adopy-border-strong); border-radius: 10px; background: var(--adopy-surface); color: var(--adopy-text); }'
    + '.ct-fm-head { display: flex; justify-content: space-between; align-items: center; gap: 12px; }'
    + '.ct-fm-window h2 { font-size: 1.05rem; margin: 0; overflow-wrap: anywhere; } .ct-fm-window h3 { font-size: .95rem; margin: 14px 0 6px; }'
    + '.ct-fm-head button { font: inherit; min-height: 34px; padding: 0 14px; cursor: pointer; color: inherit; background: var(--adopy-surface); border: 1px solid var(--adopy-control-border); border-radius: var(--adopy-radius-sm); }'
    + '.ct-fm-grid { width: 100%; table-layout: fixed; } .ct-fm-grid td { white-space: normal; }'   // the campaign table scrolls in itself
    // the account's own row says nothing here, except why its list was not read, with Retry (ACL-3636)
    + '.ct-fm-grid > tbody > tr:not(.hc-acct-child):not(:has(.hc-rc:not([hidden]))) { display: none; }'
    + '.ct-fm-history { margin: 0; padding-left: 18px; font-size: 13px; overflow-wrap: anywhere; }'
    + '@media (max-width: 600px) {'
    + ' .ct-table .ct-items td:has(.ct-fm-bud) { display: block; border-top: 0; padding-top: 0; text-align: left; }'
    + ' .ct-table .ct-items td.ct-last:has(.ct-fm-acts) { display: block; border-top: 0; padding-top: 0; text-align: left; }'
    + ' .ct-fm-bar { justify-content: flex-start; margin-left: 0; }'
    + ' .ct-fm-window { padding: 10px 8px; } }';
  document.head.appendChild(css);

  window.aclFeedManage = {
    connect: function (api) { feed = api; },
    budgets: budgets,                       // refuses two accounts by itself, whoever calls it
    panel: panel,
    drawn: drawn
  };
})();
