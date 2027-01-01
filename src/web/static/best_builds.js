/* ACL-3535: Best builds of a country. Shows GET /api/best-builds and puts chosen builds into new Builder cards.
   Nothing here publishes: the cards are drafts, the person checks and publishes them in the Builder. */
(function () {
  'use strict';
  var GROUPS = { stable: 'Stable', 'new': 'New', high_cr: 'High CR' };
  var STALE_MS = 10 * 60 * 1000;
  var lastAccount = Object.create(null);      // country -> account chosen here
  var esc = function (v) { return window.aclEscHtml(v); };
  var TEMPLATES_MS = 20 * 1000;               // no answer by then = could not be read
  var DASH = '—';

  function money(v) { return v == null ? DASH : window.aclSourceMoney(v); }
  /* HTML. A budget is in the currency of its own account, not in that of the statistics; unknown = the bare number. */
  function ownMoney(v, currency) {
    return (currency === 'USD' ? '$' : currency ? esc(currency) + ' ' : '') + Number(v).toLocaleString('en-US', { maximumFractionDigits: 2 });
  }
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
    tbody1: 'ad text', thead1: 'headline', device: 'device', gender: 'gender', form_id: 'Instant Form', form_template: 'form template', budget: 'budget', target_cpa: 'Target CPA', end_time: 'end date', start_time: 'start date',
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

  /* A form template lives in one person's library, so a build of somebody else can name one that is not here. */
  function templates() {
    return fetch('/api/form-templates', { credentials: 'same-origin', cache: 'no-store', signal: AbortSignal.timeout(TEMPLATES_MS) })
      .then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; }).then(function (d) {
        if (!d || !Array.isArray(d.templates)) throw new Error('Your form templates could not be read. Try again.');
        window.cbFormTemplates = d.templates;
        return d.templates.map(function (t) { return t.id; });
      });
  }
  function formOf(cid, row) {
    var label = row.dataset.accLabel, key = cid + '|' + label;
    return row.querySelector('form.open-account-form') || Array.from(document.querySelectorAll('form.open-account-form'))
      .filter(function (f) { return f.dataset.cbdKey === key; })[0] || null;      // it may be shown in the Builder drawer
  }
  function Page(root) {
    var cid = root.dataset.country, country = root.dataset.bbCountry;
    var el = function (n) { return root.querySelector('[data-bb="' + n + '"]'); };
    var data = null, at = 0, asking = false, busy = false;
    var tab = '', shut = Object.create(null), open = Object.create(null);
    var ticks = [], shown = '', adNo = 0, links = Object.create(null), linksOf = '', said = null;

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
      return m.amount == null ? '' : ' · ' + ownMoney(m.amount, m.currency) + (m.type === 'lifetime' ? ' lifetime' : ' / day');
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
      var box = el('panel'), use = chosen(), now = find(shown), html = '', acc = account();
      var node = box.contains(document.activeElement) ? document.activeElement : null, act = node ? key(node) : '';
      var caret = node && node.matches('.bb-link') ? [node.selectionStart, node.selectionEnd, node.selectionDirection] : null;
      /* As in Copy to accounts, a link stays with its account: another account starts without one. */
      if (linksOf && acc !== linksOf) links = Object.create(null);
      linksOf = acc;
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
      var names = accounts();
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
      if (act) {
        var back = box.querySelector(act);
        if (back && !back.disabled) back.focus({ preventScroll: true });
        if (back && caret) back.setSelectionRange(caret[0], caret[1], caret[2]);           // the person may be typing
      }
    }
    function noteHtml() {
      return '<div role="status">' + (said ? said.map(function (n) { return '<p class="bb-note ' + (n.cls || '') + '">' + esc(n.text) + '</p>'; }).join('') : '') + '</div>';
    }
    /* A link created in the chosen account's Builder block goes to the link field the person was in (cbCampLink.markedIn). */
    function bindLinks() {
      var row = window.aclFindAccountRow && account() ? window.aclFindAccountRow(cid, account()) : null;
      var form = row ? formOf(cid, row) : null;
      root.querySelectorAll('.bb-link').forEach(function (i) { i._bbForm = form; });
    }
    function paint() { if (data) { paintList(); paintPanel(); } }

    // -- use -------------------------------------------------------------------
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
        var asks = got.slice(1).some(function (d) { return Object.keys(d.form.fields).some(function (k) { return /_form_template$/.test(k) && d.form.fields[k]; }); });
        return (asks ? templates() : Promise.resolve([])).then(function (list) { add(picked, acc, got.slice(1), list, fail); });
      }).catch(function (e) { fail(String(e && e.message || e)); });
    }
    function add(picked, acc, got, library, fail) {
      var row = window.aclFindAccountRow(cid, acc), form = row ? formOf(cid, row) : null;
      if (!form) return fail('The Builder block of ' + acc + ' could not be opened. Try again.');
      if (window.cbAccountBusy && window.cbAccountBusy(window.cbFormKey(form))) return fail(acc + ' is being built. Wait for its run to finish.');
      var notes = [], bare = [], slots = [], failed = [];
      picked.forEach(function (x, i) {
        var link = String(links[x.a.asset] || '').trim(), done;
        try { done = addCard(form, got[i], { link: link, budget: keepsBudget(x.b, acc), templates: library }); }
        catch (e) {
          console.warn('ACL-3535 add a build: ' + (e && e.message || e));
          failed.push(x);
          return;
        }
        slots.push(done.slot);
        if (!link && bare.indexOf(x.a.label) === -1) bare.push(x.a.label);
        if (missingWords(done.missing)) notes.push({ text: dated(x.b.name) + ': fill in ' + missingWords(done.missing) + '.' });
      });
      busy = false;
      ticks = failed.map(function (x) { return x.b.id; });                   // the button now takes only what was not added
      if (failed.length) shown = failed[0].b.id;
      if (bare.length) notes.push({ text: 'No link for ' + bare.join(', ') + ': the link of ' + acc + ' is used.' });
      if (slots.length) notes.unshift({ text: 'Added ' + plural(slots.length, 'campaign', 'campaigns') + ' to ' + acc + '. Check the budget and publish in the Builder.', cls: 'bb-good' });
      if (failed.length) notes.unshift({ text: 'Not added: ' + failed.map(function (x) { return dated(x.b.name); }).join(', ') + '. Try again.', cls: 'bb-bad' });
      try {
        if (slots.length) {
          if (window.cbFresh) window.cbFresh.mark(slots);
          if (window.cbKeep) window.cbKeep.saveSoon();
          if (window.cbDrawer) window.cbDrawer.open();
          if (window.cbTree) { window.cbTree.paint(); window.cbTree.open(slots[0].dataset.cbdId); }
        }
      } catch (e) { console.warn('ACL-3535 show the new cards: ' + (e && e.message || e)); }     // they are in the Builder already
      say(notes);
      paintList();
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
    function input(e) {
      if (e.target.dataset.bbLink === undefined) return;
      links[e.target.dataset.bbLink] = e.target.value;
      if (account()) lastAccount[cid] = account();           // the link is for this account, whatever the Builder opens meanwhile
    }
  }

  /* The ad runs an existing Instant Form or a form template (a website ad may still remember an old one). */
  function usesForm(f, key, source) {
    var ad = /^ad_\d+_/.exec(key)[0], k = +f[ad + 'adset'] || 0;
    return f[(k ? 'adset_' + k + '_' : '') + 'destination'] === 'instant_form' && (f[ad + 'form_source'] === 'template') === (source === 'template');
  }
  /* The rule of Copy to accounts (src/web/copy_to_accounts.py budget_rule): the amount is kept only when both currencies are known and equal. */
  function keepsBudget(b, acc) {
    var from = String((b.budget || {}).currency || '').trim().toUpperCase();
    var to = window.cbLifetime ? String(window.cbLifetime.facts(acc).currency || '').trim().toUpperCase() : '';
    return !!from && from === to;
  }
  /* One new card at the end of the account's list, filled the way a saved draft is. Account-bound fields follow the
     rules of Copy to accounts: Page and pixel Automatic, Instant Form chosen again, the link typed for this asset.
     `how`: {link, budget: keep the amount, templates: ids in this person's library}. Returns {slot, missing}. */
  function addCard(form, got, how) {
    var saved = got.form, fields = Object.assign({}, saved.fields), missing = realMissing(got.missing);
    var lost = function (k) { if (missing.indexOf(k) === -1) missing.push(k); };
    Object.keys(fields).forEach(function (k) {
      if (/^(?:page_id|pixel_id|adset_\d+_pixel|copy_n|twin_n|twin_was|sent_as|sent_d|pub|unfilled)$/.test(k)) fields[k] = '';
      else if (/^(?:(?:adset_\d+_)?budget|target_cpa)$/.test(k)) { if (!how.budget) { fields[k] = ''; lost(k); } }
      else if (/^ad_\d+_form_id$/.test(k) && fields[k]) {
        fields[k] = '';
        if (usesForm(saved.fields, k, '')) lost(k);
      }
      else if (/^ad_\d+_form_template$/.test(k) && fields[k] && how.templates.indexOf(fields[k]) === -1) {
        fields[k] = '';
        if (usesForm(saved.fields, k, 'template')) lost(k);
      }
      else if (/^(?:name_override|adset_\d+_name)$/.test(k) && fields[k]) fields[k] = dated(fields[k]);
    });
    fields.tracking_link = how.link;
    var had = form.querySelectorAll('.cb-slot').length, slot = null;
    try {
      window.cbAddSlot(form);
      slot = form.querySelectorAll('.cb-slot')[had];
      if (!slot) throw new Error('The Builder did not add a campaign.');
      window.cbKeep.writeSlot(slot, { id: slot.dataset.cbdId, fields: fields, shown: saved.shown || {}, hint: saved.hint || '', hints: saved.hints || [], ads: saved.ads || 1 });
      if (window.cbUpdateName) window.cbUpdateName(slot);
      if (window.cbFillFormSelects) window.cbFillFormSelects(slot);
      if (window.cbNumberTwins) { try { window.cbNumberTwins(form, slot); } catch (e) { console.warn('ACL-3535 twin names: ' + (e && e.message || e)); } }
      var gaps = {};
      missing.concat(how.check || []).forEach(function (k) { var f = field(slot, k); gaps[k] = f ? f.value : ''; });
      if (how.origin) gaps._origin = how.origin;                 // ACL-3555: where a duplicate came from
      if (how.names) gaps._names = how.names;                    // names of originals whose files are not chosen
      put(slot, gaps);
      Object.keys(how.names || {}).forEach(function (k) {        // ACL-3555: the original name, as text that selects nothing
        var text = box(slot, k);
        if (text) text.value = how.names[k];
      });
      markMissing(slot);
    } catch (e) {                                       // a half-filled card must not stay behind: the person tries again
      slot = form.querySelectorAll('.cb-slot')[had];
      if (slot) window.cbRemoveSlot(slot);
      throw e;
    }
    return { slot: slot, missing: missing };
  }

  window.aclKeepsBudget = function (currency, account) { return keepsBudget({ budget: { currency: currency } }, account); };
  window.aclMissingWords = missingWords;
  /* ACL-3555: a duplicate from Home goes into a new card of one account, the way a best build does.
     got: {form, missing, check, source, currency}. Resolves to the new card. */
  window.aclAddBuild = function (cid, account, got) {
    var ready = window.aclBuilderLazy ? window.aclBuilderLazy.ensure(cid) : Promise.resolve();
    var asks = Object.keys(got.form.fields).some(function (k) { return /_form_template$/.test(k) && got.form.fields[k]; });
    return Promise.all([ready, asks ? templates() : []]).then(function (answers) {
      var row = window.aclFindAccountRow(cid, account);
      var form = row && formOf(cid, row);
      if (!form) throw new Error('The Builder block of ' + account + ' could not be opened. Try again.');
      if (window.cbAccountBusy && window.cbAccountBusy(window.cbFormKey(form))) throw new Error(account + ' is being built. Wait for its run to finish.');
      var done = addCard(form, got, { link: '', budget: keepsBudget({ budget: { currency: got.currency } }, account),
        templates: answers[1], check: got.check, origin: got.source, names: got.names });
      try {
        if (window.cbFresh) window.cbFresh.mark([done.slot]);
        if (window.cbKeep) window.cbKeep.saveSoon();
        if (window.cbDrawer) window.cbDrawer.open();
        if (window.cbTree) { window.cbTree.paint(); window.cbTree.open(done.slot.dataset.cbdId); }
      } catch (e) { console.warn('ACL-3555 show the new card: ' + (e && e.message || e)); }
      return done.slot;
    });
  };

  // -- fields a restored build does not know ---------------------------------------------------
  /* Kept in the card's hidden .cb-unfilled as {field: value it had}, so they live in the draft record, in the parked
     card and in its copies. A field that got another value is filled. */
  function field(slot, key) { return slot.querySelector('[name="' + CSS.escape('camp_' + slot.dataset.idx + '_' + key) + '"]'); }
  function read(slot) {
    var h = slot && slot.querySelector('.cb-unfilled'), o = null;
    try { o = h && h.value ? JSON.parse(h.value) : null; } catch (e) { o = null; }
    return o && typeof o === 'object' && !Array.isArray(o) ? o : {};
  }
  function put(slot, gaps) {
    var h = slot.querySelector('.cb-unfilled'), v = Object.keys(gaps).length ? JSON.stringify(gaps) : '';
    if (!h || h.value === v) return false;
    h.value = v;
    return true;
  }
  function gapsOf(slot) {
    var gaps = read(slot);
    var bid = field(slot, 'bid_strategy'), auto = !!bid && bid.value !== 'COST_CAP';   // Highest volume has no target
    return Object.keys(gaps).filter(function (k) { var f = field(slot, k); return k.charAt(0) !== '_' && !(auto && k === 'target_cpa') && (!f || f.value === gaps[k]); });
  }
  /* ACL-3555: Stories / Reels of a duplicate holding a name that picks no file. The field is optional, so leaving it
     empty closes its gap; a name written there afterwards has to count all the same. */
  function unpicked(slot) {
    return Object.keys(read(slot)._names || {}).filter(function (k) {
      var f = /^ad_\d+_creative_file_vertical$/.test(k) && field(slot, k), text = f && !f.value && box(slot, k);
      return !!text && !!text.value.trim();
    });
  }
  /* ACL-3555: Stories / Reels of a duplicate holding a name that picks no file. The field is optional, so leaving it
     empty closes its gap; a name written there afterwards has to count all the same. */
  function unpicked(slot) {
    return Object.keys(read(slot)._names || {}).filter(function (k) {
      var f = /^ad_\d+_creative_file_vertical$/.test(k) && field(slot, k), text = f && !f.value && box(slot, k);
      return !!text && !!text.value.trim();
    });
  }
  function box(slot, key) {
    var f = field(slot, key);
    if (key === 'end_time' || key === 'start_time') return slot.querySelector('[data-lt-part="' + key.slice(0, -5) + '"]');
    if (/^ad_\d+_adset$/.test(key)) {                 // the ad set of an ad is not a field on screen: the ad itself is marked
      var own = f && f.closest('.cb-ad-row');
      return own && own.querySelector('.cb-ad-row-label');
    }
    var wrap = f && f.closest('.cb-sel-wrap');
    if (wrap) return wrap.querySelector('.cb-sel-text');
    var pick = /_form_id$/.test(key) ? '.cb-form-select' : /_form_template$/.test(key) ? '.cb-form-template-select' : '';
    if (pick && f) { var row = f.closest('.cb-ad-row'); return row && row.querySelector(pick); }
    return f && f.type !== 'hidden' ? f : null;
  }
  /* The Builder's own error look. Called again when the Builder rebuilds or rewrites the card (_builder_editors.html, writeSlot). */
  /* ACL-3555: one line on a duplicated card: the source and what is still open. */
  function originLine(slot) {
    var text = read(slot)._origin, line = slot.querySelector(':scope > .cb-origin');
    if (!text) { if (line) line.remove(); return; }
    var keys = gapsOf(slot), n = keys.length;
    if (n) text += ' ' + n + (n === 1 ? ' field' : ' fields') + ' to fill or check: ' + missingWords(keys) + '.';
    if (!line) {
      line = document.createElement('p');
      line.className = 'cb-origin';
      line.setAttribute('role', 'status');
      line.style.cssText = 'margin:.35rem 0;font-size:.8rem;color:var(--adopy-text-muted,#647084)';
      slot.insertBefore(line, slot.firstElementChild ? slot.firstElementChild.nextSibling : null);
    }
    if (line.textContent !== text) line.textContent = text;
  }
  function markMissing(slot) {
    if (!slot) return;
    originLine(slot);
    var names = read(slot)._names || {};
    Object.keys(names).forEach(function (k) { var n = box(slot, k); if (n) n.dataset.bbName = names[k]; });
    var open = gapsOf(slot);
    unpicked(slot).forEach(function (k) { if (open.indexOf(k) === -1) open.push(k); });
    var now = open.map(function (k) { return [k, box(slot, k)]; }).filter(function (x) { return x[1]; });
    slot.querySelectorAll('[data-bb-gap]').forEach(function (n) {
      if (now.some(function (x) { return x[1] === n; })) return;
      n.removeAttribute('data-bb-gap');
      n.classList.remove('cb-field-error');
      n.removeAttribute('aria-invalid');
      if (n.matches('.cb-ad-row-label')) n.title = '';
      if (n._bbWas) { n.placeholder = n._bbWas[0]; n.title = n._bbWas[1]; n._bbWas = null; }
    });
    now.forEach(function (x) {
      x[1].setAttribute('data-bb-gap', '');
      x[1].classList.add('cb-field-error');
      x[1].setAttribute('aria-invalid', 'true');
      var original = names[x[0]];                                        // shown again when the text is emptied
      if (original && !x[1]._bbWas) {
        x[1]._bbWas = [x[1].placeholder, x[1].title];
        x[1].placeholder = original + ' \u2014 choose a file';
        x[1].title = 'The original file is ' + original + '. Choose a file.';
      }
      if (/^ad_\d+_adset$/.test(x[0])) x[1].title = 'Check that this ad is in the right ad set. Click to confirm.';
      if (/^adset_\d+_language$/.test(x[0]) && !x[1]._bbWas) {           // an empty field here usually means "same as ad set 1"
        x[1]._bbWas = [x[1].placeholder, x[1].title];
        x[1].placeholder = 'Unknown, fill in';
        x[1].title = 'The saved build does not have the language of this ad set. Fill it in.';
      }
    });
  }
  window.cbMarkRestored = markMissing;
  var OPTIONAL = /(?:^|_)(?:creative_file_vertical|gender|languages|device|os_min)$/;
  function edited(e) {
    var t = e.target, slot = t && t.closest ? t.closest('.cb-slot') : null;
    if (!slot || !Object.keys(read(slot)).length) return;
    /* Leaving a field that shows a value, or a click on the ad, confirms it as it is. An optional field may be right empty. */
    var sure = Object.keys(read(slot)).filter(function (k) {
      if (box(slot, k) !== t) return false;
      if (/^ad_\d+_adset$/.test(k)) return e.type === 'click';
      if (e.type !== 'change' && e.type !== 'focusout') return false;
      return t.value ? !!field(slot, k).value : e.type === 'focusout' && OPTIONAL.test(k);
    });
    setTimeout(function () {                                                 // a list choice writes its value on click
      if (!slot.isConnected || e.type === 'focusout' && !t.isConnected) return;       // the editor was rebuilt, nobody left the field
      if (e.type !== 'input') {                                              // while typing, an emptied field is a gap again
        var gaps = read(slot), left = {};
        gapsOf(slot).forEach(function (k) { if (sure.indexOf(k) === -1) left[k] = gaps[k]; });
        if (gaps._origin) left._origin = gaps._origin;
        if (gaps._names) left._names = gaps._names;
        if (put(slot, left)) slot.querySelector('.cb-unfilled').dispatchEvent(new Event('input', { bubbles: true }));
      }
      markMissing(slot);
    }, 0);
  }
  ['input', 'change', 'click', 'focusout'].forEach(function (n) { document.addEventListener(n, edited, true); });
  function adNumber(row) {
    var f = row.querySelector('[name*="_ad_"]'), m = f && /^camp_\d+_ad_(\d+)_/.exec(f.name);
    return m ? m[1] : '';
  }
  /* The keys follow the Builder's own operations on ads, ad sets and campaigns (report.html calls these). */
  /* ACL-3555: the name of an original file belongs to its ad: it moves and goes with it. */
  function moveNames(names, to) {
    var out = {};
    Object.keys(names || {}).forEach(function (k) { var m = /^ad_(\d+)_(.+)$/.exec(k), n = m && to(m); if (n) out[n] = names[k]; });
    return out;
  }
  window.cbUnfilled = {
    copy: function (from, to) { put(to, read(from)); },
    open: function (slot, key) {                        // a value taken out of the card is asked for like a missing one
      var gaps = read(slot);
      gaps[key] = '';
      put(slot, gaps);
      markMissing(slot);
    },
    renumberAds: function (slot) {
      var gaps = read(slot), out = {}, now = {};
      if (!Object.keys(gaps).length) return;
      slot.querySelectorAll('.cb-ad-row').forEach(function (row, i) { now[adNumber(row)] = i; });
      Object.keys(gaps).forEach(function (k) {
        var m = /^ad_(\d+)_(.+)$/.exec(k);
        if (!m) out[k] = gaps[k];
        else if (now[m[1]] !== undefined) out['ad_' + now[m[1]] + '_' + m[2]] = gaps[k];      // else its ad was removed
      });
      if (out._names) out._names = moveNames(out._names, function (m) { return now[m[1]] !== undefined && 'ad_' + now[m[1]] + '_' + m[2]; });
      put(slot, out);
      setTimeout(function () { if (slot.isConnected) markMissing(slot); }, 0);
    },
    copyAd: function (from, to) {
      var a = from.closest('.cb-slot'), b = to.closest('.cb-slot'), was = 'ad_' + adNumber(from) + '_', now = 'ad_' + adNumber(to) + '_';
      if (!a || !b) return;
      var gaps = read(a), out = a === b ? gaps : read(b);
      Object.keys(gaps).forEach(function (k) { if (k.indexOf(was) === 0) out[now + k.slice(was.length)] = gaps[k]; });
      var names = moveNames(gaps._names, function (m) { return 'ad_' + m[1] + '_' === was && now + m[2]; });
      if (Object.keys(names).length) out._names = Object.assign({}, out._names, names);
      put(b, out);
    },
    copySet: function (slot, k, to) {
      var gaps = read(slot), was = k ? 'adset_' + k + '_' : '', now = 'adset_' + to + '_';
      Object.keys(gaps).forEach(function (key) {
        if (k ? key.indexOf(was) !== 0 : /^ad(?:set)?_\d+_/.test(key)) return;
        if (field(slot, now + key.slice(was.length))) gaps[now + key.slice(was.length)] = gaps[key];
      });
      put(slot, gaps);
      markMissing(slot);
    },
    removeSet: function (slot, k) {
      var gaps = read(slot), out = {};
      Object.keys(gaps).forEach(function (key) {
        var m = /^adset_(\d+)_(.+)$/.exec(key), v = gaps[key];
        if (m && +m[1] === k) return;
        if (/^ad_\d+_adset$/.test(key) && +v > k) v = String(v - 1);
        out[m && +m[1] > k ? 'adset_' + (m[1] - 1) + '_' + m[2] : key] = v;
      });
      put(slot, out);
      markMissing(slot);
    },
    /* Line of the publish check. Without it an ad set with an unknown language would run with the language of ad set 1. */
    lines: function (slot) {
      var files = unpicked(slot).map(function (k) {
        var n = +/^ad_(\d+)_/.exec(k)[1] + 1;
        return { rule: 'restored_' + k, label: 'Choose the Stories / Reels file of ad ' + n, hint: 'or clear the field', status: 'error', detail: '',
          ads: [n], sets: [], field: { sel: '.cb-vertical-search', level: 'ad' }, side: 'client', severity: 'error', topic: 'creative' };
      });
      return files.concat(gapsOf(slot).filter(function (k) { return /^(?:adset_\d+_)?language$/.test(k) && field(slot, k); }).map(function (k) {
        var n = +(/^adset_(\d+)_/.exec(k) || [0, 0])[1] + 1;
        return { rule: 'restored_' + k, label: 'Fill in the language of ad set ' + n, hint: 'the saved build does not have it', status: 'error', detail: '',
          ads: [], sets: [n], field: { sel: '[name$="' + (n > 1 ? '_' + k : '_language') + '"]', level: 'adset' }, side: 'client', severity: 'error', topic: 'audience' };
      }));
    }
  };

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
  document.querySelectorAll('.cb-slot:not([data-cb-compact])').forEach(markMissing);
}());
