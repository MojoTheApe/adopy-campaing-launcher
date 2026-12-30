// ACL-3601: POST /v1/my-accounts/remove and the one-time conversion of old "hidden" marks.
import { test } from "node:test";
import assert from "node:assert/strict";
import { FakeD1 } from "./fake-d1.js";
import { makeUserKey } from "../src/users.js";
import worker from "../src/index.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const SECRET = ["user", "secret", "z".repeat(20)].join("_");
const OWNER = "o".repeat(24);
const ONE = "buyer.one@example.com";
const TWO = "buyer.two@example.com";

const makeEnv = async () => {
  const env = { DB: new FakeD1().applyMigrations(MIGRATIONS), OWNER_KEY: OWNER, USER_KEY_SECRET: SECRET };
  for (const e of [ONE, TWO]) {
    await env.DB.prepare("INSERT INTO users (email, role, created_at) VALUES (?, 'buyer', 'x')").bind(e).run();
  }
  return env;
};
const keyFor = async (env, email = ONE) => (await makeUserKey(env, email, Math.floor(Date.now() / 1000))).key;
const post = (env, path, key, body) => worker.fetch(new Request(`https://hub${path}`, {
  method: "POST", headers: key ? { Authorization: `Bearer ${key}` } : {}, body: JSON.stringify(body) }), env);
const remove = async (env, email, names) => post(env, "/v1/my-accounts/remove", await keyFor(env, email), { account_names: names });
const assign = (env, email, name) => env.DB.prepare(
  "INSERT INTO account_assignments (user_email, account_name, profile_id, country, assigned_by, assigned_at) "
  + "VALUES (?, ?, ?, 'CR', 'test', '2026-01-01T00:00:00Z')").bind(email, name, `prof-${name}`).run();
const link = (env, email, name, value) => env.DB.prepare(
  "INSERT INTO user_links (user_email, account_name, kind, value, updated_at) VALUES (?, ?, 'country', ?, 'x')")
  .bind(email, name, value).run();
const mark = (env, email, name, hidden = 1) => env.DB.prepare(
  "INSERT INTO user_hidden (user_email, account_name, hidden, updated_at) VALUES (?, ?, ?, 'x')").bind(email, name, hidden).run();
const active = async (env, email) => (await env.DB.prepare(
  "SELECT account_name FROM account_assignments WHERE user_email = ? AND removed_at IS NULL ORDER BY account_name")
  .bind(email).all()).results.map((r) => r.account_name);
const countries = async (env, email) => (await env.DB.prepare(
  "SELECT account_name, value FROM user_links WHERE user_email = ? AND removed_at IS NULL ORDER BY account_name, value")
  .bind(email).all()).results.map((r) => `${r.account_name}:${r.value}`);
const log = async (env) => (await env.DB.prepare("SELECT actor_email, action, user_email, account_name FROM assignment_log ORDER BY id")
  .all()).results.map((r) => ({ ...r }));

async function company() {
  const env = await makeEnv();
  for (const e of [ONE, TWO]) {
    await assign(env, e, "Acc A");
    await assign(env, e, "Acc B");
    await link(env, e, "Acc A", "CR");
    await link(env, e, "Acc B", "PE");
  }
  return env;
}

test("remove: own assignment goes softly with its countries and is logged; nobody else changes", async () => {
  const env = await company();
  const res = await remove(env, ONE, ["acc a"]);
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), { ok: true, removed: ["Acc A"] });
  assert.deepEqual(await active(env, ONE), ["Acc B"]);
  assert.deepEqual(await countries(env, ONE), ["Acc B:PE"]);
  assert.deepEqual(await active(env, TWO), ["Acc A", "Acc B"]);
  assert.deepEqual(await countries(env, TWO), ["Acc A:CR", "Acc B:PE"]);
  assert.equal((await env.DB.prepare("SELECT count(*) AS n FROM account_assignments").first()).n, 4);   // the row stays
  assert.deepEqual(await log(env), [{ actor_email: ONE, action: "remove", user_email: ONE, account_name: "Acc A" }]);
  assert.deepEqual(await (await remove(env, ONE, ["Acc A"])).json(), { ok: true, removed: [] });
  assert.equal((await log(env)).length, 1);
});

