// ACL-3249: журнал назначений, передач и списков тимлидов (assignment_log, GET /api/assignment-log).
// Каждый путь записи пишет строки журнала в том же batch D1; упавший batch не оставляет ни записи, ни журнала.
import { test } from "node:test";
import assert from "node:assert/strict";
import { FakeD1 } from "./fake-d1.js";
import { makeUserKey } from "../src/users.js";
import { LOG_MAX_LIMIT } from "../src/assignment_log.js";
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
const Z = "buyer.z@example.com";      // в списке OTHER_LEAD, не LEAD
const GONE = "gone@example.com";       // в списке LEAD, но отключён
const W = "buyer.w@example.com";       // только в history(): LEAD убирает его из списка

const makeEnv = () => ({ DB: new FakeD1().applyMigrations(MIGRATIONS), OWNER_KEY: OWNER, USER_KEY_SECRET: SECRET,
  ALLOWED_EMAIL_DOMAINS: "example.com" });
const call = (env, method, path, key, body) => worker.fetch(new Request(`https://hub${path}`, { method,
  headers: key ? { Authorization: `Bearer ${key}` } : {},
  body: body === undefined ? undefined : JSON.stringify(body) }), env);
const addUser = (env, email, role = "buyer", disabled = 0) => env.DB.prepare(
  "INSERT INTO users (email, name, role, created_at, disabled) VALUES (?, ?, ?, 'x', ?)")
  .bind(email, email.split("@")[0], role, disabled).run();
const watchRow = (env, lead, buyer) => env.DB.prepare(
  "INSERT INTO lead_watch (lead_email, buyer_email, added_by, added_at) VALUES (?, ?, 'owner', 'x')").bind(lead, buyer).run();
const ROW = (name) => ({ account_name: name, ad_account_id: `act_${name}`, country: "DE" });
const log = (env) => env.DB.prepare(
  "SELECT actor_email, action, user_email, account_name, lead_email, extra FROM assignment_log ORDER BY id").all()
  .then((r) => r.results.map((x) => ({ ...x, extra: x.extra === null ? null : JSON.parse(x.extra) })));
const L = (actor, action, user, account = null, lead = null, extra = null) =>
  ({ actor_email: actor, action, user_email: user, account_name: account, lead_email: lead, extra });
const clearLog = (env) => env.DB.prepare("DELETE FROM assignment_log").run();
const assignments = (env) => env.DB.prepare(
  "SELECT user_email, account_name, removed_at FROM account_assignments ORDER BY user_email, account_name").all()
  .then((r) => r.results);
const watches = (env) => env.DB.prepare("SELECT * FROM lead_watch ORDER BY lead_email, buyer_email").all()
  .then((r) => r.results);

async function company() {
  const env = makeEnv();
  await addUser(env, ADMIN, "admin");
  await addUser(env, LEAD, "team_lead");
  await addUser(env, OTHER_LEAD, "team_lead");
  for (const b of [X, Y, Z]) await addUser(env, b);
  await addUser(env, GONE, "buyer", 1);
  await watchRow(env, LEAD, X);
  await watchRow(env, LEAD, Y);
  await watchRow(env, LEAD, GONE);
  await watchRow(env, OTHER_LEAD, Z);
  const keys = {};
  for (const e of [ADMIN, LEAD, OTHER_LEAD, X, Y, Z]) keys[e] = (await makeUserKey(env, e, now())).key;
  return { env, keys };
}

// ── запись ─────────────────────────────────────────────────────────────────

