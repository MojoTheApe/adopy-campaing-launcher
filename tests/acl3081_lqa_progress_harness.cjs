// ACL-3081: the shared progress module of the Generate panel and /limited-qa, run in node
// with a fake document and fixed times (no real clock).  Usage: node harness.cjs [module path]
const fs = require('fs'), path = require('path'), vm = require('vm'), assert = require('assert');
const file = process.argv[2] || path.join(__dirname, '..', 'src', 'web', 'static', 'lqa_progress.js');
const code = fs.readFileSync(file, 'utf8');

function node(tag) {
  const n = {
    tagName: tag.toUpperCase(), children: [], attrs: {}, className: '', hidden: false, _text: '',
    appendChild(c) { this.children.push(c); return c; },
    replaceChildren(...cs) { this.children = cs; this._text = ''; },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; },
    removeAttribute(k) { delete this.attrs[k]; },
  };
  Object.defineProperty(n, 'textContent', {
    get() { return this.children.length ? this.children.map((c) => c.textContent).join('') : this._text; },
    set(v) { this.children = []; this._text = String(v); },
  });
  Object.defineProperty(n, 'innerHTML', { set() { throw new Error('innerHTML must not be used'); } });
  return n;
}
const document = { createElement: node };
const win = {};
vm.runInNewContext(code, { window: win, document, Date, Math, String, Number, Array, Object, JSON, isFinite, isNaN });
const P = win.aclLqaProgress;
assert.ok(P, 'window.aclLqaProgress is missing');
// node / CommonJS: the same object through module.exports
const mod = { exports: {} };
vm.runInNewContext(code, { module: mod, globalThis: {}, document, Date, Math, String, Number, Array, Object, JSON, isFinite, isNaN });
assert.equal(typeof mod.exports.steps, 'function', 'module.exports is missing');

const NOW = Date.parse('2026-12-06T12:00:00Z');
const ago = (s) => new Date(NOW - s * 1000).toISOString();
const EST = { samples: 3, low_s: 90, high_s: 150, median_s: 119 };
const base = { request_id: 'r1', status: 'running', created_at: ago(47), sent_at: ago(45),
  jira_issue_key: 'MAR-1', jira_issue_url: 'https://mar.example/browse/MAR-1', jira_status: 'In Progress',
  dispatch_state: 'dispatched', estimate: EST };
const rec = (over) => Object.assign({}, base, over || {});
const by = (list, key) => list.filter((s) => s.key === key)[0];

// constants
assert.equal(P.POLL_MS, 15000); assert.equal(P.POLL_PHASE_S, 7); assert.equal(P.SENT_GRACE_S, 120);
assert.equal(P.IDLE_POLL_MS, 60000);

// timer text
assert.equal(P.formatElapsed(5), '0:05'); assert.equal(P.formatElapsed(67), '1:07'); assert.equal(P.formatElapsed(720), '12:00');
assert.equal(P.elapsedSeconds(rec(), NOW), 47);
assert.equal(P.elapsedSeconds(rec({ created_at: ago(-30) }), NOW), 0, 'future created_at is clamped');
assert.equal(P.elapsedSeconds(rec({ created_at: 'garbage' }), NOW), null);
assert.equal(P.elapsedSeconds(rec({ created_at: null }), NOW), null);
assert.equal(P.waitText(rec(), NOW), '0:47 elapsed · usually 1.5–2.5 min');
assert.equal(P.waitText(rec({ estimate: null }), NOW), '0:47 elapsed');
assert.equal(P.waitText(rec({ estimate: { low_s: 60, high_s: 150 } }), NOW), '0:47 elapsed · usually 1–2.5 min');
assert.equal(P.waitText(rec({ estimate: { low_s: 90, high_s: 90 } }), NOW), '0:47 elapsed · usually ~1.5 min');
assert.equal(P.waitText(rec({ estimate: { low_s: 'x', high_s: 90 } }), NOW), '0:47 elapsed', 'a broken estimate is ignored');
assert.equal(P.waitText(rec({ created_at: ago(150) }), NOW), '2:30 elapsed · usually 1.5–2.5 min', 'the upper bound itself is usual');
assert.equal(P.waitText(rec({ created_at: ago(161) }), NOW), '2:41 elapsed · taking a bit longer than usual');
assert.equal(P.waitText(rec({ created_at: ago(-30) }), NOW), '0:00 elapsed · usually 1.5–2.5 min');
assert.equal(P.waitText(rec({ created_at: 'garbage' }), NOW), '');

// steps: finished / unknown requests show no progress
for (const status of ['succeeded', 'failed', 'mixed', 'unknown', 'bogus', undefined]) {
  assert.equal(P.steps(rec({ status }), NOW), null, 'no steps for ' + status);
}
assert.equal(P.steps(null, NOW), null);

// accepted, just sent: Sending…, nothing else started
let st = P.steps({ request_id: 'r', status: 'accepted', created_at: ago(5), estimate: EST }, NOW);
assert.deepEqual(st.map((s) => [s.key, s.state, s.label]), [
  ['sent', 'active', 'Sending…'], ['jira', 'todo', 'Jira task'], ['work', 'todo', 'Creating landing pages'], ['done', 'todo', 'Done']]);
assert.equal(by(st, 'work').detail, undefined, 'no timer before the automation answered');
// accepted for 3 minutes with no answer: never confirmed, no progress (the server shows it as unknown)
assert.equal(P.steps({ request_id: 'r', status: 'accepted', created_at: ago(180) }, NOW), null);
assert.equal(P.steps({ request_id: 'r', status: 'accepted', created_at: 'garbage' }, NOW), null);
// accepted but already answered (dispatched): it is sent
st = P.steps(rec({ status: 'accepted', sent_at: null, jira_issue_key: null, created_at: ago(180) }), NOW);
assert.equal(by(st, 'sent').state, 'done');

