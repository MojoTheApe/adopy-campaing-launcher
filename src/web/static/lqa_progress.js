/* ACL-3081: steps and an elapsed timer while n8n creates landing pages (Limited_QA).
   One module for the Generate panel (account_limited_qa.js) and the LP duplication page
   (limited_qa.js). Pure functions plus render(); text only (textContent/href), never HTML.
   Without this file both pages work as before. */
(function () {
  'use strict';
  var POLL_MS = 15000;
  // n8n reconciles once a minute (it finishes at hh:mm:04); polls at :07/:22/:37/:52 of the PC clock.
  var POLL_PHASE_S = 7;
  var MIN_LEAD_MS = 2000;
  // A request with no status (unknown) is still read, but rarely (the n8n contract asks to keep polling).
  var IDLE_POLL_MS = 60000;
  // The server shows an "accepted" request with no answer after 120 s as unknown (UNSENT_AFTER_S).
  var SENT_GRACE_S = 120;
  var ACTIVE = ['accepted', 'running', 'paused'];
  var STAGE_LABEL = {jira_created: 'Waiting for landing copy', copying_landing: 'Copying landing', publishing: 'Publishing'};
  var STAGE_RE = /^[a-z0-9_]{1,40}$/;
  var MARK = {done: '✓', active: '●', todo: '○', attention: '!'};

  function nextPollDelay(nowMs) {
    var into = ((nowMs - POLL_PHASE_S * 1000) % POLL_MS + POLL_MS) % POLL_MS;
    var wait = POLL_MS - into;
    return wait < MIN_LEAD_MS ? wait + POLL_MS : wait;
  }

  function elapsedSeconds(rec, nowMs) {
    var start = rec && typeof rec.created_at === 'string' ? Date.parse(rec.created_at) : NaN;
    if (!isFinite(start)) return null;
    return Math.max(0, Math.floor((nowMs - start) / 1000));
  }

  function formatElapsed(s) {
    var sec = s % 60;
    return Math.floor(s / 60) + ':' + (sec < 10 ? '0' : '') + sec;
  }

  function minutes(s) { return String(Math.round(s / 6) / 10); }

  function estimateOf(rec) {
    var e = rec && rec.estimate;
    if (!e || typeof e.low_s !== 'number' || typeof e.high_s !== 'number') return null;
    if (!isFinite(e.low_s) || !isFinite(e.high_s) || e.low_s <= 0 || e.high_s < e.low_s) return null;
    return e;
  }

  function waitText(rec, nowMs) {
    var s = elapsedSeconds(rec, nowMs);
    if (s === null) return '';
    var text = formatElapsed(s) + ' elapsed';
    var e = estimateOf(rec);
    if (!e) return text;
    if (s > e.high_s) return text + ' · taking a bit longer than usual';
    if (e.low_s === e.high_s) return text + ' · usually ~' + minutes(e.low_s) + ' min';
    return text + ' · usually ' + minutes(e.low_s) + '–' + minutes(e.high_s) + ' min';
  }

  function text(value) { return typeof value === 'string' && value ? value : null; }

  function steps(rec, nowMs) {
    if (!rec || ACTIVE.indexOf(rec.status) < 0) return null;
    var answered = !!(rec.sent_at || rec.jira_issue_key || rec.dispatch_state === 'dispatched');
    var elapsed = elapsedSeconds(rec, nowMs);
    if (rec.status === 'accepted' && !answered && (elapsed === null || elapsed > SENT_GRACE_S)) return null;
    var sent = answered || rec.status !== 'accepted';
    var list = [sent ? {key: 'sent', label: 'Sent', state: 'done'} : {key: 'sent', label: 'Sending…', state: 'active'}];
    var key = text(rec.jira_issue_key);
    if (key) {
      var jira = {key: 'jira', label: 'Jira ' + key, state: 'done'};
      if (text(rec.jira_status)) jira.note = rec.jira_status;
      if (typeof rec.jira_issue_url === 'string' && /^https:\/\//i.test(rec.jira_issue_url)) jira.href = rec.jira_issue_url;
      list.push(jira);
    } else {
      list.push({key: 'jira', label: 'Jira task', state: 'todo'});
    }
    if (rec.status === 'paused') {
      list.push({key: 'work', label: 'Needs operator action', state: 'attention'});
    } else if (text(rec.status_error)) {
      // The last status read failed: say so instead of a timer that suggests work is going on.
      list.push({key: 'work', label: 'Status not available right now', state: 'attention', detail: rec.status_error});
    } else if (!sent) {
      list.push({key: 'work', label: 'Creating landing pages', state: 'todo'});
    } else {
      var stage = typeof rec.stage === 'string' && STAGE_RE.test(rec.stage) ? rec.stage : null;
      var label = stage === 'done' ? 'Finishing'
        : (stage && STAGE_LABEL[stage]) || (stage ? stage.replace(/_/g, ' ') : 'Creating landing pages');
      var work = {key: 'work', label: label, state: 'active'};
      var wait = waitText(rec, nowMs);
      if (wait) work.detail = wait;
      list.push(work);
    }
    list.push({key: 'done', label: 'Done', state: 'todo'});
    return list;
  }

  function el(tag, cls, value) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (value != null) n.textContent = value;
    return n;
  }

  // Replaces the container's children; nothing to show → empty and hidden. Returns whether shown.
  function render(container, rec, nowMs) {
    var list = steps(rec, nowMs);
    if (!list) {
      container.replaceChildren();
      container.hidden = true;
      return false;
    }
    container.replaceChildren.apply(container, list.map(function (step) {
      var row = el('div', 'cb-lqa-step');
      row.setAttribute('data-state', step.state);
      row.setAttribute('data-step', step.key);
      row.appendChild(el('span', 'cb-lqa-step-mark', MARK[step.state]));
      var label = el(step.href ? 'a' : 'span', 'cb-lqa-step-label', step.label);
      if (step.href) { label.href = step.href; label.target = '_blank'; label.rel = 'noopener noreferrer'; }
      row.appendChild(label);
      if (step.note) row.appendChild(el('span', 'cb-lqa-step-note', ' · ' + step.note));
      if (step.detail) row.appendChild(el('div', 'cb-lqa-step-detail', step.detail));
      return row;
    }));
    container.hidden = false;
    return true;
  }

  var api = {
    POLL_MS: POLL_MS, POLL_PHASE_S: POLL_PHASE_S, SENT_GRACE_S: SENT_GRACE_S, IDLE_POLL_MS: IDLE_POLL_MS,
    STAGE_LABEL: STAGE_LABEL, nextPollDelay: nextPollDelay, elapsedSeconds: elapsedSeconds,
    formatElapsed: formatElapsed, waitText: waitText, steps: steps, render: render,
  };
  var root = typeof window !== 'undefined' ? window : globalThis;
  root.aclLqaProgress = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
}());
