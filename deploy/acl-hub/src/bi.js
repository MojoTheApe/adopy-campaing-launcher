// ACL-3160: депозиты (FTD) из BI. BI сам в хаб не ходит: read-only задание (n8n или
// scripts/acl_hub_bi_push.py) читает BI и кладёт сгруппированные строки сюда (POST /v1/bi-ftd, BI_PUSH_KEY).
// Дайджест и команды читают только D1.
import { json } from "./respond.js";
import { bearer, sameSecret } from "./auth.js";

// Имя аккаунта ACL → ACCOUNT_ALIAS в BI. Совпадает с config/account_name_rules.json (тест паритета).
export const BI_ALIAS_RULES = [["KLD_BFL_", "FacebookMKTOBFL"], ["KLD_BFM_", "FacebookMKTOBFM"]];
export const BI_MIN_ROWS = 200;            // день с меньшим числом строк — недогруженный, не «загружен»
// Пределы одного пуша. Скрипт scripts/acl_hub_bi_push.py режет окно на пуши под них (тест паритета).
export const MAX_BODY = 512 * 1024;        // байт
const MAX_DAYS = 40;                       // окно пуша: с 1-го числа (или вчера − 7) по вчера, ≤ 38 дней
const MAX_ROWS = 3000;
const MAX_ACCOUNTS = 3000;
const MAX_CMS = 500;
// D1: не больше 100 параметров на оператор.
export const ROWS_PER_INSERT = 20;         // bi_ftd: 5 параметров на строку
export const ACCOUNTS_PER_INSERT = 33;     // bi_accounts: 3 параметра
export const CMS_PER_INSERT = 50;          // bi_cm: 2 параметра
// Тариф Workers Free — 50 запросов к D1 на вызов (каждый оператор batch считается). Пуш — ≤ 45 операторов
// одной транзакцией, на любом тарифе; длинное окно скрипт шлёт несколькими пушами.
export const MAX_STMTS = 45;
export const dayStatementCount = (rows) => 2 + Math.ceil(rows / ROWS_PER_INSERT);   // DELETE + INSERT… + bi_loads
export const metaStatementCount = (accounts, cms) => Math.ceil(accounts / ACCOUNTS_PER_INSERT) + Math.ceil(cms / CMS_PER_INSERT);
const DAY_RE = /^\d{4}-\d{2}-\d{2}$/;
const iso = (ms) => new Date(ms).toISOString().replace("Z", "+00:00");

export function biAlias(label) {
  const s = String(label ?? "").trim();
  const low = s.toLowerCase();
  for (const [from, to] of BI_ALIAS_RULES) {
    if (low.startsWith(from.toLowerCase())) return to + s.slice(from.length).split(/\s+/)[0];
  }
  return s.split(/\s+/)[0] || "";
}

const only = (obj, keys) => obj && typeof obj === "object" && !Array.isArray(obj) && Object.keys(obj).every((k) => keys.includes(k));
const name = (v) => typeof v === "string" && v.trim().length >= 1 && v.length <= 200;
const count = (v, min, max) => Number.isInteger(v) && v >= min && v <= max;

