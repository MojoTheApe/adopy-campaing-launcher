// POST /v1/my-accounts/binding {account_name, fields} (user key): a person fills in the working binding of an active
// account they can see: their own, a team lead's buyers', anyone's for an admin (the same scope as every operation).
// Several people may have the same account (then its profile and ad account change for all of them at once); a profile
// or an ad account of a DIFFERENT account is refused.
import { json } from "./respond.js";
import { userFromRequest, ROW_FIELDS } from "./users.js";
import { operationalScope, canonicalId, linked, relatedNames, profileId, sameAccount } from "./operational_scope.js";
import { bindingOf } from "./operational_state.js";

const reply = (body, status = 200) => json(body, status, { "cache-control": "no-store" });
export const BINDING_FIELDS = ROW_FIELDS.filter((field) => field !== "account_name");
const SHARED_FIELDS = ["ad_account_id", "multilogin_instance", "folder_id", "profile_id"];

function clean(fields) {
  if (!fields || typeof fields !== "object" || Array.isArray(fields)) return { error: "fields required" };
  const out = {};
  for (const [key, raw] of Object.entries(fields)) {
    if (!BINDING_FIELDS.includes(key)) return { error: `unknown field: ${key}` };
    if (typeof raw !== "string" || raw.length > 300) return { error: `bad value: ${key}` };
    const value = raw.trim();
    if (!value) continue;                       // an empty value never erases what the Hub has
    out[key] = value;
  }
  if (out.ad_account_id) {
    const id = canonicalId(out.ad_account_id);
    if (!id) return { error: "bad value: ad_account_id" };
    out.ad_account_id = `act_${id}`;
  }
  if (out.profile_id && !(out.profile_id = profileId(out.profile_id))) return { error: "bad value: profile_id" };
  if (out.folder_id && !/^[A-Za-z0-9_-]{1,128}$/.test(out.folder_id)) return { error: "bad value: folder_id" };
  if (out.multilogin_instance) {
    out.multilogin_instance = out.multilogin_instance.toUpperCase();
    if (!["A", "B"].includes(out.multilogin_instance)) return { error: "bad value: multilogin_instance" };
  }
  return Object.keys(out).length ? { fields: out } : { error: "fields required" };
}

const pick = (row) => Object.fromEntries(BINDING_FIELDS.map((field) => [field, row[field] ?? null]));