test("assign logs one add per row that becomes active; re-assigning an active row logs nothing", async () => {
  const { env, keys } = await company();
  assert.equal((await call(env, "POST", "/api/assignments", keys[LEAD], { user_email: X, rows: [ROW("ACC1"), ROW("ACC2")] })).status, 200);
  assert.equal((await call(env, "POST", "/api/assignments", OWNER, { user_email: Y, rows: [ROW("ACC3")] })).status, 200);
  assert.deepEqual(await log(env), [L(LEAD, "add", X, "ACC1"), L(LEAD, "add", X, "ACC2"), L("owner", "add", Y, "ACC3")]);
  await clearLog(env);
  // повтор: ACC1 уже активен у X — поля обновятся, журнал молчит; ACC4 — новый
  assert.equal((await call(env, "POST", "/api/assignments", keys[ADMIN], { user_email: X, rows: [ROW("acc1"), ROW("ACC4")] })).status, 200);
  assert.deepEqual(await log(env), [L(ADMIN, "add", X, "ACC4")]);
  // снятая строка, назначенная снова, — снова add
  await call(env, "POST", "/api/assignments/remove", OWNER, { user_email: X, account_names: ["ACC4"] });
  await clearLog(env);
  await call(env, "POST", "/api/assignments", OWNER, { user_email: X, rows: [ROW("ACC4")] });
  assert.deepEqual(await log(env), [L("owner", "add", X, "ACC4")]);
});

test("the same account twice in one assign logs one add", async () => {
  const { env } = await company();
  assert.equal((await call(env, "POST", "/api/assignments", OWNER, { user_email: X, rows: [ROW("ACC1"), ROW("acc1")] })).status, 200);
  assert.deepEqual(await log(env), [L("owner", "add", X, "ACC1")]);
});

test("the log keeps the account name as stored, not as the request spelled it", async () => {
  const { env, keys } = await company();
  await call(env, "POST", "/api/assignments", OWNER, { user_email: X, rows: [ROW("Acc1")] });
  await call(env, "POST", "/api/assignments/remove", OWNER, { user_email: X, account_names: ["ACC1"] });
  await clearLog(env);
  await call(env, "POST", "/api/assignments", OWNER, { user_email: X, rows: [ROW("ACC1")] });
  await call(env, "POST", "/api/assignments/remove", OWNER, { user_email: X, account_names: ["acc1"] });
  await call(env, "POST", "/v1/my-accounts/add", keys[X], { rows: [ROW("aCC1")] });
  assert.deepEqual((await log(env)).map((r) => [r.action, r.account_name]),
    [["add", "Acc1"], ["remove", "Acc1"], ["self_add", "Acc1"]]);
});

test("without migration 0013 every write path is a 5xx and writes nothing (apply 0013 before deploy)", async () => {
  const { env, keys } = await seeded();
  env.DB.raw.exec("DROP TABLE assignment_log");
  const before = [await assignments(env), await watches(env)];
  const orig = console.error;
  console.error = () => {};
  try {
    // 503 unavailable; self-add — свой давний 500 write failed
    for (const [name, , run] of PATHS) assert.ok((await run(env, keys)).status >= 500, name);
  } finally { console.error = orig; }
  assert.deepEqual([await assignments(env), await watches(env)], before);
});

test("assign refused with 409 taken writes no log row", async () => {
  const { env, keys } = await company();
  await call(env, "POST", "/api/assignments", OWNER, { user_email: X, rows: [ROW("ACC1")] });
  await clearLog(env);
  const res = await call(env, "POST", "/api/assignments", keys[LEAD], { user_email: Y, rows: [ROW("NEW1"), ROW("ACC1")] });
  assert.equal(res.status, 409);
  assert.deepEqual(await log(env), []);
  assert.deepEqual((await assignments(env)).map((r) => r.account_name), ["ACC1"]);
});

test("remove logs only rows that were active, with the stored name", async () => {
  const { env, keys } = await company();
  await call(env, "POST", "/api/assignments", OWNER, { user_email: X, rows: [ROW("ACC1"), ROW("ACC2")] });
  await clearLog(env);
  const res = await call(env, "POST", "/api/assignments/remove", keys[LEAD],
    { user_email: X, account_names: ["acc1", "NOPE", "ACC1"] });
  assert.deepEqual(await res.json(), { ok: true, removed: 1 });
  assert.deepEqual(await log(env), [L(LEAD, "remove", X, "ACC1")]);
});

