// ACL-3242: роль team_lead, личные списки байеров тимлида (lead_watch) и единая проверка canManage.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { FakeD1 } from "./fake-d1.js";
import { canManage, makeUserKey, ROLES } from "../src/users.js";
import worker from "../src/index.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const OWNER = ["owner", "key", "y".repeat(20)].join("_");
const SECRET = ["user", "secret", "z".repeat(20)].join("_");
const now = () => Math.floor(Date.now() / 1000);

const ADMIN = "boss@example.com";
const LEAD_A = "lead.a@example.com";
const LEAD_B = "lead.b@example.com";
const BUYER_X = "buyer.x@example.com";
const BUYER_Y = "buyer.y@example.com";
const GONE = "gone@example.com";

const makeEnv = () => ({ DB: new FakeD1().applyMigrations(MIGRATIONS), OWNER_KEY: OWNER, USER_KEY_SECRET: SECRET,
  ALLOWED_EMAIL_DOMAINS: "example.com" });
const call = (env, method, path, key, body, extra = {}) => worker.fetch(new Request(`https://hub${path}`, { method,
  headers: { ...(key ? { Authorization: `Bearer ${key}` } : {}), ...extra },
  body: body === undefined ? undefined : JSON.stringify(body) }), env);
const addUser = (env, email, role = "buyer", disabled = 0, name = null) => env.DB.prepare(
  "INSERT INTO users (email, name, role, created_at, disabled) VALUES (?, ?, ?, 'x', ?)")
  .bind(email, name, role, disabled).run();
const keyFor = async (env, email) => (await makeUserKey(env, email, now())).key;
const ROW = (name, extra = {}) => ({ account_name: name, ad_account_id: `act_${name}`, ...extra });

// Компания: админ, два тимлида, два байера и отключённый байер.
async function company() {
  const env = makeEnv();
  await addUser(env, ADMIN, "admin", 0, "Boss");
  await addUser(env, LEAD_A, "team_lead", 0, "Lead A");
  await addUser(env, LEAD_B, "team_lead", 0, "Lead B");
  await addUser(env, BUYER_X, "buyer", 0, "Buyer X");
  await addUser(env, BUYER_Y, "buyer", 0, "buyer y");
  await addUser(env, GONE, "buyer", 1, "Gone");
  const keys = {};
  for (const e of [ADMIN, LEAD_A, LEAD_B, BUYER_X, BUYER_Y]) keys[e] = await keyFor(env, e);
  return { env, keys };
}
const watchRows = (env, lead) => env.DB.prepare(
  "SELECT * FROM lead_watch WHERE lead_email = ? ORDER BY buyer_email").bind(lead).all().then((r) => r.results);

test("migration 0011 adds lead_watch on top of 0001-0010 and roles include team_lead", async () => {
  const db = new FakeD1();
  const dir = fileURLToPath(MIGRATIONS);
  for (const n of readdirSync(dir).filter((f) => /^00(0\d|10)_.*\.sql$/.test(f)).sort()) db.raw.exec(readFileSync(dir + n, "utf8"));
  db.raw.exec(readFileSync(dir + "0011_lead_watch.sql", "utf8"));
  const cols = (await db.prepare("PRAGMA table_info(lead_watch)").all()).results.map((c) => c.name);
  assert.deepEqual(cols, ["lead_email", "buyer_email", "added_by", "added_at", "removed_at"]);
  const pk = (await db.prepare("PRAGMA table_info(lead_watch)").all()).results.filter((c) => c.pk).map((c) => c.name);
  assert.deepEqual(pk, ["lead_email", "buyer_email"]);
  assert.deepEqual(ROLES, ["admin", "team_lead", "buyer"]);
});