export async function handleBinding(request, env) {
  const user = await userFromRequest(request, env);
  if (!user) return reply({ error: "unauthorized" }, 401);
  let body;
  try { body = await request.json(); } catch (_) { return reply({ error: "bad json" }, 400); }
  if (!body || typeof body !== "object" || Array.isArray(body) || typeof body.account_name !== "string"
      || !body.account_name.trim() || Object.keys(body).some((key) => !["account_name", "fields"].includes(key)))
    return reply({ error: "account_name and fields required" }, 400);
  const checked = clean(body.fields);
  if (checked.error) return reply({ error: checked.error }, 400);
  const scope = await operationalScope(env, user.email);
  if (!scope) return reply({ error: "forbidden" }, 403);
  const wanted = body.account_name.trim().toLowerCase();
  const matches = scope.accounts.filter((row) => row.account_name.toLowerCase() === wanted);
  const row = matches.find((r) => r.user_email === user.email) || matches[0];
  if (!row) return reply({ error: "account outside your scope", code: "scope" }, 403);
  // The same name at several people is one shared account; only contradicting rows are unclear.
  if (matches.some((r) => r !== row && !sameAccount(r, row))) return reply({ error: "several assignments", code: "several" }, 409);
  const { results } = await env.DB.prepare("SELECT * FROM account_assignments WHERE removed_at IS NULL").all();
  const others = results.filter((other) => !(other.user_email === row.user_email && other.account_name === row.account_name));
  const next = { ...pick(row), ...checked.fields };
  // A profile works for one account. Under another name it is most likely a wrong pick, and it would hand over a
  // colleague's running ads: the person adds the account under its own name instead.
  const elsewhere = profileId(next.profile_id) && profileId(next.profile_id) !== profileId(row.profile_id)
    && others.find((other) => profileId(other.profile_id) === profileId(next.profile_id) && !relatedNames(other.account_name, row.account_name));
  if (elsewhere) return reply({ error: "profile in use", code: "profile_taken", account_name: elsewhere.account_name }, 409);
  // The same account at somebody else, or under another name of this person: take the rest of its binding from there.
  const known = others.find((other) => linked({ ...row, ...next }, other) && profileId(other.profile_id) === profileId(next.profile_id)
    && profileId(next.profile_id) && canonicalId(other.ad_account_id) && [null, canonicalId(other.ad_account_id)].includes(canonicalId(next.ad_account_id)));
  if (known) for (const field of BINDING_FIELDS) next[field] ||= known[field] ?? null;
  const shared = others.filter((other) => sameAccount(row, other) || sameAccount({ ...row, ...next }, other));
  const foreign = others.filter((other) => !shared.includes(other));
  // The person has this account under one more name: another profile or ad account would silently move that name too.
  const moves = [["profile_id", profileId], ["ad_account_id", canonicalId]].some(([field, normal]) => row[field] && normal(row[field]) !== normal(next[field]));
  const twin = moves && shared.find((other) => other.user_email === row.user_email && sameAccount(row, other));
  if (twin) return reply({ error: "account has another name", code: "two_names", account_name: twin.account_name }, 409);
  const taken = (field, normal) => (checked.fields[field] || next[field] !== (row[field] ?? null))
    && foreign.some((other) => normal(other[field]) === normal(next[field]));
  if (taken("profile_id", profileId)) return reply({ error: "profile in use", code: "profile_taken" }, 409);
  if (taken("ad_account_id", canonicalId)) return reply({ error: "ad account in use", code: "ad_account_taken" }, 409);
  // Everybody who shares the account keeps the same profile and ad account; pages and country stay personal.
  const same = (field, a, b) => (field === "profile_id" ? profileId(a) === profileId(b)
    : field === "ad_account_id" ? canonicalId(a) === canonicalId(b) : (a ?? "") === (b ?? ""));
  const visible = new Set(scope.accounts.map((r) => `${r.user_email}\n${r.account_name}`));
  const changes = [];
  for (const other of shared) {
    const fields = SHARED_FIELDS.filter((field) => next[field] && !same(field, other[field], next[field]));
    if (!fields.length) continue;
    if (fields.some((field) => other[field]) && !visible.has(`${other.user_email}\n${other.account_name}`))
      return reply({ error: "account shared with other people", code: "shared" }, 409);
    changes.push({ row: other, next: { ...pick(other), ...Object.fromEntries(fields.map((field) => [field, next[field]])) } });
  }
  const own = !BINDING_FIELDS.every((field) => next[field] === (row[field] ?? null));
  if (own) changes.unshift({ row, next });
  if (!changes.length) return reply({ ok: true, changed: false, row: { account_name: row.account_name, ...next } });

  const at = new Date().toISOString();
  const statements = [
    env.DB.prepare("SELECT CASE WHEN version = ? THEN 1 ELSE json('stale') END FROM inventory_revision WHERE id = 1").bind(scope.version),
    ...changes.flatMap((change) => [
      env.DB.prepare("INSERT INTO assignment_binding_log (at, actor_email, user_email, account_name, before_json, after_json) VALUES (?, ?, ?, ?, ?, ?)")
        .bind(at, user.email, change.row.user_email, change.row.account_name, JSON.stringify(pick(change.row)), JSON.stringify(change.next)),
      env.DB.prepare(`UPDATE account_assignments SET ${BINDING_FIELDS.map((field) => `${field} = ?`).join(", ")} `
        + "WHERE user_email = ? AND account_name = ? AND removed_at IS NULL")
        .bind(...BINDING_FIELDS.map((field) => change.next[field]), change.row.user_email, change.row.account_name)]),
  ];
  // The profile stays with the server that opened it to read the ad account: same profile, same holder.
  const before = await bindingOf(row, { preparing: true });
  const after = await bindingOf({ ...row, ...next, canonical_id: canonicalId(next.ad_account_id), ready: true }, { preparing: true });
  if (before && after && before.profile_id === after.profile_id)
    statements.push(env.DB.prepare("UPDATE profile_ownership SET binding_ref = ?, revision = revision + 1 WHERE profile_id = ? AND binding_ref IN (?, ?) AND binding_ref <> ?")
      .bind(after.lease_ref, before.profile_id, before.lease_ref, before.binding_ref, after.lease_ref));
  try { await env.DB.batch(statements); } catch (_) {
    return reply({ error: "assignment changed; try again", code: "stale" }, 409);
  }
  return reply({ ok: true, changed: true, row: { account_name: row.account_name, ...next } });
}
