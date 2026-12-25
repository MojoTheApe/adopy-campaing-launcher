// ACL-3247: атомарная передача аккаунта между байерами (POST /api/assignments/transfer)
// и запрет двойного назначения через POST /api/assignments (409 taken).
import { test } from "node:test";
import assert from "node:assert/strict";
import { FakeD1 } from "./fake-d1.js";
import { makeUserKey } from "../src/users.js";
import worker from "../src/index.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const OWNER = ["owner", "key", "q".repeat(20)].join("_");
const SECRET = ["user", "secret", "w".repeat(20)].join("_");
const now = () => Math.floor(Date.now() / 1000);

const ADMIN = "boss@example.com";
const LEAD = "lead.a@example.com";
const OTHER_LEAD = "lead.b@example.com";
const X = "buyer.x@example.com";
const Y = "buyer.y@example.com";
const Z = "buyer.z@example.com";   // не в списке LEAD
const GONE = "gone@example.com";

const makeEnv = () => ({ DB: new FakeD1().applyMigrations(MIGRATIONS), OWNER_KEY: OWNER, USER_KEY_SECRET: SECRET,
  ALLOWED_EMAIL_DOMAINS: "example.com" });
const call = (env, method, path, key, body) => worker.fetch(new Request(`https://hub${path}`, { method,
  headers: key ? { Authorization: `Bearer ${key}` } : {},
  body: body === undefined ? undefined : JSON.stringify(body) }), env);
const addUser = (env, email, role = "buyer", disabled = 0, name = null) => env.DB.prepare(
  "INSERT INTO users (email, name, role, created_at, disabled) VALUES (?, ?, ?, 'x', ?)")
  .bind(email, name, role, disabled).run();
const watch = (env, lead, buyer) => env.DB.prepare(
  "INSERT INTO lead_watch (lead_email, buyer_email, added_by, added_at) VALUES (?, ?, 'owner', 'x')").bind(lead, buyer).run();
const ROW = (name, extra = {}) => ({ account_name: name, ad_account_id: `act_${name}`, page_id: `pg_${name}`,
  page_name: `Page ${name}`, country: "DE", multilogin_instance: "mi1", folder_id: "f1", profile_id: `pr_${name}`, ...extra });
const allRows = (env) => env.DB.prepare(
  "SELECT * FROM account_assignments ORDER BY user_email, account_name").all().then((r) => r.results);
const active = (env, name) => env.DB.prepare(
  "SELECT user_email FROM account_assignments WHERE account_name = ? AND removed_at IS NULL ORDER BY user_email")
  .bind(name).all().then((r) => r.results.map((x) => x.user_email));
const TRANSFER = "/api/assignments/transfer";

// Компания: админ, два тимлида; LEAD смотрит X и Y, OTHER_LEAD смотрит Z. У X аккаунт ACC1.
async function company() {
  const env = makeEnv();
  await addUser(env, ADMIN, "admin", 0, "Boss");
  await addUser(env, LEAD, "team_lead", 0, "Lead A");
  await addUser(env, OTHER_LEAD, "team_lead", 0, "Lead B");
  await addUser(env, X, "buyer", 0, "Buyer X");
  await addUser(env, Y, "buyer", 0, "Buyer Y");
  await addUser(env, Z, "buyer", 0, "Buyer Z");
  await addUser(env, GONE, "buyer", 1, "Gone");
  await watch(env, LEAD, X);
  await watch(env, LEAD, Y);
  await watch(env, OTHER_LEAD, Z);
  const keys = {};
  for (const e of [ADMIN, LEAD, OTHER_LEAD, X, Y, Z]) keys[e] = (await makeUserKey(env, e, now())).key;
  const res = await call(env, "POST", "/api/assignments", OWNER, { user_email: X, rows: [ROW("ACC1")] });
  assert.equal(res.status, 200);
  return { env, keys };
}

