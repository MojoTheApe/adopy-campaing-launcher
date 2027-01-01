/* ACL-3177: the Keitaro link of the account's Landings row, independent of LP duplication.
   Landing URLs come from a ready LP duplication request of this account or are typed by hand (1–10).
   An unconfirmed, failed or unconfigured LP duplication never hides or disables this block; a later
   LP duplication result never replaces URLs the buyer typed without the buyer pressing "Use". */
(function () {
  'use strict';
  var listSeq = 0;  // ACL-3111: unique datalist ids across account blocks
  var MAX_URLS = 10;

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function accountKey(label) {
    return String(label || '').trim().replace(/\s+/g, ' ').replace(/^facebook[\s:_-]*/i, '').trim().toLowerCase();
  }
  function readJson(r) {
    return r.json().then(function (d) { return [r.ok, d || {}, r.status]; },
                         function () { return [false, {}, r.status]; });
  }
  function text(v) { return typeof v === 'string' && v.trim() ? v.trim() : ''; }
  // ACL-3147: one landing, however it is written (scheme, trailing slash, case of the host).
  function urlKey(u) {
    try { var p = new URL(String(u || '').trim()); return p.host + p.pathname.replace(/\/+$/, '') + p.search; } catch (e) { return ''; }
  }
  // Distinct non-empty assets, case and spaces ignored, the first spelling kept.
  function distinctAssets(rows) {
    var seen = {};
    return rows.map(function (l) { return String(l.asset || '').replace(/\s+/g, ' ').trim(); }).filter(function (a) {
      var k = a.toLowerCase();
      if (!a || seen[k]) return false;
      seen[k] = true;
      return true;
    });
  }
  function isReady(rec) {
    return !!rec && (rec.status === 'succeeded' || rec.status === 'mixed') && (rec.result_urls || []).length > 0;
  }
  function lines(value) {
    return String(value || '').split('\n').map(function (s) { return s.trim(); }).filter(Boolean);
  }
  // Scheme and host only, as the server checks it again (http(s), a host, no user, no custom port).
  function badUrl(u) {
    try {
      var p = new URL(u);
      if ((p.protocol !== 'http:' && p.protocol !== 'https:') || !p.hostname || p.username || p.password) return true;
      return !!p.port && p.port !== '80' && p.port !== '443';
    } catch (e) { return true; }
  }

  function init(root) {
    var kt = root.querySelector('[data-keitaro]');
    var openBtn = root.querySelector('[data-keitaro-open]');
    if (!kt || !openBtn || root._ktReady) return;
    var q = function (sel) { return kt.querySelector(sel); };
    var ktUrls = q('[data-keitaro-urls]');
    var ktSource = q('[data-keitaro-source]');
    var ktUse = q('[data-keitaro-use]');
    var ktBrand = q('[data-keitaro-brand]');
    var ktManager = q('[data-keitaro-manager]');
    var ktDomain = q('[data-keitaro-domain]');
    var ktList = q('[data-keitaro-domains]');
    var ktDomainNote = q('[data-keitaro-domain-note]');
    var ktGo = q('[data-keitaro-go]');
    var ktNew = q('[data-keitaro-new]');
    var ktClose = q('[data-keitaro-close]');
    var ktMsg = q('[data-keitaro-msg]');
    var ktOut = q('[data-keitaro-result]');
    // A page without the full markup (version skew) leaves this block off and says why in the console.
    if (!(ktUrls && ktSource && ktUse && ktBrand && ktManager && ktDomain && ktList && ktDomainNote && ktGo &&
          ktNew && ktClose && ktMsg && ktOut)) {
      console.warn('ACL-3177: the Keitaro link block is incomplete; it stays off');
      return;
    }
    root._ktReady = true;
    if (root.getAttribute('data-keitaro-enabled') !== '1') return;  // the button keeps "when Keitaro is configured"
    openBtn.disabled = false;
    openBtn.title = 'Create a Keitaro tracking link from landing URLs';
    // ACL-3147: both are optional (an older page still pre-fills the field)
    var ktBrandNote = q('[data-keitaro-brand-note]');
    var ktAssets = q('[data-keitaro-assets]');
    if (ktAssets) { ktAssets.id = 'kt-assets-' + (++listSeq); ktBrand.setAttribute('list', ktAssets.id); }
    ktList.id = 'kt-domains-' + (++listSeq);
    ktDomain.setAttribute('list', ktList.id);
    var account = root.getAttribute('data-landings-account') || '';
    var revision = root.getAttribute('data-workspace-revision') || '';
    if (!/^[a-f0-9]{64}$/.test(revision)) revision = '';
    var country = root.getAttribute('data-landings-country') || '';
    // ACL-3225: this block's requests and link are of its own country; the others are listed read-only.
    var countryKey = root.getAttribute('data-landings-country-key') || '';
    function sameAccount(r) { return accountKey(r.facebook_account) === accountKey(account); }
    function ownCountry(r) { return !countryKey || String(r.country_key || '') === countryKey; }
    function mineOf(rows) { return rows.filter(function (r) { return sameAccount(r) && ownCountry(r); }); }
    var ktOthers = document.createElement('div');
    ktOthers.className = 'cb-lqa-note';
    ktOthers.setAttribute('data-keitaro-others', '');
    ktOthers.hidden = true;
    ktOut.parentNode.insertBefore(ktOthers, ktOut.nextSibling);
    // "Other countries of this account": the map's country links and other countries' ready links.
    // Text and links only: no button, never the URL box, the result or the Create buttons.
    function paintOthers(rows) {
      var seen = {}, items = [];
      var pf = (window.ACCOUNT_PREFLIGHT && window.ACCOUNT_PREFLIGHT[account]) || {};
      var links = pf.links || {};
      Object.keys(links).sort().forEach(function (k) {
        if (k === countryKey || !text(links[k]) || seen[text(links[k])]) return;
        seen[text(links[k])] = true; items.push([k, text(links[k])]);
      });
      (rows || []).forEach(function (r) {
        if (!sameAccount(r) || ownCountry(r) || !isReady(r) || !r.keitaro) return;
        var url = text(r.keitaro.tracking_url);
        if (!url || seen[url]) return;
        seen[url] = true; items.push([text(r.country) || String(r.country_key || ''), url]);
      });
      ktOthers.replaceChildren();
      ktOthers.hidden = !items.length;
      if (!items.length) return;
      ktOthers.appendChild(el('div', null, 'Other countries of this account:'));
      items.forEach(function (it) {
        var line = el('div', null, it[0] + ' · ');
        var a = el('a', null, it[1]);
        a.setAttribute('data-keitaro-other-country', it[0]);
        if (/^https?:\/\//i.test(it[1])) { a.href = it[1]; a.target = '_blank'; a.rel = 'noopener noreferrer'; }
        line.appendChild(a);
        ktOthers.appendChild(line);
      });
    }
    function paintOthersSafely(rows) {
      try { paintOthers(rows); } catch (e) { ktOthers.hidden = true; console.warn('ACL-3225: other countries list failed', e); }
    }

    // The landing URLs: a ready LP duplication record (until the buyer edits them) or typed by hand.
    var record = null;        // the LP duplication record whose URLs are in the box
    var offered = null;       // a ready record not used because the buyer typed other URLs
    var autoUrls = null;      // the text this script put in the box; anything else was typed
    // ACL-3147: the account's picked landings and this person's last used asset; null until read
    var picked = null, lastAsset = '';
    var assetRequest = 0;     // ACL-3670: only the newest read counts (a quick close and reopen)
    var brandTouched = false;  // typed, picked or cleared by the person: nothing writes the field again
    var shown = null;         // the link shown in the result, with the inputs it was made from
    var sending = false, sentManager = '';
    var managerRequest = 0, domainRequest = 0;
    var fallbackNote = '', createError = '';

    var managersFor = null;   // 'manual' or the record id whose managers are loaded or loading (B5, R7)
    var failedFor = null;     // ... whose managers list failed: a retry keeps the fallback list
    var managersOk = false;
    var managersSettled = false;
    var ktProblem = '';       // the managers failure, kept in front of later list messages
    var ktFallback = '';      // the record's requester, used only when the managers list failed (B4)
    var domainsFor = null;
    var ktDomains = [];       // [{id, name, group, own}] of the manager in domainsFor
    var domainsReady = false;

    // ACL-3102 [Q2-A]: a ready request whose landing answered non-2xx keeps this block, with a warning and
    // "Create tracking link anyway"; any other state, or lqa_landing.js missing or throwing, is today's button.
    var GO_TEXT = ktGo.textContent;
    var ktWarn = null;
    function paintLanding() {
      var L = window.aclLqaLanding || null, mode = 'normal', said = null;
      try {
        if (L && record) { mode = L.keitaroMode(record); said = mode === 'warn' ? L.text(record) : null; }
      } catch (e) { console.warn('ACL-3102: lqa_landing failed in the Keitaro block', e); mode = 'normal'; said = null; }
      var warn = mode === 'warn';
      ktGo.textContent = warn ? 'Create tracking link anyway' : GO_TEXT;
      if (!warn) { if (ktWarn) { ktWarn.remove(); ktWarn = null; } return; }
      if (!ktWarn) {
        ktWarn = el('div', 'cb-lqa-bad');
        ktWarn.setAttribute('data-keitaro-landing-warn', '');
        ktSource.parentNode.insertBefore(ktWarn, ktSource.nextSibling);
      }
      ktWarn.textContent = said && typeof said.text === 'string' ? said.text : 'The landing page does not open yet.';
    }

    function ktSay(t, bad) {
      ktMsg.textContent = [createError, t].filter(Boolean).join(' ');
      ktMsg.classList.toggle('cb-lqa-bad', !!bad || !!createError);
    }
    function createFailed(message) {
      createError = message;
      ktSay('');
    }
    function ktSayList(t, bad) { ktSay([ktProblem, fallbackNote, t].filter(Boolean).join(' '), bad || !!ktProblem); }
    function ktCode() { return ktManager.value || (managersOk ? '' : ktFallback); }

    // "HTTPS://Tkr.Lions.Example/x?y" -> "tkr.lions.example"
    function domainKey(value) {
      var s = String(value || '').trim().toLowerCase().replace(/^https?:\/\//, '');
      return s.split(/[\/?#\s]/)[0].replace(/\.$/, '');
    }
    function resolveDomain(value) {
      var key = domainKey(value);
      return key ? ktDomains.filter(function (d) { return d.name === key; })[0] || null : null;
    }
    function paintDomainNote() {
      var typed = ktDomain.value.trim();
      var match = resolveDomain(typed);
      var note = '', bad = false;
      if (typed && domainsFor && ktDomains.length && !match) { note = 'No active Keitaro domain named ' + domainKey(typed); bad = true; }
      else if (match && !match.own) note = "Another team's domain" + (match.group ? ' (' + match.group + ')' : '');
      ktDomainNote.textContent = note;
      ktDomainNote.classList.toggle('cb-lqa-bad', bad);
    }
    function clearDomains() {
      domainsFor = null; ktDomains = []; domainsReady = false;
      ktList.replaceChildren();
      paintDomainNote();
    }
    function loadDomains(code) {
      if (!code || domainsFor === code) return;
      clearDomains();
      domainsFor = code;
      var request = ++domainRequest;
      fetch('/api/keitaro/domains?all=1&requester_id=' + encodeURIComponent(code) + (revision ? '&account=' + encodeURIComponent(account) + '&revision=' + encodeURIComponent(revision) : '')).then(readJson).then(function (x) {
        if (request !== domainRequest || domainsFor !== code) return;
        if (!x[0] || !Array.isArray(x[1].domains)) {
          domainsFor = null; ktSayList(text(x[1].error) || 'Could not load the tracking domains.', true); return;
        }
        var rows = x[1].domains.filter(function (d) { return d && d.id != null && domainKey(d.name); })
          .map(function (d) { return {id: d.id, name: domainKey(d.name), group: text(d.group), own: d.own !== false}; });
        domainsReady = true;
        ktDomains = rows.filter(function (d) { return d.own; }).concat(rows.filter(function (d) { return !d.own; }));
        ktDomains.forEach(function (d) {
          var o = el('option');
          o.value = d.name;
          o.label = d.group ? d.name + ' · ' + d.group : d.name;
          ktList.appendChild(o);
        });
        ktSayList(ktDomains.length ? '' : 'No active tracking domains.', !ktDomains.length);
        paintDomainNote();
      }).catch(function (e) {
        if (request !== domainRequest || domainsFor !== code) return;
        console.warn('ACL-3177: Keitaro tracking domains failed', e);
        domainsFor = null; ktSayList('Could not load the tracking domains.', true);
      });
    }
    function managerChanged() {
      var code = ktCode();
      if (code) { ktSayList(''); loadDomains(code); return; }
      clearDomains();
      if (managersOk) ktSay('Choose a Campaign Manager.', true);
      else if (managersSettled) ktSay(ktProblem + ' Reopen the panel to retry.', true);
    }
    // The managers list is asked once per source (a record, or typed URLs); later paints keep the choice (B5).
    function loadManagers(id, requester) {
      if (managersFor === id) return;
      var request = ++managerRequest;
      fallbackNote = '';
      var retry = failedFor === id;
      managersFor = id; failedFor = null; managersOk = false; managersSettled = retry;
      ktFallback = text(requester);
      if (!retry) {
        ktProblem = '';
        while (ktManager.options.length > 1) ktManager.remove(1);
        ktManager.value = '';
        clearDomains();
      }
      fetch('/api/keitaro/managers?requester_id=' + encodeURIComponent(ktFallback) + (revision ? '&account=' + encodeURIComponent(account) + '&revision=' + encodeURIComponent(revision) : '')).then(readJson).then(function (x) {
        if (request !== managerRequest || managersFor !== id) return;  // R7: an answer for a source no longer shown
        var list = x[0] && Array.isArray(x[1].managers) ? x[1].managers : null;
        if (!list) {
          var why = new Error('no managers');
          why.detail = typeof x[1].error === 'string' ? text(x[1].error).slice(0, 200) : '';
          throw why;
        }
        while (ktManager.options.length > 1) ktManager.remove(1);
        ktProblem = '';
        list.forEach(function (m) {
          var code = m && m.id != null ? String(m.id) : '';
          if (!code) return;
          var name = text(m.name) || code;
          var o = el('option', null, text(m.team) ? name + ' · ' + text(m.team) : name);
          o.value = code;
          ktManager.appendChild(o);
        });
        var codes = list.map(function (m) { return m && m.id != null ? String(m.id) : ''; });
        managersOk = true; managersSettled = true;
        ktManager.value = [x[1].logged_as, x[1].requester].filter(function (c) {
          return c && codes.indexOf(String(c)) >= 0;
        }).map(String)[0] || '';
        if (ktManager.value && ktManager.value !== String(x[1].logged_as)) {
          fallbackNote = 'Logged as is not a Keitaro manager. Using requester ' +
            ktManager.selectedOptions[0].textContent + '.';
        }
        managerChanged();
      }).catch(function (e) {
        if (request !== managerRequest || managersFor !== id) return;
        console.warn('ACL-3177: Keitaro managers failed', e);
        managersOk = false; managersSettled = true;
        ktProblem = 'Could not load the Keitaro managers.' + (e && e.detail ? ' (' + e.detail + ')' : '');
        managerChanged();
        managersFor = null;  // the next source change or reopening asks again
        failedFor = id;
      });
    }

    function inputs() { return [ktUrls, ktBrand, ktManager, ktDomain]; }
    function lock(on) {
      inputs().forEach(function (i) { i.disabled = on; });
      ktGo.disabled = ktNew.disabled = ktUse.disabled = on;
    }
    // What a press would send now; a shown link made from the same inputs keeps "Create" off.
    function current() {
      return [lines(ktUrls.value).join('\n'), ktBrand.value.trim(), ktCode(), domainKey(ktDomain.value)].join('|');
    }
    function syncGo() {
      if (sending) return;
      var same = !!shown && (shown.inputs === null ? lines(ktUrls.value).join('\n') === shown.urls
                                                   : shown.inputs === current());
      ktGo.disabled = same;
      ktGo.title = same ? 'Already created. Change the landings, asset, manager or domain, or press "Create a new link".' : '';
      ktNew.hidden = !shown;
    }

    function trackingField() {
      // ACL-3535: the campaign link the person is in; without one, the account's field as before.
      var own = window.cbCampLink ? window.cbCampLink.markedIn(root.closest('form')) : null;
      if (own) return own;
      var box = root.closest('.cb-preflight-body') || root.parentNode;
      return box ? box.querySelector('input[name="tracking_link"]') : null;
    }
    function copy(url, btn) {
      var done = function () { btn.textContent = 'Copied'; setTimeout(function () { btn.textContent = 'Copy'; }, 1500); };
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(url).then(done, function (e) {
            console.warn('ACL-3177: copy failed', e); ktSay('Copy failed. Select the link and copy it.', true);
          });
          return;
        }
      } catch (e) { console.warn('ACL-3177: copy failed', e); }
      ktSay('Copy failed. Select the link and copy it.', true);
    }
    // ACL-3177 [Q5-A, A9]: the row's Tracking link is filled only when empty; the buyer still presses Save there.
    // ACL-3670: `field` is the one the buyer was in when Create was pressed, never one chosen since.
    function offerToField(url, field) {
      if (!field || !field.isConnected || !url) return '';
      var now = field.value.trim();
      if (!now) {
        field.value = url;
        field.dispatchEvent(new Event('input', {bubbles: true}));
        return field.name === 'tracking_link' ? ' It is in the Tracking link field: press Save there.' : ' It is in the link field you chose.';
      }
      if (now === url) return '';
      var use = el('button', 'cb-field-save-btn cb-landing-secondary', 'Use this link');
      use.type = 'button';
      use.setAttribute('data-keitaro-fill', '');
      use.addEventListener('click', function () {
        field.value = url;
        field.dispatchEvent(new Event('input', {bubbles: true}));
        use.remove();
        ktSay(field.name === 'tracking_link' ? 'The Tracking link field now holds this link: press Save there.' : 'The link field you chose now holds this link.');
      });
      ktOut.appendChild(use);
      return '';
    }
    function showLink(link) {
      ktOut.replaceChildren();
      var url = text(link.tracking_url);
      var a = el('a', null, url);
      a.href = /^https:\/\//i.test(url) ? url : '#'; a.target = '_blank'; a.rel = 'noopener noreferrer';
      ktOut.appendChild(a);
      var c = el('button', 'cb-field-save-btn cb-landing-secondary', 'Copy');
      c.type = 'button';
      c.setAttribute('data-keitaro-copy', '');
      c.addEventListener('click', function () { copy(url, c); });
      ktOut.appendChild(c);
      if (text(link.name)) ktOut.appendChild(el('div', null, text(link.name)));
      if (text(link.manager)) ktOut.appendChild(el('div', null, 'Manager: ' + text(link.manager)));
      shown = {inputs: current(), url: url};
      syncGo();
      return url;
    }
    // A link the record already has: its inputs are not known here, so "same" means the same landings.
    function showRecordLink(rec) {
      showLink(rec.keitaro);
      shown.inputs = null;
      shown.urls = (rec.result_urls || []).join('\n');
      syncGo();
    }

    function setHint() {
      if (record) ktSource.textContent = 'From LP duplication request ' + record.request_id;
      else ktSource.textContent = lines(ktUrls.value).length ? 'Typed by hand' : 'Type the landing URLs, one per line.';
      ktSource.classList.remove('cb-lqa-bad');
      ktUse.hidden = !offered;
      if (offered) ktUse.textContent = 'Use the URLs of LP duplication request ' + offered.request_id;
      paintLanding();
    }
    function useRecord(rec) {
      record = rec; offered = null;
      autoUrls = (rec.result_urls || []).join('\n');
      ktUrls.value = autoUrls;
      setHint();
      paintAsset();
      loadManagers(rec.request_id, rec.requester_name || rec.requester_id);  // ACL-3189 (R6)
      if (managersSettled && !domainsFor) loadDomains(ktCode());  // a failed list load is asked again
      if (rec.keitaro && text(rec.keitaro.tracking_url)) {
        showRecordLink(rec);
        ktSay('');
      } else if (shown && shown.inputs !== current()) {
        ktOut.replaceChildren(); shown = null; syncGo();
      }
    }
    // A ready LP duplication record of this account (from the list, or announced by the Generate panel).
    function offer(rec) {
      if (!isReady(rec) || !sameAccount(rec) || !ownCountry(rec)) return;
      var typed = ktUrls.value !== '' && ktUrls.value !== autoUrls;
      if (record && record.request_id === rec.request_id) {
        // the same request again (a poll, reopening): its own link, as the server keeps it, is repainted
        if (!typed && !ktUrls.disabled) {
          record = rec;
          paintLanding();
          if (rec.keitaro && text(rec.keitaro.tracking_url) && (!shown || shown.url === text(rec.keitaro.tracking_url))) {
            var inputsNow = shown && shown.inputs;
            showRecordLink(rec);
            if (inputsNow) { shown.inputs = inputsNow; syncGo(); }
          }
        }
        return;
      }
      // ACL-3670: while a link is being made the URLs stay its own; typed ones are never replaced silently either.
      if (typed || sending) {
        offered = (rec.result_urls || []).join('\n') === lines(ktUrls.value).join('\n') ? null : rec;
        setHint();
        return;
      }
      useRecord(rec);
    }
    function readRecords() {
      if (root.getAttribute('data-lqa-enabled') !== '1') { paintOthersSafely([]); return Promise.resolve(); }
      return fetch('/api/limited-qa/requests').then(readJson).then(function (x) {
        if (!x[0]) {
          paintOthersSafely([]);
          ktSource.textContent = 'LP duplication requests could not be read; type the landing URLs.';
          ktSource.classList.add('cb-lqa-bad');
          return;
        }
        // newest first: the newest ready request of this account, even when a newer one failed (R6)
        var mine = mineOf(x[1].requests || []);
        var ready = mine.filter(isReady)[0];
        paintOthersSafely(x[1].requests || []);
        if (ready) offer(ready);
      }).catch(function (e) {
        console.warn('ACL-3177: LP duplication list for the Keitaro link failed', e);
        ktSource.textContent = 'LP duplication requests could not be read; type the landing URLs.';
        ktSource.classList.add('cb-lqa-bad');
      });
    }
    // ACL-3147: the asset of the landings used (else of all picked ones), else the last used one. Landings
    // with different assets fill nothing. An untouched field follows the current source, also back to empty.
    function paintAsset() {
      if (brandTouched || picked === null || ktBrand.disabled) return;
      var used = (record ? record.source_urls || [] : lines(ktUrls.value)).map(urlKey).filter(Boolean);
      var matched = picked.filter(function (l) { return used.indexOf(urlKey(l.url)) >= 0; });
      var assets = distinctAssets(matched.length ? matched : picked);
      var value = assets.length === 1 ? assets[0] : assets.length ? '' : lastAsset;
      var differ = assets.length > 1;
      ktBrand.value = value;
      if (ktAssets) {
        ktAssets.replaceChildren();
        (differ ? assets : []).forEach(function (name) { var o = el('option'); o.value = name; ktAssets.appendChild(o); });
      }
      if (ktBrandNote) {
        ktBrandNote.textContent = differ ? 'The landings have different assets (' + assets.join(', ') + '). Choose one.'
          : !value ? '' : !assets.length ? 'Last used by you for this account.'
          : matched.length ? 'From the landing.' : 'From the account’s picked landing.';
        ktBrandNote.classList.toggle('cb-lqa-bad', differ);
      }
      syncGo();
    }
    function readAsset() {
      var body = new FormData(); body.append('account_label', account); if (revision) body.append('workspace_revision', revision); body.append('op', 'get');
      var mine = ++assetRequest;
      fetch('/api/account-landings', {method: 'POST', body: body}).then(readJson).then(function (x) {
        if (mine !== assetRequest) return;
        if (!x[0] || !Array.isArray(x[1].landings)) throw new Error('HTTP ' + x[2]);
        picked = x[1].landings;
        lastAsset = text(x[1].last_asset);
        paintAsset();
      }).catch(function (e) { console.warn('ACL-3177: the picked landings (asset) could not be read', e); });
    }

    function open() {
      kt.hidden = false;
      setHint();
      readAsset();
      if (record && !managersFor) loadManagers(record.request_id, record.requester_name || record.requester_id);  // ACL-3189 (R6)
      if (managersSettled && !domainsFor) loadDomains(ktCode());
      // The managers are asked once the source is known: a ready request's requester, or typed URLs.
      readRecords().then(function () {
        if (kt.hidden) return;
        if (!record && !managersFor) loadManagers('manual', '');
        else if (managersSettled && !domainsFor) loadDomains(ktCode());  // a failed list load is asked again
      });
    }
    function close() { kt.hidden = true; }

    ktUrls.addEventListener('input', function () {
      if (ktUrls.value !== autoUrls && record) {
        record = null;  // typed by hand now; the manager list stays as it is
        if (!managersFor && failedFor === null) loadManagers('manual', '');
      }
      setHint(); syncGo(); paintAsset();
    });
    ktBrand.addEventListener('input', function () {
      brandTouched = true;
      if (ktBrandNote) ktBrandNote.textContent = '';
    });
    [ktBrand, ktDomain].forEach(function (i) { i.addEventListener('input', syncGo); });
    ktDomain.addEventListener('input', paintDomainNote);
    ktManager.addEventListener('change', function () {
      if (sending) { ktManager.value = sentManager; return; }
      fallbackNote = '';
      managerChanged();
      syncGo();
    });
    ktUse.addEventListener('click', function () { if (offered) { useRecord(offered); ktSay(''); syncGo(); } });
    ktClose.addEventListener('click', close);
    openBtn.addEventListener('click', function () { if (kt.hidden) open(); else close(); });
    // The Generate panel announces a ready request; it never hides or disables this block.
    root.addEventListener('acl:lqa-ready', function (e) {
      try { offer(e.detail && e.detail.record); } catch (err) { console.warn('ACL-3177: the ready request was not offered', err); }
    });

    function check() {
      var urls = lines(ktUrls.value);
      if (!urls.length || urls.length > MAX_URLS) return 'Enter between 1 and ' + MAX_URLS + ' landing URLs, one per line.';
      var bad = urls.filter(badUrl)[0];
      if (bad) return 'Not an http(s) landing URL: ' + bad.slice(0, 120);
      if (managersOk && !ktManager.value) return 'Choose a Campaign Manager.';
      if (!ktBrand.value.trim() || !ktDomain.value.trim()) return 'Enter the asset and choose a tracking domain.';
      return '';
    }
    function send(force) {
      if (sending) return;
      createError = '';
      var problem = check();
      if (problem) { ktSay(problem, true); return; }
      var match = resolveDomain(ktDomain.value);
      if (!match) {
        paintDomainNote();
        if (domainsFor && ktDomains.length) ktSay('No active Keitaro domain named ' + domainKey(ktDomain.value) + '.', true);
        else if (domainsReady) ktSay('No active tracking domains.', true);
        else if (domainsFor) ktSay('The tracking domains are still loading.', true);
        else if (!ktCode()) ktSay('Could not load the Keitaro managers. Reopen the panel to retry.', true);
        else { ktSay('The tracking domains could not be loaded. Trying again…', true); loadDomains(ktCode()); }
        return;
      }
      var body = {account: account, country: country, landing_urls: lines(ktUrls.value), brand: ktBrand.value,
                  domain_id: String(match.id), requester_id: ktCode(), source: record ? 'generated' : 'manual'};
      if (record) body.request_id = record.request_id;
      if (force) body.force = true;
      var made = current(), target = trackingField();
      sentManager = ktManager.value;
      sending = true; lock(true); ktSay('Creating…');
      if (revision) body.workspace_revision = revision;
      fetch('/api/keitaro/tracking-link', {method: 'POST', headers: {'Content-Type': 'application/json'},
                                           body: JSON.stringify(body)})
        .then(readJson)
        .then(function (x) {
          sending = false; lock(false);
          if (x[0] && text(x[1].tracking_url)) {
            var url = showLink(x[1]);
            shown.inputs = made;
            var said = x[1].existing ? (text(x[1].note) || 'This link was created earlier.') : 'Tracking link created.';
            ktSay(said + offerToField(url, target), !!text(x[1].note));
            syncGo();
            return;
          }
          createFailed(text(x[1].error) || 'No confirmation received. Check Keitaro before trying again.');
          syncGo();
          if (x[1].can_force) ktNew.hidden = false;  // "may already exist": the buyer decides
        })
        .catch(function (e) {
          console.warn('ACL-3177: the Keitaro link request failed', e);
          sending = false; lock(false); syncGo();
          createFailed('Connection lost. Check Keitaro before trying again.');
        });
    }
    ktGo.addEventListener('click', function () { send(false); });
    ktNew.addEventListener('click', function () {
      if (sending || !window.confirm('Create another Keitaro campaign for these landings? The earlier link stays in Keitaro.')) return;
      send(true);
    });
  }

  function initAll() { document.querySelectorAll('.cb-landings').forEach(init); }
  initAll();
  // R5: Landings blocks of a country builder built after load (ACL-2672).
  document.addEventListener('acl:builder-hydrated', initAll);
}());
