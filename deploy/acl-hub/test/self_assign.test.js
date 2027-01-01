// ACL-3243: байер сам добавляет себе аккаунты в хаб (POST /v1/my-accounts/add), с проверкой «уже у другого».
import { test } from "node:test";
import assert from "node:assert/strict";
import { FakeD1 } from "./fake-d1.js";
import { makeUserKey } from "../src/users.js";
import { SELF_ADD_MAX_ROWS, selfAddStatements } from "../src/self_assign.js";
import worker from "../src/index.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const OWNER = ["owner", "key", "y".repeat(20)].join("_");
const SECRET = ["user", "secret", "z".repeat(20)].join("_");
const ME = "buyer.one@example.com";
const OTHER = "buyer.two@example.com";
const now = () => Math.floor(Date.now() / 1000);

const makeEnv = () => ({ DB: new FakeD1().applyMigrations(MIGRATIONS), OWNER_KEY: OWNER, USER_KEY_SECRET: SECRET,
  ALLOWED_EMAIL_DOMAINS: "example.com" });
const addUser = (env, email, name = null, disabled = 0) => env.DB.prepare(
  "INSERT INTO users (email, name, role, created_at, disabled) VALUES (?, ?, 'buyer', 'x', ?)")
  .bind(email, name, disabled).run();
const keyFor = async (env, email) => (await makeUserKey(env, email, now())).key;
const assignRow = (env, email, name, { by = "owner", removed = null } = {}) => env.DB.prepare(
  "INSERT INTO account_assignments (user_email, account_name, assigned_by, assigned_at, removed_at) "
  + "VALUES (?, ?, ?, '2026-01-01T00:00:00Z', ?)").bind(email, name, by, removed).run();
const add = (env, key, body, raw) => worker.fetch(new Request("https://hub/v1/my-accounts/add", { method: "POST",
  headers: key ? { Authorization: `Bearer ${key}` } : {},
  body: raw !== undefined ? raw : JSON.stringify(body) }), env);
const rowsOf = async (env, email) => (await env.DB.prepare(
  "SELECT * FROM account_assignments WHERE user_email = ? ORDER BY account_name").bind(email).all()).results;
const allRows = async (env) => (await env.DB.prepare(
  "SELECT user_email, account_name, removed_at FROM account_assignments ORDER BY user_email, account_name").all()).results;
const ROW = (name, extra = {}) => ({ account_name: name, ad_account_id: `act_${name}`, country: "BR", ...extra });

async function setup() {
  const env = makeEnv();
  await addUser(env, ME, "Buyer One");
  await addUser(env, OTHER, "Buyer Two");
  return { env, key: await keyFor(env, ME) };
}

test("added, already_mine and taken in one request; D1 rows match", async () => {
  const { env, key } = await setup();
  await assignRow(env, ME, "Acc Mine");
  await assignRow(env, OTHER, "Acc Taken");
  const res = await add(env, key, { rows: [ROW("Acc New"), ROW("Acc Mine"), ROW("Acc Taken")] });
  assert.equal(res.status, 200);
  const out = await res.json();
  assert.deepEqual(out.results, [
    { account_name: "Acc New", status: "added" },
    { account_name: "Acc Mine", status: "already_mine" },
    { account_name: "Acc Taken", status: "taken", by_name: "Buyer Two" },
  ]);
  assert.deepEqual({ added: out.added, already_mine: out.already_mine, taken: out.taken },
    { added: 1, already_mine: 1, taken: 1 });
  const mine = await rowsOf(env, ME);
  assert.deepEqual(mine.map((r) => r.account_name), ["Acc Mine", "Acc New"]);
  const fresh = mine.find((r) => r.account_name === "Acc New");
  assert.equal(fresh.assigned_by, ME);
  assert.equal(fresh.ad_account_id, "act_Acc New");
  assert.equal(fresh.country, "BR");
  assert.equal(fresh.removed_at, null);
  assert.ok(!Number.isNaN(Date.parse(fresh.assigned_at)));
  // already_mine не перезаписывает строку, назначенную админом.
  assert.equal(mine.find((r) => r.account_name === "Acc Mine").assigned_by, "owner");
  // taken: у другого байера строка как была, у меня её нет.
  assert.deepEqual((await rowsOf(env, OTHER)).map((r) => [r.account_name, r.removed_at]), [["Acc Taken", null]]);
});

