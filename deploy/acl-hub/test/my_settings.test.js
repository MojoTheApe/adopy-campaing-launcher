// Скрытия и привязки юзера едут за ним (ACL-3040): GET/POST /v1/my-settings.
import { test } from "node:test";
import assert from "node:assert/strict";
import { FakeD1 } from "./fake-d1.js";
import { makeUserKey } from "../src/users.js";
import worker from "../src/index.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const SECRET = ["user", "secret", "z".repeat(20)].join("_");
const EMAIL = "buyer.one@example.com";
const OTHER = "buyer.two@example.com";

const makeEnv = async () => {
  const env = { DB: new FakeD1().applyMigrations(MIGRATIONS), OWNER_KEY: "o".repeat(24), USER_KEY_SECRET: SECRET };
  for (const e of [EMAIL, OTHER]) {
    await env.DB.prepare("INSERT INTO users (email, role, created_at) VALUES (?, 'buyer', 'x')").bind(e).run();
  }
  return env;
};
const keyFor = async (env, email = EMAIL) => (await makeUserKey(env, email, Math.floor(Date.now() / 1000))).key;
const call = (env, method, path, key, body, headers = {}) => worker.fetch(new Request(`https://hub${path}`, {
  method, headers: { ...(key ? { Authorization: `Bearer ${key}` } : {}), ...headers },
  body: body === undefined ? undefined : JSON.stringify(body) }), env);
const get = async (env, key) => (await call(env, "GET", "/v1/my-settings", key)).json();
const post = (env, key, body) => call(env, "POST", "/v1/my-settings", key, body);

test("GET: empty user gets empty lists and an ETag; same ETag gives 304; no key gives 401", async () => {
  const env = await makeEnv();
  const key = await keyFor(env);
  const res = await call(env, "GET", "/v1/my-settings", key);
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), { hidden: [], links: [] });
  const etag = res.headers.get("etag");
  assert.ok(etag);
  assert.equal((await call(env, "GET", "/v1/my-settings", key, undefined, { "If-None-Match": etag })).status, 304);
  assert.equal((await call(env, "GET", "/v1/my-settings", null)).status, 401);
  assert.equal((await call(env, "GET", "/v1/my-settings", "garbage")).status, 401);
});

test("POST writes hidden and links, GET shows them with hub time", async () => {
  const env = await makeEnv();
  const key = await keyFor(env);
  const res = await post(env, key, {
    hidden: [{ account_name: "KLD_BFL_B88", hidden: true }],
    links: [{ account_name: "KLD_BFL_B88", kind: "country", value: "CR" }],
  });
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), { ok: true, hidden: 1, links: 1 });
  const got = await get(env, key);
  assert.equal(got.hidden[0].account_name, "KLD_BFL_B88");
  assert.equal(got.hidden[0].hidden, 1);
  assert.match(got.hidden[0].updated_at, /^\d{4}-\d{2}-\d{2}T/);
  assert.deepEqual(got.links.map((l) => [l.account_name, l.kind, l.value, l.removed_at]),
    [["KLD_BFL_B88", "country", "CR", null]]);
});

test("POST is idempotent: the same batch twice leaves one row each", async () => {
  const env = await makeEnv();
  const key = await keyFor(env);
  const batch = { hidden: [{ account_name: "A1", hidden: true }], links: [{ account_name: "A1", kind: "country", value: "Peru" }] };
  assert.equal((await post(env, key, batch)).status, 200);
  assert.equal((await post(env, key, batch)).status, 200);
  const got = await get(env, key);
  assert.equal(got.hidden.length, 1);
  assert.equal(got.links.length, 1);
});

test("restore and unlink change the row, they do not erase it; a link can come back", async () => {
  const env = await makeEnv();
  const key = await keyFor(env);
  await post(env, key, { hidden: [{ account_name: "A1", hidden: true }], links: [{ account_name: "A1", kind: "country", value: "Peru" }] });
  await post(env, key, { hidden: [{ account_name: "A1", hidden: false }], links: [{ account_name: "A1", kind: "country", value: "Peru", removed: true }] });
  let got = await get(env, key);
  assert.equal(got.hidden[0].hidden, 0);
  assert.ok(got.links[0].removed_at);
  await post(env, key, { links: [{ account_name: "A1", kind: "country", value: "Peru" }] });
  got = await get(env, key);
  assert.equal(got.links.length, 1);
  assert.equal(got.links[0].removed_at, null);
});

test("names and values match without case", async () => {
  const env = await makeEnv();
  const key = await keyFor(env);
  await post(env, key, { hidden: [{ account_name: "facebookelf403", hidden: true }],
    links: [{ account_name: "FacebookElf403", kind: "country", value: "ecuador" }] });
  await post(env, key, { hidden: [{ account_name: "FacebookElf403", hidden: false }],
    links: [{ account_name: "facebookelf403", kind: "country", value: "Ecuador", removed: true }] });
  const got = await get(env, key);
  assert.equal(got.hidden.length, 1);
  assert.equal(got.hidden[0].hidden, 0);
  assert.equal(got.links.length, 1);
  assert.ok(got.links[0].removed_at);
});

test("a user sees only their own settings", async () => {
  const env = await makeEnv();
  await post(env, await keyFor(env), { hidden: [{ account_name: "A1", hidden: true }] });
  assert.deepEqual(await get(env, await keyFor(env, OTHER)), { hidden: [], links: [] });
});

test("bad input is 400 and writes nothing", async () => {
  const env = await makeEnv();
  const key = await keyFor(env);
  const bad = [
    { hidden: [{ account_name: "A1", hidden: true, proxy_user: "u" }] },
    { links: [{ account_name: "A1", kind: "country", value: "CR", tracking_link: "http://x" }] },
    { links: [{ account_name: "A1", kind: "proxy", value: "CR" }] },
    { hidden: [{ account_name: "  ", hidden: true }] },
    { hidden: [{ account_name: "A1" }] },
    { links: [{ account_name: "A1", kind: "country", value: "x".repeat(65) }] },
    { hidden: Array.from({ length: 2001 }, (_, i) => ({ account_name: `A${i}`, hidden: true })) },
    { hidden: "nope" },
    {},
  ];
  for (const body of bad) {
    assert.equal((await post(env, key, body)).status, 400, JSON.stringify(body).slice(0, 80));
  }
  assert.deepEqual(await get(env, key), { hidden: [], links: [] });
});

test("POST without a key or from a disabled user is 401", async () => {
  const env = await makeEnv();
  assert.equal((await post(env, null, { hidden: [{ account_name: "A1", hidden: true }] })).status, 401);
  const key = await keyFor(env);
  await env.DB.prepare("UPDATE users SET disabled = 1 WHERE email = ?").bind(EMAIL).run();
  assert.equal((await post(env, key, { hidden: [{ account_name: "A1", hidden: true }] })).status, 401);
  assert.equal((await call(env, "GET", "/v1/my-settings", key)).status, 401);
});
