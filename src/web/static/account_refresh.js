/* ACL-2063: one page coordinator; polling only local queue state, never Meta. */
(function () {
  'use strict';
  if (window.aclAccountRefresh) return;
  var listeners = [], losers = [], last = null, timer = null, loading = null, inFlight = {}, failures = 0, admissionError = '';
  function json(url, body) {
    return fetch(url, {method: body ? 'POST' : 'GET', body: body, credentials: 'same-origin'}).then(function (r) {
      return r.json().then(function (j) { if (!r.ok || j.ok === false) throw new Error(j.error || ('HTTP ' + r.status)); return j; });
    });
  }
  function statusBox() {
    var box = document.getElementById('account-refresh-status');
    if (!box) {
      var anchor = document.querySelector('.amap') || document.querySelector('.amap-campaigns');
      if (!anchor) return null;
      box = document.createElement('div'); box.id = 'account-refresh-status';
      box.className = 'amap-refresh-status'; box.setAttribute('role', 'status'); box.setAttribute('aria-live', 'polite');
      anchor.parentNode.insertBefore(box, anchor);
    }
    return box;
  }
  function announce(text, bad, retryAccount, retryBusy) {
    var box = statusBox(); if (!box) return;
    box.hidden = !text; box.textContent = text || '';
    box.setAttribute('role', bad ? 'alert' : 'status');
    // ACL-2652: a checkpoint line says "press Retry", so the button is right here (one queued read, no timer).
    if (text && retryAccount) {
      var b = document.createElement('button');
      b.type = 'button'; b.className = 'amap-btn amap-banner-retry'; b.textContent = 'Retry';
      b.title = 'Read the status of ' + retryAccount + ' once';
      b.disabled = !!retryBusy || !!inFlight[retryAccount];
      b.addEventListener('click', function () { b.disabled = true; request(retryAccount, 'retry'); });
      box.appendChild(document.createTextNode(' ')); box.appendChild(b);
    }
  }
  function accept(view) {
    last = view; failures = 0;
    var sweep = view.sweep, halt = view.halt;
    // Only the account the halt names; with no account there is no button.
    var retryFor = halt && halt.kind === 'checkpoint' && halt.account ? halt.account : '';
    var retryBusy = view.running === retryFor || (view.queued || []).some(function (q) { return q.account === retryFor; });
    announce(halt ? halt.reason : view.needs_api ? 'Account reads are off: enable the API backend to refresh. Saved lists remain available.' : admissionError || (sweep && sweep.done < sweep.total
      ? 'Refreshing accounts ' + sweep.done + '/' + sweep.total : ''), !!halt || !!admissionError, halt ? retryFor : '', retryBusy);
    listeners.slice().forEach(function (fn) { fn(view); });
    if (view.running || (view.queued || []).length && (!halt || halt.until != null)) later();
  }
  function later() {
    if (timer) return;
    timer = setTimeout(function () { timer = null; load(); }, 2000);
  }
  function load() {
    if (loading) return loading;
    loading = json('/account-refresh/state').then(function (view) { accept(view); return true; }, function () {
      // ACL-3526: the Hub is down and Home already says so with a retry; a second message would only confuse.
      if (!document.getElementById('amap-unavailable')) announce('Could not read the account list status. Expand an account to try again.', true);
      if (++failures < 3) later();
      else losers.slice().forEach(function (fn) { fn(); });      // ACL-3636: nobody asks any more
      return false;
    }).then(function (read) { loading = null; return read; });
    return loading;
  }
  /* Never rejects: {error} when the read was refused, else {read}: whether the state after it was loaded (ACL-3636). */
  function request(account, trigger) {
    if (inFlight[account]) return inFlight[account];
    var body = new FormData(); body.append('account', account); body.append('trigger', trigger);
    inFlight[account] = json('/account-refresh/request', body).then(function (answer) {
      admissionError = '';
      // an answer already on its way was given before this request and says nothing about it
      return Promise.resolve(loading).then(load).then(function (read) { return {read: read, queued: answer.queued, reason: answer.reason}; });
    }, function (e) {
      admissionError = String(e && e.message || 'Account refresh could not start.') + ' Reload or expand an account after fixing it.';
      announce(admissionError, true);
      return {error: e instanceof TypeError ? 'The dashboard did not answer.' : String(e && e.message || 'The read could not start.')};
    }).then(function (result) { delete inFlight[account]; return result; });
    return inFlight[account];
  }
  window.aclAccountRefresh = {
    request: request, load: load,
    // `lost`: the state could not be loaded several times and is not asked again by itself
    subscribe: function (fn, lost) { listeners.push(fn); if (lost) losers.push(lost); if (last) fn(last); },
    // Only a workbook date transition consumes this marker. Removing it means
    // a later ordinary reload is again a real page opening in the current window.
    start: function () {
      var url = new URL(window.location.href), viewOnly = url.searchParams.get('view_only') === '1';
      if (viewOnly) {
        url.searchParams.delete('view_only'); history.replaceState(history.state, '', url.pathname + url.search + url.hash);
        return load();
      }
      return json('/account-refresh/page-open', new FormData()).then(function () { admissionError = ''; }).catch(function (e) {
        // Локальный GET состояния не доказывает, что общий отказ уже устранён.
        admissionError = String(e && e.message || 'Scheduled account refresh could not start.') + ' Reload or expand an account after fixing it.';
        announce(admissionError, true);
      }).then(load);
    }
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', window.aclAccountRefresh.start, {once: true});
  else window.aclAccountRefresh.start();
})();
