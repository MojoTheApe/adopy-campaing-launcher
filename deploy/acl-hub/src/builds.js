// Записи опубликованных кампаний (ACL-3532, часть 1 «Best builds»).
//
// POST /v1/builds           — одна запись (тело = сам документ); ключ юзера. Повтор того же build_id: {stored: false}.
// GET  /v1/builds           — список: country, asset, from, to (YYYY-MM-DD, UTC, включительно), limit, cursor.
// GET  /v1/builds/<id>      — одна запись целиком.
// Человек берётся только из ключа. Читает любой активный вошедший юзер, записи всех байеров.
// Запись не меняется после вставки. Дописанная позже частичная кампания — новая запись; список показывает последнюю.
import { json } from "./respond.js";
import { userFromRequest } from "./users.js";

export const SCHEMA_VERSION = 1;
export const MAX_BYTES = 1_000_000;      // UTF-8; у клиента (src/web/build_records.py) тот же предел. Строка D1 — до 2 МБ.
export const MAX_PAGE = 100;
const DEFAULT_PAGE = 50;
const TEXT_MAX = 200;
const NAME_MAX = 500;                    // имя кампании Meta — до 400 знаков
const DEPTH_MAX = 24;
const ID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const PERSON_KEYS = ["person", "buyer", "user", "user_email", "email"];
// Клиент всё это уже вырезал; здесь второй замок, чтобы ошибка клиента не осела в базе, которую читают все.
const PRIVATE_RES = [
  /EAA[A-Za-z0-9]{20,}/,
  /access_token(?:=|%3D)[^&"'\s<]{8,}/i,
  /\bhttps?:\/\/[^\s/?#"'<>]+(?:\/[^\s"'<>]|[?#])/i,
  /(?:^|[\s"'(=])[A-Za-z]:[\\/][^\s]/,
  /(?:^|[\s"'(=])\\\\[^\s\\]+\\/,
  /(?:^|[\s"'(=])\/(?:Users|home|root|var|tmp|srv|opt|mnt)\/[^\s]/,
  /\bfile:\/\//i,
];
const NO_STORE = { "cache-control": "no-store" };
const reply = (obj, status = 200) => json(obj, status, NO_STORE);

const isObject = (v) => !!v && typeof v === "object" && !Array.isArray(v);
const text = (v, max = TEXT_MAX) => (typeof v === "string" && v.length <= max ? v.trim() : null);

function hasPrivate(value, depth = 0) {
  if (depth > DEPTH_MAX) return true;
  if (typeof value === "string") return PRIVATE_RES.some((re) => re.test(value));
  if (Array.isArray(value)) return value.some((v) => hasPrivate(v, depth + 1));
  if (isObject(value)) return Object.entries(value).some(([k, v]) => hasPrivate(k, depth + 1) || hasPrivate(v, depth + 1));
  return false;
}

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
  if (hasPrivate(body)) return reply({ error: "private data" }, 400);
  const now = Date.now();
  const res = await env.DB.prepare(
    "INSERT INTO build_records (build_id, user_email, campaign_id, campaign_name, base_name, account_name, ad_account_id, country, "
    + "asset, app, partial, published_at, received_at, schema_version, record) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
    + "ON CONFLICT (build_id) DO NOTHING")
    .bind(c.id, user.email, c.campaign_id, c.campaign_name, c.base_name, c.account, c.act, c.country, c.asset, c.app, c.partial,
      new Date(Math.min(c.at, now)).toISOString(), new Date(now).toISOString(), body.schema_version, JSON.stringify(body)).run();
  return reply({ ok: true, stored: res.meta.changes === 1 });
}

async function list(env, url) {
  const q = (k) => (url.searchParams.get(k) || "").trim();
  const where = [];
  const args = [];
  for (const k of ["country", "asset"]) if (q(k)) { where.push(`b.${k} = ?`); args.push(q(k)); }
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
  where.push("NOT EXISTS (SELECT 1 FROM build_records n WHERE n.campaign_id = b.campaign_id AND n.user_email = b.user_email "
    + "AND (n.published_at > b.published_at OR (n.published_at = b.published_at AND n.rowid > b.rowid)))");
  const { results } = await env.DB.prepare(
    "SELECT build_id, user_email AS person, campaign_id, campaign_name, base_name, account_name, ad_account_id, country, asset, app, "
    + `partial, published_at, schema_version FROM build_records b WHERE ${where.join(" AND ")} `
    + "ORDER BY b.published_at DESC, b.build_id DESC LIMIT ?").bind(...args, limit + 1).all();
  const page = results.slice(0, limit);
  const last = page[page.length - 1];
  return reply({ builds: page.map((r) => ({ ...r, partial: r.partial === 1 })),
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
  return id ? one(env, id) : list(env, url);
}