test("my-watch: lead adds buyers, reads them with ETag; re-add keeps one active row", async () => {
  const { env, keys } = await company();
  const res = await call(env, "POST", "/v1/my-watch", keys[LEAD_A], { add: [BUYER_X, "Buyer.Y@Example.com"] });
  assert.equal(res.status, 200);
  const out = await res.json();
  assert.deepEqual(out, { ok: true, added: 2, removed: 0, errors: [] });
  const rows = await watchRows(env, LEAD_A);
  assert.deepEqual(rows.map((r) => r.buyer_email), [BUYER_X, BUYER_Y]);
  assert.ok(rows.every((r) => r.added_by === LEAD_A && r.added_at && r.removed_at === null));
  const read = await call(env, "GET", "/v1/my-watch", keys[LEAD_A]);
  assert.equal(read.status, 200);
  const body = await read.json();
  assert.deepEqual(body.buyers, [{ email: BUYER_X, name: "Buyer X", disabled: false, manageable: true },
    { email: BUYER_Y, name: "buyer y", disabled: false, manageable: true }]);
  const etag = read.headers.get("etag");
  assert.ok(etag);
  assert.equal((await call(env, "GET", "/v1/my-watch", keys[LEAD_A], undefined, { "If-None-Match": etag })).status, 304);
  const again = await (await call(env, "POST", "/v1/my-watch", keys[LEAD_A], { add: [BUYER_X] })).json();
  assert.equal(again.added, 0);
  assert.equal((await watchRows(env, LEAD_A)).length, 2);
  await call(env, "POST", "/v1/my-watch", keys[LEAD_A], { remove: [BUYER_Y] });
  const changed = await call(env, "GET", "/v1/my-watch", keys[LEAD_A], undefined, { "If-None-Match": etag });
  assert.equal(changed.status, 200);
  assert.deepEqual((await changed.json()).buyers.map((b) => b.email), [BUYER_X]);
});

test("my-watch: remove is soft, re-add reactivates the same row", async () => {
  const { env, keys } = await company();
  await call(env, "POST", "/v1/my-watch", keys[LEAD_A], { add: [BUYER_X] });
  const rm = await (await call(env, "POST", "/v1/my-watch", keys[LEAD_A], { remove: [BUYER_X] })).json();
  assert.deepEqual(rm, { ok: true, added: 0, removed: 1, errors: [] });
  let rows = await watchRows(env, LEAD_A);
  assert.equal(rows.length, 1);
  assert.ok(rows[0].removed_at);
  const twice = await (await call(env, "POST", "/v1/my-watch", keys[LEAD_A], { remove: [BUYER_X] })).json();
  assert.equal(twice.removed, 0);
  await call(env, "POST", "/v1/my-watch", keys[LEAD_A], { add: [BUYER_X] });
  rows = await watchRows(env, LEAD_A);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].removed_at, null);
});

test("my-watch: unknown, disabled, admin and self emails are per-row errors; valid rows still written", async () => {
  const { env, keys } = await company();
  const res = await call(env, "POST", "/v1/my-watch", keys[LEAD_A],
    { add: [BUYER_X, "nobody@example.com", GONE, ADMIN, LEAD_A, "not-an-email", LEAD_B] });
  assert.equal(res.status, 200);
  const out = await res.json();
  assert.equal(out.added, 2);                                   // BUYER_X и другой тимлид (VP видит всех)
  assert.deepEqual(out.errors, [
    { email: "nobody@example.com", error: "unknown_user" },
    { email: GONE, error: "disabled" },
    { email: ADMIN, error: "not_a_buyer" },
    { email: LEAD_A, error: "self" },
    { email: "not-an-email", error: "bad_email" },
  ]);
  assert.deepEqual((await watchRows(env, LEAD_A)).map((r) => r.buyer_email), [BUYER_X, LEAD_B]);
});

test("my-watch: bad bodies are 400 and nothing is written", async () => {
  const { env, keys } = await company();
  for (const bad of [null, [], {}, { add: [] }, { add: "x" }, { add: [1] }, { add: [BUYER_X], extra: 1 },
    { add: [BUYER_X], remove: [BUYER_X] }, { add: Array.from({ length: 501 }, (_, i) => `b${i}@example.com`) }]) {
    const res = await call(env, "POST", "/v1/my-watch", keys[LEAD_A], bad);
    assert.equal(res.status, 400, JSON.stringify(bad)?.slice(0, 60));
  }
  const broken = await worker.fetch(new Request("https://hub/v1/my-watch", { method: "POST",
    headers: { Authorization: `Bearer ${keys[LEAD_A]}` }, body: "{" }), env);
  assert.equal(broken.status, 400);
  assert.equal((await watchRows(env, LEAD_A)).length, 0);
});