test("taken is case-insensitive; a removed row elsewhere does not block", async () => {
  const { env, key } = await setup();
  await assignRow(env, OTHER, "Acc Taken");
  await assignRow(env, OTHER, "Acc Freed", { removed: "2026-02-01T00:00:00Z" });
  const out = await (await add(env, key, { rows: [ROW("acc TAKEN"), ROW("Acc Freed")] })).json();
  assert.deepEqual(out.results, [
    { account_name: "acc TAKEN", status: "taken", by_name: "Buyer Two" },
    { account_name: "Acc Freed", status: "added" },
  ]);
  assert.deepEqual(await allRows(env), [
    { user_email: ME, account_name: "Acc Freed", removed_at: null },
    { user_email: OTHER, account_name: "Acc Freed", removed_at: "2026-02-01T00:00:00Z" },
    { user_email: OTHER, account_name: "Acc Taken", removed_at: null },
  ]);
});

test("already_mine is case-insensitive and does not create a second row", async () => {
  const { env, key } = await setup();
  await assignRow(env, ME, "Acc Mine");
  const out = await (await add(env, key, { rows: [ROW("ACC mine")] })).json();
  assert.deepEqual(out.results, [{ account_name: "ACC mine", status: "already_mine" }]);
  assert.equal((await rowsOf(env, ME)).length, 1);
});

test("my own removed row comes back as added, by me, with the new fields", async () => {
  const { env, key } = await setup();
  await assignRow(env, ME, "Acc Back", { removed: "2026-02-01T00:00:00Z" });
  const out = await (await add(env, key, { rows: [ROW("Acc Back", { page_id: "p9" })] })).json();
  assert.deepEqual(out.results, [{ account_name: "Acc Back", status: "added" }]);
  const [row] = await rowsOf(env, ME);
  assert.equal(row.removed_at, null);
  assert.equal(row.assigned_by, ME);
  assert.equal(row.page_id, "p9");
});

test("taken by a buyer without a name: by_name is null, never the email", async () => {
  const { env, key } = await setup();
  await addUser(env, "nameless@example.com", null);
  await assignRow(env, "nameless@example.com", "Acc X");
  const out = await (await add(env, key, { rows: [ROW("Acc X")] })).json();
  assert.deepEqual(out.results, [{ account_name: "Acc X", status: "taken", by_name: null }]);
});

test("taken reply carries no email anywhere", async () => {
  const { env, key } = await setup();
  await assignRow(env, OTHER, "Acc Taken");
  const text = await (await add(env, key, { rows: [ROW("Acc Taken")] })).text();
  const taken = JSON.parse(text).results[0];
  assert.deepEqual(Object.keys(taken).sort(), ["account_name", "by_name", "status"]);
  assert.ok(!text.includes(OTHER));
  assert.ok(!/@/.test(text));
});

test("the same name twice in one request is added once and reported once", async () => {
  const { env, key } = await setup();
  const out = await (await add(env, key, { rows: [ROW("Acc Dup"), ROW("acc dup")] })).json();
  assert.deepEqual(out.results, [{ account_name: "Acc Dup", status: "added" }]);
  assert.equal((await rowsOf(env, ME)).length, 1);
});

