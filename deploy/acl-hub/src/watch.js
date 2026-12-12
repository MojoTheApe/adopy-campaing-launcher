// ACL-3242: личные списки байеров тимлида («Мои байеры»).
// GET/POST /v1/my-watch — тимлид, свой список; GET /v1/company-buyers — тимлид и админ, источник для выбора;
// GET/POST /api/watch?lead_email= — админ (или владелец), список любого тимлида.
// Права на аккаунты байеров проверяет canManage (users.js); здесь только сами списки.
import { json } from "./respond.js";
import { sha256hex } from "./auth.js";
import { actorFrom, userFromRequest } from "./users.js";

export const WATCH_MAX_ROWS = 500;
const WATCHABLE = ["buyer", "team_lead"];
const normEmail = (v) => v.trim().toLowerCase();

// Тело {add: [email], remove: [email]}: { add, remove } или { error }. Пустые списки, чужие поля,
// не-строки, один email в обоих списках и больше WATCH_MAX_ROWS — ошибка всего запроса.
function validWatchBody(body) {
  if (!body || typeof body !== "object" || Array.isArray(body)) return { error: "bad body" };
  for (const k of Object.keys(body)) if (k !== "add" && k !== "remove") return { error: `unknown field: ${k}` };
  const add = body.add === undefined ? [] : body.add;
  const remove = body.remove === undefined ? [] : body.remove;
  if (!Array.isArray(add) || !Array.isArray(remove)) return { error: "add and remove must be lists" };
  if (!add.length && !remove.length) return { error: "nothing to write" };
  if (add.length + remove.length > WATCH_MAX_ROWS) return { error: "too many rows" };
  if ([...add, ...remove].some((e) => typeof e !== "string")) return { error: "emails must be strings" };
  const a = [...new Set(add.map(normEmail))];
  const r = [...new Set(remove.map(normEmail))];
  if (a.some((e) => r.includes(e))) return { error: "same email in add and remove" };
  return { add: a, remove: r };
}

// Активный список тимлида: [{email, name, disabled}] по email; отключённые остаются в списке с disabled: true.
async function readList(env, leadEmail) {
  const { results } = await env.DB.prepare(
    "SELECT w.buyer_email AS email, u.name AS name, COALESCE(u.disabled, 0) AS disabled FROM lead_watch w "
    + "LEFT JOIN users u ON u.email = w.buyer_email "
    + "WHERE w.lead_email = ? AND w.removed_at IS NULL ORDER BY w.buyer_email").bind(leadEmail).all();
  return results.map((r) => ({ email: r.email, name: r.name ?? null, disabled: Boolean(r.disabled) }));
}

async function listResponse(request, env, leadEmail, extra = {}) {
  const body = JSON.stringify({ ...extra, buyers: await readList(env, leadEmail) });
  const etag = `"${(await sha256hex(body)).slice(0, 32)}"`;
  if (request.headers.get("If-None-Match") === etag) return new Response(null, { status: 304, headers: { etag } });
  return new Response(body, { headers: { "content-type": "application/json", etag } });
}

// Запись списка одной пачкой D1. Ошибки по строкам не мешают остальным строкам.
async function writeList(env, leadEmail, by, v) {
  const errors = [];
  const toAdd = [];
  for (const email of v.add) {
    if (!email.includes("@")) { errors.push({ email, error: "bad_email" }); continue; }
    if (email === leadEmail) { errors.push({ email, error: "self" }); continue; }
    const u = await env.DB.prepare("SELECT role, disabled FROM users WHERE email = ?").bind(email).first();
    if (!u) errors.push({ email, error: "unknown_user" });
    else if (u.disabled) errors.push({ email, error: "disabled" });
    else if (!WATCHABLE.includes(u.role)) errors.push({ email, error: "not_a_buyer" });
    else toAdd.push(email);
  }
  const nowIso = new Date().toISOString();
  // Повторное добавление активной строки ничего не меняет (added_by/added_at первого добавления остаются).
  const stmts = [
    ...toAdd.map((email) => env.DB.prepare(
      "INSERT INTO lead_watch (lead_email, buyer_email, added_by, added_at, removed_at) VALUES (?, ?, ?, ?, NULL) "
      + "ON CONFLICT (lead_email, buyer_email) DO UPDATE SET added_by = excluded.added_by, "
      + "added_at = excluded.added_at, removed_at = NULL WHERE lead_watch.removed_at IS NOT NULL",
    ).bind(leadEmail, email, by, nowIso)),
    // Убрать можно любого из списка, в том числе отключённого или уже не существующего.
    ...v.remove.map((email) => env.DB.prepare(
      "UPDATE lead_watch SET removed_at = ? WHERE lead_email = ? AND buyer_email = ? AND removed_at IS NULL",
    ).bind(nowIso, leadEmail, email)),
  ];
  const res = stmts.length ? await env.DB.batch(stmts) : [];
  const changed = (from, to) => res.slice(from, to).reduce((s, r) => s + r.meta.changes, 0);
  return json({ ok: true, added: changed(0, toAdd.length), removed: changed(toAdd.length, res.length), errors });
}

async function readBody(request) {
  try { return { body: await request.json() }; } catch (_) { return { error: "bad json" }; }
}

// GET/POST /v1/my-watch — только тимлид и только свой список (lead_email в запросе не читается).
export async function handleMyWatch(request, env) {
  const user = await userFromRequest(request, env);
  if (!user) return json({ error: "unauthorized" }, 401);
  if (user.role !== "team_lead") return json({ error: "forbidden" }, 403);
  if (request.method === "GET") return listResponse(request, env, user.email);
  const { body, error } = await readBody(request);
  if (error) return json({ error }, 400);
  const v = validWatchBody(body);
  if (v.error) return json({ error: v.error }, 400);
  return writeList(env, user.email, user.email, v);
}

// GET /v1/company-buyers — тимлид или админ (и владелец): активные байеры и тимлиды, [{email, name}].
export async function handleCompanyBuyers(request, env) {
  const actor = await actorFrom(request, env);
  if (!actor) return json({ error: "unauthorized" }, 401);
  if (actor.role !== "admin" && actor.role !== "team_lead") return json({ error: "forbidden" }, 403);
  const { results } = await env.DB.prepare(
    "SELECT email, name FROM users WHERE disabled = 0 AND role IN ('buyer', 'team_lead') "
    + "ORDER BY COALESCE(name, email) COLLATE NOCASE, email").all();
  return json({ buyers: results.map((r) => ({ email: r.email, name: r.name ?? null })) });
}

// GET/POST /api/watch?lead_email= — админ или владелец, список любого тимлида; added_by = кто правит.
export async function handleAdminWatch(request, env, url) {
  const actor = await actorFrom(request, env);
  if (!actor) return json({ error: "unauthorized" }, 401);
  if (actor.role !== "admin") return json({ error: "forbidden" }, 403);
  const lead = normEmail(String(url.searchParams.get("lead_email") || ""));
  if (!lead.includes("@")) return json({ error: "lead_email required" }, 400);
  const u = await env.DB.prepare("SELECT role FROM users WHERE email = ?").bind(lead).first();
  if (!u) return json({ error: "unknown user" }, 404);
  if (u.role !== "team_lead") return json({ error: "not a team lead" }, 400);
  if (request.method === "GET") return listResponse(request, env, lead, { lead_email: lead });
  const { body, error } = await readBody(request);
  if (error) return json({ error }, 400);
  const v = validWatchBody(body);
  if (v.error) return json({ error: v.error }, 400);
  return writeList(env, lead, actor.by, v);
}
