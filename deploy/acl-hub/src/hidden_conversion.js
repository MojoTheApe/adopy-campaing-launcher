// ACL-3601: old "hidden" marks become removals, once. POST /api/hidden-conversion {mode} - OWNER_KEY only.
//   dry_run  - counts per person and the rows that would change; writes nothing.
//   apply    - a marked account that is still assigned is removed (soft, with the person's countries of it). The rows as
//              they were are kept in hidden_conversion_backup. Runs once; after a rollback it can run again.
//   rollback - puts back exactly what the apply removed; a row changed since then is left as it is.
// user_hidden itself is not changed: the new app does not read it, and an older app keeps what it showed.
import { json } from "./respond.js";
import { isOwner } from "./auth.js";

const BY = "hidden-conversion";
const MARKED = "EXISTS (SELECT 1 FROM user_hidden h WHERE h.user_email = t.user_email "
  + "AND h.account_name = t.account_name AND h.hidden = 1)";
// A country goes only when the assignment itself goes: a mark without an assignment changes nothing.
const ASSIGNED = "EXISTS (SELECT 1 FROM account_assignments a WHERE a.user_email = t.user_email "
  + "AND a.account_name = t.account_name AND a.removed_at IS NULL)";

async function plan(env) {
  const [assignments, links, marks] = await env.DB.batch([
    env.DB.prepare(`SELECT t.* FROM account_assignments t WHERE t.removed_at IS NULL AND ${MARKED} ORDER BY t.user_email, t.account_name`),
    env.DB.prepare(`SELECT t.* FROM user_links t WHERE t.removed_at IS NULL AND ${MARKED} AND ${ASSIGNED} `
      + "ORDER BY t.user_email, t.account_name, t.kind, t.value"),
    env.DB.prepare("SELECT user_email, count(*) AS n FROM user_hidden WHERE hidden = 1 GROUP BY user_email"),
  ]);
  const people = new Map();
  const of = (email) => {
    if (!people.has(email)) people.set(email, { user_email: email, marks: 0, accounts: 0, countries: 0 });
    return people.get(email);
  };
  for (const r of marks.results) of(r.user_email).marks = r.n;
  for (const r of assignments.results) of(r.user_email).accounts += 1;
  for (const r of links.results) of(r.user_email).countries += 1;
  return { people: [...people.values()].sort((a, b) => (a.user_email < b.user_email ? -1 : 1)),
    assignments: assignments.results, links: links.results };
}

async function state(env) {
  return env.DB.prepare("SELECT applied_at, rolled_back_at FROM hidden_conversion WHERE id = 1").first();
}

async function apply(env) {
  const before = await state(env);
  if (before && !before.rolled_back_at) return json({ error: "already applied", applied_at: before.applied_at }, 409);
  const at = new Date().toISOString();
  const keep = (source, table, alias) => env.DB.prepare(
    "INSERT INTO hidden_conversion_backup (applied_at, source, user_email, account_name, kind, value, old_row) "
    + `SELECT ?, '${source}', t.user_email, t.account_name, ${alias.kind}, ${alias.value}, ${alias.row} FROM ${table} t `
    + `WHERE t.removed_at IS NULL AND ${MARKED} AND ${ASSIGNED}`).bind(at);
  const columns = (names) => `json_object(${names.map((n) => `'${n}', t.${n}`).join(", ")})`;
  // One transaction. The plain INSERT of id 1 fails for a second run at the same moment and undoes all of it.
  await env.DB.batch([
    env.DB.prepare("DELETE FROM hidden_conversion WHERE rolled_back_at IS NOT NULL"),
    env.DB.prepare("INSERT INTO hidden_conversion (id, applied_at) VALUES (1, ?)").bind(at),
    keep("assignment", "account_assignments", { kind: "NULL", value: "NULL", row: columns(["account_name", "ad_account_id",
      "page_id", "page_name", "country", "multilogin_instance", "folder_id", "profile_id", "assigned_by", "assigned_at"]) }),
    keep("link", "user_links", { kind: "t.kind", value: "t.value", row: columns(["kind", "value", "updated_at"]) }),
    env.DB.prepare("INSERT INTO assignment_log (at, actor_email, action, user_email, account_name) "
      + "SELECT ?, ?, 'remove', user_email, account_name FROM hidden_conversion_backup "
      + "WHERE applied_at = ? AND source = 'assignment'").bind(at, BY, at),
    env.DB.prepare("UPDATE user_links SET removed_at = ?, updated_at = ? WHERE removed_at IS NULL AND EXISTS "
      + "(SELECT 1 FROM hidden_conversion_backup b WHERE b.applied_at = ? AND b.source = 'link' "
      + "AND b.user_email = user_links.user_email AND b.account_name = user_links.account_name "
      + "AND b.kind = user_links.kind AND b.value = user_links.value)").bind(at, at, at),
    env.DB.prepare("UPDATE account_assignments SET removed_at = ? WHERE removed_at IS NULL AND EXISTS "
      + "(SELECT 1 FROM hidden_conversion_backup b WHERE b.applied_at = ? AND b.source = 'assignment' "
      + "AND b.user_email = account_assignments.user_email AND b.account_name = account_assignments.account_name)")
      .bind(at, at),
  ]);
  const done = await env.DB.prepare("SELECT source, count(*) AS n FROM hidden_conversion_backup WHERE applied_at = ? "
    + "GROUP BY source").bind(at).all();
  const n = (source) => done.results.find((r) => r.source === source)?.n || 0;
  return json({ ok: true, applied_at: at, accounts: n("assignment"), countries: n("link") });
}

