// Снимки аккаунтов по дням (ACL-3244): POST /v1/my-snapshots пишет строку только за аккаунт,
// активно назначенный тому, чей это ключ юзера.
import { test } from "node:test";
import assert from "node:assert/strict";
import { FakeD1 } from "./fake-d1.js";
import { makeUserKey } from "../src/users.js";
import { MAX_ROWS, pruneSnapshots, RETENTION_DAYS } from "../src/snapshots.js";
import worker from "../src/index.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const SECRET = ["user", "secret", "s".repeat(20)].join("_");
const A = "buyer.one@example.com";
const B = "buyer.two@example.com";
const LEAD = "lead.one@example.com";
const ADMIN = "admin.one@example.com";
const DAY_MS = 86400000;
const dayOf = (offsetDays) => new Date(Date.now() + offsetDays * DAY_MS).toISOString().slice(0, 10);
const TODAY = dayOf(0);

const assignTo = (env, email, name, removedAt = null) => env.DB.prepare(
  "INSERT INTO account_assignments (user_email, account_name, assigned_by, assigned_at, removed_at) VALUES (?, ?, 'test', 'x', ?) "
  + "ON CONFLICT (user_email, account_name) DO UPDATE SET removed_at = excluded.removed_at").bind(email, name, removedAt).run();

const makeEnv = async () => {
  const env = { DB: new FakeD1().applyMigrations(MIGRATIONS), OWNER_KEY: "o".repeat(24), USER_KEY_SECRET: SECRET };
  for (const [e, role] of [[A, "buyer"], [B, "buyer"], [LEAD, "team_lead"], [ADMIN, "admin"]]) {
    await env.DB.prepare("INSERT INTO users (email, role, created_at) VALUES (?, ?, 'x')").bind(e, role).run();
  }
  await assignTo(env, A, "UA-1");
  await assignTo(env, A, "UA-3");
  await assignTo(env, B, "UA-2");
  return env;
};
const keyFor = async (env, email) => (await makeUserKey(env, email, Math.floor(Date.now() / 1000))).key;
const post = (env, key, body) => worker.fetch(new Request("https://hub/v1/my-snapshots", {
  method: "POST", headers: key ? { Authorization: `Bearer ${key}` } : {},
  body: typeof body === "string" ? body : JSON.stringify(body) }), env);
const row = (account_name, extra = {}) => ({ account_name, day: TODAY, state: "active", state_reason: null,
  spend: 12.5, leads: 3, ftd: 1, currency: "USD", ...extra });
const stored = async (env) => (await env.DB.prepare(
  "SELECT account_name, day, state, state_reason, spend, leads, ftd, currency, user_email, at FROM account_snapshots "
  + "ORDER BY account_name, day").all()).results;

test("buyer writes an account assigned to him: stored and readable", async () => {
  const env = await makeEnv();
  const res = await post(env, await keyFor(env, A), { rows: [row("UA-1", { state: "issue", state_reason: "payment" })] });
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), { written: 1, skipped: [] });
  const rows = await stored(env);
  assert.equal(rows.length, 1);
  const { at, ...rest } = rows[0];
  assert.deepEqual(rest, { account_name: "UA-1", day: TODAY, state: "issue", state_reason: "payment",
    spend: 12.5, leads: 3, ftd: 1, currency: "USD", user_email: A });
  assert.match(at, /^\d{4}-\d{2}-\d{2}T/);
});

test("another buyer's account is not_yours, his row is unchanged, own rows in the same call are written", async () => {
  const env = await makeEnv();
  assert.equal((await post(env, await keyFor(env, B), { rows: [row("UA-2", { spend: 7 })] })).status, 200);
  const before = await stored(env);
  const res = await post(env, await keyFor(env, A), { rows: [row("UA-1"), row("UA-2", { spend: 999 }), row("UA-3")] });
  assert.deepEqual(await res.json(), { written: 2, skipped: [{ account_name: "UA-2", reason: "not_yours" }] });
  const after = await stored(env);
  assert.deepEqual(after.find((r) => r.account_name === "UA-2"), before[0]);
  assert.deepEqual(after.map((r) => [r.account_name, r.user_email]), [["UA-1", A], ["UA-2", B], ["UA-3", A]]);
});

