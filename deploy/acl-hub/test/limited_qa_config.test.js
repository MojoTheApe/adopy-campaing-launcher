// Доступ к общей библиотеке для юзеров ACL (ACL-2914): GET /v1/limited-qa-config.
import { test } from "node:test";
import assert from "node:assert/strict";
import { FakeD1 } from "./fake-d1.js";
import { makeUserKey } from "../src/users.js";
import worker from "../src/index.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const OWNER = ["owner", "key", "y".repeat(20)].join("_");
const SECRET = ["user", "secret", "z".repeat(20)].join("_");
const PROD_TOKEN = ["lib", "token", "q".repeat(24)].join("_");
const REPO = "Org/team-lib";
const EMAIL = "buyer.one@example.com";

const makeEnv = async (extra = {}) => {
  const env = { DB: new FakeD1().applyMigrations(MIGRATIONS), OWNER_KEY: OWNER, USER_KEY_SECRET: SECRET,
    ALLOWED_EMAIL_DOMAINS: "example.com", ACM_PROD_TOKEN: PROD_TOKEN, LIBRARY_REPO: REPO, ACM_PROD_ENABLED: "true", ACM_PROD_REQUESTERS: JSON.stringify({version: 1, requesters: [{name: "Buyer One", requester_id: "buyer.one"}]}), ...extra };
  await env.DB.prepare("INSERT INTO users (email, role, created_at) VALUES (?, 'buyer', 'x')").bind(EMAIL).run();
  return env;
};
const keyFor = async (env, email = EMAIL, at = Math.floor(Date.now() / 1000)) => (await makeUserKey(env, email, at)).key;
const get = (env, key) => worker.fetch(new Request("https://hub/v1/limited-qa-config",
  { headers: key ? { Authorization: `Bearer ${key}` } : {} }), env);

test("limited-qa-config: valid user key gets PROD token and mapping, no-store", async () => {
  const env = await makeEnv();
  const res = await get(env, await keyFor(env));
  assert.equal(res.status, 200);
  assert.match(res.headers.get("cache-control"), /no-store/);
  assert.deepEqual(await res.json(), { version: 1, environment: "prod", enabled: true, token: PROD_TOKEN, requesters: [{name: "Buyer One", requester_id: "buyer.one"}] });
});

test("limited-qa-config: no key, bad key, expired key, owner key and unknown user get no token", async () => {
  const env = await makeEnv();
  const good = await keyFor(env);
  const cases = [
    null,
    "garbage",
    good.slice(0, -1) + (good.endsWith("0") ? "1" : "0"),                 // подпись испорчена
    await keyFor(env, EMAIL, Math.floor(Date.now() / 1000) - 40 * 86400),  // просрочен
    OWNER,                                                                  // ключ владельца — не ключ юзера
    await keyFor(env, "stranger@example.com"),                              // подписан, но юзера нет
  ];
  for (const k of cases) {
    const res = await get(env, k);
    assert.equal(res.status, 401);
    assert.ok(!(await res.text()).includes(PROD_TOKEN));
  }
});

test("limited-qa-config: disabled user is 403 and gets no token", async () => {
  const env = await makeEnv();
  const key = await keyFor(env);
  await env.DB.prepare("UPDATE users SET disabled = 1 WHERE email = ?").bind(EMAIL).run();
  const res = await get(env, key);
  assert.equal(res.status, 403);
  assert.ok(!(await res.text()).includes(PROD_TOKEN));
});

test("limited-qa-config: foreign domain is 403 (admin-created user outside ALLOWED_EMAIL_DOMAINS)", async () => {
  const env = await makeEnv();
  const other = "someone@other.org";
  await env.DB.prepare("INSERT INTO users (email, role, created_at) VALUES (?, 'buyer', 'x')").bind(other).run();
  const res = await get(env, await keyFor(env, other));
  assert.equal(res.status, 403);
  assert.ok(!(await res.text()).includes(PROD_TOKEN));
});

