// ACL-3653: GET /v1/build-history?cursor= - a history larger than one answer is read in parts.
import { test } from "node:test";
import assert from "node:assert/strict";
import { FakeD1 } from "./fake-d1.js";
import { makeUserKey } from "../src/users.js";
import { MAX_CHARS, MAX_ROWS } from "../src/build_history.js";
import worker from "../src/index.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const A = "buyer.one@example.test";
const QUERY = "?country=Chile&country=CL&from=2026-11-01&to=2026-12-20";
const uuid = (n) => `00000000-0000-5000-8000-${String(n).padStart(12, "0")}`;
const minute = (n) => new Date(Date.UTC(2026, 10, 2) + n * 60000).toISOString();

async function hub() {
  const env = { DB: new FakeD1().applyMigrations(MIGRATIONS), OWNER_KEY: "o".repeat(24), USER_KEY_SECRET: ["user", "s".repeat(24)].join("_") };
  await env.DB.prepare("INSERT INTO users (email, name, role, created_at) VALUES (?, 'Buyer One', 'buyer', 'x')").bind(A).run();
  env.key = (await makeUserKey(env, A, Math.floor(Date.now() / 1000))).key;
  return env;
}
const get = (env, cursor) => worker.fetch(new Request(`https://hub/v1/build-history${QUERY}`
  + (cursor === undefined ? "" : `&cursor=${encodeURIComponent(cursor)}`), { headers: { Authorization: `Bearer ${env.key}` } }), env);

const record = (env, n, { at = minute(n), campaign = `r${n}`, note = "" } = {}) => env.DB.prepare(
  "INSERT INTO build_records (build_id, user_email, campaign_id, campaign_name, base_name, account_name, ad_account_id, country, asset, app, "
  + "partial, published_at, received_at, schema_version, record) VALUES (?, ?, ?, 'n', 'n', 'Acc', 'act_1', 'Chile', 'NVD', 'web', 0, ?, ?, 1, ?)")
  .bind(uuid(n), A, campaign, at, at, JSON.stringify({ build_id: uuid(n), published_at: at, country: "Chile",
    campaign: { id: campaign, name: `C ${n}` }, ad_sets: [], source: null, asset: note })).run();
const old = async (env, n, { at = minute(n).replace("Z", "+00:00"), plan = true, note = "" } = {}) => {
  if (plan) {
    await env.DB.prepare("INSERT INTO events (event_id, type, ts, job_id, campaign, received_at, payload) VALUES (?, 'publish.spec', ?, ?, 'Secret name', ?, ?)")
      .bind(`e${n}`, at, `j${n}`, at, JSON.stringify({ campaign_name: `S ${n}`, language: note })).run();
  }
  await env.DB.prepare("INSERT INTO runs (run_id, job_id, campaign, manager, account, finished_at, campaign_id, published_as, country) "
    + "VALUES (?, ?, 'Secret name', 'Blake', 'Acc', ?, ?, ?, 'CL')").bind(`j${n}|Secret name`, `j${n}`, at, `s${n}`, `S ${n}`).run();
};

// Every part until the last; `between(part)` runs after each one.
async function parts(env, between = async () => {}) {
  const out = [];
  for (let cursor = ""; cursor !== null;) {
    const res = await get(env, cursor);
    assert.equal(res.status, 200, await res.clone().text());
    const data = await res.json();
    assert.equal(data.truncated, data.next !== null);
    assert.ok(!/secret|@/i.test(data.next || ""), data.next);
    out.push(data);
    assert.ok(out.length < 20, "the reading does not end");
    await between(out.length);
    cursor = data.next;
  }
  return out;
}
const records = (list) => list.flatMap((d) => d.records.map((r) => r.build.campaign.id));
const specs = (list) => list.flatMap((d) => d.specs.map((s) => s.campaign_id));
const down = (letter, from, to) => Array.from({ length: from - to + 1 }, (_, i) => `${letter}${from - i}`);