test("role matrix: my-watch, company-buyers, /api/watch for admin, team_lead, buyer and no key", async () => {
  const { env, keys } = await company();
  const lead = keys[LEAD_A]; const buyer = keys[BUYER_X]; const admin = keys[ADMIN];
  const W = `/api/watch?lead_email=${encodeURIComponent(LEAD_A)}`;
  const cases = [
    // [method, path, body, {none, buyer, lead, admin, owner}]
    ["GET", "/v1/my-watch", undefined, { none: 401, buyer: 403, lead: 200, admin: 403, owner: 401 }],
    ["POST", "/v1/my-watch", { add: [BUYER_X] }, { none: 401, buyer: 403, lead: 200, admin: 403, owner: 401 }],
    ["GET", "/v1/company-buyers", undefined, { none: 401, buyer: 403, lead: 200, admin: 200, owner: 200 }],
    ["GET", W, undefined, { none: 401, buyer: 403, lead: 403, admin: 200, owner: 200 }],
    ["POST", W, { add: [BUYER_Y] }, { none: 401, buyer: 403, lead: 403, admin: 200, owner: 200 }],
  ];
  for (const [m, p, b, want] of cases) {
    for (const [who, key] of [["none", ""], ["buyer", buyer], ["lead", lead], ["admin", admin], ["owner", OWNER]]) {
      assert.equal((await call(env, m, p, key, b)).status, want[who], `${m} ${p} as ${who}`);
    }
  }
});

test("company-buyers: active buyers and team leads only, sorted by name, no admin, no disabled", async () => {
  const { env, keys } = await company();
  const out = await (await call(env, "GET", "/v1/company-buyers", keys[LEAD_A])).json();
  assert.deepEqual(out.buyers, [
    { email: BUYER_X, name: "Buyer X" }, { email: BUYER_Y, name: "buyer y" },
    { email: LEAD_A, name: "Lead A" }, { email: LEAD_B, name: "Lead B" },
  ]);
  const raw = JSON.stringify(out);
  assert.ok(!raw.includes(ADMIN) && !raw.includes(GONE));
  assert.ok(!/role|disabled|created_at/.test(raw));
});

test("admin edits any lead's list via /api/watch; added_by is the admin; lead cannot edit another lead", async () => {
  const { env, keys } = await company();
  const W = (lead) => `/api/watch?lead_email=${encodeURIComponent(lead)}`;
  const res = await call(env, "POST", W(LEAD_B), keys[ADMIN], { add: [BUYER_X, GONE] });
  assert.equal(res.status, 200);
  assert.deepEqual((await res.json()).errors, [{ email: GONE, error: "disabled" }]);
  const rows = await watchRows(env, LEAD_B);
  assert.deepEqual(rows.map((r) => [r.buyer_email, r.added_by]), [[BUYER_X, ADMIN]]);
  await call(env, "POST", W(LEAD_B), OWNER, { add: [BUYER_Y] });
  assert.equal((await watchRows(env, LEAD_B)).find((r) => r.buyer_email === BUYER_Y).added_by, "owner");
  const read = await (await call(env, "GET", W(LEAD_B), keys[ADMIN])).json();
  assert.equal(read.lead_email, LEAD_B);
  assert.deepEqual(read.buyers.map((b) => b.email), [BUYER_X, BUYER_Y]);
  // Тимлид A не может править список B ни через /api/watch, ни подставив lead_email в свой маршрут.
  assert.equal((await call(env, "POST", W(LEAD_B), keys[LEAD_A], { remove: [BUYER_X] })).status, 403);
  await call(env, "POST", `/v1/my-watch?lead_email=${encodeURIComponent(LEAD_B)}`, keys[LEAD_A], { add: [BUYER_Y] });
  assert.equal((await watchRows(env, LEAD_B)).filter((r) => r.removed_at === null).length, 2);
  assert.deepEqual((await watchRows(env, LEAD_A)).map((r) => r.buyer_email), [BUYER_Y]);
});

