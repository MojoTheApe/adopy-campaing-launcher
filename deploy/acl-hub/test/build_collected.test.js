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

const makeEnv = async () => {
  const env = { DB: new FakeD1().applyMigrations(MIGRATIONS), OWNER_KEY: "o".repeat(24), USER_KEY_SECRET: SECRET };
  for (const [e, role] of [[BUYER, "buyer"], [LEAD, "team_lead"], [OTHER, "buyer"]]) {
    await env.DB.prepare("INSERT INTO users (email, role, created_at) VALUES (?, ?, 'x')").bind(e, role).run();
  }
  for (const e of [LEAD, BUYER]) {
    await env.DB.prepare("INSERT INTO account_assignments (user_email, account_name, assigned_by, assigned_at) "
      + "VALUES (?, 'UA-1', 'owner', ?)").bind(e, e === LEAD ? "2026-01-01" : "2026-02-01").run();
  }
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
  assert.deepEqual(await call(env, BUYER, "/v1/builds/saved?account=ua-1&ids=1001,1002,zzz"),
    [200, { holds: true, saved: ["1001"] }]);
  assert.equal((await call(env, OTHER, "/v1/builds/saved?account=UA-1&ids=1001"))[1].holds, false);
  assert.equal((await call(env, BUYER, "/v1/builds/saved?account=UA-1"))[0], 400);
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
