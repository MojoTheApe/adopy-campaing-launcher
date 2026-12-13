// ACL-3249: журнал назначений, передач и списков тимлидов (таблица assignment_log, миграция 0013).
//
// Запись: каждый путь записи кладёт в свой batch D1 команду журнала ПЕРЕД самой записью. Команда журнала — это
// INSERT … SELECT с тем же условием, что у записи («строка ещё не активна», «аккаунт ещё активен у from» …),
// поэтому журнал пишет ровно то, что изменится, и откатывается вместе с batch.
//
// Чтение: GET /api/assignment-log?account_name=|user_email=|lead_email=&limit= — админ (и владелец) видит всё;
// тимлид — строки о себе и о байерах из своего текущего списка (те же условия, что в canManage); байер — 403.
import { json } from "./respond.js";
import { actorFrom } from "./users.js";

export const LOG_ACTIONS = ["add", "remove", "self_add", "transfer", "watch_add", "watch_remove"];
export const LOG_DEFAULT_LIMIT = 100;
export const LOG_MAX_LIMIT = 500;

const INSERT = "INSERT INTO assignment_log (at, actor_email, action, user_email, account_name, lead_email, extra) ";

// Строка журнала, если выполняется условие `where` (SQL без слова WHERE) с аргументами whereArgs.
// Имя аккаунта — как оно уже записано у этого юзера (upsert его не меняет), иначе как в запросе.
export function logIf(env, row, where, whereArgs = []) {
  return env.DB.prepare(`${INSERT}SELECT ?, ?, ?, ?, `
    + "COALESCE((SELECT account_name FROM account_assignments WHERE user_email = ? AND account_name = ?), ?), ?, ? "
    + `WHERE ${where}`).bind(
    row.at, row.actor, row.action, row.user, row.user, row.account ?? null, row.account ?? null, row.lead ?? null,
    row.extra === undefined || row.extra === null ? null : JSON.stringify(row.extra), ...whereArgs);
}

// add (админ или тимлид, POST /api/assignments): только если строка у юзера ещё не активна.
export const logAdd = (env, at, actor, user, account) => logIf(env, { at, actor, action: "add", user, account },
  "NOT EXISTS (SELECT 1 FROM account_assignments WHERE user_email = ? AND account_name = ? AND removed_at IS NULL)",
  [user, account]);

// remove: только если строка активна. Имя берётся из самой строки (как оно записано).
export const logRemove = (env, at, actor, user, account) => env.DB.prepare(
  `${INSERT}SELECT ?, ?, 'remove', user_email, account_name, NULL, NULL FROM account_assignments `
  + "WHERE user_email = ? AND account_name = ? AND removed_at IS NULL LIMIT 1").bind(at, actor, user, account);

// self_add: то же условие, что у вставки в selfAddStatements (ни у кого другого не активен, у себя не активен).
export const logSelfAdd = (env, at, user, account) => logIf(env,
  { at, actor: user, action: "self_add", user, account },
  "NOT EXISTS (SELECT 1 FROM account_assignments WHERE account_name = ? COLLATE NOCASE AND user_email <> ? "
  + "AND removed_at IS NULL) AND NOT EXISTS (SELECT 1 FROM account_assignments WHERE user_email = ? "
  + "AND account_name = ? AND removed_at IS NULL)", [account, user, user, account]);

// transfer: только если аккаунт ещё активен у from (то же условие, что у обеих команд передачи).
export const logTransfer = (env, at, actor, from, to, account) => env.DB.prepare(
  `${INSERT}SELECT ?, ?, 'transfer', ?, account_name, NULL, json_object('from_email', ?) FROM account_assignments `
  + "WHERE user_email = ? AND account_name = ? AND removed_at IS NULL LIMIT 1").bind(at, actor, to, from, from, account);

// watch_add: только если байер ещё не в активном списке; watch_remove: только если в нём.
const WATCH_ACTIVE = "EXISTS (SELECT 1 FROM lead_watch WHERE lead_email = ? AND buyer_email = ? AND removed_at IS NULL)";
export const logWatch = (env, at, actor, lead, buyer, added) => logIf(env,
  { at, actor, action: added ? "watch_add" : "watch_remove", user: buyer, lead },
  added ? `NOT ${WATCH_ACTIVE}` : WATCH_ACTIVE, [lead, buyer]);

