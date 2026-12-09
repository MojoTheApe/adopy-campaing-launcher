// ACL-2509: after "connect" reloads the page, the drawer keeps the country the
// buyer was in and selects the account that was just added. Runs the real
// block from the template, not a copy.
const fs = require('fs'), vm = require('vm'), assert = require('assert/strict');
const html = fs.readFileSync(process.argv[2], 'utf8');
const a = html.indexOf('/* ACL-2509 pick-after-connect {');
const b = html.indexOf('/* } ACL-2509 pick-after-connect */');
assert(a > 0 && b > a, 'pick-after-connect block not found');
const code = html.slice(a, b);

// One call = one page load: the block's own load-time code runs against the
// shared sessionStorage `store`, like the script does after a reload.
function page(store, tree) {
  const holder = { tree };
  const ctx = {
    Date, JSON,
    sessionStorage: {
      getItem: k => (k in store ? store[k] : null),
      setItem: (k, v) => { store[k] = String(v); },
      removeItem: k => { delete store[k]; },
    },
    places: () => holder.tree.map(t => ({ country: t.country, name: t.country, accounts: t.accounts.slice() })),
  };
  vm.createContext(ctx);
  vm.runInContext(code + '\nthis.api = {rememberPick, takePick, forgetPick, resolvePick, get pickApplied() { return pickApplied; }};', ctx);
  ctx.api.holder = holder;
  return ctx.api;
}

const KEY = 'cbd-pick-after-connect';
const store = {};
const before = [{ country: 'AU', accounts: ['AU1'] }, { country: 'KW', accounts: ['FacebookDoc283'] }];
const after = [{ country: 'AU', accounts: ['AU1'] }, { country: 'KW', accounts: ['FacebookDoc283', 'KLD_BFL_F95'] }];

// The real sequence: click handler parks the pick and paints (paintFoot calls
// takePick); the page reloads; the drawer paints again.
const pre = page(store, before);
pre.rememberPick('KW');
assert.equal(pre.takePick(), null, 'pre-reload paint must not apply the pick');
assert.equal(pre.takePick(), null, 'nor do polling paints');
assert(KEY in store, 'the key survives paints before the reload');
const post = page(store, after);               // reload
assert(!(KEY in store), 'read once at page load');
let hit = post.takePick();
assert.equal(hit.country, 'KW'); assert.equal(hit.account, 'KLD_BFL_F95', 'country kept, new account selected');
assert.equal(post.takePick(), null, 'second paint falls back to the normal choice');
assert.equal(page(store, after).takePick(), null, 'a further reload has nothing parked');

// Country not in the tree yet on the first paint after reload: held until it is.
page(store, before).rememberPick('KW');
const late = page(store, []);
assert.equal(late.takePick(), null);
late.holder.tree = after;
assert.equal(late.takePick().account, 'KLD_BFL_F95');

// Closing the form without connecting forgets it.
const p3 = page(store, before);
p3.rememberPick('KW'); p3.forgetPick();
assert.equal(page(store, after).takePick(), null);

// Stale entry (older than the TTL) is dropped, not applied.
store[KEY] = JSON.stringify({ country: 'KW', accounts: [], at: Date.now() - 3600 * 1000 });
assert.equal(page(store, after).takePick(), null);
assert.equal(Object.keys(store).length, 0);

// Nothing new appeared (profile already linked): country kept, no account forced.
page(store, after).rememberPick('KW');
hit = page(store, after).takePick();
assert.equal(hit.country, 'KW'); assert.equal(hit.account, '');

// Storage blocked: no throw.
const broken = { sessionStorage: { getItem() { throw new Error('x'); }, setItem() { throw new Error('x'); }, removeItem() { throw new Error('x'); } } };
const ctx2 = Object.assign({ Date, JSON, places: () => before }, broken);
vm.createContext(ctx2);
vm.runInContext(code + '\nthis.api = {rememberPick, takePick};', ctx2);
ctx2.api.rememberPick('KW');
assert.equal(ctx2.api.takePick(), null);

