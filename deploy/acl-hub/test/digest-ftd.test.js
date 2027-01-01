// ACL-3160: отчёты таблицей (<pre>), FTD из BI в утреннем дайджесте (09:20 по Израилю), разовое «💰 FTD · день»,
// /today, /yesterday, /mtd, /alltime, меню бота, предпросмотр дайджеста. Имена, аккаунты и ад-сеты — выдуманные.
import { test, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { FakeD1 } from "./fake-d1.js";
import { addRun } from "./bi-helpers.js";
import { ingestEvents } from "../src/ingest.js";
import { dayStartMs, dayText, FTD_WAIT_DAYS, rangeText } from "../src/alerts.js";
import { compact, NAME_MAX, preTable, shortNames, TABLE_MAX } from "../src/table.js";
import { BOT_COMMANDS } from "../src/telegram.js";
import worker from "../src/index.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const BUYER_EVENTS = JSON.parse(readFileSync(new URL("./fixtures-buyer-h23.json", import.meta.url), "utf8"));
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
    if (status === "throw") throw new TypeError("fetch failed");   // сеть до Telegram недоступна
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
  await addRun(env, { manager: "Manager A", account: "FacebookTst100 - Alpha", adsets: ["CL_x_1"], at: "2026-12-09T10:00:00.000+00:00" });
  await addRun(env, { manager: "Zed Q", account: "FacebookTst900", adsets: ["CL_q_1"], at: "2026-12-09T11:00:00.000+00:00", outcome: "failed" });
  await addRun(env, { manager: "Bob B", account: "FacebookTst200 - Beta", adsets: ["CL_y_1"], at: "2026-12-02T10:00:00.000+00:00" });
}
const early = [["2026-11-30", [r("FacebookTst100", "CL_x_1", 9)]], ["2026-12-02", [r("FacebookTst100", "CL_x_1", 1), r("FacebookTst200", "CL_y_1", 3)]],
  ["2026-12-08", [r("FacebookTst100", "Unknown", 2), r("FacebookTst200", "CL_y_1", 4)]]];
const day9 = ["2026-12-09", [r("FacebookTst100", "CL_x_1", 2), r("FacebookTst100", "Unknown", 1)]];