test("self-add logs self_add only for rows it added (not taken, not already mine)", async () => {
  const { env, keys } = await company();
  await call(env, "POST", "/api/assignments", OWNER, { user_email: Z, rows: [ROW("ZACC")] });
  await call(env, "POST", "/api/assignments", OWNER, { user_email: X, rows: [ROW("MINE")] });
  await clearLog(env);
  const res = await call(env, "POST", "/v1/my-accounts/add", keys[X], { rows: [ROW("NEW1"), ROW("zacc"), ROW("MINE"), ROW("NEW2")] });
  const d = await res.json();
  assert.deepEqual([d.added, d.taken, d.already_mine], [2, 1, 1]);
  assert.deepEqual(await log(env), [L(X, "self_add", X, "NEW1"), L(X, "self_add", X, "NEW2")]);
});

test("self-add that loses a race between its check and its write logs nothing for that row", async () => {
  const { env, keys } = await company();
  const batch = env.DB.batch.bind(env.DB);
  // Другой юзер берёт NEW1 ровно между проверкой держателей и batch самодобавления.
  env.DB.batch = async (stmts) => {
    env.DB.batch = batch;
    await env.DB.prepare("INSERT INTO account_assignments (user_email, account_name, assigned_at) VALUES (?, 'NEW1', 'x')")
      .bind(Z).run();
    return batch(stmts);
  };
  const d = await (await call(env, "POST", "/v1/my-accounts/add", keys[X], { rows: [ROW("NEW1"), ROW("NEW2")] })).json();
  assert.deepEqual(d.results.map((r) => r.status), ["taken", "added"]);
  assert.deepEqual(await log(env), [L(X, "self_add", X, "NEW2")]);
});

test("transfer logs one row (to, with from in extra); 409 moved logs nothing", async () => {
  const { env, keys } = await company();
  await call(env, "POST", "/api/assignments", OWNER, { user_email: X, rows: [ROW("ACC1")] });
  await clearLog(env);
  const t = { account_name: "acc1", from_email: X, to_email: Y };
  assert.equal((await call(env, "POST", "/api/assignments/transfer", keys[LEAD], t)).status, 200);
  assert.deepEqual(await log(env), [L(LEAD, "transfer", Y, "ACC1", null, { from_email: X })]);
  const again = await call(env, "POST", "/api/assignments/transfer", keys[LEAD], t);   // уже не у X
  assert.equal(again.status, 409);
  assert.equal((await log(env)).length, 1);
});

test("my-watch and admin watch log watch_add / watch_remove only for real changes", async () => {
  const { env, keys } = await company();
  let res = await call(env, "POST", "/v1/my-watch", keys[LEAD], { add: [Z, X], remove: [Y, "nobody@example.com"] });
  assert.deepEqual((await res.json()).added, 1);          // X уже в списке
  assert.deepEqual(await log(env), [L(LEAD, "watch_add", Z, null, LEAD), L(LEAD, "watch_remove", Y, null, LEAD)]);
  await clearLog(env);
  res = await call(env, "POST", `/api/watch?lead_email=${OTHER_LEAD}`, OWNER, { add: [X], remove: [Z] });
  assert.equal(res.status, 200);
  res = await call(env, "POST", `/api/watch?lead_email=${OTHER_LEAD}`, keys[ADMIN], { remove: [X] });
  assert.equal(res.status, 200);
  assert.deepEqual(await log(env), [L("owner", "watch_add", X, null, OTHER_LEAD), L("owner", "watch_remove", Z, null, OTHER_LEAD),
    L(ADMIN, "watch_remove", X, null, OTHER_LEAD)]);
  // строки с ошибкой (не байер, сам себя) журнал не пишет
  await clearLog(env);
  res = await call(env, "POST", "/v1/my-watch", keys[LEAD], { add: [ADMIN, LEAD] });
  assert.equal((await res.json()).errors.length, 2);
  assert.deepEqual(await log(env), []);
});