test("no key, bad key, expired key or disabled user -> 401, nothing written", async () => {
  const { env } = await setup();
  await addUser(env, "gone@example.com", "Gone", 1);
  const goneKey = await keyFor(env, "gone@example.com");
  const expired = (await makeUserKey(env, ME, now() - 31 * 86400)).key;
  for (const k of [null, "nonsense", OWNER, expired, goneKey]) {
    const res = await add(env, k, { rows: [ROW("Acc New")] });
    assert.equal(res.status, 401, String(k));
    assert.deepEqual(await res.json(), { error: "unauthorized" });
  }
  assert.deepEqual(await allRows(env), []);
});

test("bad body or bad rows -> 400, nothing written", async () => {
  const { env, key } = await setup();
  const bad = [
    [undefined, "{not json"],
    [{}],
    [{ rows: [] }],
    [{ rows: "x" }],
    [{ rows: [ROW("Acc A"), { ad_account_id: "act_1" }] }],
    [{ rows: [ROW("Acc A"), ROW("Acc B", { proxy_host: "h" })] }],
    [{ rows: [ROW("Acc A"), ROW("Acc B", { tracking_link: "https://t.example.com" })] }],
    [{ rows: [ROW("Acc A"), ["x"]] }],
    [{ rows: [ROW("Acc A"), { account_name: "   " }] }],
    [{ rows: Array.from({ length: SELF_ADD_MAX_ROWS + 1 }, (_, i) => ROW(`Acc ${i}`)) }],
  ];
  for (const [body, raw] of bad) {
    const res = await add(env, key, body, raw);
    assert.equal(res.status, 400, JSON.stringify(body ?? raw).slice(0, 80));
    assert.ok((await res.json()).error);
  }
  assert.deepEqual(await allRows(env), []);
});

test("exactly SELF_ADD_MAX_ROWS rows are accepted", async () => {
  const { env, key } = await setup();
  const res = await add(env, key, { rows: Array.from({ length: SELF_ADD_MAX_ROWS }, (_, i) => ROW(`Acc ${i}`)) });
  assert.equal(res.status, 200);
  assert.equal((await res.json()).added, SELF_ADD_MAX_ROWS);
});

test("other users' routes are untouched: GET only on add path is 404, my-accounts shows the new row", async () => {
  const { env, key } = await setup();
  const get = await worker.fetch(new Request("https://hub/v1/my-accounts/add",
    { headers: { Authorization: `Bearer ${key}` } }), env);
  assert.equal(get.status, 404);
  await add(env, key, { rows: [ROW("Acc New")] });
  const mine = await (await worker.fetch(new Request("https://hub/v1/my-accounts",
    { headers: { Authorization: `Bearer ${key}` } }), env)).json();
  assert.deepEqual(mine.accounts.map((a) => [a.account_name, a.assigned_by]), [["Acc New", ME]]);
});

test("race: another buyer takes the account between check and write -> taken, no second active row", async () => {
  const { env } = await setup();
  const rows = [{ account_name: "Acc Race", ad_account_id: null, page_id: null, page_name: null, country: null,
    multilogin_instance: null, folder_id: null, profile_id: null }];
  // Проверка прошла (аккаунт свободен), затем другой байер успел его взять, затем идёт запись.
  const stmts = selfAddStatements(env, ME, rows, "2026-03-01T00:00:00Z");
  await assignRow(env, OTHER, "acc race");
  const res = await env.DB.batch(stmts);
  assert.equal(res[0].meta.changes, 0);
  assert.deepEqual((await allRows(env)).filter((r) => r.removed_at === null).map((r) => r.user_email), [OTHER]);
});

test("race end to end: lost write is reported as taken, not added", async () => {
  const { env, key } = await setup();
  const realBatch = env.DB.batch.bind(env.DB);
  env.DB.batch = async (stmts) => { await assignRow(env, OTHER, "Acc Race"); return realBatch(stmts); };
  const out = await (await add(env, key, { rows: [ROW("Acc Race")] })).json();
  assert.deepEqual(out.results, [{ account_name: "Acc Race", status: "taken", by_name: "Buyer Two" }]);
  assert.equal(out.added, 0);
  assert.equal(out.taken, 1);
  assert.deepEqual(await rowsOf(env, ME), []);
});

