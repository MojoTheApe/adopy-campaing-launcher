(function () {
  'use strict';
  var form = document.getElementById('limited-qa-form');
  var list = document.getElementById('request-list');
  var error = document.getElementById('form-error');
  var submit = document.getElementById('submit-request');
  var enabled = document.body.dataset.enabled === 'true';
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
  function progress() { return (typeof window !== 'undefined' && window.aclLqaProgress) || null; }
  function isOpen(row) { return TERMINAL.indexOf(row.status) < 0; }
  function isActive(row) { return ACTIVE.indexOf(row.status) >= 0; }
  function pollDelay(rows) {
    if (!rows.some(isActive)) return IDLE_POLL_MS;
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
      var preferred = [body.selected, body['default']].filter(function (name) { return name && names.includes(name); })[0] || '';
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
      return '<article class="request" data-id="' + esc(row.request_id) + '">' +
        '<div class="request-head"><span class="badge ' + esc(row.status) + '">' + esc(statusLabel(row.status)) + '</span>' + jira + '</div>' +
        (withProgress && isActive(row) ? '<div class="request-progress" data-progress="' + esc(row.request_id) + '" hidden></div>' : '') +
        '<small>' + esc((row.source_urls || []).length) + ' LP(s) → ' + esc(row.target_domain) + ' · ' + esc(row.country) + (row.requester_id ? ' · ' + esc(row.requester_id) : '') + '</small>' +
        output + err + retry + '</article>';
    }).join('');
    if (withProgress) { paintProgress(); linkUnpainted(); syncTick(); }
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
      return rows;
    }).catch(function (exc) {
      if (mine !== loadSeq) return shown;
      list.innerHTML = '<p class="error">' + esc(exc.message) + '</p>';
      return [];
    });
  }

  function refreshOpen(rows) {
    var open = rows.filter(isOpen).slice(0, 10);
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
    if (!enabled) return;
    error.textContent = '';
    var sourceUrls = document.getElementById('lp-urls').value.split(/\r?\n/).map(function (value) { return value.trim(); }).filter(Boolean);
    var payload = {
      source_urls: sourceUrls,
      target_domain: document.getElementById('target-domain').value.trim(),
      country: document.getElementById('country').value.trim(),
      facebook_account: document.getElementById('facebook-account').value.trim() || null,
      requester_id: cmSelect.value
    };
    submit.disabled = true;
    requestJson('/api/limited-qa/requests', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)})
      .then(function () {
        var manager = cmSelect.value;
        form.reset();
        cmSelect.value = manager;  // keep the chosen CM for the next request
        return loadRows();
      })
      .then(schedule)
      .catch(function (exc) { error.textContent = exc.message; })
      .finally(function () { submit.disabled = false; });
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

  if (progress() && document.addEventListener) document.addEventListener('visibilitychange', syncTick);
  if (enabled) loadManagers();
  loadRows().then(function (rows) { return refreshOpen(rows); }).then(schedule);
}());