test("/api/watch: lead_email must exist; only a team lead's list can grow", async () => {
  const { env, keys } = await company();
  assert.equal((await call(env, "GET", "/api/watch", keys[ADMIN])).status, 400);
  assert.equal((await call(env, "GET", "/api/watch?lead_email=nobody%40example.com", keys[ADMIN])).status, 404);
  const notLead = await call(env, "POST", `/api/watch?lead_email=${encodeURIComponent(BUYER_X)}`, keys[ADMIN], { add: [BUYER_Y] });
  assert.equal(notLead.status, 400);
  assert.deepEqual(await notLead.json(), { error: "not a team lead" });
  assert.equal((await watchRows(env, BUYER_X)).length, 0);
});

test("lead A watching X can read, assign and remove X; lead B without X gets 403 not_on_your_list", async () => {
  const { env, keys } = await company();
  await call(env, "POST", "/v1/my-watch", keys[LEAD_A], { add: [BUYER_X] });
  const A = keys[LEAD_A]; const B = keys[LEAD_B];
  const assign = await call(env, "POST", "/api/assignments", A, { user_email: BUYER_X, rows: [ROW("X1"), ROW("X2")] });
  assert.equal(assign.status, 200);
  const row = await env.DB.prepare("SELECT * FROM account_assignments WHERE account_name = 'X1'").first();
  assert.equal(row.user_email, BUYER_X);
  assert.equal(row.assigned_by, LEAD_A);
  const read = await call(env, "GET", `/api/assignments?user_email=${encodeURIComponent(BUYER_X)}`, A);
  assert.equal(read.status, 200);
  assert.deepEqual((await read.json()).accounts.map((a) => a.account_name), ["X1", "X2"]);
  const rm = await call(env, "POST", "/api/assignments/remove", A, { user_email: BUYER_X, account_names: ["X2"] });
  assert.deepEqual(await rm.json(), { ok: true, removed: 1 });
  for (const [m, p, b] of [["GET", `/api/assignments?user_email=${encodeURIComponent(BUYER_X)}`],
    ["POST", "/api/assignments", { user_email: BUYER_X, rows: [ROW("X3")] }],
    ["POST", "/api/assignments/remove", { user_email: BUYER_X, account_names: ["X1"] }]]) {
    const res = await call(env, m, p, B, b);
    assert.equal(res.status, 403, `${m} ${p}`);
    assert.deepEqual(await res.json(), { error: "not_on_your_list" });
  }
  const left = await env.DB.prepare("SELECT account_name FROM account_assignments WHERE removed_at IS NULL").all();
  assert.deepEqual(left.results.map((r) => r.account_name), ["X1"]);
});

test("lead manages own accounts; target case is ignored; lead cannot create unknown users", async () => {
  const { env, keys } = await company();
  const A = keys[LEAD_A];
  assert.equal((await call(env, "POST", "/api/assignments", A, { user_email: "Lead.A@Example.com", rows: [ROW("L1")] })).status, 200);
  assert.equal((await env.DB.prepare("SELECT user_email FROM account_assignments").first()).user_email, LEAD_A);
  const unknown = await call(env, "POST", "/api/assignments", A, { user_email: "new@example.com", rows: [ROW("N1")] });
  assert.equal(unknown.status, 403);
  assert.deepEqual(await unknown.json(), { error: "not_on_your_list" });
  assert.equal((await env.DB.prepare("SELECT count(*) AS n FROM users WHERE email = 'new@example.com'").first()).n, 0);
  assert.equal((await call(env, "POST", "/api/assignments", A, { rows: [ROW("N1")] })).status, 400);
  assert.equal((await call(env, "GET", "/api/assignments", A)).status, 400);
  assert.equal((await call(env, "GET", "/api/users", A)).status, 403);      // список юзеров только админу
});

test("one buyer on two leads' lists: removing from A leaves B's access", async () => {
  const { env, keys } = await company();
  await call(env, "POST", "/v1/my-watch", keys[LEAD_A], { add: [BUYER_X] });
  await call(env, "POST", "/v1/my-watch", keys[LEAD_B], { add: [BUYER_X] });
  const path = `/api/assignments?user_email=${encodeURIComponent(BUYER_X)}`;
  assert.equal((await call(env, "GET", path, keys[LEAD_A])).status, 200);
  assert.equal((await call(env, "GET", path, keys[LEAD_B])).status, 200);
  await call(env, "POST", "/v1/my-watch", keys[LEAD_A], { remove: [BUYER_X] });
  assert.equal((await call(env, "GET", path, keys[LEAD_A])).status, 403);
  assert.equal((await call(env, "GET", path, keys[LEAD_B])).status, 200);
  assert.equal((await call(env, "POST", "/api/assignments", keys[LEAD_B], { user_email: BUYER_X, rows: [ROW("X9")] })).status, 200);
});

