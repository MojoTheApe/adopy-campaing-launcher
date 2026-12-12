// ACL-3012: after a successful local Add the Home map is re-read in place (#amap-slot swapped, no page reload)
// and the block keeps its text, results and open state. Runs the real static script against a fake DOM.
const fs = require('fs'), vm = require('vm'), assert = require('assert/strict');
const code = fs.readFileSync(process.argv[2], 'utf8');

const els = {};
const mk = (id, extra) => (els[id] = Object.assign({ id, value: '', innerHTML: '', textContent: '', open: false, disabled: false }, extra));
mk('amap-slot', { innerHTML: '<old map>' });
mk('ual-text', { value: 'Gamma 9, PE' });
mk('ual-results'); mk('ual-msg'); mk('ual-root', { open: true });
const listeners = {};
const calls = [];
const urls = [];
let reloaded = false;
const ctx = {
  JSON, window: {}, _amapCmp: { mode: 'custom', from: '2026-10-01', to: '2026-10-07' },
  amapPeriod: () => ({ from: '2026-11-01', to: '2026-11-07', span: 'week' }), location: { reload() { reloaded = true; } },
  document: {
    getElementById: id => els[id] || null,
    addEventListener: (t, f) => { listeners[t] = f; },
    querySelectorAll: () => [],   // ACL-3031: no result line here is an element, so no readiness requests
  },
  fetch: async (url, opt) => {
    // ACL-3245: the block asks once for hub notes when it loads; not part of the Add flow checked here
    if (url === '/api/user-assign/local-hub-notes') return { ok: true, json: async () => ({ ok: true, notes: [] }) };
    calls.push(url.split('?')[0]); urls.push(url);
    if (url === '/api/user-assign/local-add') {
      return { ok: true, json: async () => ({ ok: true, added: ['Gamma 9'], results: [{ input: 'Gamma 9, PE', state: 'add', country: 'Peru', account_name: 'Gamma 9', added: true }] }) };
    }
    if (url.startsWith('/account-map')) {
      // the fresh fragment replaces the slot, including a fresh (empty) local block
      return { ok: true, text: async () => '<map with Peru: Gamma 9>' };
    }
    throw new Error('unexpected request ' + url);
  },
};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(code, ctx);

(async () => {
  const btn = { id: 'ual-add', disabled: false };
  await listeners.click({ target: { closest: () => btn } });
  assert.deepEqual(calls, ['/api/user-assign/local-add', '/account-map'], 'Add then one in-place map read');
  assert.equal(els['amap-slot'].innerHTML, '<map with Peru: Gamma 9>', 'map swapped in place');
  const u = urls[1];
  assert(u.includes('date_from=2026-11-01') && u.includes('date_to=2026-11-07') && u.includes('span=week'), 'period kept: ' + u);
  assert(u.includes('compare=custom') && u.includes('cmp_from=2026-10-01') && u.includes('cmp_to=2026-10-07'), 'compare kept: ' + u);
  assert.equal(reloaded, false, 'no page reload');
  assert.equal(els['ual-text'].value, 'Gamma 9, PE');
  assert(els['ual-results'].innerHTML.includes('Added to Peru'), 'results kept');
  assert.equal(els['ual-root'].open, true);

  // Nothing added -> no map read
  calls.length = 0;
  ctx.fetch = async (url) => { calls.push(url.split('?')[0]); return { ok: true, json: async () => ({ ok: true, added: [], results: [] }) }; };
  await listeners.click({ target: { closest: () => btn } });
  assert.deepEqual(calls, ['/api/user-assign/local-add']);
  console.log('ok');
})().catch(e => { console.error(e); process.exit(1); });
