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
export const ROWS_PER_INSERT = 25;         // 4 параметра на строку: 100 — предел D1 на оператор
// Тариф Workers Free — 50 запросов к D1 на вызов (каждый оператор batch считается). Пуш — ≤ 45 операторов
// одной транзакцией, на любом тарифе; длинное окно скрипт шлёт несколькими пушами.
export const MAX_STMTS = 45;
export const dayStatementCount = (rows) => 2 + Math.ceil(rows / ROWS_PER_INSERT);   // DELETE + INSERT… + bi_loads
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
function parsePush(body) {
  const bad = (error) => ({ error });
  if (!only(body, ["loaded_at", "days"]) || !Array.isArray(body.days)) return bad("top level: only loaded_at and days[]");
  if (body.loaded_at === undefined) return bad("loaded_at missing");
  if (body.loaded_at !== null && !(typeof body.loaded_at === "string" && body.loaded_at.length <= 40)) return bad("loaded_at");
  if (body.days.length > MAX_DAYS) return bad(`more than ${MAX_DAYS} days`);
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
      if (!only(r, ["alias", "adset", "ftds"])) return bad(`day ${d.day}: row has unknown fields`);
      if (!name(r.alias) || !name(r.adset)) return bad(`day ${d.day}: alias or adset empty or over 200 characters`);
      if (!count(r.ftds, 1, 1000)) return bad(`day ${d.day}: ftds not an integer 1..1000`);
      const k = `${r.alias.trim().toLowerCase()}|${r.adset.trim().toLowerCase()}`;
      const prev = rows.get(k);
      rows.set(k, prev ? { ...prev, ftds: prev.ftds + r.ftds } : { alias: r.alias.trim(), adset: r.adset.trim(), ftds: r.ftds });
    }
    days.push({ day: d.day, rows_total: d.rows_total, ftd_total: d.ftd_total, rows: [...rows.values()] });
  }
  return { loaded_at: body.loaded_at, days };
}

// Операторы одного дня: удалить его строки, вставить новые, обновить загрузку. День никогда не делится между транзакциями.
function dayStatements(db, d, loadedAt, receivedAt) {
  const out = [db.prepare("DELETE FROM bi_ftd WHERE day = ?").bind(d.day)];
  for (let i = 0; i < d.rows.length; i += ROWS_PER_INSERT) {
    const part = d.rows.slice(i, i + ROWS_PER_INSERT);
    out.push(db.prepare(`INSERT INTO bi_ftd (day, account_alias, adset_name, ftds) VALUES ${part.map(() => "(?, ?, ?, ?)").join(", ")}`)
      .bind(...part.flatMap((r) => [d.day, r.alias, r.adset, r.ftds])));
  }
  out.push(db.prepare("INSERT INTO bi_loads (day, loaded_at, rows_total, ftd_total, received_at) VALUES (?, ?, ?, ?, ?) "
    + "ON CONFLICT(day) DO UPDATE SET loaded_at = excluded.loaded_at, rows_total = excluded.rows_total, "
    + "ftd_total = excluded.ftd_total, received_at = excluded.received_at")
    .bind(d.day, loadedAt, d.rows_total, d.ftd_total, receivedAt));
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
  const need = p.days.reduce((s, d) => s + dayStatementCount(d.rows.length), 0);
  if (need > MAX_STMTS) return json({ error: `too large: ${need} D1 statements, limit ${MAX_STMTS}; send fewer days per push` }, 413);
  const receivedAt = iso(Date.now());
  // Весь пуш — одна транзакция: при сбое ни один его день не меняется; дни прежних пушей уже записаны целиком.
  try {
    if (p.days.length) await env.DB.batch(p.days.flatMap((d) => dayStatements(env.DB, d, p.loaded_at, receivedAt)));
  } catch (err) {
    console.error(`bi push: D1 write failed: ${err?.message || err}`);
    return json({ error: "storage unavailable, retry" }, 503);
  }
  return json({ ok: true, days: p.days.length, rows: p.days.reduce((s, d) => s + d.rows.length, 0) });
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
export async function ftdBetween(env, attr, from, to) {
  const { results } = await env.DB.prepare(
    "SELECT account_alias AS alias, adset_name AS adset, sum(ftds) AS ftds FROM bi_ftd WHERE day >= ? AND day <= ? "
    + "GROUP BY account_alias, adset_name",
  ).bind(from || "0000-00-00", to || "9999-99-99").all();
  const byManager = new Map();
  let total = 0;
  const add = (manager, kind, n) => {
    const b = byManager.get(manager) || byManager.set(manager, { campaign: 0, account: 0 }).get(manager);
    b[kind] += n;
    total += n;
  };
  for (const r of results) {
    const alias = String(r.alias).toLowerCase();
    const adset = String(r.adset).toLowerCase();
    const n = Number(r.ftds) || 0;
    const pair = attr.pairs.get(`${alias}\n${adset}`);
    if (pair) add(pair.manager, "campaign", n);
    else if (adset === "unknown" && attr.accounts.has(alias)) add(attr.accounts.get(alias).manager, "account", n);
  }
  return { byManager, total };
}