// ACL-3152: pickApplied is the country of a pick applied on this page load, else ''.
{
  const s = {};
  const pre = page(s, before);
  pre.rememberPick('KW');
  assert.equal(pre.takePick(), null);
  assert.equal(pre.pickApplied, '', 'nothing applied before the reload');
  assert.deepEqual(JSON.parse(s[KEY]).all, { AU: ['AU1'], KW: ['FacebookDoc283'] }, 'every country is parked');
  const post = page(s, after);
  assert.equal(post.pickApplied, '', 'not set before the first paint');
  assert.equal(post.takePick().account, 'KLD_BFL_F95');
  assert.equal(post.pickApplied, 'KW', 'set by the hit');
  assert.equal(post.takePick(), null);
  assert.equal(post.pickApplied, 'KW', 'stays for the rest of the page load');
  assert.equal(page(s, after).pickApplied, '', 'a plain reload has none');
  // Late tree: '' until the country arrives.
  page(s, before).rememberPick('KW');
  const lateTree = page(s, []);
  assert.equal(lateTree.takePick(), null);
  assert.equal(lateTree.pickApplied, '');
  lateTree.holder.tree = after;
  lateTree.takePick();
  assert.equal(lateTree.pickApplied, 'KW');
  // Stale or forgotten entry: ''.
  s[KEY] = JSON.stringify({ country: 'KW', accounts: [], at: Date.now() - 3600 * 1000 });
  const stale = page(s, after);
  assert.equal(stale.takePick(), null);
  assert.equal(stale.pickApplied, '');
  const f = page(s, before); f.rememberPick('KW'); f.forgetPick();
  const forgotten = page(s, after);
  assert.equal(forgotten.takePick(), null);
  assert.equal(forgotten.pickApplied, '');
}

// ACL-3152: the account landed in another country - the hit names it, the country stays.
{
  const s = {};
  page(s, before).rememberPick('KW');
  const hit = page(s, [{ country: 'AU', accounts: ['AU1', 'NEW1'] }, { country: 'KW', accounts: ['FacebookDoc283'] }]).takePick();
  assert.equal(hit.country, 'KW'); assert.equal(hit.account, '');
  assert.deepEqual({ ...hit.elsewhere }, { country: 'AU', account: 'NEW1' });   // vm object: another realm
  // A new account in the picked country wins; no elsewhere.
  page(s, before).rememberPick('KW');
  const both = page(s, [{ country: 'AU', accounts: ['AU1', 'NEW1'] }, { country: 'KW', accounts: ['FacebookDoc283', 'NEW2'] }]).takePick();
  assert.equal(both.account, 'NEW2'); assert.equal(both.elsewhere, undefined);
  // A country that was not on the page before has no snapshot: not "elsewhere".
  page(s, before).rememberPick('KW');
  const fresh = page(s, [{ country: 'AU', accounts: ['AU1'] }, { country: 'NZ', accounts: ['N1'] }, { country: 'KW', accounts: ['FacebookDoc283'] }]).takePick();
  assert.equal(fresh.elsewhere, undefined);
  // Old parked entry without `all` (page open during the upgrade): hit, no elsewhere.
  s[KEY] = JSON.stringify({ country: 'KW', accounts: ['FacebookDoc283'], at: Date.now() });
  const old = page(s, [{ country: 'AU', accounts: ['AU1', 'NEW1'] }, { country: 'KW', accounts: ['FacebookDoc283'] }]).takePick();
  assert.equal(old.country, 'KW'); assert.equal(old.elsewhere, undefined);
  // Broken `all` shape: no throw, no elsewhere.
  s[KEY] = JSON.stringify({ country: 'KW', accounts: ['FacebookDoc283'], all: 'x', at: Date.now() });
  assert.equal(page(s, after).takePick().elsewhere, undefined);
  // Two new accounts in other countries: not the buyer's connect - no note.
  page(s, [{ country: 'AU', accounts: ['AU1'] }, { country: 'NZ', accounts: ['N1'] }, { country: 'KW', accounts: ['FacebookDoc283'] }]).rememberPick('KW');
  const two = page(s, [{ country: 'AU', accounts: ['AU1', 'NEW1'] }, { country: 'NZ', accounts: ['N1', 'NEW2'] }, { country: 'KW', accounts: ['FacebookDoc283'] }]).takePick();
  assert.equal(two.country, 'KW'); assert.equal(two.elsewhere, undefined);
}

// ACL-3152 F1: a hit that brought nothing (no new account here or elsewhere) is not
// "applied": the load-time view restore may move the foot as before.
{
  const s = {};
  page(s, after).rememberPick('KW');
  const none = page(s, after);
  const h = none.takePick();
  assert.equal(h.country, 'KW'); assert.equal(h.account, '');
  assert.equal(none.pickApplied, '', 'nothing connected: not applied');
  page(s, before).rememberPick('KW');
  const away = page(s, [{ country: 'AU', accounts: ['AU1', 'NEW1'] }, { country: 'KW', accounts: ['FacebookDoc283'] }]);
  away.takePick();
  assert.equal(away.pickApplied, 'KW', 'landed elsewhere still keeps the chosen country');
}
console.log('ok');
