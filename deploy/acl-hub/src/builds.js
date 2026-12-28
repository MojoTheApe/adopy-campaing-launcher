// Записи опубликованных кампаний (ACL-3532, часть 1 «Best builds»).
//
// POST /v1/builds           — одна запись (тело = сам документ); ключ юзера. Повтор того же build_id: {stored: false}.
// GET  /v1/builds           — список: country, asset, from, to (YYYY-MM-DD, UTC, включительно), limit, cursor.
// GET  /v1/builds/<id>      — одна запись целиком.
// Человек берётся только из ключа. Читает любой активный вошедший юзер, записи всех байеров.
// Запись не меняется после вставки. Дописанная позже частичная кампания — новая запись; список показывает последнюю.
import { canonicalId } from "./operational_scope.js";
import { json } from "./respond.js";
import { userFromRequest } from "./users.js";
import { problem } from "./build_fields.js";
import { isMeta, noBetter } from "./build_rank.js";

export const SCHEMA_VERSION = 1;
export const MAX_BYTES = 1_000_000;      // UTF-8; у клиента (src/web/build_records.py) тот же предел. Строка D1 — до 2 МБ.
export const MAX_PAGE = 100;
const MAX_IDS = 200;
const DEFAULT_PAGE = 50;
const TEXT_MAX = 200;
const NAME_MAX = 500;                    // имя кампании Meta — до 400 знаков
const ID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const PERSON_KEYS = ["person", "buyer", "user", "user_email", "email"];
const NO_STORE = { "cache-control": "no-store" };
const reply = (obj, status = 200) => json(obj, status, NO_STORE);

const isObject = (v) => !!v && typeof v === "object" && !Array.isArray(v);
const text = (v, max = TEXT_MAX) => (typeof v === "string" && v.length <= max ? v.trim() : null);

function realDay(v) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(v)) return null;
  const ms = Date.parse(`${v}T00:00:00Z`);
  return Number.isFinite(ms) && new Date(ms).toISOString().slice(0, 10) === v ? ms : null;
}

// Колонки списка или null, если документ не тот.
function columns(r) {
  if (typeof r.build_id !== "string" || !ID_RE.test(r.build_id) || !isObject(r.campaign) || !Array.isArray(r.ad_sets)) return null;
  const at = typeof r.published_at === "string" && /^\d{4}-\d{2}-\d{2}T/.test(r.published_at) ? Date.parse(r.published_at) : NaN;
  if (!Number.isFinite(at) || typeof r.partial !== "boolean") return null;
  const out = {
    id: r.build_id, at, partial: r.partial ? 1 : 0,
    campaign_id: r.campaign.id, campaign_name: text(r.campaign.name, NAME_MAX), base_name: text(r.campaign.base_name, NAME_MAX),
    account: text(r.account_name), act: r.ad_account_id, country: text(r.country), asset: text(r.asset), app: text(r.app),
  };
  if (typeof out.campaign_id !== "string" || !/^\d{1,30}$/.test(out.campaign_id)) return null;
  if (typeof out.act !== "string" || !/^act_\d{1,30}$/.test(out.act)) return null;
  if (!out.account || !out.campaign_name || [out.base_name, out.country, out.asset, out.app].includes(null)) return null;
  return out;
}

// The buyer of the account when `email` is one of the people it is assigned to with this ad account, else "".
// An assignment without an ad account number cannot be checked, so it gives no right.
async function buyerOf(env, account, act, email) {
  const { results: rows } = await env.DB.prepare(
    "SELECT u.email, u.role, a.ad_account_id FROM account_assignments a JOIN users u ON u.email = a.user_email "
    + "WHERE a.account_name = ? COLLATE NOCASE AND a.removed_at IS NULL AND u.disabled = 0 ORDER BY a.assigned_at, u.email")
    .bind(account).all();
  const id = canonicalId(act);
  const results = rows.filter((r) => id !== null && canonicalId(r.ad_account_id) === id);
  const me = results.find((r) => r.email.toLowerCase() === email.toLowerCase());
  if (!me) return "";
  if (me.role === "buyer") return me.email;
  return (results.find((r) => r.role === "buyer") || me).email;
}

// ACL-3559: before reading Meta a client asks whether the account is the person's and which campaigns ACM already saved.
async function saved(env, url, user) {
  const account = (url.searchParams.get("account") || "").trim();
  const ids = (url.searchParams.get("ids") || "").split(",").filter((x) => /^\d{1,30}$/.test(x));
  const act = url.searchParams.get("act") || "";
  if (!account || account.length > TEXT_MAX || !ids.length || ids.length > MAX_IDS) return reply({ error: "bad query" }, 400);
  const { results } = await env.DB.prepare(
    "SELECT DISTINCT b.campaign_id FROM build_records b WHERE b.campaign_id IN (SELECT value FROM json_each(?)) "
    + `AND NOT ${isMeta("b")}`).bind(JSON.stringify(ids)).all();
  return reply({ holds: (await buyerOf(env, account, act, user.email)) !== "", saved: results.map((r) => r.campaign_id) });
}

