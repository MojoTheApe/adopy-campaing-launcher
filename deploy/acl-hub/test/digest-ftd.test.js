// ACL-3160: отчёты таблицей (<pre>), FTD из BI в утреннем дайджесте (09:20 по Израилю), разовое «💰 FTD · день»,
// /today, /yesterday, /mtd, /alltime, меню бота, предпросмотр дайджеста. Имена, аккаунты и ад-сеты — выдуманные.
import { test, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { FakeD1 } from "./fake-d1.js";
import { addRun } from "./bi-helpers.js";
import { ingestEvents } from "../src/ingest.js";
import { dayText, rangeText } from "../src/alerts.js";
import { shortNames, TABLE_MAX } from "../src/table.js";
import worker from "../src/index.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const YOTAM = JSON.parse(readFileSync(new URL("./fixtures-yotam-h23.json", import.meta.url), "utf8"));
const BOT = "123456:" + "B".repeat(35);
const HOOK = "hook_" + "s".repeat(30);
const KEY = "bipush_" + "k".repeat(30);
const OWNER = "owner_" + "k".repeat(30);
const OWNER_CHAT = "555";

// Сеть закрыта: отвечает только поддельный Telegram, всё остальное — ошибка теста.
let sent, tgStatus, realFetch;
beforeEach(() => {
  sent = []; tgStatus = []; realFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    if (!String(url).startsWith("https://api.telegram.org/")) throw new Error(`network in test: ${url}`);
    sent.push({ url: String(url), body: JSON.parse(init.body) });
    const status = tgStatus.length ? tgStatus.shift() : 200;
    return new Response(JSON.stringify({ ok: status === 200, description: "test" }), { status });
  };
});
afterEach(() => { globalThis.fetch = realFetch; });

const makeEnv = (extra = {}) => ({ DB: new FakeD1().applyMigrations(MIGRATIONS), TG_BOT_TOKEN: BOT, TG_WEBHOOK_SECRET: HOOK,
  TG_ALLOWED_CHATS: OWNER_CHAT, HUB_URL: "https://hub.example", BI_PUSH_KEY: KEY, OWNER_KEY: OWNER, ...extra });
const texts = () => sent.filter((s) => s.url.endsWith("/sendMessage")).map((s) => s.body.text);
const digests = () => texts().filter((t) => /Вчера ·/.test(t));
const followUps = () => texts().filter((t) => /💰 FTD ·/.test(t));
const tick = (env, when) => worker.scheduled({ cron: "*/5 * * * *", scheduledTime: Date.parse(when) }, env, { waitUntil() {} });
const pre = (t) => { const m = /<pre>([\s\S]*?)<\/pre>/.exec(t); assert.ok(m, `no <pre> in ${t}`); return m[1].split("\n"); };
// Строка таблицы по короткому имени: колонки разделены двумя и более пробелами.
const row = (t, name) => {
  const line = pre(t).find((l) => l.startsWith(name + " ") || l === name);
  assert.ok(line, `no row ${name} in\n${pre(t).join("\n")}`);
  return line.trim().split(/\s{2,}/);
};

async function push(env, days) {
  const body = { loaded_at: "2026-12-10T19:06:25+02:00", days: days.map(([day, rows, rowsTotal = 500]) => ({ day, rows_total: rowsTotal,
    ftd_total: rows.reduce((s, x) => s + x.ftds, 0), rows })) };
  const res = await worker.fetch(new Request("https://hub/v1/bi-ftd", { method: "POST",
    headers: { "content-type": "application/json", Authorization: `Bearer ${KEY}` }, body: JSON.stringify(body) }), env);
  assert.equal(res.status, 200);
}
const r = (alias, adset, ftds) => ({ alias, adset, ftds });

// Manager A и Zed Q запускали вчера (9 Dec); Bob B — только 2 Dec.
async function december(env) {
  await addRun(env, { manager: "Manager A", account: "FacebookDoc100 - Alpha", adsets: ["CL_x_1"], at: "2026-12-09T10:00:00.000+00:00" });
  await addRun(env, { manager: "Zed Q", account: "FacebookDoc900", adsets: ["CL_q_1"], at: "2026-12-09T11:00:00.000+00:00", outcome: "failed" });
  await addRun(env, { manager: "Bob B", account: "FacebookDoc200 - Beta", adsets: ["CL_y_1"], at: "2026-12-02T10:00:00.000+00:00" });
}
const early = [["2026-11-30", [r("FacebookDoc100", "CL_x_1", 9)]], ["2026-12-02", [r("FacebookDoc100", "CL_x_1", 1), r("FacebookDoc200", "CL_y_1", 3)]],
  ["2026-12-08", [r("FacebookDoc100", "Unknown", 2), r("FacebookDoc200", "CL_y_1", 4)]]];