test("KLD aliases are one holder and one entry per request", async () => {
  const { env, key } = await setup();
  await assignRow(env, OTHER, "FacebookMKTOBFLJ33 SA");
  await assignRow(env, ME, "KLD_BFM_901");
  const rows = ["KLD_BFL_j33", "FacebookMKTOBFM901", "KLD_BFL_J330", "FacebookMKTOBFLj330", "KLD_BFM_J33", "FacebookMKTOBFLJ33"];
  const res = await add(env, key, { rows: rows.map((name) => ROW(name)) });
  assert.equal(res.status, 200);
  assert.deepEqual((await res.json()).results, [
    { account_name: rows[0], status: "taken", by_name: "Buyer Two" },
    { account_name: rows[1], status: "already_mine" },
    { account_name: rows[2], status: "added" },
    { account_name: rows[3], status: "already_mine" },
    { account_name: rows[4], status: "added" },
    { account_name: rows[5], status: "taken", by_name: "Buyer Two" },
  ]);
  assert.deepEqual((await rowsOf(env, ME)).map((r) => r.account_name).sort(), [rows[2], "KLD_BFM_901", rows[4]]);
});

test("an alternate KLD spelling acquired before the batch blocks both the write and its audit", async () => {
  const { env, key } = await setup();
  const batch = env.DB.batch.bind(env.DB);
  env.DB.batch = async (stmts) => {
    await assignRow(env, OTHER, " kld_bfm_902\tSA");
    return batch(stmts);
  };
  const name = "FacebookMKTOBFM902";
  const out = await (await add(env, key, { rows: [ROW(name)] })).json();
  assert.deepEqual(out.results, [{ account_name: name, status: "taken", by_name: "Buyer Two" }]);
  assert.deepEqual(await rowsOf(env, ME), []);
  assert.equal((await env.DB.prepare("SELECT count(*) AS n FROM assignment_log").first()).n, 0);
});

test("D1 failure in the batch -> 500 without partial rows", async () => {
  const { env, key } = await setup();
  env.DB.batch = async () => { throw new Error("D1 down"); };
  const res = await add(env, key, { rows: [ROW("Acc New")] });
  assert.equal(res.status, 500);
  assert.deepEqual(await res.json(), { error: "write failed" });
  assert.deepEqual(await allRows(env), []);
});

test("race: the account became mine between check and write -> already_mine, row not overwritten", async () => {
  const { env, key } = await setup();
  const realBatch = env.DB.batch.bind(env.DB);
  env.DB.batch = async (stmts) => { await assignRow(env, ME, "Acc Race", { by: "owner" }); return realBatch(stmts); };
  const out = await (await add(env, key, { rows: [ROW("Acc Race")] })).json();
  assert.deepEqual(out.results, [{ account_name: "Acc Race", status: "already_mine" }]);
  const [row] = await rowsOf(env, ME);
  assert.equal(row.assigned_by, "owner");
  assert.equal(row.ad_account_id, null);
});

test("write reports no change and nobody holds the account -> retry, never added", async () => {
  const { env, key } = await setup();
  env.DB.batch = async (stmts) => stmts.map(() => ({ success: true, meta: { changes: 0 } }));
  const out = await (await add(env, key, { rows: [ROW("Acc Ghost")] })).json();
  assert.deepEqual(out.results, [{ account_name: "Acc Ghost", status: "retry" }]);
  assert.deepEqual([out.added, out.retry], [0, 1]);
});

