// Current named operational hierarchy; daily snapshots are analytics only.
import { json } from "./respond.js";
import { conditionalJson } from "./conditional.js";
import { sha256hex } from "./auth.js";
import { userFromRequest } from "./users.js";
import { bindingOf, holds } from "./operational_state.js";
import { operationalScope } from "./operational_scope.js";

const DAY = 86400000;
const reply = (body, status = 200) => json(body, status, { "cache-control": "no-store" });
const text = (value) => String(value ?? "").trim();
const accountKey = (owner, name) => `${owner}\n${name.toLowerCase()}`;

function period(url, now = Date.now()) {
  const first = url.searchParams.get("from") || "", last = url.searchParams.get("to") || "";
  const iso = (ms) => new Date(ms).toISOString().slice(0, 10);
  if (!first && !last) return { from: iso(now - 6 * DAY), to: iso(now) };
  const valid = (value) => /^\d{4}-\d{2}-\d{2}$/.test(value)
    && Number.isFinite(Date.parse(value)) && iso(Date.parse(value)) === value;
  if (!valid(first) || !valid(last) || first > last || Date.parse(last) - Date.parse(first) >= 31 * DAY) return null;
  return { from: first, to: last };
}

function profileId(value) {
  const raw = text(value).toLowerCase();
  if (!/^(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/.test(raw)) return null;
  const hex = raw.replaceAll("-", "");
  if (!/[1-9a-f]/.test(hex)) return null;
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

function metrics(rows) {
  const spend = new Map();
  let leads = null, ftd = null, unknownSpend = false;
  for (const row of rows) {
    if (row.spend != null) {
      if (/^[A-Z]{3}$/.test(row.currency || "")) spend.set(row.currency, (spend.get(row.currency) || 0) + Number(row.spend));
      else unknownSpend = true;
    }
    if (row.leads != null) leads = (leads ?? 0) + Number(row.leads);
    if (row.ftd != null) ftd = (ftd ?? 0) + Number(row.ftd);
  }
  if (!spend.size && !unknownSpend && leads === null && ftd === null) return null;
  return { spend: Array.from(spend, ([currency, value]) => ({ currency, value: Math.round(value * 100) / 100 })),
    unknown_spend: unknownSpend, leads, ftd };
}

function totals(accounts) {
  const rows = [];
  let known = 0;
  let unknownSpend = false;
  for (const account of accounts) {
    if (!account.metrics) continue;
    known += 1;
    unknownSpend ||= account.metrics.unknown_spend;
    rows.push({ leads: account.metrics.leads, ftd: account.metrics.ftd });
    for (const item of account.metrics.spend) rows.push({ currency: item.currency, spend: item.value });
  }
  const result = metrics(rows) || { spend: [], unknown_spend: false, leads: null, ftd: null };
  result.unknown_spend ||= unknownSpend;
  return { accounts: accounts.length, ready: accounts.filter((row) => row.ready).length,
    review: accounts.filter((row) => !row.ready).length, known_metrics: known,
    analytics_coverage: known === 0 ? "unavailable" : known < accounts.length ? "partial" : "complete",
    metrics: result };
}

function hierarchy(scope, teamRows, accounts) {
  const byOwner = new Map(scope.users.map((user) => [user.email, []]));
  for (const row of accounts) byOwner.get(row.user_email)?.push(row);
  const teams = new Map(), memberships = new Map();
  for (const row of teamRows) {
    if (!teams.has(row.team_id)) teams.set(row.team_id, { id: row.team_id, label: row.team_name, people: [] });
    if (row.user_email && byOwner.has(row.user_email) && ["lead", "member"].includes(row.team_role)) {
      if (!memberships.has(row.user_email)) memberships.set(row.user_email, []);
      memberships.get(row.user_email).push({ id: row.team_id, name: row.team_name, role: row.team_role });
    }
  }
  const group = (id, label, kind, people = []) => ({ id, label, kind, people });
  const own = group("self", "My accounts", "self"), admins = group("admins", "Admin accounts", "admin_owned");
  const without = group("without-team", "Without a team", "unassigned_team");
  for (const user of scope.users) {
    const memberOf = (memberships.get(user.email) || []).sort((a, b) =>
      Number(b.role === "lead") - Number(a.role === "lead") || a.name.localeCompare(b.name) || a.id.localeCompare(b.id));
    const person = { id: user.email, label: user.name || user.email, role: user.role,
      memberships: memberOf, accounts: byOwner.get(user.email) || [] };
    // One account row per current owner. Secondary membership remains visible without duplicating metrics.
    if (scope.actor.role !== "admin" && user.email === scope.actor.email) own.people.push(person);
    else if (user.role === "admin") admins.people.push(person);
    else if (memberOf.length) teams.get(memberOf[0].id).people.push(person);
    else without.people.push(person);
  }
  const groups = [];
  if (scope.actor.role !== "admin") groups.push(own);
  if (scope.actor.role !== "buyer") {
    for (const team of teams.values()) {
      team.people.sort((a, b) => Number(b.memberships.some((m) => m.id === team.id && m.role === "lead"))
        - Number(a.memberships.some((m) => m.id === team.id && m.role === "lead")) || a.label.localeCompare(b.label));
      groups.push(group(`team:${team.id}`, team.label, "team", team.people));
    }
    if (scope.actor.role === "admin") { groups.push(admins); groups.push(without); }
    else if (without.people.length) groups.push({ ...without, id: "my-buyers", label: "My buyers", kind: "watched" });
  }
  return groups.map((entry) => ({ ...entry, summary: totals(entry.people.flatMap((person) => person.accounts)),
    people: entry.people.map((person) => ({ ...person, summary: totals(person.accounts) })) }));
}

export async function handleOperationalFeed(request, env, url) {
  try {
    const actor = await userFromRequest(request, env);
    if (!actor) return reply({ error: "unauthorized" }, 401);
    const range = period(url);
    if (!range) return reply({ error: "invalid_period" }, 400);
    const scope = await operationalScope(env, actor.email);
    if (!scope) return reply({ error: "forbidden" }, 403);
    const owners = JSON.stringify(scope.users.map((user) => user.email));
    const teamQuery = `SELECT t.id AS team_id, t.name AS team_name, m.user_email, m.team_role
      FROM teams t LEFT JOIN team_memberships m ON m.team_id = t.id AND m.removed_at IS NULL
      WHERE t.archived_at IS NULL AND (? = 'admin' OR (? = 'team_lead' AND EXISTS (
        SELECT 1 FROM team_memberships lead WHERE lead.team_id = t.id AND lead.user_email = ?
          AND lead.team_role = 'lead' AND lead.removed_at IS NULL))) ORDER BY t.name, t.id, m.user_email`;
    const [revision, teamRows, generations, daily, leases] = await env.DB.batch([
      env.DB.prepare("SELECT version FROM inventory_revision WHERE id = 1"),
      env.DB.prepare(teamQuery).bind(scope.actor.role, scope.actor.role, scope.actor.email),
      env.DB.prepare(`SELECT user_email, account_name, assigned_at FROM account_assignments WHERE removed_at IS NULL
        AND user_email IN (SELECT value FROM json_each(?))`).bind(owners),
      env.DB.prepare(`SELECT s.account_name, s.user_email, s.currency, SUM(s.spend) AS spend,
          SUM(s.leads) AS leads, SUM(s.ftd) AS ftd FROM account_snapshots s
        JOIN account_assignments a ON a.account_name = s.account_name AND a.user_email = s.user_email
        WHERE a.removed_at IS NULL AND a.user_email IN (SELECT value FROM json_each(?)) AND s.day BETWEEN ? AND ?
        GROUP BY s.account_name, s.user_email, s.currency`).bind(owners, range.from, range.to),
      env.DB.prepare(`SELECT profile_id, binding_ref, phase, epoch, expires_at,
        CASE WHEN owner LIKE 'device:%' THEN 'local' ELSE 'server' END AS location
        FROM profile_ownership WHERE profile_id IN (SELECT value FROM json_each(?))`)
        .bind(JSON.stringify(scope.accounts.map(a => profileId(a.profile_id)).filter(Boolean))),
    ]);
    const ownership = new Map(leases.results.map(r => [r.profile_id, r]));
    if (revision.results[0]?.version !== scope.version) return reply({ error: "scope_changed" }, 409);
    const generation = new Map(generations.results.map((row) => [accountKey(row.user_email, row.account_name), row.assigned_at]));
    const dailyByAccount = new Map();
    for (const row of daily.results) {
      const key = accountKey(row.user_email, row.account_name);
      if (!dailyByAccount.has(key)) dailyByAccount.set(key, []);
      dailyByAccount.get(key).push(row);
    }
    const accounts = await Promise.all(scope.accounts.map(async (row) => {
      const key = accountKey(row.user_email, row.account_name), assigned_at = generation.get(key);
      const physical = profileId(row.profile_id), instance = text(row.multilogin_instance).toUpperCase() || "A";
      const ready = row.ready === true && Boolean(assigned_at && physical);
      const stable = ready ? [row.canonical_id, physical, text(row.folder_id), instance, row.user_email, assigned_at]
        : [row.user_email, row.account_name, assigned_at, row.canonical_id, physical];
      const ref = await sha256hex(JSON.stringify(stable));
      const lease = ready && ownership.get(physical);
      // Only report the location, never a device identifier or the previous assignee.
      let transfer = { phase: "uninitialized", epoch: 0 };
      if (lease) {
        const phase = !holds(lease.binding_ref, await bindingOf({ ...row, assigned_at }) || {}) ? "attention"
          : lease.phase === "closing" ? (lease.location === "local" ? "returning" : "taking")
          : lease.phase === "owned" && lease.expires_at > Date.now() ? lease.location : "attention";
        transfer = { phase, epoch: lease.epoch };
      }
      return { key: ref, transfer, account_name: row.account_name, country: row.country || null,
        user_email: row.user_email, canonical_id: row.canonical_id, profile_id: physical, folder_id: text(row.folder_id),
        multilogin_instance: instance, assigned_at: assigned_at ?? null, assignment_ref: row.assignment_ref, ready,
        actions: { prepare: ready, open_profile: ready }, metrics: ready ? metrics(dailyByAccount.get(key) || []) : null };
    }));
    const groups = hierarchy(scope, teamRows.results, accounts);
    return conditionalJson(request, { actor: scope.actor, period: range, source: "daily_account_snapshots", groups,
      summary: totals(groups.flatMap((entry) => entry.people.flatMap((person) => person.accounts))) });
  } catch (_) {
    return reply({ error: "unavailable" }, 503);
  }
}