// Кого тимлид может видеть: он сам и активные (не отключённые, роль buyer/team_lead) байеры его текущего списка.
async function visibleTo(env, lead) {
  const { results } = await env.DB.prepare(
    "SELECT w.buyer_email AS email FROM lead_watch w JOIN users u ON u.email = w.buyer_email "
    + "WHERE w.lead_email = ? AND w.removed_at IS NULL AND u.disabled = 0 AND u.role IN ('buyer', 'team_lead')")
    .bind(lead).all();
  return new Set([lead, ...results.map((r) => String(r.email).toLowerCase())]);
}

const norm = (v) => String(v ?? "").trim().toLowerCase();

function shape(r) {
  let extra = null;
  if (r.extra !== null && r.extra !== undefined) {
    try { extra = JSON.parse(r.extra); } catch (err) {
      console.error(`assignment-log row ${r.id}: bad extra: ${err?.message || err}`);
    }
  }
  return { id: r.id, at: r.at, actor_email: r.actor_email, action: r.action, user_email: r.user_email,
    account_name: r.account_name, lead_email: r.lead_email, extra };
}

// Тимлиду не раскрываем чужих людей (как now_at в transfer.js): почта не из его круга → null. Его круг — он сам,
// его активные байеры, админы и 'owner'. Касается другой стороны передачи, того, кто сделал (actor_email),
// и чужого тимлида в строках списков (lead_email).
function maskFor(row, seen, admins) {
  const known = (e) => seen.has(norm(e)) || admins.has(norm(e)) || e === "owner";
  if (row.action === "transfer") {
    if (!seen.has(norm(row.user_email))) row.user_email = null;
    if (row.extra && !seen.has(norm(row.extra.from_email))) row.extra = { ...row.extra, from_email: null };
  }
  if (!known(row.actor_email)) row.actor_email = null;
  if (row.lead_email !== null && !seen.has(norm(row.lead_email))) row.lead_email = null;
  return row;
}

async function adminEmails(env) {
  const { results } = await env.DB.prepare("SELECT email FROM users WHERE role = 'admin'").all();
  return new Set(results.map((r) => norm(r.email)));
}

export async function handleAssignmentLog(request, env, url) {
  const actor = await actorFrom(request, env);
  if (!actor) return json({ error: "unauthorized" }, 401);
  if (actor.role !== "admin" && actor.role !== "team_lead") return json({ error: "forbidden" }, 403);
  const p = url.searchParams;
  const account = String(p.get("account_name") ?? "").trim();
  const user = norm(p.get("user_email"));
  const leadFilter = norm(p.get("lead_email"));
  const rawLimit = p.get("limit");
  const limit = rawLimit === null || rawLimit === "" ? LOG_DEFAULT_LIMIT : Number(rawLimit);
  if (!Number.isInteger(limit) || limit < 1 || limit > LOG_MAX_LIMIT) {
    return json({ error: `limit must be 1..${LOG_MAX_LIMIT}` }, 400);
  }
  if ((p.has("user_email") && !user.includes("@")) || (p.has("lead_email") && !leadFilter.includes("@"))) {
    return json({ error: "bad email" }, 400);
  }
  try {
    const where = [];
    const args = [];
    let seen = null;
    if (actor.role === "team_lead") {
      seen = await visibleTo(env, norm(actor.email));
      // Явный фильтр на чужого — тот же ответ, что у остальных маршрутов тимлида (приложение перечитывает список).
      if (user && !seen.has(user)) return json({ error: "not_on_your_list" }, 403);
      if (leadFilter && leadFilter !== norm(actor.email)) return json({ error: "not_on_your_list" }, 403);
      const list = JSON.stringify([...seen]);
      where.push("(user_email IN (SELECT value FROM json_each(?)) OR lead_email = ? "
        + "OR json_extract(extra, '$.from_email') IN (SELECT value FROM json_each(?)))");
      args.push(list, norm(actor.email), list);
    }
    if (account) { where.push("account_name = ?"); args.push(account); }
    if (user) {
      where.push("(user_email = ? OR json_extract(extra, '$.from_email') = ?)");
      args.push(user, user);
    }
    if (leadFilter) { where.push("lead_email = ?"); args.push(leadFilter); }
    const { results } = await env.DB.prepare(
      "SELECT id, at, actor_email, action, user_email, account_name, lead_email, extra FROM assignment_log "
      + (where.length ? `WHERE ${where.join(" AND ")} ` : "") + "ORDER BY id DESC LIMIT ?").bind(...args, limit).all();
    const rows = results.map(shape);
    if (!seen) return json({ rows });
    const admins = await adminEmails(env);
    return json({ rows: rows.map((r) => maskFor(r, seen, admins)) });
  } catch (err) {
    console.error(`assignment-log read by ${actor.by}: ${err?.message || err}`);
    return json({ error: "unavailable" }, 503);
  }
}
