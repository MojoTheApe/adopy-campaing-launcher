// ACL-3160: FTD из BI — имя аккаунта в BI, приём POST /v1/bi-ftd, привязка FTD к менеджерам.
// Имена, аккаунты и ад-сеты — выдуманные.
import { test, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { FakeD1 } from "./fake-d1.js";
import worker from "../src/index.js";
import { addRun } from "./bi-helpers.js";
import { BI_ALIAS_RULES, biAlias, biLoaded, ftdBetween, lastLoadedDay, loadAttribution } from "../src/bi.js";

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
  assert.equal(biAlias("FacebookDoc100 - Alpha Beta"), "FacebookDoc100");
  assert.equal(biAlias("KLD_BFL_J11"), "FacebookMKTOBFLJ11");
  assert.equal(biAlias("KLD_BFM_059"), "FacebookMKTOBFM059");
  assert.equal(biAlias("kld_bfm_059"), "FacebookMKTOBFM059");
  assert.equal(biAlias("FacebookMKTOBFM059"), "FacebookMKTOBFM059");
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
  const ok = day("2026-12-09", [{ alias: "FacebookDoc100", adset: "CL_x_1", ftds: 1 }]);
  const bad = [
    "not json",
    JSON.stringify({ ...payload([ok]), extra: 1 }),
    JSON.stringify(payload([{ ...ok, extra: 1 }])),
    JSON.stringify(payload([{ ...ok, rows: [{ alias: "FacebookDoc100", adset: "CL_x_1", ftds: 1, cm: 5 }] }])),
    JSON.stringify(payload([{ ...ok, day: "2026-12-9" }])),
    JSON.stringify(payload([{ ...ok, rows: [{ alias: "", adset: "CL_x_1", ftds: 1 }] }])),
    JSON.stringify(payload([{ ...ok, rows: [{ alias: "FacebookDoc100", adset: "CL_x_1", ftds: 0 }] }])),
    JSON.stringify(payload([{ ...ok, rows: [{ alias: "FacebookDoc100", adset: "CL_x_1", ftds: 1.5 }] }])),
    JSON.stringify(payload([{ ...ok, rows_total: -1 }])),
    JSON.stringify(payload([ok, ok])),
    JSON.stringify(payload(Array.from({ length: 41 }, (_, i) => day(new Date(Date.UTC(2026, 10, 1 + i)).toISOString().slice(0, 10), [])))),
    JSON.stringify(payload([day("2026-12-09", Array.from({ length: 3001 }, (_, i) => ({ alias: "FacebookDoc100", adset: `A${i}`, ftds: 1 })))])),
    JSON.stringify({ days: [ok] }),
  ];
  for (const raw of bad) assert.equal((await push(env, null, { raw })).status, 400, raw.slice(0, 120));
  assert.equal(await sumRows(env), 0, "nothing stored from rejected pushes");
});

test("push stores rows and loads; a replay is idempotent", async () => {
  const env = makeEnv();
  const body = payload([day("2026-12-08", []), day("2026-12-09", [
    { alias: "FacebookDoc100", adset: "CL_x_1", ftds: 2 }, { alias: "facebookdoc100", adset: "cl_x_1", ftds: 1 },
    { alias: "FacebookDoc100", adset: "Unknown", ftds: 1 }])]);
  const res = await push(env, body);
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), { ok: true, days: 2, rows: 2 });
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
  await push(env, payload([day("2026-12-03", [{ alias: "FacebookDoc100", adset: "CL_x_1", ftds: 2 }])]));
  await push(env, payload([day("2026-12-03", [{ alias: "FacebookDoc100", adset: "CL_x_1", ftds: 1 },
    { alias: "FacebookDoc100", adset: "CL_x_2", ftds: 1 }])]));
  assert.equal(await sumRows(env), 2);
  const rows = (await env.DB.prepare("SELECT adset_name, ftds FROM bi_ftd ORDER BY adset_name").all()).results;
  assert.deepEqual(rows.map((r) => [r.adset_name, r.ftds]), [["CL_x_1", 1], ["CL_x_2", 1]]);
});

test("M4: a push for days 8–9 keeps days 1–7; a removed row disappears only from its day", async () => {
  const env = makeEnv();
  const early = Array.from({ length: 7 }, (_, i) => day(`2026-12-0${i + 1}`, [{ alias: "FacebookDoc100", adset: "CL_x_1", ftds: 1 }]));
  await push(env, payload([...early, day("2026-12-08", [{ alias: "FacebookDoc100", adset: "CL_x_9", ftds: 5 }])]));
  await push(env, payload([day("2026-12-08", []), day("2026-12-09", [{ alias: "FacebookDoc100", adset: "CL_x_1", ftds: 1 }])]));
  assert.equal(await sumRows(env), 8);
  assert.equal((await env.DB.prepare("SELECT count(*) AS n FROM bi_ftd WHERE day = '2026-12-08'").first("n")), 0);
});