test("disabled buyer: gone from company-buyers, disabled:true in my-watch, canManage denies", async () => {
  const { env, keys } = await company();
  await call(env, "POST", "/v1/my-watch", keys[LEAD_A], { add: [BUYER_X] });
  await call(env, "POST", "/api/assignments", keys[LEAD_A], { user_email: BUYER_X, rows: [ROW("X1")] });
  await env.DB.prepare("UPDATE users SET disabled = 1 WHERE email = ?").bind(BUYER_X).run();
  const company2 = await (await call(env, "GET", "/v1/company-buyers", keys[LEAD_A])).json();
  assert.ok(!company2.buyers.some((b) => b.email === BUYER_X));
  const mine = await (await call(env, "GET", "/v1/my-watch", keys[LEAD_A])).json();
  assert.deepEqual(mine.buyers, [{ email: BUYER_X, name: "Buyer X", disabled: true, manageable: false }]);
  for (const [m, p, b] of [["GET", `/api/assignments?user_email=${encodeURIComponent(BUYER_X)}`],
    ["POST", "/api/assignments", { user_email: BUYER_X, rows: [ROW("X2")] }],
    ["POST", "/api/assignments/remove", { user_email: BUYER_X, account_names: ["X1"] }]]) {
    const res = await call(env, m, p, keys[LEAD_A], b);
    assert.equal(res.status, 403, `${m} ${p}`);
    assert.deepEqual(await res.json(), { error: "not_on_your_list" });
  }
  // Аккаунты остаются назначенными, пока их не переведёт админ; убрать отключённого из списка можно.
  assert.equal((await env.DB.prepare("SELECT removed_at FROM account_assignments").first()).removed_at, null);
  const rm = await (await call(env, "POST", "/v1/my-watch", keys[LEAD_A], { remove: [BUYER_X] })).json();
  assert.equal(rm.removed, 1);
});

test("canManage: admin any, lead self or active watched non-disabled, buyer self only", async () => {
  const { env } = await company();
  await env.DB.prepare("INSERT INTO lead_watch (lead_email, buyer_email, added_by, added_at, removed_at) VALUES "
    + "(?, ?, 'x', 'x', NULL), (?, ?, 'x', 'x', 'y'), (?, ?, 'x', 'x', NULL)")
    .bind(LEAD_A, BUYER_X, LEAD_A, BUYER_Y, LEAD_A, GONE).run();
  const admin = { email: ADMIN, role: "admin" };
  const lead = { email: LEAD_A, role: "team_lead" };
  const buyer = { email: BUYER_X, role: "buyer" };
  assert.equal(await canManage(env, admin, BUYER_Y), true);
  assert.equal(await canManage(env, admin, GONE), true);
  assert.equal(await canManage(env, lead, LEAD_A), true);
  assert.equal(await canManage(env, lead, "Buyer.X@example.com"), true);
  assert.equal(await canManage(env, lead, BUYER_Y), false);               // снят со списка
  assert.equal(await canManage(env, lead, GONE), false);                  // отключён
  assert.equal(await canManage(env, lead, "nobody@example.com"), false);
  assert.equal(await canManage(env, lead, ""), false);
  assert.equal(await canManage(env, buyer, BUYER_X), true);
  assert.equal(await canManage(env, buyer, BUYER_Y), false);
  assert.equal(await canManage(env, null, BUYER_X), false);
  assert.equal(await canManage(env, { email: "x@example.com", role: "root" }, "x@example.com"), false);
  // Тимлид, ставший байером, теряет доступ к списку.
  assert.equal(await canManage(env, { email: LEAD_A, role: "buyer" }, BUYER_X), false);
  // Байер из списка, ставший админом, тимлиду больше не подвластен.
  await env.DB.prepare("UPDATE users SET role = 'admin' WHERE email = ?").bind(BUYER_X).run();
  assert.equal(await canManage(env, lead, BUYER_X), false);
});