const day9 = ["2026-12-09", [r("FacebookDoc100", "CL_x_1", 2), r("FacebookDoc100", "Unknown", 1)]];

// ── таблица ──
test("table: every <pre> line has the same width, fits a phone, numbers align on the right", async () => {
  const env = makeEnv();
  await december(env);
  await addRun(env, { manager: "Averyveryverylongname Person", account: "FacebookDoc300", adsets: ["CL_l_1"], at: "2026-12-09T12:00:00.000+00:00" });
  await push(env, [["2026-12-09", [r("FacebookDoc100", "CL_x_1", 12), r("FacebookDoc100", "Unknown", 1), r("FacebookDoc200", "CL_y_1", 3)]]]);
  await tick(env, "2026-12-10T07:20:00Z");
  const lines = pre(digests()[0]);
  const w = lines[0].length;
  assert.ok(w <= TABLE_MAX, `width ${w}`);
  for (const l of lines) assert.equal(l.length, w, `misaligned: "${l}"`);
  assert.match(lines[0], /^Менеджер\s+Камп\s+OK\s+Fail\s+FTD$/);
  assert.match(lines[1], /^─+$/);
  assert.equal(lines.at(-2), lines[1]);
  assert.match(digests()[0], /Averyvery…/);
});

test("short names: first word, initial on collision, full name if still equal", () => {
  const m = shortNames(["Zorvo Pelt", "Marek Tovin", "Marek Ulvan", "Ovo", "Ann Lee", "Ann Lu"]);
  assert.equal(m.get("Zorvo Pelt"), "Zorvo");
  assert.equal(m.get("Marek Tovin"), "Marek T");
  assert.equal(m.get("Marek Ulvan"), "Marek U");
  assert.equal(m.get("Ovo"), "Ovo");
  assert.equal(m.get("Ann Lee"), "Ann Lee");
  assert.equal(m.get("Ann Lu"), "Ann Lu");
});

test("HTML in names is escaped inside <pre>", async () => {
  const env = makeEnv();
  await addRun(env, { manager: "<b>x", account: "FacebookDoc100", adsets: ["CL_x_1"], at: "2026-12-09T10:00:00.000+00:00" });
  await tick(env, "2026-12-10T07:20:00Z");
  const p = /<pre>([\s\S]*?)<\/pre>/.exec(digests()[0])[1];
  assert.ok(p.includes("&lt;b&gt;x"));
  assert.ok(!p.includes("<b>"));
});

// ── время ──
test("11/5: no digest before 09:20 Israel (winter), sent at 09:20", async () => {
  const env = makeEnv();
  await december(env);
  for (const t of ["2026-12-10T05:00:00Z", "2026-12-10T06:00:00Z", "2026-12-10T07:15:00Z"]) await tick(env, t);
  assert.equal(digests().length, 0);
  await tick(env, "2026-12-10T07:20:00Z");
  assert.equal(digests().length, 1);
  assert.match(digests()[0], /☀️ Вчера · 9 Dec/);
});

test("5: summer time — 09:15 no, 09:20 yes, label is the Israel yesterday", async () => {
  const env = makeEnv();
  await tick(env, "2026-07-01T06:15:00Z");
  assert.equal(digests().length, 0);
  await tick(env, "2026-07-01T06:20:00Z");
  assert.equal(digests().filter((x) => /Вчера · 30 Jun/.test(x)).length, 1);
});

