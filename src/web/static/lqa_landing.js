/* ACL-3102: does the landing n8n reports as done really open? Words for the server's landing check.
   One module for the Generate panel (account_limited_qa.js), the Keitaro link block (account_keitaro_link.js)
   and the LP duplication page (limited_qa.js). Pure functions, text only (callers use textContent or esc()).
   The server decides when to check (landing_check.auto); this file never re-implements that rule.
   Without this file every page works as before. */
(function () {
  'use strict';
  var LANDING_POLL_MS = 30000;
  var STATES = ['ok', 'checking', 'not_ready', 'cdn_stale', 'error', 'skipped', 'not_checked'];
  var HOST_RE = /^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$/;
  var REASON = {timeout: 'timeout', network: 'network error', dns: 'the domain does not resolve', internal: 'internal error'};

  function ready(rec) {
    return !!rec && (rec.status === 'succeeded' || rec.status === 'mixed') &&
      Array.isArray(rec.result_urls) && rec.result_urls.length > 0;
  }
  function check(rec) {
    var c = ready(rec) && rec.landing_check;
    return c && typeof c === 'object' && STATES.indexOf(c.state) >= 0 ? c : null;
  }
  // The state of a finished request's landing check, or null (not finished, no check: today's display).
  function state(rec) { var c = check(rec); return c ? c.state : null; }

  // The result that explains the state: the first one with the same state.
  function worst(c) {
    var results = Array.isArray(c.results) ? c.results : [];
    return results.filter(function (r) { return r && r.state === c.state; })[0] || results[0] || {};
  }
  function code(r) {
    var n = r.http_status;
    return typeof n === 'number' && n >= 100 && n <= 599 ? 'HTTP ' + n : null;
  }
  function host(r) {
    return typeof r.location_host === 'string' && HOST_RE.test(r.location_host) ? r.location_host : null;
  }
  function problem(r) {
    if (r.reason === 'redirect_elsewhere' && host(r)) return 'redirects to ' + host(r);
    if (r.reason === 'redirect_elsewhere' || r.reason === 'redirect_unsafe') return 'redirects to another site';
    if (r.reason === 'too_many_redirects') return 'redirects too many times';
    if (r.reason === 'ssl') return 'not reachable (no valid HTTPS certificate)';
    return 'not reachable' + (code(r) ? ' (' + code(r) + ')' : '');
  }

  /* {text, bad, checkAgain} for a finished request with a landing check, or null. */
  function text(rec) {
    var c = check(rec);
    if (!c) return null;
    var r = worst(c);
    var auto = c.auto === true;
    var out;
    switch (c.state) {
      case 'ok':
        out = {text: 'Done · page opens (' + (code(r) || 'HTTP 200') + ')', bad: false};
        break;
      case 'checking':
        out = {text: 'Created · checking that the page opens…', bad: false};
        break;
      case 'not_ready':
        out = auto
          ? {text: 'Published by the automation · page ' + problem(r) + ' yet — checking again every 30 s', bad: false}
          : {text: 'Page still ' + problem(r) + ' 30 min after the automation finished. Ask the landing team.', bad: true};
        break;
      case 'cdn_stale':
        var age = r.cdn && typeof r.cdn.age === 'number' && r.cdn.age >= 0 ? Math.round(r.cdn.age / 60) : null;
        out = {text: 'The page is published, but visitors still get an old cached ' + (code(r) || 'error').replace('HTTP ', '') +
          ' from the CDN' + (age !== null ? ' (age ' + age + ' min)' : '') + '. Ask the landing team to clear the cache.', bad: true};
        break;
      case 'error':
        out = {text: 'Could not check the page (' + (REASON[r.reason] || REASON.internal) + '). Open it yourself.', bad: false};
        break;
      case 'skipped':
        out = {text: r.reason === 'outside_domain' ? 'Not checked: the link is outside the account domain.'
                                                   : 'Not checked: the link is not a plain web page address.', bad: false};
        break;
      default:  // not_checked: an old request; the page is not checked unless asked
        out = {text: 'The page was not checked.', bad: false};
    }
    out.checkAgain = !auto && c.state !== 'ok' && c.state !== 'checking';
    // the last status read of this finished request failed: the text above may be out of date
    if (typeof rec.status_error === 'string' && rec.status_error) out.text += ' (could not refresh the page check)';
    return out;
  }

  // Poll while the server would check on its own (auto) or a check is running; never once it is ok.
  function needsPoll(rec, nowMs) {
    var c = check(rec);
    if (!c || c.state === 'ok') return false;
    return c.state === 'checking' || c.auto === true;
  }

  // Review S1: how long "Check again" would still be refused (at most one check per 30 s), from the server's
  // next_at; 0 when it can be pressed now.
  function waitMs(rec, nowMs) {
    var c = check(rec);
    var next = c && typeof c.next_at === 'string' ? Date.parse(c.next_at) : NaN;
    return isNaN(next) ? 0 : Math.max(0, next - nowMs);
  }

  // [Q2-A] The Keitaro block warns ("anyway") only for a confirmed non-2xx; anything else is today's button.
  function keitaroMode(rec) {
    var s = state(rec);
    return s === 'not_ready' || s === 'cdn_stale' ? 'warn' : 'normal';
  }

  window.aclLqaLanding = {
    LANDING_POLL_MS: LANDING_POLL_MS, state: state, text: text, needsPoll: needsPoll, keitaroMode: keitaroMode, waitMs: waitMs
  };
}());
