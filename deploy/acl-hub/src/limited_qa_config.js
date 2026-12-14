// Central PROD provisioning; secrets stay in Worker bindings, never D1 or logs.
import { json } from "./respond.js";
import { userFromRequest } from "./users.js";

const answer = (value, status = 200) => json(value, status, { "cache-control": "no-store" });

export function validRequesters(rows) {
  if (!Array.isArray(rows) || rows.length < 1 || rows.length > 100) return false;
  const names = new Set(), ids = new Set();
  for (const row of rows) {
    if (!row || typeof row.name !== "string" || typeof row.requester_id !== "string") return false;
    const name = row.name.trim().replace(/\s+/gu, " ").toLowerCase();
    if (!name || name.length > 100 || !/^[A-Za-z0-9][A-Za-z0-9._@:-]{0,99}$/.test(row.requester_id)
        || names.has(name) || ids.has(row.requester_id)) return false;
    names.add(name); ids.add(row.requester_id);
  }
  return ![...ids].some(id => names.has(id.toLowerCase()));
}

export async function handleLimitedQaConfig(request, env) {
  const user = await userFromRequest(request, env, { allowDisabled: true });
  if (!user) return answer({ error: "unauthorized" }, 401);
  const domains = String(env.ALLOWED_EMAIL_DOMAINS || "").split(",").map(x => x.trim().toLowerCase());
  if (user.disabled || !domains.includes(user.email.slice(user.email.lastIndexOf("@") + 1).toLowerCase()))
    return answer({ error: "forbidden" }, 403);
  // Absent means rollout not configured yet; false explicitly disables managed clients.
  if (env.ACM_PROD_ENABLED === undefined) return answer({ error: "not configured" }, 404);
  const base = { version: 1, environment: "prod", enabled: false };
  if (env.ACM_PROD_ENABLED === "false") return answer(base);
  const token = env.ACM_PROD_TOKEN;
  let mapping;
  try { mapping = JSON.parse(env.ACM_PROD_REQUESTERS || ""); } catch (_) { /* refused below */ }
  if (env.ACM_PROD_ENABLED !== "true" || typeof token !== "string"
      || !/^[\x21-\x7e]{32,4096}$/.test(token) || token.startsWith("__")
      || mapping?.version !== 1 || !validRequesters(mapping.requesters)
      || new TextEncoder().encode(JSON.stringify(mapping)).length > 65536)
    return answer({ error: "not configured" }, 503);
  return answer({ ...base, enabled: true, token, requesters: mapping.requesters });
}