// { error } — неверная форма (причина уходит в ответ 400: это текст хаба, без данных BI). Строки, отличающиеся только регистром, складываются.
// cm — CM_ID из BI (байер); accounts — байер аккаунта на день; cms — имена байеров. Все три необязательны.
const code = (v) => typeof v === "string" && v.trim().length >= 1 && v.length <= 32;
function parsePush(body) {
  const bad = (error) => ({ error });
  if (!only(body, ["loaded_at", "days", "accounts", "cms"]) || !Array.isArray(body.days)) return bad("top level: only loaded_at, days[], accounts[], cms[]");
  if (body.loaded_at === undefined) return bad("loaded_at missing");
  if (body.loaded_at !== null && !(typeof body.loaded_at === "string" && body.loaded_at.length <= 40)) return bad("loaded_at");
  if (body.days.length > MAX_DAYS) return bad(`more than ${MAX_DAYS} days`);
  const accountsIn = body.accounts ?? [];
  const cmsIn = body.cms ?? [];
  if (!Array.isArray(accountsIn) || accountsIn.length > MAX_ACCOUNTS) return bad(`accounts: not a list or more than ${MAX_ACCOUNTS}`);
  if (!Array.isArray(cmsIn) || cmsIn.length > MAX_CMS) return bad(`cms: not a list or more than ${MAX_CMS}`);
  const seen = new Set();
  let total = 0;
  const days = [];
  for (const d of body.days) {
    if (!only(d, ["day", "rows_total", "ftd_total", "rows"])) return bad("day: unknown fields");
    if (typeof d.day !== "string" || !DAY_RE.test(d.day)) return bad("day: not YYYY-MM-DD");
    if (seen.has(d.day)) return bad(`day ${d.day}: twice`);
    if (!count(d.rows_total, 0, 1e9) || !count(d.ftd_total, 0, 1e9) || !Array.isArray(d.rows)) return bad(`day ${d.day}: rows_total, ftd_total or rows`);
    seen.add(d.day);
    total += d.rows.length;
    if (total > MAX_ROWS) return bad(`more than ${MAX_ROWS} rows`);
    const rows = new Map();
    for (const r of d.rows) {
      if (!only(r, ["alias", "adset", "cm", "ftds"])) return bad(`day ${d.day}: row has unknown fields`);
      if (!name(r.alias) || !name(r.adset)) return bad(`day ${d.day}: alias or adset empty or over 200 characters`);
      if (r.cm !== undefined && !code(r.cm)) return bad(`day ${d.day}: cm empty or over 32 characters`);
      if (!count(r.ftds, 1, 1000)) return bad(`day ${d.day}: ftds not an integer 1..1000`);
      const cm = r.cm === undefined ? "" : r.cm.trim();
      const k = `${r.alias.trim().toLowerCase()}|${r.adset.trim().toLowerCase()}|${cm}`;
      const prev = rows.get(k);
      rows.set(k, prev ? { ...prev, ftds: prev.ftds + r.ftds } : { alias: r.alias.trim(), adset: r.adset.trim(), cm, ftds: r.ftds });
    }
    days.push({ day: d.day, rows_total: d.rows_total, ftd_total: d.ftd_total, rows: [...rows.values()] });
  }
  const accounts = new Map();
  for (const a of accountsIn) {
    if (!only(a, ["alias", "cm", "day"]) || !name(a.alias) || !code(a.cm) || typeof a.day !== "string" || !DAY_RE.test(a.day)) {
      return bad("accounts: each is {alias, cm, day}");
    }
    const k = a.alias.trim().toLowerCase();
    const prev = accounts.get(k);
    if (!prev || a.day >= prev.day) accounts.set(k, { alias: a.alias.trim(), cm: a.cm.trim(), day: a.day });
  }
  const cms = new Map();
  for (const c of cmsIn) {
    if (!only(c, ["code", "name"]) || !code(c.code) || !name(c.name)) return bad("cms: each is {code, name}");
    cms.set(c.code.trim(), c.name.trim());
  }
  return { loaded_at: body.loaded_at, days, accounts: [...accounts.values()], cms: [...cms].map(([c, n]) => ({ code: c, name: n })) };
}

// Операторы одного дня: удалить его строки, вставить новые, обновить загрузку. День никогда не делится между транзакциями.
function dayStatements(db, d, loadedAt, receivedAt) {
  const out = [db.prepare("DELETE FROM bi_ftd WHERE day = ?").bind(d.day)];
  for (let i = 0; i < d.rows.length; i += ROWS_PER_INSERT) {
    const part = d.rows.slice(i, i + ROWS_PER_INSERT);
    out.push(db.prepare(`INSERT INTO bi_ftd (day, account_alias, adset_name, cm, ftds) VALUES ${part.map(() => "(?, ?, ?, ?, ?)").join(", ")}`)
      .bind(...part.flatMap((r) => [d.day, r.alias, r.adset, r.cm, r.ftds])));
  }
  out.push(db.prepare("INSERT INTO bi_loads (day, loaded_at, rows_total, ftd_total, received_at) VALUES (?, ?, ?, ?, ?) "
    + "ON CONFLICT(day) DO UPDATE SET loaded_at = excluded.loaded_at, rows_total = excluded.rows_total, "
    + "ftd_total = excluded.ftd_total, received_at = excluded.received_at")
    .bind(d.day, loadedAt, d.rows_total, d.ftd_total, receivedAt));
  return out;
}

