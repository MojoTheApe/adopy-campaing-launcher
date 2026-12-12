// ACL-3243: байер сам добавляет себе аккаунты (POST /v1/my-accounts/add {rows}, ключ юзера).
// Хаб — главный список назначений, карта машины — копия (ACL-3163, решение владельца Q3/Q4).
// По каждой строке: активна у другого юзера (имя без учёта регистра) → taken с его именем (без почты);
// активна у самого юзера → already_mine (строку не трогаем); иначе → added (assigned_by = сам юзер).
// Частичный успех разрешён; плохие строки — 400 без записи.
import { json } from "./respond.js";
import { userFromRequest, validRows } from "./users.js";

export const SELF_ADD_MAX_ROWS = 500;

// Вставка с условием в самом SQL: если между проверкой и записью аккаунт успел взять другой юзер,
// строка не пишется (changes = 0). Своя снятая строка возвращается; своя активная не перезаписывается.
export function selfAddStatements(env, email, rows, nowIso) {
  return rows.map((r) => env.DB.prepare(
    "INSERT INTO account_assignments (user_email, account_name, ad_account_id, page_id, page_name, country, "
    + "multilogin_instance, folder_id, profile_id, assigned_by, assigned_at, removed_at) "
    + "SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL "
    + "WHERE NOT EXISTS (SELECT 1 FROM account_assignments WHERE account_name = ? COLLATE NOCASE "
    + "AND user_email <> ? AND removed_at IS NULL) "
    + "ON CONFLICT (user_email, account_name) DO UPDATE SET ad_account_id = excluded.ad_account_id, "
    + "page_id = excluded.page_id, page_name = excluded.page_name, country = excluded.country, "
    + "multilogin_instance = excluded.multilogin_instance, folder_id = excluded.folder_id, "
    + "profile_id = excluded.profile_id, assigned_by = excluded.assigned_by, "
    + "assigned_at = excluded.assigned_at, removed_at = NULL "
    + "WHERE account_assignments.removed_at IS NOT NULL",
  ).bind(email, r.account_name, r.ad_account_id, r.page_id, r.page_name, r.country, r.multilogin_instance,
    r.folder_id, r.profile_id, email, nowIso, r.account_name, email));
}

// Кто держит аккаунт сейчас: { mine } или { other_name } или null. Почта другого юзера наружу не уходит.
async function holderOf(env, email, name) {
  const row = await env.DB.prepare(
    "SELECT a.user_email, u.name FROM account_assignments a LEFT JOIN users u ON u.email = a.user_email "
    + "WHERE a.account_name = ? COLLATE NOCASE AND a.removed_at IS NULL "
    + "ORDER BY (a.user_email = ?) DESC, a.assigned_at LIMIT 1").bind(name, email).first();
  if (!row) return null;
  return row.user_email === email ? { mine: true } : { other_name: row.name || null };
}

const verdict = (name, holder) => (holder.mine ? { account_name: name, status: "already_mine" }
  : { account_name: name, status: "taken", by_name: holder.other_name });

export async function handleSelfAdd(request, env) {
  const user = await userFromRequest(request, env);
  if (!user) return json({ error: "unauthorized" }, 401);
  let body = null;
  try { body = await request.json(); } catch (_) { return json({ error: "bad json" }, 400); }
  const v = validRows(body?.rows);
  if (v.error) return json({ error: v.error }, 400);
  if (v.rows.length > SELF_ADD_MAX_ROWS) return json({ error: "too many rows" }, 400);
  // Одно имя дважды (без учёта регистра) — одна строка и один ответ, по первому вхождению.
  const seen = new Set();
  const rows = v.rows.filter((r) => {
    const k = r.account_name.toLowerCase();
    if (seen.has(k)) return false;
    seen.add(k);
    return true;
  });
  const results = [];
  const toWrite = [];
  for (const r of rows) {
    const holder = await holderOf(env, user.email, r.account_name);
    if (holder) results.push(verdict(r.account_name, holder));
    else { results.push(null); toWrite.push({ row: r, at: results.length - 1 }); }
  }
  if (toWrite.length) {
    let res;
    try {
      res = await env.DB.batch(selfAddStatements(env, user.email, toWrite.map((w) => w.row), new Date().toISOString()));
    } catch (_) {
      return json({ error: "write failed" }, 500);
    }
    for (let i = 0; i < toWrite.length; i += 1) {
      const { row, at } = toWrite[i];
      if (res[i]?.meta?.changes) { results[at] = { account_name: row.account_name, status: "added" }; continue; }
      // Строка не записалась: аккаунт успели взять между проверкой и записью. Говорим, у кого он теперь.
      const holder = await holderOf(env, user.email, row.account_name);
      results[at] = holder ? verdict(row.account_name, holder) : { account_name: row.account_name, status: "retry" };
    }
  }
  const count = (s) => results.filter((r) => r.status === s).length;
  return json({ ok: true, results, added: count("added"), already_mine: count("already_mine"), taken: count("taken"),
    retry: count("retry") });
}
