// ACL-3250 (hierarchy T5): what a team lead sees of his watched buyers.
// GET /v1/team/overview — accounts by country with per-buyer counters from snapshots (T10);
// GET /v1/team/accounts?user_email= — one buyer, same shape; GET /v1/team/campaigns?user_email=&days= — latest runs.
import { test } from "node:test";
import assert from "node:assert/strict";
import { FakeD1 } from "./fake-d1.js";
import { makeUserKey } from "../src/users.js";
import worker from "../src/index.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const OWNER = ["owner", "key", "q".repeat(20)].join("_");
const SECRET = ["user", "secret", "w".repeat(20)].join("_");
const now = () => Math.floor(Date.now() / 1000);
const DAY_MS = 86400000;
const dayOf = (offset) => new Date(Date.now() + offset * DAY_MS).toISOString().slice(0, 10);
const TODAY = dayOf(0);

const ADMIN = "boss@example.com";
const LEAD = "lead.a@example.com";
const OTHER_LEAD = "lead.b@example.com";
const X = "buyer.x@example.com";
const Y = "buyer.y@example.com";
const Z = "buyer.z@example.com";
const W = "buyer.w@example.com";

const makeEnv = () => ({ DB: new FakeD1().applyMigrations(MIGRATIONS), OWNER_KEY: OWNER, USER_KEY_SECRET: SECRET });
const addUser = (env, email, role, name, disabled = 0) => env.DB.prepare(
  "INSERT INTO users (email, name, role, created_at, disabled) VALUES (?, ?, ?, 'x', ?)").bind(email, name, role, disabled).run();
const watch = (env, lead, buyer, removedAt = null) => env.DB.prepare(
  "INSERT INTO lead_watch (lead_email, buyer_email, added_by, added_at, removed_at) VALUES (?, ?, 'test', 'x', ?) "
  + "ON CONFLICT (lead_email, buyer_email) DO UPDATE SET removed_at = excluded.removed_at").bind(lead, buyer, removedAt).run();
const assign = (env, email, name, country = null, extra = {}) => env.DB.prepare(
  "INSERT INTO account_assignments (user_email, account_name, ad_account_id, country, profile_id, folder_id, "
  + "multilogin_instance, assigned_by, assigned_at, removed_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'test', ?, ?) "
  + "ON CONFLICT (user_email, account_name) DO UPDATE SET removed_at = excluded.removed_at, assigned_at = excluded.assigned_at")
  .bind(email, name, `act_${name}`, country, `prof-${name}`, `fold-${name}`, "inst-1", extra.at || "x", extra.removedAt ?? null).run();
const link = (env, email, name, value, removedAt = null) => env.DB.prepare(
  "INSERT INTO user_links (user_email, account_name, kind, value, updated_at, removed_at) VALUES (?, ?, 'country', ?, 'x', ?)")
  .bind(email, name, value, removedAt).run();
const hide = (env, email, name, hidden) => env.DB.prepare(
  "INSERT INTO user_hidden (user_email, account_name, hidden, updated_at) VALUES (?, ?, ?, 'x') "
  + "ON CONFLICT (user_email, account_name) DO UPDATE SET hidden = excluded.hidden").bind(email, name, hidden).run();
const snap = (env, name, day, state, spend = null, leads = null, ftd = null, writer = X) => env.DB.prepare(
  "INSERT INTO account_snapshots (account_name, day, state, state_reason, spend, leads, ftd, currency, user_email, at) "
  + "VALUES (?, ?, ?, ?, ?, ?, ?, 'USD', ?, ?) ON CONFLICT (account_name, day) DO UPDATE SET state = excluded.state, "
  + "spend = excluded.spend, leads = excluded.leads, ftd = excluded.ftd, at = excluded.at")
  .bind(name, day, state, state === "issue" ? "card declined" : null, spend, leads, ftd, writer, `${day}T10:00:00Z`).run();