// Байеры аккаунтов (более поздний день не затирается более ранним) и имена байеров.
function metaStatements(db, accounts, cms) {
  const out = [];
  for (let i = 0; i < accounts.length; i += ACCOUNTS_PER_INSERT) {
    const part = accounts.slice(i, i + ACCOUNTS_PER_INSERT);
    out.push(db.prepare(`INSERT INTO bi_accounts (account_alias, cm, day) VALUES ${part.map(() => "(?, ?, ?)").join(", ")} `
      + "ON CONFLICT(account_alias) DO UPDATE SET cm = excluded.cm, day = excluded.day WHERE excluded.day >= bi_accounts.day")
      .bind(...part.flatMap((a) => [a.alias, a.cm, a.day])));
  }
  for (let i = 0; i < cms.length; i += CMS_PER_INSERT) {
    const part = cms.slice(i, i + CMS_PER_INSERT);
    out.push(db.prepare(`INSERT INTO bi_cm (code, name) VALUES ${part.map(() => "(?, ?)").join(", ")} `
      + "ON CONFLICT(code) DO UPDATE SET name = excluded.name")
      .bind(...part.flatMap((c) => [c.code, c.name])));
  }
  return out;
}

export async function handleBiPush(request, env) {
  if (!env.BI_PUSH_KEY) return json({ error: "not configured" }, 503);
  if (!(await sameSecret(bearer(request), env.BI_PUSH_KEY))) return json({ error: "unauthorized" }, 401);
  const raw = await request.arrayBuffer();
  if (raw.byteLength > MAX_BODY) return json({ error: "too large" }, 413);
  let body;
  try { body = JSON.parse(new TextDecoder().decode(raw)); } catch (_) { return json({ error: "bad json" }, 400); }
  const p = parsePush(body);
  if (p.error) return json({ error: `bad payload: ${p.error}` }, 400);
  const need = p.days.reduce((s, d) => s + dayStatementCount(d.rows.length), 0) + metaStatementCount(p.accounts.length, p.cms.length);
  if (need > MAX_STMTS) return json({ error: `too large: ${need} D1 statements, limit ${MAX_STMTS}; send fewer days per push` }, 413);
  const receivedAt = iso(Date.now());
  // Весь пуш — одна транзакция: при сбое ни один его день не меняется; дни прежних пушей уже записаны целиком.
  try {
    const stmts = [...metaStatements(env.DB, p.accounts, p.cms), ...p.days.flatMap((d) => dayStatements(env.DB, d, p.loaded_at, receivedAt))];
    if (stmts.length) await env.DB.batch(stmts);
  } catch (err) {
    console.error(`bi push: D1 write failed: ${err?.message || err}`);
    return json({ error: "storage unavailable, retry" }, 503);
  }
  return json({ ok: true, days: p.days.length, rows: p.days.reduce((s, d) => s + d.rows.length, 0), accounts: p.accounts.length, cms: p.cms.length });
}

export async function biLoaded(env, day) {
  return Boolean(await env.DB.prepare("SELECT 1 FROM bi_loads WHERE day = ? AND rows_total >= ?").bind(day, BI_MIN_ROWS).first());
}

// Последний загруженный день в [from, to] или null.
export async function lastLoadedDay(env, from, to) {
  return (await env.DB.prepare("SELECT max(day) AS d FROM bi_loads WHERE day >= ? AND day <= ? AND rows_total >= ?")
    .bind(from, to, BI_MIN_ROWS).first("d")) || null;
}

export async function firstLoadedDay(env) {
  return (await env.DB.prepare("SELECT min(day) AS d FROM bi_loads WHERE rows_total >= ?").bind(BI_MIN_ROWS).first("d")) || null;
}

// Кому принадлежат пары (аккаунт BI, ад-сет) и аккаунты: все кампании, когда-либо запущенные через ACM
// (не dry run, с id кампании). Спорную пару или аккаунт получает менеджер самого позднего прогона.
export async function loadAttribution(env) {
  const { results } = await env.DB.prepare(
    "SELECT r.manager, r.account, r.campaign, r.adset_names, r.finished_at FROM runs r LEFT JOIN jobs j ON j.job_id = r.job_id "
    + "WHERE r.campaign_id IS NOT NULL AND r.manager IS NOT NULL AND coalesce(j.dry_run, 0) = 0",
  ).all();
  const pairs = new Map();
  const accounts = new Map();
  const claim = (map, key, manager, at) => {
    const prev = map.get(key);
    if (!prev || at >= prev.at) map.set(key, { manager, at });
  };
  for (const r of results) {
    const alias = biAlias(r.account).toLowerCase();
    if (!alias) continue;
    let names = [];
    try { const v = JSON.parse(r.adset_names || "[]"); if (Array.isArray(v)) names = v.filter((x) => typeof x === "string" && x.trim()); } catch (_) { /* битый список */ }
    if (!names.length && r.campaign) names = [r.campaign];
    const at = r.finished_at || "";
    for (const n of names) claim(pairs, `${alias}\n${n.trim().toLowerCase()}`, r.manager, at);
    claim(accounts, alias, r.manager, at);
  }
  return { pairs, accounts };
}

