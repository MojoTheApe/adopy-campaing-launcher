// Записи опубликованных кампаний (ACL-3532): POST /v1/builds пишет один раз, GET /v1/builds и /v1/builds/<id> читают все.
import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, copyFileSync, readdirSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { FakeD1 } from "./fake-d1.js";
import { makeUserKey } from "../src/users.js";
import { MAX_BYTES, MAX_PAGE } from "../src/builds.js";
import { cutLinks } from "../src/build_fields.js";
import worker from "../src/index.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const SECRET = ["user", "secret", "s".repeat(20)].join("_");
const A = "buyer.one@example.com";
const B = "buyer.two@example.com";
const ID = (n) => `00000000-0000-5000-8000-${String(n).padStart(12, "0")}`;

const makeEnv = async () => {
  const env = { DB: new FakeD1().applyMigrations(MIGRATIONS), OWNER_KEY: "o".repeat(24), USER_KEY_SECRET: SECRET };
  for (const e of [A, B]) await env.DB.prepare("INSERT INTO users (email, role, created_at) VALUES (?, 'buyer', 'x')").bind(e).run();
  return env;
};
const keyFor = async (env, email) => (await makeUserKey(env, email, Math.floor(Date.now() / 1000))).key;
const auth = (key) => (key ? { Authorization: `Bearer ${key}` } : {});
const post = (env, key, body) => worker.fetch(new Request("https://hub/v1/builds", {
  method: "POST", headers: auth(key), body: typeof body === "string" ? body : JSON.stringify(body) }), env);
const get = (env, key, tail = "") => worker.fetch(new Request(`https://hub/v1/builds${tail}`, { headers: auth(key) }), env);
const build = (n, extra = {}) => ({
  schema_version: 1, build_id: ID(n), published_at: `2026-12-${String(n).padStart(2, "0")}T10:00:00Z`,
  acm_version: "v1", app: "desktop", account_name: "UA-1", ad_account_id: "act_1", country: "MX", asset: "NVDA",
  partial: false, campaign: { id: String(1000 + n), name: `MX NVDA ${n} copy 2`, base_name: `MX NVDA ${n}` },
  ad_sets: [{ id: "21", name: "S1", ads: [{ id: "31", headlines: ["Текст 100% & more"] }] }], ...extra });
const count = async (env) => (await env.DB.prepare("SELECT COUNT(*) AS n FROM build_records").first()).n;

test("a build is stored with the person of the key, whatever the body says", async () => {
  const env = await makeEnv();
  const res = await post(env, await keyFor(env, A), build(1, { user_email: B, person: B, buyer: B }));
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), { ok: true, stored: true });
  const row = await env.DB.prepare("SELECT * FROM build_records").first();
  assert.equal(row.user_email, A);
  assert.ok(!row.record.includes(B));
  assert.equal(row.campaign_id, "1001");
  assert.match(row.received_at, /^\d{4}-\d{2}-\d{2}T/);
});

test("the same build sent again is not a second row and does not change the first", async () => {
  const env = await makeEnv();
  const key = await keyFor(env, A);
  await post(env, key, build(1));
  const res = await post(env, key, build(1, { country: "PE" }));
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), { ok: true, stored: false });
  assert.equal(await count(env), 1);
  assert.equal((await env.DB.prepare("SELECT country FROM build_records").first()).country, "MX");
});

test("writing and reading need an active person", async () => {
  const env = await makeEnv();
  const key = await keyFor(env, A);
  await post(env, key, build(1));
  for (const k of [null, "bad", `${A}.1999999999.${"a".repeat(64)}`]) {
    assert.equal((await post(env, k, build(2))).status, 401);
    assert.equal((await get(env, k)).status, 401);
    assert.equal((await get(env, k, `/${ID(1)}`)).status, 401);
  }
  await env.DB.prepare("UPDATE users SET disabled = 1 WHERE email = ?").bind(A).run();
  assert.equal((await get(env, key)).status, 401);
  assert.equal((await post(env, key, build(2))).status, 401);
  assert.equal(await count(env), 1);
});

