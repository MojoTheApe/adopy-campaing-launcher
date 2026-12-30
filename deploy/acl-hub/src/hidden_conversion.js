// ACL-3601: old "hidden" marks become removals, once. POST /api/hidden-conversion {mode} - OWNER_KEY only.
//   dry_run  - counts per person, the rows that would change and the marked accounts kept; writes nothing.
//   apply    - a marked account that is still assigned and was not taken into use again is removed (soft, with the
//              person's countries of it). A kept account loses its mark. The rows and marks as they were are kept
//              in hidden_conversion_backup. Runs once; after a rollback it can run again.
//   rollback - puts back exactly what the apply removed and the marks it cleared; a row changed since then is left
//              as it is.
// "Taken into use again": assigned or added again, or put into a country, not before the mark. Dates that cannot be
// compared keep the account. The other user_hidden rows are not changed: an older app keeps what it showed.
import { json } from "./respond.js";
import { isOwner } from "./auth.js";

const BY = "hidden-conversion";
const MARKED = "EXISTS (SELECT 1 FROM user_hidden h WHERE h.user_email = t.user_email "
  + "AND h.account_name = t.account_name AND h.hidden = 1)";
// A country goes only when the assignment itself goes: a mark without an assignment changes nothing.
const ASSIGNED = "EXISTS (SELECT 1 FROM account_assignments a WHERE a.user_email = t.user_email "
  + "AND a.account_name = t.account_name AND a.removed_at IS NULL)";
// The mark is newer than the assignment and than every country of the account. julianday() of an unreadable date is
// NULL, and every comparison with NULL keeps the account.
const UNUSED = "EXISTS (SELECT 1 FROM account_assignments a JOIN user_hidden h ON h.user_email = a.user_email "
  + "AND h.account_name = a.account_name AND h.hidden = 1 WHERE a.user_email = t.user_email "
  + "AND a.account_name = t.account_name AND a.removed_at IS NULL "
  + "AND julianday(h.updated_at) > julianday(a.assigned_at) AND NOT EXISTS (SELECT 1 FROM user_links l "
  + "WHERE l.user_email = a.user_email AND l.account_name = a.account_name AND l.kind = 'country' "
  + "AND l.removed_at IS NULL AND COALESCE(julianday(l.updated_at) >= julianday(h.updated_at), 1)))";
// Marked and assigned, but taken into use again: (user_hidden h) rows.
const KEPT_MARK = "h.hidden = 1 AND EXISTS (SELECT 1 FROM account_assignments t WHERE t.user_email = h.user_email "
  + `AND t.account_name = h.account_name AND t.removed_at IS NULL AND NOT ${UNUSED})`;

// Why each marked account is kept: the latest use after the mark; without one, a use at the very time of the mark or a
// date nobody can read leaves it undecided, and the account stays.
function explain(rows, countries) {
  const id = (r) => JSON.stringify([r.user_email, r.account_name.toLowerCase()]);
  return rows.map((r) => {
    const added = String(r.assigned_by).toLowerCase() === String(r.user_email).toLowerCase();
    const uses = [{ at: r.assigned_at, day: r.day, use: added ? "added" : "assigned" },
      ...countries.filter((c) => id(c) === id(r)).map((c) => ({ at: c.updated_at, day: c.day, use: "put into a country" }))];
    const latest = (list) => list.sort((a, b) => (b.day ?? 0) - (a.day ?? 0))[0];
    const readable = r.mark_day !== null;
    const after = latest(uses.filter((u) => readable && u.day !== null && u.day > r.mark_day));
    const same = uses.find((u) => readable && u.day === r.mark_day);
    const found = after || same || (readable ? uses.find((u) => u.day === null) : latest([...uses]));
    const reason = after ? `${after.use} after the mark`
      : same ? "same time, cannot decide" : "unreadable date, cannot decide";
    return { user_email: r.user_email, account_name: r.account_name, marked_at: r.marked_at,
      used_at: found.at, use: found.use, reason };
  });
}