test("transfer moves the row: old one soft-removed, attributes copied, assigned_by = actor", async () => {
  const { env, keys } = await company();
  const res = await call(env, "POST", TRANSFER, keys[LEAD], { account_name: "acc1", from_email: X, to_email: Y });
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), { ok: true, account_name: "ACC1", from_email: X, to_email: Y });
  const rows = await allRows(env);
  const from = rows.find((r) => r.user_email === X);
  const to = rows.find((r) => r.user_email === Y);
  assert.ok(from.removed_at, "old row soft-removed, not deleted");
  assert.equal(to.removed_at, null);
  assert.equal(to.assigned_by, LEAD);
  for (const k of ["account_name", "ad_account_id", "page_id", "page_name", "country", "multilogin_instance",
    "folder_id", "profile_id"]) assert.equal(to[k], from[k], k);
  assert.deepEqual(await active(env, "ACC1"), [Y]);
  // owner-ключ пишет owner, админ — свою почту
  const back = await call(env, "POST", TRANSFER, OWNER, { account_name: "ACC1", from_email: Y, to_email: X });
  assert.equal(back.status, 200);
  assert.equal((await allRows(env)).find((r) => r.user_email === X).assigned_by, "owner");
  assert.equal((await call(env, "POST", TRANSFER, keys[ADMIN], { account_name: "ACC1", from_email: X, to_email: Z })).status, 200);
  assert.equal((await allRows(env)).find((r) => r.user_email === Z).assigned_by, ADMIN);
});

test("transfer back reactivates the old row (one row per user and account)", async () => {
  const { env, keys } = await company();
  await call(env, "POST", TRANSFER, keys[LEAD], { account_name: "ACC1", from_email: X, to_email: Y });
  const res = await call(env, "POST", TRANSFER, keys[LEAD], { account_name: "ACC1", from_email: Y, to_email: X });
  assert.equal(res.status, 200);
  const rows = await allRows(env);
  assert.equal(rows.length, 2);
  assert.deepEqual(await active(env, "ACC1"), [X]);
});

test("second transfer from the old owner is 409 moved with now_at, and D1 is unchanged", async () => {
  const { env, keys } = await company();
  await call(env, "POST", TRANSFER, keys[LEAD], { account_name: "ACC1", from_email: X, to_email: Y });
  const before = await allRows(env);
  const res = await call(env, "POST", TRANSFER, keys[LEAD], { account_name: "ACC1", from_email: X, to_email: Y });
  assert.equal(res.status, 409);
  assert.deepEqual(await res.json(), { error: "moved", now_at: "Buyer Y" });
  assert.deepEqual(await allRows(env), before);
});

test("moved: now_at is null both for a holder off the lead list and for an account held by nobody", async () => {
  const { env, keys } = await company();
  await call(env, "POST", TRANSFER, OWNER, { account_name: "ACC1", from_email: X, to_email: Z });
  const hidden = await call(env, "POST", TRANSFER, keys[LEAD], { account_name: "ACC1", from_email: X, to_email: Y });
  assert.equal(hidden.status, 409);
  const body = await hidden.json();
  assert.deepEqual(body, { error: "moved", now_at: null });
  assert.ok(!JSON.stringify(body).includes(Z));
  const none = await call(env, "POST", TRANSFER, keys[LEAD], { account_name: "NOPE", from_email: X, to_email: Y });
  assert.equal(none.status, 409);
  assert.deepEqual(await none.json(), { error: "moved", now_at: null });
  assert.equal((await allRows(env)).filter((r) => r.account_name === "NOPE").length, 0);
});