async function write(request, env, user) {
  if (Number(request.headers.get("content-length") || 0) > MAX_BYTES) return reply({ error: "too large" }, 413);
  const raw = await request.text();
  if (raw.length > MAX_BYTES || new TextEncoder().encode(raw).length > MAX_BYTES) return reply({ error: "too large" }, 413);
  let body = null;
  try { body = JSON.parse(raw); } catch (_) { return reply({ error: "bad json" }, 400); }
  if (!isObject(body) || !Number.isInteger(body.schema_version) || body.schema_version < 1) return reply({ error: "bad body" }, 400);
  if (body.schema_version > SCHEMA_VERSION) return reply({ error: "unsupported_schema" }, 422);
  for (const k of PERSON_KEYS) delete body[k];
  const c = columns(body);
  if (!c) return reply({ error: "bad body" }, 400);
  // Поле не из списка - клиент новее хаба (422, клиент повторит); ссылка или путь файла - ошибка клиента (400).
  const bad = problem(body);
  if (bad) return reply(bad, bad.error === "unknown_field" ? 422 : 400);
  // ACL-3559: a composition read from Meta belongs to the buyer of the account and is taken only from its holder.
  let owner = user.email;
  if (body.source !== undefined && body.source !== null) {
    if (body.source !== "meta" || !Number.isFinite(Date.parse(body.read_at || ""))) return reply({ error: "bad body" }, 400);
    owner = await buyerOf(env, c.account, c.act, user.email);
    if (!owner) return reply({ error: "not_your_account" }, 409);
    // A campaign belongs to one ad account: a record of another one never replaces what is stored.
    const other = await env.DB.prepare("SELECT 1 AS x FROM build_records WHERE campaign_id = ? AND ad_account_id <> ? LIMIT 1")
      .bind(c.campaign_id, c.act).first();
    if (other) return reply({ error: "other_ad_account" }, 409);
    body.read_at = new Date(Math.min(Date.parse(body.read_at), Date.now())).toISOString();
  }
  const now = Date.now();
  const res = await env.DB.prepare(
    "INSERT INTO build_records (build_id, user_email, campaign_id, campaign_name, base_name, account_name, ad_account_id, country, "
    + "asset, app, partial, published_at, received_at, schema_version, record) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
    + "ON CONFLICT (build_id) DO NOTHING")
    .bind(c.id, owner, c.campaign_id, c.campaign_name, c.base_name, c.account, c.act, c.country, c.asset, c.app, c.partial,
      new Date(Math.min(c.at, now)).toISOString(), new Date(now).toISOString(), body.schema_version, JSON.stringify(body)).run();
  return reply({ ok: true, stored: res.meta.changes === 1 });
}

async function list(env, url) {
  const q = (k) => (url.searchParams.get(k) || "").trim();
  const where = [];
  const args = [];
  for (const k of ["country", "asset", "campaign_id"]) if (q(k)) { where.push(`b.${k} = ?`); args.push(q(k)); }
  for (const [k, op, shift] of [["from", ">=", 0], ["to", "<", 86400000]]) {
    if (!q(k)) continue;
    const day = realDay(q(k));
    if (day === null) return reply({ error: `bad ${k}` }, 400);
    where.push(`b.published_at ${op} ?`);
    args.push(new Date(day + shift).toISOString());
  }
  const limit = q("limit") ? Number(q("limit")) : DEFAULT_PAGE;
  if (!Number.isInteger(limit) || limit < 1 || limit > MAX_PAGE) return reply({ error: "bad limit" }, 400);
  if (q("cursor")) {
    const [at, id, ...rest] = q("cursor").split("|");
    if (rest.length || !/^\d{4}-\d{2}-\d{2}T[\d:.]+Z$/.test(at) || !ID_RE.test(id || "")) return reply({ error: "bad cursor" }, 400);
    where.push("(b.published_at < ? OR (b.published_at = ? AND b.build_id < ?))");
    args.push(at, at, id);
  }
  // Publish records of different people stay apart; a collected one gives way to any of them and to a newer read.
  where.push(noBetter(`(${isMeta("b")} OR n.user_email = b.user_email)`));
  const { results } = await env.DB.prepare(
    "SELECT build_id, user_email AS person, campaign_id, campaign_name, base_name, account_name, ad_account_id, country, asset, app, "
    + `partial, published_at, schema_version, json_extract(b.record, '$.source') AS source FROM build_records b WHERE ${where.join(" AND ")} `
    + "ORDER BY b.published_at DESC, b.build_id DESC LIMIT ?").bind(...args, limit + 1).all();
  const page = results.slice(0, limit);
  const last = page[page.length - 1];
  return reply({ builds: page.map(({ source, ...r }) => ({ ...r, partial: r.partial === 1, ...(source ? { source } : {}) })),
    next: results.length > limit ? `${last.published_at}|${last.build_id}` : null });
}

async function one(env, id) {
  const row = ID_RE.test(id)
    ? await env.DB.prepare("SELECT user_email, received_at, record FROM build_records WHERE build_id = ?").bind(id).first() : null;
  if (!row) return reply({ error: "not found" }, 404);
  return reply({ person: row.user_email, received_at: row.received_at, build: JSON.parse(row.record) });
}

export async function handleBuilds(request, env, url) {
  const user = await userFromRequest(request, env);
  if (!user) return reply({ error: "unauthorized" }, 401);
  if (request.method === "POST") return write(request, env, user);
  const id = url.pathname.slice("/v1/builds".length).replace(/^\//, "");
  if (id === "saved") return saved(env, url, user);
  return id ? one(env, id) : list(env, url);
}