// Сбой посреди batch (триггер в тестовой базе) откатывает и запись, и журнал — на каждом пути записи.
// Обратное тоже: если упала сама вставка в журнал, изменение не записывается — журнал в том же batch.
const BOOM_ON = {
  assignments: "CREATE TRIGGER boom BEFORE INSERT ON account_assignments WHEN NEW.account_name = 'BOOM' "
    + "BEGIN SELECT RAISE(ABORT, 'boom'); END",
  removal: "CREATE TRIGGER boom BEFORE UPDATE ON account_assignments WHEN NEW.account_name = 'BOOM' "
    + "BEGIN SELECT RAISE(ABORT, 'boom'); END",
  watch: "CREATE TRIGGER boom BEFORE INSERT ON lead_watch WHEN NEW.buyer_email = 'buyer.z@example.com' "
    + "BEGIN SELECT RAISE(ABORT, 'boom'); END",
  log: "CREATE TRIGGER boom BEFORE INSERT ON assignment_log BEGIN SELECT RAISE(ABORT, 'boom'); END",
};

async function seeded() {
  const c = await company();
  await call(c.env, "POST", "/api/assignments", OWNER, { user_email: X, rows: [ROW("ACC1"), ROW("BOOM")] });
  await clearLog(c.env);
  return c;
}

const PATHS = [
  ["assign", "assignments", (env, k) => call(env, "POST", "/api/assignments", k[LEAD], { user_email: Y, rows: [ROW("OK1"), ROW("BOOM2")] }),
    "BOOM2"],
  ["remove", "removal", (env, k) => call(env, "POST", "/api/assignments/remove", k[LEAD], { user_email: X, account_names: ["ACC1", "BOOM"] })],
  ["self-add", "assignments", (env, k) => call(env, "POST", "/v1/my-accounts/add", k[Y], { rows: [ROW("OK1"), ROW("BOOM2")] }), "BOOM2"],
  ["transfer", "assignments", (env, k) => call(env, "POST", "/api/assignments/transfer", k[LEAD], { account_name: "BOOM", from_email: X, to_email: Y })],
  ["my-watch", "watch", (env, k) => call(env, "POST", "/v1/my-watch", k[LEAD], { add: [Z], remove: [X] })],
  ["admin watch", "watch", (env) => call(env, "POST", `/api/watch?lead_email=${LEAD}`, OWNER, { add: [Z], remove: [Y] })],
];

for (const [name, table, run, boomName] of PATHS) {
  for (const where of [table, "log"]) {
    test(`${name}: a failing batch (${where === "log" ? "log insert" : "the write"} fails) logs nothing and changes nothing`, async () => {
      const { env, keys } = await seeded();
      let sql = BOOM_ON[where];
      if (boomName) sql = sql.replace("'BOOM'", `'${boomName}'`);
      env.DB.raw.exec(sql);
      const before = [await assignments(env), await watches(env)];
      const res = await run(env, keys);
      assert.ok(res.status >= 500, `status ${res.status}`);
      assert.deepEqual(await log(env), []);
      assert.deepEqual([await assignments(env), await watches(env)], before);
    });
  }
}

// ── чтение ─────────────────────────────────────────────────────────────────