test("unknown account (never assigned to anyone) is not_yours", async () => {
  const env = await makeEnv();
  const res = await post(env, await keyFor(env, A), { rows: [row("UA-404")] });
  assert.deepEqual(await res.json(), { written: 0, skipped: [{ account_name: "UA-404", reason: "not_yours" }] });
  assert.deepEqual(await stored(env), []);
});

test("after a transfer A -> B only B can write; B's write replaces A's row for the day", async () => {
  const env = await makeEnv();
  const keyA = await keyFor(env, A);
  const keyB = await keyFor(env, B);
  assert.deepEqual(await (await post(env, keyA, { rows: [row("UA-1", { spend: 1 })] })).json(), { written: 1, skipped: [] });
  await assignTo(env, A, "UA-1", "2026-01-01T00:00:00Z");   // снято у A
  await assignTo(env, B, "UA-1");                            // назначено B
  assert.deepEqual(await (await post(env, keyA, { rows: [row("UA-1", { spend: 50 })] })).json(),
    { written: 0, skipped: [{ account_name: "UA-1", reason: "not_yours" }] });
  assert.equal((await stored(env))[0].spend, 1);
  assert.deepEqual(await (await post(env, keyB, { rows: [row("UA-1", { spend: 2 })] })).json(), { written: 1, skipped: [] });
  const rows = await stored(env);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].spend, 2);
  assert.equal(rows[0].user_email, B);
});

test("two active assignees (seed or double assignment): the second cannot overwrite the first one's row", async () => {
  const env = await makeEnv();
  const keyA = await keyFor(env, A);
  assert.deepEqual(await (await post(env, keyA, { rows: [row("UA-1", { spend: 1 })] })).json(), { written: 1, skipped: [] });
  // Новый юзер сидит себе UA-1, пока UA-1 всё ещё активно назначен A.
  const C = "buyer.three@example.com";
  await env.DB.prepare("INSERT INTO users (email, role, created_at) VALUES (?, 'buyer', 'x')").bind(C).run();
  const keyC = await keyFor(env, C);
  const seed = await worker.fetch(new Request("https://hub/v1/my-accounts/seed", { method: "POST",
    headers: { Authorization: `Bearer ${keyC}` }, body: JSON.stringify({ rows: [{ account_name: "UA-1" }] }) }), env);
  assert.equal(seed.status, 200);
  const before = await stored(env);
  assert.deepEqual(await (await post(env, keyC, { rows: [row("ua-1", { state: "dead", spend: 0 })] })).json(),
    { written: 0, skipped: [{ account_name: "ua-1", reason: "not_yours" }] });
  assert.deepEqual(await stored(env), before);
  // A по-прежнему обновляет свою строку; на новый день C может записать свою, но не перетереть её потом A.
  assert.deepEqual(await (await post(env, keyA, { rows: [row("UA-1", { spend: 3 })] })).json(), { written: 1, skipped: [] });
  assert.equal((await stored(env))[0].spend, 3);
  assert.deepEqual(await (await post(env, keyC, { rows: [row("UA-1", { day: dayOf(-1), spend: 8 })] })).json(), { written: 1, skipped: [] });
  assert.deepEqual(await (await post(env, keyA, { rows: [row("UA-1", { day: dayOf(-1), spend: 9 })] })).json(),
    { written: 0, skipped: [{ account_name: "UA-1", reason: "not_yours" }] });
});

test("a removed assignment with no new assignee is not_yours", async () => {
  const env = await makeEnv();
  await assignTo(env, A, "UA-1", "2026-01-01T00:00:00Z");
  const res = await post(env, await keyFor(env, A), { rows: [row("UA-1")] });
  assert.deepEqual(await res.json(), { written: 0, skipped: [{ account_name: "UA-1", reason: "not_yours" }] });
});