test("taken is case-insensitive for Cyrillic names too; dedupe agrees", async () => {
  const { env, key } = await setup();
  await assignRow(env, OTHER, "Аккаунт Бразилия");
  const out = await (await add(env, key, { rows: [ROW("аккаунт БРАЗИЛИЯ"), ROW("Новый"), ROW("НОВЫЙ")] })).json();
  assert.deepEqual(out.results, [
    { account_name: "аккаунт БРАЗИЛИЯ", status: "taken", by_name: "Buyer Two" },
    { account_name: "Новый", status: "added" },
  ]);
  assert.deepEqual((await rowsOf(env, ME)).map((r) => r.account_name), ["Новый"]);
  const again = await (await add(env, key, { rows: [ROW("нОВЫЙ")] })).json();
  assert.deepEqual(again.results, [{ account_name: "нОВЫЙ", status: "already_mine" }]);
});

test("active at me and at another buyer (admin double assign) -> taken, my row untouched", async () => {
  const { env, key } = await setup();
  await assignRow(env, ME, "Acc Both");
  await assignRow(env, OTHER, "acc both");
  const out = await (await add(env, key, { rows: [ROW("Acc Both")] })).json();
  assert.deepEqual(out.results, [{ account_name: "Acc Both", status: "taken", by_name: "Buyer Two" }]);
  assert.equal((await rowsOf(env, ME))[0].assigned_by, "owner");
});

test("two other holders: the one who got it first is reported", async () => {
  const { env, key } = await setup();
  await addUser(env, "buyer.three@example.com", "Buyer Three");
  await env.DB.prepare("INSERT INTO account_assignments (user_email, account_name, assigned_by, assigned_at) "
    + "VALUES (?, 'Acc Two', 'owner', '2026-05-01T00:00:00Z'), (?, 'Acc Two', 'owner', '2026-04-01T00:00:00Z')")
    .bind(OTHER, "buyer.three@example.com").run();
  const out = await (await add(env, key, { rows: [ROW("Acc Two")] })).json();
  assert.deepEqual(out.results, [{ account_name: "Acc Two", status: "taken", by_name: "Buyer Three" }]);
});

test("holder without a users row -> taken with by_name null, no email", async () => {
  const { env, key } = await setup();
  await assignRow(env, "ghost@example.com", "Acc G");
  const text = await (await add(env, key, { rows: [ROW("Acc G")] })).text();
  assert.deepEqual(JSON.parse(text).results, [{ account_name: "Acc G", status: "taken", by_name: null }]);
  assert.ok(!text.includes("ghost"));
});

test("an account held by a disabled buyer stays taken (admin moves it, no silent take-over)", async () => {
  const { env, key } = await setup();
  await addUser(env, "left@example.com", "Left Buyer", 1);
  await assignRow(env, "left@example.com", "Acc Left");
  const out = await (await add(env, key, { rows: [ROW("Acc Left")] })).json();
  assert.deepEqual(out.results, [{ account_name: "Acc Left", status: "taken", by_name: "Left Buyer" }]);
});

test("my removed row while another buyer holds it -> taken, my row stays removed", async () => {
  const { env, key } = await setup();
  await assignRow(env, ME, "Acc Gone", { removed: "2026-02-01T00:00:00Z" });
  await assignRow(env, OTHER, "Acc Gone");
  const out = await (await add(env, key, { rows: [ROW("Acc Gone")] })).json();
  assert.equal(out.results[0].status, "taken");
  assert.equal((await rowsOf(env, ME))[0].removed_at, "2026-02-01T00:00:00Z");
});

test("re-adding my removed row refreshes every field and the time; omitted fields become empty", async () => {
  const { env, key } = await setup();
  await env.DB.prepare("INSERT INTO account_assignments (user_email, account_name, ad_account_id, page_id, country, "
    + "folder_id, assigned_by, assigned_at, removed_at) VALUES (?, 'Acc Back', 'act_old', 'p_old', 'US', 'f_old', "
    + "'owner', '2026-01-01T00:00:00Z', '2026-02-01T00:00:00Z')").bind(ME).run();
  await add(env, key, { rows: [ROW("Acc Back")] });
  const [row] = await rowsOf(env, ME);
  assert.deepEqual([row.ad_account_id, row.country, row.page_id, row.folder_id, row.assigned_by, row.removed_at],
    ["act_Acc Back", "BR", null, null, ME, null]);
  assert.notEqual(row.assigned_at, "2026-01-01T00:00:00Z");
});

