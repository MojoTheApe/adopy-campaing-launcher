/* Generate в блоке Landings аккаунта: копии лендингов на корневом домене аккаунта (Limited_QA).
   Источники — лендинги, выбранные на аккаунте, плюс свободный текст; страна и аккаунт берутся из билдера,
   домен подставляется из карты/таблицы аккаунтов и правится руками. Токен остаётся на сервере. */
(function () {
  'use strict';
  var TERMINAL = ['succeeded', 'mixed', 'failed'];
  // ACL-3073: these hold the account; an unknown request has its own Retry and does not.
  var ACTIVE = ['accepted', 'running', 'paused'];
  var BUSY_TEXT = 'A request for this account and country is in progress.';  // ACL-3225 (D5)
  var LABEL = {accepted: 'Starting', running: 'In progress', paused: 'Needs operator action',
               succeeded: 'Done', mixed: 'Partly done', failed: 'Failed', unknown: 'Needs attention (see LP duplication)'};
  // ACL-3081: steps and timer come from lqa_progress.js (loaded before this file); without it, or
  // when it throws, the panel works as before and polls every 15 s.
  var POLL_MS = 15000;
  var IDLE_POLL_MS = 60000;  // an unknown request: no progress to show, read rarely (review N1)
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

  // ACL-3102: whether a finished request's landing really opens comes from lqa_landing.js; without it,
  // or when it throws, the panel shows the request as before and does not poll a finished one.
  var LANDING_POLL_MS = 30000;
  function landing() { return window.aclLqaLanding || null; }
  function landingCall(name, rec) {
    var L = landing();
    if (!L || !rec) return null;
    try { return L[name](rec, Date.now()); } catch (e) { console.warn('ACL-3102: lqa_landing.' + name + ' failed', e); return null; }
  }
  function needsLandingPoll(rec) { return landingCall('needsPoll', rec) === true; }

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
    // ACL-3225: requests are per account + country; the server gives each row its country_key.
    var countryKey = root.getAttribute('data-landings-country-key') || '';
    function mineOf(rows) {
      return rows.filter(function (r) {
        return accountKey(r.facebook_account) === accountKey(account) &&
          (!countryKey || String(r.country_key || '') === countryKey);
      });
    }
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
      var said = landingCall('text', rec);
      if (said && typeof said.text === 'string') {
        var line = el('div', said.bad ? 'cb-lqa-bad' : null, said.text);
        line.setAttribute('data-lqa-landing', rec.request_id);
        out.appendChild(line);
        if (said.checkAgain) {
          var again = el('button', 'cb-field-save-btn cb-landing-secondary', 'Check again');
          again.type = 'button';
          again.setAttribute('data-lqa-check-again', rec.request_id);
          again.addEventListener('click', function () { checkAgain(rec.request_id, again); });
          holdUntilAllowed(again, landingCall('waitMs', rec));
          out.appendChild(again);
          // review S1: the answer to "Check again" stays on this landing line, never in the Generate message
          var note = checkNotes[rec.request_id];
          if (note) {
            var noteLine = el('div', note.bad ? 'cb-lqa-bad' : null, note.text);
            noteLine.setAttribute('data-lqa-check-note', rec.request_id);
            out.appendChild(noteLine);
          }
        }
      }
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
        // ACL-3177: the full id (to find it in n8n) and the way forward that does not need n8n
        out.appendChild(el('div', 'cb-lqa-bad', 'Not confirmed by the automation (request ' + rec.request_id +
          '). Press "Create landing pages" again to resend it with the same ID. Check it in n8n, or create the' +
          ' Keitaro link by hand with "Keitaro link".'));
      }
      // A failure with no reason at all says where to look; per-source reasons already explain it.
      var reason = text(rec.error) || (bad.some(function (i) { return text(i.error); }) ? '' : noReason(rec));
      if (rec.status === 'failed' && reason) {
        out.appendChild(el('div', 'cb-lqa-bad', reason));
      } else if (rec.status === 'mixed' && text(rec.error)) {
        out.appendChild(el('div', 'cb-lqa-bad', text(rec.error)));
      }
    }

    // ACL-3102: "Check again" after the automatic window; the answer says "checking", the poll reads the result.
    // Review S1: its errors go to checkNotes (shown under the button), never to msg — msg carries BUSY_TEXT.
    var checkNotes = {};
    function holdUntilAllowed(btn, wait) {
      if (!(wait > 0)) return;
      btn.disabled = true;
      btn.title = 'The page was checked less than 30 s ago.';
      setTimeout(function () { btn.disabled = false; btn.title = ''; }, wait);
    }
    function checkAgain(id, btn) {
      btn.disabled = true;
      delete checkNotes[id];
      fetch('/api/limited-qa/requests/' + encodeURIComponent(id) + '/landing-check', {method: 'POST'})
        .then(readJson)
        .then(function (x) {
          if (!x[0]) checkNotes[id] = {text: x[1].error || 'The page could not be checked.', bad: !x[1].throttled};
        })
        .catch(function (e) { console.warn('ACL-3102: Check again failed', e); checkNotes[id] = {text: 'The page could not be checked.', bad: true}; })
        .then(function () { if (!panel.hidden) refresh(); });
    }

    function announce(done) {
      if (!done) return;
      root.dispatchEvent(new CustomEvent('acl:lqa-ready', {detail: {record: done}, bubbles: true}));
    }

    // ACL-3073: the account's newest request gives the status line; its newest finished copy
    // is still offered to the Keitaro link even when a later request failed.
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
      // ACL-3177: the Keitaro link is its own block; it is only offered the ready landings, and a
      // failure there never stops the request lines or the Generate button.
      try { announce(done); } catch (e) { console.warn('ACL-3177: offering the ready landings failed', e); }
      out.replaceChildren();
      stepsBox = null;
      if (rec) showRequest(rec, true);
      if (isActive(newest)) {
        out.appendChild(el('div', null, 'Newer request for this country:'));
        showRequest(newest);
      }
      if (done && (!rec || done.request_id !== rec.request_id)) {
        out.appendChild(el('div', null, 'Earlier request for this country:'));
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
    // ACL-3102 (B8): one timer; a finished request whose landing is still being checked adds a 30 s need.
    function delayFor(rec) {
      if (!rec) return null;
      if (TERMINAL.indexOf(rec.status) < 0) return pollDelay(rec);
      return needsLandingPoll(rec) ? LANDING_POLL_MS : null;
    }
    function schedule() {
      clearTimeout(timer);
      // ACL-3081 R4: a block the lazy builder replaced (detached) stops polling.
      if (panel.hidden || !root.isConnected) return;
      var delays = Array.prototype.slice.call(arguments).map(delayFor).filter(function (d) { return d !== null; });
      if (delays.length) timer = setTimeout(refresh, Math.min.apply(null, delays));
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
        var mine = mineOf(x[1].requests || []);
        var focused = focusId ? mine.filter(function (r) { return r.request_id === focusId; })[0] : null;
        var rec = focused || mine[0] || null;
        var done = (isReady(focused) ? focused : mine.filter(isReady)[0]) || null;
        // Опрашиваются показанный незавершённый запрос и более новый, который ещё идёт (N4):
        // иначе кнопка ждала бы новый запрос, чей статус никто не обновляет.
        var latest = mine[0] || null;
        var pollRec = !!rec && (TERMINAL.indexOf(rec.status) < 0 || needsLandingPoll(rec));
        var pollNewest = isActive(latest) && (!rec || latest.request_id !== rec.request_id);
        // ACL-3102: the earlier ready request is read too while its landing is being checked.
        var pollDone = !!done && (!rec || done.request_id !== rec.request_id) && needsLandingPoll(done);
        if (!pollRec && !pollNewest && !pollDone) { paint(rec, done, latest); return; }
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
        return Promise.all([pollRec ? status(rec) : rec, pollNewest ? status(latest) : latest,
                            pollDone ? status(done) : done])
          .then(function (fresh) {
            if (mySeq !== seq) return;
            var freshDone = isReady(fresh[2]) ? fresh[2] : done;
            paint(fresh[0], freshDone, fresh[1]);
            schedule(pollRec ? fresh[0] : null, pollNewest ? fresh[1] : null, pollDone ? freshDone : null);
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
        if (checkingAccsDomain && !editedDomain) {
          text = 'Checking Jira ACCS. Enter a domain to override.';
        } else if (ambiguousAccsDomain && !editedDomain) {
          text = 'Jira ACCS has conflicting matches. Enter the target domain.';
        } else if (isSourceRoot()) {
          text = "This is the source landing's domain. Copies go to the account's own domain — check it."; bad = true;
        } else if (!editedDomain && typed && typed === accsDomain) {
          text = 'From Jira ACCS.';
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
    var editedDomain = false;
    var accsDomain = '';
    var domainLookup = 0;
    var checkingAccsDomain = false;
    var ambiguousAccsDomain = false;
    domain.addEventListener('input', function () {
      editedDomain = true;
      paintTargetNote();
    });

    function prefillAccsDomain() {
      var metaId = root.getAttribute('data-landings-meta-account-id');
      if (!metaId || editedDomain) return;
      var lookup = ++domainLookup;
      checkingAccsDomain = true;
      fetch('/api/limited-qa/accs-domain?meta_account_id=' + encodeURIComponent(metaId))
        .then(readJson).then(function (x) {
          if (lookup !== domainLookup || panel.hidden || editedDomain || !x[0]) return;
          if (x[1].ambiguous) {
            ambiguousAccsDomain = true;
            domain.value = '';
          } else if (x[1].domain) {
            accsDomain = x[1].domain;
            domain.value = accsDomain;
          }
        }).catch(function () {}).finally(function () {
          if (lookup !== domainLookup) return;
          checkingAccsDomain = false;
          paintTargetNote();
        });
    }
    urls.addEventListener('input', paintTargetNote);

    function open() {
      panel.hidden = false;
      loadManagers();
      if (!editedDomain) {
        accsDomain = '';
        ambiguousAccsDomain = false;
        domain.value = root.getAttribute('data-landings-domain') || '';
      }
      prefillAccsDomain();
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
    function close() {
      clearTimeout(timer);
      stopTick();
      seq++;
      domainLookup++;
      checkingAccsDomain = false;
      focusId = null;
      panel.hidden = true;
    }

    go.addEventListener('click', function () {
      var list = urls.value.split('\n').map(function (s) { return s.trim(); }).filter(Boolean);
      if (sending || isActive(current) || isActive(newest)) { say(BUSY_TEXT); return; }
      if ((checkingAccsDomain || ambiguousAccsDomain) && !editedDomain) {
        domain.focus();
        return;
      }
      sending = true; go.disabled = true; say('Sending…');
      var typedDomain = domain.value;  // review N3: what was sent is what gets saved, not text typed meanwhile
      var usedAccsDomain = !editedDomain && typedDomain === accsDomain && !!accsDomain;
      fetch('/api/limited-qa/requests', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({
        source_urls: list, target_domain: typedDomain, country: country, facebook_account: account, requester_id: manager.value})})
        .then(readJson)
        .then(function (x) {
          if (x[0]) {
            var sentDomain = typedDomain.trim().toLowerCase();
            // ACL-3112 B9: a domain remembered from history is saved on the account with its first accepted send.
            // The row only takes the domain once the save answered ok, so a failed save is tried again next time.
            if (!usedAccsDomain && (sentDomain !== (root.getAttribute('data-landings-domain') || '').toLowerCase() ||
                root.getAttribute('data-landings-domain-source') === 'history')) {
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
              // ACL-3177: an unconfirmed request is named by its full id, to be found in n8n
              if (x[1].resend_error) say('Already sent as request ' + (x[1].request_id || ref) + ', but it could not be resent: ' + x[1].resend_error, true);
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