test("buyer keeps 403 forbidden on assignment routes (not a list error)", async () => {
  const { env, keys } = await company();
  const res = await call(env, "GET", `/api/assignments?user_email=${encodeURIComponent(BUYER_X)}`, keys[BUYER_X]);
  assert.equal(res.status, 403);
  assert.deepEqual(await res.json(), { error: "forbidden" });
});

test("role: admin user and owner key can set team_lead; lead and buyer cannot", async () => {
  const { env, keys } = await company();
  const body = { email: BUYER_Y, role: "team_lead" };
  assert.equal((await call(env, "POST", "/api/users/role", "", body)).status, 401);
  assert.equal((await call(env, "POST", "/api/users/role", keys[BUYER_X], body)).status, 403);
  assert.equal((await call(env, "POST", "/api/users/role", keys[LEAD_A], body)).status, 403);
  assert.equal((await call(env, "POST", "/api/users/role", keys[ADMIN], body)).status, 200);
  assert.equal((await env.DB.prepare("SELECT role FROM users WHERE email = ?").bind(BUYER_Y).first()).role, "team_lead");
  assert.equal((await call(env, "POST", "/api/users/role", OWNER, { email: BUYER_Y, role: "buyer" })).status, 200);
  assert.equal((await call(env, "POST", "/api/users/role", keys[ADMIN], { email: BUYER_Y, role: "vp" })).status, 400);
});

test("lead target comes only from body.user_email: a listed query param cannot unlock another buyer", async () => {
  const { env, keys } = await company();
  await call(env, "POST", "/v1/my-watch", keys[LEAD_A], { add: [BUYER_X] });
  await call(env, "POST", "/api/assignments", OWNER, { user_email: BUYER_Y, rows: [ROW("Y0")] });
  const q = `?user_email=${encodeURIComponent(BUYER_X)}`;
  for (const [p, b] of [["/api/assignments", { user_email: BUYER_Y, rows: [ROW("Y1")] }],
    ["/api/assignments/remove", { user_email: BUYER_Y, account_names: ["Y0"] }]]) {
    const res = await call(env, "POST", p + q, keys[LEAD_A], b);
    assert.equal(res.status, 403, p);
    assert.deepEqual(await res.json(), { error: "not_on_your_list" });
  }
  const rows = (await env.DB.prepare("SELECT account_name, removed_at FROM account_assignments WHERE user_email = ?")
    .bind(BUYER_Y).all()).results;
  assert.deepEqual(rows, [{ account_name: "Y0", removed_at: null }]);
});

test("a demoted lead loses lead rights with the same key; a disabled lead gets 401", async () => {
  const { env, keys } = await company();
  await call(env, "POST", "/v1/my-watch", keys[LEAD_A], { add: [BUYER_X] });
  const path = `/api/assignments?user_email=${encodeURIComponent(BUYER_X)}`;
  assert.equal((await call(env, "GET", path, keys[LEAD_A])).status, 200);
  assert.equal((await call(env, "POST", "/api/users/role", keys[ADMIN], { email: LEAD_A, role: "buyer" })).status, 200);
  const res = await call(env, "GET", path, keys[LEAD_A]);
  assert.equal(res.status, 403);
  assert.deepEqual(await res.json(), { error: "forbidden" });
  assert.equal((await call(env, "GET", "/v1/my-watch", keys[LEAD_A])).status, 403);
  await env.DB.prepare("UPDATE users SET role = 'team_lead', disabled = 1 WHERE email = ?").bind(LEAD_A).run();
  assert.equal((await call(env, "GET", path, keys[LEAD_A])).status, 401);
  assert.equal((await call(env, "GET", "/v1/my-watch", keys[LEAD_A])).status, 401);
});

test("a lead watching another lead manages that lead's accounts; the other lead's list is untouched", async () => {
  const { env, keys } = await company();
  await call(env, "POST", "/v1/my-watch", keys[LEAD_B], { add: [BUYER_Y] });
  await call(env, "POST", "/v1/my-watch", keys[LEAD_A], { add: [LEAD_B] });
  assert.equal((await call(env, "POST", "/api/assignments", keys[LEAD_A], { user_email: LEAD_B, rows: [ROW("B1")] })).status, 200);
  assert.equal((await env.DB.prepare("SELECT assigned_by FROM account_assignments WHERE account_name = 'B1'").first())
    .assigned_by, LEAD_A);
  assert.deepEqual((await (await call(env, "GET", "/v1/my-watch", keys[LEAD_B])).json()).buyers.map((b) => b.email), [BUYER_Y]);
  // Список B не даёт A доступа к байерам B.
  assert.equal((await call(env, "GET", `/api/assignments?user_email=${encodeURIComponent(BUYER_Y)}`, keys[LEAD_A])).status, 403);
});