const run = (env, id, account, campaign, finishedAt, outcome = "published") => env.DB.prepare(
  "INSERT INTO runs (run_id, account, campaign, finished_at, outcome, campaign_id, country) VALUES (?, ?, ?, ?, ?, ?, 'UA')")
  .bind(id, account, campaign, finishedAt, outcome, `c-${id}`).run();

const call = (env, path, key, headers = {}) => worker.fetch(new Request(`https://hub${path}`, {
  headers: { ...(key ? { Authorization: `Bearer ${key}` } : {}), ...headers } }), env);
const keyFor = async (env, email) => (await makeUserKey(env, email, now())).key;
const getJson = async (env, path, key) => {
  const res = await call(env, path, key);
  assert.equal(res.status, 200, `${path} → ${res.status} ${await res.clone().text()}`);
  return res.json();
};

// Company: admin, two leads, buyers X, Y, Z (Z is on the other lead's list only), W (watched, no accounts).
async function company() {
  const env = makeEnv();
  await addUser(env, ADMIN, "admin", "Boss");
  await addUser(env, LEAD, "team_lead", "Lead A");
  await addUser(env, OTHER_LEAD, "team_lead", "Lead B");
  await addUser(env, X, "buyer", "xavier");
  await addUser(env, Y, "buyer", "Yana");
  await addUser(env, Z, "buyer", "Zed");
  await addUser(env, W, "buyer", "Walt");
  for (const b of [X, Y, W]) await watch(env, LEAD, b);
  await watch(env, OTHER_LEAD, Z);
  const keys = {};
  for (const e of [ADMIN, LEAD, OTHER_LEAD, X, Z]) keys[e] = await keyFor(env, e);
  return { env, keys };
}
const buyerIn = (body, cc, email) => body.countries[cc]?.buyers.find((b) => b.buyer_email === email);

test("overview groups watched buyers by country; a buyer off the list never appears", async () => {
  const { env, keys } = await company();
  await assign(env, X, "X-UA-1", "UA");
  await assign(env, Y, "Y-UA-1", "UA");
  await assign(env, Y, "Y-PL-1", "PL");
  await assign(env, Z, "Z-UA-1", "UA");
  const body = await getJson(env, "/v1/team/overview", keys[LEAD]);
  assert.deepEqual(body.range, { from: TODAY, to: TODAY });
  assert.deepEqual(Object.keys(body.countries).sort(), ["PL", "UA"]);
  assert.deepEqual(body.countries.UA.buyers.map((b) => b.buyer_email), [X, Y]);
  assert.deepEqual(body.countries.PL.buyers.map((b) => b.buyer_email), [Y]);
  assert.ok(!JSON.stringify(body).includes(Z), "buyer Z is not on the lead's list");
  assert.ok(!JSON.stringify(body).includes("Z-UA-1"));
});

test("country rule: assignment country plus active country links; removed links ignored; no country → \"--\"", async () => {
  const { env, keys } = await company();
  await assign(env, X, "X-1", "UA");
  await link(env, X, "X-1", "pl");
  await link(env, X, "X-1", "DE", "2026-01-01T00:00:00Z");
  await assign(env, X, "X-2", null);
  await link(env, Y, "X-2", "IT");   // another user's link does not move X's account
  const body = await getJson(env, "/v1/team/overview", keys[LEAD]);
  assert.deepEqual(Object.keys(body.countries).sort(), ["--", "PL", "UA"]);
  assert.deepEqual(buyerIn(body, "UA", X).accounts.map((a) => a.account_name), ["X-1"]);
  assert.deepEqual(buyerIn(body, "PL", X).accounts.map((a) => a.account_name), ["X-1"]);
  assert.deepEqual(buyerIn(body, "--", X).accounts.map((a) => a.account_name), ["X-2"]);
  assert.equal(body.countries.DE, undefined);
  assert.equal(body.countries.IT, undefined);
});

