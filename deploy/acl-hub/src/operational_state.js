// ACL-3372: named, binding-scoped worker event journal and deterministic current state.
import { json } from "./respond.js";
import { conditionalJson } from "./conditional.js";
import { sha256hex } from "./auth.js";
import { userFromRequest } from "./users.js";
import { operationalScope, canonicalId, profileId } from "./operational_scope.js";

const reply = (body, status = 200) => json(body, status, { "cache-control": "no-store" });
const DAY = 86400000;
const FRESH_MS = 60 * 60 * 1000;
const JOB_FRESH_MS = 30 * 60 * 1000;
const RETENTION_DAYS = 30;
const MAX_CAMPAIGNS = 500;
const JOB_PHASES = new Set(["pending", "queued", "running", "verifying", "done", "failed", "cancelled"]);
const TERMINAL = new Set(["done", "failed", "cancelled"]);
// Same confirmed account-status codes as the existing Graph account-status mapping.
const ACCOUNT_STATES = new Set([1, 2, 3, 7, 8, 9, 100, 101, 202]);
const CAMPAIGN_STATES = new Set(["ACTIVE", "PAUSED", "DELETED", "ARCHIVED", "IN_PROCESS",
  "DISAPPROVED", "PREAPPROVED", "PENDING_REVIEW", "PENDING_BILLING_INFO", "WITH_ISSUES",
  "CAMPAIGN_PAUSED", "ADSET_PAUSED", "UNKNOWN"]);
const OBJECT = (value) => value && typeof value === "object" && !Array.isArray(value);
const keysAre = (value, allowed) => OBJECT(value) && Object.keys(value).every((key) => allowed.includes(key));

export async function bindingOf(row, { preparing = false } = {}) {
  const known = row.ready === true && canonicalId(row.canonical_id);
  if (!(known || (preparing && row.preparable === true)) || !profileId(row.profile_id)
      || typeof row.assigned_at !== "string" || !row.assigned_at
      || typeof row.folder_id !== "string" || !row.folder_id.trim()
      || typeof row.user_email !== "string" || !row.user_email.trim()) return null;
  const value = { canonical_id: canonicalId(row.canonical_id), profile_id: profileId(row.profile_id),
    folder_id: row.folder_id.trim(), multilogin_instance: String(row.multilogin_instance || "A").trim().toUpperCase(),
    user_email: row.user_email.trim().toLowerCase(), assigned_at: row.assigned_at };
  if (!["A", "B"].includes(value.multilogin_instance)) return null;
  value.binding_ref = await sha256hex(JSON.stringify([value.canonical_id, value.profile_id, value.folder_id,
    value.multilogin_instance, value.user_email, value.assigned_at]));
  // Who holds the browser profile does not depend on the person: a shared account has one profile and one holder.
  value.lease_ref = await sha256hex(JSON.stringify(["profile", value.profile_id, value.folder_id, value.multilogin_instance]));
  return value;
}
// Records written before ACL-3498 carry the person's own binding_ref; they stay valid for that person.
export const holds = (ref, binding) => Boolean(ref) && (ref === binding.lease_ref || ref === binding.binding_ref);

function canonicalTime(value) {
  if (typeof value !== "string") return null;
  const match = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})\.(\d{3}|\d{6})Z$/.exec(value);
  if (!match) return null;
  const millisecond = match[1] + "." + match[2].slice(0, 3) + "Z";
  const ms = Date.parse(millisecond);
  if (!Number.isFinite(ms) || new Date(ms).toISOString() !== millisecond) return null;
  // Date only has millisecond precision; keep all six digits in stored
  // source order and digest, while using milliseconds for age validation.
  return match[1] + "." + match[2].padEnd(6, "0") + "Z";
}

function exactTime(value) {
  const canonical = canonicalTime(value);
  return canonical === null ? null : Date.parse(canonical);
}

function campaign(raw, planned = false) {
  const fields = planned ? ["id", "status", "effective_status", "desired_status"] : ["id", "status", "effective_status"];
  if (!keysAre(raw, fields) || typeof raw.id !== "string"
      || !/^[1-9][0-9]{0,29}$/.test(raw.id) || !CAMPAIGN_STATES.has(raw.status)
      || !CAMPAIGN_STATES.has(raw.effective_status) || (planned && raw.desired_status !== "PAUSED")) return null;
  return { id: raw.id, status: raw.status, effective_status: raw.effective_status,
    desired_status: planned ? "PAUSED" : null };
}