// История: X и Y (байеры LEAD), Z (байер OTHER_LEAD), GONE (в списке LEAD, отключён), передача X → Z админом,
// записи чужого списка о Z и о Y, у W аккаунт WACC, потом LEAD убирает W из своего списка. 13 строк.
async function history() {
  const c = await company();
  const { env, keys } = c;
  await addUser(env, W);
  await watchRow(env, LEAD, W);
  const ok = async (res) => assert.equal((await res).status, 200);
  await ok(call(env, "POST", "/api/assignments", OWNER, { user_email: X, rows: [ROW("ACC1"), ROW("ACC2")] }));
  await ok(call(env, "POST", "/api/assignments", OWNER, { user_email: Y, rows: [ROW("ACC3")] }));
  await ok(call(env, "POST", "/api/assignments", OWNER, { user_email: Z, rows: [ROW("ZACC")] }));
  await ok(call(env, "POST", "/api/assignments", OWNER, { user_email: LEAD, rows: [ROW("LACC")] }));
  await ok(call(env, "POST", "/api/assignments", OWNER, { user_email: GONE, rows: [ROW("GACC")] }));
  await ok(call(env, "POST", "/api/assignments", OWNER, { user_email: W, rows: [ROW("WACC")] }));
  await ok(call(env, "POST", "/api/assignments/transfer", keys[ADMIN], { account_name: "ACC2", from_email: X, to_email: Z }));
  await ok(call(env, "POST", `/api/watch?lead_email=${OTHER_LEAD}`, OWNER, { remove: [Z] }));
  await ok(call(env, "POST", `/api/watch?lead_email=${OTHER_LEAD}`, OWNER, { add: [Z] }));
  await ok(call(env, "POST", "/v1/my-watch", keys[OTHER_LEAD], { add: [Y] }));
  await ok(call(env, "POST", `/api/watch?lead_email=${OTHER_LEAD}`, OWNER, { remove: [Y] }));
  await ok(call(env, "POST", "/v1/my-watch", keys[LEAD], { remove: [W] }));
  return c;
}
const read = async (env, key, query = "") => {
  const res = await call(env, "GET", `/api/assignment-log${query}`, key);
  return { status: res.status, body: await res.json() };
};
const brief = (rows) => rows.map((r) => [r.action, r.user_email, r.account_name ?? r.lead_email]);

test("admin and owner key read everything, newest first, with filters and limit", async () => {
  const { env, keys } = await history();
  const all = await read(env, OWNER);
  assert.equal(all.status, 200);
  assert.equal(all.body.rows.length, 13);
  assert.deepEqual(brief(all.body.rows).slice(0, 2), [["watch_remove", W, LEAD], ["watch_remove", Y, OTHER_LEAD]]);
  assert.ok(all.body.rows[0].id > all.body.rows[1].id && all.body.rows[0].at);
  assert.deepEqual((await read(env, keys[ADMIN])).body, all.body);
  assert.deepEqual(brief((await read(env, OWNER, "?account_name=acc2")).body.rows),
    [["transfer", Z, "ACC2"], ["add", X, "ACC2"]]);
  // user_email находит и передачу ОТ этого юзера
  assert.deepEqual(brief((await read(env, OWNER, `?user_email=${X}`)).body.rows),
    [["transfer", Z, "ACC2"], ["add", X, "ACC2"], ["add", X, "ACC1"]]);
  assert.deepEqual(brief((await read(env, OWNER, `?lead_email=${OTHER_LEAD}`)).body.rows),
    [["watch_remove", Y, OTHER_LEAD], ["watch_add", Y, OTHER_LEAD], ["watch_add", Z, OTHER_LEAD],
      ["watch_remove", Z, OTHER_LEAD]]);
  assert.equal((await read(env, OWNER, "?limit=2")).body.rows.length, 2);
  const tr = (await read(env, OWNER, "?account_name=ACC2&limit=1")).body.rows[0];
  assert.deepEqual([tr.actor_email, tr.extra], [ADMIN, { from_email: X }]);
});