test("any signed-in person reads the builds of all buyers", async () => {
  const env = await makeEnv();
  await post(env, await keyFor(env, A), build(1));
  await post(env, await keyFor(env, B), build(2));
  const res = await get(env, await keyFor(env, B));
  assert.equal(res.headers.get("cache-control"), "no-store");
  const { builds, next } = await res.json();
  assert.equal(next, null);
  assert.deepEqual(builds.map((b) => [b.build_id, b.person]), [[ID(2), B], [ID(1), A]]);
  assert.deepEqual(builds[1], { build_id: ID(1), person: A, campaign_id: "1001", campaign_name: "MX NVDA 1 copy 2",
    base_name: "MX NVDA 1", account_name: "UA-1", ad_account_id: "act_1", country: "MX", asset: "NVDA", app: "desktop",
    partial: false, published_at: "2026-12-01T10:00:00.000Z", schema_version: 1 });
  const one = await get(env, await keyFor(env, B), `/${ID(1)}`);
  const body = await one.json();
  assert.equal(body.person, A);
  assert.deepEqual(body.build, build(1));
  assert.equal((await get(env, await keyFor(env, B), `/${ID(9)}`)).status, 404);
  assert.equal((await get(env, await keyFor(env, B), "/nonsense")).status, 404);
});

test("filters by country, asset and dates; pages go through every build once", async () => {
  const env = await makeEnv();
  const key = await keyFor(env, A);
  for (let i = 1; i <= 5; i++) await post(env, key, build(i));
  await post(env, key, build(6, { country: "PE", asset: "Gold", published_at: "2026-12-05T10:00:00Z" }));
  const ids = async (q) => (await (await get(env, key, q)).json()).builds.map((b) => b.build_id);
  assert.deepEqual(await ids("?country=pe"), [ID(6)]);
  assert.deepEqual(await ids("?asset=gold"), [ID(6)]);
  assert.deepEqual(await ids("?country=MX&from=2026-12-02&to=2026-12-03"), [ID(3), ID(2)]);
  const seen = [];
  let next = "";
  for (let i = 0; i < 10; i++) {
    const page = await (await get(env, key, `?limit=2${next ? `&cursor=${encodeURIComponent(next)}` : ""}`)).json();
    seen.push(...page.builds.map((b) => b.build_id));
    next = page.next;
    if (!next) break;
  }
  assert.deepEqual(seen, [ID(6), ID(5), ID(4), ID(3), ID(2), ID(1)]);
  for (const q of ["?from=yesterday", "?to=2026-02-30", "?limit=0", `?limit=${MAX_PAGE + 1}`, "?limit=x", "?cursor=zz"]) {
    assert.equal((await get(env, key, q)).status, 400, q);
  }
});

test("a partial build completed later: the list shows the campaign once, with its latest record", async () => {
  const env = await makeEnv();
  const key = await keyFor(env, A);
  const campaign = { id: "777", name: "X", base_name: "X" };
  await post(env, key, build(1, { campaign, partial: true }));
  await post(env, key, build(2, { campaign }));
  const { builds } = await (await get(env, key)).json();
  assert.deepEqual(builds.map((b) => [b.build_id, b.partial]), [[ID(2), false]]);
  assert.equal((await get(env, key, `/${ID(1)}`)).status, 200);
});

test("malformed bodies are 400, a newer schema is told apart, an oversized one is 413", async () => {
  const env = await makeEnv();
  const key = await keyFor(env, A);
  const bad = ["{", "[]", "null", build(1, { build_id: "x" }), build(1, { published_at: "today" }),
    build(1, { campaign: { name: "no id" } }), build(1, { campaign: { id: "12a", name: "n" } }), build(1, { ad_sets: {} }),
    build(1, { account_name: "" }), build(1, { ad_account_id: "1" }), build(1, { partial: "no" }),
    build(1, { country: "x".repeat(300) }), build(1, { schema_version: "1" })];
  for (const b of bad) assert.equal((await post(env, key, b)).status, 400, JSON.stringify(b).slice(0, 90));
  const newer = await post(env, key, build(1, { schema_version: 99 }));
  assert.equal(newer.status, 422);
  assert.equal((await newer.json()).error, "unsupported_schema");
  const big = await post(env, key, build(1, { form: { note: "я".repeat(MAX_BYTES / 2) } }));
  assert.equal(big.status, 413);
  assert.equal(await count(env), 0);
});

