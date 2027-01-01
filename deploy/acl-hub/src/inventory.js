// ACL-3368: additive, explicitly reviewed imports. Legacy mutation paths are unchanged.
import { json } from "./respond.js";
import { sha256hex } from "./auth.js";
import { userFromRequest, ROW_FIELDS } from "./users.js";
import { logAdd } from "./assignment_log.js";
import accountNameRules from "../../../config/account_name_rules.json" with { type: "json" };

const reply = (body, status = 200) => json(body, status, { "cache-control": "no-store" });
const SOURCE = ["desktop_map", "company_inventory", "profile_mapping"];
const MAX_SOURCE_ROWS = 2000;
const MAX_IMPORT_ROWS = 20;
const EMAIL = /^[^\s@]+@[^\s@]+$/;
const TOKEN = /^[A-Za-z0-9_-]{1,80}$/;
const norm = (value) => String(value ?? "").trim().toLowerCase();
const canonical = (value) => {
  const id = norm(value).replace(/^act_/, "");
  return /^[0-9]{1,30}$/.test(id) && /[1-9]/.test(id) ? id.replace(/^0+(?=\d)/, "") : null;
};
const profile = (row) => norm(row.profile_id);
const validProfile = (row) => !!row.profile_id && TOKEN.test(row.profile_id) && (!row.folder_id || TOKEN.test(row.folder_id));
const active = (row) => row.removed_at == null;
const sameName = (left, right) => norm(left.account_name) === norm(right.account_name);
const prefixes = accountNameRules.rules.map((rule) => rule.prefixes.map(norm).sort((a, b) => b.length - a.length));
function accountNameKey(name) {
  const word = norm(name).split(/\s+/)[0];
  for (const [index, variants] of prefixes.entries()) {
    const prefix = variants.find((value) => word.startsWith(value) && word.length > value.length);
    if (prefix) return `rule:${index}:${word.slice(prefix.length)}`;
  }
  return word;
}
const relatedName = (left, right) => accountNameKey(left.account_name) === accountNameKey(right.account_name);

function inventoryIndex(rows) {
  const lookup = new Map();
  const keys = (row) => [
    canonical(row.ad_account_id) && `id:${canonical(row.ad_account_id)}`,
    row.account_name && `name:${accountNameKey(row.account_name)}`,
    row.profile_id && `profile:${profile(row)}`,
  ].filter(Boolean);
  for (const row of rows) {
    for (const key of keys(row)) {
      if (!lookup.has(key)) lookup.set(key, []);
      lookup.get(key).push(row);
    }
  }
  return (row) => [...new Set(keys(row).flatMap((key) => lookup.get(key) ?? []))].filter((other) => other !== row);
}

export function parseInventoryPlan(body, apply) {
  if (!body || typeof body !== "object" || Array.isArray(body)) return null;
  const fields = ["plan_id", "source_at", "rows", ...(apply ? ["preview", "selected"] : [])];
  if (Object.keys(body).some((key) => !fields.includes(key))) return null;
  if (typeof body.plan_id !== "string" || !TOKEN.test(body.plan_id)
      || typeof body.source_at !== "string" || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{3})?Z$/.test(body.source_at)
      || !Number.isFinite(Date.parse(body.source_at)) || Date.parse(body.source_at) > Date.now()
      || !Array.isArray(body.rows) || body.rows.length > MAX_SOURCE_ROWS) return null;
  const rows = [];
  for (const input of body.rows) {
    if (!input || typeof input !== "object" || Array.isArray(input)
        || Object.keys(input).some((key) => ![...ROW_FIELDS, "owner", "source", "scope", "binding_verified"].includes(key))
        || !SOURCE.includes(input.source) || !["operational", "hidden", "local_only", "unknown"].includes(input.scope ?? "unknown")
        || (input.binding_verified !== undefined && typeof input.binding_verified !== "boolean")) return null;
    const row = { source: input.source, owner: null, scope: input.scope ?? "unknown", binding_verified: input.binding_verified === true };
    if (input.owner != null && (typeof input.owner !== "string" || input.owner.length > 254
        || (input.owner.trim() && !EMAIL.test(input.owner.trim())))) return null;
    row.owner = norm(input.owner) || null;
    for (const field of ROW_FIELDS) {
      const value = input[field];
      if (value != null && (typeof value !== "string" || value.length > 200 || /[\u0000-\u001f]/.test(value))) return null;
      row[field] = value?.trim() || null;
    }
    rows.push(row);
  }
  const selected = body.selected;
  if (apply && (typeof body.preview !== "string" || !/^[0-9a-f]{64}$/.test(body.preview)
      || !Array.isArray(selected) || selected.length > MAX_IMPORT_ROWS || selected.length > rows.length
      || selected.some((index) => !Number.isInteger(index) || index < 0 || index >= rows.length)
      || new Set(selected).size !== selected.length)) return null;
  return { plan_id: body.plan_id, source_at: new Date(body.source_at).toISOString(), rows,
    ...(apply ? { preview: body.preview, selected: [...selected].sort((a, b) => a - b) } : {}) };
}

