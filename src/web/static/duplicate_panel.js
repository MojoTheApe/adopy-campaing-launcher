/* ACL-3632: the Duplicate panel of Home. It says what is copied and what is left to fill in, the person ticks own
   accounts, and one Builder card opens per campaign and account. Nothing is published.

   window.aclDuplicatePanel.open(rows, opener): rows of the company traffic feed; `ad_sets` of a row = how many ad sets
   its campaign has, when the button stood on the campaign. What the panel says is read from the
   same /api/company-traffic/duplicate answer a card is made of. Names come from people: they are only set as text. */
(function () {
  'use strict';
  var STATES = { active: 'Active', nospend: 'No spend', issue: 'Issue', dead: 'Dead', new: 'New', unknown: 'Unknown' };
  var P = null;                       // the open panel

  function el(tag, text, cls) {
    var n = document.createElement(tag);
    if (text !== undefined && text !== null) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  }
  function fold(v) { return String(v || '').trim().toLowerCase(); }
  function plural(n, word) { return n + ' ' + word + (n === 1 ? '' : 's'); }
  function unique(list) { return Array.from(new Set(list)); }
  /* What the server tells campaigns apart by. */
  function keyOf(row) { return JSON.stringify([row.country, row.account, row.adset]); }
  function money(n, cur) {
    return (!cur ? '' : cur === 'USD' ? '$' : cur + ' ') + Number(n).toLocaleString('en-US', { maximumFractionDigits: 2 });
  }
  function ask(row, to) {
    var q = new URLSearchParams({ country: row.country, account: row.account, adset: row.adset, to: to });
    return fetch('/api/company-traffic/duplicate?' + q.toString(), { credentials: 'same-origin', cache: 'no-store' }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok || !d.form) throw new Error(d.error || 'This did not work. Try again in a minute.');
        return d;
      });
    }, function () { throw new Error('This did not work. Check the connection.'); });
  }

  /* -- what is copied ------------------------------------------------------ */

  function adSets(f) {
    var out = [];
    for (var k = 0; k < (Number(f.adset_count) || 1); k++) out.push(k ? 'adset_' + k + '_' : '');
    return out;
  }
  function ads(f) {
    var out = [];
    for (var i = 0; i < (Number(f.ad_count) || 0); i++) out.push('ad_' + i + '_');
    return out;
  }
  function audience(f, pre) {
    var low = function (v) { return v && fold(v) !== 'all' ? v : ''; };
    return [f[pre + 'targeting'], f[pre + 'age'] ? f[pre + 'age'] + '+' : '', low(f[pre + 'gender']), low(f[pre + 'os']),
      low(f[pre + 'device']), [f[pre + 'language'], f[pre + 'languages']].filter(Boolean).join(', ')].filter(Boolean).join(', ');
  }
  function facts(got) {
    var f = got.form.fields;
    // Without a saved composition the card has one ad set and one ad: that is not what the campaign has.
    if (!got.campaign) {
      var words = audience(f, '');
      return [['Ad sets', 'Not known (the card has 1)'], ['Ads', 'Not known (the card has 1)'],
        ['Audience', words ? 'From the ad set name: ' + words + ' (check it)' : 'Not known'],
        ['Budget', 'Not known'], ['Texts', 'Not known']];
    }
    var sets = adSets(f), list = ads(f);
    var videos = list.filter(function (a) { return f[a + 'creative_type'] === 'Video'; }).length, images = list.length - videos;
    var written = list.filter(function (a) { return f[a + 'tbody1'] || f[a + 'thead1'] || f[a + 'copy']; }).length;
    var who = unique(sets.map(function (p) { return audience(f, p) || 'Not known'; }));
    return [['Ad sets', String(sets.length)],
      ['Ads', [videos ? plural(videos, 'video') : '', images ? plural(images, 'image') : ''].filter(Boolean).join(', ') || '0'],
      ['Audience', who.join(' · ')],
      ['Budget', f.budget ? money(f.budget, got.currency) + (f.budget_type === 'lifetime' ? ' lifetime' : ' a day') +
        (got.currency ? '' : ', currency not known') : 'Not known'],
      ['Texts', !written ? 'Not known' : written === list.length ? 'Copied' : 'For ' + written + ' of ' + list.length + ' ads']];
  }
  /* What the card will leave empty: what the answer lacks, and what a card never takes from another account. */
  function toFill(got, accounts) {
    var f = got.form.fields, out = [];
    var website = adSets(f).some(function (p) { return f[p + 'destination'] !== 'instant_form'; });
    if (website) out.push('landing link');
    var keys = got.missing.slice();
    ads(f).forEach(function (a) {
      var set = Number(f[a + 'adset']) || 0;
      if (f[(set ? 'adset_' + set + '_' : '') + 'destination'] !== 'instant_form') return;
      if (f[a + 'form_source'] === 'template') { if (f[a + 'form_template']) out.push('Instant Form template, if you do not have it'); }
      else if (f[a + 'form_id']) keys.push(a + 'form_id');
    });
    var words = window.aclMissingWords ? window.aclMissingWords(unique(keys)) : unique(keys).join(', ');
    if (words) out.push(words);
    if (f.budget) {
      var other = accounts.filter(function (a) { return !window.aclKeepsBudget || !window.aclKeepsBudget(got.currency, a.name); });
      if (other.length) out.push('budget for ' + other.map(function (a) { return a.name; }).join(', ') + ' (currency differs or is not known)');
    }
    return unique(out);
  }

  /* -- accounts ------------------------------------------------------------ */

  /* One entry per own account, in whatever countries it stands. */
  function accounts() {
    var feed = window.aclCompanyTraffic, by = new Map();
    ((feed && feed.ownAccounts && feed.ownAccounts()) || []).forEach(function (a) {
      var had = by.get(fold(a.account));
      if (had) had.countries.push(a.country);
      else by.set(fold(a.account), { name: a.account, countries: [a.country], state: a.state, note: a.note });
    });
    return Array.from(by.values()).sort(function (a, b) { return a.name.localeCompare(b.name); });
  }
  function blocked(a) { return a.state === 'issue' || a.state === 'dead'; }
  function chosen() { return accounts().filter(function (a) { return !blocked(a) && P.ticks.has(fold(a.name)); }); }
  function here(a) { return P.items.some(function (i) { return a.countries.indexOf(i.row.country) !== -1; }); }
  function preTick() {
    if (P.ticked) return;
    var first = accounts().filter(function (a) { return !blocked(a) && here(a); })
      .sort(function (a, b) { return (b.state === 'active') - (a.state === 'active'); })[0];
    P.ticked = true;
    if (first) P.ticks.add(fold(first.name));
  }
  /* The Builder block of this account, of the campaign's country when the account stands there. */
  function builderBlock(account, country) {
    var found = Array.from(document.querySelectorAll('#aov .aov-block')).filter(function (block) {
      return Array.from(block.querySelectorAll('tr.aov-row .aov-nm')).some(function (n) { return fold(n.textContent) === fold(account); });
    });
    var same = found.filter(function (block) {
      var table = block.querySelector('table');
      return table && fold(table.getAttribute('data-country-name')) === fold(country);
    })[0] || found[0];
    return same ? same.getAttribute('data-aov-slug') : '';
  }

  /* -- campaigns and cards ------------------------------------------------- */

  function markOf(item) { return (item.got && item.got.campaign) || item.key; }
  function doneKey(item, account) { return JSON.stringify([item.key, fold(account.name)]); }
  /* Opened cards are kept by row, not by campaign: what is known about a campaign can change between two presses. */
  function openedRows(item, account) {
    var rows = P.items.filter(function (i) { return markOf(i) === markOf(item); });
    return { all: rows.length, open: rows.filter(function (i) { return P.done.has(doneKey(i, account)); }).length };
  }
  /* Only when every ticked row of the campaign is in a card: an extra card is seen and deleted, a lost ad set is not. */
  function opened(item, account) { var n = openedRows(item, account); return n.open === n.all; }
  function partly(item) {
    var names = accounts().filter(function (a) { var n = openedRows(item, a); return n.open && n.open < n.all; }).map(function (a) { return a.name; });
    return names.length ? 'A card with a part of this campaign is already open in ' + names.join(', ') + '. The next card has the whole campaign.' : '';
  }
  /* Two ticked ad sets of one campaign copy the same composition: one card. */
  function campaigns() {
    var seen = new Set();
    return P.items.filter(function (i) {
      var id = markOf(i);
      if (i.error || seen.has(id)) return false;
      seen.add(id);
      return true;
    });
  }
  function pairs() {
    var list = chosen(), out = [];
    campaigns().forEach(function (item) {
      list.forEach(function (a) {
        if (!opened(item, a)) out.push({ item: item, account: a });
      });
    });
    return out;
  }
  /* A campaign without a saved composition is copied by one ad set: the others are left out, and that is said. */
  function leftOut(item) {
    var n = item.row.ad_sets;
    return item.got && !item.got.campaign && n > 1 ? 'Only ad set ' + item.row.adset + ' of ' + n + ' is copied. Duplicate the others on the Ad sets tab.' : '';
  }
  function otherBuyer() {
    var feed = window.aclCompanyTraffic, why = feed && feed.otherBuyer ? feed.otherBuyer() : '';
    return why && why + ' to open cards in Builder.';
  }
  /* Everything a card is made of. */
  function madeOf(got) {
    return JSON.stringify([got.form, got.missing, got.check, got.source, got.currency, got.names, !!got.failed, got.campaign, got.name]);
  }
  function nameOf(item) { return (item.got && item.got.name) || item.row.adset; }

  function load(item) {
    var panel = P, own = accounts();
    var probe = own.filter(function (a) { return !blocked(a); })[0] || own[0];
    item.error = '';
    if (!probe) { item.got = null; return; }
    item.loading = true;
    ask(item.row, probe.name).then(function (got) { item.got = got; }, function (e) { item.got = null; item.error = e.message; })
      .then(function () { item.loading = false; if (P === panel) paint(); });
  }

  function open(pair, panel) {
    var item = pair.item, name = pair.account.name;
    return ask(item.row, name).then(function (got) {
      if (P !== panel) return null;
      // The card must be what the panel said.
      if (madeOf(got) !== pair.said) {
        item.got = got;
        throw Object.assign(new Error('changed'), { changed: true });
      }
      var cid = builderBlock(name, item.row.country);
      if (!cid) throw new Error('The Builder block of ' + name + ' could not be opened. Try again.');
      return window.aclAddBuild(cid, name, got).then(function () {
        panel.made += 1;
        panel.items.forEach(function (i) { if (markOf(i) === markOf(item)) panel.done.add(doneKey(i, pair.account)); });
      });
    });
  }

  function go() {
    var panel = P, list = pairs();
    if (panel.busy || !list.length || otherBuyer()) return;
    // what the person saw when they pressed: a change found on the way stops the other cards of this campaign too
    list.forEach(function (pair) { pair.said = madeOf(pair.item.got); });
    var changed = [];
    panel.busy = true;
    panel.failed = [];
    var run = list.reduce(function (before, pair, n) {
      return before.then(function () {
        if (P !== panel) return null;                  // closed: no further cards
        panel.status = 'Opening card ' + (n + 1) + ' of ' + list.length + '…';
        paint();
        return open(pair, panel).catch(function (e) {
          if (e.changed) {                             // said once, however many accounts it was for
            if (changed.indexOf(nameOf(pair.item)) === -1) changed.push(nameOf(pair.item));
            return;
          }
          panel.failed.push(nameOf(pair.item) + ' → ' + pair.account.name + ': ' + (e.message || String(e)));
        });
      });
    }, Promise.resolve());
    run.then(function () {
      if (P !== panel) return;
      panel.busy = false;
      panel.status = '';
      if (changed.length) panel.failed.unshift('What is known about ' + changed.join(', ') + ' has changed. Check it above and press again.');
      if (!panel.failed.length) return close();
      var made = panel.made;
      if (made) panel.status = plural(made, 'card') + (made === 1 ? ' is' : ' are') + ' open in Builder.';
      paint();
    });
  }

  /* -- drawing ------------------------------------------------------------- */

  function source(item) {
    var row = item.row, cpa = row.ftds > 0 && row.spend > 0 ? money(Math.ceil(row.spend / row.ftds - 1e-6), row.currency) : '';
    return 'From ' + (row.mine ? 'my account' : row.buyer_name) + ' · ' + row.account + (cpa ? ' · CPA ' + cpa : '');
  }
  function campaignBlock(item, many) {
    var box = el('section', null, 'dp-camp');
    if (many) box.appendChild(el('h3', nameOf(item)));
    box.appendChild(el('p', source(item), 'dp-muted'));
    if (nameOf(item) !== item.row.adset) box.appendChild(el('p', 'Ad set: ' + item.row.adset, 'dp-muted dp-pre'));
    if (item.loading) box.appendChild(el('p', 'Reading what is copied…', 'dp-muted')).setAttribute('role', 'status');
    else if (item.error) {
      var line = el('p', item.error + ' ', 'dp-bad');
      line.setAttribute('role', 'alert');
      line.appendChild(button('Try again', 'retry:' + item.key, function () { load(item); paint(); }));
      box.appendChild(line);
    } else if (item.got) {
      var dl = el('dl');
      facts(item.got).forEach(function (fact) { dl.append(el('dt', fact[0]), el('dd', fact[1])); });
      box.appendChild(dl);
      var note = el('p', item.got.source, 'dp-muted');
      if (item.got.failed) note.append(' ', button('Try again', 'retry:' + item.key, function () { load(item); paint(); }));
      box.appendChild(note);
      if (partly(item)) box.appendChild(el('p', partly(item), 'dp-need dp-pre'));
      if (leftOut(item)) box.appendChild(el('p', leftOut(item), 'dp-need dp-pre'));
      var need = el('div', null, 'dp-need'), fill = toFill(item.got, chosen());
      need.appendChild(el('p', 'You fill in: ' + (fill.join(', ') || 'nothing')));
      var check = (item.got.check || []).length && window.aclMissingWords ? window.aclMissingWords(item.got.check) : '';
      if (check) need.appendChild(el('p', 'Check: ' + check));
      box.appendChild(need);
    }
    return box;
  }
  function button(text, key, action) {
    var b = el('button', text, 'dp-b');
    b.type = 'button';
    b.setAttribute('data-k', key);
    b.addEventListener('click', action);
    return b;
  }

  function accountLine(a, inHere) {
    var off = blocked(a), on = !off && P.ticks.has(fold(a.name));
    var label = el('label', null, 'dp-acc' + (off ? ' dp-off' : on ? ' dp-on' : '')), box = el('input');
    box.type = 'checkbox';
    box.checked = on;
    box.disabled = off || P.busy;
    box.setAttribute('data-k', 'acc:' + fold(a.name));
    box.addEventListener('change', function () {
      if (box.checked) P.ticks.add(fold(a.name)); else P.ticks.delete(fold(a.name));
      paint();
    });
    var dot = el('span', null, 'ct-dot');
    dot.setAttribute('data-state', a.state);
    dot.setAttribute('aria-hidden', 'true');
    var right = inHere ? STATES[a.state] : (off ? STATES[a.state] + ' · ' : '') + a.countries.join(', ');
    var made = campaigns().some(function (i) { return opened(i, a); });
    var words = el('span', right + (made ? ' · card opened' : ''), 'dp-right');
    if (off && a.note) words.appendChild(el('small', a.note));
    label.append(box, dot, el('span', a.name, 'dp-name'), words);
    return label;
  }

  function connect() {
    return button('Connect another account', 'connect', function () {
      var link = document.querySelector('.sidebar-link[data-view="accounts"]');
      close();
      if (link) link.click();
    });
  }

  function paint() {
    if (!P) return;
    preTick();
    var d = P.dialog, body = d.querySelector('.dp-body'), many = P.items.length > 1;
    var at = d.contains(document.activeElement) ? document.activeElement.getAttribute('data-k') : '';
    var top = body.scrollTop;
    var shown = campaigns().concat(P.items.filter(function (i) { return i.error; }));
    d.querySelector('h2').textContent = many ? plural(campaigns().length, 'campaign') : nameOf(P.items[0]);
    body.textContent = '';
    shown.forEach(function (item) { body.appendChild(campaignBlock(item, many)); });
    body.appendChild(el('h3', 'To my accounts'));
    var own = accounts();
    if (otherBuyer()) body.appendChild(el('p', otherBuyer(), 'dp-bad'));
    if (!own.length) body.appendChild(el('p', 'You have no accounts to copy into.', 'dp-muted'));
    var countries = unique(P.items.map(function (i) { return i.row.country; }));
    [[true, countries.join(', ')], [false, 'Other countries']].forEach(function (group) {
      var list = own.filter(function (a) { return here(a) === group[0]; });
      if (!list.length && (!group[0] || !own.length)) return;
      body.appendChild(el('p', group[1], 'dp-group'));
      if (!list.length) body.appendChild(el('p', 'No accounts in this country', 'dp-muted'));
      list.forEach(function (a) { body.appendChild(accountLine(a, group[0])); });
    });
    if (own.length) body.appendChild(el('p', 'Page and pixel are Automatic. A card targets the country of its account.', 'dp-muted'));
    body.appendChild(connect());
    body.scrollTop = top;
    var end = d.querySelector('.dp-foot'), status = end.querySelector('[role="status"]'), bad = end.querySelector('[role="alert"]');
    status.textContent = P.status || '';
    bad.textContent = P.failed.length ? 'Not opened: ' + P.failed.join(' ') : '';
    var n = pairs().length, go_ = end.querySelector('.dp-go');
    go_.textContent = 'Open ' + plural(n, 'card') + ' in Builder';
    go_.disabled = !n || P.busy || !!otherBuyer() || !window.aclAddBuild || campaigns().some(function (i) { return i.loading || !i.got; });
    if (at) {
      var back = d.querySelector('[data-k="' + CSS.escape(at) + '"]');
      if (back && !back.disabled) back.focus({ preventScroll: true });
      else d.querySelector('[data-k="close"]').focus({ preventScroll: true });
    }
  }

  function close() {
    var panel = P;
    if (!panel) return;
    P = null;
    if (panel.dialog.open) panel.dialog.close();
    panel.dialog.remove();
    // the list was possibly drawn again: the same button is found by its name
    var seen = function (n) { return n && n.isConnected && n.getClientRects().length; };
    var to = seen(panel.opener) ? panel.opener : Array.from(panel.focus ? document.querySelectorAll('[data-f="' + CSS.escape(panel.focus) + '"]') : [])
      .filter(seen)[0] || document.querySelector('#ct-body [data-f^="country:"]');
    if (to) to.focus({ preventScroll: true });
  }

  function keys(e) {
    if (e.key === 'Escape') e.stopPropagation();
    if (e.key !== 'Tab') return;
    var all = Array.from(P.dialog.querySelectorAll('button:not(:disabled), input:not(:disabled)'));
    var n = all.indexOf(document.activeElement);
    if (e.shiftKey ? n <= 0 : n === all.length - 1) {
      e.preventDefault();
      all[e.shiftKey ? all.length - 1 : 0].focus();
    }
  }

  function show(rows, opener) {
    var seen = new Set();
    var items = (rows || []).filter(function (r) { return r.matched && !seen.has(keyOf(r)) && seen.add(keyOf(r)); })
      .map(function (r) { return { row: r, key: keyOf(r) }; });
    if (!items.length) return false;
    close();
    var d = el('dialog', null, 'dp');
    var head = el('div', null, 'dp-head'), title = el('h2');
    title.id = 'dp-title';
    d.setAttribute('aria-labelledby', title.id);
    var x = button('✕', 'close', close);
    x.setAttribute('aria-label', 'Close');
    head.append(title, x);
    var foot = el('div', null, 'dp-foot'), status = el('p', null, 'dp-muted'), bad = el('p', null, 'dp-bad');
    status.setAttribute('role', 'status');
    bad.setAttribute('role', 'alert');
    var goButton = button('', 'go', go);
    goButton.className = 'dp-go';
    foot.append(status, bad, goButton);
    d.append(head, el('div', null, 'dp-body'), foot);
    d.addEventListener('cancel', function (e) { e.preventDefault(); close(); });
    d.addEventListener('close', function () { if (P && P.dialog === d) close(); });
    d.addEventListener('keydown', keys);
    document.body.appendChild(d);
    P = { dialog: d, items: items, ticks: new Set(), done: new Set(), made: 0, failed: [], status: '', busy: false,
      opener: opener || null, focus: opener ? opener.getAttribute('data-f') : '' };
    d.showModal();
    x.focus();
    items.forEach(load);
    paint();
    return true;
  }

  window.aclDuplicatePanel = {
    open: show,
    refresh: function () { if (P) paint(); }          // the feed was drawn again: account states may differ
  };
})();
