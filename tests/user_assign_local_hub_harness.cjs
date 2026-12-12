// ACL-3245: the «Add accounts to my map» block shows the hub's answer — «Already at <name>» for taken rows,
// «Not in the hub yet» for queued rows and the hub message — and ignores an answer that a newer press replaced.
// Runs the real static script against a fake DOM.
const fs = require('fs'), vm = require('vm'), assert = require('assert/strict');
const code = fs.readFileSync(process.argv[2], 'utf8');

const els = {};
const mk = (id, extra) => (els[id] = Object.assign({ id, value: '', innerHTML: '', textContent: '', className: '',
  open: false, disabled: false }, extra));
mk('amap-slot', { innerHTML: '<old map>' });
mk('ual-text', { value: 'Gamma 9, PE' });
mk('ual-results'); mk('ual-msg'); mk('ual-root', { open: true });
const listeners = {};
let answer = null;          // function(url, body) -> Promise<object>
let mapReads = 0;
const ctx = {
  JSON, Promise, setTimeout, window: {}, amapPeriod: () => ({}), location: { reload() {} },
  document: {
    getElementById: id => els[id] || null,
    addEventListener: (t, f) => { listeners[t] = f; },
    querySelectorAll: () => [],
  },
  fetch: async (url, opt) => {
    if (url.startsWith('/account-map')) { mapReads += 1; return { ok: true, text: async () => els['amap-slot'].innerHTML }; }
    const body = opt && opt.body ? JSON.parse(opt.body) : null;
    const data = await answer(url, body);
    return { ok: true, status: 200, json: async () => data };
  },
};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(code, ctx);
const press = (id) => listeners.click({ target: { closest: () => ({ id, disabled: false }) } });

(async () => {
  // 1. taken + queued rows, hub message shown, message is marked bad
  answer = async () => ({
    ok: true, added: ['Delta 4'], hub: 'pending',
    hub_message: '1 account is not in the hub yet: the hub did not answer. ACL sends it on the next sync.',
    results: [
      { input: 'Gamma 9, PE', state: 'taken', account_name: 'Gamma 9', by_name: 'Buyer <Two>',
        error: 'Already at Buyer <Two>', added: false },
      { input: 'Delta 4, PE', state: 'add', account_name: 'Delta 4', country: 'Peru', added: true, hub: 'pending' },
    ],
  });
  await press('ual-add');
  const html = els['ual-results'].innerHTML;
  assert(html.includes('Already at Buyer &lt;Two&gt;'), 'holder name shown, escaped: ' + html);
  assert(!html.includes('Buyer <Two>'), 'name is escaped');
  assert(!/data-ual-name="Gamma 9"/.test(html), 'taken row gets no readiness slot');
  assert(html.includes('Not in the hub yet'), 'queued row marked: ' + html);
  assert(/data-ual-name="Delta 4"/.test(html), 'added row still gets readiness');
  assert(els['ual-msg'].textContent.includes('Added 1 to the map.'), els['ual-msg'].textContent);
  assert(els['ual-msg'].textContent.includes('not in the hub yet'), els['ual-msg'].textContent);
  assert(els['ual-msg'].className.includes('bad'), 'hub trouble is shown as a problem');

  // 2. everything sent: no hub words, message not bad
  answer = async () => ({ ok: true, added: ['Delta 4'], hub: 'sent',
    results: [{ input: 'Delta 4, PE', state: 'add', account_name: 'Delta 4', country: 'Peru', added: true, hub: 'sent' }] });
  await press('ual-add');
  assert(!els['ual-results'].innerHTML.includes('Not in the hub yet'));
  assert.equal(els['ual-msg'].textContent, 'Added 1 to the map.');
  assert(!els['ual-msg'].className.includes('bad'));

  // 3. no key: answer has no hub fields -> exactly the old text
  answer = async () => ({ ok: true, added: ['Delta 4'],
    results: [{ input: 'Delta 4, PE', state: 'add', account_name: 'Delta 4', country: 'Peru', added: true }] });
  await press('ual-add');
  assert.equal(els['ual-msg'].textContent, 'Added 1 to the map.');
  assert(!els['ual-results'].innerHTML.includes('hub'));

  // 4. stale answer: a slow Add is overtaken by a later Check; the Add answer must not repaint the block
  let releaseAdd;
  const slowAdd = new Promise((r) => { releaseAdd = r; });
  answer = async (url) => {
    if (url === '/api/user-assign/local-add') {
      await slowAdd;
      return { ok: true, added: ['Old 1'], results: [{ input: 'Old 1, PE', state: 'add', account_name: 'Old 1',
        country: 'Peru', added: true }] };
    }
    return { ok: true, results: [{ input: 'New 2, PE', state: 'add', account_name: 'New 2', country: 'Peru' }] };
  };
  const addRun = press('ual-add');
  await press('ual-check');
  assert(els['ual-results'].innerHTML.includes('New 2'), 'check painted');
  const readsBefore = mapReads;
  releaseAdd();
  await addRun;
  assert.equal(mapReads, readsBefore + 1, 'stale Add still refreshes the Home map once');
  assert(els['ual-results'].innerHTML.includes('New 2'), 'stale Add answer ignored: ' + els['ual-results'].innerHTML);
  assert(!els['ual-results'].innerHTML.includes('Old 1'));
  console.log('ok');
})().catch(e => { console.error(e); process.exit(1); });
