// ACL-3367: explicit team membership is separate from legacy lead_watch.
// Existing account-management endpoints retain their watch-list contract.
import { json } from "./respond.js";
import { userFromRequest } from "./users.js";

const PRIVATE = { "cache-control": "no-store" };
const reply = (body, status = 200) => json(body, status, PRIVATE);
const ROLE = ["admin", "team_lead", "buyer"];
const TEAM_ROLES = ["lead", "member", "responsible_admin"];
const TEAM_ID = /^[A-Za-z0-9_-]{1,64}$/;
const ADMIN = "EXISTS (SELECT 1 FROM users WHERE email = ? AND role = 'admin' AND disabled = 0)";
const ACTIVE = "m.removed_at IS NULL AND t.archived_at IS NULL AND u.disabled = 0 AND "
  + "((m.team_role = 'lead' AND u.role = 'team_lead') OR (m.team_role = 'member' AND u.role IN ('buyer', 'team_lead')) "
  + "OR (m.team_role = 'responsible_admin' AND u.role = 'admin'))";
const ACTIVE_SELF = ACTIVE.replaceAll("m.", "self.").replaceAll("u.", "me.").replaceAll("t.", "st.");
const owns = (lead = false) => "EXISTS (SELECT 1 FROM team_memberships self JOIN users me ON me.email = self.user_email "
  + "JOIN teams st ON st.id = self.team_id WHERE self.user_email = ? AND self.team_id = t.id AND "
  + ACTIVE_SELF + (lead ? " AND self.team_role = 'lead'" : "") + ")";
const ordered = " ORDER BY t.name COLLATE NOCASE, t.id, m.team_role, u.email";
const teamQuery = "SELECT t.id, t.name, t.archived_at, m.user_email AS email, m.team_role AS team_role, "
  + "m.removed_at, u.role AS role, u.name AS user_name, CASE WHEN " + ACTIVE + " THEN 1 ELSE 0 END AS active "
  + "FROM teams t LEFT JOIN team_memberships m ON m.team_id = t.id LEFT JOIN users u ON u.email = m.user_email";

async function currentUser(request, env) {
  const user = await userFromRequest(request, env);
  return user && ROLE.includes(user.role) ? user : null;
}

function shapeTeams(rows) {
  const teams = new Map();
  for (const row of rows) {
    if (!teams.has(row.id)) teams.set(row.id, {
      id: row.id, name: row.name, archived_at: row.archived_at, members: [], responsible_admins: [],
    });
    if (!row.email) continue;
    const group = row.team_role === "responsible_admin" ? "responsible_admins" : "members";
    teams.get(row.id)[group].push({
      email: row.email, name: row.user_name, role: row.role, team_role: row.team_role,
      removed_at: row.removed_at, active: Boolean(row.active),
    });
  }
  return [...teams.values()];
}

async function hierarchy(env, actor) {
  const admin = actor.role === "admin";
  const lead = actor.role === "team_lead";
  const where = admin ? "" : " WHERE " + ACTIVE + " AND m.team_role <> 'responsible_admin' AND " + owns()
    + " AND (m.user_email = ?" + (lead ? " OR " + owns(true) : "") + ")";
  const args = admin ? [] : lead ? [actor.email, actor.email, actor.email] : [actor.email, actor.email];
  const rosterSql = "SELECT email, name, role, disabled FROM users"
    + (admin ? "" : " WHERE email = ?") + " ORDER BY email";
  const [current, rows, roster] = await env.DB.batch([
    env.DB.prepare("SELECT role, disabled FROM users WHERE email = ?").bind(actor.email),
    env.DB.prepare(teamQuery + where + ordered).bind(...args),
    env.DB.prepare(rosterSql).bind(...(admin ? [] : [actor.email])),
  ]);
  const fresh = current.results[0];
  if (!fresh || fresh.disabled || fresh.role !== actor.role) return reply({ error: "unauthorized" }, 401);
  const teams = shapeTeams(rows.results);
  const memberships = new Map();
  for (const team of teams) {
    for (const member of [...team.members, ...team.responsible_admins]) {
      if (member.active) memberships.set(member.email, true);
    }
  }
  return reply({ teams, users: roster.results.map((user) => ({
    email: user.email, name: user.name, role: user.role, active: !user.disabled && ROLE.includes(user.role),
    assigned: memberships.has(user.email),
  })) });
}