test("limited-qa-config: domain match ignores case and spaces in ALLOWED_EMAIL_DOMAINS", async () => {
  const env = await makeEnv({ ALLOWED_EMAIL_DOMAINS: " Other.org , Example.COM " });
  assert.equal((await get(env, await keyFor(env))).status, 200);
});

test("limited-qa-config: secret or mapping not set is a plain 503 without details", async () => {
  for (const extra of [{ ACM_PROD_TOKEN: "" }, { ACM_PROD_TOKEN: undefined }, { ACM_PROD_REQUESTERS: "{}" }]) {
    const env = await makeEnv(extra);
    const res = await get(env, await keyFor(env));
    assert.equal(res.status, 503);
    assert.deepEqual(await res.json(), { error: "not configured" });
  }
});

test("limited-qa-config: wrong method is not served; token never stored in D1 or logged", async () => {
  const env = await makeEnv();
  const key = await keyFor(env);
  const lines = [];
  const orig = { log: console.log, error: console.error, warn: console.warn, info: console.info };
  for (const k of Object.keys(orig)) console[k] = (...a) => lines.push(a.join(" "));
  try {
    const post = await worker.fetch(new Request("https://hub/v1/limited-qa-config",
      { method: "POST", headers: { Authorization: `Bearer ${key}` }, body: "{}" }), env);
    assert.equal(post.status, 404);
    assert.equal((await get(env, key)).status, 200);
    assert.equal((await get(env, "garbage")).status, 401);
  } finally { Object.assign(console, orig); }
  assert.ok(!lines.join("\n").includes(PROD_TOKEN));
  for (const table of ["users", "account_assignments", "events", "machines", "jobs", "runs"]) {
    const dump = JSON.stringify((await env.DB.prepare(`SELECT * FROM ${table}`).all()).results);
    assert.ok(!dump.includes(PROD_TOKEN), table);
  }
});


test("central config: absent rollout is 404; explicit false disables without token", async () => {
  const env = await makeEnv({ ACM_PROD_ENABLED: undefined });
  assert.equal((await get(env, await keyFor(env))).status, 404);
  env.ACM_PROD_ENABLED = "false";
  const res = await get(env, await keyFor(env));
  assert.deepEqual(await res.json(), {version: 1, environment: "prod", enabled: false});
});

test("central config: invalid mapping and invalid token never leak values", async () => {
  const invalid = [
    { ACM_PROD_REQUESTERS: JSON.stringify({version: 1, requesters: [{name: "Buyer", requester_id: "_invalid"}]}) },
    { ACM_PROD_ENABLED: "yes" }, { ACM_PROD_TOKEN: "short" },
    { ACM_PROD_TOKEN: PROD_TOKEN + "\n" }, { ACM_PROD_REQUESTERS: "broken" },
    { ACM_PROD_REQUESTERS: JSON.stringify({version: 1, requesters: []}) },
    { ACM_PROD_REQUESTERS: JSON.stringify({version: 1, requesters: [{name: "Buyer", requester_id: "Buyer"}]}) },
    { ACM_PROD_REQUESTERS: JSON.stringify({version: 1, requesters: [{name: "Buyer", requester_id: "id"}, {name: "buyer", requester_id: "id2"}]}) },
  ];
  for (const change of invalid) {
    const env = await makeEnv(change);
    const res = await get(env, await keyFor(env));
    assert.equal(res.status, 503);
    assert.equal(res.headers.get("cache-control"), "no-store");
    assert.deepEqual(await res.json(), {error: "not configured"});
  }
});

test("central config: rotation is read on next request without a client-specific write", async () => {
  const env = await makeEnv(); const key = await keyFor(env);
  assert.equal((await (await get(env, key)).json()).token, PROD_TOKEN);
  env.ACM_PROD_TOKEN = "rotated-" + "r".repeat(40);
  env.ACM_PROD_REQUESTERS = JSON.stringify({version: 1, requesters: [{name: "Another Buyer", requester_id: "buyer.two"}]});
  const next = await (await get(env, key)).json();
  assert.equal(next.token, env.ACM_PROD_TOKEN);
  assert.equal(next.requesters[0].requester_id, "buyer.two");
});
