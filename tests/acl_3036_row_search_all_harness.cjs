// ACL-3036: the Accounts row search looks in every Multilogin slot and tags each hit with its slot.
const fs = require('fs');
const vm = require('vm');
const assert = require('assert/strict');
const t = fs.readFileSync(process.argv[2], 'utf8');
const search = t.slice(t.indexOf('var _mlxCache = {}'), t.indexOf('function amapFilter('));
const pick = t.slice(t.indexOf('/* ACL-1202:begin */'), t.indexOf('/* ACL-1202:end */'));
const row = t.slice(t.indexOf('  function rowFind(input) {'), t.indexOf('  function openManual() {'));

function make(bySlot) {
  const calls = [];
  const fetch = async (_u, o) => {
    const body = JSON.parse(o.body);
    calls.push(body.instance);
    const r = bySlot[body.instance];
    if (r instanceof Error) throw r;
    return { json: async () => r };
  };
  const ctx = { fetch, Date, Object, Promise };
  vm.createContext(ctx);
  vm.runInContext(search + pick, ctx);
  ctx.calls = calls;
  return ctx;
}
const KLD = { profile_id: 'p-kld-23', name: 'KLD_BFM_023', folder_id: 'f-kld', key: 'M023' };
const NOT_SET = { ok: false, error: 'MULTILOGIN_AUTOMATION_TOKEN_A not set' };

(async () => {
  // only in B: found, tagged B; both slots asked
  let c = make({ A: { ok: true, profiles: [] }, B: { ok: true, profiles: [KLD] } });
  let res = await c.aclPickerSearchAll('KLD_BFM_023');
  assert.equal(res.state, 'found');
  assert.deepEqual(Array.from(res.profiles, p => [p.profile_id, p.inst, p.folder_id]), [['p-kld-23', 'B', 'f-kld']]);
  assert.deepEqual(Array.from(c.calls).sort(), ['A', 'B']);

  // A not connected, B finds it
  c = make({ A: NOT_SET, B: { ok: true, profiles: [KLD] } });
  res = await c.aclPickerSearchAll('KLD_BFM_023');
  assert.equal(res.state, 'found');
  assert.equal(res.profiles[0].inst, 'B');

  // same profile in both answers: one row, first slot wins
  c = make({ A: { ok: true, profiles: [KLD] }, B: { ok: true, profiles: [KLD] } });
  res = await c.aclPickerSearchAll('KLD_BFM_023');
  assert.equal(res.profiles.length, 1);

  // both answer empty / one empty one failed: plain "not in Multilogin"
  for (const slots of [{ A: { ok: true, profiles: [] }, B: { ok: true, profiles: [] } },
                       { A: NOT_SET, B: { ok: true, profiles: [] } }]) {
    res = await make(slots).aclPickerSearchAll('KLD_BFM_099');
    assert.equal(res.state, 'empty');
    assert.equal(res.message, 'KLD_BFM_099 is not in Multilogin');
  }

  // nobody answers: the old "catalogue did not answer" message
  res = await make({ A: new Error('network down'), B: NOT_SET }).aclPickerSearchAll('KLD_BFM_023');
  assert.equal(res.state, 'failed');
  assert.match(res.message, /catalogue did not answer/);

  // the row uses the all-slot search and keeps each hit's own slot (no single picker slot)
  assert.match(row, /aclPickerSearchAll\(text\)/);
  assert.match(row, /inst: p\.inst \|\| 'A'/);
  assert.ok(!/pickerInstance/.test(t), 'the Add-block slot no longer drives the row search');
  console.log('ok');
})().catch(e => { console.error(e); process.exit(1); });
