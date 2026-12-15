// ACL-3160: FTD из BI — имя аккаунта в BI, приём POST /v1/bi-ftd, привязка FTD к менеджерам.
// Имена, аккаунты и ад-сеты — выдуманные.
import { test, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { FakeD1 } from "./fake-d1.js";
import worker from "../src/index.js";
import { addRun } from "./bi-helpers.js";
import { BI_ALIAS_RULES, MAX_BODY, MAX_STMTS, biAlias, biLoaded, dayStatementCount, ftdBetween, lastLoadedDay, loadAttribution, loadBuyers, metaStatementCount } from "../src/bi.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const KEY = "bipush_" + "k".repeat(30);

// Тесты в сеть не ходят: любой fetch — ошибка теста.
let realFetch;
beforeEach(() => { realFetch = globalThis.fetch; globalThis.fetch = async (url) => { throw new Error(`network in test: ${url}`); }; });
afterEach(() => { globalThis.fetch = realFetch; });

const makeEnv = (extra = {}) => ({ DB: new FakeD1().applyMigrations(MIGRATIONS), BI_PUSH_KEY: KEY, ...extra });

const push = (env, body, { key = KEY, raw = null } = {}) => worker.fetch(new Request("https://hub/v1/bi-ftd", {
  method: "POST", headers: { "content-type": "application/json", ...(key ? { Authorization: `Bearer ${key}` } : {}) },
  body: raw ?? JSON.stringify(body) }), env);
const day = (d, rows, extra = {}) => ({ day: d, rows_total: 500, ftd_total: rows.reduce((s, r) => s + r.ftds, 0), rows, ...extra });
const payload = (days) => ({ loaded_at: "2026-12-10T09:06:25+02:00", days });
const sumRows = async (env) => (await env.DB.prepare("SELECT coalesce(sum(ftds), 0) AS n FROM bi_ftd").first("n"));

// ── T1: имя аккаунта в BI ──
test("biAlias maps ACL account labels to BI aliases", () => {
  assert.equal(biAlias("FacebookTst100 - Alpha Beta"), "FacebookTst100");
  assert.equal(biAlias("KLD_BFL_Z98"), "FacebookMKTOBFLZ98");
  assert.equal(biAlias("KLD_BFM_997"), "FacebookMKTOBFM997");
  assert.equal(biAlias("kld_bfm_997"), "FacebookMKTOBFM997");
  assert.equal(biAlias("FacebookMKTOBFM997"), "FacebookMKTOBFM997");
  assert.equal(biAlias(""), "");
  assert.equal(biAlias(null), "");
});

test("every account_name_rules.json rule is in BI_ALIAS_RULES", () => {
  const cfg = JSON.parse(readFileSync(new URL("../../../config/account_name_rules.json", import.meta.url), "utf8"));
  assert.ok(cfg.rules.length >= 2);
  for (const rule of cfg.rules) {
    const kld = rule.prefixes.find((p) => !/^facebook/i.test(p));
    const fb = rule.prefixes.find((p) => /^facebook/i.test(p));
    assert.ok(kld && fb, `rule ${rule.name} has both forms`);
    assert.ok(BI_ALIAS_RULES.some(([from, to]) => from.toLowerCase() === kld.toLowerCase() && to.toLowerCase() === fb.toLowerCase()),
      `rule ${rule.name} missing in BI_ALIAS_RULES`);
    assert.equal(biAlias(`${kld}X1`).toLowerCase(), `${fb}X1`.toLowerCase());
  }
});

// ── T2: приём ──
test("push: 503 without secret, 401 wrong key, 413 big body, 400 bad shape", async () => {
  assert.equal((await push(makeEnv({ BI_PUSH_KEY: "" }), payload([]))).status, 503);
  const env = makeEnv();
  assert.equal((await push(env, payload([]), { key: "wrong_" + "x".repeat(30) })).status, 401);
  assert.equal((await push(env, payload([]), { key: "" })).status, 401);
  assert.equal((await push(env, null, { raw: "x".repeat(600 * 1024) })).status, 413);
  const ok = day("2026-12-09", [{ alias: "FacebookTst100", adset: "CL_x_1", ftds: 1 }]);
  const bad = [
    "not json",
    JSON.stringify({ ...payload([ok]), extra: 1 }),
    JSON.stringify(payload([{ ...ok, extra: 1 }])),
    JSON.stringify(payload([{ ...ok, rows: [{ alias: "FacebookTst100", adset: "CL_x_1", ftds: 1, cm: 5 }] }])),
    JSON.stringify(payload([{ ...ok, day: "2026-12-9" }])),
    JSON.stringify(payload([{ ...ok, rows: [{ alias: "", adset: "CL_x_1", ftds: 1 }] }])),
    JSON.stringify(payload([{ ...ok, rows: [{ alias: "FacebookTst100", adset: "CL_x_1", ftds: 0 }] }])),
    JSON.stringify(payload([{ ...ok, rows: [{ alias: "FacebookTst100", adset: "CL_x_1", ftds: 1.5 }] }])),
    JSON.stringify(payload([{ ...ok, rows_total: -1 }])),
    JSON.stringify(payload([ok, ok])),
    JSON.stringify(payload(Array.from({ length: 41 }, (_, i) => day(new Date(Date.UTC(2026, 10, 1 + i)).toISOString().slice(0, 10), [])))),
    JSON.stringify(payload([day("2026-12-09", Array.from({ length: 3001 }, (_, i) => ({ alias: "FacebookTst100", adset: `A${i}`, ftds: 1 })))])),
    JSON.stringify({ days: [ok] }),
  ];
  for (const raw of bad) assert.equal((await push(env, null, { raw })).status, 400, raw.slice(0, 120));
  assert.equal(await sumRows(env), 0, "nothing stored from rejected pushes");
});

test("push stores rows and loads; a replay is idempotent", async () => {
  const env = makeEnv();
  const body = payload([day("2026-12-08", []), day("2026-12-09", [
    { alias: "FacebookTst100", adset: "CL_x_1", ftds: 2 }, { alias: "facebooktst100", adset: "cl_x_1", ftds: 1 },
    { alias: "FacebookTst100", adset: "Unknown", ftds: 1 }])]);
  const res = await push(env, body);
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), { ok: true, days: 2, rows: 2, accounts: 0, cms: 0 });
  assert.equal(await sumRows(env), 4, "rows differing only in case are summed");
  assert.equal(await biLoaded(env, "2026-12-08"), true, "a 0-FTD day still marks BI as loaded");
  assert.equal(await biLoaded(env, "2026-12-07"), false);
  const load = await env.DB.prepare("SELECT * FROM bi_loads WHERE day = '2026-12-09'").first();
  assert.equal(load.loaded_at, "2026-12-10T09:06:25+02:00");
  assert.equal(load.ftd_total, 4);
  await push(env, body);
  assert.equal(await sumRows(env), 4);
  assert.equal((await env.DB.prepare("SELECT count(*) AS n FROM bi_loads").first("n")), 2);
});