function payloadFor(kind, raw) {
  if (kind === "job" && keysAre(raw, ["phase"]) && JOB_PHASES.has(raw.phase)) return { phase: raw.phase };
  if (kind === "hold" && keysAre(raw, ["held_until"])
      && (raw.held_until === null || exactTime(raw.held_until) !== null)) return { held_until: raw.held_until === null ? null : canonicalTime(raw.held_until) };
  if (kind === "campaign") {
    const value = campaign(raw, true);
    return value?.status === "PAUSED" ? value : null;
  }
  if (kind !== "observation" || !keysAre(raw, ["outcome", "account_status", "campaigns"])
      || !["complete", "partial", "failed"].includes(raw.outcome)
      || !(raw.account_status === null || ACCOUNT_STATES.has(raw.account_status))) return null;
  const value = { outcome: raw.outcome, account_status: raw.account_status };
  if (raw.outcome === "complete") {
    if (!Array.isArray(raw.campaigns) || raw.campaigns.length > MAX_CAMPAIGNS) return null;
    const rows = raw.campaigns.map((row) => campaign(row));
    if (rows.some((row) => row === null) || new Set(rows.map((row) => row.id)).size !== rows.length) return null;
    value.campaigns = rows.sort((a, b) => a.id.localeCompare(b.id));
  } else if ("campaigns" in raw) return null;
  return value;
}

function eventFrom(body, now) {
  if (!keysAre(body, ["assignment_ref", "kind", "correlation_id", "revision", "source_at", "payload"])
      || typeof body.assignment_ref !== "string" || !/^[0-9a-f]{64}$/.test(body.assignment_ref)
      || typeof body.correlation_id !== "string" || !/^[a-zA-Z0-9:_-]{1,128}$/.test(body.correlation_id)
      || !Number.isSafeInteger(body.revision) || body.revision < 1) return null;
  const ms = exactTime(body.source_at);
  if (ms === null || ms > now + 5 * 60000 || ms < now - 7 * DAY) return null;
  const payload = payloadFor(body.kind, body.payload);
  if (!payload) return null;
  if (body.kind === "hold" && payload.held_until && Date.parse(payload.held_until) > ms + 72 * 3600000) return null;
  // Correlations are opaque generated IDs, not arbitrary user text in the audit.
  const jobId = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
  const correlated = body.kind === "job" ? jobId.test(body.correlation_id)
    : body.kind === "campaign" ? body.correlation_id.endsWith(":" + payload.id)
      && jobId.test(body.correlation_id.slice(0, -payload.id.length - 1))
      : /^[0-9a-f]{32}$/.test(body.correlation_id);
  return correlated ? { ...body, source_at: canonicalTime(body.source_at), payload } : null;
}

export async function handleOperationalEvent(request, env) {
  const actor = await userFromRequest(request, env);
  if (!actor) return reply({ error: "unauthorized" }, 401);
  let raw;
  try { raw = await request.json(); } catch (_) { return reply({ error: "bad json" }, 400); }
  const now = Date.now(), event = eventFrom(raw, now);
  if (!event) return reply({ error: "invalid operational event" }, 400);
  const scope = await operationalScope(env, actor.email);
  if (!scope) return reply({ error: "forbidden" }, 403);
  const row = scope.accounts.find((entry) => entry.assignment_ref === event.assignment_ref);
  const binding = row && await bindingOf(row);
  if (!binding) return reply({ error: "assignment changed or outside current scope" }, 403);

  const id = await sha256hex(JSON.stringify([event.kind, event.correlation_id, event.revision]));
  const digest = await sha256hex(JSON.stringify([actor.email, event.source_at, event.payload]));
  const guard = env.DB.prepare("SELECT CASE WHEN version = ? THEN 1 ELSE json('stale') END FROM inventory_revision WHERE id = 1")
    .bind(scope.version);
  const duplicateGuard = env.DB.prepare(`SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM operational_state_events
    WHERE binding_ref = ? AND event_id = ? AND body_digest <> ?) THEN 1 ELSE json('conflict') END`)
    .bind(binding.binding_ref, id, digest);
  const insert = env.DB.prepare(`INSERT INTO operational_state_events
    (binding_ref,event_id,body_digest,actor_email,kind,correlation_id,revision,source_at,accepted_at,payload)
    VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(binding_ref,event_id) DO NOTHING`)
    .bind(binding.binding_ref, id, digest, actor.email, event.kind, event.correlation_id, event.revision,
      event.source_at, new Date(now).toISOString(), JSON.stringify(event.payload));
  try {
    const [, , written] = await env.DB.batch([guard, duplicateGuard, insert]);
    return reply({ ok: true, duplicate: written.meta.changes === 0 });
  } catch (_) { return reply({ error: "inventory changed or event conflicts with its receipt" }, 409); }
}

