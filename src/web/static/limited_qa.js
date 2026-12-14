(function () {
  'use strict';
  var form = document.getElementById('limited-qa-form');
  var list = document.getElementById('request-list');
  var error = document.getElementById('form-error');
  var submit = document.getElementById('submit-request');
  var enabled = document.body.dataset.enabled === 'true';
  var sending = false;
  var pollTimer = null;
  var cmSelect = document.getElementById('campaign-manager');
  // ACL-3081: steps and timer of running requests come from lqa_progress.js (loaded before this
  // file). Without it, or when it throws, the page works as before; polling is every 15 s.
  var TERMINAL = ['succeeded', 'failed', 'mixed'];
  var ACTIVE = ['accepted', 'running', 'paused'];
  var POLL_MS = 15000;
  var IDLE_POLL_MS = 60000;  // only unknown requests left: no progress, read once a minute
  var shown = [];
  var tick = null;
  var loadSeq = 0;
  var statusErrors = {};  // request id -> why its last status read failed (shown in its steps)
  // ACL-3148: the "Show" filter only hides rows: `shown`, polling, progress and Retry keep every row.
  var filterBox = document.getElementById('request-filter-box');
  var filterSelect = document.getElementById('request-filter');
  var filterNote = document.getElementById('request-filter-note');
  var filterOn = !!(filterBox && filterSelect && filterNote);
  var who = null;            // {codes: {code: {name, team}}, order: [code], logged: code} once loaded
  var whoState = 'loading';  // 'loading' | 'ok' | 'failed'
  var filterSig = '';
  var filterTouched = false; // the user chose a view: repaints keep it; otherwise the default is re-applied
  var filterNoteKey = '';
  var filterLoading = false;
  var announceId = null;     // a request just sent from this page (D6)
  var announceName = '';
  function progress() { return (typeof window !== 'undefined' && window.aclLqaProgress) || null; }
  // ACL-3102: whether a finished request's landing really opens (lqa_landing.js); without it, or when it
  // throws, rows look as before and finished rows are not polled.
  var LANDING_POLL_MS = 30000;
  function landing() { return (typeof window !== 'undefined' && window.aclLqaLanding) || null; }
  function landingCall(name, row) {
    var L = landing();
    if (!L || !row) return null;
    try { return L[name](row, Date.now()); } catch (e) { console.warn('ACL-3102: lqa_landing.' + name + ' failed', e); return null; }
  }
  function landingOpen(row) { return TERMINAL.indexOf(row.status) >= 0 && landingCall('needsPoll', row) === true; }
  function isOpen(row) { return TERMINAL.indexOf(row.status) < 0 || landingOpen(row); }
  function isActive(row) { return ACTIVE.indexOf(row.status) >= 0; }
  function pollDelay(rows) {
    // ACL-3102 (B8): active rows keep their pace; otherwise a landing row is read every 30 s, an unknown one every 60 s.
    if (!rows.some(isActive)) return rows.some(landingOpen) ? LANDING_POLL_MS : IDLE_POLL_MS;
    var P = progress();
    if (!P) return POLL_MS;
    try {
      var ms = P.nextPollDelay(Date.now());
      if (typeof ms === 'number' && ms >= 0 && ms <= IDLE_POLL_MS) return ms;
      console.warn('ACL-3081: lqa_progress.nextPollDelay returned', ms);
    } catch (e) { console.warn('ACL-3081: lqa_progress.nextPollDelay failed', e); }
    return POLL_MS;
  }
  // Redraws only the [data-progress] boxes; returns whether any running request is shown.
  function paintProgress() {
    var P = progress();
    if (!P) return false;
    var any = false;
    list.querySelectorAll('[data-progress]').forEach(function (node) {
      var id = node.getAttribute('data-progress');
      var row = shown.filter(function (r) { return r.request_id === id; })[0] || null;
      try {
        if (row && statusErrors[id]) row = Object.assign({}, row, {status_error: statusErrors[id]});
        if (P.render(node, row, Date.now())) any = true;
      } catch (e) {
        console.warn('ACL-3081: lqa_progress.render failed', e);
        node.replaceChildren(); node.hidden = true;
      }
    });
    return any;
  }
  function stopTick() { clearInterval(tick); tick = null; }
  function syncTick() {
    if (!progress() || document.visibilityState === 'hidden' || !shown.some(isActive)) { stopTick(); return; }
    if (tick) return;
    tick = setInterval(function () {
      if (document.visibilityState === 'hidden') { stopTick(); return; }
      var any = paintProgress();
      linkUnpainted();
      if (!any) stopTick();
    }, 1000);
  }

  // ACL-3019: the same CM list the dashboard shows; the logged-in buyer (Logged as) first.
  function loadManagers() {
    return requestJson('/api/buyers').then(function (body) {
      var names = Array.isArray(body.buyers) ? body.buyers : [];
      if (!names.length) throw new Error(body.error || 'No Campaign Managers found in the stats.');
      // ACL-3111 [Q3-A]: Logged as first, then the machine's .env owner
      var preferred = [cmSelect.value, body.selected, body['default']].filter(function (name) { return name && names.includes(name); })[0] || '';
      cmSelect.innerHTML = (preferred ? '' : '<option value="">Choose a Campaign Manager</option>') + names.map(function (name) {
        return '<option value="' + esc(name) + '"' + (name === preferred ? ' selected' : '') + '>' + esc(name) + '</option>';
      }).join('');
    }).catch(function (exc) {
      cmSelect.innerHTML = '<option value="">Campaign Managers are unavailable</option>';
      error.textContent = exc.message;
    });
  }

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) {
      return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch];
    });
  }

  function requestJson(url, options) {
    return fetch(url, options || {}).then(async function (response) {
      var body = {};
      try { body = await response.json(); } catch (_) {}
      if (!response.ok) throw new Error(body.error || 'The request could not be completed.');
      return body;
    });
  }

  function text(value) { return typeof value === 'string' && value.trim() ? value.trim() : ''; }
  // ACL-3100: the server keeps only Jira links to the task itself; here only https *.atlassian.net.
  function jiraHref(url) {
    try {
      var u = new URL(text(url));
      return u.protocol === 'https:' && /\.atlassian\.net$/i.test(u.hostname) ? u.href : '';
    } catch (e) { return ''; }
  }
  function jiraHtml(row, withLink) {
    var key = esc(text(row.jira_issue_key));
    var href = withLink ? jiraHref(row.jira_issue_url) : '';
    var name = href ? '<a href="' + esc(href) + '" target="_blank" rel="noopener noreferrer">' + key + '</a>' : key;
    return 'Jira: ' + name + (text(row.jira_status) ? ' · ' + esc(text(row.jira_status)) : '');
  }
  function noReason(row) {
    var key = text(row.jira_issue_key);
    var id = String(row.request_id || '').slice(0, 8);
    return 'The automation did not give a reason. ' + (key
      ? 'Check Jira task ' + key + (text(row.jira_status) ? ' (' + text(row.jira_status) + ')' : '') +
        ' or ask the landing team with request ' + id + '.'
      : 'Ask the landing team with request ' + id + '.');
  }

  function statusLabel(value) {
    return ({accepted:'Accepted',running:'Running',paused:'Paused',succeeded:'Succeeded',failed:'Failed',mixed:'Partly completed',unknown:'Needs attention'})[value] || 'Unknown';
  }

  function paint(rows) {
    shown = rows;
    var withProgress = !!progress();
    if (!rows.length) {
      stopTick();
      list.innerHTML = '<p class="empty">No LP duplication requests yet.</p>';
      applyFilter();
      return;
    }
    list.innerHTML = rows.map(function (row) {
      var urls = Array.isArray(row.result_urls) ? row.result_urls : [];
      var output = urls.length ? '<ul>' + urls.map(function (url) {
        return '<li><a href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">' + esc(url) + '</a></li>';
      }).join('') + '</ul>' : '';
      // While the steps are drawn they carry the Jira link; the header keeps the key and status.
      var steps = withProgress && isActive(row);
      var jira = text(row.jira_issue_key) ? '<small data-jira>' + jiraHtml(row, !steps) + '</small>' : '<small>Waiting for internal task</small>';
      var said = landingCall('text', statusErrors[row.request_id] ? Object.assign({}, row, {status_error: statusErrors[row.request_id]}) : row);
      // review S1: "Check again" waits out the 30 s limit, and its answer stays on this line (checkNotes),
      // never in the submit error box
      var wait = said && said.checkAgain ? landingCall('waitMs', row) : 0;
      if (wait > 0) holdCheckAgain(row.request_id, wait);
      var note = said && said.checkAgain ? checkNotes[row.request_id] : null;
      var landingLine = said && typeof said.text === 'string'
        ? '<p class="' + (said.bad ? 'error' : 'landing') + '" data-landing="' + esc(row.request_id) + '">' + esc(said.text) +
          (said.checkAgain ? ' <button type="button" data-check-again="' + esc(row.request_id) + '"' +
            (wait > 0 ? ' disabled title="The page was checked less than 30 s ago."' : '') + '>Check again</button>' : '') +
          (note ? ' <span class="' + (note.bad ? 'error' : 'landing') + '" data-check-note="' + esc(row.request_id) + '">' +
            esc(note.text) + '</span>' : '') + '</p>'
        : '';
      var retry = row.status === 'unknown' ? '<button type="button" data-retry="' + esc(row.request_id) + '">Retry safely</button>' : '';
      // ACL-3100: n8n's reason per source and overall; a failure without one says where to look.
      var failedItems = (Array.isArray(row.result_items) ? row.result_items : []).filter(function (i) { return i && i.state === 'failed'; });
      var items = failedItems.length ? '<ul class="item-errors">' + failedItems.map(function (i) {
        var n = i.index;
        var no = typeof n === 'number' && Number.isInteger(n) && n >= 0 ? n + 1 : row.result_items.indexOf(i) + 1;
        return '<li class="error">Not created for source #' + esc(no) + (text(i.error) ? ': ' + esc(text(i.error)) : '') + '</li>';
      }).join('') + '</ul>' : '';
      // A failure with no reason at all says where to look; per-source reasons already explain it.
      var itemReason = failedItems.some(function (i) { return text(i.error); });
      var reason = text(row.error) || (row.status === 'failed' && !itemReason ? noReason(row) : '');
      var err = items + (reason ? '<p class="error">' + esc(reason) + '</p>' : '');
      // ACL-3148: the request's Keitaro tracking link; only https:// becomes a link (R5)
      var kt = row.keitaro && typeof row.keitaro === 'object' ? row.keitaro : null;
      var link = kt ? text(kt.tracking_url) : '';
      var ktManager = kt ? text(kt.manager) || text(row.buyer_name) : '';
      var tracking = link ? '<small class="tracking" data-tracking>Tracking link: ' + (/^https:\/\//i.test(link)
        ? '<a href="' + esc(link) + '" target="_blank" rel="noopener noreferrer">' + esc(link) + '</a>' : esc(link)) +
        (ktManager ? ' · Manager: ' + esc(ktManager) : '') + '</small>' : '';
      return '<article class="request" data-id="' + esc(row.request_id) + '">' +
        '<div class="request-head"><span class="badge ' + esc(row.status) + '">' + esc(statusLabel(row.status)) + '</span>' + jira + '</div>' +
        (withProgress && isActive(row) ? '<div class="request-progress" data-progress="' + esc(row.request_id) + '" hidden></div>' : '') +
        '<small>' + esc((row.source_urls || []).length) + ' LP(s) → ' + esc(row.target_domain) + ' · ' + esc(row.country) + (row.requester_name || row.requester_id ? ' · ' + esc(row.requester_name || row.requester_id) : '') + '</small>' +
        tracking + landingLine + output + err + retry + '</article>';
    }).join('');
    if (withProgress) { paintProgress(); linkUnpainted(); syncTick(); }
    applyFilter();
  }

  // ── ACL-3148: "Show" filter ──
  function loadFilter() {
    if (!filterOn || filterLoading) return Promise.resolve();
    filterLoading = true;
    // Local only (no Keitaro call): the managers with a Keitaro setup and Logged as as a code (ACL-3111).
    return fetch('/api/keitaro/managers').then(function (r) {
      return r.json().then(function (b) { return [r.ok, b]; });
    }).then(function (x) {
      var listed = x[0] && x[1] && Array.isArray(x[1].managers) ? x[1].managers : null;
      if (!listed) throw new Error((x[1] && x[1].error) || 'no managers list');
      var codes = {}, order = [];
      listed.forEach(function (m) {
        var code = m && m.id != null ? String(m.id) : '';
        if (!code || codes[code]) return;
        codes[code] = {name: text(m.name) || code, team: text(m.team)};
        order.push(code);
      });
      var logged = x[1].logged_as != null ? String(x[1].logged_as) : '';
      who = {codes: codes, order: order, logged: codes[logged] ? logged : ''};
      whoState = 'ok';
    }).catch(function (e) {
      // R3: without the managers every request is shown, with a note; the list, form and Retry keep working
      console.warn('ACL-3148: the Keitaro managers for the filter could not be loaded', e);
      who = null; whoState = 'failed';
    }).then(function () { filterLoading = false; applyFilter(); });
  }
  function rowOf(id) { return shown.filter(function (r) { return r.request_id === id; })[0] || null; }
  function buyerOf(row) { return text(row && row.buyer_code); }
  function teamOf(code) { return who && who.codes[code] ? who.codes[code].team : ''; }
  function buyerName(code) {
    if (who && who.codes[code]) return who.codes[code].name;
    var row = shown.filter(function (r) { return buyerOf(r) === code && text(r.buyer_name); })[0];
    return row ? text(row.buyer_name) : code;
  }
  function filterOptions() {
    var out = [], seen = {};
    var logged = who ? who.logged : '';
    if (logged) {
      seen[logged] = true;
      out.push(['mine', 'My requests (' + buyerName(logged) + ')']);
      if (teamOf(logged)) out.push(['team', 'Team ' + teamOf(logged)]);
    }
    var byName = function (a, b) { return buyerName(a).localeCompare(buyerName(b)) || (a < b ? -1 : 1); };
    var inRows = [];
    shown.forEach(function (r) { var c = buyerOf(r); if (c && !seen[c]) { seen[c] = true; inRows.push(c); } });
    var others = who ? who.order.filter(function (c) { return !seen[c]; }) : [];
    inRows.sort(byName).concat(others.sort(byName)).forEach(function (c) { out.push(['buyer:' + c, buyerName(c)]); });
    if (shown.some(function (r) { return !buyerOf(r); })) out.push(['unknown', 'No Keitaro manager']);
    out.push(['all', 'Everyone on this machine']);
    return out;
  }
  function matches(row, value) {
    var code = buyerOf(row);
    if (value === 'mine') return !!code && !!who && code === who.logged;
    if (value === 'team') return !!code && !!who && !!teamOf(code) && teamOf(code) === teamOf(who.logged);
    if (value === 'unknown') return !code;
    if (value.indexOf('buyer:') === 0) return code === value.slice(6);
    return true;
  }
  function filterLabel(value) {
    if (value === 'mine') return buyerName(who.logged);
    if (value === 'team') return 'Team ' + teamOf(who.logged);
    if (value === 'unknown') return 'No Keitaro manager';
    if (value.indexOf('buyer:') === 0) return buyerName(value.slice(6));
    return 'everyone';
  }
  function showAllRows() {
    list.querySelectorAll('article.request').forEach(function (a) { a.hidden = false; });
  }
  function applyFilter() {
    if (!filterOn) return;
    try {
      var articles = list.querySelectorAll('article.request[data-id]');
      // B15: nothing to filter (empty list, disabled page) or the managers still loading: everything shows
      if (!enabled || whoState === 'loading' || !shown.length || !articles.length) {
        filterBox.hidden = true; showAllRows(); return;
      }
      var opts = filterOptions();
      var sig = JSON.stringify(opts);
      if (sig !== filterSig) {
        var keep = filterSelect.value;
        filterSelect.replaceChildren();
        opts.forEach(function (o) {
          var option = document.createElement('option');
          option.value = o[0]; option.textContent = o[1];
          filterSelect.appendChild(option);
        });
        var values = opts.map(function (o) { return o[0]; });
        // the start is always "mine" when Logged as is a Keitaro manager; it is not remembered across reloads
        filterSelect.value = filterTouched && values.indexOf(keep) >= 0 ? keep : (values.indexOf('mine') >= 0 ? 'mine' : 'all');
        filterSig = sig;
      }
      var value = filterSelect.value || 'all';
      var n = 0;
      articles.forEach(function (a) {
        var row = rowOf(a.getAttribute('data-id'));
        var ok = !row || matches(row, value);
        a.hidden = !ok;
        if (ok) n++;
      });
      var m = articles.length;
      var parts = [];
      if (announceId) {
        var fresh = rowOf(announceId);
        var node = fresh && list.querySelector('article.request[data-id="' + CSS.escape(announceId) + '"]');
        if (node && node.hidden) parts.push('Your new request for ' + (text(fresh.buyer_name) || announceName || 'another manager') + ' is hidden by the filter.');
        else if (node) announceId = null;
      }
      if (value === 'all' && whoState === 'failed') parts.push('Managers could not be loaded, so every request is shown.');
      else if (value === 'all' && who && !who.logged) parts.push('Logged as has no Keitaro manager, so every request is shown.');
      parts.push(n === 0 ? 'No requests for ' + filterLabel(value) + ' here. ' + m + ' other requests are hidden.'
                         : 'Showing ' + n + ' of ' + m + ' requests.');
      // review: the note and its button change only when their text does (focus, screen readers)
      var noteKey = parts.join(' ') + (n < m ? '|all' : '');
      if (noteKey === filterNoteKey && filterNote.childNodes.length) { filterBox.hidden = false; return; }
      filterNoteKey = noteKey;
      filterNote.replaceChildren(document.createTextNode(parts.join(' ')));
      if (n < m) {
        var everyone = document.createElement('button');
        everyone.type = 'button'; everyone.textContent = 'Show everyone'; everyone.setAttribute('data-show-all', '');
        filterNote.appendChild(everyone);
      }
      filterBox.hidden = false;
    } catch (e) {
      // never lose the list over the filter
      console.warn('ACL-3148: the request filter failed', e);
      filterBox.hidden = true; showAllRows();
    }
  }
  if (filterOn) {
    filterSelect.addEventListener('change', function () { filterTouched = true; applyFilter(); });
    filterNote.addEventListener('click', function (event) {
      if (!event.target.closest('[data-show-all]')) return;
      filterTouched = true;
      filterSelect.value = 'all';
      applyFilter();
    });
  }
  // Review N3/N6: the header links Jira only while the row's steps are not drawn, so there is
  // always exactly one link, also when a later tick draws (or drops) the steps.
  function linkUnpainted() {
    list.querySelectorAll('[data-progress]').forEach(function (node) {
      var link = node.hidden || !node.childNodes.length ? '1' : '0';
      var id = node.getAttribute('data-progress');
      var row = shown.filter(function (r) { return r.request_id === id; })[0];
      var head = node.parentNode && node.parentNode.querySelector('[data-jira]');
      if (!row || !head || head.getAttribute('data-linked') === link) return;
      head.innerHTML = jiraHtml(row, link === '1');
      head.setAttribute('data-linked', link);
    });
  }

  function loadRows() {
    if (!enabled) return Promise.resolve([]);
    // ACL-3081: an older read that answers after a newer one neither paints nor drives polling.
    var mine = ++loadSeq;
    return requestJson('/api/limited-qa/requests').then(function (body) {
      if (mine !== loadSeq) return shown;
      var rows = Array.isArray(body.requests) ? body.requests : [];
      paint(rows);
      if (whoState === 'failed') loadFilter();  // review: a managers failure is retried with the next list read
      return rows;
    }).catch(function (exc) {
      if (mine !== loadSeq) return shown;
      list.innerHTML = '<p class="error">' + esc(exc.message) + '</p>';
      if (filterOn) { filterNote.replaceChildren(); filterNoteKey = ''; }  // B15: the select stays, the count no longer applies
      return [];
    });
  }

  function refreshOpen(rows) {
    // ACL-3102 (B8): active and unknown rows first; rows waiting for their landing fill the rest of the 10.
    var open = rows.filter(function (r) { return TERMINAL.indexOf(r.status) < 0; })
      .concat(rows.filter(landingOpen)).slice(0, 10);
    var openIds = {};
    open.forEach(function (row) { openIds[row.request_id] = true; });
    Object.keys(statusErrors).forEach(function (id) { if (!openIds[id]) delete statusErrors[id]; });
    return Promise.all(open.map(function (row) {
      return requestJson('/api/limited-qa/requests/' + encodeURIComponent(row.request_id)).then(function (body) {
        delete statusErrors[row.request_id];
        return body;
      }, function (exc) {
        console.warn('ACL-3081: Limited_QA status read failed', row.request_id, exc);
        statusErrors[row.request_id] = exc.message || 'The automation status could not be read.';
        return null;
      });
    })).then(loadRows);
  }

  function schedule(rows) {
    clearTimeout(pollTimer);
    if (!enabled) return;
    var open = rows.filter(isOpen);
    if (open.length) pollTimer = setTimeout(function () { refreshOpen(rows).then(schedule); }, pollDelay(open));
  }

  if (form) form.addEventListener('submit', function (event) {
    event.preventDefault();
    if (!enabled || sending) return;
    error.textContent = '';
    var sourceUrls = document.getElementById('lp-urls').value.split(/\r?\n/).map(function (value) { return value.trim(); }).filter(Boolean);
    var payload = {
      source_urls: sourceUrls,
      target_domain: document.getElementById('target-domain').value.trim(),
      country: document.getElementById('country').value.trim(),
      facebook_account: document.getElementById('facebook-account').value.trim() || null,
      requester_id: cmSelect.value
    };
    sending = true;
    submit.disabled = true;
    requestJson('/api/limited-qa/requests', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)})
      .then(function (body) {
        var manager = cmSelect.value;
        // ACL-3148 D6: if the filter hides the new request, the note says so
        announceId = body && typeof body.request_id === 'string' ? body.request_id : null;
        var picked = cmSelect.selectedOptions && cmSelect.selectedOptions[0];
        announceName = picked ? picked.textContent : manager;
        form.reset();
        cmSelect.value = manager;  // keep the chosen CM for the next request
        return loadRows();
      })
      .then(schedule)
      .catch(function (exc) { error.textContent = exc.message; })
      .finally(function () { sending = false; submit.disabled = !enabled; });
  });

  // ACL-3102: "Check again" after the automatic window; the next read shows "checking", then the result.
  var checkNotes = {};
  var checkHolds = {};
  function holdCheckAgain(id, wait) {
    if (checkHolds[id]) return;
    checkHolds[id] = setTimeout(function () {
      delete checkHolds[id];
      list.querySelectorAll('[data-check-again]').forEach(function (b) {
        if (b.dataset.checkAgain === id) { b.disabled = false; b.removeAttribute('title'); }
      });
    }, wait);
  }
  list.addEventListener('click', function (event) {
    var button = event.target.closest('[data-check-again]');
    if (!button) return;
    var id = button.dataset.checkAgain;
    button.disabled = true;
    delete checkNotes[id];
    fetch('/api/limited-qa/requests/' + encodeURIComponent(id) + '/landing-check', {method: 'POST'})
      .then(function (response) {
        if (response.ok) return null;
        return response.json().catch(function () { return {}; }).then(function (body) {
          checkNotes[id] = {text: (body && body.error) || 'The page could not be checked.', bad: !(body && body.throttled)};
        });
      }, function (exc) {
        console.warn('ACL-3102: Check again failed', exc);
        checkNotes[id] = {text: 'The page could not be checked.', bad: true};
      })
      .then(loadRows).then(schedule)
      .catch(function (exc) { console.warn('ACL-3102: the list could not be read after Check again', exc); });
  });

  list.addEventListener('click', function (event) {
    var button = event.target.closest('[data-retry]');
    if (!button) return;
    var id = button.dataset.retry;
    button.disabled = true;
    requestJson('/api/limited-qa/requests/' + encodeURIComponent(id) + '/retry', {method:'POST', headers:{'Content-Type':'application/json'}, body:'{}'})
      .then(function () {
        delete statusErrors[id];  // ACL-3081: the resent request starts clean, not with the old n8n error
        return loadRows();
      }).then(schedule)
      .catch(function (exc) { error.textContent = exc.message; })
      .finally(function () { button.disabled = false; });
  });

  if (document.addEventListener) document.addEventListener('acl:limited-qa-state', function (event) {
    var state = event.detail;
    if (!state || typeof state.enabled !== 'boolean') return;
    var wasEnabled = enabled;
    enabled = state.enabled;
    document.body.dataset.enabled = enabled ? 'true' : 'false';
    var notice = document.getElementById('lqa-setup-notice');
    if (notice) { notice.hidden = enabled; notice.textContent = state.reason || ''; }
    var badge = document.querySelector('header .dev');
    if (badge) badge.hidden = state.environment !== 'dev';
    if (enabled === wasEnabled) return;
    submit.disabled = !enabled || sending;
    clearTimeout(pollTimer);
    if (enabled) { loadManagers(); loadFilter(); loadRows().then(schedule); }
  });
  if (progress() && document.addEventListener) document.addEventListener('visibilitychange', syncTick);
  if (enabled) { loadManagers(); loadFilter(); }
  loadRows().then(function (rows) { return refreshOpen(rows); }).then(schedule);
}());