test("counters: 2 active, 1 issue, 1 unknown; spend summed in range only; state from the latest snapshot", async () => {
  const { env, keys } = await company();
  for (const n of ["UA-a", "UA-b", "UA-c", "UA-d"]) await assign(env, X, n, "UA");
  await snap(env, "UA-a", dayOf(-2), "issue", 100, 1, 0);
  await snap(env, "UA-a", dayOf(-1), "active", 510, 5, 1);
  await snap(env, "UA-a", dayOf(-30), "active", 9999, 99, 9);   // outside the range
  await snap(env, "UA-b", dayOf(-1), "active", 350, 3, 0);
  await snap(env, "UA-c", dayOf(-1), "issue", null, null, null);
  const path = `/v1/team/overview?from=${dayOf(-1)}&to=${TODAY}`;
  const body = await getJson(env, path, keys[LEAD]);
  const x = buyerIn(body, "UA", X);
  assert.deepEqual(x.counters, { accounts: 4, active: 2, issue: 1, dead: 0, new: 0, unknown: 1, spend: 860, leads: 8, ftd: 1 });
  const a = x.accounts.find((r) => r.account_name === "UA-a");
  assert.deepEqual([a.state, a.spend, a.leads, a.ftd, a.snapshot_at], ["active", 510, 5, 1, `${dayOf(-1)}T10:00:00Z`]);
  const d = x.accounts.find((r) => r.account_name === "UA-d");
  assert.deepEqual([d.state, d.state_reason, d.spend, d.leads, d.ftd, d.snapshot_at], ["unknown", null, 0, 0, 0, null]);
  const c = x.accounts.find((r) => r.account_name === "UA-c");
  assert.deepEqual([c.state, c.state_reason], ["issue", "card declined"]);
  // A range of the day before: UA-a's latest snapshot up to that day is the issue one.
  const before = await getJson(env, `/v1/team/overview?from=${dayOf(-2)}&to=${dayOf(-2)}`, keys[LEAD]);
  const a2 = buyerIn(before, "UA", X).accounts.find((r) => r.account_name === "UA-a");
  assert.deepEqual([a2.state, a2.spend], ["issue", 100]);
  assert.deepEqual(Object.keys(a).sort(), ["account_name", "ad_account_id", "folder_id", "ftd", "leads",
    "multilogin_instance", "profile_id", "snapshot_at", "spend", "state", "state_reason"]);
});

test("totals of a country equal the sum of its buyers' counters", async () => {
  const { env, keys } = await company();
  await assign(env, X, "X-1", "UA"); await assign(env, X, "X-2", "UA");
  await assign(env, Y, "Y-1", "UA"); await assign(env, Y, "Y-2", "PL");
  await snap(env, "X-1", TODAY, "active", 10.25, 2, 1);
  await snap(env, "X-2", TODAY, "dead", 0, 0, 0);
  await snap(env, "Y-1", TODAY, "issue", 4.5, 1, 0);
  await snap(env, "Y-2", TODAY, "active", 70, 7, 2);
  const body = await getJson(env, "/v1/team/overview", keys[LEAD]);
  for (const cc of Object.keys(body.countries)) {
    const sum = {};
    for (const b of body.countries[cc].buyers) for (const [k, v] of Object.entries(b.counters)) sum[k] = (sum[k] || 0) + v;
    sum.spend = Math.round(sum.spend * 100) / 100;
    assert.deepEqual(body.countries[cc].totals, sum, cc);
  }
  assert.deepEqual(body.countries.UA.totals, { accounts: 3, active: 1, issue: 1, dead: 1, new: 0, unknown: 0, spend: 14.75, leads: 3, ftd: 1 });
});

test("a buyer with no accounts in a country is absent there and present in his other countries", async () => {
  const { env, keys } = await company();
  await assign(env, X, "X-UA", "UA");
  await assign(env, Y, "Y-DE", "DE");
  const body = await getJson(env, "/v1/team/overview", keys[LEAD]);
  assert.equal(buyerIn(body, "DE", X), undefined);
  assert.ok(buyerIn(body, "UA", X));
  assert.deepEqual(body.countries.DE.buyers.map((b) => b.buyer_email), [Y]);
});

