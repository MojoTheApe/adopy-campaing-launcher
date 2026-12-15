// ACL-3246: page JS test for «Мои байеры». Runs the real static script against a fake DOM and a fake dashboard.
// Usage: node my_buyers_harness.cjs <path to my_buyers.js>
const fs = require('fs'), vm = require('vm'), assert = require('assert/strict');
const code = fs.readFileSync(process.argv[2], 'utf8');

const els = {};
const mk = (id, extra) => (els[id] = Object.assign({ id, innerHTML: '', textContent: '', className: '', hidden: true,
  open: false, querySelectorAll: () => [], parentNode: { removeChild: (el) => { delete els[el.id]; } } }, extra));
mk('mb-root'); mk('mb-body'); mk('mb-msg'); mk('mb-title'); mk('mb-note');
const listeners = {};
let state = null, calls = [], saved = null, savedStatus = 200;
const store = {};
const company = [
  { email: 'anna@example.com', name: 'Anna Buyer' },
  { email: 'vika@example.com', name: 'Vika Buyer' },
  { email: 'gena@example.com', name: 'gena' },
];
const ctx = {
  JSON, Promise, setTimeout, Object, String, Array,
  localStorage: { getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); },
    removeItem: (k) => { delete store[k]; } },
  CustomEvent: function (name, init) { this.type = name; this.detail = init && init.detail; },
  document: {
    body: null, activeElement: null, visibilityState: 'visible',
    getElementById: (id) => els[id] || null,
    addEventListener: (t, f) => { (listeners[t] = listeners[t] || []).push(f); },
    dispatchEvent: (ev) => { (listeners[ev.type] || []).forEach((f) => f(ev)); },
  },
  fetch: async (url, opt) => {
    if (url.startsWith('/api/lead-assign/accounts?')) return { status: 200, json: async () => ({ok: true, accounts: []}) };
    calls.push([opt.method, url, opt.body ? JSON.parse(opt.body) : null]);
    if (url === '/api/my-buyers/state') return { status: state.status || 200, json: async () => state.body };
    if (url === '/api/my-buyers/watch') return { status: savedStatus, json: async () => saved };
    throw new Error('unexpected ' + url);
  },
};
ctx.window = ctx;
vm.createContext(ctx);
const J = (x) => JSON.parse(JSON.stringify(x));   // vm-realm arrays → this realm
const tick = () => new Promise((r) => setTimeout(r, 0));
const ev = (type, target) => (listeners[type] || []).forEach((f) => f({ target }));
const inRoot = { closest: (sel) => (sel === '#mb-root' ? els['mb-root'] : null) };
const checkbox = (email, checked) => Object.assign({}, inRoot, {
  checked, hasAttribute: (a) => a === 'data-mb-pick', getAttribute: () => email });
const saveBtn = () => Object.assign({}, inRoot, { closest: (sel) => (sel === '#mb-root' || sel === '#mb-save' ? {} : null) });