test("names are trimmed; the first of two spellings is the one written", async () => {
  const { env, key } = await setup();
  const out = await (await add(env, key, { rows: [ROW(" Acc New "), { account_name: "ACC NEW", ad_account_id: "act_2" }] })).json();
  assert.deepEqual(out.results, [{ account_name: "Acc New", status: "added" }]);
  const [row] = await rowsOf(env, ME);
  assert.deepEqual([row.account_name, row.ad_account_id], ["Acc New", "act_ Acc New"]);
});

test("mixed request where only one write loses the race keeps input order and counts", async () => {
  const { env, key } = await setup();
  await assignRow(env, OTHER, "Acc Pre");
  const realBatch = env.DB.batch.bind(env.DB);
  env.DB.batch = async (stmts) => { await assignRow(env, OTHER, "Acc Race"); return realBatch(stmts); };
  const out = await (await add(env, key, { rows: [ROW("Acc Pre"), ROW("Acc A"), ROW("Acc Race"), ROW("Acc B")] })).json();
  assert.deepEqual(out.results.map((r) => [r.account_name, r.status]),
    [["Acc Pre", "taken"], ["Acc A", "added"], ["Acc Race", "taken"], ["Acc B", "added"]]);
  assert.deepEqual([out.added, out.taken, out.retry], [2, 2, 0]);
  assert.deepEqual((await rowsOf(env, ME)).map((r) => r.account_name), ["Acc A", "Acc B"]);
});

test("one read before the write and one batch, whatever the number of rows", async () => {
  const { env, key } = await setup();
  let reads = 0, batches = 0;
  const realPrepare = env.DB.prepare.bind(env.DB);
  const realBatch = env.DB.batch.bind(env.DB);
  env.DB.prepare = (sql) => { if (/^SELECT a\.account_name/.test(sql)) reads += 1; return realPrepare(sql); };
  env.DB.batch = async (s) => { batches += 1; return realBatch(s); };
  const res = await add(env, key, { rows: Array.from({ length: SELF_ADD_MAX_ROWS }, (_, i) => ROW(`Acc ${i}`)) });
  assert.equal(res.status, 200);
  assert.deepEqual([reads, batches], [1, 1]);
});

test("re-read after the write fails: written rows stay added, lost rows are retry, reply is JSON 200", async () => {
  const { env, key } = await setup();
  const realBatch = env.DB.batch.bind(env.DB);
  const realPrepare = env.DB.prepare.bind(env.DB);
  env.DB.batch = async (stmts) => {
    await assignRow(env, OTHER, "Acc Race");
    const out = await realBatch(stmts);
    env.DB.prepare = (sql) => { if (/^SELECT a\.account_name/.test(sql)) throw new Error("D1 down"); return realPrepare(sql); };
    return out;
  };
  const res = await add(env, key, { rows: [ROW("Acc A"), ROW("Acc Race")] });
  assert.equal(res.status, 200);
  assert.deepEqual((await res.json()).results, [
    { account_name: "Acc A", status: "added" }, { account_name: "Acc Race", status: "retry" }]);
});

test("the check read fails -> 500 JSON, nothing written", async () => {
  const { env, key } = await setup();
  const realPrepare = env.DB.prepare.bind(env.DB);
  env.DB.prepare = (sql) => { if (/^SELECT a\.account_name/.test(sql)) throw new Error("D1 down"); return realPrepare(sql); };
  const res = await add(env, key, { rows: [ROW("Acc New")] });
  assert.equal(res.status, 500);
  assert.deepEqual(await res.json(), { error: "read failed" });
  env.DB.prepare = realPrepare;
  assert.deepEqual(await allRows(env), []);
});

