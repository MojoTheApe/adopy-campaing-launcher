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
  JSON, Promise, setTimeout, URLSearchParams, window: {}, amapPeriod: () => ({}), location: { reload() {} },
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

  // 2b. refused: the row says it is on this computer only, and the message is a problem
  answer = async () => ({ ok: true, added: ['Delta 4'], hub: 'refused',
    hub_message: '1 added to this computer only: the hub refused them (bad row).',
    results: [{ input: 'Delta 4, PE', state: 'add', account_name: 'Delta 4', country: 'Peru', added: true, hub: 'refused' }] });
  await press('ual-add');
  assert(els['ual-results'].innerHTML.includes('Not in the hub: only on this computer'));
  assert(els['ual-msg'].textContent.includes('the hub refused them'));
  assert(els['ual-msg'].className.includes('bad'));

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

  // 4b. stale Check: a slow Check overtaken by an Add must not repaint the Add results
  let releaseCheck;
  const slowCheck = new Promise((r) => { releaseCheck = r; });
  answer = async (url) => {
    if (url === '/api/user-assign/local-preview') {
      await slowCheck; return { ok: true, results: [{ input: 'Stale 3', state: 'add', account_name: 'Stale 3' }] };
    }
    return { ok: true, added: ['Fresh 4'], results: [{ input: 'Fresh 4, PE', state: 'add', account_name: 'Fresh 4',
      country: 'Peru', added: true }] };
  };
  const checkRun = press('ual-check');
  await press('ual-add');
  releaseCheck(); await checkRun;
  assert(els['ual-results'].innerHTML.includes('Fresh 4') && !els['ual-results'].innerHTML.includes('Stale 3'));

  // 5. on the page both buttons are locked while one request runs, so Check cannot overtake Add
  mk('ual-check'); mk('ual-add');
  let release2;
  const slow2 = new Promise((r) => { release2 = r; });
  let checks = 0;
  answer = async (url) => {
    if (url === '/api/user-assign/local-preview') { checks += 1; return { ok: true, results: [] }; }
    await slow2; return { ok: true, added: [], results: [] };
  };
  const run2 = listeners.click({ target: { closest: () => els['ual-add'] } });
  assert.equal(els['ual-check'].disabled, true, 'Check locked during Add');
  await listeners.click({ target: { closest: () => els['ual-check'] } });
  assert.equal(checks, 0, 'no Check request while Add runs');
  release2(); await run2;
  assert.equal(els['ual-check'].disabled, false); assert.equal(els['ual-add'].disabled, false);

  // 6. hub notes from a sync are shown once when the block loads
  answer = async (url) => (url === '/api/user-assign/local-hub-notes'
    ? { ok: true, notes: ['Gamma 9 is already at Buyer Two in the hub.'] } : { ok: true, results: [] });
  els['ual-msg'].textContent = '';
  await ctx.ualShowHubNotes();
  assert(els['ual-msg'].textContent.includes('already at Buyer Two'));
  assert(els['ual-msg'].className.includes('bad'));
  // 7. a period comparison is view-only: taking the notes is a write, so it is not asked for there
  let noteAsks = 0;
  answer = async (url) => { if (url === '/api/user-assign/local-hub-notes') noteAsks += 1; return { ok: true, notes: ['x'] }; };
  ctx.location.search = '?compare=prev';
  els['ual-msg'].textContent = '';
  await ctx.ualShowHubNotes();
  assert.equal(noteAsks, 0, 'notes taken in a comparison view');
  assert.equal(els['ual-msg'].textContent, '');
  ctx.location.search = '';
  await ctx.ualShowHubNotes();
  assert.equal(noteAsks, 1, 'ordinary view takes the notes');
  // 8. ACL-3603: accounts left on this computer stand in one line with one button until the person answers
  const line = { text: 'On this computer but not in your list in the Hub: A <1>.', accounts: ['A <1>', 'B 2'] };
  mk('ual-offer'); mk('ual-root');
  let sent = [], result = { ok: false, error: 'Could not reach the ACL Hub. Try again.' };
  answer = async (url, body) => {
    if (url === '/api/user-assign/local-hub-notes') return { ok: true, notes: ['Saved.'], offer: line };
    if (url === '/api/user-assign/local-offered') { sent.push(body); return result; }
    return { ok: true };
  };
  await ctx.ualShowHubNotes();
  const box = els['ual-offer'];
  assert.equal(els['ual-root'].open, true, 'a note inside a closed block is not seen');
  assert(box.innerHTML.includes('A &lt;1&gt;') && box.innerHTML.split('Add to my accounts').length === 2, box.innerHTML);
  const pressOffer = (action) => {
    const b = { disabled: false, getAttribute: () => action };
    return listeners.click({ target: { closest: (q) => (q.includes('data-ual-offer') ? b : null) } });
  };
  await Promise.all([pressOffer('add'), pressOffer('add')]);
  assert.deepEqual(sent, [{ action: 'add', accounts: ['A <1>', 'B 2'] }], 'one request for a double press');
  assert(box.innerHTML.includes('Could not reach the ACL Hub. Try again.') && box.innerHTML.includes('Add to my accounts'));
  result = { ok: true, added: ['A <1>'], message: 'Added 1 account to your list.', offer: null };
  await pressOffer('add');
  assert(box.innerHTML.includes('Added 1 account') && !box.innerHTML.includes('Add to my accounts'));
  console.log('ok');
})().catch(e => { console.error(e); process.exit(1); });