function newer(a, b) {
  return !b || a.source_at > b.source_at || (a.source_at === b.source_at && a.event_id > b.event_id);
}

function latestBy(rows, predicate) {
  let latest = null;
  for (const row of rows) if (predicate(row) && newer(row, latest)) latest = row;
  return latest;
}

export function projectState(binding, rows, now = Date.now()) {
  // Inputs are only validated, server-authorized canonical events.
  const parsed = rows.map((row) => ({ ...row, data: JSON.parse(row.payload) }));
  const attempt = latestBy(parsed, (r) => r.kind === "observation");
  const confirmed = latestBy(parsed, (r) => r.kind === "observation" && r.data.outcome === "complete");
  const jobs = new Map(), campaignEvents = new Map();
  for (const row of parsed) {
    if (row.kind === "job") {
      const current = jobs.get(row.correlation_id);
      const terminal = TERMINAL.has(row.data.phase);
      const previousTerminal = current && TERMINAL.has(current.data.phase);
      if (!current || (terminal && !previousTerminal)
          || terminal === previousTerminal && row.revision > current.revision) jobs.set(row.correlation_id, row);
    } else if (row.kind === "campaign") {
      const current = campaignEvents.get(row.data.id);
      if (newer(row, current)) campaignEvents.set(row.data.id, row);
    }
  }
  const campaigns = new Map((confirmed?.data.campaigns || []).map((row) => [
    row.id, { ...row, observed_at: confirmed.source_at },
  ]));
  for (const row of campaignEvents.values()) {
    if (!confirmed || newer(row, confirmed)) {
      campaigns.set(row.data.id, { ...row.data, observed_at: row.source_at });
    } else if (campaigns.has(row.data.id)) {
      // The latest external status is observed, not overwritten by an earlier plan.
      const current = campaigns.get(row.data.id);
      campaigns.set(row.data.id, { ...current, desired_status: row.data.desired_status });
    }
  }
  const latestJob = latestBy([...jobs.values()], () => true);
  const activeJob = latestBy([...jobs.values()], (row) => !TERMINAL.has(row.data.phase)
    && now - Date.parse(row.source_at) <= JOB_FRESH_MS);
  const hold = latestBy(parsed, (row) => row.kind === "hold");
  const held = hold?.data.held_until && Date.parse(hold.data.held_until) > now;
  const stale = !confirmed || now - Date.parse(confirmed.source_at) > FRESH_MS
    || attempt && attempt.data.outcome !== "complete";
  let status = "unknown";
  if (held) status = "held_locally";
  else if (activeJob) status = activeJob.data.phase === "verifying" ? "verifying" : "running";
  else if (latestJob && !TERMINAL.has(latestJob.data.phase)) status = "unknown";
  else if (attempt?.data.outcome === "failed"
      || (attempt?.data.account_status !== null && attempt?.data.account_status !== undefined && attempt.data.account_status !== 1)
      || latestJob && ["failed", "cancelled"].includes(latestJob.data.phase) && newer(latestJob, attempt)) status = "needs_attention";
  else if (confirmed && !stale && confirmed.data.account_status === 1) status = "ready";
  const latest = latestBy(parsed, () => true);
  return { ...binding, status, stale: Boolean(stale), observed_at: confirmed?.source_at || null,
    accepted_at: latest?.accepted_at || null, version: rows.reduce((max, row) => Math.max(max, Number(row.binding_version || row.seq)), 0),
    latest_attempt_at: attempt?.source_at || null, latest_attempt: attempt?.data.outcome || "unknown",
    account_status: confirmed?.data.account_status ?? null,
    campaigns: [...campaigns.values()].sort((a, b) => a.id.localeCompare(b.id)) };
}