test("a lead reads only rows about himself and his current active buyers; others are hidden", async () => {
  const { env, keys } = await history();
  const { status, body } = await read(env, keys[LEAD]);
  assert.equal(status, 200);
  // нет ничего о Z (ни add ZACC, ни строк чужого списка о Z), об отключённом GONE (add GACC)
  // и о W, которого он убрал из списка (add WACC) — кроме строки о самом снятии из его списка
  assert.deepEqual(brief(body.rows), [
    ["watch_remove", W, LEAD],             // о его собственном списке (W уже не в нём)
    ["watch_remove", Y, null],              // о его байере Y в чужом списке: чей список — скрыто
    ["watch_add", Y, null],
    ["transfer", null, "ACC2"],             // ОТ его байера X к чужому Z: почта Z скрыта
    ["add", LEAD, "LACC"],
    ["add", Y, "ACC3"], ["add", X, "ACC2"], ["add", X, "ACC1"],
  ]);
  const tr = body.rows.find((r) => r.action === "transfer");
  assert.deepEqual(tr.extra, { from_email: X });
  // строки чужого списка о его байере Y: чужой тимлид (lead_email, actor_email) скрыт; 'owner' и админы видны
  const yRows = body.rows.filter((r) => r.user_email === Y && r.action.startsWith("watch"));
  assert.deepEqual(yRows.map((r) => [r.action, r.actor_email, r.lead_email]),
    [["watch_remove", "owner", null], ["watch_add", null, null]]);
  assert.equal(tr.actor_email, ADMIN);
  // OTHER_LEAD видит ту же передачу со стороны Z: from (X) скрыт
  const other = (await read(env, keys[OTHER_LEAD], "?account_name=ACC2")).body.rows;
  assert.deepEqual(other.map((r) => [r.action, r.user_email, r.extra]), [["transfer", Z, { from_email: null }]]);
});

test("a lead's explicit filter on someone outside his list is 403 not_on_your_list", async () => {
  const { env, keys } = await history();
  for (const q of [`?user_email=${Z}`, `?user_email=${GONE}`, `?user_email=${W}`, `?lead_email=${OTHER_LEAD}`]) {
    assert.deepEqual(await read(env, keys[LEAD], q), { status: 403, body: { error: "not_on_your_list" } }, q);
  }
  assert.deepEqual(brief((await read(env, keys[LEAD], `?user_email=${Y}`)).body.rows),
    [["watch_remove", Y, null], ["watch_add", Y, null], ["add", Y, "ACC3"]]);
  assert.equal((await read(env, keys[LEAD], `?lead_email=${LEAD}`)).body.rows.length, 1);
  // account_name чужого аккаунта — пусто, не 403 (тимлид не узнаёт, что аккаунт вообще есть)
  assert.deepEqual(await read(env, keys[LEAD], "?account_name=ZACC"), { status: 200, body: { rows: [] } });
});

test("a buyer on the lead's list who is no longer a buyer (made admin) is hidden from the lead", async () => {
  const { env, keys } = await history();
  await env.DB.prepare("UPDATE users SET role = 'admin' WHERE email = ?").bind(X).run();
  const seen = brief((await read(env, keys[LEAD])).body.rows);
  assert.ok(!seen.some((r) => r[1] === X), "no rows about X");
  assert.deepEqual(await read(env, keys[LEAD], `?user_email=${X}`), { status: 403, body: { error: "not_on_your_list" } });
});

test("a buyer gets 403, no key 401, bad limit or email 400", async () => {
  const { env, keys } = await history();
  assert.deepEqual(await read(env, keys[X]), { status: 403, body: { error: "forbidden" } });
  assert.equal((await read(env, null)).status, 401);
  for (const q of ["?limit=0", `?limit=${LOG_MAX_LIMIT + 1}`, "?limit=abc", "?limit=1.5", "?user_email=nope", "?lead_email="]) {
    assert.equal((await read(env, OWNER, q)).status, 400, q);
  }
  assert.equal((await read(env, OWNER, `?limit=${LOG_MAX_LIMIT}`)).status, 200);
});

test("a D1 failure on read is a logged 503, not a crash", async () => {
  const { env } = await history();
  env.DB.raw.exec("DROP TABLE assignment_log");
  const errors = [];
  const orig = console.error;
  console.error = (m) => errors.push(String(m));
  try {
    assert.deepEqual(await read(env, OWNER), { status: 503, body: { error: "unavailable" } });
  } finally { console.error = orig; }
  assert.ok(errors.some((m) => m.startsWith("assignment-log read by owner")));
});
