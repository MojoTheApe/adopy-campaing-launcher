// /operator: один оператор по байерам — Байер · Камп · Акк · FTD. FTD по дню депозита с любой кампании оператора.
// Имена, аккаунты и ад-сеты — выдуманные.
import { test, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { FakeD1 } from "./fake-d1.js";
import { addRun } from "./bi-helpers.js";
import { ftdFollowUpText, operatorPeriod, operatorText, rangeText } from "../src/alerts.js";
import { TABLE_MAX } from "../src/table.js";
import { BOT_COMMANDS } from "../src/telegram.js";
import worker from "../src/index.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const BOT = "123456:" + "B".repeat(35);
const HOOK = "hook_" + "s".repeat(30);
const KEY = "bipush_" + "k".repeat(30);
const CHAT = "555";

let sent, realFetch;
beforeEach(() => {
  sent = []; realFetch = globalThis.fetch;
  globalThis.fetch = async (url, init) => {
    if (!String(url).startsWith("https://api.telegram.org/")) throw new Error(`network in test: ${url}`);
    sent.push({ url: String(url), body: JSON.parse(init.body) });
    return new Response(JSON.stringify({ ok: true, result: {} }), { status: 200 });
  };
});
afterEach(() => { globalThis.fetch = realFetch; });

const makeEnv = () => ({ DB: new FakeD1().applyMigrations(MIGRATIONS), TG_BOT_TOKEN: BOT, TG_WEBHOOK_SECRET: HOOK,
  TG_ALLOWED_CHATS: CHAT, HUB_URL: "https://hub.example", BI_PUSH_KEY: KEY });
const texts = () => sent.filter((s) => s.url.endsWith("/sendMessage")).map((s) => s.body.text);
const pre = (t) => { const m = /<pre>([\s\S]*?)<\/pre>/.exec(t); assert.ok(m, `no <pre> in ${t}`); return m[1].split("\n"); };
const row = (t, name) => {
  const line = pre(t).find((l) => l.startsWith(name + " "));
  assert.ok(line, `no row ${name} in\n${pre(t).join("\n")}`);
  return line.trim().split(/\s{2,}/);
};
const hook = (env, text) => worker.fetch(new Request("https://hub/tg/webhook", { method: "POST",
  headers: { "content-type": "application/json", "X-Telegram-Bot-Api-Secret-Token": HOOK },
  body: JSON.stringify({ update_id: 1, message: { message_id: 1, chat: { id: Number(CHAT) }, text } }) }), env);

async function push(env, days) {
  const body = { loaded_at: "2026-12-20T09:00:00+02:00",
    accounts: [{ alias: "FacebookTst100", cm: "C1", day: "2026-12-01" }, { alias: "FacebookTst101", cm: "C1", day: "2026-12-01" },
      { alias: "FacebookTst200", cm: "C2", day: "2026-12-01" }],
    cms: [{ code: "C1", name: "Nolan One" }, { code: "C2", name: "Olan Two" }],
    days: days.map(([day, rows]) => ({ day, rows_total: 500, ftd_total: rows.reduce((s, x) => s + x.ftds, 0), rows })) };
  const res = await worker.fetch(new Request("https://hub/v1/bi-ftd", { method: "POST",
    headers: { "content-type": "application/json", Authorization: `Bearer ${KEY}` }, body: JSON.stringify(body) }), env);
  assert.equal(res.status, 200);
}
const r = (alias, adset, cm, ftds) => ({ alias, adset, cm, ftds });
const NOW = Date.parse("2026-12-21T10:00:00Z");

// Olga: 10 Dec — 2 кампании на Tst100 и 1 на Tst101 (байер Nolan), 17 Dec — 1 на Tst200 (Olan) и 1 на Tst999 (вне BI).
// Bob — чужой оператор на Tst100. dry run и кампания без id не считаются.
async function seed(env) {
  await env.DB.prepare("INSERT INTO machines (machine_id, manager) VALUES ('m1', 'Olga Samplova'), ('m2', 'Bob B')").run();
  const A = "Olga Samplova";
  await addRun(env, { manager: A, account: "FacebookTst100 - Alpha", adsets: ["CL_a_1"], campaign: "CL_a_1", at: "2026-12-10T08:00:00.000+00:00" });
  await addRun(env, { manager: A, account: "FacebookTst100 - Alpha", adsets: ["CL_a_2"], campaign: "CL_a_2", at: "2026-12-10T09:00:00.000+00:00" });
  await addRun(env, { manager: A, account: "FacebookTst101", adsets: ["CL_a_3"], campaign: "CL_a_3", at: "2026-12-10T10:00:00.000+00:00" });
  await addRun(env, { manager: A, account: "FacebookTst200", adsets: ["CL_u_1"], campaign: "CL_u_1", at: "2026-12-17T10:00:00.000+00:00" });
  await addRun(env, { manager: A, account: "FacebookTst999", adsets: ["CL_z_1"], campaign: "CL_z_1", at: "2026-12-17T11:00:00.000+00:00" });
  await addRun(env, { manager: A, account: "FacebookTst200", adsets: ["CL_d_1"], campaign: "CL_d_1", at: "2026-12-17T12:00:00.000+00:00", dry: true });
  await addRun(env, { manager: A, account: "FacebookTst200", adsets: ["CL_n_1"], campaign: "CL_n_1", at: "2026-12-17T13:00:00.000+00:00", campaignId: null, outcome: "failed" });
  await addRun(env, { manager: "Bob B", account: "FacebookTst100", adsets: ["CL_b_1"], campaign: "CL_b_1", at: "2026-12-12T10:00:00.000+00:00" });
  // FTD: 12 Dec — с кампании 10 Dec (Nolan); 17 Dec — Nolan + Olan; 19 Dec — Unknown на аккаунте Olan; Bob — не Ольгины.
  await push(env, [["2026-12-12", [r("FacebookTst100", "CL_a_1", "C1", 2)]],
    ["2026-12-17", [r("FacebookTst101", "CL_a_3", "C1", 1), r("FacebookTst200", "CL_u_1", "C2", 3), r("FacebookTst100", "CL_b_1", "C1", 5)]],
    ["2026-12-19", [r("FacebookTst200", "Unknown", "C2", 1)]]]);
}

test("month: buyers with campaigns, distinct accounts and FTD by deposit day; ? for an account outside BI", async () => {
  const env = makeEnv();
  await seed(env);
  const t = await operatorText(env, NOW, "Olga Samplova", operatorPeriod(NOW, "mtd"));
  assert.match(t, /<b>👤 Olga Samplova · 1 Dec – 21 Dec<\/b>/);
  assert.match(pre(t)[0], /^Байер\s+Камп\s+Акк\s+FTD$/);
  assert.deepEqual(row(t, "Nolan"), ["Nolan", "3", "2", "3"], "2 on 12 Dec from a 10 Dec campaign + 1 on 17 Dec; Bob's 5 not hers");
  assert.deepEqual(row(t, "Olan"), ["Olan", "1", "1", "4*"], "3 by campaign + 1 Unknown on the account");
  assert.deepEqual(row(t, "?"), ["?", "1", "1", "0"]);
  assert.deepEqual(row(t, "Итого"), ["Итого", "5", "4", "7*"]);
  for (const l of pre(t)) assert.ok(l.length <= TABLE_MAX, `too wide: ${l}`);
  assert.match(t, /FTD — 1 Dec – 19 Dec, по дню депозита/);
  assert.match(t, /\? — аккаунта нет ни в BI, ни в назначениях ACM/);
});

test("one day: FTD that came that day even when the campaign was launched earlier", async () => {
  const env = makeEnv();
  await seed(env);
  const t = await operatorText(env, NOW, "Olga Samplova", operatorPeriod(NOW, "2026-12-12"));
  assert.match(t, /· 12 Dec<\/b>/);
  assert.deepEqual(row(t, "Nolan"), ["Nolan", "0", "0", "2"]);
  const d17 = await operatorText(env, NOW, "Olga Samplova", operatorPeriod(NOW, "2026-12-17"));
  assert.deepEqual(row(d17, "Olan"), ["Olan", "1", "1", "3"]);
  assert.deepEqual(row(d17, "Nolan"), ["Nolan", "0", "0", "1"]);
  assert.deepEqual(row(d17, "Итого"), ["Итого", "2", "2", "4"]);
});

test("today: no BI day yet → table without FTD and a note; empty day → plain text", async () => {
  const env = makeEnv();
  await seed(env);
  const t = await operatorText(env, NOW, "Olga Samplova", operatorPeriod(NOW, "today"));
  assert.match(t, /No campaigns and no FTD in this period\./);
  assert.match(t, /FTD: в BI ещё нет данных за этот период/);
});

test("period parsing", () => {
  assert.deepEqual(operatorPeriod(NOW, undefined), { fromDay: "2026-12-01", toDay: "2026-12-21" });
  assert.deepEqual(operatorPeriod(NOW, "yesterday"), { fromDay: "2026-12-20", toDay: "2026-12-20" });
  assert.deepEqual(operatorPeriod(NOW, "all"), { fromDay: null, toDay: "2026-12-21" });
  assert.equal(operatorPeriod(NOW, "2026-12-30"), null, "future day");
  assert.equal(operatorPeriod(NOW, "Samplova"), null);
  assert.equal(operatorPeriod(NOW, "2026-02-30"), null, "no such day");
});

test("via the bot: name by prefix, period as the last word, usage, unknown name; in the menu and /help", async (ctx) => {
  ctx.mock.timers.enable({ apis: ["Date"], now: NOW });   // бот берёт «сегодня» из часов
  const env = makeEnv();
  await seed(env);
  await hook(env, "/operator olga");
  assert.match(texts()[0], /👤 Olga Samplova · 1 Dec – 21 Dec/);
  await hook(env, "/operator Olga Samplova 2026-12-17");
  assert.match(texts()[1], /👤 Olga Samplova · 17 Dec/);
  await hook(env, "/operator");
  assert.match(texts()[2], /Usage: \/operator/);
  await hook(env, "/operator zzz");
  assert.match(texts()[3], /No operator matches/);
  assert.ok(BOT_COMMANDS.some((c) => c.command === "operator"));
  await hook(env, "/help");
  assert.match(texts()[4], /\/operator/);
});

const assign = async (env, email, name, account, at = "2026-12-01T00:00:00Z", removed = null) => {
  await env.DB.prepare("INSERT OR IGNORE INTO users (email, name, role, created_at) VALUES (?, ?, 'buyer', ?)").bind(email, name, at).run();
  await env.DB.prepare("INSERT INTO account_assignments (user_email, account_name, assigned_at, removed_at) VALUES (?, ?, ?, ?)")
    .bind(email, account, at, removed).run();
};

test("buyer from ACM when the account is not in BI; same first name → the BI buyer's row; BI wins; unassigned stays ?", async () => {
  const env = makeEnv();
  await seed(env);
  await addRun(env, { manager: "Olga Samplova", account: "KLD_BFL_Q77", adsets: ["CL_k_1"], campaign: "CL_k_1", at: "2026-12-17T14:00:00.000+00:00" });
  await addRun(env, { manager: "Olga Samplova", account: "FacebookTst998", adsets: ["CL_y_1"], campaign: "CL_y_1", at: "2026-12-17T15:00:00.000+00:00" });
  await assign(env, "u@x.test", "Olan", "FacebookTst999");          // вне BI → Olan из BI (по первому слову)
  await assign(env, "y@x.test", "Petra", "KLD_BFL_Q77");            // вне BI, в BI такого байера нет → своя строка
  await assign(env, "y@x.test", "Petra", "FacebookTst100");         // в BI (Nolan) — BI главнее
  await assign(env, "n@x.test", "", "FacebookTst998");              // юзер без имени — не подставляется
  const t = await operatorText(env, NOW, "Olga Samplova", operatorPeriod(NOW, "mtd"));
  assert.deepEqual(row(t, "Olan"), ["Olan", "2", "2", "4*"], "Tst200 + Tst999 from ACM");
  assert.deepEqual(row(t, "Nolan"), ["Nolan", "3", "2", "3"], "Tst100 stays with the BI buyer");
  assert.deepEqual(row(t, "Petra"), ["Petra", "1", "1", "0"]);
  assert.deepEqual(row(t, "?"), ["?", "1", "1", "0"], "only the account without a named owner");
  assert.doesNotMatch(t, /@/, "no e-mail in the bot");
});

test("ACM: a removed assignment is ignored; the latest assignment wins; ACM read failure keeps BI buyers", async () => {
  const env = makeEnv();
  await seed(env);
  await assign(env, "u@x.test", "Olan", "FacebookTst999", "2026-12-01T00:00:00Z", "2026-12-05T00:00:00Z");
  let t = await operatorText(env, NOW, "Olga Samplova", operatorPeriod(NOW, "mtd"));
  assert.deepEqual(row(t, "?"), ["?", "1", "1", "0"]);
  // Более позднее назначение вставлено первым: порядок строк в базе не должен решать.
  await assign(env, "d@x.test", "Nolan Other", "FacebookTst999", "2026-12-07T00:00:00Z");
  await assign(env, "y@x.test", "Petra", "FacebookTst999", "2026-12-06T00:00:00Z");
  t = await operatorText(env, NOW, "Olga Samplova", operatorPeriod(NOW, "mtd"));
  assert.deepEqual(row(t, "Nolan"), ["Nolan", "4", "3", "3"], "latest assignee Nolan → the BI Nolan");
  await env.DB.exec("DROP TABLE account_assignments");
  const realError = console.error;
  console.error = () => {};
  try { t = await operatorText(env, NOW, "Olga Samplova", operatorPeriod(NOW, "mtd")); } finally { console.error = realError; }
  assert.deepEqual(row(t, "Nolan"), ["Nolan", "3", "2", "3"]);
  assert.deepEqual(row(t, "?"), ["?", "1", "1", "0"]);
});

test("ACM: a disabled user and a user whose name is an e-mail are not shown", async () => {
  const env = makeEnv();
  await seed(env);
  await assign(env, "y@x.test", "Petra", "FacebookTst999");
  await env.DB.prepare("UPDATE users SET disabled = 1 WHERE email = 'y@x.test'").run();
  await assign(env, "m@x.test", "m@x.test", "FacebookTst999", "2026-12-02T00:00:00Z");
  const t = await operatorText(env, NOW, "Olga Samplova", operatorPeriod(NOW, "mtd"));
  assert.deepEqual(row(t, "?"), ["?", "1", "1", "0"]);
  assert.doesNotMatch(t, /Petra|@x/);
});

// Пустой CM_ID в BI: пуш не присылает аккаунт в accounts, но его FTD приходят с cm «Unknown» (старый пуш — без поля cm).
test("BI rows without a CM_ID follow the account's buyer in /operator, /mtd and the FTD follow-up; a known CM_ID wins", async () => {
  const env = makeEnv();
  await seed(env);
  await assign(env, "y@x.test", "Petra", "FacebookTst999");
  await push(env, [["2026-12-18", [r("FacebookTst999", "CL_z_1", "Unknown", 4), r("FacebookTst999", "Unknown", undefined, 1),
    r("FacebookTst100", "CL_a_1", "Unknown", 6), r("FacebookTst100", "CL_a_2", "C2", 7)]]]);
  const t = await operatorText(env, NOW, "Olga Samplova", operatorPeriod(NOW, "mtd"));
  assert.deepEqual(row(t, "Petra"), ["Petra", "1", "1", "5*"], "campaigns and FTD in one row");
  assert.deepEqual(row(t, "Nolan"), ["Nolan", "3", "2", "9"], "no CM_ID on the row → the account's BI buyer");
  assert.deepEqual(row(t, "Olan"), ["Olan", "1", "1", "11*"], "a known CM_ID on the row wins over the account");
  assert.ok(!pre(t).some((l) => l.startsWith("? ")), "nothing is left under ?");
  const m = await rangeText(env, NOW, { title: "MTD", fromDay: "2026-12-01" });
  assert.match(pre(m).find((l) => l.startsWith("  Petra")), /^  Petra\s+1\s+1\s+0\s+5\*$/);
  assert.ok(!pre(m).some((l) => l.startsWith("  ?")), pre(m).join("\n"));
  const f = await ftdFollowUpText(env, "2026-12-18");
  assert.match(pre(f).find((l) => l.startsWith("  Petra")), /^  Petra\s+5\*$/);
  assert.ok(!pre(f).some((l) => l.startsWith("  ?")));
});

test("a BI row without a CM_ID on an account nobody owns stays under ?", async () => {
  const env = makeEnv();
  await seed(env);
  await push(env, [["2026-12-18", [r("FacebookTst999", "CL_z_1", "Unknown", 4)]]]);
  const t = await operatorText(env, NOW, "Olga Samplova", operatorPeriod(NOW, "mtd"));
  assert.deepEqual(row(t, "?"), ["?", "1", "1", "4"]);
});

test("buyer tables cannot be read: the report goes out and says so", async () => {
  const env = makeEnv();
  await seed(env);
  await env.DB.exec("DROP TABLE bi_cm");
  const realError = console.error;
  console.error = () => {};
  let t;
  try { t = await operatorText(env, NOW, "Olga Samplova", operatorPeriod(NOW, "mtd")); } finally { console.error = realError; }
  assert.deepEqual(row(t, "?"), ["?", "5", "4", "7*"]);
  assert.match(t, /Buyers: unavailable/);
  assert.doesNotMatch(t, /аккаунта нет ни в BI/);
});
