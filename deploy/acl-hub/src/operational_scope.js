// Named-user Web operational scope. Legacy Desktop watch/owner interfaces stay separate.
import { json } from "./respond.js";
import { conditionalJson } from "./conditional.js";
import { sha256hex } from "./auth.js";
import { userFromRequest, ROW_FIELDS } from "./users.js";
import { logRemove, logTransfer } from "./assignment_log.js";
import accountNameRules from "../../../config/account_name_rules.json" with { type: "json" };

const reply = (body, status = 200) => json(body, status, { "cache-control": "no-store" });
const ROLES = ["admin", "team_lead", "buyer"];
const norm = (value) => String(value ?? "").trim().toLowerCase();
const profileBindingValid = (value) => /^[A-Za-z0-9_-]{1,128}$/.test(String(value ?? "").trim());
const instanceOf = (value) => String(value ?? "").trim().toUpperCase() || "A";
export function profileId(value) {
  const raw = norm(value);
  if (!/^(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/.test(raw)) return null;
  const hex = raw.replaceAll("-", "");
  if (!/[1-9a-f]/.test(hex)) return null;
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}
const prefixes = accountNameRules.rules.map((rule) => rule.prefixes.map(norm).sort((a, b) => b.length - a.length));
export function nameKey(name) {
  const word = norm(name).split(/\s+/)[0];
  for (const [index, variants] of prefixes.entries()) {
    const prefix = variants.find((value) => word.startsWith(value) && word.length > value.length);
    if (prefix) return `rule:${index}:${word.slice(prefix.length)}`;
  }
  return word;
}
export function canonicalId(value) {
  const id = norm(value).replace(/^act_/, "");
  return /^[0-9]{1,30}$/.test(id) && /[1-9]/.test(id) ? id.replace(/^0+(?=\d)/, "") : null;
}

// ACL-3498: one account may be with several people. Which rows are that one account:
// - the same full name, or two names an explicit rule of account_name_rules.json makes equal;
// - "Elf191 SA" and "Elf191 PE": the same name up to the account number with another tail, only when the profile or the ad account
//   is the same as well. "KLD B90" and "KLD B93" are two accounts, "KLD Media" has no number at all.
// Bindings that contradict each other are never one account. An empty value of a colleague's row contradicts nothing;
// two rows of one person are one account only when both bindings are complete and equal.
const words = (name) => norm(name).split(/\s+/);
export function accountKey(name) {
  const key = nameKey(name);
  return key.startsWith("rule:") ? key : words(name).join(" ");
}
const numbered = (name) => words(name).slice(0, words(name).findIndex((word) => /[0-9]/.test(word)) + 1).join(" ");
const sibling = (a, b) => Boolean(numbered(a)) && numbered(a) === numbered(b);
export const relatedNames = (a, b) => accountKey(a) === accountKey(b) || sibling(a, b);
export function linked(a, b) {
  const equal = (x, y) => Boolean(x && x === y);
  return accountKey(a.account_name) === accountKey(b.account_name) || (sibling(a.account_name, b.account_name)
    && (equal(profileId(a.profile_id), profileId(b.profile_id)) || equal(canonicalId(a.ad_account_id), canonicalId(b.ad_account_id))));
}
export const bindingKeys = (row) => [row.account_name && `name:${accountKey(row.account_name)}`,
  canonicalId(row.ad_account_id) && `id:${canonicalId(row.ad_account_id)}`,
  profileId(row.profile_id) && `profile:${profileId(row.profile_id)}`].filter(Boolean);
export function sameAccount(a, b) {
  const own = a.user_email === b.user_email;
  const agree = (x, y) => (own ? Boolean(x && x === y) : !x || !y || x === y);
  return agree(profileId(a.profile_id), profileId(b.profile_id))
    && agree(canonicalId(a.ad_account_id), canonicalId(b.ad_account_id)) && linked(a, b);
}

// ACL-3498: a team lead sees the people of the "My buyers" list, exactly as the application does, and the team.
// Both the current role, target roster and assignments are read in the same D1 transaction.
const targetSql = `SELECT u.email, u.role, u.name FROM users u, users actor
  WHERE actor.email = ? AND actor.disabled = 0 AND u.disabled = 0 AND u.role IN ('admin', 'team_lead', 'buyer')
  AND (actor.role = 'admin' OR actor.email = u.email OR (actor.role = 'team_lead' AND u.role IN ('buyer', 'team_lead')
    AND (EXISTS (SELECT 1 FROM lead_watch w WHERE w.lead_email = actor.email AND w.buyer_email = u.email AND w.removed_at IS NULL)
      OR EXISTS (SELECT 1 FROM team_memberships lead JOIN team_memberships member ON member.team_id = lead.team_id
      JOIN teams t ON t.id = lead.team_id WHERE t.archived_at IS NULL AND lead.user_email = actor.email
      AND lead.team_role = 'lead' AND lead.removed_at IS NULL AND member.user_email = u.email
      AND member.team_role IN ('lead', 'member') AND member.removed_at IS NULL
      AND (member.team_role <> 'lead' OR u.role = 'team_lead'))))) ORDER BY u.email`;

export async function operationalScope(env, email, builder = false) {
  const [identity, roster, assignments, revision, access] = await env.DB.batch([
    env.DB.prepare("SELECT email, role, disabled FROM users WHERE email = ?").bind(email),
    builder ? env.DB.prepare("SELECT email FROM users WHERE disabled=0 AND role IN ('admin','buyer','team_lead')")
      : env.DB.prepare(targetSql).bind(email),
    env.DB.prepare("SELECT * FROM account_assignments WHERE removed_at IS NULL ORDER BY user_email, account_name"),
    env.DB.prepare("SELECT version FROM inventory_revision WHERE id = 1"),
    env.DB.prepare("SELECT version FROM access_revision WHERE id = 1"),
  ]);
  const actor = identity.results[0];
  if (!actor || actor.disabled || !ROLES.includes(actor.role)) return null;
  const allowed = new Set(roster.results.map((target) => target.email));
  const all = assignments.results;
  const users = new Map();
  for (const row of all) for (const key of bindingKeys(row)) {
    if (!users.has(key)) users.set(key, []);
    users.get(key).push(row);
  }
  // Another row with the same name, profile or ad account is fine only when it is the same account of another person.
  const clear = (row) => bindingKeys(row).every((key) => users.get(key).every((o) => o === row || sameAccount(row, o)));
  const accounts = [];
  for (const row of all.filter((row) => allowed.has(row.user_email))) {
    const account = Object.fromEntries(ROW_FIELDS.map((field) => [field, row[field]]));
    const canonical = canonicalId(row.ad_account_id);
    const linked = Boolean(profileId(row.profile_id) && profileBindingValid(row.folder_id)
      && ["A", "B"].includes(instanceOf(row.multilogin_instance)) && clear(row));
    const ready = Boolean(canonical && linked);
    // The profile is linked and no other account uses it, only the ad account number is missing: it may be opened to read it.
    const preparable = Boolean(linked && !String(row.ad_account_id ?? "").trim());
    // Bind the actual current assignment and its profile tuple; never use a client role or email. The access
    // revision changes with people and teams, not when somebody adds an account, so other people's work keeps running.
    const assignment_ref = await sha256hex(JSON.stringify([row.user_email, row.account_name, canonical,
      row.profile_id, row.folder_id, instanceOf(row.multilogin_instance), row.assigned_at,
      actor.email, actor.role, access.results[0].version]));
    accounts.push({ ...account, user_email: row.user_email, assigned_at: row.assigned_at, canonical_id: canonical, assignment_ref, ready,
      ...(preparable ? { preparable } : {}) });
  }
  return { actor: { email: actor.email, role: actor.role }, users: roster.results, accounts, version: revision.results[0].version };
}

export async function handleOperationalScope(request, env) {
  const user = await userFromRequest(request, env);
  if (!user) return reply({ error: "unauthorized" }, 401);
  const scope = await operationalScope(env, user.email);
  if (!scope) return reply({ error: "forbidden" }, 403);
  const { version, ...visible } = scope;
  return conditionalJson(request, visible);
}

// A receipt acknowledges only that actor's internal transaction; it exposes no account or target data.
async function assignmentReceipt(env, actor, key, digest) {
  if (!key) return null;
  const receipt = await env.DB.prepare(`SELECT r.body_digest FROM operational_assignment_receipts r JOIN users u ON u.email=r.actor_email
    WHERE r.actor_email=? AND r.idempotency_key=? AND u.disabled=0 AND u.role IN ('admin','team_lead')`)
    .bind(actor, key).first();
  if (!receipt) return null;
  return receipt.body_digest === digest ? reply({ ok: true, replayed: true }) : reply({ error: "idempotency key conflicts with an earlier change" }, 409);
}

// Named-admin/lead assignment mutations for existing reviewed inventory. The legacy
// assignment and owner handlers keep the existing Desktop contract.
export async function handleOperationalAssignment(request, env) {
  const user = await userFromRequest(request, env);
  if (!user) return reply({ error: "unauthorized" }, 401);
  let body;
  try { body = await request.json(); } catch (_) { return reply({ error: "bad json" }, 400); }
  if (!body || typeof body !== "object" || Array.isArray(body)
      || Object.keys(body).some((key) => !["action", "assignment_ref", "target", "idempotency_key"].includes(key))
      || !["remove", "transfer"].includes(body.action) || typeof body.assignment_ref !== "string"
      || !/^[0-9a-f]{64}$/.test(body.assignment_ref)
      || (body.idempotency_key !== undefined && (typeof body.idempotency_key !== "string"
        || !/^[0-9a-f]{32,64}$/.test(body.idempotency_key)))) return reply({ error: "invalid assignment operation" }, 400);
  const key = body.idempotency_key;
  const digest = key ? await sha256hex(JSON.stringify([body.action, body.assignment_ref, norm(body.target)])) : null;
  const scope = await operationalScope(env, user.email);
  if (!scope || !["admin", "team_lead"].includes(scope.actor.role)) return reply({ error: "forbidden" }, 403);
  const receipt = await assignmentReceipt(env, user.email, key, digest);
  if (receipt) return receipt;
  const row = scope.accounts.find((account) => account.assignment_ref === body.assignment_ref);
  if (!row || !row.ready) return reply({ error: "assignment not authorized or changed" }, key ? 409 : 403);
  const target = norm(body.target);
  if (body.action === "transfer") {
    if (!target || target === row.user_email || !scope.users.some((person) => person.email === target)) return reply({ error: "target not authorized" }, 403);
    if (await env.DB.prepare("SELECT 1 FROM account_assignments WHERE user_email = ? AND account_name = ?")
      .bind(target, row.account_name).first()) return reply({ error: "target assignment history requires review" }, 409);
  }
  const at = new Date().toISOString();
  const guard = env.DB.prepare("SELECT CASE WHEN version = ? THEN 1 ELSE json('stale') END FROM inventory_revision WHERE id = 1")
    .bind(scope.version);
  const statements = [guard];
  if (key) statements.push(env.DB.prepare("INSERT INTO operational_assignment_receipts (actor_email,idempotency_key,body_digest,accepted_at) VALUES (?,?,?,?)")
    .bind(user.email, key, digest, at));
  if (body.action === "transfer") {
    statements.push(logTransfer(env, at, user.email, row.user_email, target, row.account_name));
    statements.push(env.DB.prepare(`INSERT INTO account_assignments (user_email, ${ROW_FIELDS.join(", ")}, assigned_by, assigned_at)
      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`).bind(target, ...ROW_FIELDS.map((field) => row[field]), user.email, at));
  } else {
    statements.push(logRemove(env, at, user.email, row.user_email, row.account_name));
  }
  statements.push(env.DB.prepare("UPDATE account_assignments SET removed_at = ? WHERE user_email = ? AND account_name = ? AND removed_at IS NULL")
    .bind(at, row.user_email, row.account_name));
  try { await env.DB.batch(statements); } catch (_) {
    // A concurrent identical retry may have won; recheck role before returning its acknowledgement.
    const current = await operationalScope(env, user.email);
    if (!current || !["admin", "team_lead"].includes(current.actor.role)) return reply({ error: "forbidden" }, 409);
    return await assignmentReceipt(env, user.email, key, digest) || reply({ error: "assignment changed; reconcile again" }, 409);
  }
  return reply({ ok: true });
}


// ACL-3441. A named login alone cannot retrieve server-side Builder bindings.
export async function handleBuilderScope(request, env) {
  const user = await userFromRequest(request,env);
  if (!user) return reply({error:"unauthorized"},401);
  if (!await builderProof(request,env,user.email,"builder-v1")) return reply({error:"forbidden"},403);
  const scope = await operationalScope(env,user.email,true);
  if (!scope) return reply({error:"forbidden"},403);
  const fields = ["account_name","assignment_ref","assigned_at","ready","user_email","canonical_id",
    "ad_account_id","profile_id","folder_id","multilogin_instance"];
  return reply({actor:scope.actor,accounts:scope.accounts.filter(r => r.ready && r.assigned_at && r.account_name)
    .map(row => Object.fromEntries(fields.map(k => [k,row[k]])))});
}


export async function builderProof(request, env, email, purpose) {
  const key = env.WEB_ONBOARDING_PROOF_KEY;
  if (env.WEB_BUILDER_ALL_ACCOUNTS !== "1" || typeof key !== "string" || key.length < 32)
    return false;
  const at = request.headers.get("x-builder-time");
  const sig = request.headers.get("x-builder-proof");
  if (!/^\d{10}$/.test(at) || Math.abs(Date.now()/1000 - Number(at)) > 30 || !/^[a-f0-9]{64}$/.test(sig))
    return false;
  const bytes = new TextEncoder();
  const verifier = await crypto.subtle.importKey("raw",bytes.encode(key),
    {name:"HMAC",hash:"SHA-256"},false,["verify"]);
  const ok = await crypto.subtle.verify("HMAC",verifier,
    Uint8Array.from(sig.match(/../g), h => parseInt(h,16)),bytes.encode(purpose+":"+at+":"+email));
  return ok;
}