test("transfer: from or to off the lead's list is 403 not_on_your_list; buyer 403 forbidden; no key 401", async () => {
  const { env, keys } = await company();
  const before = await allRows(env);
  for (const body of [{ account_name: "ACC1", from_email: X, to_email: Z },
    { account_name: "ACC1", from_email: Z, to_email: Y }, { account_name: "ACC1", from_email: X, to_email: GONE }]) {
    const res = await call(env, "POST", TRANSFER, keys[LEAD], body);
    assert.equal(res.status, 403, JSON.stringify(body));
    assert.deepEqual(await res.json(), { error: "not_on_your_list" });
  }
  const other = await call(env, "POST", TRANSFER, keys[OTHER_LEAD], { account_name: "ACC1", from_email: X, to_email: Z });
  assert.deepEqual([other.status, await other.json()], [403, { error: "not_on_your_list" }]);
  const buyer = await call(env, "POST", TRANSFER, keys[X], { account_name: "ACC1", from_email: X, to_email: Y });
  assert.deepEqual([buyer.status, await buyer.json()], [403, { error: "forbidden" }]);
  assert.equal((await call(env, "POST", TRANSFER, null, { account_name: "ACC1", from_email: X, to_email: Y })).status, 401);
  assert.deepEqual(await allRows(env), before);
});

test("transfer: bad bodies are 400; unknown or disabled target is refused for admin too; nothing written", async () => {
  const { env, keys } = await company();
  const before = await allRows(env);
  for (const body of [{}, { account_name: "", from_email: X, to_email: Y }, { account_name: "ACC1", from_email: X },
    { account_name: "ACC1", from_email: "nope", to_email: Y }, { account_name: "ACC1", from_email: X, to_email: X.toUpperCase() },
    { account_name: ["ACC1"], from_email: X, to_email: Y }]) {
    const res = await call(env, "POST", TRANSFER, keys[ADMIN], body);
    assert.equal(res.status, 400, JSON.stringify(body));
  }
  const unknown = await call(env, "POST", TRANSFER, keys[ADMIN], { account_name: "ACC1", from_email: X, to_email: "new@example.com" });
  assert.deepEqual([unknown.status, await unknown.json()], [404, { error: "unknown user" }]);
  const gone = await call(env, "POST", TRANSFER, keys[ADMIN], { account_name: "ACC1", from_email: X, to_email: GONE });
  assert.deepEqual([gone.status, await gone.json()], [400, { error: "user disabled" }]);
  const bad = await call(env, "POST", TRANSFER, keys[ADMIN], "{");
  assert.equal(bad.status, 400);
  assert.deepEqual(await allRows(env), before);
});

test("transfer: a failing statement in the batch leaves both rows unchanged (logged 503)", async () => {
  const { env, keys } = await company();
  const before = await allRows(env);
  // Вставка у получателя проходит, а снятие у старого владельца падает — транзакция должна откатить обе записи.
  await env.DB.exec("CREATE TRIGGER boom BEFORE UPDATE OF removed_at ON account_assignments "
    + "BEGIN SELECT RAISE(ABORT, 'boom'); END");
  const logs = [];
  const orig = console.error;
  console.error = (...a) => logs.push(a.join(" "));
  let res;
  try {
    res = await call(env, "POST", TRANSFER, keys[LEAD], { account_name: "ACC1", from_email: X, to_email: Y });
  } finally { console.error = orig; }
  assert.equal(res.status, 503);
  assert.deepEqual(await res.json(), { error: "unavailable" });
  assert.equal(logs.length, 1);
  assert.match(logs[0], /transfer ACC1/);
  assert.deepEqual(await allRows(env), before);
  assert.deepEqual(await active(env, "ACC1"), [X]);
});

test("two transfers of one account sent together — exactly one wins, the other is 409 moved", async () => {
  // Оба запроса проходят проверки прав раньше, чем любой из них пишет: решает только условие внутри batch.
  for (const toB of [Z, Y]) {
    const { env, keys } = await company();
    const [a, b] = await Promise.all([
      call(env, "POST", TRANSFER, keys[LEAD], { account_name: "ACC1", from_email: X, to_email: Y }),
      call(env, "POST", TRANSFER, keys[ADMIN], { account_name: "ACC1", from_email: X, to_email: toB }),
    ]);
    assert.deepEqual([a.status, b.status].sort(), [200, 409]);
    const loser = a.status === 409 ? a : b;
    assert.equal((await loser.json()).error, "moved");
    assert.equal((await active(env, "ACC1")).length, 1, "the account is at exactly one buyer");
    assert.equal((await allRows(env)).filter((r) => r.user_email === X && r.removed_at === null).length, 0);
  }
});

