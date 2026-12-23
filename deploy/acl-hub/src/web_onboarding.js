// ACL-3432. Only a fresh, operator-approved inventory can supply a binding.
// Only a previously approved exact key can reach the provider metadata service.
import { resolveApproved } from "./approved_provider.js";
import { json } from "./respond.js";
import { sha256hex } from "./auth.js";
import { userFromRequest } from "./users.js";
import { logIf } from "./assignment_log.js";
import { builderProof, operationalScope, canonicalId, profileId, nameKey } from "./operational_scope.js";

const reply = (body, status = 200) => json(body, status, { "cache-control": "no-store" });
const fail = (error, status = 409) => reply({error}, status);
const missing = () => fail("No approved match. Ask your team lead or admin to authorize this account.", 404);
const exact = (a, b) => a.user_email === b.user_email && a.account_name === b.account_name
  && canonicalId(a.ad_account_id) === b.ad_account_id && profileId(a.profile_id) === b.profile_id
  && a.folder_id === b.folder_id && a.multilogin_instance === b.multilogin_instance && a.country === b.country;
const overlap = (a, b) => nameKey(a.account_name) === nameKey(b.account_name)
  || profileId(a.profile_id) === b.profile_id || canonicalId(a.ad_account_id) === b.ad_account_id;
const valid = r => typeof r.workspace === "string" && r.workspace.trim().length > 0 && typeof r.account_name === "string" && /^[a-z0-9][^\x00-\x1f\x7f]{0,139}$/i.test(r.account_name)
  && r.account_name === r.account_name.trim() && typeof r.ad_account_id === "string"
  && canonicalId(r.ad_account_id) === r.ad_account_id && typeof r.profile_id === "string"
  && profileId(r.profile_id) === r.profile_id && typeof r.folder_id === "string"
  && /^[a-zA-Z0-9_-]{1,128}$/.test(r.folder_id) && ["A","B"].includes(r.multilogin_instance)
  && typeof r.country === "string" && /^[A-Z]{2}$/.test(r.country)
  && typeof r.user_email === "string" && r.user_email.length > 0;

// The receipt and assignment must still describe the same live binding.
async function readback(env, actor, grant, ref, builder) {
  const receipt = await env.DB.prepare("SELECT accepted_at FROM operational_assignment_receipts WHERE actor_email=? AND idempotency_key=? AND body_digest=?")
    .bind(actor, "onboard:" + ref, ref).first();
  const fresh = await operationalScope(env, actor, builder);
  const row = fresh?.accounts.find(a => a.ready && exact(a, grant));
  if (!receipt || !row || row.assigned_at !== receipt.accepted_at) return fail("Assignment changed. Refresh Accounts.");
  return reply({ok:true, account_name:row.account_name, assignment_ref:row.assignment_ref});
}