test("team lead and admin get no exemption: not_yours for accounts not assigned to them, own accounts written", async () => {
  const env = await makeEnv();
  await assignTo(env, LEAD, "UA-L");
  for (const who of [LEAD, ADMIN]) {
    const res = await post(env, await keyFor(env, who), { rows: [row("UA-1"), row("UA-2")] });
    assert.deepEqual(await res.json(), { written: 0, skipped: [
      { account_name: "UA-1", reason: "not_yours" }, { account_name: "UA-2", reason: "not_yours" }] });
  }
  assert.deepEqual(await stored(env), []);
  assert.deepEqual(await (await post(env, await keyFor(env, LEAD), { rows: [row("UA-L")] })).json(), { written: 1, skipped: [] });
});

test("owner key is not a user key: 401", async () => {
  const env = await makeEnv();
  assert.equal((await post(env, env.OWNER_KEY, { rows: [row("UA-1")] })).status, 401);
});

test("no key, bad key, disabled user: 401 and nothing written", async () => {
  const env = await makeEnv();
  const keyA = await keyFor(env, A);
  assert.equal((await post(env, null, { rows: [row("UA-1")] })).status, 401);
  assert.equal((await post(env, "garbage", { rows: [row("UA-1")] })).status, 401);
  await env.DB.prepare("UPDATE users SET disabled = 1 WHERE email = ?").bind(A).run();
  const res = await post(env, keyA, { rows: [row("UA-1")] });
  assert.equal(res.status, 401);
  assert.deepEqual(await stored(env), []);
});

test("more than 500 rows: 400 and nothing written", async () => {
  const env = await makeEnv();
  assert.equal(MAX_ROWS, 500);
  const rows = Array.from({ length: MAX_ROWS + 1 }, () => row("UA-1"));
  const res = await post(env, await keyFor(env, A), { rows });
  assert.equal(res.status, 400);
  assert.deepEqual(await stored(env), []);
  const ok = await post(env, await keyFor(env, A), { rows: rows.slice(0, MAX_ROWS) });
  assert.equal(ok.status, 200);
});

test("bad body: 400 for bad json, missing or empty rows, non-list rows, extra top-level key", async () => {
  const env = await makeEnv();
  const key = await keyFor(env, A);
  for (const body of ["{not json", {}, { rows: [] }, { rows: "x" }, { rows: [row("UA-1")], proxy_host: "h" }, [row("UA-1")]]) {
    const res = await post(env, key, body);
    assert.equal(res.status, 400, JSON.stringify(body));
  }
  assert.deepEqual(await stored(env), []);
});

test("bad rows are invalid, the rest are written", async () => {
  const env = await makeEnv();
  const bad = [
    row("UA-1", { state: "paused" }),
    row("UA-1", { spend: -1 }),
    row("UA-1", { leads: -2 }),
    row("UA-1", { ftd: 1.5 }),
    row("UA-1", { spend: "12" }),
    row("UA-1", { day: dayOf(2) }),
    row("UA-1", { day: dayOf(-9) }),
    row("UA-1", { day: "2026-13-40" }),
    row("UA-1", { day: "yesterday" }),
    row("UA-1", { proxy_host: "10.0.0.1" }),
    row("UA-1", { tracking_link: "https://t.example.com/x" }),
    row("UA-1", { extra: 1 }),
    row("UA-1", { currency: "dollars" }),
    row("UA-1", { state_reason: "x".repeat(201) }),
    { ...row("UA-1"), state: undefined },
    row("", {}),
    row("x".repeat(201)),
    "not a row",
    null,
  ];
  const res = await post(env, await keyFor(env, A), { rows: [...bad, row("UA-3", { spend: 4 })] });
  assert.equal(res.status, 200);
  const out = await res.json();
  assert.equal(out.written, 1);
  assert.equal(out.skipped.length, bad.length);
  assert.ok(out.skipped.every((s) => s.reason === "invalid"), JSON.stringify(out.skipped));
  assert.deepEqual((await stored(env)).map((r) => [r.account_name, r.spend]), [["UA-3", 4]]);
});

test("optional fields may be missing or null; zero numbers are fine; days back to 7 days ago are accepted", async () => {
  const env = await makeEnv();
  const res = await post(env, await keyFor(env, A), { rows: [
    { account_name: "UA-1", day: dayOf(-7), state: "unknown" },
    row("UA-3", { spend: 0, leads: 0, ftd: 0, currency: null, state_reason: null, day: dayOf(-1) }),
  ] });
  assert.deepEqual(await res.json(), { written: 2, skipped: [] });
  const rows = await stored(env);
  assert.deepEqual(rows.map((r) => [r.account_name, r.day, r.state, r.spend, r.leads, r.ftd, r.currency]),
    [["UA-1", dayOf(-7), "unknown", null, null, null, null], ["UA-3", dayOf(-1), "active", 0, 0, 0, null]]);
});