async function rollback(env) {
  const before = await state(env);
  if (!before || before.rolled_back_at) return json({ error: "nothing to roll back" }, 409);
  const at = before.applied_at;
  const now = new Date().toISOString();
  // Only what still carries the conversion's own time; an account somebody else got since then is left alone.
  const restorable = "removed_at = ? AND EXISTS (SELECT 1 FROM hidden_conversion_backup b WHERE b.applied_at = ? "
    + "AND b.source = 'assignment' AND b.user_email = account_assignments.user_email "
    + "AND b.account_name = account_assignments.account_name) AND NOT EXISTS (SELECT 1 FROM account_assignments o "
    + "WHERE o.account_name = account_assignments.account_name AND o.user_email <> account_assignments.user_email "
    + "AND o.removed_at IS NULL AND o.assigned_at > ?)";
  const out = await env.DB.batch([
    env.DB.prepare("INSERT INTO assignment_log (at, actor_email, action, user_email, account_name) "
      + `SELECT ?, ?, 'add', user_email, account_name FROM account_assignments WHERE ${restorable}`).bind(now, BY, at, at, at),
    env.DB.prepare("UPDATE user_links SET removed_at = NULL, updated_at = ? WHERE removed_at = ? AND EXISTS "
      + "(SELECT 1 FROM hidden_conversion_backup b WHERE b.applied_at = ? AND b.source = 'link' "
      + "AND b.user_email = user_links.user_email AND b.account_name = user_links.account_name "
      + "AND b.kind = user_links.kind AND b.value = user_links.value)").bind(now, at, at),
    env.DB.prepare(`UPDATE account_assignments SET removed_at = NULL WHERE ${restorable}`).bind(at, at, at),
    env.DB.prepare("UPDATE hidden_conversion SET rolled_back_at = ? WHERE id = 1").bind(now),
  ]);
  return json({ ok: true, rolled_back_at: now, accounts: out[2].meta.changes, countries: out[1].meta.changes });
}

export async function handleHiddenConversion(request, env) {
  if (!(await isOwner(request, env))) return json({ error: "unauthorized" }, 401);
  let body = null;
  try { body = await request.json(); } catch (_) { return json({ error: "bad json" }, 400); }
  try {
    if (body?.mode === "dry_run") return json({ ok: true, state: await state(env), ...(await plan(env)) });
    if (body?.mode === "apply") return await apply(env);
    if (body?.mode === "rollback") return await rollback(env);
    return json({ error: "mode must be dry_run, apply or rollback" }, 400);
  } catch (err) {
    console.error(`hidden conversion ${body?.mode}: ${err?.message || err}`);
    return json({ error: "unavailable" }, 503);
  }
}