test("M7: a recount replaces the day's rows, never adds to them", async () => {
  const env = makeEnv();
  await push(env, payload([day("2026-12-03", [{ alias: "FacebookTst100", adset: "CL_x_1", ftds: 2 }])]));
  await push(env, payload([day("2026-12-03", [{ alias: "FacebookTst100", adset: "CL_x_1", ftds: 1 },
    { alias: "FacebookTst100", adset: "CL_x_2", ftds: 1 }])]));
  assert.equal(await sumRows(env), 2);
  const rows = (await env.DB.prepare("SELECT adset_name, ftds FROM bi_ftd ORDER BY adset_name").all()).results;
  assert.deepEqual(rows.map((r) => [r.adset_name, r.ftds]), [["CL_x_1", 1], ["CL_x_2", 1]]);
});

test("M4: a push for days 8–9 keeps days 1–7; a removed row disappears only from its day", async () => {
  const env = makeEnv();
  const early = Array.from({ length: 7 }, (_, i) => day(`2026-12-0${i + 1}`, [{ alias: "FacebookTst100", adset: "CL_x_1", ftds: 1 }]));
  await push(env, payload([...early, day("2026-12-08", [{ alias: "FacebookTst100", adset: "CL_x_9", ftds: 5 }])]));
  await push(env, payload([day("2026-12-08", []), day("2026-12-09", [{ alias: "FacebookTst100", adset: "CL_x_1", ftds: 1 }])]));
  assert.equal(await sumRows(env), 8);
  assert.equal((await env.DB.prepare("SELECT count(*) AS n FROM bi_ftd WHERE day = '2026-12-08'").first("n")), 0);
});