test("a watched buyer with no accounts at all is in buyers and in no country; buyers carry initial and color_key", async () => {
  const { env, keys } = await company();
  await assign(env, X, "X-UA", "UA");
  const body = await getJson(env, "/v1/team/overview", keys[LEAD]);
  assert.deepEqual(body.buyers.map((b) => b.email), [W, X, Y]);   // Walt, xavier, Yana — by name, case-insensitive
  const w = body.buyers.find((b) => b.email === W);
  assert.deepEqual(Object.keys(w).sort(), ["color_key", "email", "initial", "name"]);
  assert.deepEqual([w.name, w.initial], ["Walt", "W"]);
  assert.equal(body.buyers.find((b) => b.email === X).initial, "X");
  assert.ok(Object.values(body.countries).every((c) => c.buyers.every((b) => b.buyer_email !== W)));
});

test("a hidden account is absent; hidden back to 0 brings it back", async () => {
  const { env, keys } = await company();
  await assign(env, X, "X-1", "UA"); await assign(env, X, "X-2", "UA");
  await hide(env, X, "x-2", 1);   // names compare without case
  let body = await getJson(env, "/v1/team/overview", keys[LEAD]);
  assert.deepEqual(buyerIn(body, "UA", X).accounts.map((a) => a.account_name), ["X-1"]);
  assert.equal(buyerIn(body, "UA", X).counters.accounts, 1);
  await hide(env, X, "x-2", 0);
  body = await getJson(env, "/v1/team/overview", keys[LEAD]);
  assert.deepEqual(buyerIn(body, "UA", X).accounts.map((a) => a.account_name), ["X-1", "X-2"]);
});

test("removed or released assignments are not listed", async () => {
  const { env, keys } = await company();
  await assign(env, X, "X-1", "UA");
  await assign(env, X, "X-old", "UA", { removedAt: "2026-01-01T00:00:00Z" });
  const body = await getJson(env, "/v1/team/overview", keys[LEAD]);
  assert.deepEqual(buyerIn(body, "UA", X).accounts.map((a) => a.account_name), ["X-1"]);
});

for (const [label, change] of [
  ["removed from the list", (env) => watch(env, LEAD, X, "2026-01-01T00:00:00Z")],
  ["disabled", (env) => env.DB.prepare("UPDATE users SET disabled = 1 WHERE email = ?").bind(X).run()],
]) {
  test(`a buyer ${label} is absent from the overview and the single-buyer endpoints are 403`, async () => {
    const { env, keys } = await company();
    await assign(env, X, "X-1", "UA");
    assert.equal((await call(env, `/v1/team/accounts?user_email=${X}`, keys[LEAD])).status, 200);
    await change(env);
    const body = await getJson(env, "/v1/team/overview", keys[LEAD]);
    assert.ok(!body.buyers.some((b) => b.email === X));
    assert.equal(body.countries.UA, undefined);
    for (const path of [`/v1/team/accounts?user_email=${X}`, `/v1/team/campaigns?user_email=${X}`]) {
      const res = await call(env, path, keys[LEAD]);
      assert.equal(res.status, 403, path);
      assert.deepEqual(await res.json(), { error: "not_on_your_list" });
    }
  });
}