// ── таблица ──
test("table: every <pre> line has the same width, fits a phone, numbers align on the right", async () => {
  const env = makeEnv();
  await december(env);
  await addRun(env, { manager: "Averyveryverylongname Person", account: "FacebookTst300", adsets: ["CL_l_1"], at: "2026-12-09T12:00:00.000+00:00" });
  await push(env, [["2026-12-09", [r("FacebookTst100", "CL_x_1", 12), r("FacebookTst100", "Unknown", 1), r("FacebookTst200", "CL_y_1", 3)]]]);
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

test("F3: the widest possible numbers still fit 34 characters: compact numbers, then a 1-space gap", () => {
  assert.equal(compact("9999"), "9999");
  assert.equal(compact("9999*"), "9999*");
  assert.equal(compact("10000"), "10k");
  assert.equal(compact("12345"), "12k");
  assert.equal(compact("999999*"), "999k*");
  assert.equal(compact("1234567"), "1.2M");
  assert.equal(compact("123456789"), "123M");
  assert.equal(compact("–"), "–");
  const head = ["Менеджер", "Камп", "OK", "Fail", "FTD"];
  const cases = [
    // /alltime за годы: 5–6-значные итоги
    [[["Averyvery…", "12345", "12000", "345", "1234*"], ["Bob", "9999", "9999", "9999", "999"]], ["Итого", "1234567", "1200000", "34567", "12345*"]],
    // худший случай: имя 10 знаков, каждая колонка максимальной ширины
    [[["A".repeat(NAME_MAX), "9999", "9999", "9999", "9999*"]], ["Итого", "999999", "999999", "999999", "999999*"]],
  ];
  for (const [rows, total] of cases) {
    const lines = /<pre>([\s\S]*)<\/pre>/.exec(preTable(head, rows, total))[1].split("\n");
    const w = lines[0].length;
    assert.ok(w <= TABLE_MAX, `width ${w}: ${lines.join(" | ")}`);
    for (const l of lines) assert.equal(l.length, w, `misaligned: "${l}"`);
  }
  const t = /<pre>([\s\S]*)<\/pre>/.exec(preTable(head, cases[0][0], cases[0][1]))[1];
  assert.match(t, /Итого\s+1\.2M\s+1\.2M\s+34k\s+12k\*$/m);
  assert.match(t, /Bob\s+9999\s+9999\s+9999\s+999$/m, "below 10 000 numbers stay exact");
  const worst = /<pre>([\s\S]*)<\/pre>/.exec(preTable(head, cases[1][0], cases[1][1]))[1].split("\n");
  assert.equal(worst[2], `${"A".repeat(NAME_MAX)} 9999 9999 9999 9999*`, "a 1-space gap first; the name keeps all 10 characters");
});

test("N2: names that collide only after the cut to 10 characters stay distinct", () => {
  const m = shortNames(["Averyverylongname A", "Averyverylongname B", "Zorvo Pelt"]);
  const a = m.get("Averyverylongname A"), b = m.get("Averyverylongname B");
  assert.notEqual(a, b);
  assert.ok(a.length <= NAME_MAX && b.length <= NAME_MAX);
  assert.equal(m.get("Zorvo Pelt"), "Zorvo");
});

test("F7a: a name with & and tags is escaped both in the table and in «Подробнее»", async () => {
  const env = makeEnv();
  await addRun(env, { manager: "A&B <i>", account: "FacebookTst100", adsets: ["CL_x_1"], at: "2026-12-09T10:00:00.000+00:00" });
  await tick(env, "2026-12-10T07:20:00Z");
  const d = digests()[0];
  const p = /<pre>([\s\S]*?)<\/pre>/.exec(d)[1];
  assert.ok(p.includes("A&amp;B"), p);
  const q = /<blockquote expandable>([\s\S]*?)<\/blockquote>/.exec(d)[1];
  assert.ok(q.includes("A&amp;B &lt;i&gt;: 1 job(s)"), q);
  assert.ok(!/<i>|&B|A&B/.test(d.replace(/&amp;|&lt;|&gt;/g, "")), "no raw & or tag from the name");
});

test("HTML in names is escaped inside <pre>", async () => {
  const env = makeEnv();
  await addRun(env, { manager: "<b>x", account: "FacebookTst100", adsets: ["CL_x_1"], at: "2026-12-09T10:00:00.000+00:00" });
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
  await push(env, [...early, ["2026-12-09", [r("FacebookTst100", "CL_x_1", 2), r("FacebookTst100", "Unknown", 1),
    r("FacebookTst200", "CL_y_1", 5), r("FacebookTst999", "CL_x_1", 7)]]]);
  await tick(env, "2026-12-10T07:20:00Z");
  const d = digests()[0];
  assert.deepEqual(row(d, "Manager"), ["Manager", "1", "1", "0", "3*"]);
  assert.deepEqual(row(d, "Zed"), ["Zed", "1", "0", "1", "0"]);
  assert.deepEqual(row(d, "Bob"), ["Bob", "–", "–", "–", "5"], "no launches yesterday, FTD > 0 → a row with dashes");
  assert.deepEqual(row(d, "Итого"), ["Итого", "2", "1", "1", "8*"], "Tst999 is not ACM");
  assert.match(d, /\* в т\.ч\. FTD по аккаунту/);
  assert.doesNotMatch(d, /MTD|последний день в BI|not loaded/);
  assert.match(d, /<blockquote expandable>Подробнее\nManager A: 1 job\(s\)/);
  await push(env, [["2026-12-09", [r("FacebookTst100", "CL_x_1", 5)]]]);
  for (const t of ["2026-12-10T07:25:00Z", "2026-12-10T17:00:00Z"]) await tick(env, t);
  assert.equal(digests().length, 1);
  assert.equal(followUps().length, 0, "yesterday was loaded at digest time — no follow-up");
});

test("case 2 — yesterday not loaded: FTD of the last BI day with its date; one follow-up when yesterday loads", async () => {
  const env = makeEnv();
  await december(env);
  await push(env, [...early, ["2026-12-09", [r("FacebookTst100", "CL_x_1", 4)], 37]]);   // недогруженный день
  await tick(env, "2026-12-10T07:20:00Z");
  await tick(env, "2026-12-10T07:25:00Z");
  const d = digests();
  assert.equal(d.length, 1, "exactly one digest");
  assert.deepEqual(row(d[0], "Manager"), ["Manager", "1", "1", "0", "2*"], "8 Dec: Tst100 Unknown = 2");
  assert.deepEqual(row(d[0], "Bob"), ["Bob", "–", "–", "–", "4"]);
  assert.match(d[0], /FTD — за 8 Dec, последний день в BI/);
  await tick(env, "2026-12-10T12:00:00Z");
  assert.equal(followUps().length, 0, "nothing while yesterday is still not loaded");
  await push(env, [["2026-12-09", [r("FacebookTst100", "CL_x_1", 2), r("FacebookTst200", "CL_y_1", 1)]]]);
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
  await push(env, [["2026-12-09", [r("FacebookTst100", "CL_x_1", 1)]]]);
  await tick(env, "2026-12-10T18:00:00Z");
  assert.equal(followUps().length, 1);
});

test("follow-up when BI loads yesterday after midnight", async () => {
  const env = makeEnv();
  await december(env);
  await tick(env, "2026-12-10T07:20:00Z");
  await push(env, [["2026-12-09", [r("FacebookTst100", "CL_x_1", 1)]]]);
  await tick(env, "2026-12-10T22:30:00Z");                 // 00:30 11 Dec по Израилю
  assert.equal(followUps().filter((t) => /9 Dec/.test(t)).length, 1);
});

test("a follow-up that Telegram refused is retried, then not repeated", async () => {
  const env = makeEnv();
  await december(env);
  await push(env, early);
  await tick(env, "2026-12-10T07:20:00Z");
  await push(env, [["2026-12-09", [r("FacebookTst100", "CL_x_1", 2)]]]);
  tgStatus = [500, 500];
  await tick(env, "2026-12-10T17:10:00Z");
  await tick(env, "2026-12-10T17:15:00Z");
  await tick(env, "2026-12-10T17:20:00Z");
  assert.equal(followUps().length, 3, "two refused tries (HTML + plain) then one success");
  assert.ok(await env.DB.prepare("SELECT 1 FROM bot_state WHERE k = 'ftd:2026-12-09'").first());
});

// Сбой чтения FTD только для одного дня (остальные дни читаются как обычно).
function breakDay(env, day) {
  const orig = env.DB.prepare.bind(env.DB);
  env.DB.prepare = (sql) => {
    const s = orig(sql);
    if (!/FROM bi_ftd/.test(sql)) return s;
    return { bind: (...a) => (a.includes(day) ? { all: async () => { throw new Error(`broken ${day}`); } } : s.bind(...a)) };
  };
  return () => { env.DB.prepare = orig; };
}
const quiet = async (fn) => {
  const errors = [];
  const realError = console.error;
  console.error = (...a) => errors.push(a.join(" "));
  try { await fn(); } finally { console.error = realError; }
  return errors;
};

test("F5a: a broken day −2 does not block the follow-up for day −1; it comes once the day reads again", async () => {
  const env = makeEnv();
  await december(env);
  await tick(env, "2026-12-09T07:20:00Z");                 // дайджест за 8 Dec: BI пуст → ждём
  await tick(env, "2026-12-10T07:20:00Z");                 // дайджест за 9 Dec: ждём
  await push(env, [["2026-12-08", [r("FacebookTst100", "CL_x_1", 1)]], ["2026-12-09", [r("FacebookTst100", "CL_x_1", 2)]]]);
  const restore = breakDay(env, "2026-12-08");
  const errors = await quiet(() => tick(env, "2026-12-10T17:00:00Z"));
  assert.deepEqual(followUps().map((t) => /💰 FTD · (\d+ \w+)/.exec(t)[1]), ["9 Dec"]);
  assert.ok(errors.some((e) => /ftd follow-up 2026-12-08: broken 2026-12-08/.test(e)), errors.join("\n"));
  restore();
  await tick(env, "2026-12-10T17:05:00Z");
  assert.deepEqual(followUps().map((t) => /💰 FTD · (\d+ \w+)/.exec(t)[1]), ["9 Dec", "8 Dec"]);
});

test("F5a: a follow-up shows only that exact day, never an earlier loaded day under its title", async () => {
  const env = makeEnv();
  await december(env);
  await push(env, early);
  await tick(env, "2026-12-10T07:20:00Z");                 // 9 Dec не загружен → ждём
  await push(env, [["2026-12-09", [r("FacebookTst100", "CL_x_1", 2)], 37]]);   // пришёл, но недогружен
  await tick(env, "2026-12-10T18:00:00Z");
  assert.equal(followUps().length, 0);
});

test("F5b: BI loads Friday only on Monday — the follow-up still comes (wait up to 7 days)", async () => {
  const env = makeEnv();
  await december(env);
  await tick(env, "2026-12-12T07:20:00Z");                 // суббота: дайджест за пятницу 11 Dec, BI нет
  await tick(env, "2026-12-13T07:20:00Z");
  await tick(env, "2026-12-14T07:20:00Z");
  await push(env, [["2026-12-11", [r("FacebookTst100", "CL_x_1", 3)]]]);
  await tick(env, "2026-12-14T09:00:00Z");                 // понедельник: пятница уже позавчера-позавчера
  const f = followUps().filter((t) => /11 Dec/.test(t));
  assert.equal(f.length, 1);
  assert.deepEqual(row(f[0], "Manager"), ["Manager", "3"]);
});

test("F5b: a day BI never loads gets one explicit «не загрузил» message after 7 days, then silence", async () => {
  assert.equal(FTD_WAIT_DAYS, 7);
  const env = makeEnv();
  await tick(env, "2026-12-04T07:20:00Z");                 // дайджест за 3 Dec, BI пуст → ждём
  await tick(env, "2026-12-09T12:00:00Z");                 // 6 дней: ещё ждём
  assert.equal(followUps().length, 0);
  await tick(env, "2026-12-10T12:00:00Z");                 // 7 дней: сдаёмся и говорим об этом
  await tick(env, "2026-12-10T12:05:00Z");
  await tick(env, "2026-12-11T12:00:00Z");
  const f = followUps().filter((t) => /3 Dec/.test(t));
  assert.equal(f.length, 1, "exactly once");
  assert.match(f[0], /BI не загрузил этот день за 7 дней/);
  assert.match(f[0], /\/mtd и \/alltime/);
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

test("8: a BI read failure never blocks the digest, a stuck-job alert or /yesterday; the follow-up comes when BI is back", async () => {
  const env = makeEnv();
  await december(env);
  const started = BUYER_EVENTS.find((e) => e.type === "job.started");   // задание идёт час без конца → алерт в том же тике
  await ingestEvents(env, [{ ...BUYER_EVENTS[0], ts: "2026-12-10T06:19:00.000+00:00" }, { ...started, ts: "2026-12-10T06:20:00.000+00:00" }], { batchId: "s" });
  await env.DB.exec("DROP TABLE bi_ftd; DROP TABLE bi_loads; DROP TABLE bi_accounts; DROP TABLE bi_cm");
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
  assert.equal(texts().filter((t) => /Job running/.test(t)).length, 1, "stuck-job alert in the same tick");
  let res;
  const realError2 = console.error;
  console.error = () => {};
  try { res = await hook(env, "/yesterday"); } finally { console.error = realError2; }
  assert.equal(res.status, 200);
  assert.match(texts().at(-1), /<b>Вчера · [^<]+<\/b>[\s\S]*FTD: unavailable/);
  env.DB.raw.exec(readFileSync(new URL("../migrations/0010_bi_ftd.sql", import.meta.url), "utf8"));
  await push(env, [["2026-12-09", [r("FacebookTst100", "CL_x_1", 1)]]]);
  await tick(env, "2026-12-10T17:10:00Z");
  assert.equal(followUps().length, 1);
});

test("rollover: on the 1st the digest reports the last day of the previous month", async () => {
  const env = makeEnv();
  await addRun(env, { manager: "Manager A", account: "FacebookTst100 - Alpha", adsets: ["CL_x_1"], at: "2026-11-30T10:00:00.000+00:00" });
  await push(env, [["2026-11-30", [r("FacebookTst100", "CL_x_1", 1)]], ["2026-12-31", [r("FacebookTst100", "CL_x_1", 4)]]]);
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
  await addRun(env, { manager: "Manager Q", account: "FacebookTst700", adsets: ["CL_p_1"], at: "2026-11-02T10:00:00.000+00:00" });
  await push(env, [["2026-11-02", [r("FacebookTst700", "CL_p_1", 3)]], ["2026-12-09", []]]);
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
  await addRun(env, { manager: "Manager A", account: "FacebookTst100", adsets: ["CL_x_1"], at: new Date().toISOString() });
  await hook(env, "/today");
  assert.match(texts()[0], /<b>Сегодня · /);
  assert.match(pre(texts()[0])[0], /^Менеджер\s+Камп\s+OK\s+Fail$/);
  assert.doesNotMatch(texts()[0], /FTD/);
  await hook(env, "/yesterday");
  assert.match(texts()[1], /<b>Вчера · /);
  assert.match(texts()[1], /FTD: в BI ещё нет данных/);
  // карточка /buyer строится из dayText — байт в байт как до ACL-3160 (снято на origin/main c8b2ee5c6)
  const env2 = makeEnv();
  await ingestEvents(env2, BUYER_EVENTS, { batchId: "b" });
  assert.equal((await dayText(env2, "2026-11-16", "Today")).join("\n"),
    `<b>Today · 16 Nov</b>\n${BUYER_EVENTS[0].manager}: 2 campaigns · 0 ok · 1 failed · 1 not started · 1 job(s) · active 0.4 h`);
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
  await addRun(env, { manager: "Cat C", account: "FacebookTst300", adsets: ["CL_c_1"], outcome: "failed", at: "2026-09-01T10:00:00.000+00:00" });
  await push(env, [["2026-11-20", [r("FacebookTst100", "CL_x_1", 50)], 37],   // N3: недогруженный день до первого — не в сумме
    ["2026-11-25", [r("FacebookTst100", "CL_x_1", 5), r("FacebookTst300", "Unknown", 1)]], ...early.slice(1)]);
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
  await addRun(env, { manager: "Manager A", account: "FacebookTst100", adsets: ["CL_x_1"], at: new Date().toISOString() });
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
  tgStatus = [500, 500];                                   // N6: Telegram не принял — не «ok»
  const failed = await call(OWNER);
  assert.equal(failed.status, 502);
  assert.deepEqual(await failed.json(), { ok: false, sent: 0 });
});

test("N9: the day starts at the Israel midnight on both DST change days", () => {
  const at = (d) => new Date(dayStartMs(d)).toISOString();
  assert.equal(at("2026-03-27"), "2026-03-26T22:00:00.000Z", "summer time starts at 02:00 that day: midnight is still +2");
  assert.equal(at("2026-03-28"), "2026-03-27T21:00:00.000Z");
  assert.equal(at("2026-10-25"), "2026-10-24T21:00:00.000Z", "summer time ends at 02:00 that day: midnight is still +3");
  assert.equal(at("2026-10-26"), "2026-10-25T22:00:00.000Z");
  assert.equal(at("2026-12-10"), "2026-12-09T22:00:00.000Z");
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

test("F1: the menu has every command the bot answers, and only those (setMyCommands replaces the whole menu)", async () => {
  const src = readFileSync(new URL("../src/bot.js", import.meta.url), "utf8");
  const handled = new Set([...src.matchAll(/name === "\/([a-z0-9_]+)"/g)].map((m) => m[1]));
  const ALIASES = new Set(["all_time"]);                  // тот же ответ, что /alltime; в меню не нужен
  const menu = new Set(BOT_COMMANDS.map((c) => c.command));
  for (const c of handled) if (!ALIASES.has(c)) assert.ok(menu.has(c), `/${c} is handled but missing in the menu`);
  for (const c of menu) if (c !== "help") assert.ok(handled.has(c), `/${c} is in the menu but the bot does not answer it`);
  for (const c of ["today", "yesterday", "mtd", "alltime", "failures", "unfinished", "tasks", "buyer", "machine",
    "done", "cleared", "hint", "mute", "unmute", "help"]) assert.ok(menu.has(c), `/${c}`);
  const env = makeEnv();
  await hook(env, "/help");
  for (const c of menu) if (c !== "help") assert.ok(texts()[0].includes(`/${c}`), `/${c} is in the menu but not in /help`);
});

test("N5: a network error on setMyCommands also waits an hour", async () => {
  const env = makeEnv();
  tgStatus = ["throw"];
  const errors = await quiet(async () => {
    await tick(env, "2026-12-10T06:00:00Z");
    await tick(env, "2026-12-10T06:05:00Z");
  });
  assert.equal(menuCalls().length, 1, "one try, no second within the hour");
  assert.ok(await env.DB.prepare("SELECT 1 FROM bot_state WHERE k = 'bot_commands_failed_at'").first());
  assert.ok(errors.some((e) => /setMyCommands 0: network/.test(e)), errors.join("\n"));
  await tick(env, "2026-12-10T07:01:00Z");
  assert.equal(menuCalls().length, 2);
  assert.ok(await env.DB.prepare("SELECT 1 FROM bot_state WHERE k = 'bot_commands'").first());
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

// ── оператор → байеры (CM_ID из BI), выбор владельца c) ──
// Коды и имена байеров — выдуманные; в хаб их кладёт пуш (accounts, cms), как это делает скрипт выгрузки.
async function pushBuyers(env, accounts, cms) {
  const res = await worker.fetch(new Request("https://hub/v1/bi-ftd", { method: "POST",
    headers: { "content-type": "application/json", Authorization: `Bearer ${KEY}` },
    body: JSON.stringify({ loaded_at: null, days: [], accounts, cms }) }), env);
  assert.equal(res.status, 200);
}
const rc = (alias, adset, cm, ftds) => ({ alias, adset, cm, ftds });
const acc = (alias, cm, day = "2026-12-09") => ({ alias, cm, day });
// Строка байера под оператором: сразу после строки оператора, с отступом в 2 пробела.
const nestedUnder = (t, op) => {
  const lines = pre(t);
  const i = lines.findIndex((l) => l.startsWith(op + " "));
  assert.ok(i >= 0, `no operator ${op}`);
  const out = [];
  for (const l of lines.slice(i + 1)) { if (!l.startsWith("  ")) break; out.push(l.trim().split(/\s{2,}/)); }
  return out;
};

// Manager A запускал на аккаунтах двух байеров (Uno, Dos) и на аккаунте вне BI; Zed Q — на аккаунте Uno
// (один байер у двух операторов); Cat C — только на аккаунте с кодом без имени.
async function buyersWorld(env, at = "2026-12-09T10:00:00.000+00:00") {
  await addRun(env, { manager: "Manager A", account: "FacebookTst100 - Alpha", adsets: ["CL_a_1"], at });
  await addRun(env, { manager: "Manager A", account: "FacebookTst200 - Beta", adsets: ["CL_b_1"], at });
  await addRun(env, { manager: "Manager A", account: "FacebookTst400", adsets: ["CL_d_1"], at });
  await addRun(env, { manager: "Zed Q", account: "FacebookTst300", adsets: ["CL_c_1"], at, outcome: "failed" });
  await addRun(env, { manager: "Cat C", account: "FacebookTst900", adsets: ["CL_z_1"], at });
  await pushBuyers(env, [acc("FacebookTst100", "C1"), acc("FacebookTst200", "C2"), acc("FacebookTst300", "C1"), acc("FacebookTst900", "C9")],
    [{ code: "C1", name: "Buyer Uno" }, { code: "C2", name: "Buyer Dos" }]);
}
const buyersDay9 = ["2026-12-09", [rc("FacebookTst100", "CL_a_1", "C1", 2), rc("FacebookTst100", "Unknown", "C1", 1),
  rc("FacebookTst200", "CL_b_1", "C2", 1), rc("FacebookTst300", "CL_c_1", "C1", 3), rc("FacebookTst900", "CL_z_1", "C9", 4)]];

test("c) digest: operator rows with their buyers nested; operator = sum of its buyers; one buyer under two operators", async () => {
  const env = makeEnv();
  await buyersWorld(env);
  await push(env, [buyersDay9]);
  await tick(env, "2026-12-10T07:20:00Z");
  const d = digests()[0];
  assert.deepEqual(row(d, "Manager"), ["Manager", "3", "3", "0", "4*"]);
  assert.deepEqual(nestedUnder(d, "Manager"), [["Buyer U", "1", "1", "0", "3*"], ["Buyer D", "1", "1", "0", "1"], ["?", "1", "1", "0", "0"]]);
  // Строка оператора = сумма байеров по каждой колонке
  assert.deepEqual(row(d, "Zed"), ["Zed", "1", "0", "1", "3"]);
  assert.deepEqual(nestedUnder(d, "Zed"), [["Buyer U", "1", "0", "1", "3"]], "the same buyer also under the second operator");
  // Все байеры Cat неизвестны (код без имени) — одна строка, без вложенных; её FTD всё равно в итоге
  assert.deepEqual(row(d, "Cat"), ["Cat", "1", "1", "0", "4"]);
  assert.deepEqual(nestedUnder(d, "Cat"), []);
  assert.deepEqual(row(d, "Итого"), ["Итого", "5", "4", "1", "11*"]);
  const lines = pre(d);
  for (const l of lines) assert.equal(l.length, lines[0].length, `misaligned: "${l}"`);
  assert.ok(lines[0].length <= TABLE_MAX);
});

test("c) operator sums: every column of an operator row equals the sum of its buyer rows", async () => {
  const env = makeEnv();
  await buyersWorld(env);
  await push(env, [buyersDay9]);
  await tick(env, "2026-12-10T07:20:00Z");
  const d = digests()[0];
  for (const op of ["Manager", "Zed"]) {
    const top = row(d, op).slice(1).map((c) => Number(c.replace("*", "")));
    const subs = nestedUnder(d, op).map((b) => b.slice(1).map((c) => Number(c.replace("*", "").replace("–", "0"))));
    assert.deepEqual(top, top.map((_, i) => subs.reduce((s, b) => s + b[i], 0)), op);
  }
});

test("c) /today, /mtd and /alltime use the same operator → buyer rows; the follow-up nests FTD by buyer", async () => {
  const env = makeEnv();
  await buyersWorld(env, new Date().toISOString());
  await hook(env, "/today");
  assert.deepEqual(nestedUnder(texts()[0], "Manager"), [["Buyer D", "1", "1", "0"], ["Buyer U", "1", "1", "0"], ["?", "1", "1", "0"]]);
  const env2 = makeEnv();
  await buyersWorld(env2);
  await push(env2, [buyersDay9]);
  for (const fromDay of ["2026-12-01", null]) {
    const t = await rangeText(env2, Date.parse("2026-12-10T08:00:00Z"), { title: "x", fromDay });
    assert.deepEqual(nestedUnder(t, "Manager")[0], ["Buyer U", "1", "1", "0", "3*"]);
    assert.deepEqual(nestedUnder(t, "Zed"), [["Buyer U", "1", "0", "1", "3"]]);
  }
  // догрузка дня после дайджеста: «💰 FTD» тоже по байерам
  const env3 = makeEnv();
  await buyersWorld(env3);
  await tick(env3, "2026-12-10T07:20:00Z");
  await push(env3, [buyersDay9]);
  await tick(env3, "2026-12-10T17:00:00Z");
  const f = followUps().at(-1);
  assert.deepEqual(row(f, "Manager"), ["Manager", "4*"]);
  assert.deepEqual(nestedUnder(f, "Manager"), [["Buyer U", "3*"], ["Buyer D", "1"]]);
});

test("c) nested rows keep ≤ 34 characters with long buyer names and big numbers", async () => {
  const env = makeEnv();
  await addRun(env, { manager: "Averyveryverylongname Person", account: "FacebookTst100", adsets: ["CL_a_1"], at: "2026-12-09T10:00:00.000+00:00" });
  await pushBuyers(env, [acc("FacebookTst100", "C1")], [{ code: "C1", name: "Anotherveryverylongbuyer Name" }]);
  await push(env, [["2026-12-09", [rc("FacebookTst100", "CL_a_1", "C1", 999)]]]);
  await tick(env, "2026-12-10T07:20:00Z");
  const lines = pre(digests()[0]);
  for (const l of lines) {
    assert.equal(l.length, lines[0].length, `misaligned: "${l}"`);
    assert.ok(l.length <= TABLE_MAX, `too wide: "${l}"`);
  }
  assert.ok(lines.some((l) => /^ {2}Another… +1 /.test(l)), lines.join("\n"));
});

test("c) BI buyers unreadable: the table still goes, one row per operator", async () => {
  const env = makeEnv();
  await buyersWorld(env);
  await env.DB.exec("DROP TABLE bi_cm");
  const errors = await quiet(() => tick(env, "2026-12-10T07:20:00Z"));
  const d = digests()[0];
  assert.deepEqual(row(d, "Manager").slice(0, 4), ["Manager", "3", "3", "0"]);
  assert.deepEqual(nestedUnder(d, "Manager"), []);
  assert.ok(errors.some((e) => /BI buyers/.test(e)), errors.join("\n"));
});

test("R1: buyer tables broken — the follow-up still goes, one row per operator", async () => {
  for (const table of ["bi_cm", "bi_accounts"]) {
    sent = [];
    const env = makeEnv();
    await buyersWorld(env);
    await tick(env, "2026-12-10T07:20:00Z");                 // 9 Dec не загружен → ждём
    await push(env, [buyersDay9]);
    await env.DB.exec(`DROP TABLE ${table}`);
    const errors = await quiet(() => tick(env, "2026-12-10T17:00:00Z"));
    const f = followUps();
    assert.equal(f.length, 1, table);
    assert.deepEqual(row(f[0], "Manager"), ["Manager", "4*"]);
    assert.deepEqual(nestedUnder(f[0], "Manager"), [], "no buyer rows");
    assert.deepEqual(row(f[0], "Итого"), ["Итого", "11*"]);
    assert.ok(await env.DB.prepare("SELECT 1 FROM bot_state WHERE k = 'ftd:2026-12-09'").first(), "marked as sent");
    if (table === "bi_cm") assert.ok(errors.some((e) => /cannot read BI buyers/.test(e)), errors.join("\n"));
  }
});

test("R2: buyer tables broken — /mtd and /alltime still answer with FTD, one row per operator", async () => {
  const env = makeEnv();
  await buyersWorld(env);
  await push(env, [buyersDay9]);
  await env.DB.exec("DROP TABLE bi_cm");
  for (const fromDay of ["2026-12-01", null]) {
    let t;
    const errors = await quiet(async () => { t = await rangeText(env, Date.parse("2026-12-10T08:00:00Z"), { title: "x", fromDay }); });
    assert.deepEqual(row(t, "Manager"), ["Manager", "3", "3", "0", "4*"]);
    assert.deepEqual(nestedUnder(t, "Manager"), []);
    assert.deepEqual(row(t, "Итого"), ["Итого", "5", "4", "1", "11*"]);
    assert.ok(errors.some((e) => /cannot read BI buyers/.test(e)), errors.join("\n"));
  }
  // The bot takes "now" from Date.now(): keep it in the month of the pushed data (ACL-3650).
  const realNow = Date.now;
  Date.now = () => Date.parse("2026-12-10T08:00:00Z");
  try { await quiet(() => hook(env, "/mtd")); } finally { Date.now = realNow; }
  assert.match(texts().at(-1), /Manager\s+3\s+3\s+0\s+4\*/);
});