// ── три случая FTD в дайджесте ──
test("case 1 — yesterday loaded: FTD for yesterday, no note, no MTD, no follow-up", async () => {
  const env = makeEnv();
  await december(env);
  await push(env, [...early, ["2026-12-09", [r("FacebookDoc100", "CL_x_1", 2), r("FacebookDoc100", "Unknown", 1),
    r("FacebookDoc200", "CL_y_1", 5), r("FacebookDoc999", "CL_x_1", 7)]]]);
  await tick(env, "2026-12-10T07:20:00Z");
  const d = digests()[0];
  assert.deepEqual(row(d, "Manager"), ["Manager", "1", "1", "0", "3*"]);
  assert.deepEqual(row(d, "Zed"), ["Zed", "1", "0", "1", "0"]);
  assert.deepEqual(row(d, "Bob"), ["Bob", "–", "–", "–", "5"], "no launches yesterday, FTD > 0 → a row with dashes");
  assert.deepEqual(row(d, "Итого"), ["Итого", "2", "1", "1", "8*"], "Doc999 is not ACM");
  assert.match(d, /\* в т\.ч\. FTD по аккаунту/);
  assert.doesNotMatch(d, /MTD|последний день в BI|not loaded/);
  assert.match(d, /<blockquote expandable>Подробнее\nManager A: 1 job\(s\)/);
  await push(env, [["2026-12-09", [r("FacebookDoc100", "CL_x_1", 5)]]]);
  for (const t of ["2026-12-10T07:25:00Z", "2026-12-10T17:00:00Z"]) await tick(env, t);
  assert.equal(digests().length, 1);
  assert.equal(followUps().length, 0, "yesterday was loaded at digest time — no follow-up");
});

test("case 2 — yesterday not loaded: FTD of the last BI day with its date; one follow-up when yesterday loads", async () => {
  const env = makeEnv();
  await december(env);
  await push(env, [...early, ["2026-12-09", [r("FacebookDoc100", "CL_x_1", 4)], 37]]);   // недогруженный день
  await tick(env, "2026-12-10T07:20:00Z");
  await tick(env, "2026-12-10T07:25:00Z");
  const d = digests();
  assert.equal(d.length, 1, "exactly one digest");
  assert.deepEqual(row(d[0], "Manager"), ["Manager", "1", "1", "0", "2*"], "8 Dec: Doc100 Unknown = 2");
  assert.deepEqual(row(d[0], "Bob"), ["Bob", "–", "–", "–", "4"]);
  assert.match(d[0], /FTD — за 8 Dec, последний день в BI/);
  await tick(env, "2026-12-10T12:00:00Z");
  assert.equal(followUps().length, 0, "nothing while yesterday is still not loaded");
  await push(env, [["2026-12-09", [r("FacebookDoc100", "CL_x_1", 2), r("FacebookDoc200", "CL_y_1", 1)]]]);
  await tick(env, "2026-12-10T17:10:00Z");
  await tick(env, "2026-12-10T17:15:00Z");
  const f = followUps();
  assert.equal(f.length, 1, "one follow-up per day");
  assert.match(f[0], /💰 FTD · 9 Dec/);
  assert.match(pre(f[0])[0], /^Менеджер\s+FTD$/);
  assert.deepEqual(row(f[0], "Manager"), ["Manager", "2"]);
  assert.deepEqual(row(f[0], "Bob"), ["Bob", "1"]);
  assert.deepEqual(row(f[0], "Итого"), ["Итого", "3"]);
  assert.doesNotMatch(f[0], /Zed/, "no FTD — no row");
  const w = pre(f[0])[0].length;
  for (const l of pre(f[0])) assert.equal(l.length, w);
});

test("case 3 — BI has no day at all: FTD column with dashes and a note; follow-up once BI loads", async () => {
  const env = makeEnv();
  await december(env);
  await tick(env, "2026-12-10T07:20:00Z");
  const d = digests()[0];
  assert.deepEqual(row(d, "Manager"), ["Manager", "1", "1", "0", "–"]);
  assert.match(d, /FTD: в BI ещё нет данных/);
  await push(env, [["2026-12-09", [r("FacebookDoc100", "CL_x_1", 1)]]]);
  await tick(env, "2026-12-10T18:00:00Z");
  assert.equal(followUps().length, 1);
});

test("follow-up when BI loads yesterday after midnight", async () => {
  const env = makeEnv();
  await december(env);
  await tick(env, "2026-12-10T07:20:00Z");
  await push(env, [["2026-12-09", [r("FacebookDoc100", "CL_x_1", 1)]]]);
  await tick(env, "2026-12-10T22:30:00Z");                 // 00:30 11 Dec по Израилю
  assert.equal(followUps().filter((t) => /9 Dec/.test(t)).length, 1);
});