(async () => {
  // 1. pure helpers
  state = { body: { ok: true, role: 'team_lead', me: 'lead1@example.com', company,
    watch: [{ email: 'anna@example.com', name: 'Anna Buyer', disabled: false, manageable: true },
            { email: 'gone@example.com', name: 'Gone Buyer', disabled: true, manageable: false }] } };
  vm.runInContext(code, ctx);
  const api = ctx.__aclMyBuyers;
  assert.equal(api.colorFor('Anna@Example.com'), api.colorFor('anna@example.com'), 'colour is stable per email');
  assert.equal(api.initial('', 'zoe@example.com'), 'Z');
  assert.equal(api.initial('ёлка', 'x@example.com'), 'Ё');
  assert.deepEqual(J(api.filterCompany(company, 'ANN').map((b) => b.email)), ['anna@example.com']);
  assert.deepEqual(J(api.filterCompany(company, 'gena@').map((b) => b.email)), ['gena@example.com'], 'search by email');
  assert.equal(api.filterCompany(company, '  ').length, 3);
  assert.deepEqual(J(api.diff([{ email: 'anna@example.com' }], { 'anna@example.com': true, 'vika@example.com': false })),
    { add: [], remove: [] }, 'ticking what is already there changes nothing');
  assert.deepEqual(J(api.diff([{ email: 'anna@example.com' }], { 'anna@example.com': false, 'vika@example.com': true })),
    { add: ['vika@example.com'], remove: ['anna@example.com'] });

  // 2. the block opens with the list; Save is disabled while nothing changed
  await tick(); await tick();
  assert.equal(calls.length, 1, 'one read on open');
  assert.equal(els['mb-root'].hidden, false);
  let html = els['mb-body'].innerHTML;
  assert.match(html, /id="mb-save" disabled>Save</, 'Save disabled with no change');
  assert.match(html, /data-mb-pick="anna@example.com" checked/);
  assert.match(html, /Gone Buyer[\s\S]*removed from the company/, 'disabled buyer shown as removed');
  assert.match(html, /data-mb-remove="gone@example.com">Remove</, 'with a Remove action');

  // 3. search filters the company list
  ev('input', { id: 'mb-search', value: 'vik' });
  html = els['mb-body'].innerHTML;
  assert.match(html, /vika@example.com/);
  assert.doesNotMatch(html, /anna@example.com|gena@example.com/, 'others filtered out: ' + html);
  ev('input', { id: 'mb-search', value: '' });

  // 4. tick and untick back: Save goes enabled, then disabled again
  ev('change', checkbox('vika@example.com', true));
  assert.match(els['mb-body'].innerHTML, /id="mb-save">Save \(1\)</);
  ev('change', checkbox('vika@example.com', false));
  assert.match(els['mb-body'].innerHTML, /id="mb-save" disabled>Save</, 'back to no change');

  // 5. Save sends only the diff; a refused row keeps its error, the rest is saved
  ev('change', checkbox('vika@example.com', true));
  ev('change', checkbox('gena@example.com', true));
  ev('click', Object.assign({}, inRoot, { closest: (s) => (s === '#mb-root' ? {} : s === '[data-mb-remove]'
    ? { getAttribute: () => 'gone@example.com' } : null) }));
  saved = { ok: true, added: 1, removed: 1, errors: [{ email: 'gena@example.com', error: 'unknown_user',
    message: 'No such person in the hub.' }] };
  const fired = [];
  ctx.document.addEventListener('acl:watch-changed', (e) => fired.push(e.detail));
  calls = [];
  state.body = Object.assign({}, state.body, { watch: [
    { email: 'anna@example.com', name: 'Anna Buyer', disabled: false, manageable: true },
    { email: 'vika@example.com', name: 'Vika Buyer', disabled: false, manageable: true }] });
  ev('click', saveBtn());
  for (let i = 0; i < 6; i++) await tick();
  assert.deepEqual(calls[0], ['POST', '/api/my-buyers/watch',
    { add: ['gena@example.com', 'vika@example.com'], remove: ['gone@example.com'] }]);
  assert.equal(calls[1][1], '/api/my-buyers/state', 're-read after Save');
  html = els['mb-body'].innerHTML;
  assert.match(html, /data-mb-email="gena@example.com"[\s\S]*?No such person in the hub\./, 'error on its row');
  assert.match(html, /data-mb-pick="gena@example.com" checked/, 'the refused tick stays visible');
  assert.match(html, /data-mb-pick="vika@example.com" checked/, 'the saved row is saved');
  assert.equal(els['mb-msg'].textContent, 'Saved. Not saved: gena@example.com (see the row).');
  assert.equal(fired.length, 1, 'acl:watch-changed once');

  // 6. a stale list elsewhere (403 not_on_your_list) → one re-read
  calls = [];
  ctx.document.dispatchEvent(new ctx.CustomEvent('acl:not-on-your-list'));
  for (let i = 0; i < 6; i++) await tick();
  assert.deepEqual(calls.map((c) => c[1]), ['/api/my-buyers/state'], 'one event, one read');
  //    reported three times during one read → that read plus exactly one follow-up, so a change made meanwhile shows
  calls = [];
  ctx.document.dispatchEvent(new ctx.CustomEvent('acl:not-on-your-list'));
  ctx.document.dispatchEvent(new ctx.CustomEvent('acl:not-on-your-list'));
  ctx.document.dispatchEvent(new ctx.CustomEvent('acl:not-on-your-list'));
  for (let i = 0; i < 10; i++) await tick();
  assert.deepEqual(calls.map((c) => c[1]), ['/api/my-buyers/state', '/api/my-buyers/state']);

  // 7. a save that fails keeps the ticks and says so; a double click sends once
  ev('change', checkbox('gena@example.com', false));      // clear the refused tick from step 5
  ev('change', checkbox('anna@example.com', false));
  assert.match(els['mb-body'].innerHTML, /id="mb-save">Save \(1\)</);
  calls = []; savedStatus = 502; saved = { ok: false, error: 'The hub did not save it (status 503). Nothing changed; try again.' };
  ev('click', saveBtn()); ev('click', saveBtn());
  for (let i = 0; i < 6; i++) await tick();
  assert.deepEqual(calls.map((c) => c[1]), ['/api/my-buyers/watch'], 'one POST for a double click, no re-read');
  assert.match(els['mb-body'].innerHTML, /id="mb-save">Save \(1\)</, 'ticks kept after a failed save');
  assert.match(els['mb-msg'].textContent, /did not save/); assert.match(els['mb-msg'].className, /bad/);
  //    403 (list changed on the hub): one re-read, message kept, ticks kept
  calls = []; savedStatus = 403; saved = { ok: false, error: 'forbidden' };
  ev('click', saveBtn());
  for (let i = 0; i < 6; i++) await tick();
  assert.deepEqual(calls.map((c) => c[1]), ['/api/my-buyers/watch', '/api/my-buyers/state']);
  assert.equal(els['mb-msg'].textContent, 'forbidden');
  assert.match(els['mb-body'].innerHTML, /id="mb-save">Save \(1\)</);
  //    saved, but the re-read finds the hub down: no plain «Saved.» over the old list
  savedStatus = 200; saved = { ok: true, added: 0, removed: 1, errors: [] };
  const goodState = state;
  state = { body: { ok: false, reason: 'hub_down', message: 'The hub is not answering, so the list is not shown.' } };
  ev('click', saveBtn());
  for (let i = 0; i < 8; i++) await tick();
  assert.match(els['mb-msg'].textContent, /^Saved, but the list could not be read again: The hub is not answering/);
  assert.match(els['mb-msg'].className, /bad/);
  assert.equal(els['mb-root'].hidden, false, 'the old list stays on screen');

  // 8. hub down on a later read: old list kept with the reason; the next good read clears the reason
  await api.reread();
  assert.match(els['mb-msg'].textContent, /^The hub is not answering/);
  assert.match(els['mb-body'].innerHTML, /anna@example.com/);
  state = goodState;
  await api.reread();
  assert.equal(els['mb-msg'].textContent, '', 'problem line cleared by fresh data');
  //    signed out while the page is open: the block stays and says so
  state = { body: { ok: false, reason: 'signed_out', message: 'This computer is signed out of the hub. Sign in again.' } };
  await api.reread();
  assert.equal(els['mb-root'].hidden, false); assert.match(els['mb-msg'].textContent, /signed out/);
  //    the dashboard itself fails (500 without a reason): said as a dashboard error, not «hub down»
  state = { status: 500, body: {} };
  await api.reread();
  assert.match(els['mb-msg'].textContent, /^Dashboard error/);
  state = goodState; await api.reread();

  // 9. a list row that is no longer a buyer (not disabled, not manageable): greyed with Remove
  state = { body: Object.assign({}, goodState.body, { watch: goodState.body.watch.concat(
    [{ email: 'boss@example.com', name: 'Now Admin', disabled: false, manageable: false }]) }) };
  await api.reread();
  assert.match(els['mb-body'].innerHTML, /data-mb-email="boss@example.com"[\s\S]*?no longer a buyer[\s\S]*?data-mb-remove="boss@example.com"/);

  // 10. a buyer: 403 → the block is removed and the remembered role is forgotten
  assert.equal(store['acl.mybuyers.role'], 'team_lead');
  state = { status: 403, body: { ok: false, role: 'buyer', error: 'forbidden' } };
  await api.reread();
  assert.equal(els['mb-root'], undefined, 'block removed for a buyer');
  assert.equal(store['acl.mybuyers.role'], undefined);
  console.log('ok');
})().catch((e) => { console.error(e); process.exit(1); });
