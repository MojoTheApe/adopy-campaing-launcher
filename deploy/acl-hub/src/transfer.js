// ACL-3247: POST /api/assignments/transfer {account_name, from_email, to_email} — передача аккаунта от байера к байеру
// одним batch D1 (это одна транзакция). Обе записи условны «аккаунт ещё активен у from»: если параллельная передача
// успела раньше, не пишется ничего и ответ 409 {error: "moved", now_at}. Права: админ/владелец любых, тимлид —
// только если canManage(from) и canManage(to); байер — 403.
import { actorFrom, canManage } from "./users.js";
import { json } from "./respond.js";
import { logTransfer } from "./assignment_log.js";

const email = (v) => (typeof v === "string" ? v.trim().toLowerCase() : "");

// now_at — имя (или почта) того, у кого аккаунт сейчас, только если actor может им управлять. Иначе null —
// и когда аккаунт ни у кого, и когда он у чужого байера: тимлид не узнаёт даже, занят ли он.
async function movedReply(env, actor, name) {
  const { results } = await env.DB.prepare(
    "SELECT a.account_name, a.user_email, u.name FROM account_assignments a LEFT JOIN users u ON u.email = a.user_email "
    + "WHERE a.removed_at IS NULL ORDER BY a.assigned_at DESC").all();
  const holder = results.find(r => r.account_name.toLowerCase() === name.toLowerCase());
  const shown = holder && (await canManage(env, actor, holder.user_email));
  return json({ error: "moved", now_at: shown ? holder.name || holder.user_email : null }, 409);
}

export async function handleTransfer(request, env) {
  const actor = await actorFrom(request, env);
  if (!actor) return json({ error: "unauthorized" }, 401);
  if (actor.role !== "admin" && actor.role !== "team_lead") return json({ error: "forbidden" }, 403);
  let body;
  try { body = await request.json(); } catch (_) { return json({ error: "bad json" }, 400); }
  let name = typeof body?.account_name === "string" ? body.account_name.trim() : "";
  const from = email(body?.from_email);
  const to = email(body?.to_email);
  if (!name || !from.includes("@") || !to.includes("@") || from === to) {
    return json({ error: "account_name, from_email and to_email (different) required" }, 400);
  }
  // Сбой D1 — не «плохой запрос»: 503 и строка в лог, чтобы отличать от 400 (как у маршрутов тимлида, ACL-3242).
  try {
    for (const target of [from, to]) {
      if (!(await canManage(env, actor, target))) return json({ error: "not_on_your_list" }, 403);
    }
    const user = await env.DB.prepare("SELECT disabled FROM users WHERE email = ?").bind(to).first();
    if (!user) return json({ error: "unknown user" }, 404);
    if (user.disabled) return json({ error: "user disabled" }, 400);
    // Resolve the stored Unicode spelling before the conditional transaction; keep all batch race checks.
    const { results } = await env.DB.prepare(
      "SELECT account_name FROM account_assignments WHERE user_email = ? AND removed_at IS NULL").bind(from).all();
    const source = results.find(r => r.account_name.toLowerCase() === name.toLowerCase());
    if (!source) return await movedReply(env, actor, name);
    name = source.account_name;
    const nowIso = new Date().toISOString();
    const res = await env.DB.batch([
      // 0) ACL-3249: строка журнала transfer — только пока аккаунт активен у from (откат batch убирает и её);
      logTransfer(env, nowIso, actor.by, from, to, name),
      // 1) копия строки from у to (поля профиля, act_, страны), только пока у from она активна;
      env.DB.prepare(
        "INSERT INTO account_assignments (user_email, account_name, ad_account_id, page_id, page_name, country, "
        + "multilogin_instance, folder_id, profile_id, assigned_by, assigned_at, removed_at) "
        + "SELECT ?, account_name, ad_account_id, page_id, page_name, country, multilogin_instance, folder_id, "
        + "profile_id, ?, ?, NULL FROM account_assignments "
        + "WHERE user_email = ? AND account_name = ? AND removed_at IS NULL "
        + "ON CONFLICT (user_email, account_name) DO UPDATE SET ad_account_id = excluded.ad_account_id, "
        + "page_id = excluded.page_id, page_name = excluded.page_name, country = excluded.country, "
        + "multilogin_instance = excluded.multilogin_instance, folder_id = excluded.folder_id, "
        + "profile_id = excluded.profile_id, assigned_by = excluded.assigned_by, "
        + "assigned_at = excluded.assigned_at, removed_at = NULL").bind(to, actor.by, nowIso, from, name),
      // 2) мягкое снятие у from с тем же условием.
      env.DB.prepare(
        "UPDATE account_assignments SET removed_at = ? WHERE user_email = ? AND account_name = ? AND removed_at IS NULL")
        .bind(nowIso, from, name),
    ]);
    if (!res[2].meta.changes) return await movedReply(env, actor, name);
    const row = await env.DB.prepare(
      "SELECT account_name FROM account_assignments WHERE user_email = ? AND account_name = ?").bind(to, name).first();
    return json({ ok: true, account_name: row?.account_name ?? name, from_email: from, to_email: to });
  } catch (err) {
    console.error(`transfer ${name} ${from} -> ${to}: ${err?.message || err}`);
    return json({ error: "unavailable" }, 503);
  }
}