test("sort is stable, color_key is the same across calls, ETag gives 304 and changes after a snapshot or assignment", async () => {
  const { env, keys } = await company();
  await assign(env, X, "b-acc", "UA"); await assign(env, X, "A-acc", "UA"); await assign(env, X, "c-acc", "UA");
  const res1 = await call(env, "/v1/team/overview", keys[LEAD]);
  const body1 = await res1.json();
  const etag = res1.headers.get("etag");
  assert.match(etag, /^"[0-9a-f]{32}"$/);
  assert.deepEqual(buyerIn(body1, "UA", X).accounts.map((a) => a.account_name), ["A-acc", "b-acc", "c-acc"]);
  const body2 = await getJson(env, "/v1/team/overview", keys[LEAD]);
  assert.deepEqual(body2, body1);
  assert.match(body1.buyers[0].color_key, /^[0-9a-f]{8}$/);
  const res304 = await call(env, "/v1/team/overview", keys[LEAD], { "If-None-Match": etag });
  assert.equal(res304.status, 304);
  assert.equal(res304.headers.get("etag"), etag);
  await snap(env, "A-acc", TODAY, "active", 5, 1, 0);
  const res3 = await call(env, "/v1/team/overview", keys[LEAD], { "If-None-Match": etag });
  assert.equal(res3.status, 200);
  const etag3 = res3.headers.get("etag");
  assert.notEqual(etag3, etag);
  await assign(env, Y, "Y-new", "UA");
  const res4 = await call(env, "/v1/team/overview", keys[LEAD], { "If-None-Match": etag3 });
  assert.equal(res4.status, 200);
  // The same buyer has the same color_key for another lead and through the single-buyer endpoint.
  await watch(env, OTHER_LEAD, X);
  const other = await getJson(env, "/v1/team/overview", keys[OTHER_LEAD]);
  assert.equal(other.buyers.find((b) => b.email === X).color_key, body1.buyers.find((b) => b.email === X).color_key);
});

test("single-buyer accounts endpoint has the overview shape for that buyer only", async () => {
  const { env, keys } = await company();
  await assign(env, X, "X-1", "UA"); await assign(env, Y, "Y-1", "UA");
  await snap(env, "X-1", TODAY, "active", 12, 1, 0);
  const one = await getJson(env, `/v1/team/accounts?user_email=${encodeURIComponent(X.toUpperCase())}`, keys[LEAD]);
  const all = await getJson(env, "/v1/team/overview", keys[LEAD]);
  assert.deepEqual(one.buyers, all.buyers.filter((b) => b.email === X));
  assert.deepEqual(one.countries.UA.buyers, [buyerIn(all, "UA", X)]);
  assert.deepEqual(one.countries.UA.totals, buyerIn(all, "UA", X).counters);
  assert.deepEqual(one.range, all.range);
});

test("campaigns: case-insensitive join, days window, latest run per campaign, only active unhidden accounts", async () => {
  const { env, keys } = await company();
  await assign(env, X, "Acc-One", "UA");
  await assign(env, X, "Acc-Two", "UA");
  await assign(env, X, "Acc-Old", "UA", { removedAt: "2026-01-01T00:00:00Z" });
  await assign(env, X, "Acc-Hid", "UA"); await hide(env, X, "Acc-Hid", 1);
  const iso = (d) => new Date(Date.now() - d * DAY_MS).toISOString();
  await run(env, "r1", "acc-one", "Camp A", iso(3), "failed");
  await run(env, "r2", "ACC-ONE", "Camp A", iso(1));
  await run(env, "r3", "Acc-One", "Camp B", iso(20));
  await run(env, "r4", "Acc-Two", "Camp C", iso(2));
  await run(env, "r5", "Acc-Old", "Camp D", iso(1));
  await run(env, "r6", "Acc-Hid", "Camp E", iso(1));
  await run(env, "r7", "Someone-Else", "Camp F", iso(1));
  const body = await getJson(env, `/v1/team/campaigns?user_email=${X}`, keys[LEAD]);
  assert.equal(body.days, 14);
  assert.deepEqual(body.campaigns.map((c) => [c.account_name, c.campaign, c.outcome]),
    [["Acc-One", "Camp A", "published"], ["Acc-Two", "Camp C", "published"]]);
  assert.equal(body.campaigns[0].campaign_id, "c-r2");
  const wide = await getJson(env, `/v1/team/campaigns?user_email=${X}&days=30`, keys[LEAD]);
  assert.deepEqual(wide.campaigns.map((c) => c.campaign), ["Camp A", "Camp C", "Camp B"]);
  for (const bad of ["0", "91", "abc", "1.5"]) {
    assert.equal((await call(env, `/v1/team/campaigns?user_email=${X}&days=${bad}`, keys[LEAD])).status, 400, bad);
  }
  assert.equal((await getJson(env, `/v1/team/campaigns?user_email=${X}&days=90`, keys[LEAD])).days, 90);
});