test("O1: lead assign of an account active at another buyer is 409 taken; name only for a manageable holder", async () => {
  const { env, keys } = await company();
  await call(env, "POST", "/api/assignments", OWNER, { user_email: Z, rows: [ROW("ACCZ")] });
  const before = await allRows(env);
  const seen = await call(env, "POST", "/api/assignments", keys[LEAD], { user_email: Y, rows: [ROW("NEW1"), ROW("acc1")] });
  assert.equal(seen.status, 409);
  assert.deepEqual(await seen.json(), { error: "taken", account_name: "ACC1", now_at: "Buyer X",
    taken: [{ account_name: "ACC1", now_at: "Buyer X" }] });
  const hidden = await call(env, "POST", "/api/assignments", keys[LEAD], { user_email: Y, rows: [ROW("ACCZ")] });
  assert.equal(hidden.status, 409);
  const hb = await hidden.json();
  assert.deepEqual(hb, { error: "taken", account_name: "ACCZ", taken: [{ account_name: "ACCZ" }] });
  assert.ok(!JSON.stringify(hb).includes(Z) && !JSON.stringify(hb).includes("Buyer Z"));
  assert.deepEqual(await allRows(env), before, "nothing written, not even NEW1");
});

test("O1: admin and owner are guarded the same way; re-assign to the holder and removed rows elsewhere pass", async () => {
  const { env, keys } = await company();
  for (const key of [keys[ADMIN], OWNER]) {
    const res = await call(env, "POST", "/api/assignments", key, { user_email: Y, rows: [ROW("ACC1")] });
    assert.equal(res.status, 409);
    assert.equal((await res.json()).now_at, "Buyer X");
  }
  assert.deepEqual(await active(env, "ACC1"), [X]);
  const again = await call(env, "POST", "/api/assignments", keys[LEAD], { user_email: X, rows: [ROW("acc1", { country: "FR" })] });
  assert.equal(again.status, 200);
  await call(env, "POST", "/api/assignments/remove", OWNER, { user_email: X, account_names: ["ACC1"] });
  const free = await call(env, "POST", "/api/assignments", keys[LEAD], { user_email: Y, rows: [ROW("ACC1")] });
  assert.equal(free.status, 200);
  assert.deepEqual(await active(env, "ACC1"), [Y]);
});

test("O1 race: two assigns of one free account to two buyers at once — at most one buyer holds it", async () => {
  const { env, keys } = await company();
  const [a, b] = await Promise.all([
    call(env, "POST", "/api/assignments", keys[LEAD], { user_email: X, rows: [ROW("FREE1"), ROW("FREE2")] }),
    call(env, "POST", "/api/assignments", keys[ADMIN], { user_email: Y, rows: [ROW("FREE2")] }),
  ]);
  assert.deepEqual([a.status, b.status].sort(), [200, 409]);
  assert.equal((await active(env, "FREE2")).length, 1);
  // проигравший запрос не записал ничего — и FREE1 тоже, если проиграл запрос к X
  if (a.status === 409) assert.deepEqual(await active(env, "FREE1"), []);
});

test("O1 batch guard: an account taken after the pre-check (a concurrent writer) still writes nothing", async () => {
  const { env, keys } = await company();
  // Параллельный запрос занимает LATE у X между проверкой и batch: условие внутри batch должно это поймать.
  const realBatch = env.DB.batch.bind(env.DB);
  env.DB.batch = async (stmts) => {
    env.DB.batch = realBatch;
    await call(env, "POST", "/api/assignments", OWNER, { user_email: X, rows: [ROW("LATE")] });
    return realBatch(stmts);
  };
  const res = await call(env, "POST", "/api/assignments", keys[LEAD], { user_email: Y, rows: [ROW("OK1"), ROW("late")] });
  assert.equal(res.status, 409);
  assert.deepEqual(await res.json(), { error: "taken", account_name: "LATE", now_at: "Buyer X",
    taken: [{ account_name: "LATE", now_at: "Buyer X" }] });
  assert.deepEqual(await active(env, "LATE"), [X]);
  assert.deepEqual(await active(env, "OK1"), [], "no row of the losing request is written");
});