// Каждый запрос к D1 проходит через raw.prepare фейка: это и есть счёт «запросов на вызов» D1.
function countQueries(env) {
  const raw = env.DB.raw;
  const orig = raw.prepare.bind(raw);
  const c = { n: 0 };
  raw.prepare = (sql) => { c.n++; return orig(sql); };
  return c;
}
// Как режет окно скрипт: дни подряд, пока операторы пуша ≤ MAX_STMTS.
function splitByBudget(days) {
  const out = [];
  let cur = [], n = 0;
  for (const d of days) {
    const k = dayStatementCount(d.rows.length);
    if (cur.length && n + k > MAX_STMTS) { out.push(cur); cur = []; n = 0; }
    cur.push(d); n += k;
  }
  if (cur.length) out.push(cur);
  return out;
}
const window38 = (rowsPerDay) => Array.from({ length: 38 }, (_, i) => day(new Date(Date.UTC(2026, 10, 2 + i)).toISOString().slice(0, 10),
  Array.from({ length: rowsPerDay }, (_, k) => ({ alias: `FacebookTst${k}`, adset: "CL_x_1", ftds: 1 }))));

test("F6: a 38-day × 60-row window fits the D1 Free limit only as several pushes, each ≤ 45 queries", async () => {
  const env = makeEnv();
  const days = window38(60);
  const whole = await push(env, payload(days));
  assert.equal(whole.status, 413, "one push of the whole window would need ~190 D1 statements");
  assert.match((await whole.json()).error, /D1 statements, limit 45; send fewer days per push/);
  assert.equal(await sumRows(env), 0, "nothing written");
  const parts = splitByBudget(days);
  assert.ok(parts.length > 1);
  for (const part of parts) {
    const c = countQueries(env);
    assert.equal((await push(env, payload(part))).status, 200);
    assert.ok(c.n <= MAX_STMTS, `one push used ${c.n} D1 queries`);
    assert.ok(c.n < 50, "under the Workers Free limit of 50 per invocation");
  }
  assert.equal(await sumRows(env), 38 * 60);
  assert.equal(await env.DB.prepare("SELECT count(*) AS n FROM bi_loads").first("n"), 38);
});

test("F6: the budget is exact: 45 statements pass, 46 are refused", async () => {
  const env = makeEnv();
  const rows = (n) => Array.from({ length: n }, (_, k) => ({ alias: `FacebookTst${k}`, adset: "CL_x_1", ftds: 1 }));
  // 1 день × 860 строк = 2 + 43 = 45 операторов
  assert.equal((await push(env, payload([day("2026-12-09", rows(860))]))).status, 200);
  assert.equal((await push(env, payload([day("2026-12-09", rows(861))]))).status, 413);
  assert.equal(await sumRows(env), 860, "the refused push changed nothing");
});

test("F7b: a D1 failure in the second push keeps the first push's days new and its own days old", async () => {
  const env = makeEnv();
  const r = (n) => [{ alias: "FacebookTst100", adset: "CL_x_1", ftds: n }];
  await push(env, payload([day("2026-12-01", r(1)), day("2026-12-02", r(1)), day("2026-12-08", r(1)), day("2026-12-09", r(1))]));
  assert.equal((await push(env, payload([day("2026-12-01", r(5)), day("2026-12-02", r(5))]))).status, 200);
  const orig = env.DB.batch.bind(env.DB);
  env.DB.batch = async (stmts) => orig([...stmts, env.DB.prepare("INSERT INTO no_such_table VALUES (1)")]);   // сбой внутри транзакции
  const res = await push(env, payload([day("2026-12-08", r(7)), day("2026-12-09", r(7))]));
  assert.equal(res.status, 503);
  env.DB.batch = orig;
  const per = async (d) => env.DB.prepare("SELECT sum(ftds) AS n FROM bi_ftd WHERE day = ?").bind(d).first("n");
  assert.deepEqual([await per("2026-12-01"), await per("2026-12-02")], [5, 5], "first push: new");
  assert.deepEqual([await per("2026-12-08"), await per("2026-12-09")], [1, 1], "failed push: old, not half-written");
});