function validatePlan(value) {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  if (Object.keys(value).some((key) => !["id", "name", "dry_run", "assign", "remove"].includes(key))) return null;
  const { id, name, dry_run: dryRun, assign = [], remove = [] } = value;
  if (typeof id !== "string" || !TEAM_ID.test(id) || typeof name !== "string"
      || !name.trim() || name.trim().length > 120 || typeof dryRun !== "boolean"
      || !Array.isArray(assign) || !Array.isArray(remove) || assign.length + remove.length > 40) return null;
  const assignments = [];
  const removals = [];
  const seen = new Set();
  const emailOf = (email) => typeof email === "string" ? email.trim().toLowerCase() : "";
  for (const row of assign) {
    if (!row || Object.keys(row).length !== 2 || !TEAM_ROLES.includes(row.team_role)) return null;
    const email = emailOf(row.email);
    if (!email.includes("@") || seen.has(email)) return null;
    seen.add(email);
    assignments.push({ email, team_role: row.team_role });
  }
  for (const row of remove) {
    const email = emailOf(row);
    if (!email.includes("@") || seen.has(email)) return null;
    seen.add(email);
    removals.push(email);
  }
  return { id, name: name.trim(), dryRun, assignments, removals };
}

function memberRoleAllowed(user, teamRole) {
  if (!user || user.disabled) return false;
  if (teamRole === "lead") return user.role === "team_lead";
  if (teamRole === "responsible_admin") return user.role === "admin";
  return ["buyer", "team_lead"].includes(user.role);
}

async function preview(env, actor, plan) {
  const queries = [
    env.DB.prepare("SELECT role, disabled FROM users WHERE email = ?").bind(actor.email),
    env.DB.prepare("SELECT name, archived_at FROM teams WHERE id = ?").bind(plan.id),
    env.DB.prepare("SELECT user_email, team_role, removed_at FROM team_memberships WHERE team_id = ?").bind(plan.id),
    env.DB.prepare("SELECT email, role, disabled FROM users WHERE email IN (SELECT value FROM json_each(?))")
      .bind(JSON.stringify(plan.assignments.map((row) => row.email))),
  ];
  const [current, team, members, userRows] = await env.DB.batch(queries);
  if (current.results[0]?.disabled || current.results[0]?.role !== "admin") return { error: "forbidden", status: 403 };
  if (team.results[0]?.archived_at) return { error: "team archived", status: 409 };
  const users = new Map(userRows.results.map((user) => [user.email, user]));
  const existing = new Map(members.results.map((member) => [member.user_email, member]));
  for (const row of plan.assignments) {
    if (!memberRoleAllowed(users.get(row.email), row.team_role)) return { error: "invalid active membership", status: 400 };
  }
  const actions = [];
  if (!team.results.length) actions.push({ action: "team_create", name: plan.name });
  else if (team.results[0].name !== plan.name) actions.push({ action: "team_rename", name: plan.name });
  for (const row of plan.assignments) {
    const old = existing.get(row.email);
    if (!old || old.removed_at || old.team_role !== row.team_role) actions.push({ action: "member_set", ...row });
  }
  for (const email of plan.removals) {
    const old = existing.get(email);
    if (old && !old.removed_at) actions.push({ action: "member_remove", email });
  }
  return { actions };
}

const AUDIT = "INSERT INTO team_audit (at, actor_email, action, team_id, user_email, old_value, new_value) ";

function teamStatements(env, actor, plan, at) {
  const changed = "NOT EXISTS (SELECT 1 FROM teams WHERE id = ? AND (name = ? OR archived_at IS NOT NULL))";
  return [
    env.DB.prepare(AUDIT + "SELECT ?, ?, CASE WHEN EXISTS (SELECT 1 FROM teams WHERE id = ?) "
      + "THEN 'team_rename' ELSE 'team_create' END, ?, NULL, (SELECT name FROM teams WHERE id = ?), ? "
      + "WHERE " + ADMIN + " AND " + changed)
      .bind(at, actor.email, plan.id, plan.id, plan.id, plan.name, actor.email, plan.id, plan.name),
    env.DB.prepare("INSERT INTO teams (id, name, created_at) SELECT ?, ?, ? WHERE " + ADMIN
      + " ON CONFLICT(id) DO UPDATE SET name = excluded.name WHERE teams.archived_at IS NULL AND teams.name <> excluded.name")
      .bind(plan.id, plan.name, at, actor.email),
  ];
}

function membershipStatements(env, actor, id, row, at) {
  const active = "SELECT team_role FROM team_memberships WHERE team_id = ? AND user_email = ? AND removed_at IS NULL";
  return [
    env.DB.prepare(AUDIT + "SELECT ?, ?, 'member_set', ?, ?, (" + active + "), ? WHERE " + ADMIN
      + " AND NOT EXISTS (" + active + " AND team_role = ?)")
      .bind(at, actor.email, id, row.email, id, row.email, row.team_role, actor.email, id, row.email, row.team_role),
    env.DB.prepare("INSERT INTO team_memberships (team_id, user_email, team_role, added_at) SELECT ?, ?, ?, ? WHERE " + ADMIN
      + " ON CONFLICT(team_id, user_email) DO UPDATE SET team_role = excluded.team_role, "
      + "added_at = excluded.added_at, removed_at = NULL WHERE team_memberships.removed_at IS NOT NULL "
      + "OR team_memberships.team_role <> excluded.team_role")
      .bind(id, row.email, row.team_role, at, actor.email),
  ];
}

