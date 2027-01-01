// ACL-3559: записи, собранные из Meta: принимаются только от держателя аккаунта, принадлежат байеру, ACM всегда главнее.
import { test } from "node:test";
import assert from "node:assert/strict";
import { FakeD1 } from "./fake-d1.js";
import { makeUserKey } from "../src/users.js";
import worker from "../src/index.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const SECRET = ["user", "secret", "s".repeat(20)].join("_");
const BUYER = "buyer.one@example.com";
const LEAD = "lead.one@example.com";
const OTHER = "buyer.two@example.com";
const ID = (n) => `00000000-0000-5000-8000-${String(n).padStart(12, "0")}`;

const assign = (env, email, account, act, at) => env.DB.prepare(
  "INSERT INTO account_assignments (user_email, account_name, ad_account_id, assigned_by, assigned_at) VALUES (?, ?, ?, 'owner', ?)")
  .bind(email, account, act, at).run();
const makeEnv = async () => {
  const env = { DB: new FakeD1().applyMigrations(MIGRATIONS), OWNER_KEY: "o".repeat(24), USER_KEY_SECRET: SECRET };
  for (const [e, role] of [[BUYER, "buyer"], [LEAD, "team_lead"], [OTHER, "buyer"]]) {
    await env.DB.prepare("INSERT INTO users (email, role, created_at) VALUES (?, ?, 'x')").bind(e, role).run();
  }
  for (const e of [LEAD, BUYER]) {
    await assign(env, e, "UA-1", "1", e === LEAD ? "2026-01-01" : "2026-02-01");
  }
  await assign(env, OTHER, "UA-2", "act_2", "2026-01-01");
  await assign(env, OTHER, "UA-3", null, "2026-01-01");
  return env;
};
const call = async (env, email, path, body) => {
  const key = (await makeUserKey(env, email, Math.floor(Date.now() / 1000))).key;
  const res = await worker.fetch(new Request(`https://hub${path}`, {
    method: body ? "POST" : "GET", headers: { Authorization: `Bearer ${key}` }, body: body && JSON.stringify(body) }), env);
  return [res.status, await res.json()];
};
const record = (n, extra = {}) => ({
  schema_version: 1, build_id: ID(n), published_at: "2026-12-01T10:00:00Z", app: "desktop", account_name: "UA-1",
  ad_account_id: "act_1", country: "MX", asset: "", partial: false,
  campaign: { id: "1001", name: "Hand made", base_name: "Hand made" },
  ad_sets: [{ id: "21", name: "S1", budget: { type: "daily", amount: 5 }, ads: [{ id: "31" }] }], ...extra });
const collected = (n, extra = {}) =>
  record(n, { source: "meta", read_at: `2026-12-2${n}T10:00:00Z`, missing_fields: ["page"], ...extra });
const history = "/v1/build-history?country=MX&from=2026-10-30&to=2026-12-31";
const listed = async (env) => (await call(env, OTHER, "/v1/builds?campaign_id=1001"))[1].builds;

test("a collected record is taken only from a holder of the account and belongs to its buyer", async () => {
  const env = await makeEnv();
  const [status, body] = await call(env, OTHER, "/v1/builds", collected(1, { person: BUYER }));
  assert.deepEqual([status, body.error], [409, "not_your_account"]);
  assert.deepEqual(await call(env, LEAD, "/v1/builds", collected(1)), [200, { ok: true, stored: true }]);
  assert.equal((await env.DB.prepare("SELECT user_email FROM build_records").first()).user_email, BUYER);
  const [bad] = await call(env, LEAD, "/v1/builds", collected(2, { source: "other" }));
  assert.equal(bad, 400);
  const [, { builds }] = await call(env, OTHER, "/v1/builds?campaign_id=1001");
  assert.deepEqual([builds[0].source, builds[0].person], ["meta", BUYER]);
});

test("the record is bound to the ad account of the assignment", async () => {
  const env = await makeEnv();
  const forged = (extra) => call(env, OTHER, "/v1/builds", collected(3, { account_name: "UA-2", ...extra }));
  assert.equal((await forged({ ad_account_id: "act_1" }))[0], 409);
  assert.equal((await forged({ account_name: "UA-3", ad_account_id: "act_3" }))[0], 409);     // no number to check
  assert.equal((await call(env, OTHER, "/v1/builds/saved?account=UA-2&act=act_1&ids=1001"))[1].holds, false);
  assert.equal(await (await env.DB.prepare("SELECT COUNT(*) AS n FROM build_records").first()).n, 0);
});