test("every allowed state is accepted", async () => {
  const env = await makeEnv();
  const key = await keyFor(env, A);
  for (const [i, state] of ["active", "issue", "dead", "new", "unknown"].entries()) {
    const res = await post(env, key, { rows: [row("UA-1", { state, day: dayOf(-i) })] });
    assert.deepEqual(await res.json(), { written: 1, skipped: [] }, state);
  }
});

test("name match is case-insensitive and the row keeps the assigned spelling", async () => {
  const env = await makeEnv();
  const res = await post(env, await keyFor(env, A), { rows: [row("ua-1", { spend: 3 })] });
  assert.deepEqual(await res.json(), { written: 1, skipped: [] });
  assert.deepEqual((await stored(env)).map((r) => r.account_name), ["UA-1"]);
});

test("a second write for the same account and day replaces the first", async () => {
  const env = await makeEnv();
  const key = await keyFor(env, A);
  await post(env, key, { rows: [row("UA-1", { spend: 1, state: "active" })] });
  await post(env, key, { rows: [row("Ua-1", { spend: 9, state: "dead" })] });
  const rows = await stored(env);
  assert.equal(rows.length, 1);
  assert.deepEqual([rows[0].account_name, rows[0].spend, rows[0].state], ["UA-1", 9, "dead"]);
});

test("the same account and day twice in one call: the last row wins, every row is counted", async () => {
  const env = await makeEnv();
  const res = await post(env, await keyFor(env, A), { rows: [row("UA-1", { spend: 1 }), row("ua-1", { spend: 5 })] });
  assert.deepEqual(await res.json(), { written: 2, skipped: [] });
  assert.deepEqual((await stored(env)).map((r) => r.spend), [5]);
});

test("different days of one account are separate rows", async () => {
  const env = await makeEnv();
  const res = await post(env, await keyFor(env, A), { rows: [row("UA-1"), row("UA-1", { day: dayOf(-1) })] });
  assert.deepEqual(await res.json(), { written: 2, skipped: [] });
  assert.equal((await stored(env)).length, 2);
});

test("retention: pruneSnapshots deletes rows older than 120 days and keeps the rest", async () => {
  const env = await makeEnv();
  assert.equal(RETENTION_DAYS, 120);
  const ins = (name, day) => env.DB.prepare(
    "INSERT INTO account_snapshots (account_name, day, state, user_email, at) VALUES (?, ?, 'active', ?, 'x')").bind(name, day, A).run();
  const now = Date.parse("2026-06-01T10:00:00Z");
  await ins("OLD", "2026-01-31");    // 121 день назад
  await ins("EDGE", "2026-02-01");   // ровно 120 дней
  await ins("NEW", "2026-05-31");
  const deleted = await pruneSnapshots(env, now);
  assert.equal(deleted, 1);
  assert.deepEqual((await stored(env)).map((r) => r.account_name), ["EDGE", "NEW"]);
});

test("scheduled handler prunes snapshots even when the bot is not configured", async () => {
  const env = await makeEnv();
  await env.DB.prepare("INSERT INTO account_snapshots (account_name, day, state, user_email, at) VALUES ('OLD', '2000-01-01', 'active', ?, 'x')")
    .bind(A).run();
  await worker.scheduled({ cron: "*/5 * * * *", scheduledTime: Date.now() }, env, {});
  assert.deepEqual(await stored(env), []);
});

const adminCall = (env, path, body) => worker.fetch(new Request(`https://hub${path}`, {
  method: "POST", headers: { Authorization: `Bearer ${env.OWNER_KEY}` }, body: JSON.stringify(body) }), env);