test("O1: a taken account for a new user does not create the user either", async () => {
  const { env } = await company();
  const res = await call(env, "POST", "/api/assignments", OWNER,
    { user_email: "fresh@example.com", user_name: "Fresh", rows: [ROW("ACC1")] });
  assert.equal(res.status, 409);
  assert.equal(await env.DB.prepare("SELECT email FROM users WHERE email = 'fresh@example.com'").first(), null);
});

test("race, forced interleave: a transfer that lands between our checks and our batch makes us 409 moved", async () => {
  const { env, keys } = await company();
  // Запрос A (тимлид, X→Y) уже прошёл все проверки; прямо перед его batch админ успевает передать X→Z.
  const realBatch = env.DB.batch.bind(env.DB);
  let other;
  env.DB.batch = async (stmts) => {
    env.DB.batch = realBatch;
    other = await call(env, "POST", TRANSFER, keys[ADMIN], { account_name: "ACC1", from_email: X, to_email: Z });
    return realBatch(stmts);
  };
  const a = await call(env, "POST", TRANSFER, keys[LEAD], { account_name: "ACC1", from_email: X, to_email: Y });
  assert.equal(other.status, 200);
  assert.equal(a.status, 409);
  assert.deepEqual(await a.json(), { error: "moved", now_at: null });   // Z не в списке тимлида — имени нет
  assert.deepEqual(await active(env, "ACC1"), [Z]);
  assert.equal((await allRows(env)).filter((r) => r.user_email === Y).length, 0, "no row written for Y");
});

test("O1: several taken accounts with mixed visibility — names only where the lead may manage", async () => {
  const { env, keys } = await company();
  await call(env, "POST", "/api/assignments", OWNER, { user_email: Z, rows: [ROW("ACCZ")] });
  const res = await call(env, "POST", "/api/assignments", keys[LEAD], { user_email: Y, rows: [ROW("ACCZ"), ROW("ACC1")] });
  assert.equal(res.status, 409);
  const body = await res.json();
  assert.deepEqual(body, { error: "taken", account_name: "ACC1", now_at: "Buyer X",
    taken: [{ account_name: "ACC1", now_at: "Buyer X" }, { account_name: "ACCZ" }] });
  assert.ok(!JSON.stringify(body).includes(Z) && !JSON.stringify(body).includes("Buyer Z"));
});

test("O1 batch guard ignores letter case: another writer's 'late' blocks our 'LATE'", async () => {
  const { env, keys } = await company();
  const realBatch = env.DB.batch.bind(env.DB);
  env.DB.batch = async (stmts) => {
    env.DB.batch = realBatch;
    await call(env, "POST", "/api/assignments", OWNER, { user_email: X, rows: [ROW("late")] });
    return realBatch(stmts);
  };
  const res = await call(env, "POST", "/api/assignments", keys[LEAD], { user_email: Y, rows: [ROW("LATE")] });
  assert.equal(res.status, 409);
  assert.equal((await res.json()).now_at, "Buyer X");
  assert.deepEqual(await active(env, "late"), [X]);
});

test("O1 batch guard: a lost race creates no new user and no name either", async () => {
  const { env } = await company();
  const realBatch = env.DB.batch.bind(env.DB);
  env.DB.batch = async (stmts) => {
    env.DB.batch = realBatch;
    await call(env, "POST", "/api/assignments", OWNER, { user_email: X, rows: [ROW("LATE")] });
    return realBatch(stmts);
  };
  const res = await call(env, "POST", "/api/assignments", OWNER,
    { user_email: "fresh@example.com", user_name: "Fresh", rows: [ROW("LATE")] });
  assert.equal(res.status, 409);
  assert.equal(await env.DB.prepare("SELECT email FROM users WHERE email = 'fresh@example.com'").first(), null);
});