// FTD по менеджерам за дни [from, to] (null — без границы). campaign — по ад-сету кампании, account — «Unknown» на аккаунте.
// buyers — то же по байерам менеджера: ключ — CM_ID строки BI; строка без CM_ID (пусто или «Unknown») — ключ аккаунта,
// его байера даёт ftdBuyer: тот же, что у кампаний этого аккаунта.
const ACCOUNT_KEY = "\naccount:";
const noCm = (cm) => !cm.trim() || cm.trim().toLowerCase() === "unknown";
export const ftdBuyer = (accountCm, key) => (key.startsWith(ACCOUNT_KEY) ? accountCm.get(key.slice(ACCOUNT_KEY.length)) || "" : key);

export async function ftdBetween(env, attr, from, to) {
  const { results } = await env.DB.prepare(
    "SELECT account_alias AS alias, adset_name AS adset, cm, sum(ftds) AS ftds FROM bi_ftd WHERE day >= ? AND day <= ? "
    + "GROUP BY account_alias, adset_name, cm",
  ).bind(from || "0000-00-00", to || "9999-99-99").all();
  const byManager = new Map();
  let total = 0;
  const add = (manager, kind, cm, n) => {
    const b = byManager.get(manager) || byManager.set(manager, { campaign: 0, account: 0, buyers: new Map() }).get(manager);
    b[kind] += n;
    const c = b.buyers.get(cm) || b.buyers.set(cm, { campaign: 0, account: 0 }).get(cm);
    c[kind] += n;
    total += n;
  };
  for (const r of results) {
    const alias = String(r.alias).toLowerCase();
    const adset = String(r.adset).toLowerCase();
    const raw = String(r.cm ?? "");
    const cm = noCm(raw) ? ACCOUNT_KEY + alias : raw;
    const n = Number(r.ftds) || 0;
    const pair = attr.pairs.get(`${alias}\n${adset}`);
    if (pair) add(pair.manager, "campaign", cm, n);
    else if (adset === "unknown" && attr.accounts.has(alias)) add(attr.accounts.get(alias).manager, "account", cm, n);
  }
  return { byManager, total };
}

// Байеры из BI: аккаунт (alias, без регистра) → CM_ID и CM_ID → имя.
// Аккаунта в BI нет — байер тот, кому аккаунт назначен в ACM (account_assignments, последний по времени назначения).
// Имя из ACM совпало по первому слову ровно с одним байером BI — берём его CM_ID (одна строка, не две);
// иначе — свой код «acm:<имя>». Юзер без имени или с почтой вместо имени не подставляется (почта в бот не идёт). Сбой чтения ACM — только BI.
const firstWord = (s) => String(s || "").trim().split(/\s+/)[0].toLowerCase();
async function acmOwners(env) {
  try {
    const { results } = await env.DB.prepare(
      "SELECT a.account_name AS account, trim(u.name) AS name FROM account_assignments a JOIN users u ON u.email = a.user_email "
      + "WHERE a.removed_at IS NULL AND coalesce(u.disabled, 0) = 0 AND trim(coalesce(u.name, '')) != '' "
      + "AND instr(u.name, '@') = 0 ORDER BY a.assigned_at",
    ).all();
    return results;
  } catch (err) {
    console.error(`buyers: cannot read ACM assignments: ${err?.message || err}`);
    return [];
  }
}

export async function loadBuyers(env) {
  const { results: acc } = await env.DB.prepare("SELECT account_alias AS alias, cm FROM bi_accounts").all();
  const { results: names } = await env.DB.prepare("SELECT code, name FROM bi_cm").all();
  const accountCm = new Map(acc.map((a) => [String(a.alias).toLowerCase(), String(a.cm)]));
  const nameMap = new Map(names.map((c) => [String(c.code), String(c.name)]));
  const byFirst = new Map();
  for (const [code, name] of nameMap) { const f = firstWord(name); byFirst.set(f, byFirst.has(f) ? null : code); }
  const inBi = new Set(accountCm.keys());
  for (const o of await acmOwners(env)) {
    const alias = biAlias(o.account).toLowerCase();
    if (!alias || inBi.has(alias)) continue;
    let code = byFirst.get(firstWord(o.name));
    if (!code) { code = `acm:${o.name.toLowerCase()}`; nameMap.set(code, o.name); }
    accountCm.set(alias, code);   // ORDER BY assigned_at: последнее назначение перезаписывает
  }
  return { accountCm, names: nameMap };
}