// ACL-3328 with ACL-3498: Web asks with {share: true}; the two KLD spellings are still one account.
test("Web share: the other KLD spelling of the buyer's own account adds no second row", async () => {
  const { env, key } = await setup();
  await assignRow(env, ME, "KLD_BFL_J40");
  const rows = [ROW("FacebookMKTOBFLJ40"), ROW("KLD_BFM_J41", { ad_account_id: "41" }), ROW("FacebookMKTOBFMJ41", { ad_account_id: "41" })];
  const out = await (await add(env, key, { rows, share: true })).json();
  assert.deepEqual(out.results.map((r) => r.status), ["already_mine", "added", "already_mine"]);
  assert.deepEqual((await rowsOf(env, ME)).map((r) => r.account_name).sort(), ["KLD_BFL_J40", "KLD_BFM_J41"]);
});

test("Web share: a concurrent change answers retry for both spellings", async () => {
  const { env, key } = await setup();
  const batch = env.DB.batch.bind(env.DB);
  let calls = 0;
  env.DB.batch = async (stmts) => {
    if (++calls === 2) await assignRow(env, OTHER, "ELSE1");
    return batch(stmts);
  };
  const rows = [ROW("KLD_BFL_J50", { ad_account_id: "50" }), ROW("FacebookMKTOBFLJ50", { ad_account_id: "50" })];
  const res = await add(env, key, { rows, share: true });
  assert.equal(res.status, 200);
  const out = await res.json();
  assert.deepEqual(out.results.map((r) => [r.account_name, r.status]), rows.map((r) => [r.account_name, "retry"]));
  assert.equal(out.retry, 2);
  assert.deepEqual(await rowsOf(env, ME), []);
});

test("adding a KLD account voids the old marks of both of its spellings", async () => {
  const { env, key } = await setup();
  const mark = (email, name) => env.DB.prepare(
    "INSERT INTO user_hidden (user_email, account_name, hidden, updated_at) VALUES (?, ?, 1, '2026-06-01T00:00:00.000Z')")
    .bind(email, name).run();
  const marked = async (email) => (await env.DB.prepare(
    "SELECT account_name FROM user_hidden WHERE user_email = ? AND hidden = 1 ORDER BY account_name")
    .bind(email).all()).results.map((r) => r.account_name);
  for (const name of ["KLD_BFL_J60", "FacebookMKTOBFLJ60", "FacebookMKTOBFLJ600", "KLD_BFM_J61"]) await mark(ME, name);
  await mark(OTHER, "KLD_BFL_J60");
  // Written now: the mark under the spelling that was not sent goes too.
  assert.equal((await (await add(env, key, { rows: [ROW("KLD_BFL_J60")] })).json()).added, 1);
  assert.deepEqual(await marked(ME), ["FacebookMKTOBFLJ600", "KLD_BFM_J61"]);
  // Nothing to write (already the person's under the other spelling): both marks still go.
  await assignRow(env, ME, "KLD_BFM_J61");
  await mark(ME, "FacebookMKTOBFMJ61");
  assert.equal((await (await add(env, key, { rows: [ROW("FacebookMKTOBFMJ61")] })).json()).already_mine, 1);
  assert.deepEqual(await marked(ME), ["FacebookMKTOBFLJ600"]);
  assert.deepEqual(await marked(OTHER), ["KLD_BFL_J60"]);
});