test("role matrix: admin any lead's list, lead his own, buyer 403, no key 401; no proxy or tracking keys", async () => {
  const { env, keys } = await company();
  await assign(env, X, "X-1", "UA"); await assign(env, Z, "Z-1", "UA");
  await snap(env, "X-1", TODAY, "active", 1, 1, 0);
  await run(env, "r1", "X-1", "Camp", new Date().toISOString());
  const forLead = await getJson(env, `/v1/team/overview?lead_email=${OTHER_LEAD}`, keys[LEAD]);   // a lead's lead_email is ignored
  assert.deepEqual(forLead.buyers.map((b) => b.email), [W, X, Y]);
  const adminB = await getJson(env, `/v1/team/overview?lead_email=${OTHER_LEAD}`, keys[ADMIN]);
  assert.deepEqual(adminB.buyers.map((b) => b.email), [Z]);
  const ownerA = await getJson(env, `/v1/team/overview?lead_email=${encodeURIComponent(LEAD.toUpperCase())}`, OWNER);
  assert.deepEqual(ownerA.buyers.map((b) => b.email), [W, X, Y]);
  assert.equal((await call(env, "/v1/team/overview", keys[ADMIN])).status, 400);   // admin must name the lead
  assert.equal((await call(env, `/v1/team/overview?lead_email=nobody@example.com`, keys[ADMIN])).status, 404);
  assert.equal((await call(env, `/v1/team/accounts?user_email=${Z}`, keys[ADMIN])).status, 200);
  assert.equal((await call(env, `/v1/team/campaigns?user_email=${Z}`, keys[ADMIN])).status, 200);
  assert.equal((await call(env, `/v1/team/accounts?user_email=${Z}`, keys[LEAD])).status, 403);
  // Even an admin gets 403 for a disabled buyer or a non-buyer (an admin is not a buyer to look at).
  await env.DB.prepare("UPDATE users SET disabled = 1 WHERE email = ?").bind(Z).run();
  assert.equal((await call(env, `/v1/team/accounts?user_email=${Z}`, keys[ADMIN])).status, 403);
  assert.equal((await call(env, `/v1/team/campaigns?user_email=${ADMIN}`, keys[ADMIN])).status, 403);
  await env.DB.prepare("UPDATE users SET disabled = 0 WHERE email = ?").bind(Z).run();
  for (const path of ["/v1/team/overview", `/v1/team/accounts?user_email=${X}`, `/v1/team/campaigns?user_email=${X}`]) {
    const asBuyer = await call(env, path, keys[X]);
    assert.equal(asBuyer.status, 403, path);
    assert.deepEqual(await asBuyer.json(), { error: "forbidden" });
    assert.equal((await call(env, path, null)).status, 401, path);
    assert.equal((await call(env, path, "not-a-key")).status, 401, path);
  }
  const texts = [JSON.stringify(forLead), JSON.stringify(await getJson(env, `/v1/team/accounts?user_email=${X}`, keys[LEAD])),
    JSON.stringify(await getJson(env, `/v1/team/campaigns?user_email=${X}`, keys[LEAD]))];
  for (const t of texts) {
    assert.doesNotMatch(t, /proxy|tracking/i);
    assert.ok(!/"(proxy_[a-z_]*|tracking_link|currency)"/.test(t), t);
  }
});

test("bad ranges are 400; a disabled lead is 401", async () => {
  const { env, keys } = await company();
  for (const q of [`from=${TODAY}`, `to=${TODAY}`, "from=2026-13-01&to=2026-13-02", `from=${TODAY}&to=${dayOf(-1)}`,
    `from=${dayOf(-200)}&to=${TODAY}`, "from=yesterday&to=today"]) {
    assert.equal((await call(env, `/v1/team/overview?${q}`, keys[LEAD])).status, 400, q);
  }
  assert.equal((await call(env, `/v1/team/accounts?user_email=not-an-email`, keys[LEAD])).status, 400);
  assert.equal((await call(env, "/v1/team/accounts", keys[LEAD])).status, 400);
  await env.DB.prepare("UPDATE users SET disabled = 1 WHERE email = ?").bind(LEAD).run();
  assert.equal((await call(env, "/v1/team/overview", keys[LEAD])).status, 401);
});