test("a large history is read completely, each entry once and newest first", async () => {
  const env = await hub();
  for (let n = 1; n <= 2 * MAX_ROWS + 5; n++) await record(env, n);
  for (let n = 1; n <= MAX_ROWS + 5; n++) await old(env, n);
  const list = await parts(env);
  assert.equal(list.length, 3);
  assert.deepEqual(records(list), down("r", 2 * MAX_ROWS + 5, 1));
  assert.deepEqual(specs(list), down("s", MAX_ROWS + 5, 1));
});

test("entries of one time, runs without a plan and an exact full part neither repeat nor go missing", async () => {
  const env = await hub();
  const at = minute(5);
  for (let n = 1; n <= MAX_ROWS + 3; n++) await record(env, n, { at });
  for (let n = 1; n <= MAX_ROWS + 3; n++) await old(env, n, { at, plan: n % 2 === 0 });
  const list = await parts(env);
  assert.equal(list.length, 2);
  assert.deepEqual(records(list).sort(), down("r", MAX_ROWS + 3, 1).sort());
  assert.deepEqual(specs(list).sort(), down("s", MAX_ROWS + 3, 1).filter((s) => Number(s.slice(1)) % 2 === 0).sort());

  const full = await hub();
  for (let n = 1; n <= MAX_ROWS; n++) await record(full, n);
  assert.deepEqual((await parts(full)).map((d) => [d.records.length, d.next]), [[MAX_ROWS, null]]);
});

test("parts are bounded by size too, and one oversized entry does not stop the reading", async () => {
  const env = await hub();
  const big = "x".repeat(MAX_CHARS / 2);
  for (let n = 1; n <= 3; n++) { await record(env, n, { note: big }); await old(env, n, { note: big }); }
  await record(env, 4, { note: big + big });
  const list = await parts(env);
  assert.deepEqual(list.map((d) => d.records.length), [1, 1, 1, 1]);
  assert.deepEqual([records(list), specs(list)], [["r4", "r3", "r2", "r1"], ["s3", "s2", "s1"]]);
});

test("an entry added between two parts causes neither a loss nor a double", async () => {
  const env = await hub();
  for (let n = 1; n <= MAX_ROWS + 5; n++) { await record(env, n); await old(env, n); }
  const list = await parts(env, async (read) => {
    if (read !== 1) return;
    await record(env, 9001, { at: minute(9001) });                        // a new campaign, above what was read
    await record(env, 9002, { at: minute(9002), campaign: "r2" });        // a newer record of one that is still to come
    await record(env, 9003, { at: minute(9003), campaign: "r600" });      // and of one already given
    await record(env, 9004, { at: minute(9004), campaign: "s2" });        // the first record of an older campaign
    await record(env, 9005, { at: minute(0) });                           // a late one, of an earlier time
    await old(env, 9006, { at: minute(9006).replace("Z", "+00:00") });
  });
  assert.equal(list.length, 2);
  assert.deepEqual(records(list), down("r", MAX_ROWS + 5, 1));
  assert.deepEqual(specs(list), down("s", MAX_ROWS + 5, 1));
  const again = await parts(env);                                         // the next reading has them all, once
  assert.equal(new Set(records(again)).size, records(again).length);
  for (const id of ["r9001", "r2", "r600", "s2", "r9005"]) assert.ok(records(again).includes(id), id);
  assert.ok(specs(again).includes("s9006") && !specs(again).includes("s2"));
});

test("without a cursor the answer is the same as before", async () => {
  const env = await hub();
  for (let n = 1; n <= MAX_ROWS + 5; n++) { await record(env, n); await old(env, n); }
  const data = await (await get(env)).json();
  assert.deepEqual(Object.keys(data), ["me", "records", "specs", "truncated"]);
  assert.deepEqual([data.records.length, data.specs.length, data.truncated], [MAX_ROWS, MAX_ROWS, true]);
  const { next, ...first } = await (await get(env, "")).json();
  assert.deepEqual(first, data);
  assert.equal(typeof next, "string");
});

test("a cursor that is not ours is refused", async () => {
  const env = await hub();
  for (const bad of ["x", "1|2", "1|a|b|c", "1|a|b|c|d", "1 OR 1|a|b|c|1", "-1|a|b|c|1", "1|a|b|c|1|2", `1|${"a".repeat(300)}|b|c|1`]) {
    assert.equal((await get(env, bad)).status, 400, bad);
  }
});