test("remove: the list from the Hub says removed, and adding by name brings the same connection back", async () => {
  const env = await company();
  await env.DB.prepare("DELETE FROM account_assignments WHERE user_email = ? AND account_name = 'Acc A'").bind(TWO).run();
  await remove(env, ONE, ["Acc A"]);
  const key = await keyFor(env);
  const add = await post(env, "/v1/my-accounts/add", key, { rows: [{ account_name: "Acc A" }] });
  assert.equal((await add.json()).added, 1);
  const row = await env.DB.prepare("SELECT * FROM account_assignments WHERE user_email = ? AND account_name = 'Acc A'").bind(ONE).first();
  assert.deepEqual([row.removed_at, row.profile_id, row.country], [null, "prof-Acc A", "CR"]);
});

test("remove: needs a key and a list of names, nothing else", async () => {
  const env = await company();
  assert.equal((await post(env, "/v1/my-accounts/remove", null, { account_names: ["Acc A"] })).status, 401);
  const key = await keyFor(env);
  for (const body of [{}, { account_names: [] }, { account_names: "Acc A" }, { account_names: [1] },
    { account_names: ["Acc A"], user_email: TWO }]) {
    assert.equal((await post(env, "/v1/my-accounts/remove", key, body)).status, 400, JSON.stringify(body));
  }
  assert.deepEqual(await active(env, ONE), ["Acc A", "Acc B"]);
});

test("a mark of an older app neither removes nor restores an assignment", async () => {
  const env = await company();
  await remove(env, ONE, ["Acc A"]);
  const key = await keyFor(env);
  for (const [name, hidden] of [["Acc A", false], ["Acc B", true]]) {
    assert.equal((await post(env, "/v1/my-settings", key, { hidden: [{ account_name: name, hidden }] })).status, 200);
  }
  assert.deepEqual(await active(env, ONE), ["Acc B"]);
  assert.deepEqual(await active(env, TWO), ["Acc A", "Acc B"]);
});

const convert = (env, mode, key = OWNER) => post(env, "/api/hidden-conversion", key, { mode });

test("conversion: dry run counts per person and writes nothing", async () => {
  const env = await company();
  await mark(env, ONE, "acc a");
  await mark(env, ONE, "Not assigned");
  await mark(env, TWO, "Acc B", 0);
  const body = await (await convert(env, "dry_run")).json();
  assert.deepEqual(body.people, [{ user_email: ONE, marks: 2, accounts: 1, countries: 1 }]);
  assert.equal(body.state, null);
  assert.deepEqual(await active(env, ONE), ["Acc A", "Acc B"]);
  assert.deepEqual(await log(env), []);
});

test("conversion: applies once, only to the marked person, and rolls back", async () => {
  const env = await company();
  await mark(env, ONE, "acc a");
  const done = await (await convert(env, "apply")).json();
  assert.deepEqual([done.accounts, done.countries], [1, 1]);
  assert.deepEqual(await active(env, ONE), ["Acc B"]);
  assert.deepEqual(await countries(env, ONE), ["Acc B:PE"]);
  assert.deepEqual(await active(env, TWO), ["Acc A", "Acc B"]);
  assert.equal((await convert(env, "apply")).status, 409);
  const back = await (await convert(env, "rollback")).json();
  assert.deepEqual([back.accounts, back.countries], [1, 1]);
  assert.deepEqual(await active(env, ONE), ["Acc A", "Acc B"]);
  assert.deepEqual(await countries(env, ONE), ["Acc A:CR", "Acc B:PE"]);
  assert.deepEqual((await log(env)).map((r) => r.action), ["remove", "add"]);
  assert.equal((await convert(env, "rollback")).status, 409);
});

test("conversion: a rollback leaves what somebody else changed since", async () => {
  const env = await company();
  await env.DB.prepare("DELETE FROM account_assignments WHERE user_email = ? AND account_name = 'Acc A'").bind(TWO).run();
  await mark(env, ONE, "Acc A");
  await convert(env, "apply");
  await env.DB.prepare("INSERT INTO account_assignments (user_email, account_name, assigned_by, assigned_at) "
    + "VALUES (?, 'Acc A', 'test', '2099-01-01T00:00:00Z')").bind(TWO).run();
  assert.equal((await (await convert(env, "rollback")).json()).accounts, 0);
  assert.deepEqual(await active(env, ONE), ["Acc B"]);
});

test("conversion: only the owner key", async () => {
  const env = await company();
  assert.equal((await convert(env, "dry_run", await keyFor(env))).status, 401);
  assert.equal((await convert(env, "apply", null)).status, 401);
  assert.equal((await convert(env, "nonsense")).status, 400);
});