test("a D1 failure is a JSON 503, not a crash", async () => {
  const { env, keys } = await company();
  const lead = await env.DB.prepare("SELECT * FROM users WHERE email = ?").bind(LEAD).first();
  const realPrepare = env.DB.prepare.bind(env.DB);
  env.DB.prepare = (sql) => {
    if (/lead_watch/.test(sql) && !/SELECT \* FROM users/.test(sql)) throw new Error("D1 down");
    return realPrepare(sql);
  };
  const errors = [];
  const orig = console.error;
  console.error = (m) => errors.push(String(m));
  try {
    const res = await call(env, "/v1/team/overview", keys[LEAD]);
    assert.equal(res.status, 503);
    assert.deepEqual(await res.json(), { error: "unavailable" });
  } finally { console.error = orig; }
  assert.ok(lead && errors.some((m) => m.includes("team/overview") && m.includes("D1 down")), errors.join("\n"));
});

test("state from a snapshot before the range start: the old state with zero numbers in the range", async () => {
  const { env, keys } = await company();
  await assign(env, X, "UA-e", "UA");
  await snap(env, "UA-e", dayOf(-5), "dead", 999, 9, 1);
  const body = await getJson(env, `/v1/team/overview?from=${dayOf(-1)}&to=${TODAY}`, keys[LEAD]);
  const x = buyerIn(body, "UA", X);
  assert.deepEqual([x.accounts[0].state, x.accounts[0].snapshot_at, x.accounts[0].spend], ["dead", `${dayOf(-5)}T10:00:00Z`, 0]);
  assert.deepEqual([x.counters.dead, x.counters.unknown, x.counters.spend], [1, 0, 0]);
});

test("the same country from the assignment and links counts the account once; names and links compare without case", async () => {
  const { env, keys } = await company();
  await assign(env, X, "X-1", "UA");
  await link(env, X, "X-1", "ua");
  await link(env, X, "X-1", " UA ");
  await snap(env, "x-1", TODAY, "active", 100, 1, 0);   // the snapshot is written in another case
  const body = await getJson(env, "/v1/team/overview", keys[LEAD]);
  assert.deepEqual(Object.keys(body.countries), ["UA"]);
  const x = buyerIn(body, "UA", X);
  assert.deepEqual(x.accounts.map((a) => [a.account_name, a.state, a.spend]), [["X-1", "active", 100]]);
  assert.deepEqual([x.counters.accounts, x.counters.spend, body.countries.UA.totals.accounts], [1, 100, 1]);
});

test("another user hiding the same account name hides nothing for X", async () => {
  const { env, keys } = await company();
  await assign(env, X, "X-1", "UA");
  await hide(env, Y, "X-1", 1);
  await run(env, "r1", "X-1", "Camp", new Date(Date.now() - DAY_MS).toISOString());
  const body = await getJson(env, "/v1/team/overview", keys[LEAD]);
  assert.deepEqual(buyerIn(body, "UA", X).accounts.map((a) => a.account_name), ["X-1"]);
  const camps = await getJson(env, `/v1/team/campaigns?user_email=${X}`, keys[LEAD]);
  assert.deepEqual(camps.campaigns.map((c) => c.campaign), ["Camp"]);
});