test("ACL-3720: a new name that differs from an existing one only by spaces is refused and nothing is written", async () => {
  const { env, key } = await setup();
  await assignRow(env, ME, "Acc  Mine");
  await assignRow(env, OTHER, "Acc  Taken");
  await assignRow(env, ME, "Acc  Gone", { removed: "2026-02-01" });
  await assignRow(env, ME, "Acc Gone", { removed: "2026-02-01" });
  const before = await allRows(env);
  const out = await (await add(env, key, { rows: [ROW("Acc Mine"), ROW("acc taken")] })).json();
  assert.deepEqual(out.results, [
    { account_name: "Acc Mine", status: "taken", by_name: "Buyer One", similar_to: "Acc  Mine" },
    { account_name: "acc taken", status: "taken", by_name: "Buyer Two", similar_to: "Acc  Taken" },
  ]);
  assert.deepEqual(await allRows(env), before);
  // Their own stored row comes back, and another spelling by letter case is the same account as before.
  const again = await (await add(env, key, { rows: [ROW("Acc Gone"), ROW("acc  mine")] })).json();
  assert.deepEqual(again.results.map((r) => r.status), ["added", "already_mine"]);
});

test("ACL-3720: an admin cannot assign a twin name; Web still shares an account under another spacing", async () => {
  const { env, key } = await setup();
  await assignRow(env, OTHER, "Acc  Taken");
  const assign = (rows, share) => worker.fetch(new Request("https://hub/api/assignments", { method: "POST",
    headers: { Authorization: `Bearer ${OWNER}` }, body: JSON.stringify({ user_email: ME, rows, ...(share ? { share } : {}) }) }), env);
  const refused = await assign([{ account_name: "Acc Taken" }]);
  assert.equal(refused.status, 409);
  assert.match((await refused.json()).error, /"Acc {2}Taken" already exists/);
  assert.equal((await rowsOf(env, ME)).length, 0);
  const shared = await (await add(env, key, { share: true, rows: [{ account_name: "Acc Taken" }] })).json();
  assert.equal(shared.results[0].status, "added");
});

test("ACL-3726: a twin by letter case only makes no second row", async () => {
  const { env, key } = await setup();
  await assignRow(env, OTHER, "Acc Taken");
  await assignRow(env, ME, "Acc Mine");
  const before = await allRows(env);
  const out = await (await add(env, key, { rows: [ROW("ACC TAKEN"), ROW("ACC MINE")] })).json();
  assert.deepEqual(out.results, [
    { account_name: "ACC TAKEN", status: "taken", by_name: "Buyer Two" },
    { account_name: "ACC MINE", status: "already_mine" },
  ]);
  assert.deepEqual(await allRows(env), before);
});

test("ACL-3726: pairs that already exist can still be assigned, edited and removed", async () => {
  const { env, key } = await setup();
  await assignRow(env, ME, "Acc  Pair");
  await assignRow(env, ME, "Acc Pair");
  const post = (path, body, token = key) => worker.fetch(new Request("https://hub" + path,
    { method: "POST", headers: { Authorization: `Bearer ${token}` }, body: JSON.stringify(body) }), env);

  const again = await (await add(env, key, { rows: [ROW("Acc Pair"), ROW("Acc  Pair")] })).json();
  assert.deepEqual(again.results.map((r) => r.status), ["already_mine", "already_mine"]);
  const assigned = await post("/api/assignments", { user_email: ME, rows: [{ account_name: "Acc Pair" }] }, OWNER);
  assert.equal(assigned.status, 200);

  const edited = await post("/v1/my-accounts/binding", { account_name: "Acc  Pair", fields: { page_id: "p1" } });
  assert.equal(edited.status, 200);
  assert.deepEqual((await rowsOf(env, ME)).map((r) => [r.account_name, r.page_id]), [["Acc  Pair", "p1"], ["Acc Pair", null]]);

  const removed = await post("/v1/my-accounts/remove", { account_names: ["Acc Pair"] });
  assert.deepEqual((await removed.json()).removed, ["Acc Pair"]);
  const left = (await rowsOf(env, ME)).filter((r) => !r.removed_at).map((r) => r.account_name);
  assert.deepEqual(left, ["Acc  Pair"]);
});