async function currentBindings(request, env) {
  const actor = await userFromRequest(request, env);
  if (!actor) return { error: reply({ error: "unauthorized" }, 401) };
  const scope = await operationalScope(env, actor.email);
  if (!scope) return { error: reply({ error: "forbidden" }, 403) };
  const bindings = (await Promise.all(scope.accounts.map(bindingOf))).filter(Boolean);
  return { scope, bindings };
}

async function stateRows(env, context) {
  const refs = JSON.stringify(context.bindings.map((binding) => binding.binding_ref));
  const [events, revision] = await env.DB.batch([
    env.DB.prepare(`SELECT * FROM (WITH relevant AS (
      SELECT *, MAX(seq) OVER (PARTITION BY binding_ref) AS binding_version,
        ROW_NUMBER() OVER (PARTITION BY binding_ref, kind,
          CASE WHEN kind='job' THEN correlation_id
               WHEN kind='campaign' THEN json_extract(payload,'$.id')
               WHEN kind='observation' AND json_extract(payload,'$.outcome')='complete' THEN 'complete'
               ELSE '' END
          ORDER BY CASE WHEN kind='job' AND json_extract(payload,'$.phase') IN ('done','failed','cancelled')
                        THEN 1 ELSE 0 END DESC,
                   CASE WHEN kind='job' THEN revision ELSE 0 END DESC, source_at DESC,event_id DESC) AS rank
      FROM operational_state_events WHERE binding_ref IN (SELECT value FROM json_each(?))
    ) SELECT * FROM relevant WHERE rank=1)`).bind(refs),
    env.DB.prepare("SELECT version FROM inventory_revision WHERE id = 1"),
  ]);
  if (revision.results[0].version !== context.scope.version) return null;
  return events.results;
}

export async function handleOperationalState(request, env) {
  const ctx = await currentBindings(request, env);
  if (ctx.error) return ctx.error;
  const rows = await stateRows(env, ctx);
  if (!rows) return reply({ error: "inventory changed; retry" }, 409);
  const grouped = new Map();
  for (const row of rows) {
    if (!grouped.has(row.binding_ref)) grouped.set(row.binding_ref, []);
    grouped.get(row.binding_ref).push(row);
  }
  const now = Date.now();
  return conditionalJson(request, { observations: ctx.bindings.map((binding) => projectState(binding, grouped.get(binding.binding_ref) || [], now)) });
}

export async function handleOperationalAudit(request, env) {
  const ctx = await currentBindings(request, env);
  if (ctx.error) return ctx.error;
  const ref = new URL(request.url).searchParams.get("binding_ref");
  if (!ctx.bindings.some((binding) => binding.binding_ref === ref)) return reply({ error: "forbidden" }, 403);
  const [audit, revision] = await env.DB.batch([
    env.DB.prepare(`SELECT event_id,actor_email,kind,correlation_id,revision,source_at,accepted_at
      FROM operational_state_events WHERE binding_ref = ? AND accepted_at >= ? ORDER BY seq DESC LIMIT 100`)
      .bind(ref, new Date(Date.now() - RETENTION_DAYS * DAY).toISOString()),
    env.DB.prepare("SELECT version FROM inventory_revision WHERE id = 1"),
  ]);
  if (revision.results[0].version !== ctx.scope.version) return reply({ error: "inventory changed; retry" }, 409);
  return reply({ events: audit.results });
}

export async function pruneOperationalState(env, now = Date.now()) {
  // Retain confirmed observations, campaign outcomes and the latest attempt per binding even
  // after the bounded audit history expires, so incomplete reads never erase it.
  const cutoff = new Date(now - RETENTION_DAYS * DAY).toISOString();
  return env.DB.prepare(`DELETE FROM operational_state_events WHERE accepted_at < ?
    AND seq NOT IN (SELECT MAX(seq) FROM operational_state_events GROUP BY binding_ref)
    AND seq NOT IN (SELECT seq FROM (
      SELECT seq, ROW_NUMBER() OVER (PARTITION BY binding_ref, kind,
        CASE WHEN kind='campaign' THEN json_extract(payload,'$.id')
             WHEN json_extract(payload,'$.outcome')='complete' THEN 'complete' ELSE 'attempt' END
        ORDER BY source_at DESC,event_id DESC) AS rank
      FROM operational_state_events WHERE kind IN ('observation','campaign')) WHERE rank=1)`).bind(cutoff).run();
}