test("a follow-up that Telegram refused is retried, then not repeated", async () => {
  const env = makeEnv();
  await december(env);
  await push(env, early);
  await tick(env, "2026-12-10T07:20:00Z");
  await push(env, [["2026-12-09", [r("FacebookDoc100", "CL_x_1", 2)]]]);
  tgStatus = [500, 500];
  await tick(env, "2026-12-10T17:10:00Z");
  await tick(env, "2026-12-10T17:15:00Z");
  await tick(env, "2026-12-10T17:20:00Z");
  assert.equal(followUps().length, 3, "two refused tries (HTML + plain) then one success");
  assert.ok(await env.DB.prepare("SELECT 1 FROM bot_state WHERE k = 'ftd:2026-12-09'").first());
});

test("6: Telegram 500 at 09:20 retries at 09:25 with the same key", async () => {
  const env = makeEnv();
  await december(env);
  await tick(env, "2026-12-10T07:00:00Z");   // меню бота уходит в первом тике
  tgStatus = [500, 500];
  await tick(env, "2026-12-10T07:20:00Z");
  assert.equal(await env.DB.prepare("SELECT 1 FROM bot_state WHERE k = 'digest:2026-12-09'").first(), null);
  await tick(env, "2026-12-10T07:25:00Z");
  await tick(env, "2026-12-10T07:30:00Z");
  assert.equal(digests().length, 3);
  assert.ok(await env.DB.prepare("SELECT 1 FROM bot_state WHERE k = 'digest:2026-12-09'").first());
});

test("8: a BI read failure never blocks the digest; the follow-up still comes when BI is back", async () => {
  const env = makeEnv();
  await december(env);
  await env.DB.exec("DROP TABLE bi_ftd; DROP TABLE bi_loads");
  const errors = [];
  const realError = console.error;
  console.error = (...a) => errors.push(a.join(" "));
  try { await tick(env, "2026-12-10T07:20:00Z"); } finally { console.error = realError; }
  const d = digests();
  assert.equal(d.length, 1);
  assert.match(d[0], /FTD: unavailable/);
  assert.match(pre(d[0])[0], /^Менеджер\s+Камп\s+OK\s+Fail$/, "no FTD column");
  assert.deepEqual(row(d[0], "Manager"), ["Manager", "1", "1", "0"]);
  assert.ok(await env.DB.prepare("SELECT 1 FROM bot_state WHERE k = 'digest:2026-12-09'").first(), "digest is marked");
  assert.ok(errors.some((e) => /ftd/i.test(e)), "the error is logged");
  env.DB.raw.exec(readFileSync(new URL("../migrations/0010_bi_ftd.sql", import.meta.url), "utf8"));
  await push(env, [["2026-12-09", [r("FacebookDoc100", "CL_x_1", 1)]]]);
  await tick(env, "2026-12-10T17:10:00Z");
  assert.equal(followUps().length, 1);
});

test("rollover: on the 1st the digest reports the last day of the previous month", async () => {
  const env = makeEnv();
  await addRun(env, { manager: "Manager A", account: "FacebookDoc100 - Alpha", adsets: ["CL_x_1"], at: "2026-11-30T10:00:00.000+00:00" });
  await push(env, [["2026-11-30", [r("FacebookDoc100", "CL_x_1", 1)]], ["2026-12-31", [r("FacebookDoc100", "CL_x_1", 4)]]]);
  await tick(env, "2026-12-01T07:20:00Z");
  await tick(env, "2027-01-01T07:20:00Z");
  const d = digests();
  assert.match(d[0], /Вчера · 30 Nov/);
  assert.deepEqual(row(d[0], "Manager"), ["Manager", "1", "1", "0", "1"]);
  assert.match(d[1], /Вчера · 31 Dec/);
  assert.deepEqual(row(d[1], "Manager"), ["Manager", "–", "–", "–", "4"]);
});

test("10: no launches and no FTD that day — no row; nothing at all — No activity.", async () => {
  const env = makeEnv();
  await addRun(env, { manager: "Manager Q", account: "FacebookDoc700", adsets: ["CL_p_1"], at: "2026-11-02T10:00:00.000+00:00" });
  await push(env, [["2026-11-02", [r("FacebookDoc700", "CL_p_1", 3)]], ["2026-12-09", []]]);
  await tick(env, "2026-12-10T07:20:00Z");
  assert.doesNotMatch(digests()[0], /Manager/);
  assert.match(digests()[0], /No activity\./);
});