// D1 batch gives a consistent read; additive triggers invalidate previews after any relevant mutation.
async function snapshot(env) {
  const [revision, assignments, users, teams] = await env.DB.batch([
    env.DB.prepare("SELECT version FROM inventory_revision WHERE id = 1"),
    env.DB.prepare("SELECT * FROM account_assignments ORDER BY user_email, account_name COLLATE BINARY"),
    env.DB.prepare("SELECT email, role, disabled FROM users ORDER BY email"),
    env.DB.prepare(`SELECT m.team_id, m.user_email, m.team_role FROM team_memberships m JOIN teams t ON t.id = m.team_id
      JOIN users u ON u.email = m.user_email WHERE m.removed_at IS NULL AND t.archived_at IS NULL AND u.disabled = 0
      AND ((m.team_role = 'lead' AND u.role = 'team_lead') OR (m.team_role = 'member' AND u.role IN ('buyer', 'team_lead'))
      OR (m.team_role = 'responsible_admin' AND u.role = 'admin')) ORDER BY m.team_id, m.user_email`),
  ]);
  return { version: revision.results[0].version, assignments: assignments.results, users: users.results, teams: teams.results };
}

function classify(row, sourceMatches, hubMatches, users) {
  const id = canonical(row.ad_account_id);
  if (!row.account_name) return "missing_name";
  if (!id) return "missing_or_invalid_id";
  if (!validProfile(row)) return "invalid_profile_binding";
  const peers = sourceMatches(row);
  if (peers.some((other) => (canonical(other.ad_account_id) === id || relatedName(row, other)) && !sameName(row, other))) return "source_alias_requires_review";
  if (peers.length) return "duplicate_or_conflicting_source";
  const matches = hubMatches(row);
  const activeMatches = matches.filter(active);
  if (activeMatches.length > 1) return "conflicting_active_assignments";
  if (activeMatches.length === 1) {
    const current = activeMatches[0];
    if (current.user_email !== row.owner || canonical(current.ad_account_id) !== id) return "ownership_or_identity_conflict";
    if (!sameName(row, current)) return "alias_requires_review";
    if (ROW_FIELDS.slice(1).some((key) => row[key] != null && (key === "ad_account_id"
      ? canonical(row[key]) !== canonical(current[key]) : row[key] !== current[key]))) return "metadata_conflict";
    return "already_assigned";
  }
  if (matches.length) return "removed_requires_review";
  if (!row.owner) return "unassigned";
  if (row.source === "profile_mapping") return "ownership_unverified";
  if (row.scope !== "operational") return "scope_requires_review";
  if (!row.binding_verified) return "binding_unverified";
  if (!users.some((user) => user.email === row.owner && !user.disabled && ["buyer", "team_lead", "admin"].includes(user.role))) {
    return "owner_inactive_or_unknown";
  }
  return "eligible";
}

async function counts(assignments, membership, salt) {
  const owners = {};
  const teams = {};
  const ownerCounts = new Map();
  const teamCounts = new Map();
  const members = new Map();
  for (const member of membership) {
    if (member.team_role === "responsible_admin") continue;
    if (!members.has(member.user_email)) members.set(member.user_email, []);
    members.get(member.user_email).push(member.team_id);
  }
  let total = 0;
  for (const row of assignments.filter(active)) {
    total += 1;
    ownerCounts.set(row.user_email, (ownerCounts.get(row.user_email) ?? 0) + 1);
    for (const team of members.get(row.user_email) ?? [""]) {
      teamCounts.set(team, (teamCounts.get(team) ?? 0) + 1);
    }
  }
  for (const [email, count] of ownerCounts) owners[await sha256hex(`${salt}:owner:${email}`)] = count;
  for (const [team, count] of teamCounts) teams[team ? await sha256hex(`${salt}:team:${team}`) : "unassigned"] = count;
  return { total, owners, teams };
}