test("a read time ahead of the Hub is cut, and another ad account neither blocks nor replaces", async () => {
  const env = await makeEnv();
  const forged = collected(3, { account_name: "UA-2", ad_account_id: "act_2", read_at: "2099-01-01T00:00:00Z" });
  assert.equal((await call(env, OTHER, "/v1/builds", forged))[0], 200);                 // a claim sent first
  assert.equal((await call(env, BUYER, "/v1/builds", collected(1, { read_at: "2099-01-01T00:00:00Z" })))[0], 200);
  const [, data] = await call(env, OTHER, history);
  assert.ok(data.records.every((r) => Date.parse(r.build.read_at) <= Date.now()));
  assert.deepEqual((await listed(env)).map((b) => b.build_id).sort(), [ID(1), ID(3)]);
});

test("an older read that waited in an outbox does not replace a newer one", async () => {
  const env = await makeEnv();
  await call(env, BUYER, "/v1/builds", collected(2, { read_at: "2026-12-20T00:00:00Z" }));
  await call(env, LEAD, "/v1/builds", collected(1, { read_at: "2026-12-10T00:00:00Z" }));
  assert.deepEqual((await listed(env)).map((b) => b.build_id), [ID(2)]);
});

test("the later read replaces the earlier one, in the list and in the history", async () => {
  const env = await makeEnv();
  await call(env, BUYER, "/v1/builds", collected(2));
  await call(env, BUYER, "/v1/builds", collected(1));          // an older one that waited in an outbox
  assert.deepEqual((await listed(env)).map((b) => b.build_id), [ID(2)]);
  const [, data] = await call(env, OTHER, history);
  assert.deepEqual(data.records.map((r) => r.build.build_id), [ID(2)]);
  assert.deepEqual([data.records[0].build.source, data.records[0].build.missing_fields], ["meta", ["page"]]);
});

test("an ACM record wins whenever it arrives and the campaign appears once", async () => {
  for (const order of [[collected(1), record(9)], [record(9), collected(1)]]) {
    const env = await makeEnv();
    for (const r of order) await call(env, BUYER, "/v1/builds", r);
    assert.deepEqual((await listed(env)).map((b) => [b.build_id, b.source]), [[ID(9), undefined]]);
    const [, data] = await call(env, OTHER, history);
    assert.deepEqual(data.records.map((r) => r.build.build_id), [ID(9)]);
  }
});

test("before reading Meta a client learns whether the account is its own and what ACM already saved", async () => {
  const env = await makeEnv();
  await call(env, BUYER, "/v1/builds", record(9));
  await call(env, BUYER, "/v1/builds", collected(1, { campaign: { id: "1002", name: "x", base_name: "x" } }));
  assert.deepEqual(await call(env, BUYER, "/v1/builds/saved?account=ua-1&act=act_1&ids=1001,1002,zzz"),
    [200, { holds: true, saved: ["1001"] }]);
  assert.equal((await call(env, OTHER, "/v1/builds/saved?account=UA-1&act=act_1&ids=1001"))[1].holds, false);
  assert.equal((await call(env, BUYER, "/v1/builds/saved?account=UA-1&act=act_1"))[0], 400);
});

test("a collected record does not hide the publish plan of a campaign ACM published", async () => {
  const env = await makeEnv();
  await env.DB.prepare("INSERT INTO runs (run_id, campaign_id, country, finished_at, job_id, campaign) "
    + "VALUES ('r1', '1001', 'MX', '2026-12-01T10:00:00.000Z', 'j1', 'Hand made')").run();
  await env.DB.prepare("INSERT INTO events (event_id, type, ts, job_id, campaign, received_at, payload) VALUES ('e1', 'publish.spec', 'x', 'j1', 'Hand made', 'x', '{}')").run();
  await call(env, BUYER, "/v1/builds", collected(1));
  const [, data] = await call(env, OTHER, history);
  assert.equal(data.specs.length, 1);
});

test("the first day of a collected record is taken from its own ad account only", async () => {
  const env = await makeEnv();
  await call(env, OTHER, "/v1/builds", collected(3, { account_name: "UA-2", ad_account_id: "act_2", published_at: "2026-11-01T10:00:00Z" }));
  await call(env, BUYER, "/v1/builds", collected(1, { published_at: "2026-12-05T10:00:00Z" }));
  const [, data] = await call(env, OTHER, history);
  const first = new Map(data.records.map((r) => [r.build.build_id, r.first_published_at]));
  assert.equal(first.get(ID(1)), "2026-12-05T10:00:00.000Z");
});