test("N4: the 512 KB limit counts bytes, not characters", async () => {
  const env = makeEnv();
  const body = JSON.stringify(payload([])) + " ".repeat(10) + "я".repeat(300 * 1024);   // 300 K знаков, 600 KB
  assert.ok(body.length < MAX_BODY && new TextEncoder().encode(body).length > MAX_BODY);
  assert.equal((await push(env, null, { raw: body })).status, 413);
});

// ── T3: привязка ──
async function fixture(env) {
  await addRun(env, { manager: "Manager A", account: "FacebookTst100 - Alpha", adsets: ["CL_x_1"] });
  await addRun(env, { manager: "Manager A", account: "KLD_BFM_996", adsets: ["CL_x_1"] });
  await addRun(env, { manager: "Manager B", account: "FacebookTst200 - Beta", adsets: ["CL_x_1"] });
  await push(env, payload([day("2026-12-09", [
    { alias: "FacebookTst100", adset: "CL_x_1", ftds: 2 }, { alias: "FacebookMKTOBFM996", adset: "cl_X_1", ftds: 1 },
    { alias: "FacebookTst200", adset: "CL_x_1", ftds: 3 }, { alias: "FacebookTst999", adset: "CL_x_1", ftds: 5 }])]));
}
const byMgr = (r) => Object.fromEntries([...r.byManager].map(([m, v]) => [m, { campaign: v.campaign, account: v.account }]));

test("F4: an ad set with no ACM pair on an ACM account is not account FTD (only «Unknown» is)", async () => {
  const env = makeEnv();
  await addRun(env, { manager: "Manager A", account: "FacebookTst100 - Alpha", adsets: ["CL_x_1"] });
  await push(env, payload([day("2026-12-09", [
    { alias: "FacebookTst100", adset: "CL_other", ftds: 4 },        // ад-сет не из ACM: ничей
    { alias: "FacebookTst100", adset: "Unknown", ftds: 1 }])]));    // Unknown: по аккаунту
  const r = await ftdBetween(env, await loadAttribution(env), "2026-12-09", "2026-12-09");
  assert.deepEqual(byMgr(r), { "Manager A": { campaign: 0, account: 1 } });
  assert.equal(r.total, 1, "CL_other is in no manager and not in the total");
});

test("1: FTD match by (account alias, ad set), never by name only", async () => {
  const env = makeEnv();
  await fixture(env);
  const r = await ftdBetween(env, await loadAttribution(env), "2026-12-09", "2026-12-09");
  assert.deepEqual(byMgr(r), { "Manager A": { campaign: 3, account: 0 }, "Manager B": { campaign: 3, account: 0 } });
  assert.equal(r.total, 6, "Tst999 is not an ACM account");
});

test("2: Unknown ad set counts by account; the latest run's manager wins", async () => {
  const env = makeEnv();
  await fixture(env);
  await addRun(env, { manager: "Manager A", account: "FacebookTst300 - Gamma", adsets: ["CL_y_1"], at: "2026-12-01T10:00:00.000+00:00" });
  await addRun(env, { manager: "Manager B", account: "FacebookTst300 - Gamma", adsets: ["CL_y_2"], at: "2026-12-05T10:00:00.000+00:00" });
  await push(env, payload([day("2026-12-09", [
    { alias: "FacebookTst100", adset: "Unknown", ftds: 1 }, { alias: "FacebookTst300", adset: "Unknown", ftds: 2 },
    { alias: "FacebookTst999", adset: "Unknown", ftds: 4 }])]));
  const r = await ftdBetween(env, await loadAttribution(env), "2026-12-09", "2026-12-09");
  assert.deepEqual(byMgr(r), { "Manager A": { campaign: 0, account: 1 }, "Manager B": { campaign: 0, account: 2 } });
});

