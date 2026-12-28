import { deviceState, enqueue } from "./profile_devices.js";
import { json } from "./respond.js";
import { sameSecret } from "./auth.js";
import { userFromRequest } from "./users.js";
import { operationalScope, builderProof } from "./operational_scope.js";
import { bindingOf, holds } from "./operational_state.js";

const reply = (body, status = 200) => json(body, status, { "cache-control": "no-store" });
const MAX_LEASE_MS = 8 * 60 * 60 * 1000;
const OWNER = /^(?:server|device):[a-z0-9_-]{1,80}$/;
const OPERATIONS = new Set(["device", "inspect", "bootstrap", "check", "renew", "begin", "finish", "recover"]);

function active(record, now) {
  return record?.phase === "owned" && record.expires_at > now;
}

function publicRecord(record, binding, now) {
  if (!record) return { phase: "uninitialized" };
  if (!holds(record.binding_ref, binding)) return { phase: "binding_changed", epoch: record.epoch };
  return { phase: record.phase === "owned" && !active(record, now) ? "expired" : record.phase,
    epoch: record.epoch, owner: record.owner, target: record.target, expires_at: record.expires_at };
}

function validBody(value) {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const keys = ["assignment_ref", "operation", "owner", "target", "epoch", "confirmed_closed", "managed"];
  if (Object.keys(value).some((key) => !keys.includes(key))) return false;
  if (typeof value.assignment_ref !== "string" || !OPERATIONS.has(value.operation)) return false;
  if ("managed" in value && (value.operation !== "finish" || value.managed !== true)) return false;
  if (value.operation === "inspect") return true;
  if (typeof value.owner !== "string" || !OWNER.test(value.owner)) return false;
  if (!Number.isSafeInteger(value.epoch) || value.epoch < 0) return false;
  if (value.operation === "begin" && (typeof value.target !== "string" ||
      !OWNER.test(value.target) || value.target === value.owner ||
      value.target.split(":")[0] === value.owner.split(":")[0])) return false;
  return true;
}

// Closure is an attestation by the trusted coordinator, after the old owner has
// fenced its local entry points and confirmed provider stop. Never accept it
// directly from browser or an ordinary named user credential.
function transition(record, input, binding, now) {
  const { operation, owner, epoch } = input;
  const expires = now + MAX_LEASE_MS;
  if (operation === "bootstrap") {
    if (record || epoch !== 0 || input.confirmed_closed !== true || !owner.startsWith("server:")) return null;
    return { binding_ref: binding.lease_ref, epoch: 1, revision: 1, phase: "owned", owner,
      target: null, expires_at: expires, updated_at: now };
  }
  if (!record || record.epoch !== epoch) return null;
  const sameBinding = holds(record.binding_ref, binding);
  const next = { ...record, revision: record.revision + 1, updated_at: now };
  switch (operation) {
    case "renew":
      if (!sameBinding || !active(record, now) || record.owner !== owner) return null;
      return { ...next, expires_at: expires, binding_ref: owner.startsWith("server:") ? binding.lease_ref : record.binding_ref };
    case "begin":
      if (!sameBinding || !active(record, now) || record.owner !== owner) return null;
      return { ...next, phase: "closing", epoch: epoch + 1, target: input.target };
    case "finish":
      if (!sameBinding || record.phase !== "closing" || record.owner !== owner ||
          input.confirmed_closed !== true) return null;
      return { ...next, phase: "owned", epoch: epoch + 1, owner: record.target, target: null, expires_at: expires };
    case "recover":
      // This is deliberately not a lease expiry shortcut. The trusted
      // coordinator must independently confirm the previous owner cannot
      // dispatch and the physical profile is closed.
      if ((sameBinding && active(record, now)) || input.confirmed_closed !== true ||
          !owner.startsWith("server:")) return null;
      return { ...next, binding_ref: binding.lease_ref, phase: "owned", epoch: epoch + 1,
        owner, target: null, expires_at: expires };
    default: return null;
  }
}