const EXAMPLES = JSON.parse(readFileSync(new URL("./build-examples.json", import.meta.url), "utf8"));
const withText = (headline) => build(1, { ad_sets: [{ id: "21", ads: [{ id: "31", headlines: [headline] }] }] });

test("shared examples: a link with a path is refused with the field's name, its cleaned form and ordinary text pass", async () => {
  const env = await makeEnv();
  const key = await keyFor(env, A);
  for (const e of EXAMPLES.links) {
    assert.equal(cutLinks(e.in), e.out);
    const res = await post(env, key, withText(e.in));
    assert.equal(res.status, 400, e.in);
    assert.deepEqual(await res.json(), { error: "not_clean", field: "ad_sets[0].ads[0].headlines[0]" });
    assert.equal((await post(env, key, withText(e.out))).status, 200, e.out);
  }
  for (const [n, t] of EXAMPLES.same.entries()) {
    const id = `00000000-0000-5000-8000-0000000001${String(n).padStart(2, "0")}`;
    assert.equal((await post(env, key, { ...withText(t), build_id: id })).status, 200, t);
    assert.equal((await (await get(env, key, `/${id}`)).json()).build.ad_sets[0].ads[0].headlines[0], t);
  }
});

test("shared examples: file names, sites and Builder card fields", async () => {
  const env = await makeEnv();
  const key = await keyFor(env, A);
  const file = (v) => build(1, { ad_sets: [{ id: "21", ads: [{ id: "31", file: v }] }] });
  const site = (v) => build(1, { landing: { domain: v, variants: [] } });
  for (const [make, list] of [[file, EXAMPLES.files], [site, EXAMPLES.domains]]) {
    for (const e of list) {
      assert.equal((await post(env, key, make(e.in))).status, e.in === e.out ? 200 : 400, e.in);
      assert.equal((await post(env, key, make(e.out))).status, 200, e.out);
    }
  }
  for (const f of EXAMPLES.form_fields.known) {
    assert.equal((await post(env, key, build(1, { form: { fields: { [f]: "v" } } }))).status, 200, f);
  }
  for (const f of EXAMPLES.form_fields.unknown) {
    const res = await post(env, key, build(1, { form: { fields: { [f]: "v" } } }));
    assert.equal(res.status, 422, f);
    assert.deepEqual(await res.json(), { error: "unknown_field", field: `form.fields.${f}` });
  }
  assert.equal((await post(env, key, build(1, { constructor: "x" }))).status, 422);
});

test("a publish time ahead of the Hub's clock is stored as the time of receipt", async () => {
  const env = await makeEnv();
  await post(env, await keyFor(env, A), build(1, { published_at: "2099-01-01T00:00:00Z" }));
  const row = await env.DB.prepare("SELECT published_at, received_at FROM build_records").first();
  assert.equal(row.published_at, row.received_at);
});

test("the migration applies on an existing database and keeps its rows", async () => {
  const dir = mkdtempSync(join(tmpdir(), "acl-builds-"));
  try {
    const source = fileURLToPath(MIGRATIONS);
    for (const f of readdirSync(source).filter((n) => n < "0021")) copyFileSync(join(source, f), join(dir, f));
    const db = new FakeD1().applyMigrations(pathToFileURL(`${dir}/`));
    await db.prepare("INSERT INTO users (email, role, created_at) VALUES (?, 'buyer', 'x')").bind(A).run();
    await db.exec(readFileSync(join(source, "0021_build_records.sql"), "utf8"));
    assert.equal((await db.prepare("SELECT COUNT(*) AS n FROM users").first()).n, 1);
    const env = { DB: db, OWNER_KEY: "o".repeat(24), USER_KEY_SECRET: SECRET };
    assert.equal((await post(env, await keyFor(env, A), build(1))).status, 200);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