test("pairs: latest run wins a shared (account, ad set); dry runs and runs without campaign id are skipped; campaign name fallback", async () => {
  const env = makeEnv();
  await addRun(env, { manager: "Manager A", account: "FacebookTst100 - Alpha", adsets: ["CL_x_1"], at: "2026-12-01T10:00:00.000+00:00" });
  await addRun(env, { manager: "Manager B", account: "FacebookTst100 - Alpha", adsets: ["CL_x_1"], at: "2026-12-03T10:00:00.000+00:00" });
  await addRun(env, { manager: "Manager C", account: "FacebookTst400", adsets: ["CL_z_1"], dry: true });
  await addRun(env, { manager: "Manager C", account: "FacebookTst500", adsets: ["CL_z_1"], campaignId: null });
  await addRun(env, { manager: "Manager D", account: "FacebookTst600", adsets: [], campaign: "CL_w_1" });
  await env.DB.prepare("UPDATE runs SET adset_names = 'not json' WHERE manager = 'Manager D'").run();
  await push(env, payload([day("2026-12-09", [
    { alias: "FacebookTst100", adset: "CL_x_1", ftds: 2 }, { alias: "FacebookTst400", adset: "CL_z_1", ftds: 1 },
    { alias: "FacebookTst500", adset: "CL_z_1", ftds: 1 }, { alias: "FacebookTst600", adset: "CL_w_1", ftds: 1 }])]));
  const r = await ftdBetween(env, await loadAttribution(env), "2026-12-09", "2026-12-09");
  assert.deepEqual(byMgr(r), { "Manager B": { campaign: 2, account: 0 }, "Manager D": { campaign: 1, account: 0 } });
});

test("M1: month sum covers only the given days", async () => {
  const env = makeEnv();
  await addRun(env, { manager: "Manager A", account: "FacebookTst100 - Alpha", adsets: ["CL_x_1"] });
  const row = (n) => [{ alias: "FacebookTst100", adset: "CL_x_1", ftds: n }];
  await push(env, payload([day("2026-11-30", row(7)), day("2026-12-01", row(1)), day("2026-12-02", row(2)), day("2026-12-03", row(3))]));
  const attr = await loadAttribution(env);
  assert.equal((await ftdBetween(env, attr, "2026-12-01", "2026-12-03")).total, 6);
  assert.equal((await ftdBetween(env, attr, "2026-12-01", "2026-12-02")).total, 3);
  assert.equal((await ftdBetween(env, attr, null, null)).total, 13, "no bounds = all stored days");
});

test("loaded needs at least BI_MIN_ROWS rows; lastLoadedDay looks inside the range", async () => {
  const env = makeEnv();
  await push(env, payload([day("2026-12-07", []), { ...day("2026-12-08", []), rows_total: 12 }]));
  assert.equal(await biLoaded(env, "2026-12-08"), false, "a partial load is not loaded");
  assert.equal(await lastLoadedDay(env, "2026-12-01", "2026-12-09"), "2026-12-07");
  assert.equal(await lastLoadedDay(env, "2026-12-08", "2026-12-09"), null);
});

