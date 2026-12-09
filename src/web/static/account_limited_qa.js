/* Generate в блоке Landings аккаунта: копии лендингов на корневом домене аккаунта (Limited_QA).
   Источники — лендинги, выбранные на аккаунте, плюс свободный текст; страна и аккаунт берутся из билдера,
   домен подставляется из карты/таблицы аккаунтов и правится руками. Токен остаётся на сервере. */
(function () {
  'use strict';
  var TERMINAL = ['succeeded', 'mixed', 'failed'];
  // ACL-3073: these hold the account; an unknown request has its own Retry and does not.
  var ACTIVE = ['accepted', 'running', 'paused'];
  var BUSY_TEXT = 'A request for this account is in progress.';
  var LABEL = {accepted: 'Starting', running: 'In progress', paused: 'Needs operator action',
               succeeded: 'Done', mixed: 'Partly done', failed: 'Failed', unknown: 'Needs attention (see LP duplication)'};
  // ACL-3081: steps and timer come from lqa_progress.js (loaded before this file); without it, or
  // when it throws, the panel works as before and polls every 15 s.
  var POLL_MS = 15000;
  var IDLE_POLL_MS = 60000;  // an unknown request: no progress to show, read rarely (review N1)
  var listSeq = 0;  // ACL-3111: unique datalist ids across account blocks
  function progress() { return window.aclLqaProgress || null; }
  function pollDelay(rec) {
    if (rec && ACTIVE.indexOf(rec.status) < 0) return IDLE_POLL_MS;
    var P = progress();
    if (!P) return POLL_MS;
    try {
      var ms = P.nextPollDelay(Date.now());
      if (typeof ms === 'number' && ms >= 0 && ms <= IDLE_POLL_MS) return ms;
      console.warn('ACL-3081: lqa_progress.nextPollDelay returned', ms);
    } catch (e) { console.warn('ACL-3081: lqa_progress.nextPollDelay failed', e); }
    return POLL_MS;
  }

  function el(tag, cls, text) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function accountKey(label) {
    return String(label || '').trim().replace(/\s+/g, ' ').replace(/^facebook[\s:_-]*/i, '').trim().toLowerCase();
  }
  function readJson(r) { return r.json().then(function (d) { return [r.ok, d]; }); }
  function text(v) { return typeof v === 'string' && v.trim() ? v.trim() : ''; }
  // ACL-3100: the server keeps only Jira links to the task itself; here only https *.atlassian.net.
  function jiraHref(url) {
    try {
      var u = new URL(text(url));
      return u.protocol === 'https:' && /\.atlassian\.net$/i.test(u.hostname) ? u.href : '';
    } catch (e) { return ''; }
  }
  // "Jira: MAR-1 · In Progress" — the key is a link when the server kept one.
  function jiraLine(rec) {
    var key = text(rec.jira_issue_key);
    if (!key) return null;
    var line = el('div', 'cb-lqa-jira', 'Jira: ');
    line.setAttribute('data-lqa-jira', '');
    var href = jiraHref(rec.jira_issue_url);
    var name = el(href ? 'a' : 'span', null, key);
    if (href) { name.href = href; name.target = '_blank'; name.rel = 'noopener noreferrer'; }
    line.appendChild(name);
    if (text(rec.jira_status)) line.appendChild(document.createTextNode(' · ' + text(rec.jira_status)));
    return line;
  }
  // Source number from n8n's index; its place in the list when the index is not a whole number.
  function sourceNo(item, rec) {
    var n = item.index;
    return typeof n === 'number' && Number.isInteger(n) && n >= 0 ? n + 1 : rec.result_items.indexOf(item) + 1;
  }
  function noReason(rec) {
    var key = text(rec.jira_issue_key);
    var id = String(rec.request_id || '').slice(0, 8);
    return 'The automation did not give a reason. ' + (key
      ? 'Check Jira task ' + key + (text(rec.jira_status) ? ' (' + text(rec.jira_status) + ')' : '') +
        ' or ask the landing team with request ' + id + '.'
      : 'Ask the landing team with request ' + id + '.');
  }

  function init(root) {
    var panel = root.querySelector('[data-lqa]');
    var openBtn = root.querySelector('[data-lqa-open]');
    if (!panel || !openBtn || root.getAttribute('data-lqa-enabled') !== '1' || root._lqaReady) return;
    root._lqaReady = true;
    openBtn.disabled = false;
    openBtn.title = "Create landing pages on this account's domain from the source landings";
    var account = root.getAttribute('data-landings-account') || '';
    var country = root.getAttribute('data-landings-country') || '';
    var urls = panel.querySelector('[data-lqa-urls]');
    var domain = panel.querySelector('[data-lqa-domain]');
    var domainNote = panel.querySelector('[data-lqa-domain-note]');
    var manager = panel.querySelector('[data-lqa-manager]');
    var go = panel.querySelector('[data-lqa-go]');
    var msg = panel.querySelector('[data-lqa-msg]');
    var out = panel.querySelector('[data-lqa-result]');
    var timer = null;
    var tick = null;
    var stepsBox = null;
    // ACL-3081 R3: every refresh and every send answer gets a number; an older answer never repaints.
    var seq = 0;

    var managersLoaded = null;
    function loadManagers() {
      if (managersLoaded) return managersLoaded;
      // The same CM list the LP duplication page shows; the logged-in buyer is preselected.
      managersLoaded = fetch('/api/buyers').then(readJson).then(function (x) {
        var names = x[1].buyers || [];
        if (!x[0] || !names.length) throw new Error(x[1].error || 'No Campaign Managers found in the stats.');
        names.forEach(function (n) { var o = el('option', null, n); o.value = n; manager.appendChild(o); });
        // ACL-3111 [Q3-A]: Logged as first, then the machine's .env owner
        manager.value = [x[1].selected, x[1]['default']].filter(function (n) { return n && names.indexOf(n) >= 0; })[0] || '';
      }).catch(function (e) { managersLoaded = null; say(e.message || 'Campaign Managers are unavailable.', true); });
      return managersLoaded;
    }

    function say(text, bad) { msg.textContent = text || ''; msg.classList.toggle('cb-lqa-bad', !!bad); }

    // Keitaro: появляется, когда лендинги готовы. Ссылки сервер берёт из своей записи, отсюда уходят бренд и домен.
    // ACL-3111: and the Keitaro manager [Q6-A], and a typed or picked tracking domain [Q8-A].
    var kt = panel.querySelector('[data-keitaro]');
    var ktBrand = panel.querySelector('[data-keitaro-brand]');
    var ktManager = panel.querySelector('[data-keitaro-manager]');
    var ktDomain = panel.querySelector('[data-keitaro-domain]');
    var ktList = panel.querySelector('[data-keitaro-domains]');
    var ktDomainNote = panel.querySelector('[data-keitaro-domain-note]');
    var ktGo = panel.querySelector('[data-keitaro-go]');
    var ktMsg = panel.querySelector('[data-keitaro-msg]');
    var ktOut = panel.querySelector('[data-keitaro-result]');
    var ktRecord = null;
    var domainsFor = null;
    // ACL-3147: the Asset hint; both elements are optional (an older page still pre-fills, R9)
    var ktBrandNote = panel.querySelector('[data-keitaro-brand-note]');
    var ktAssets = panel.querySelector('[data-keitaro-assets]');
    var brandTouched = false;  // the user typed, picked or cleared: nothing writes the field again (R3)
    var hintFor = null;        // request id whose hint is asked or applied (D4)
    var hintShown = null;      // request id whose hint the untouched field holds (D5, R7)
    // ACL-3111: each block gets its own datalist id, so two accounts never share a suggestion list.
    // A page without the new Keitaro markup (version skew) keeps Generate; only the Keitaro step is off.
    var ktOn = !!(kt && ktBrand && ktManager && ktDomain && ktList && ktDomainNote && ktGo && ktMsg && ktOut);
    if (!ktOn) console.warn('ACL-3111: the Keitaro block is incomplete; the tracking link step is off');
    else { ktList.id = 'kt-domains-' + (++listSeq); ktDomain.setAttribute('list', ktList.id); }
    if (ktOn && ktAssets) { ktAssets.id = 'kt-assets-' + (++listSeq); ktBrand.setAttribute('list', ktAssets.id); }
    var managersFor = null;   // request id whose managers are loaded or loading (B5, R7)
    var failedFor = null;     // request id whose managers list failed: a retry keeps the fallback list
    var managersOk = false;   // the managers list loaded for that record
    var managersSettled = false;  // the managers answer (or its failure) arrived for that record
    var ktProblem = '';       // the managers failure, kept in front of later list messages
    var ktFallback = '';      // the record's requester, used only when the managers list failed (B4)
    var ktDomains = [];       // [{id, name, group, own}] of the manager in domainsFor
    var domainsReady = false; // the list for domainsFor has arrived (it may be empty)

    function ktSay(text, bad) { ktMsg.textContent = text || ''; ktMsg.classList.toggle('cb-lqa-bad', !!bad); }
    function ktSayList(text, bad) {
      ktSay([ktProblem, text].filter(Boolean).join(' '), bad || !!ktProblem);
    }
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
      fetch('/api/keitaro/domains?all=1&requester_id=' + encodeURIComponent(code)).then(readJson).then(function (x) {
        if (domainsFor !== code) return;
        if (!x[0] || !x[1] || !Array.isArray(x[1].domains)) {
          domainsFor = null; ktSayList((x[1] && x[1].error) || 'Could not load the tracking domains.', true); return;
        }
        var rows = x[1].domains.filter(function (d) { return d && d.id != null && domainKey(d.name); })
          .map(function (d) {
            return {id: d.id, name: domainKey(d.name), group: text(d.group), own: d.own !== false};
          });
        // the server sends the manager's team first; keep that even from an older server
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
        if (domainsFor !== code) return;
        console.warn('ACL-3111: Keitaro tracking domains failed', e);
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

    // The managers list is asked once per shown record; later paints never touch the choice (B5).
    function loadKeitaroManagers(rec) {
      var rid = rec.request_id;
      if (managersFor === rid) return;
      var retry = failedFor === rid;
      managersFor = rid; failedFor = null; managersOk = false; managersSettled = retry;
      ktFallback = text(rec.requester_id);
      if (!retry) {
        ktProblem = '';
        while (ktManager.options.length > 1) ktManager.remove(1);
        ktManager.value = '';
        clearDomains();
      }
      fetch('/api/keitaro/managers?requester_id=' + encodeURIComponent(ktFallback)).then(readJson).then(function (x) {
        if (managersFor !== rid) return;  // R7: an answer for a record no longer shown
        var list = x[0] && x[1] && Array.isArray(x[1].managers) ? x[1].managers : null;
        if (!list) {
          var why = new Error('no managers');
          why.detail = x[1] && typeof x[1].error === 'string' ? text(x[1].error).slice(0, 200) : '';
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
        managerChanged();
      }).catch(function (e) {
        if (managersFor !== rid) return;
        console.warn('ACL-3111: Keitaro managers failed', e);
        managersOk = false; managersSettled = true;
        ktProblem = 'Could not load the Keitaro managers.' + (e && e.detail ? ' (' + e.detail + ')' : '');
        managerChanged();
        managersFor = null;  // the next paint (a poll or reopening the panel) asks again
        failedFor = rid;
      });
    }

    function ktBusy(on) { ktBrand.disabled = ktManager.disabled = ktDomain.disabled = ktGo.disabled = on; }

    // ACL-3147: where the pre-filled Asset came from; empty once the user edits the field.
    function paintBrandNote(source, differ) {
      if (!ktBrandNote) return;
      var note = '';
      if (source === 'landing') note = 'From the landing.';
      else if (source === 'last_used') note = 'Last used for this account.';
      else if (source === 'landings_differ') {
        note = 'The landings have different assets' + (differ.length ? ' (' + differ.join(', ') + ')' : '') + '. Choose one.';
      }
      ktBrandNote.textContent = note;
      ktBrandNote.classList.toggle('cb-lqa-bad', source === 'landings_differ');
    }
    function paintAssets(list) {
      if (!ktAssets) return;
      ktAssets.replaceChildren();
      list.forEach(function (name) { var o = el('option'); o.value = name; ktAssets.appendChild(o); });
    }
    function textList(v) { return Array.isArray(v) ? v.map(text).filter(Boolean) : []; }
    // Asked once per shown ready record (and again when the panel reopens); a poll repaint never asks.
    // An answer for a record no longer shown, or after the user touched the field, is dropped (R6).
    function loadAssetHint(rec) {
      var rid = rec.request_id;
      if (hintFor === rid) return;
      hintFor = rid;
      if (!brandTouched && hintShown !== rid) {
        // D5: an untouched field never carries an older request's asset into this one
        hintShown = rid; ktBrand.value = ''; paintBrandNote(''); paintAssets([]);
      }
      fetch('/api/limited-qa/requests/' + encodeURIComponent(rid) + '/asset-hint').then(readJson).then(function (x) {
        if (hintFor !== rid || brandTouched || ktBrand.disabled) return;  // review F6: not while a link is made
        if (!x[0] || !x[1] || typeof x[1] !== 'object') {
          throw new Error('no hint (' + ((x[1] && typeof x[1].error === 'string') ? x[1].error : 'bad answer') + ')');
        }
        var asset = text(x[1].asset), source = text(x[1].source);
        var candidates = textList(x[1].candidates), differ = textList(x[1].differ);
        paintAssets(candidates);
        if (asset) ktBrand.value = asset;
        paintBrandNote(asset || source === 'landings_differ' ? source : '', differ.length ? differ : candidates);
      }).catch(function (e) {
        // R4: no hint is not an error for the user; the field stays as it is, enabled
        console.warn('ACL-3147: the asset hint failed', e);
      });
    }

    function paintKeitaro(rec) {
      if (!ktOn) return;
      var ready = !!rec && (rec.status === 'succeeded' || rec.status === 'mixed') && (rec.result_urls || []).length > 0;
      if (!ktRecord || !rec || ktRecord.request_id !== rec.request_id) ktSay('');
      ktRecord = ready ? rec : null;
      kt.hidden = !ready;
      ktOut.replaceChildren();
      if (!ready) return;
      var done = rec.keitaro;
      ktBusy(!!done);
      if (done) {
        var a = el('a', null, done.tracking_url);
        a.href = /^https:\/\//i.test(done.tracking_url) ? done.tracking_url : '#'; a.target = '_blank'; a.rel = 'noopener noreferrer';
        ktOut.appendChild(a);
        ktOut.appendChild(el('div', null, done.name));
        if (text(done.manager)) ktOut.appendChild(el('div', null, 'Manager: ' + text(done.manager)));
        return;
      }
      loadAssetHint(rec);
      loadKeitaroManagers(rec);
      if (managersSettled && !domainsFor) loadDomains(ktCode());  // a failed list load is asked again
    }

    if (ktOn) {
      ktManager.addEventListener('change', managerChanged);
      ktDomain.addEventListener('input', paintDomainNote);
      ktBrand.addEventListener('input', function () { brandTouched = true; paintBrandNote(''); });
    }

    if (ktOn) ktGo.addEventListener('click', function () {
      if (!ktRecord) return;
      if (managersOk && !ktManager.value) { ktSay('Choose a Campaign Manager.', true); return; }
      if (!ktBrand.value.trim() || !ktDomain.value.trim()) { ktSay('Enter the asset and choose a tracking domain.', true); return; }
      var match = resolveDomain(ktDomain.value);
      if (!match) {
        paintDomainNote();
        if (domainsFor && ktDomains.length) ktSay('No active Keitaro domain named ' + domainKey(ktDomain.value) + '.', true);
        else if (domainsReady) ktSay('No active tracking domains.', true);
        else if (domainsFor) ktSay('The tracking domains are still loading.', true);
        // Review N5: without any manager there is nothing to ask again until the panel reopens.
        else if (!ktCode()) ktSay('Could not load the Keitaro managers. Reopen the panel to retry.', true);
        else { ktSay('The tracking domains could not be loaded. Trying again…', true); loadDomains(ktCode()); }
        return;
      }
      var body = {brand: ktBrand.value, domain_id: String(match.id)};
      if (ktManager.value) body.requester_id = ktManager.value;  // otherwise the server uses the record's (B4)
      ktBusy(true); ktSay('Creating…');
      fetch('/api/limited-qa/requests/' + encodeURIComponent(ktRecord.request_id) + '/tracking-link', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(body)})
        .then(readJson)
        .then(function (x) {
          if (x[0]) { ktSay('Tracking link created.'); paintKeitaro(x[1]); }
          else { ktSay(x[1].error || 'Could not create the tracking link.', true); ktBusy(false); }
        })
        .catch(function (e) {
          console.warn('ACL-3111: tracking link request failed', e);
          ktSay('Could not create the tracking link.', true); ktBusy(false);
        });
    });

    function isReady(rec) {
      return !!rec && (rec.status === 'succeeded' || rec.status === 'mixed') && (rec.result_urls || []).length > 0;
    }

    // The steps of the shown request (only that one), above its status line.
    function paintSteps(box, rec) {
      var P = progress();
      try {
        return !!P && P.render(box, rec, Date.now());
      } catch (e) {
        console.warn('ACL-3081: lqa_progress.render failed', e);
        box.replaceChildren(); box.hidden = true;
        return false;
      }
    }
    function showRequest(rec, withSteps) {
      var stepped = false;
      if (withSteps && isActive(rec) && progress()) {
        var box = el('div', 'cb-lqa-steps');
        box.setAttribute('data-lqa-steps', '');
        out.appendChild(box);
        if (paintSteps(box, rec)) { stepsBox = box; stepped = true; }
      }
      out.appendChild(el('div', null, (LABEL[rec.status] || rec.status) + ' · ' + rec.target_domain + ' · ' + rec.country));
      // ACL-3100: the steps already show the Jira task; without them this line does.
      var jira = stepped ? null : jiraLine(rec);
      if (jira) out.appendChild(jira);
      (rec.result_urls || []).forEach(function (u) {
        var a = el('a', null, u);
        a.href = /^https?:\/\//i.test(u) ? u : '#'; a.target = '_blank'; a.rel = 'noopener noreferrer';
        out.appendChild(a);
      });
      var bad = (Array.isArray(rec.result_items) ? rec.result_items : []).filter(function (i) { return i && i.state === 'failed'; });
      var plain = bad.filter(function (i) { return !text(i.error); });
      if (plain.length) out.appendChild(el('div', 'cb-lqa-bad', 'Not created for source ' + plain.map(function (i) { return '#' + sourceNo(i, rec); }).join(', ')));
      bad.forEach(function (i) {
        if (text(i.error)) out.appendChild(el('div', 'cb-lqa-bad', 'Not created for source #' + sourceNo(i, rec) + ': ' + text(i.error)));
      });
      if (rec.status === 'unknown') {
        out.appendChild(el('div', 'cb-lqa-bad', 'Not confirmed by the automation. Press "Create landing pages" again to resend it.'));
      }
      // A failure with no reason at all says where to look; per-source reasons already explain it.
      var said = text(rec.error) || (bad.some(function (i) { return text(i.error); }) ? '' : noReason(rec));
      if (rec.status === 'failed' && said) {
        out.appendChild(el('div', 'cb-lqa-bad', said));
      } else if (rec.status === 'mixed' && text(rec.error)) {
        out.appendChild(el('div', 'cb-lqa-bad', text(rec.error)));
      }
    }

    // ACL-3073: the account's newest request gives the status line; its newest finished copy
    // keeps the Keitaro step even when a later request failed.
    var current = null;
    var sending = false;
    // ACL-3073: after "Already sent" the panel stays on the returned original, even when the
    // account has a newer request; cleared by a new request or when the panel closes.
    var focusId = null;
    // The account's newest request when the panel is focused on an older original (review N4).
    var newest = null;
    function isActive(rec) { return !!rec && ACTIVE.indexOf(rec.status) >= 0; }
    function paint(rec, done, latest) {
      current = rec;
      newest = latest && rec && latest.request_id !== rec.request_id ? latest : null;
      done = isReady(rec) ? rec : (done || null);
      // ACL-3111: the Keitaro step never stops the request lines and the Generate button
      try { paintKeitaro(done); } catch (e) { console.warn('ACL-3111: painting the Keitaro step failed', e); }
      out.replaceChildren();
      stepsBox = null;
      if (rec) showRequest(rec, true);
      if (isActive(newest)) {
        out.appendChild(el('div', null, 'Newer request for this account:'));
        showRequest(newest);
      }
      if (done && (!rec || done.request_id !== rec.request_id)) {
        out.appendChild(el('div', null, 'Earlier request for this account:'));
        showRequest(done);
      }
      setBusy();
      syncTick();
    }
    // One 1 s tick redraws only the steps while the shown request runs and the panel is open.
    function stopTick() { clearInterval(tick); tick = null; }
    function syncTick() {
      if (!(stepsBox && !panel.hidden && root.isConnected && isActive(current))) { stopTick(); return; }
      if (tick) return;
      tick = setInterval(function () {
        if (!stepsBox || panel.hidden || !root.isConnected || !isActive(current)) { stopTick(); return; }
        if (!paintSteps(stepsBox, current)) { stepsBox = null; stopTick(); }
      }, 1000);
    }
    function setBusy() {
      var busy = isActive(current) || isActive(newest);
      go.disabled = busy || sending;
      go.title = busy ? BUSY_TEXT : '';
      if (busy && !msg.textContent) say(BUSY_TEXT);
      if (!busy && msg.textContent === BUSY_TEXT) say('');
    }

    // Последний запрос этого аккаунта: опрос идёт, пока он не завершён и панель открыта.
    function schedule(rec) {
      clearTimeout(timer);
      // ACL-3081 R4: a block the lazy builder replaced (detached) stops polling.
      if (rec && TERMINAL.indexOf(rec.status) < 0 && !panel.hidden && root.isConnected) {
        timer = setTimeout(refresh, pollDelay(rec));
      }
    }
    // After a failed read: keep the rhythm of whichever shown request still runs (an unknown
    // original next to a running newer request polls at the running pace).
    function scheduleShown() { schedule(isActive(newest) ? newest : current); }
    // ACL-3081 review F1: a failed list read says so in the steps instead of ticking on as if
    // the automation answered; the next good read paints the fresh row without the mark.
    function markUnread(text) {
      if (!isActive(current)) return;
      current = Object.assign({}, current, {status_error: text});
      if (stepsBox && !paintSteps(stepsBox, current)) stepsBox = null;
      syncTick();
    }
    function refresh() {
      clearTimeout(timer);
      if (!root.isConnected) { stopTick(); return Promise.resolve(); }
      var mySeq = ++seq;
      return fetch('/api/limited-qa/requests').then(readJson).then(function (x) {
        if (mySeq !== seq) return;
        // A failed read keeps polling the shown request instead of leaving the button disabled (N3).
        if (!x[0]) {
          say(x[1].error || 'LP duplication is unavailable.', true);
          markUnread(x[1].error || 'The request list could not be read.');
          scheduleShown(); return;
        }
        // Сервер отдаёт новые сверху.
        var mine = (x[1].requests || []).filter(function (r) { return accountKey(r.facebook_account) === accountKey(account); });
        var focused = focusId ? mine.filter(function (r) { return r.request_id === focusId; })[0] : null;
        var rec = focused || mine[0] || null;
        var done = (isReady(focused) ? focused : mine.filter(isReady)[0]) || null;
        // Опрашиваются показанный незавершённый запрос и более новый, который ещё идёт (N4):
        // иначе кнопка ждала бы новый запрос, чей статус никто не обновляет.
        var latest = mine[0] || null;
        var pollRec = rec && TERMINAL.indexOf(rec.status) < 0;
        var pollNewest = isActive(latest) && (!rec || latest.request_id !== rec.request_id);
        if (!pollRec && !pollNewest) { paint(rec, done, latest); return; }
        function status(r) {
          // Незавершённый запрос: статус у автоматизации спрашивает только чтение по id.
          // A failed read keeps the last known row, marked so the steps say the status is unavailable.
          return fetch('/api/limited-qa/requests/' + encodeURIComponent(r.request_id)).then(readJson)
            .then(function (y) {
              return y[0] ? y[1] : Object.assign({}, r, {status_error: (y[1] && y[1].error) || 'The automation status could not be read.'});
            }, function (e) {
              console.warn('ACL-3081: Limited_QA status read failed', e);
              return Object.assign({}, r, {status_error: 'The automation status could not be read.'});
            });
        }
        return Promise.all([pollRec ? status(rec) : rec, pollNewest ? status(latest) : latest])
          .then(function (fresh) {
            if (mySeq !== seq) return;
            paint(fresh[0], done, fresh[1]);
            schedule(pollRec ? fresh[0] : fresh[1]);
            if (pollRec && isActive(fresh[1])) schedule(fresh[1]);
          });
      }).catch(function (e) {
        if (mySeq !== seq) return;
        console.warn('ACL-3081: Limited_QA refresh failed', e);
        markUnread('The request list could not be read.');
        scheduleShown();
      });
    }

    // ACL-3112: the Target root domain is the account's own domain, never the source landing's one.
    var CCTLD_2ND = ['ac', 'asn', 'co', 'com', 'edu', 'firm', 'gen', 'go', 'gob', 'gov', 'id', 'ind', 'mil', 'ne', 'net', 'nom', 'or', 'org'];
    function hostOf(value) {
      var s = String(value || '').trim().toLowerCase();
      var scheme = /^([a-z][a-z0-9+.-]*):\/\//.exec(s);
      if (scheme && scheme[1] !== 'http' && scheme[1] !== 'https') return '';
      s = s.replace(/^[a-z][a-z0-9+.-]*:\/\//, '').split(/[\/?#]/)[0].replace(/^[^@]*@/, '').replace(/:\d*$/, '').replace(/\.+$/, '');
      return /^[a-z0-9-]+(\.[a-z0-9-]+)+$/.test(s) ? s : '';
    }
    function rootOf(value) {
      var labels = hostOf(value).split('.');
      var n = (labels.length > 2 && labels[labels.length - 1].length === 2 && CCTLD_2ND.indexOf(labels[labels.length - 2]) >= 0) ? 3 : 2;
      return labels.length >= n ? labels.slice(-n).join('.') : '';
    }
    function isSourceRoot() {
      var typed = rootOf(domain.value);
      if (!typed) return false;
      return urls.value.split('\n').some(function (u) { return rootOf(u) === typed; });
    }
    // One note, by priority: the source-domain warning, then "last used", then the empty-field hint (B11).
    // Advisory only: it never touches "Create landing pages".
    function paintTargetNote() {
      if (!domainNote) return;
      var text = '', bad = false;
      try {
        var typed = domain.value.trim().toLowerCase();
        if (isSourceRoot()) {
          text = "This is the source landing's domain. Copies go to the account's own domain — check it."; bad = true;
        } else if (typed && root.getAttribute('data-landings-domain-source') === 'history' &&
                   typed === (root.getAttribute('data-landings-domain') || '').trim().toLowerCase()) {
          text = 'Last used for this account.';
        } else if (!typed) {
          text = "Enter this account's own root domain — the copies are created there. It is not the source landing's domain.";
        }
        domainNote.textContent = text;
        domainNote.classList.toggle('cb-lqa-bad', bad);
      } catch (e) {
        console.warn('ACL-3112: the Target root domain note failed', e);
      }
    }
    domain.addEventListener('input', paintTargetNote);
    urls.addEventListener('input', paintTargetNote);

    function open() {
      panel.hidden = false;
      hintFor = null;  // ACL-3147 D4: a reopened panel asks for the Asset hint again
      loadManagers();
      domain.value = domain.value || root.getAttribute('data-landings-domain') || '';
      paintTargetNote();
      // Источники — лендинги, уже выбранные на аккаунте; руками можно дописать любые.
      var body = new FormData(); body.append('account_label', account); body.append('op', 'get');
      fetch('/api/account-landings', {method: 'POST', body: body}).then(function (r) { return r.json(); }).then(function (d) {
        if (urls.value.trim()) return;
        urls.value = ((d && d.landings) || []).map(function (l) { return l.url; }).filter(Boolean).join('\n');
        paintTargetNote();
      }).catch(function () {});
      refresh();
    }

    // Closing stops the poll and the tick; answers still on their way are ignored.
    function close() { clearTimeout(timer); stopTick(); seq++; focusId = null; panel.hidden = true; }

    go.addEventListener('click', function () {
      var list = urls.value.split('\n').map(function (s) { return s.trim(); }).filter(Boolean);
      if (sending || isActive(current) || isActive(newest)) { say(BUSY_TEXT); return; }
      sending = true; go.disabled = true; say('Sending…');
      var typedDomain = domain.value;  // review N3: what was sent is what gets saved, not text typed meanwhile
      fetch('/api/limited-qa/requests', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({
        source_urls: list, target_domain: typedDomain, country: country, facebook_account: account, requester_id: manager.value})})
        .then(readJson)
        .then(function (x) {
          if (x[0]) {
            var sentDomain = typedDomain.trim().toLowerCase();
            // ACL-3112 B9: a domain remembered from history is saved on the account with its first accepted send.
            // The row only takes the domain once the save answered ok, so a failed save is tried again next time.
            if (sentDomain !== (root.getAttribute('data-landings-domain') || '').toLowerCase() ||
                root.getAttribute('data-landings-domain-source') === 'history') {
              var save = new FormData(); save.append('account_label', account); save.append('domain', typedDomain);
              fetch('/api/account-domain', {method: 'POST', body: save}).then(function (r) { return r.json(); }).then(function (d) {
                if (!(d && d.ok)) throw new Error((d && (d.error || d.message)) || 'not saved');
                root.setAttribute('data-landings-domain', String(d.domain || sentDomain).toLowerCase());  // review N1: the canonical root
                root.setAttribute('data-landings-domain-source', 'saved');
                paintTargetNote();
              }).catch(function (e) { console.warn('ACL-3112: the account domain was not saved', e); });
            }
            if (x[1].duplicate_of_existing) {
              // ACL-3073: the same request was sent before — continue with it, nothing new was sent.
              var ref = x[1].jira_issue_key || String(x[1].request_id || '').slice(0, 8);
              if (x[1].resend_error) say('Already sent as request ' + ref + ', but it could not be resent: ' + x[1].resend_error, true);
              else say('Already sent — continuing with request ' + ref + '.');
              focusId = x[1].request_id || null;
            } else { focusId = null; say('Request sent.'); }
            seq++;  // an older refresh still on its way must not repaint over this answer
            sending = false;
            try {
              paint(x[1]); schedule(x[1]);
              if (!isReady(x[1])) refresh();
            } catch (e) {
              // The request was sent: a drawing error must not turn that into "Could not send".
              console.warn('ACL-3081: painting the sent request failed', e);
              schedule(x[1]);
            }
          }
          else if (x[1].busy) { say(BUSY_TEXT); refresh(); }  // the same text setBusy clears (N2)
          else say(x[1].error || 'Could not send the request.', true);
        })
        .catch(function (e) { console.warn('Limited_QA send failed', e); say('Could not send the request.', true); })
        .then(function () { sending = false; setBusy(); });
    });
    openBtn.addEventListener('click', function () { if (panel.hidden) open(); else close(); });
    panel.querySelector('[data-lqa-close]').addEventListener('click', close);
  }

  document.querySelectorAll('.cb-landings').forEach(init);
  // ACL-3073: Landings blocks of a country builder built after load (ACL-2672), as account_landings.js does.
  document.addEventListener('acl:builder-hydrated', function () {
    document.querySelectorAll('.cb-landings').forEach(init);
  });
}());
