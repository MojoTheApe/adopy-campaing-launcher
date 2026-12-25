/* ACL-3535: Best builds of a country. Shows GET /api/best-builds and puts chosen builds into new Builder cards.
   Nothing here publishes: the cards are drafts, the person checks and publishes them in the Builder. */
(function () {
  'use strict';
  var GROUPS = { stable: 'Stable', 'new': 'New', high_cr: 'High CR' };
  var STALE_MS = 10 * 60 * 1000;
  var lastAccount = Object.create(null);      // country -> account chosen here
  var esc = function (v) { return window.aclEscHtml(v); };
  var DASH = '—';

  function money(v) { return v == null ? DASH : window.aclSourceMoney(v); }
  function count(v) { return v == null ? DASH : Number(v).toLocaleString('en-US'); }
  function pct(v) { return v == null ? DASH : Number(v).toFixed(1) + '%'; }
  function plural(n, one, many) { return count(n) + ' ' + (n === 1 ? one : many); }
  function today() {
    var d = new Date(), z = function (n) { return (n < 10 ? '0' : '') + n; };
    return z(d.getDate()) + '.' + z(d.getMonth() + 1);                   // as in the Builder's own names
  }
  function dated(name) { return (name || 'Untitled') + '_' + today(); }
  function nameHtml(name) { return esc(name || 'Untitled').replace(/_/g, '_<wbr>') + '_<wbr><span class="bb-date">' + today() + '</span>'; }
  function period(p) {
    var M = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(' ');
    var a = /^\d+-(\d+)-(\d+)/.exec(p && p.from || ''), b = /^\d+-(\d+)-(\d+)/.exec(p && p.to || '');
    if (!a || !b) return '';
    return M[a[1] - 1] + ' ' + (+a[2]) + '–' + (a[1] === b[1] ? '' : M[b[1] - 1] + ' ') + (+b[2]);
  }
  function button(cta) {
    var t = String(cta || '').replace(/_/g, ' ').trim().toLowerCase();
    return t ? t.charAt(0).toUpperCase() + t.slice(1) : 'Learn more';
  }
  var WORDS = { creative_file: 'creative file', creative_file_vertical: 'Stories / Reels file', copy: 'ad text', adset: 'ad set of the ad',
    form_id: 'Instant Form', form_template: 'form template', budget: 'budget', end_time: 'end date', start_time: 'start date',
    targeting: 'targeting', age: 'age', language: 'language', placements: 'placements', os: 'devices' };
  /* The Page and the pixel belong to an account and are Automatic in every copy, so they are never "missing". */
  function realMissing(keys) {
    return (keys || []).filter(function (k) { return !/(?:^|_)(?:page_id|pixel_id|pixel|tracking_link)$/.test(k); });
  }
  function missingWords(keys) {
    return realMissing(keys).map(function (k) {
      var m = /^(?:(ad|adset)_(\d+)_)?(.+)$/.exec(k), w = WORDS[m[3]] || m[3].replace(/_/g, ' ');
      return m[1] ? w + ' (' + (m[1] === 'ad' ? 'ad ' : 'ad set ') + (+m[2] + 1) + ')' : w;
    }).join(', ');
  }

  function thumb(creative) {
    var c = creative || {};
    if (c.kind === 'image' && c.preview_url) return '<span class="bb-thumb"><img loading="lazy" alt="" src="' + esc(c.preview_url) + '"></span>';
    return '<span class="bb-thumb" aria-hidden="true">' + (c.kind === 'video' ? '▶' : '▧') + '</span>';
  }
  function firstCreative(b) {
    var ad = ads(b)[0];
    return ad && ad.creative;
  }
  function ads(b) {
    return (b.adsets || []).reduce(function (all, s) { return all.concat(s.ads || []); }, []);
  }
  function cells(t) {
    t = t || {};
    return '<td class="bb-n" data-l="FTDs">' + count(t.ftds) + '</td><td class="bb-n' + (t.cpa == null ? '' : ' bb-cpa') + '" data-l="CPA">' + money(t.cpa)
      + '</td><td class="bb-n" data-l="CPL">' + money(t.cpl) + '</td><td class="bb-n" data-l="CR">' + pct(t.cr)
      + '</td><td class="bb-n" data-l="Spend">' + money(t.spend) + '</td>';
  }

  function Page(root) {
    var cid = root.dataset.country, country = root.dataset.bbCountry;
    var el = function (n) { return root.querySelector('[data-bb="' + n + '"]'); };
    var data = null, at = 0, asking = false, busy = false;
    var tab = '', shut = Object.create(null), open = Object.create(null);
    var ticks = [], shown = '', adNo = 0, links = Object.create(null), said = null;

    function all() {
      var out = [];
      ((data && data.assets) || []).forEach(function (a) {
        (a.builds || []).concat(a.early || []).forEach(function (b) { out.push({ a: a, b: b }); });
      });
      return out;
    }
    function find(id) { return all().filter(function (x) { return x.b.id === id; })[0] || null; }
    function fits(b) {
      var who = el('person').value;
      return (!tab || (b.groups || []).indexOf(tab) !== -1) && (!who || (b.people || []).indexOf(who) !== -1);
    }
    /* What "Use" takes: the ticked builds, or the highlighted one when nothing is ticked. */
    function chosen() { return (ticks.length ? ticks : shown ? [shown] : []).map(find).filter(Boolean); }

    // -- reading ---------------------------------------------------------------
    function load() {
      if (asking) return;
      asking = true;
      if (!data) paintState();
      fetch('/api/best-builds?country=' + encodeURIComponent(country), { credentials: 'same-origin', cache: 'no-store' })
        .then(function (r) {
          return r.json().catch(function () { return {}; }).then(function (d) {
            if (!r.ok || !Array.isArray(d.assets)) throw new Error(d.error || 'Best builds could not be loaded.');
            return d;
          });
        })
        .then(function (d) { return { data: d }; }, function (e) {
          return { error: e instanceof TypeError ? 'Best builds could not be loaded. Check the connection.' : String(e.message || e) };
        })
        .then(function (got) {
          asking = false;
          if (got.data) { data = got.data; at = Date.now(); keepChoice(); fillFilters(); paint(); }
          if (got.data) paintState(); else paintState(got.error);
        });
    }
    function keepChoice() {
      ticks = ticks.filter(find);
      if (!find(shown)) { shown = ''; adNo = 0; }
    }
    function fillFilters() {
      [['asset', 'All assets', data.assets.map(function (a) { return [a.asset, a.label]; })],
       ['person', 'Everyone', (data.people || []).map(function (p) { return [p.id, p.name]; })]].forEach(function (f) {
        var s = el(f[0]), was = s.value;
        s.innerHTML = '<option value="">' + f[1] + '</option>' + f[2].map(function (o) {
          return '<option value="' + esc(o[0]) + '">' + esc(o[1]) + '</option>'; }).join('');
        s.value = was;
        if (s.selectedIndex < 0) s.value = '';
      });
    }

    // -- the states ------------------------------------------------------------
    function message(title, text, retry, cls) {
      return '<div class="bb-msg ' + (cls || '') + '"><b>' + esc(title) + '</b>' + (text ? '<p>' + esc(text) + '</p>' : '')
        + (retry ? '<button type="button" data-bb-act="retry">Try again</button>' : '') + '</div>';
    }
    function paintState(error) {
      var box = el('state'), html = '';
      if (error) html = message(error, data ? 'The list below is from the last successful load.' : '', true, 'bb-fail');
      else if (!data) html = message('Loading best builds…');
      else if (data.state === 'stats_unavailable') html = message('Statistics are not available now.', 'Best builds are chosen by their results, so there is nothing to show yet.', true, 'bb-fail');
      else {
        var main = data.assets.some(function (a) { return (a.builds || []).length; });
        if (data.incomplete) html = message('This list may be incomplete.', 'Saved builds could not be read now.', true, all().length ? 'bb-slim' : '');
        else if (!main) html = message('Not enough deposits yet', 'A build appears here after 3 FTDs in the period.'
          + (all().length ? ' Early results are below.' : ''));
      }
      if (box.innerHTML !== html) box.innerHTML = html;
      el('cols').hidden = !data || !all().length;
      el('period').textContent = data && period(data.period) ? period(data.period) + ' · all launches of a build together' : '';
      root.setAttribute('aria-busy', asking ? 'true' : 'false');
    }

    // -- the list --------------------------------------------------------------
    function chips(b) {
      return (b.groups || []).filter(function (g) { return GROUPS[g]; }).map(function (g) {
        return '<span class="bb-chip ' + g + '"' + (g === 'high_cr' && data.country_cr != null
          ? ' title="Country CR: ' + pct(data.country_cr) + '"' : '') + '>' + GROUPS[g] + '</span>';
      }).join('') + (b.partly_restored ? '<span class="bb-chip partly" title="' + esc(missingWords(b.missing)
        ? 'Fill in the Builder: ' + missingWords(b.missing) : 'Restored from the publish log') + '">Partly restored</span>' : '');
    }
    function budget(b) {
      var m = b.budget || {};
      return m.amount == null ? '' : ' · ' + money(m.amount) + (m.type === 'lifetime' ? ' lifetime' : ' / day');
    }
    function fold(key, label) {
      return '<button type="button" class="bb-fold" data-bb-open="' + esc(key) + '" aria-expanded="' + !!open[key] + '" aria-label="' + esc(label)
        + '"><span class="bb-tri">▶</span></button>';
    }
    function buildRows(a, b) {
      var on = ticks.indexOf(b.id) !== -1, cls = 'bb-row' + (on ? ' bb-on' : '') + (shown === b.id ? ' bb-shown' : ''), full = dated(b.name);
      var row = function (key, html, totals, extra) {
        return '<tr class="' + cls + '" data-bb-row="' + esc(b.id) + '"' + (extra || '') + '><td>' + html + '</td>' + cells(totals) + '</tr>';
      };
      var out = row(b.id, '<div class="bb-line"><input type="checkbox" data-bb-tick="' + esc(b.id) + '"' + (on ? ' checked' : '') + ' aria-label="Select ' + esc(full) + '">'
        + fold(b.id, 'Ad sets of ' + full) + thumb(firstCreative(b))
        + '<div class="bb-who"><div><button type="button" class="bb-name" data-bb-show="' + esc(b.id) + '"' + (shown === b.id ? ' aria-current="true"' : '') + '>'
        + nameHtml(b.name) + '</button>' + chips(b) + '</div><small>' + esc(a.label) + budget(b) + ' · ' + plural(b.launches, 'launch', 'launches') + '</small></div></div>', b.totals);
      if (!open[b.id]) return out;
      var n = 0;
      (b.adsets || []).forEach(function (s, k) {
        var key = b.id + '#' + k;
        if (open[key] === undefined) open[key] = true;
        out += row(key, '<div class="bb-line bb-l2">' + fold(key, 'Ads of ' + dated(s.name)) + '<div class="bb-who"><div><b>' + nameHtml(s.name) + '</b><small>Ad set</small></div>'
          + '<small>' + esc(s.summary) + '</small></div></div>', s.totals);
        (s.ads || []).forEach(function (ad) {
          var no = n++;
          if (!open[key]) return;
          out += row('', '<div class="bb-line bb-l3">' + thumb(ad.creative) + '<div class="bb-who"><div><button type="button" class="bb-name" data-bb-show="' + esc(b.id) + '" data-bb-ad="' + no + '">'
            + esc(ad.name) + '</button><small>Ad</small></div><small>' + plural(ad.texts_count, 'text', 'texts') + ' · ' + esc(button(ad.button)) + '</small></div></div>', ad.totals, ' data-bb-ad="' + no + '"');
        });
      });
      return out;
    }
    function table(rows, label) {
      return '<table class="bb-table" aria-label="' + label + '"><colgroup><col><col class="bb-c1"><col class="bb-c2"><col class="bb-c3"><col class="bb-c4"><col class="bb-c5"></colgroup>'
        + '<thead><tr><th scope="col">Campaign</th><th scope="col" class="bb-n">FTDs</th><th scope="col" class="bb-n">CPA</th><th scope="col" class="bb-n">CPL</th>'
        + '<th scope="col" class="bb-n">CR</th><th scope="col" class="bb-n">Spend</th></tr></thead><tbody>' + rows + '</tbody></table>';
    }
    function paintList() {
      var want = el('asset').value, rows = '', early = '', whole = !tab && !el('person').value;
      data.assets.forEach(function (a) {
        if (want && a.asset !== want) return;
        var list = (a.builds || []).filter(fits);
        if (list.length) {
          var ftds = whole ? a.ftds : list.reduce(function (n, b) { return n + ((b.totals || {}).ftds || 0); }, 0);
          rows += '<tr class="bb-asset"><th colspan="6" scope="rowgroup"><button type="button" data-bb-shut="' + esc(a.asset) + '" aria-expanded="' + !shut[a.asset] + '"><span class="bb-tri">▶</span><b>'
            + esc(a.label) + '</b><small>' + plural(list.length, 'build', 'builds') + ' · ' + plural(ftds, 'FTD', 'FTDs') + '</small></button></th></tr>';
          if (!shut[a.asset]) rows += list.map(function (b) { return buildRows(a, b); }).join('');
        }
        early += (a.early || []).filter(fits).map(function (b) { return buildRows(a, b); }).join('');
      });
      var html = rows ? '<div class="bb-card">' + table(rows, 'Best builds') + '</div>' : '';
      if (early) html += '<section class="bb-card bb-early"><div class="bb-early-head"><b>Early results</b><p>1–2 FTDs. Not enough deposits yet.</p></div>' + table(early, 'Early results') + '</section>';
      if (!html) html = message('No builds match these filters.');
      var box = el('lists'), act = box.contains(document.activeElement) ? key(document.activeElement) : '';
      box.innerHTML = html;
      if (act) { var back = box.querySelector(act); if (back) back.focus({ preventScroll: true }); }
    }
    /* The same control after a repaint, so the keyboard keeps its place. */
    function key(node) {
      return ['data-bb-tick', 'data-bb-open', 'data-bb-shut', 'data-bb-show', 'data-bb-drop', 'data-bb-act', 'data-bb-link'].filter(function (n) { return node.hasAttribute(n); })
        .map(function (n) { return '[' + n + '="' + CSS.escape(node.getAttribute(n)) + '"]'
          + (n !== 'data-bb-show' ? '' : node.hasAttribute('data-bb-ad') ? '[data-bb-ad="' + node.getAttribute('data-bb-ad') + '"]' : ':not([data-bb-ad])'); })[0] || '';
    }

    // -- the panel -------------------------------------------------------------
    function accounts() { return (window.aclAccountOptionsFor ? window.aclAccountOptionsFor(cid) : []).map(function (o) { return o.label; }); }
    function account() {
      var list = accounts();
      if (list.indexOf(lastAccount[cid]) !== -1) return lastAccount[cid];
      var act = null;
      try { act = window.cbTree && window.cbTree.active(); } catch (e) { act = null; }
      if (act && act.country === cid && list.indexOf(act.account) !== -1) return act.account;
      return list.length === 1 ? list[0] : '';
    }
    function adHtml(ad) {
      var c = ad.creative || {}, media;
      if (!c.preview_url) media = '<div class="bb-nofile">' + (c.in_library ? 'No preview' : 'This file is not in the library') + (c.name ? '<br>' + esc(c.name) : '') + '</div>';
      else if (c.kind === 'video') media = window.aclVideoPlaceholder(c.preview_url, '', 'width:100%;height:100%;border:0;background:#000;color:#fff;cursor:pointer;font:inherit');
      else media = '<img alt="" src="' + esc(c.preview_url) + '">';
      return '<div class="fb-feed-preview"><div class="fb-feed-header"><div class="fb-feed-avatar" aria-hidden="true"></div><div><div class="fb-feed-page-name">Your page</div>'
        + '<div class="fb-feed-sponsored">Sponsored</div></div></div>' + (ad.text ? '<div class="fb-feed-body">' + esc(ad.text) + '</div>' : '')
        + '<div class="fb-feed-media">' + media + '</div><div class="fb-feed-link-bar"><div class="fb-feed-link-text"><div class="fb-feed-link-title">' + esc(ad.headline)
        + '</div></div><span class="fb-feed-cta">' + esc(button(ad.button)) + '</span></div></div>';
    }
    function paintPanel() {
      var box = el('panel'), use = chosen(), now = find(shown), html = '';
      var act = box.contains(document.activeElement) ? key(document.activeElement) : '';
      if (!use.length) { box.innerHTML = '<p class="bb-note">Choose a campaign to see its ad and use it.</p>' + noteHtml(); return; }
      if (ticks.length) {
        html += '<div class="bb-ptop"><h3>' + plural(ticks.length, 'campaign', 'campaigns') + ' selected</h3><button type="button" class="bb-plain" data-bb-act="clear">Clear</button></div>';
        use.forEach(function (x) {
          var name = dated(x.b.name), t = x.b.totals || {};
          html += '<div class="bb-pick' + (x.b.id === shown ? ' bb-shown' : '') + '"><button type="button" data-bb-show="' + esc(x.b.id) + '" title="' + esc(name) + '"' + (x.b.id === shown ? ' aria-current="true"' : '') + '>'
            + thumb(firstCreative(x.b)) + '<span class="bb-ptext"><span class="bb-pname">' + nameHtml(x.b.name) + '</span><small>' + plural(t.ftds, 'FTD', 'FTDs') + ' · <b>' + money(t.cpa) + '</b></small></span></button>'
            + '<button type="button" class="bb-plain" data-bb-drop="' + esc(x.b.id) + '" aria-label="Remove ' + esc(name) + '">×</button></div>';
        });
      }
      if (now) {
        if (ticks.indexOf(shown) === -1) html += '<h3>' + nameHtml(now.b.name) + '</h3>';
        var list = ads(now.b);
        adNo = Math.min(adNo, Math.max(0, list.length - 1));
        if (now.b.partly_restored) html += '<p class="bb-note">Partly restored.' + (missingWords(now.b.missing) ? ' Fill in the Builder: ' + esc(missingWords(now.b.missing)) + '.' : '') + '</p>';
        if (list.length) {
          var f = (list[adNo].totals || {}).ftds;
          html += '<div class="bb-ad">' + adHtml(list[adNo]) + '</div><div class="bb-arrows"><button type="button" data-bb-act="prev" aria-label="Previous ad"' + (adNo ? '' : ' disabled') + '>‹</button><span aria-live="polite">Ad '
            + (adNo + 1) + ' of ' + list.length + (f == null ? '' : ' · ' + plural(f, 'FTD', 'FTDs')) + '</span><button type="button" data-bb-act="next" aria-label="Next ad"' + (adNo < list.length - 1 ? '' : ' disabled') + '>›</button></div>';
        }
      }
      var acc = account(), names = accounts();
      html += '<select class="bb-select" data-bb-act="account" aria-label="Account">' + (acc ? '' : '<option value="">' + (names.length ? 'Choose an account' : 'No account in this country') + '</option>')
        + names.map(function (n) { return '<option' + (n === acc ? ' selected' : '') + '>' + esc(n) + '</option>'; }).join('') + '</select>';
      var seen = {};
      use.forEach(function (x) {
        if (seen[x.a.asset]) return;
        seen[x.a.asset] = true;
        html += '<label class="bb-field">' + esc(x.a.label) + ' link<input type="url" class="bb-input bb-link" placeholder="https://…" autocomplete="off" data-bb-link="' + esc(x.a.asset) + '" value="' + esc(links[x.a.asset] || '') + '"></label>';
      });
      html += '<button type="button" class="bb-use" data-bb-act="use"' + (acc && !busy ? '' : ' disabled') + '>' + (busy ? 'Adding…' : use.length === 1 ? 'Use build' : 'Use ' + use.length + ' builds') + '</button>' + noteHtml();
      box.innerHTML = html;
      bindLinks();
      if (act) { var back = box.querySelector(act); if (back && !back.disabled) back.focus({ preventScroll: true }); }
    }
    function noteHtml() {
      return '<div role="status">' + (said ? said.map(function (n) { return '<p class="bb-note ' + (n.cls || '') + '">' + esc(n.text) + '</p>'; }).join('') : '') + '</div>';
    }
    /* A link created in the chosen account's Builder block goes to the link field the person was in (cbCampLink.markedIn). */
    function bindLinks() {
      var row = window.aclFindAccountRow && account() ? window.aclFindAccountRow(cid, account()) : null;
      var form = row ? formOf(row) : null;
      root.querySelectorAll('.bb-link').forEach(function (i) { i._bbForm = form; });
    }
    function paint() { if (data) { paintList(); paintPanel(); } }

    // -- use -------------------------------------------------------------------
    function formOf(row) {
      var label = row.dataset.accLabel, key = cid + '|' + label;
      return row.querySelector('form.open-account-form') || Array.from(document.querySelectorAll('form.open-account-form'))
        .filter(function (f) { return f.dataset.cbdKey === key; })[0] || null;      // it may be shown in the Builder drawer
    }
    function say(list) { said = list; paintPanel(); }
    function use() {
      var picked = chosen(), acc = account();
      if (busy || !picked.length || !acc) return;
      busy = true; said = null; paintPanel();
      var fail = function (text) { busy = false; say([{ text: text, cls: 'bb-bad' }]); };
      var ready = window.aclBuilderLazy ? window.aclBuilderLazy.ensure(cid) : Promise.resolve();
      /* Every form is read before the first card is added: a failure leaves the Builder as it was. */
      Promise.all([ready].concat(picked.map(function (x) {
        return fetch('/api/best-builds/form?country=' + encodeURIComponent(country) + '&id=' + encodeURIComponent(x.b.id), { credentials: 'same-origin', cache: 'no-store' })
          .then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (d) {
              if (!r.ok || !d.form || !d.form.fields) throw new Error((d.error || 'The build could not be read.') + ' (' + dated(x.b.name) + ')');
              return d;
            });
          }, function () { throw new Error('The build could not be read. Check the connection.'); });
      }))).then(function (got) {
        var row = window.aclFindAccountRow(cid, acc), form = row ? formOf(row) : null;
        if (!form) return fail('The Builder block of ' + acc + ' could not be opened. Try again.');
        if (window.cbAccountBusy && window.cbAccountBusy(window.cbFormKey(form))) return fail(acc + ' is being built. Wait for its run to finish.');
        var notes = [], bare = [], slots = picked.map(function (x, i) {
          var link = String(links[x.a.asset] || '').trim();
          if (!link && bare.indexOf(x.a.label) === -1) bare.push(x.a.label);
          var slot = addCard(form, got[i + 1], link), words = missingWords(slot._bbMissing.map(function (m) { return m.key; }));
          if (words) notes.push({ text: dated(x.b.name) + ': fill in ' + words + '.' });
          return slot;
        });
        busy = false;
        if (window.cbFresh) window.cbFresh.mark(slots);
        if (window.cbKeep) window.cbKeep.saveSoon();
        if (window.cbDrawer) window.cbDrawer.open();
        if (window.cbTree) { window.cbTree.paint(); window.cbTree.open(slots[0].dataset.cbdId); }
        if (bare.length) notes.push({ text: 'No link for ' + bare.join(', ') + ': the link of ' + acc + ' is used.' });
        ticks = [];
        say([{ text: 'Added ' + plural(slots.length, 'campaign', 'campaigns') + ' to ' + acc + '. Check the budget and publish in the Builder.', cls: 'bb-good' }].concat(notes));
        paintList();
      }).catch(function (e) { fail(String(e && e.message || e)); });
    }
    return { load: load, paint: paint, account: account, root: root, isOld: function () { return !data || Date.now() - at > STALE_MS; },
      data: function () { return data; },
      click: click, change: change, input: input };

    // -- events ----------------------------------------------------------------
    function show(id, ad) { shown = id; adNo = ad || 0; paint(); }
    function tick(id, on) {
      ticks = ticks.filter(function (x) { return x !== id; });
      if (on) { ticks.push(id); shown = id; adNo = 0; } else if (shown === id && ticks.length) { shown = ticks[0]; adNo = 0; }
      said = null;
      paint();
    }
    function click(e) {
      var t = e.target, hit = function (a) { return t.closest('[' + a + ']'); }, h;
      if ((h = hit('data-bb-tab'))) {
        tab = h.dataset.bbTab;
        root.querySelectorAll('[data-bb-tab]').forEach(function (b) { b.setAttribute('aria-pressed', b === h ? 'true' : 'false'); });
        if (data) paintList();
      } else if ((h = hit('data-bb-shut'))) { shut[h.dataset.bbShut] = !shut[h.dataset.bbShut]; paintList(); }
      else if ((h = hit('data-bb-open'))) { open[h.dataset.bbOpen] = !open[h.dataset.bbOpen]; paintList(); }
      else if (hit('data-bb-tick')) return;                                  // the change event does it
      else if ((h = hit('data-bb-drop'))) tick(h.dataset.bbDrop, false);
      else if ((h = hit('data-bb-act'))) {
        var act = h.dataset.bbAct;
        if (act === 'retry') { el('state').innerHTML = message('Loading best builds…'); load(); }
        else if (act === 'clear') { ticks = []; said = null; paint(); }
        else if (act === 'prev') { adNo -= 1; paintPanel(); }
        else if (act === 'next') { adNo += 1; paintPanel(); }
        else if (act === 'use') use();
      } else if ((h = hit('data-bb-show') || hit('data-bb-row'))) show(h.dataset.bbShow || h.dataset.bbRow, +h.dataset.bbAd || 0);
    }
    function change(e) {
      var t = e.target;
      if (t.dataset.bbTick) tick(t.dataset.bbTick, t.checked);
      else if (t.dataset.bbAct === 'account') { lastAccount[cid] = t.value; said = null; paintPanel(); }
      else if (t === el('asset') || t === el('person')) { if (data) paintList(); }
    }
    function input(e) { if (e.target.dataset.bbLink !== undefined) links[e.target.dataset.bbLink] = e.target.value; }
  }

  /* The ad runs an existing Instant Form (a website ad may still remember an old one). */
  function usesForm(f, key) {
    var ad = key.replace(/form_id$/, ''), k = +f[ad + 'adset'] || 0;
    return f[(k ? 'adset_' + k + '_' : '') + 'destination'] === 'instant_form' && f[ad + 'form_source'] !== 'template';
  }
  /* One new card at the end of the account's list, filled the way a saved draft is. Account-bound fields follow the
     rules of Copy to accounts: Page and pixel Automatic, Instant Form chosen again, the link typed for this asset. */
  function addCard(form, got, link) {
    var saved = got.form, fields = Object.assign({}, saved.fields), missing = realMissing(got.missing);
    Object.keys(fields).forEach(function (k) {
      if (/^(?:page_id|pixel_id|adset_\d+_pixel|copy_n|twin_n|twin_was|sent_as|sent_d|pub)$/.test(k)) fields[k] = '';
      else if (/^ad_\d+_form_id$/.test(k) && fields[k]) {
        fields[k] = '';
        if (usesForm(saved.fields, k) && missing.indexOf(k) === -1) missing.push(k);
      }
      else if (/^(?:name_override|adset_\d+_name)$/.test(k) && fields[k]) fields[k] = dated(fields[k]);
    });
    fields.tracking_link = link;
    window.cbAddSlot(form);
    var slots = form.querySelectorAll('.cb-slot'), slot = slots[slots.length - 1];
    window.cbKeep.writeSlot(slot, { id: slot.dataset.cbdId, fields: fields, shown: saved.shown || {}, hint: saved.hint || '', hints: saved.hints || [], ads: saved.ads || 1 });
    if (window.cbUpdateName) window.cbUpdateName(slot);
    if (window.cbFillFormSelects) window.cbFillFormSelects(slot);
    if (window.cbNumberTwins) { try { window.cbNumberTwins(form, slot); } catch (e) { console.warn('ACL-3535 twin names: ' + (e && e.message || e)); } }
    var idx = slot.dataset.idx;
    slot._bbAds = slot.querySelectorAll('.cb-ad-row').length;
    slot._bbMissing = missing.map(function (k) {
      var f = slot.querySelector('[name="camp_' + idx + '_' + k + '"]');
      return { key: k, was: f ? f.value : '' };
    });
    markMissing(slot);
    return slot;
  }

  // -- missing fields of a restored build, in the Builder's own error look -----------------------
  function box(slot, key) {
    var f = slot.querySelector('[name="camp_' + slot.dataset.idx + '_' + key + '"]');
    if (key === 'end_time' || key === 'start_time') return slot.querySelector('[data-lt-part="' + key.slice(0, -5) + '"]');
    if (/^ad_\d+_adset$/.test(key)) {                 // the ad set of an ad is not a field on screen: the ad itself is marked
      var own = f && f.closest('.cb-ad-row');
      return own && own.querySelector('.cb-ad-row-label');
    }
    var wrap = f && f.closest('.cb-sel-wrap');
    if (wrap) return wrap.querySelector('.cb-sel-text');
    if (/_form_id$/.test(key) && f) { var row = f.closest('.cb-ad-row'); return row && row.querySelector('.cb-form-select'); }
    return f && f.type !== 'hidden' ? f : null;
  }
  /* Called again when the Builder rebuilds the card's editor (_builder_editors.html). */
  function markMissing(slot) {
    if (!slot || !slot._bbMissing) return;
    var rows = slot.querySelectorAll('.cb-ad-row').length;
    slot._bbMissing = slot._bbMissing.filter(function (m) {
      if (rows < slot._bbAds && /^ad_/.test(m.key)) return false;          // an ad was removed: the numbers name other ads now
      var f = slot.querySelector('[name="camp_' + slot.dataset.idx + '_' + m.key + '"]'), at = box(slot, m.key);
      var same = !m.done && (!f || f.value === m.was);
      if (at) {
        at.classList.toggle('cb-field-error', same);
        if (same) at.setAttribute('aria-invalid', 'true'); else at.removeAttribute('aria-invalid');
        if (/_adset$/.test(m.key)) at.title = same ? 'Check that this ad is in the right ad set. Click to confirm.' : '';
      }
      return same;
    });
  }
  window.cbMarkRestored = markMissing;
  function edited(e) {
    var slot = e.target && e.target.closest ? e.target.closest('.cb-slot') : null;
    if (!slot || !slot._bbMissing) return;
    if (e.type === 'click') slot._bbMissing.forEach(function (m) { if (/_adset$/.test(m.key) && box(slot, m.key) === e.target) m.done = true; });
    else slot._bbMissing.forEach(function (m) { if (box(slot, m.key) === e.target) m.done = !!e.target.value; });
    setTimeout(function () { markMissing(slot); }, 0);                       // a list choice writes its value on click
  }
  ['input', 'change', 'click'].forEach(function (n) { document.addEventListener(n, edited, true); });

  // -- start ------------------------------------------------------------------
  var pages = Object.create(null);
  function opened() {
    var root = document.querySelector('.bb.view-panel.active');
    if (!root) return;
    var p = pages[root.id] || (pages[root.id] = new Page(root));
    if (p.data()) p.paint();
    if (p.isOld()) p.load();
  }
  ['click', 'change', 'input'].forEach(function (n) {
    document.addEventListener(n, function (e) {
      var root = e.target.closest ? e.target.closest('.bb.view-panel') : null, p = root && pages[root.id];
      if (p) p[n](e);
    });
  });
  document.addEventListener('acl:viewchange', opened);
  opened();
}());