// ── байеры из BI (CM_ID): accounts и cms в пуше ──
test("2b: push stores CM per FTD row, the account's buyer (a later day wins) and buyer names", async () => {
  const env = makeEnv();
  const body = (accounts, cms, rows = []) => ({ loaded_at: null, days: rows.length ? [day("2026-12-09", rows)] : [], accounts, cms });
  assert.equal((await push(env, body([{ alias: "FacebookTst100", cm: "C1", day: "2026-12-09" }], [{ code: "C1", name: "Buyer Uno" }],
    [{ alias: "FacebookTst100", adset: "CL_x_1", cm: "C1", ftds: 2 }, { alias: "FacebookTst100", adset: "CL_x_1", cm: "C2", ftds: 1 }]))).status, 200);
  const rows = (await env.DB.prepare("SELECT cm, ftds FROM bi_ftd ORDER BY cm").all()).results;
  assert.deepEqual(rows.map((x) => [x.cm, x.ftds]), [["C1", 2], ["C2", 1]], "the same ad set under two CMs stays apart");
  await push(env, body([{ alias: "facebooktst100", cm: "C7", day: "2026-12-01" }], []));       // более ранний день — не затирает
  assert.equal(await env.DB.prepare("SELECT cm FROM bi_accounts").first("cm"), "C1");
  await push(env, body([{ alias: "FacebookTst100", cm: "C2", day: "2026-12-10" }], [{ code: "C1", name: "Buyer Uno Renamed" }]));
  assert.equal(await env.DB.prepare("SELECT cm FROM bi_accounts").first("cm"), "C2");
  assert.equal(await env.DB.prepare("SELECT name FROM bi_cm WHERE code = 'C1'").first("name"), "Buyer Uno Renamed");
  const { accountCm, names } = await loadBuyers(env);
  assert.equal(accountCm.get("facebooktst100"), "C2");
  assert.equal(names.get("C1"), "Buyer Uno Renamed");
  // ftdBetween раскладывает FTD оператора по CM_ID
  await addRun(env, { manager: "Manager A", account: "FacebookTst100", adsets: ["CL_x_1"] });
  const r = await ftdBetween(env, await loadAttribution(env), "2026-12-09", "2026-12-09");
  const a = r.byManager.get("Manager A");
  assert.equal(a.campaign, 3);
  assert.deepEqual(Object.fromEntries(a.buyers), { C1: { campaign: 2, account: 0 }, C2: { campaign: 1, account: 0 } });
});

test("2b: bad accounts or cms are refused with a reason", async () => {
  const env = makeEnv();
  const send = async (extra) => { const res = await push(env, { loaded_at: null, days: [], ...extra }); return [res.status, (await res.json()).error]; };
  assert.deepEqual(await send({ accounts: [{ alias: "FacebookTst100", cm: "C1" }] }), [400, "bad payload: accounts: each is {alias, cm, day}"]);
  assert.deepEqual(await send({ cms: [{ code: "C1", name: "" }] }), [400, "bad payload: cms: each is {code, name}"]);
  assert.deepEqual(await send({ cms: [{ code: "x".repeat(33), name: "N" }] }), [400, "bad payload: cms: each is {code, name}"]);
  assert.deepEqual(await send({ people: [] }), [400, "bad payload: top level: only loaded_at, days[], accounts[], cms[]"]);
  const res = await push(env, payload([day("2026-12-09", [{ alias: "FacebookTst100", adset: "CL_x_1", cm: "", ftds: 1 }])]));
  assert.equal(res.status, 400);
});

test("2b: accounts and names count in the 45-statement budget", async () => {
  const env = makeEnv();
  const rows = (n) => Array.from({ length: n }, (_, k) => ({ alias: `FacebookTst${k}`, adset: "CL_x_1", cm: "C1", ftds: 1 }));
  const accounts = (n) => Array.from({ length: n }, (_, k) => ({ alias: `FacebookTst${k}`, cm: "C1", day: "2026-12-09" }));
  // 1 день × 820 строк = 2 + 41 = 43; + 33 аккаунта (1) + 1 имя (1) = 45
  const ok = { ...payload([day("2026-12-09", rows(820))]), accounts: accounts(33), cms: [{ code: "C1", name: "N" }] };
  const c = countQueries(env);
  assert.equal((await push(env, ok)).status, 200);
  assert.ok(c.n <= MAX_STMTS, `${c.n} queries`);
  assert.equal(metaStatementCount(33, 1), 2);
  const over = { ...ok, accounts: accounts(34) };   // 34 аккаунта — уже 2 оператора: 46
  const res = await push(env, over);
  assert.equal(res.status, 413);
  assert.match((await res.json()).error, /46 D1 statements, limit 45/);
});