export async function onboarding(request, env) {
  const user = await userFromRequest(request, env);
  if (!user) return fail("Sign in again.", 401);
  const body = await request.json().catch(() => null);
  if (!body || typeof body.query !== "string" || !/^[A-Za-z0-9_-]{2,100}$/.test(body.query)
      || (body.instance !== undefined && !["A","B"].includes(body.instance)) || typeof body.environment !== "string"
      || !["preview","check","confirm"].includes(body.action)
      || Object.keys(body).some(k => !["action","environment","query","instance","target","ref","proof","builder_country","owner_choice"].includes(k))
      || (body.action !== "preview" && (typeof body.ref !== "string" || !/^[a-f0-9]{64}$/.test(body.ref))))
    return fail("Invalid onboarding request.", 400);
  const builder = body.builder_country !== undefined;
  if (builder && (body.target !== undefined || body.instance !== undefined ||
      typeof body.builder_country !== "string" || !/^[A-Z]{2}$/.test(body.builder_country) ||
      env.WEB_BUILDER_ONBOARDING !== "1" ||
      !await builderProof(request,env,user.email,"builder-add-v1"))) return fail("Access denied.",403);
  const choosing = body.owner_choice !== undefined;
  const scope = await operationalScope(env, user.email, builder && !choosing);
  if (!scope) return fail("Access denied.", 403);
  if (choosing && (!builder || env.WEB_BUILDER_OWNER_CHOICE !== "1" ||
      env.WEB_ONBOARDING_ENV !== "acl-qa2428" || env.HUB_URL !== "https://127.0.0.1:29560" ||
      scope.actor.role !== "admin" || typeof body.owner_choice !== "string" ||
      !body.owner_choice || new URL(request.url).origin !== env.HUB_URL))
    return fail("Access denied.",403);
  let target = choosing ? body.owner_choice : body.target ?? user.email;
  if (!scope.users.some(u => u.email === target && (target === user.email || u.role === "buyer"))) return fail("Access denied.", 403);
  let inv;
  try { inv = JSON.parse(env.WEB_APPROVED_INVENTORY || "null"); } catch { return fail("Invalid inventory.", 503); }
  if (!inv) return missing();
  if (!env.WEB_ONBOARDING_ENV || body.environment !== env.WEB_ONBOARDING_ENV || inv.environment !== body.environment
      || new URL(request.url).origin !== env.HUB_URL || inv.hub !== env.HUB_URL)
    return fail("Wrong Hub environment.", 503);
  const now = Date.now();
  if (!Number.isSafeInteger(inv.verified_ms) || inv.verified_ms > now || now - inv.verified_ms >= 3600000)
    return fail("Inventory is stale. Ask an admin to refresh it.");
  const dynamic = r => r?.resolve === "multilogin";
  const allowed = r => dynamic(r)
    ? !["workspace_id","workspace","multilogin_instance","profile_id","folder_id"].some(k => k in r) && /^[A-Za-z0-9_-]{2,100}$/.test(r.account_name)
      && typeof r.ad_account_id === "string" && canonicalId(r.ad_account_id) === r.ad_account_id
      && typeof r.account_name === "string"
      && typeof r.user_email === "string" && !!r.user_email
      && typeof r.country === "string" && /^[A-Z]{2}$/.test(r.country)
    : r && valid(r);
  if (!Array.isArray(inv.rows) || !inv.rows.every(allowed)) return fail("Invalid inventory.", 503);
  const query = body.query.toLowerCase();
  const adminBuyer = scope.actor.role === "admin" && scope.users.some(u => u.email === target && u.role === "buyer");
  const matches = inv.rows.filter(r => (builder ? dynamic(r) :
    ((!dynamic(r) || adminBuyer) && r.user_email === target))
    && (body.instance === undefined || r.multilogin_instance === body.instance)
    && (nameKey(r.account_name) === nameKey(query) || (/^\d+$/.test(query)
      && r.account_name.split(/\s/)[0].endsWith(query))));
  if (!matches.length) return missing();
  if (matches.length !== 1) return fail("Ambiguous number. Enter the complete account name.");
  const selected = matches[0];
  if (builder) {
    if (!choosing) target = selected.user_email;
    if (!scope.users.some(u => u.email === target)) return missing();
    if (selected.country !== body.builder_country) return fail("Open Builder in the approved country.");
  }
  // A new assignment only. Existing identities are rejected below, never transferred.
  const candidate = choosing ? {...selected,user_email:target} : selected;
  let g = candidate;
  if (dynamic(selected)) {
    const challenge = await sha256hex(JSON.stringify([builder ? "builder-add-v1" : "mlx-v1",user.email,inv.hub,inv.environment,
      inv.verified_ms,selected,body.query,...(choosing ? [target] : [])]));
    if (!body.proof && body.action !== "confirm")
      return reply({challenge,target,key:selected.account_name});
    try { g = await resolveApproved(env,candidate,body,challenge); }
    catch { g = null; }
    if (!g) return fail("Provider verification required.",403);
    if (!valid(g) || nameKey(g.account_name) !== nameKey(selected.account_name))
      return fail("Invalid provider binding.");
    if (Date.now() - inv.verified_ms >= 3600000) return fail("Inventory is stale.");
  }
  if (inv.rows.some(r => r !== selected && overlap(r,g))) return fail("Conflicting inventory. Ask an admin to review.");
  const ref = await sha256hex(JSON.stringify([builder ? "builder-add" : "onboard", user.email, inv.environment, inv.verified_ms, g]));
  const confirm = body.action === "confirm";
  if (body.action !== "preview" && body.ref !== ref) return fail("Approval changed. Search again.");
  const {results} = await env.DB.prepare("SELECT * FROM account_assignments WHERE removed_at IS NULL OR user_email=?").bind(target).all();
  if (body.action !== "check" && results.some(r => overlap(r,g))) {
    if (confirm) return readback(env,user.email,g,ref,builder);
    if (results.some(r => !r.removed_at && exact(r,g))) return fail("Already assigned. Refresh Home.");
    return fail("Account or alias unavailable. Ask an admin to review.");
  }
  if (!confirm) return reply({ref, workspace:g.workspace, account_name:g.account_name, country:g.country, target,
    instance:g.multilogin_instance, alias: !/^\d+$/.test(query) && query !== g.account_name.split(/\s/)[0].toLowerCase()});
  const at = new Date().toISOString();
  try {
    await env.DB.batch([
      env.DB.prepare("SELECT CASE WHEN (SELECT version FROM inventory_revision WHERE id=1)=? AND unixepoch()*1000 < ? THEN 1 ELSE json('stale') END")
        .bind(scope.version, inv.verified_ms + 3600000),
      env.DB.prepare("INSERT INTO operational_assignment_receipts(actor_email,idempotency_key,body_digest,accepted_at) VALUES (?,?,?,?)").bind(user.email, "onboard:" + ref, ref, at),
      logIf(env, {at,actor:user.email,action:user.email === target ? "self_add" : "add",user:target,account:g.account_name}, "1"),
      env.DB.prepare(`INSERT INTO account_assignments(user_email,account_name,ad_account_id,country,multilogin_instance,folder_id,profile_id,assigned_by,assigned_at)
        VALUES (?,?,?,?,?,?,?,?,?)`).bind(target,g.account_name,g.ad_account_id,g.country,g.multilogin_instance,g.folder_id,g.profile_id,user.email,at),
    ]);
  } catch { /* Concurrent confirmation or changed revision. Trust only a fresh receipt and scoped read. */ }
  return readback(env,user.email,g,ref,builder);
}