// ── команды ──
function hook(env, text) {
  return worker.fetch(new Request("https://hub/tg/webhook", { method: "POST",
    headers: { "content-type": "application/json", "X-Telegram-Bot-Api-Secret-Token": HOOK },
    body: JSON.stringify({ update_id: 1, message: { message_id: 1, chat: { id: Number(OWNER_CHAT) }, text } }) }), env);
}

test("/today is a table without FTD; /yesterday is the digest table; the buyer card is unchanged", async () => {
  const env = makeEnv();
  await addRun(env, { manager: "Manager A", account: "FacebookDoc100", adsets: ["CL_x_1"], at: new Date().toISOString() });
  await hook(env, "/today");
  assert.match(texts()[0], /<b>Сегодня · /);
  assert.match(pre(texts()[0])[0], /^Менеджер\s+Камп\s+OK\s+Fail$/);
  assert.doesNotMatch(texts()[0], /FTD/);
  await hook(env, "/yesterday");
  assert.match(texts()[1], /<b>Вчера · /);
  assert.match(texts()[1], /FTD: в BI ещё нет данных/);
  // карточка /buyer строится из dayText — байт в байт как до ACL-3160 (снято на origin/main c8b2ee5c6)
  const env2 = makeEnv();
  await ingestEvents(env2, YOTAM, { batchId: "b" });
  assert.equal((await dayText(env2, "2026-11-16", "Today")).join("\n"),
    `<b>Today · 16 Nov</b>\n${YOTAM[0].manager}: 2 campaigns · 0 ok · 1 failed · 1 not started · 1 job(s) · active 0.4 h`);
});

test("/mtd: the month to date, FTD through the last BI day; equals the sum of the digest days", async () => {
  const env = makeEnv();
  await december(env);
  await push(env, [...early, day9]);
  const t = await rangeText(env, Date.parse("2026-12-10T08:00:00Z"), { title: "📅 Месяц", fromDay: "2026-12-01" });
  assert.match(t, /<b>📅 Месяц · 1 Dec – 10 Dec<\/b>/);
  assert.deepEqual(row(t, "Manager"), ["Manager", "1", "1", "0", "6*"], "1 + 2 (Unknown) + 2 + 1 (Unknown); 30 Nov excluded");
  assert.deepEqual(row(t, "Bob"), ["Bob", "1", "1", "0", "7"]);
  assert.deepEqual(row(t, "Итого"), ["Итого", "3", "2", "1", "13*"]);
  assert.match(t, /FTD — 1 Dec – 9 Dec, последний день в BI/);
  assert.doesNotMatch(t, /active/, "no active hours over a range");
  // сумма FTD из дайджестов за 2, 8 и 9 Dec (остальные дни декабря пустые) = MTD
  let sum = 0;
  for (const d of ["2026-12-02", "2026-12-08", "2026-12-09"]) {
    sent = [];
    const e2 = makeEnv();
    await december(e2);
    await push(e2, [...early, day9]);
    await tick(e2, new Date(Date.parse(d + "T07:20:00Z") + 86400000).toISOString());
    sum += Number(row(digests()[0], "Итого").at(-1).replace("*", ""));
  }
  assert.equal(sum, 13);
});

test("/alltime with partial BI history names the date FTD is counted from", async () => {
  const env = makeEnv();
  await december(env);
  await addRun(env, { manager: "Cat C", account: "FacebookDoc300", adsets: ["CL_c_1"], outcome: "failed", at: "2026-09-01T10:00:00.000+00:00" });
  await push(env, [["2026-11-25", [r("FacebookDoc100", "CL_x_1", 5), r("FacebookDoc300", "Unknown", 1)]], ...early.slice(1)]);
  const t = await rangeText(env, Date.parse("2026-12-10T08:00:00Z"), { title: "🗂 Всё время", fromDay: null });
  assert.match(t, /<b>🗂 Всё время · до 10 Dec<\/b>/);
  assert.deepEqual(row(t, "Manager"), ["Manager", "1", "1", "0", "8*"]);
  assert.deepEqual(row(t, "Cat"), ["Cat", "1", "0", "1", "1*"]);
  assert.deepEqual(row(t, "Итого"), ["Итого", "4", "2", "2", "16*"]);
  assert.match(t, /FTD с 25 Nov по 8 Dec: раньше данных BI в хабе нет/);
});