test("transfer through the admin API (/api/assignments/transfer A→B): A is not_yours, B replaces the row", async () => {
  const env = await makeEnv();
  const keyA = await keyFor(env, A);
  const keyB = await keyFor(env, B);
  await post(env, keyA, { rows: [row("UA-1", { spend: 1 })] });
  assert.equal((await adminCall(env, "/api/assignments/transfer", { account_name: "UA-1", from_email: A, to_email: B })).status, 200);
  assert.deepEqual(await (await post(env, keyA, { rows: [row("UA-1", { spend: 50 })] })).json(),
    { written: 0, skipped: [{ account_name: "UA-1", reason: "not_yours" }] });
  assert.deepEqual(await (await post(env, keyB, { rows: [row("UA-1", { spend: 2 })] })).json(), { written: 1, skipped: [] });
  assert.deepEqual((await stored(env)).map((r) => [r.spend, r.user_email]), [[2, B]]);
});

// ACL-3247 O1: the admin API now refuses to assign an account still active at another buyer (409 taken), so the
// double assignment that used to come from "assign to B without removing from A" is made with direct DB rows here
// (the seed route can still produce it). No-clobber must hold: B cannot replace A's row until A is removed.
test("double active assignment (direct DB rows; admin API is 409 taken): B cannot replace A's row until A is removed", async () => {
  const env = await makeEnv();
  const keyA = await keyFor(env, A);
  const keyB = await keyFor(env, B);
  await post(env, keyA, { rows: [row("UA-1", { spend: 1 })] });
  const refused = await adminCall(env, "/api/assignments", { user_email: B, rows: [{ account_name: "UA-1" }] });
  assert.equal(refused.status, 409);
  assert.equal((await refused.json()).error, "taken");
  await assignTo(env, B, "UA-1");
  assert.deepEqual(await (await post(env, keyB, { rows: [row("UA-1", { spend: 2 })] })).json(),
    { written: 0, skipped: [{ account_name: "UA-1", reason: "not_yours" }] });
  assert.deepEqual((await stored(env)).map((r) => [r.spend, r.user_email]), [[1, A]]);
  await assignTo(env, A, "UA-1", "2026-01-01T00:00:00Z");
  assert.deepEqual(await (await post(env, keyB, { rows: [row("UA-1", { spend: 2 })] })).json(), { written: 1, skipped: [] });
  assert.deepEqual((await stored(env)).map((r) => [r.spend, r.user_email]), [[2, B]]);
});

test("written + skipped covers every row; not_yours keeps its own name in a mixed call", async () => {
  const env = await makeEnv();
  const res = await post(env, await keyFor(env, A), { rows: [
    row("UA-1", { state: "bad" }), row("UA-1"), row("ua-1"), row("UA-2"), row("UA-3")] });
  assert.deepEqual(await res.json(), { written: 3, skipped: [
    { account_name: "UA-1", reason: "invalid" }, { account_name: "UA-2", reason: "not_yours" }] });
});

test("names are trimmed; invalid rows report the sent name, or null when there is none", async () => {
  const env = await makeEnv();
  const res = await post(env, await keyFor(env, A), { rows: [row("  UA-1 "), row("UA-9", { spend: -1 }), null] });
  assert.deepEqual(await res.json(), { written: 1, skipped: [
    { account_name: "UA-9", reason: "invalid" }, { account_name: null, reason: "invalid" }] });
  assert.deepEqual((await stored(env)).map((r) => r.account_name), ["UA-1"]);
});

test("a failing prune does not stop the rest of the scheduled run", async () => {
  const env = await makeEnv();
  const real = env.DB.prepare.bind(env.DB);
  env.DB.prepare = (sql) => {
    if (/DELETE FROM account_snapshots/.test(sql)) throw new Error("no such table: account_snapshots");
    return real(sql);
  };
  let botChecked = false;
  Object.defineProperty(env, "TG_BOT_TOKEN", { get() { botChecked = true; return undefined; } });
  const errors = [];
  const origError = console.error;
  console.error = (m) => errors.push(String(m));
  try {
    await worker.scheduled({ cron: "*/5 * * * *", scheduledTime: Date.now() }, env, {});
  } finally {
    console.error = origError;
  }
  assert.ok(botChecked, "runScheduled did not run after the prune failed");
  assert.ok(errors.some((m) => m.includes("snapshots prune")), errors.join("|"));
});