export async function handleProfileOwnership(request, env, now = Date.now()) {
  const actor = await userFromRequest(request, env);
  if (!actor) return reply({ error: "unauthorized" }, 401);
  // Kept in the execution coordinator, never in dashboard JavaScript. Until it
  // is provisioned, no request can issue a central ownership grant.
  if (!(await sameSecret(request.headers.get("X-ACL-Profile-Coordinator"), env.PROFILE_COORDINATOR_KEY))) {
    return reply({ error: "coordinator authorization required" }, 403);
  }
  let input;
  try { input = await request.json(); } catch (_) { return reply({ error: "invalid json" }, 400); }
  if (!validBody(input)) return reply({ error: "invalid ownership request" }, 400);
  const builder = request.headers.has("X-Builder-Proof");
  if (builder) {
    const purpose = "builder-lease:" + input.operation + ":" + input.assignment_ref;
    if (!["inspect","bootstrap","check","renew"].includes(input.operation) ||
        (input.operation !== "inspect" && !input.owner.startsWith("server:")) ||
        input.target !== undefined || !await builderProof(request, env, actor.email, purpose))
      return reply({error:"forbidden"},403);
  }
  const scope = await operationalScope(env, actor.email, builder);
  if (!scope) return reply({ error: "forbidden" }, 403);
  const row = scope.accounts.find((entry) => entry.assignment_ref === input.assignment_ref);
  // A profile without its ad account number yet may only be held by the server that opens it to read the number.
  const preparing = ["inspect", "bootstrap", "check", "renew"].includes(input.operation)
    && (input.operation === "inspect" || input.owner.startsWith("server:"));
  const binding = row && await bindingOf(row, { preparing });
  if (!binding) return reply({ error: "assignment changed or outside current scope" }, 403);
  const [rows, revision] = await env.DB.batch([
    env.DB.prepare("SELECT * FROM profile_ownership WHERE profile_id = ?").bind(binding.profile_id),
    env.DB.prepare("SELECT version FROM inventory_revision WHERE id=1"),
  ]);
  if (revision.results[0]?.version !== scope.version) return reply({ error: "inventory changed" }, 409);
  const record = rows.results[0];
  if (input.operation === "device") {
    if (row.user_email !== actor.email || !input.owner.startsWith("device:")) return reply({error:"forbidden"},403);
    return deviceState(env.DB, actor.email, binding, record, input, now);
  }
  if (input.operation === "inspect") return reply(publicRecord(record, binding, now));
  if (input.operation === "check") {
    if (!holds(record?.binding_ref, binding) || !active(record, now) ||
        record.owner !== input.owner || record.epoch !== input.epoch) {
      return reply({ error: "profile ownership is unavailable" }, 409);
    }
    return reply(publicRecord(record, binding, now));
  }
  const next = transition(record, input, binding, now);
  if (!next) return reply({ error: "ownership transition refused" }, 409);
  const current = env.DB.prepare("SELECT CASE WHEN version = ? THEN 1 ELSE json('stale') END FROM inventory_revision WHERE id = 1")
    .bind(scope.version);
  // D1 batches are transactional. Use the exact revision to reject even two
  // concurrent renewals of the same epoch, and insert audit only with the state.
  const compare = env.DB.prepare("SELECT CASE WHEN NOT EXISTS (SELECT 1 FROM profile_ownership WHERE profile_id = ?) AND ? = 0 OR EXISTS (SELECT 1 FROM profile_ownership WHERE profile_id = ? AND revision = ?) THEN 1 ELSE json('conflict') END")
    .bind(binding.profile_id, record?.revision || 0, binding.profile_id, record?.revision || 0);
  const write = env.DB.prepare(`INSERT INTO profile_ownership
      (profile_id,binding_ref,epoch,revision,phase,owner,target,expires_at,updated_at)
      VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(profile_id) DO UPDATE SET
      binding_ref=excluded.binding_ref,epoch=excluded.epoch,revision=excluded.revision,
      phase=excluded.phase,owner=excluded.owner,target=excluded.target,
      expires_at=excluded.expires_at,updated_at=excluded.updated_at`)
    .bind(binding.profile_id, next.binding_ref, next.epoch, next.revision, next.phase,
      next.owner, next.target, next.expires_at, now);
  const audit = env.DB.prepare(`INSERT INTO profile_ownership_audit
      (profile_id,binding_ref,epoch,revision,actor,operation,phase,owner,target,accepted_at)
      VALUES (?,?,?,?,?,?,?,?,?,?)`)
    .bind(binding.profile_id, next.binding_ref, next.epoch, next.revision, actor.email,
      input.operation, next.phase, next.owner, next.target, now);
  const batch=[current,compare,write,audit];
  if (input.managed) {
    if (actor.email !== row.user_email || !next.owner.startsWith("device:")) return reply({error:"forbidden"},403);
    batch.push(...enqueue(env.DB,actor.email,{...next,profile_id:binding.profile_id,binding_ref:binding.binding_ref},now));
  }
  try { await env.DB.batch(batch); }
  catch (_) { return reply({ error: "ownership update unavailable; reconcile before retry" }, 409); }
  return reply(publicRecord(next, binding, now));
}