// running without a Jira key
st = P.steps(rec({ jira_issue_key: null, jira_issue_url: null, jira_status: null }), NOW);
assert.deepEqual([by(st, 'sent').state, by(st, 'jira').state, by(st, 'jira').label], ['done', 'todo', 'Jira task']);
// running with key, status and an https link
st = P.steps(rec(), NOW);
assert.deepEqual(st.map((s) => [s.key, s.state]), [['sent', 'done'], ['jira', 'done'], ['work', 'active'], ['done', 'todo']]);
assert.equal(by(st, 'jira').label, 'Jira MAR-1');
assert.equal(by(st, 'jira').note, 'In Progress');
assert.equal(by(st, 'jira').href, 'https://mar.example/browse/MAR-1');
assert.equal(by(st, 'work').label, 'Creating landing pages');
assert.equal(by(st, 'work').detail, '0:47 elapsed · usually 1.5–2.5 min');
// only an https Jira link becomes a link
for (const url of ['http://mar.example/x', 'javascript:alert(1)', 42, null]) {
  assert.equal(by(P.steps(rec({ jira_issue_url: url }), NOW), 'jira').href, undefined, 'no link for ' + url);
}
assert.equal(by(P.steps(rec({ jira_status: { x: 1 } }), NOW), 'jira').note, undefined);

// n8n stage
const stageLabel = (stage) => by(P.steps(rec({ stage }), NOW), 'work').label;
assert.equal(stageLabel('jira_created'), 'Waiting for landing copy');
assert.equal(stageLabel('copying_landing'), 'Copying landing');
assert.equal(stageLabel('publishing'), 'Publishing');
assert.equal(stageLabel('checking_links'), 'checking links', 'an unknown stage is shown as text');
assert.equal(stageLabel('done'), 'Finishing');
assert.equal(stageLabel('<img src=x>'), 'Creating landing pages', 'a junk stage is ignored');
assert.equal(stageLabel({ x: 1 }), 'Creating landing pages');
assert.equal(stageLabel('a'.repeat(41)), 'Creating landing pages');
assert.equal(stageLabel(null), 'Creating landing pages');

// paused: needs the operator, no timer and no "longer than usual"
st = P.steps(rec({ status: 'paused', created_at: ago(900) }), NOW);
assert.deepEqual([by(st, 'work').state, by(st, 'work').label, by(st, 'work').detail], ['attention', 'Needs operator action', undefined]);
// the last status read failed: attention with the reason, no timer
st = P.steps(rec({ status_error: 'n8n is down' }), NOW);
assert.deepEqual([by(st, 'work').state, by(st, 'work').label, by(st, 'work').detail],
  ['attention', 'Status not available right now', 'n8n is down']);
assert.equal(by(P.steps(rec({ status_error: { x: 1 } }), NOW), 'work').state, 'active', 'a non-text error is ignored');
// a broken created_at keeps the steps, without the timer
st = P.steps(rec({ created_at: 'garbage' }), NOW);
assert.ok(st && by(st, 'work').detail === undefined);

// poll slots :07 :22 :37 :52 by the PC clock, never sooner than 2 s
const at = (sec) => Date.parse('2026-12-06T12:00:00Z') + sec * 1000;
const delays = [0, 5, 6, 7, 20, 51, 53, 59.9].map((s) => Math.round(P.nextPollDelay(at(s))));
assert.deepEqual(delays, [7000, 2000, 16000, 15000, 2000, 16000, 14000, 7100]);
for (let ms = 0; ms < 60000; ms += 250) {
  const d = P.nextPollDelay(at(0) + ms);
  assert.ok(d >= 2000 && d <= 17000, 'delay out of range ' + d);
  assert.equal(((at(0) + ms + d) / 1000) % 15, 7, 'not on a slot');
}

// render: only text nodes, replaced (not appended) on each call, hidden when nothing to show
const box = node('div');
assert.equal(P.render(box, rec({ stage: 'checking_links' }), NOW), true);
assert.equal(box.hidden, false);
assert.equal(box.children.length, 4);
const texts = () => box.children.map((c) => c.textContent);
assert.deepEqual(texts(), ['✓Sent', '✓Jira MAR-1 · In Progress', '●checking links0:47 elapsed · usually 1.5–2.5 min', '○Done']);
assert.deepEqual(box.children.map((c) => c.getAttribute('data-state')), ['done', 'done', 'active', 'todo']);
assert.ok(box.children.every((c) => c.className === 'cb-lqa-step'));
const work = box.children[2];
assert.equal(work.children[work.children.length - 1].className, 'cb-lqa-step-detail');
const link = box.children[1].children.filter((c) => c.tagName === 'A')[0];
assert.equal(link.href, 'https://mar.example/browse/MAR-1');
assert.equal(link.rel, 'noopener noreferrer'); assert.equal(link.target, '_blank');
P.render(box, rec(), NOW + 1000);
assert.equal(box.children.length, 4, 'a second render does not duplicate the steps');
assert.equal(box.children[2].textContent, '●Creating landing pages0:48 elapsed · usually 1.5–2.5 min');
assert.equal(P.render(box, rec({ status: 'succeeded' }), NOW), false);
assert.equal(box.hidden, true); assert.equal(box.children.length, 0);
assert.equal(P.render(box, null, NOW), false);
assert.equal(box.hidden, true);
// paused shows the attention mark
P.render(box, rec({ status: 'paused' }), NOW);
assert.equal(box.children[2].textContent, '!Needs operator action');
assert.equal(box.children[2].getAttribute('data-state'), 'attention');

console.log('ok');