test("watched set: an admin on the list is left out, a watched team lead is shown", async () => {
  const { env, keys } = await company();
  await watch(env, LEAD, ADMIN);
  await watch(env, LEAD, OTHER_LEAD);
  await assign(env, ADMIN, "Boss-1", "UA");
  await assign(env, OTHER_LEAD, "LeadB-1", "UA");
  const body = await getJson(env, "/v1/team/overview", keys[LEAD]);
  assert.ok(!body.buyers.some((b) => b.email === ADMIN));
  assert.ok(!JSON.stringify(body).includes("Boss-1"));
  assert.ok(body.buyers.some((b) => b.email === OTHER_LEAD));
  assert.ok(buyerIn(body, "UA", OTHER_LEAD));
});

test("campaigns skip runs with no campaign and flag a cut at 500", async () => {
  const { env, keys } = await company();
  await assign(env, X, "Acc-One", "UA");
  const t = (m) => new Date(Date.now() - m * 60000).toISOString();
  await env.DB.prepare("INSERT INTO runs (run_id, account, campaign, finished_at, outcome) VALUES ('n1', 'Acc-One', NULL, ?, 'failed')")
    .bind(t(1)).run();
  let body = await getJson(env, `/v1/team/campaigns?user_email=${X}`, keys[LEAD]);
  assert.deepEqual([body.campaigns.length, body.truncated], [0, false]);
  for (let i = 0; i < 501; i += 1) await run(env, `m${i}`, "Acc-One", `Camp ${i}`, t(i + 2));
  body = await getJson(env, `/v1/team/campaigns?user_email=${X}`, keys[LEAD]);
  assert.deepEqual([body.campaigns.length, body.truncated], [500, true]);
  assert.equal(body.campaigns[0].campaign, "Camp 0");
});

test("order: countries by code with \"--\" last; buyers inside a country in name order, not insert order", async () => {
  const { env, keys } = await company();
  await assign(env, Y, "Y-DE", "DE");
  await assign(env, X, "X-none", null);
  await assign(env, X, "X-AT", "AT");
  await assign(env, Y, "Y-UA", "UA");
  await assign(env, X, "X-UA", "UA");
  const body = await getJson(env, "/v1/team/overview", keys[LEAD]);
  assert.deepEqual(Object.keys(body.countries), ["AT", "DE", "UA", "--"]);
  assert.deepEqual(body.countries.UA.buyers.map((b) => b.buyer_email), [X, Y]);
});

test("single-buyer accounts: ETag 304 until a new snapshot; a bad range is 400", async () => {
  const { env, keys } = await company();
  await assign(env, X, "X-1", "UA");
  const path = `/v1/team/accounts?user_email=${X}`;
  const res = await call(env, path, keys[LEAD]);
  const etag = res.headers.get("etag");
  assert.match(etag, /^"[0-9a-f]{32}"$/);
  assert.equal(res.headers.get("cache-control"), "private, no-cache");
  assert.equal((await call(env, path, keys[LEAD], { "If-None-Match": etag })).status, 304);
  await snap(env, "X-1", TODAY, "active", 3, 1, 0);
  assert.equal((await call(env, path, keys[LEAD], { "If-None-Match": etag })).status, 200);
  assert.equal((await call(env, `${path}&from=${TODAY}`, keys[LEAD])).status, 400);
});

test("an unexpected snapshot state counts as unknown; a buyer with no name falls back to the email", async () => {
  const { env, keys } = await company();
  await env.DB.prepare("UPDATE users SET name = '  ' WHERE email = ?").bind(X).run();
  await env.DB.prepare("UPDATE users SET name = NULL WHERE email = ?").bind(Y).run();
  await assign(env, X, "X-1", "UA");
  await snap(env, "X-1", TODAY, "blocked", 5, 1, 0);
  const body = await getJson(env, "/v1/team/overview", keys[LEAD]);
  const x = buyerIn(body, "UA", X);
  assert.deepEqual([x.counters.accounts, x.counters.unknown, x.counters.spend], [1, 1, 5]);
  assert.ok(!JSON.stringify(body).includes("NaN"));
  const card = (e) => body.buyers.find((b) => b.email === e);
  assert.deepEqual([card(X).name, card(X).initial], [X, "B"]);
  assert.deepEqual([card(Y).name, card(Y).initial], [Y, "B"]);
});