function removalStatements(env, actor, id, email, at) {
  const active = "team_id = ? AND user_email = ? AND removed_at IS NULL"
    + " AND EXISTS (SELECT 1 FROM teams WHERE id = team_memberships.team_id AND archived_at IS NULL)";
  return [
    env.DB.prepare(AUDIT + "SELECT ?, ?, 'member_remove', team_id, user_email, team_role, NULL "
      + "FROM team_memberships WHERE " + active + " AND " + ADMIN).bind(at, actor.email, id, email, actor.email),
    env.DB.prepare("UPDATE team_memberships SET removed_at = ? WHERE " + active + " AND " + ADMIN)
      .bind(at, id, email, actor.email),
  ];
}

async function applyPlan(env, actor, plan) {
  const at = new Date().toISOString();
  const results = await env.DB.batch([
    env.DB.prepare("SELECT role, disabled FROM users WHERE email = ?").bind(actor.email),
    ...teamStatements(env, actor, plan, at),
    ...plan.assignments.flatMap((row) => membershipStatements(env, actor, plan.id, row, at)),
    ...plan.removals.flatMap((email) => removalStatements(env, actor, plan.id, email, at)),
    env.DB.prepare("SELECT archived_at FROM teams WHERE id = ?").bind(plan.id),
  ]);
  const fresh = results[0].results[0];
  if (fresh?.disabled || fresh?.role !== "admin") return reply({ error: "forbidden" }, 403);
  if (results.at(-1).results[0]?.archived_at) return reply({ error: "team archived" }, 409);
  const auditWrites = results.slice(1, -1).filter((_, index) => index % 2 === 0);
  return reply({ ok: true, changed: auditWrites.reduce((count, row) => count + row.meta.changes, 0) });
}

async function legacyPreview(env, actor) {
  const results = await env.DB.batch([
    env.DB.prepare("SELECT role, disabled FROM users WHERE email = ?").bind(actor.email),
    env.DB.prepare("SELECT w.lead_email, w.buyer_email, w.removed_at, CASE WHEN w.removed_at IS NOT NULL THEN 'removed' "
      + "WHEN l.disabled IS NOT 0 OR l.role IS NOT 'team_lead' OR b.disabled IS NOT 0 "
      + "OR b.role NOT IN ('buyer','team_lead') OR b.role IS NULL THEN 'inactive' WHEN EXISTS ("
      + "SELECT 1 FROM team_memberships lm JOIN team_memberships bm ON lm.team_id = bm.team_id "
      + "JOIN teams t ON t.id = lm.team_id WHERE lm.user_email = w.lead_email AND lm.team_role = 'lead' "
      + "AND bm.user_email = w.buyer_email AND (bm.team_role = 'member' OR (bm.team_role = 'lead' AND b.role = 'team_lead')) "
      + "AND lm.removed_at IS NULL AND bm.removed_at IS NULL "
      + "AND t.archived_at IS NULL) THEN 'represented' ELSE 'unmapped' END AS status "
      + "FROM lead_watch w LEFT JOIN users l ON l.email = w.lead_email LEFT JOIN users b ON b.email = w.buyer_email "
      + "ORDER BY w.lead_email, w.buyer_email"),
  ]);
  if (results[0].results[0]?.disabled || results[0].results[0]?.role !== "admin") return reply({ error: "forbidden" }, 403);
  return reply({ relationships: results[1].results });
}

export async function handleExplicitTeams(request, env, url) {
  try {
    const actor = await currentUser(request, env);
    if (!actor) return reply({ error: "unauthorized" }, 401);
    if (request.method === "GET" && url.pathname === "/v1/teams") return await hierarchy(env, actor);
    if (actor.role !== "admin") return reply({ error: "forbidden" }, 403);
    if (request.method === "GET") return await legacyPreview(env, actor);
    let body;
    try { body = await request.json(); } catch (_) { return reply({ error: "bad json" }, 400); }
    const plan = validatePlan(body);
    if (!plan) return reply({ error: "invalid team plan" }, 400);
    const result = await preview(env, actor, plan);
    if (result.error) return reply({ error: result.error }, result.status);
    if (plan.dryRun) return reply({ ok: true, dry_run: true, ...result });
    return await applyPlan(env, actor, plan);
  } catch (_) {
    return reply({ error: "unavailable" }, 503);
  }
}
