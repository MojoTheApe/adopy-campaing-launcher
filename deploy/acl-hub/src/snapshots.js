// Снимки аккаунтов по дням (ACL-3244, часть ACL-3163).
//
// POST /v1/my-snapshots {rows: [{account_name, day, state, state_reason, spend, leads, ftd, currency}]}
// Ключ юзера (не токен /v1/batch: тот означает машину, а не человека). Строка пишется, только если аккаунт
// сейчас активно назначен владельцу ключа, а строку этого дня не записал другой, всё ещё активный владелец;
// иначе она пропускается как not_yours. Роль не даёт исключений:
// админ и тимлид пишут только за свои аккаунты. Плохая строка — invalid, остальные всё равно пишутся.
// Ответ: {written, skipped: [{account_name, reason: "not_yours" | "invalid"}]}.
import { json } from "./respond.js";
import { userFromRequest } from "./users.js";

export const MAX_ROWS = 500;
export const RETENTION_DAYS = 120;
export const STATES = ["active", "issue", "dead", "new", "unknown"];
// Всё вне этого списка (в т.ч. proxy_*, tracking_link) делает строку invalid.
export const SNAPSHOT_FIELDS = ["account_name", "day", "state", "state_reason", "spend", "leads", "ftd", "currency"];
const NAME_MAX = 200;
const REASON_MAX = 200;
const DAY_MS = 86400000;
// День ставит машина по своему поясу: пояса от UTC-12 до UTC+14, поэтому окно дней считаем с запасом.
const AHEAD_MS = 14 * 3600000;
const BEHIND_MS = 7 * DAY_MS + 12 * 3600000;

const isoDay = (ms) => new Date(ms).toISOString().slice(0, 10);

function realDay(v) {
  if (typeof v !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(v)) return false;
  const ms = Date.parse(`${v}T00:00:00Z`);
  return Number.isFinite(ms) && isoDay(ms) === v;
}

// Число >= 0 или пусто (null/нет поля). undefined — значение плохое.
function count(v, integer) {
  if (v === null || v === undefined) return null;
  if (typeof v !== "number" || !Number.isFinite(v) || v < 0) return undefined;
  if (integer && !Number.isInteger(v)) return undefined;
  return v;
}

// Строка снимка: нормализованная строка или null, если она invalid.
function validRow(r, now) {
  if (!r || typeof r !== "object" || Array.isArray(r)) return null;
  for (const k of Object.keys(r)) if (!SNAPSHOT_FIELDS.includes(k)) return null;
  const name = typeof r.account_name === "string" ? r.account_name.trim() : "";
  if (!name || name.length > NAME_MAX) return null;
  if (!realDay(r.day) || r.day > isoDay(now + AHEAD_MS) || r.day < isoDay(now - BEHIND_MS)) return null;
  if (!STATES.includes(r.state)) return null;
  const reason = r.state_reason === undefined ? null : r.state_reason;
  if (reason !== null && (typeof reason !== "string" || reason.length > REASON_MAX)) return null;
  const currency = r.currency === undefined ? null : r.currency;
  if (currency !== null && (typeof currency !== "string" || !/^[A-Z]{3}$/.test(currency))) return null;
  const spend = count(r.spend, false);
  const leads = count(r.leads, true);
  const ftd = count(r.ftd, true);
  if (spend === undefined || leads === undefined || ftd === undefined) return null;
  return { name, day: r.day, state: r.state, reason: reason || null, spend, leads, ftd, currency };
}

const skippedName = (r) => (r && typeof r === "object" && typeof r.account_name === "string"
  ? r.account_name.slice(0, NAME_MAX) : null);

export async function handleMySnapshots(request, env) {
  const user = await userFromRequest(request, env);
  if (!user) return json({ error: "unauthorized" }, 401);
  let body = null;
  try { body = await request.json(); } catch (_) { return json({ error: "bad json" }, 400); }
  if (!body || typeof body !== "object" || Array.isArray(body)) return json({ error: "bad body" }, 400);
  for (const k of Object.keys(body)) if (k !== "rows") return json({ error: `unknown field: ${k}` }, 400);
  if (!Array.isArray(body.rows) || !body.rows.length) return json({ error: "rows required" }, 400);
  if (body.rows.length > MAX_ROWS) return json({ error: "too many rows" }, 400);

  const now = Date.now();
  const skipped = [];
  // Каждая строка считается: written + skipped = числу присланных. Повтор аккаунта и дня в той же пачке
  // пишется по порядку, последний выигрывает.
  const rows = [];
  for (const r of body.rows) {
    const v = validRow(r, now);
    if (v) rows.push(v);
    else skipped.push({ account_name: skippedName(r), reason: "invalid" });
  }
  let written = 0;
  if (rows.length) {
    const nowIso = new Date(now).toISOString();
    // Проверка владельца внутри самой вставки: снятие или передача аккаунта между проверкой и записью
    // не дают записать чужой аккаунт. Имя берётся из назначения, чтобы регистр был один.
    // Хаб пока допускает активное назначение одного аккаунта двоим (сид ACL-2901, назначение без снятия),
    // поэтому строку дня заменяет только тот, кто её записал, или новый владелец, когда прежний уже снят.
    const res = await env.DB.batch(rows.map((v) => env.DB.prepare(
      "INSERT INTO account_snapshots (account_name, day, state, state_reason, spend, leads, ftd, currency, user_email, at) "
      + "SELECT a.account_name, ?, ?, ?, ?, ?, ?, ?, a.user_email, ? FROM account_assignments a "
      + "WHERE a.user_email = ? AND a.account_name = ? AND a.removed_at IS NULL "
      + "ON CONFLICT (account_name, day) DO UPDATE SET account_name = excluded.account_name, state = excluded.state, "
      + "state_reason = excluded.state_reason, spend = excluded.spend, leads = excluded.leads, ftd = excluded.ftd, "
      + "currency = excluded.currency, user_email = excluded.user_email, at = excluded.at "
      + "WHERE account_snapshots.user_email = excluded.user_email OR NOT EXISTS (SELECT 1 FROM account_assignments p "
      + "WHERE p.user_email = account_snapshots.user_email AND p.account_name = account_snapshots.account_name "
      + "AND p.removed_at IS NULL)",
    ).bind(v.day, v.state, v.reason, v.spend, v.leads, v.ftd, v.currency, nowIso, user.email, v.name)));
    res.forEach((r, i) => {
      if (r.meta.changes > 0) written += 1;
      else skipped.push({ account_name: rows[i].name, reason: "not_yours" });
    });
  }
  return json({ written, skipped });
}

// Чистка: строки старше RETENTION_DAYS дней. Возвращает число удалённых.
export async function pruneSnapshots(env, now = Date.now()) {
  const res = await env.DB.prepare("DELETE FROM account_snapshots WHERE day < ?")
    .bind(isoDay(now - RETENTION_DAYS * DAY_MS)).run();
  return res.meta.changes;
}