test("/mtd and /alltime via the bot; /all_time alias; no BI → note; BI error → unavailable", async () => {
  const env = makeEnv();
  await hook(env, "/mtd");
  assert.match(texts()[0], /📅 Месяц/);
  assert.match(texts()[0], /No activity\./);
  assert.match(texts()[0], /FTD: в BI ещё нет данных за этот месяц/);
  await hook(env, "/alltime");
  await hook(env, "/all_time");
  assert.match(texts()[1], /🗂 Всё время/);
  assert.equal(texts()[2], texts()[1]);
  await addRun(env, { manager: "Manager A", account: "FacebookDoc100", adsets: ["CL_x_1"], at: new Date().toISOString() });
  await env.DB.exec("DROP TABLE bi_loads");
  const realError = console.error;
  console.error = () => {};
  let res;
  try { res = await hook(env, "/mtd"); } finally { console.error = realError; }
  assert.equal(res.status, 200);
  assert.match(texts()[3], /FTD: unavailable/);
  assert.match(pre(texts()[3])[0], /^Менеджер\s+Камп\s+OK\s+Fail$/);
  await hook(env, "/help");
  assert.match(texts()[4], /\/mtd/);
  assert.match(texts()[4], /\/alltime/);
});

// ── предпросмотр дайджеста ──
test("digest preview: owner only, sent now with [preview], does not mark the day", async () => {
  const env = makeEnv();
  await december(env);
  const call = (key) => worker.fetch(new Request("https://hub/api/digest-preview", { method: "POST",
    headers: key ? { Authorization: `Bearer ${key}` } : {} }), env);
  assert.equal((await call("wrong_" + "x".repeat(30))).status, 401);
  assert.equal((await call(null)).status, 401);
  const res = await call(OWNER);
  assert.equal(res.status, 200);
  assert.equal((await res.json()).sent, 1);
  assert.match(texts()[0], /\[preview\] ☀️ Вчера/);
  assert.equal(await env.DB.prepare("SELECT count(*) AS n FROM bot_state WHERE k LIKE 'digest:%' OR k LIKE 'ftdwait:%'").first("n"), 0);
});

// ── меню бота ──
const menuCalls = () => sent.filter((s) => s.url.endsWith("/setMyCommands"));

test("bot menu: registered with /mtd and /alltime; a refusal waits an hour before the retry", async () => {
  const env = makeEnv();
  tgStatus = [500];
  await tick(env, "2026-12-10T06:00:00Z");
  await tick(env, "2026-12-10T06:05:00Z");
  assert.equal(menuCalls().length, 1, "no retry within the hour");
  await tick(env, "2026-12-10T07:01:00Z");
  await tick(env, "2026-12-10T07:06:00Z");
  const calls = menuCalls();
  assert.equal(calls.length, 2);
  const names = calls[1].body.commands.map((c) => c.command);
  for (const n of ["today", "yesterday", "mtd", "alltime", "failures"]) assert.ok(names.includes(n), n);
  for (const c of calls[1].body.commands) {
    assert.match(c.command, /^[a-z0-9_]{1,32}$/);
    assert.ok(c.description.length >= 1 && c.description.length <= 256);
  }
});

test("bot menu: an old stored list is replaced once", async () => {
  const env = makeEnv();
  await env.DB.prepare("INSERT INTO bot_state (k, v) VALUES ('bot_commands', ?)").bind(JSON.stringify([{ command: "today", description: "x" }])).run();
  await tick(env, "2026-12-10T06:00:00Z");
  await tick(env, "2026-12-10T06:05:00Z");
  assert.equal(menuCalls().length, 1);
  assert.match(await env.DB.prepare("SELECT v FROM bot_state WHERE k = 'bot_commands'").first("v"), /alltime/);
});

test("bot menu is left alone by a hub without the webhook (DEV)", async () => {
  const env = makeEnv({ TG_WEBHOOK_SECRET: "" });
  await tick(env, "2026-12-10T06:00:00Z");
  assert.equal(menuCalls().length, 0);
});