test("O1 batch guard: holder gone again before the re-read — still 409 taken with the request's names", async () => {
  const { env, keys } = await company();
  const realBatch = env.DB.batch.bind(env.DB);
  env.DB.batch = async (stmts) => {
    env.DB.batch = realBatch;
    await call(env, "POST", "/api/assignments", OWNER, { user_email: X, rows: [ROW("BLIP")] });
    try { return await realBatch(stmts); } finally {
      await call(env, "POST", "/api/assignments/remove", OWNER, { user_email: X, account_names: ["BLIP"] });
    }
  };
  const res = await call(env, "POST", "/api/assignments", keys[LEAD], { user_email: Y, rows: [ROW("BLIP")] });
  assert.equal(res.status, 409);
  assert.deepEqual(await res.json(), { error: "taken", account_name: "BLIP", taken: [{ account_name: "BLIP" }] });
  assert.deepEqual(await active(env, "BLIP"), []);
});

test("assign: a D1 failure in the taken check is a logged 503, not 400", async () => {
  const { env, keys } = await company();
  const realPrepare = env.DB.prepare.bind(env.DB);
  env.DB.prepare = (sql) => { if (sql.includes("json_each")) throw new Error("D1 down"); return realPrepare(sql); };
  const logs = [];
  const orig = console.error;
  console.error = (...a) => logs.push(a.join(" "));
  let res;
  try {
    res = await call(env, "POST", "/api/assignments", keys[LEAD], { user_email: Y, rows: [ROW("N1")] });
  } finally { console.error = orig; env.DB.prepare = realPrepare; }
  assert.deepEqual([res.status, await res.json()], [503, { error: "unavailable" }]);
  assert.equal(logs.length, 1);
  assert.match(logs[0], /assign buyer\.y@example\.com by lead\.a@example\.com: D1 down/);
  assert.deepEqual(await active(env, "N1"), []);
});

for (const role of [ADMIN, LEAD]) {
  test(`Unicode: ${role} cannot assign another case of an active Cyrillic name`, async () => {
    const { env, keys } = await company();
    await call(env, "POST", "/api/assignments", OWNER, { user_email: X, rows: [ROW("Аккаунт-1")] });
    const before = await allRows(env);
    const logs = await env.DB.prepare("SELECT * FROM assignment_log ORDER BY id").all();
    const res = await call(env, "POST", "/api/assignments", keys[role], {
      user_email: Y, rows: [ROW("FREE"), ROW("аккаунт-1")],
    });
    assert.equal(res.status, 409);
    assert.deepEqual(await res.json(), { error: "taken", account_name: "Аккаунт-1", now_at: "Buyer X",
      taken: [{ account_name: "Аккаунт-1", now_at: "Buyer X" }] });
    assert.deepEqual(await allRows(env), before, "no row of the refused batch was written");
    assert.deepEqual(await env.DB.prepare("SELECT * FROM assignment_log ORDER BY id").all(), logs);
  });
  test(`Unicode: ${role} transfers the stored Cyrillic spelling and finds a moved holder`, async () => {
    const { env, keys } = await company();
    await call(env, "POST", "/api/assignments", OWNER, { user_email: X, rows: [ROW("Аккаунт-1")] });
    const res = await call(env, "POST", TRANSFER, keys[role], {
      account_name: "аккаунт-1", from_email: X, to_email: Y,
    });
    assert.equal(res.status, 200);
    assert.deepEqual(await res.json(), { ok: true, account_name: "Аккаунт-1", from_email: X, to_email: Y });
    const rows = (await allRows(env)).filter(r => r.account_name.toLowerCase() === "аккаунт-1");
    assert.equal(rows.filter(r => !r.removed_at).length, 1);
    assert.equal(rows.find(r => !r.removed_at).user_email, Y);
    assert.equal(rows.find(r => !r.removed_at).profile_id, "pr_Аккаунт-1");
    const again = await call(env, "POST", TRANSFER, keys[role], {
      account_name: "АККАУНТ-1", from_email: X, to_email: Y,
    });
    assert.equal(again.status, 409);
    assert.deepEqual(await again.json(), { error: "moved", now_at: "Buyer Y" });
  });
}