test("push of a full 38-day window with many rows is stored in several batches", async () => {
  const env = makeEnv();
  const days = Array.from({ length: 38 }, (_, i) => day(new Date(Date.UTC(2026, 10, 2 + i)).toISOString().slice(0, 10),
    Array.from({ length: 78 }, (_, k) => ({ alias: `FacebookDoc${k}`, adset: "CL_x_1", ftds: 1 }))));
  const res = await push(env, payload(days));
  assert.equal(res.status, 200);
  assert.equal(await sumRows(env), 38 * 78);
});

// ── T3: привязка ──
async function fixture(env) {
  await addRun(env, { manager: "Manager A", account: "FacebookDoc100 - Alpha", adsets: ["CL_x_1"] });
  await addRun(env, { manager: "Manager A", account: "KLD_BFM_001", adsets: ["CL_x_1"] });
  await addRun(env, { manager: "Manager B", account: "FacebookDoc200 - Beta", adsets: ["CL_x_1"] });
  await push(env, payload([day("2026-12-09", [
    { alias: "FacebookDoc100", adset: "CL_x_1", ftds: 2 }, { alias: "FacebookMKTOBFM001", adset: "cl_X_1", ftds: 1 },
    { alias: "FacebookDoc200", adset: "CL_x_1", ftds: 3 }, { alias: "FacebookDoc999", adset: "CL_x_1", ftds: 5 }])]));
}
const byMgr = (r) => Object.fromEntries([...r.byManager].map(([m, v]) => [m, v]));

test("1: FTD match by (account alias, ad set), never by name only", async () => {
  const env = makeEnv();
  await fixture(env);
  const r = await ftdBetween(env, await loadAttribution(env), "2026-12-09", "2026-12-09");
  assert.deepEqual(byMgr(r), { "Manager A": { campaign: 3, account: 0 }, "Manager B": { campaign: 3, account: 0 } });
  assert.equal(r.total, 6, "Doc999 is not an ACM account");
});

test("2: Unknown ad set counts by account; the latest run's manager wins", async () => {
  const env = makeEnv();
  await fixture(env);
  await addRun(env, { manager: "Manager A", account: "FacebookDoc300 - Gamma", adsets: ["CL_y_1"], at: "2026-12-01T10:00:00.000+00:00" });
  await addRun(env, { manager: "Manager B", account: "FacebookDoc300 - Gamma", adsets: ["CL_y_2"], at: "2026-12-05T10:00:00.000+00:00" });
  await push(env, payload([day("2026-12-09", [
    { alias: "FacebookDoc100", adset: "Unknown", ftds: 1 }, { alias: "FacebookDoc300", adset: "Unknown", ftds: 2 },
    { alias: "FacebookDoc999", adset: "Unknown", ftds: 4 }])]));
  const r = await ftdBetween(env, await loadAttribution(env), "2026-12-09", "2026-12-09");
  assert.deepEqual(byMgr(r), { "Manager A": { campaign: 0, account: 1 }, "Manager B": { campaign: 0, account: 2 } });
});

test("pairs: latest run wins a shared (account, ad set); dry runs and runs without campaign id are skipped; campaign name fallback", async () => {
  const env = makeEnv();
  await addRun(env, { manager: "Manager A", account: "FacebookDoc100 - Alpha", adsets: ["CL_x_1"], at: "2026-12-01T10:00:00.000+00:00" });
  await addRun(env, { manager: "Manager B", account: "FacebookDoc100 - Alpha", adsets: ["CL_x_1"], at: "2026-12-03T10:00:00.000+00:00" });
  await addRun(env, { manager: "Manager C", account: "FacebookDoc400", adsets: ["CL_z_1"], dry: true });
  await addRun(env, { manager: "Manager C", account: "FacebookDoc500", adsets: ["CL_z_1"], campaignId: null });
  await addRun(env, { manager: "Manager D", account: "FacebookDoc600", adsets: [], campaign: "CL_w_1" });
  await env.DB.prepare("UPDATE runs SET adset_names = 'not json' WHERE manager = 'Manager D'").run();
  await push(env, payload([day("2026-12-09", [
    { alias: "FacebookDoc100", adset: "CL_x_1", ftds: 2 }, { alias: "FacebookDoc400", adset: "CL_z_1", ftds: 1 },
    { alias: "FacebookDoc500", adset: "CL_z_1", ftds: 1 }, { alias: "FacebookDoc600", adset: "CL_w_1", ftds: 1 }])]));
  const r = await ftdBetween(env, await loadAttribution(env), "2026-12-09", "2026-12-09");
  assert.deepEqual(byMgr(r), { "Manager B": { campaign: 2, account: 0 }, "Manager D": { campaign: 1, account: 0 } });
});

test("M1: month sum covers only the given days", async () => {
  const env = makeEnv();
  await addRun(env, { manager: "Manager A", account: "FacebookDoc100 - Alpha", adsets: ["CL_x_1"] });
  const row = (n) => [{ alias: "FacebookDoc100", adset: "CL_x_1", ftds: n }];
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