test("a watched buyer promoted to admin shows manageable:false, so a re-read explains the 403", async () => {
  const { env, keys } = await company();
  await call(env, "POST", "/v1/my-watch", keys[LEAD_A], { add: [BUYER_X] });
  await call(env, "POST", "/api/users/role", keys[ADMIN], { email: BUYER_X, role: "admin" });
  const res = await call(env, "GET", `/api/assignments?user_email=${encodeURIComponent(BUYER_X)}`, keys[LEAD_A]);
  assert.equal(res.status, 403);
  const mine = await (await call(env, "GET", "/v1/my-watch", keys[LEAD_A])).json();
  assert.deepEqual(mine.buyers, [{ email: BUYER_X, name: "Buyer X", disabled: false, manageable: false }]);
});

test("admin sees and clears a demoted lead's list; adding to it is refused", async () => {
  const { env, keys } = await company();
  await call(env, "POST", "/v1/my-watch", keys[LEAD_A], { add: [BUYER_X] });
  await call(env, "POST", "/api/users/role", keys[ADMIN], { email: LEAD_A, role: "buyer" });
  const W = `/api/watch?lead_email=${encodeURIComponent(LEAD_A)}`;
  const read = await (await call(env, "GET", W, keys[ADMIN])).json();
  assert.equal(read.role, "buyer");
  assert.deepEqual(read.buyers.map((b) => b.email), [BUYER_X]);
  assert.equal((await call(env, "POST", W, keys[ADMIN], { add: [BUYER_Y] })).status, 400);
  const rm = await call(env, "POST", W, keys[ADMIN], { remove: [BUYER_X] });
  assert.equal((await rm.json()).removed, 1);
  // Повышен снова — старый список не возвращается сам.
  await call(env, "POST", "/api/users/role", keys[ADMIN], { email: LEAD_A, role: "team_lead" });
  assert.equal((await call(env, "GET", `/api/assignments?user_email=${encodeURIComponent(BUYER_X)}`, keys[LEAD_A])).status, 403);
});

test("a D1 failure on lead routes is a logged JSON 503, not 400 or a thrown error", async () => {
  const { env, keys } = await company();
  await env.DB.exec("DROP TABLE lead_watch");                // как будто Worker выкатили раньше миграции 0011
  const logged = []; const realErr = console.error;
  console.error = (...a) => logged.push(a.join(" "));
  try {
    for (const [m, p, k, b] of [
      ["GET", `/api/assignments?user_email=${encodeURIComponent(BUYER_X)}`, keys[LEAD_A]],
      ["POST", "/api/assignments", keys[LEAD_A], { user_email: BUYER_X, rows: [ROW("X1")] }],
      ["GET", "/v1/my-watch", keys[LEAD_A]],
      ["POST", "/v1/my-watch", keys[LEAD_A], { add: [BUYER_X] }],
      ["GET", `/api/watch?lead_email=${encodeURIComponent(LEAD_A)}`, keys[ADMIN]],
    ]) {
      const res = await call(env, m, p, k, b);
      assert.equal(res.status, 503, `${m} ${p}`);
      assert.deepEqual(await res.json(), { error: "unavailable" });
    }
  } finally { console.error = realErr; }
  assert.equal(logged.length, 5);
  assert.ok(logged[0].includes(LEAD_A) && logged[0].includes(BUYER_X));
  // Админ на /api/assignments таблицу lead_watch не трогает и работает как раньше.
  assert.equal((await call(env, "POST", "/api/assignments", keys[ADMIN], { user_email: BUYER_X, rows: [ROW("X1")] })).status, 200);
  assert.equal((await call(env, "GET", "/v1/company-buyers", keys[LEAD_A])).status, 200);
});