async function report(env, data, plan) {
  const { assignments, users, teams: membership } = data;
  const salt = await sha256hex(JSON.stringify([env.USER_KEY_SECRET, plan.plan_id]));
  const sourceMatches = inventoryIndex(plan.rows);
  const hubMatches = inventoryIndex(assignments);
  const statuses = await Promise.all(plan.rows.map(async (row, index) => ({
    index, source: row.source, status: classify(row, sourceMatches, hubMatches, users),
    account_ref: canonical(row.ad_account_id) ? await sha256hex(`${salt}:account:${canonical(row.ad_account_id)}`) : null,
    assignment_ref: row.owner && row.account_name ? await sha256hex(`${salt}:assignment:${JSON.stringify([row.owner, row.account_name])}`) : null,
  })));
  const hub = await Promise.all(assignments.map(async (row) => {
    const collisions = active(row) && hubMatches(row).some(active);
    const status = !active(row) ? "removed" : collisions ? "duplicate_active" : !canonical(row.ad_account_id) ? "missing_or_invalid_id"
      : !validProfile(row) ? "invalid_profile_binding" : !users.some((user) => user.email === row.user_email && !user.disabled) ? "owner_inactive_or_unknown"
      : sourceMatches(row).some((source) => canonical(source.ad_account_id) === canonical(row.ad_account_id)) ? "matched" : "not_in_source";
    return { assignment_ref: await sha256hex(`${salt}:assignment:${JSON.stringify([row.user_email, row.account_name])}`), status };
  }));
  const selection = plan.selected ?? statuses.filter((row) => row.status === "eligible").map((row) => row.index);
  const additions = selection.map((index) => ({ ...plan.rows[index], user_email: plan.rows[index].owner, removed_at: null }));
  return { rows: statuses, hub, source_at: plan.source_at,
    before: await counts(assignments, membership, salt), after: await counts([...assignments, ...additions], membership, salt) };
}

export async function handleInventory(request, env, apply) {
  const actor = await userFromRequest(request, env);
  if (!actor) return reply({ error: "unauthorized" }, 401);
  if (actor.role !== "admin") return reply({ error: "forbidden" }, 403);
  let body;
  try { body = await request.json(); } catch (_) { return reply({ error: "bad json" }, 400); }
  const plan = parseInventoryPlan(body, apply);
  if (!plan) return reply({ error: "invalid inventory plan" }, 400);
  const source = { plan_id: plan.plan_id, source_at: plan.source_at, rows: plan.rows };
  const digest = await sha256hex(JSON.stringify(plan));
  const existingReceipt = () => env.DB.prepare("SELECT * FROM inventory_imports WHERE plan_id = ?").bind(plan.plan_id).first();
  const data = await snapshot(env);
  if (!data.users.some((user) => user.email === actor.email && user.role === "admin" && !user.disabled)) {
    return reply({ error: "forbidden" }, 403);
  }
  if (apply) {
    const prior = await existingReceipt();
    if (prior) return prior.actor_email === actor.email && prior.input_digest === digest
      ? reply({ ...JSON.parse(prior.result), replayed: true }) : reply({ error: "plan already used" }, 409);
  }
  const preview = await sha256hex(JSON.stringify([env.USER_KEY_SECRET, actor.email, source, data.version]));
  if (apply && plan.preview !== preview) return reply({ error: "stale preview; reconcile again" }, 409);
  const result = await report(env, data, plan);
  if (!apply) return reply({ ...result, preview, projected: true });
  if (plan.selected.some((index) => result.rows[index].status !== "eligible")) return reply({ error: "unresolved selection" }, 409);
  const at = new Date().toISOString();
  const response = { ...result, applied: plan.selected.length, replayed: false };
  // The transaction must start from the exact approved snapshot. The comparison aborts the entire batch on change.
  const guard = env.DB.prepare("SELECT CASE WHEN version = ? THEN 1 ELSE json('stale') END FROM inventory_revision WHERE id = 1")
    .bind(data.version);
  const statements = [guard];
  for (const index of plan.selected) {
    const row = plan.rows[index];
    statements.push(logAdd(env, at, actor.email, row.owner, row.account_name));
    statements.push(env.DB.prepare(`INSERT INTO account_assignments (user_email, ${ROW_FIELDS.join(", ")}, assigned_by, assigned_at)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`).bind(row.owner, ...ROW_FIELDS.map((key) => key === "ad_account_id" ? canonical(row[key]) : row[key]), actor.email, at));
  }
  statements.push(env.DB.prepare("INSERT INTO inventory_imports (plan_id, actor_email, input_digest, source_at, applied_at, result) VALUES (?, ?, ?, ?, ?, ?)")
    .bind(plan.plan_id, actor.email, digest, plan.source_at, at, JSON.stringify(response)));
  try { await env.DB.batch(statements); } catch (_) {
    // A lost response or concurrent identical request can be recovered via the durable receipt.
    const prior = await existingReceipt();
    if (prior && prior.actor_email === actor.email && prior.input_digest === digest) return reply({ ...JSON.parse(prior.result), replayed: true });
    return reply({ error: "import not confirmed; reconcile or retry the identical plan" }, 409);
  }
  return reply(response);
}