async function plan(env) {
  const [assignments, links, marks, keptRows, keptCountries] = await env.DB.batch([
    env.DB.prepare(`SELECT t.* FROM account_assignments t WHERE t.removed_at IS NULL AND ${UNUSED} ORDER BY t.user_email, t.account_name`),
    env.DB.prepare(`SELECT t.* FROM user_links t WHERE t.removed_at IS NULL AND ${UNUSED} `
      + "ORDER BY t.user_email, t.account_name, t.kind, t.value"),
    env.DB.prepare("SELECT user_email, count(*) AS n FROM user_hidden WHERE hidden = 1 GROUP BY user_email"),
    env.DB.prepare("SELECT h.user_email, h.account_name, h.updated_at AS marked_at, julianday(h.updated_at) AS mark_day, "
      + "a.assigned_at, a.assigned_by, julianday(a.assigned_at) AS day FROM user_hidden h JOIN account_assignments a "
      + "ON a.user_email = h.user_email AND a.account_name = h.account_name AND a.removed_at IS NULL "
      + `WHERE ${KEPT_MARK} ORDER BY h.user_email, h.account_name`),
    env.DB.prepare("SELECT l.user_email, l.account_name, l.updated_at, julianday(l.updated_at) AS day FROM user_links l "
      + "JOIN user_hidden h ON h.user_email = l.user_email AND h.account_name = l.account_name "
      + `WHERE l.kind = 'country' AND l.removed_at IS NULL AND ${KEPT_MARK}`),
  ]);
  const kept = explain(keptRows.results, keptCountries.results);
  const people = new Map();
  const of = (email) => {
    if (!people.has(email)) people.set(email, { user_email: email, marks: 0, accounts: 0, countries: 0, kept: 0 });
    return people.get(email);
  };
  for (const r of marks.results) of(r.user_email).marks = r.n;
  for (const r of assignments.results) of(r.user_email).accounts += 1;
  for (const r of links.results) of(r.user_email).countries += 1;
  for (const r of kept) of(r.user_email).kept += 1;
  return { people: [...people.values()].sort((a, b) => (a.user_email < b.user_email ? -1 : 1)),
    assignments: assignments.results, links: links.results, kept };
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
    + `WHERE t.removed_at IS NULL AND ${UNUSED}`).bind(at);
  const columns = (names) => `json_object(${names.map((n) => `'${n}', t.${n}`).join(", ")})`;
  // One transaction. The plain INSERT of id 1 fails for a second run at the same moment and undoes all of it.
  await env.DB.batch([
    env.DB.prepare("DELETE FROM hidden_conversion WHERE rolled_back_at IS NOT NULL"),
    env.DB.prepare("INSERT INTO hidden_conversion (id, applied_at) VALUES (1, ?)").bind(at),
    keep("assignment", "account_assignments", { kind: "NULL", value: "NULL", row: columns(["account_name", "ad_account_id",
      "page_id", "page_name", "country", "multilogin_instance", "folder_id", "profile_id", "assigned_by", "assigned_at"]) }),
    keep("link", "user_links", { kind: "t.kind", value: "t.value", row: columns(["kind", "value", "updated_at"]) }),
    // Before anything is removed: the marks of the kept accounts, so no later run takes them.
    env.DB.prepare("INSERT INTO hidden_conversion_backup (applied_at, source, user_email, account_name, old_row) "
      + "SELECT ?, 'mark', h.user_email, h.account_name, json_object('updated_at', h.updated_at) "
      + `FROM user_hidden h WHERE ${KEPT_MARK}`).bind(at),
    env.DB.prepare(`UPDATE user_hidden AS h SET hidden = 0, updated_at = ? WHERE ${KEPT_MARK}`).bind(at),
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
    // Before the assignments: a country comes back only together with its assignment, with the date it had.
    env.DB.prepare("UPDATE user_links SET removed_at = NULL, updated_at = (SELECT json_extract(b.old_row, '$.updated_at') "
      + "FROM hidden_conversion_backup b WHERE b.applied_at = ? AND b.source = 'link' "
      + "AND b.user_email = user_links.user_email AND b.account_name = user_links.account_name "
      + "AND b.kind = user_links.kind AND b.value = user_links.value) WHERE removed_at = ? AND EXISTS "
      + "(SELECT 1 FROM hidden_conversion_backup b WHERE b.applied_at = ? AND b.source = 'link' "
      + "AND b.user_email = user_links.user_email AND b.account_name = user_links.account_name "
      + "AND b.kind = user_links.kind AND b.value = user_links.value) AND EXISTS (SELECT 1 FROM account_assignments "
      + "WHERE account_assignments.user_email = user_links.user_email "
      + `AND account_assignments.account_name = user_links.account_name AND ${restorable})`).bind(at, at, at, at, at, at),
    env.DB.prepare(`UPDATE account_assignments SET removed_at = NULL WHERE ${restorable}`).bind(at, at, at),
    // A mark written since the apply has another time and stays as it is now.
    env.DB.prepare("UPDATE user_hidden SET hidden = 1, updated_at = (SELECT json_extract(b.old_row, '$.updated_at') "
      + "FROM hidden_conversion_backup b WHERE b.applied_at = ? AND b.source = 'mark' "
      + "AND b.user_email = user_hidden.user_email AND b.account_name = user_hidden.account_name) "
      + "WHERE hidden = 0 AND updated_at = ? AND EXISTS (SELECT 1 FROM hidden_conversion_backup b "
      + "WHERE b.applied_at = ? AND b.source = 'mark' AND b.user_email = user_hidden.user_email "
      + "AND b.account_name = user_hidden.account_name)").bind(at, at, at),
    env.DB.prepare("UPDATE hidden_conversion SET rolled_back_at = ? WHERE id = 1").bind(now),
  ]);
  return json({ ok: true, rolled_back_at: now, accounts: out[2].meta.changes, countries: out[1].meta.changes,
    marks: out[3].meta.changes });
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
