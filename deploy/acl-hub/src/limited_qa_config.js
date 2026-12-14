import { sameSecret } from "./auth.js";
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

const endpoint = "https://maragents.cloud/webhook/acm-prod-limited-qa";
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

export async function handleLimitedQa(request, env) {
  if (!/^[!-~]{32,256}$/.test(env.ACL_WEB_RELAY_KEY || "") ||
      !await sameSecret(request.headers.get("X-ACL-Web-Relay"), env.ACL_WEB_RELAY_KEY))
    return answer({ error: "unauthorized" }, 401);
  const user = await userFromRequest(request, env, { allowDisabled: true });
  if (!user) return answer({ error: "unauthorized" }, 401);
  const domains = String(env.ALLOWED_EMAIL_DOMAINS || "").split(",").map(x => x.trim().toLowerCase());
  if (user.disabled || !domains.includes(user.email.slice(user.email.lastIndexOf("@") + 1).toLowerCase()))
    return answer({ error: "forbidden" }, 403);
  const token = env.ACM_PROD_TOKEN;
  let mapping;
  try { mapping = JSON.parse(env.ACM_PROD_REQUESTERS || ""); } catch (_) { /* refused below */ }
  if (env.ACM_PROD_ENABLED !== "true" || typeof token !== "string"
      || !/^[\x21-\x7e]{32,4096}$/.test(token) || token.startsWith("__")
      || mapping?.version !== 1 || !validRequesters(mapping.requesters)
      || new TextEncoder().encode(JSON.stringify(mapping)).length > 65536)
    return answer({ error: "not configured" }, 503);
  const url = new URL(request.url);
  const buyers = mapping.requesters.map(({name, requester_id}) =>
    ({name: name.trim().replace(/\s+/gu, " "), requester_id}));
  if (url.pathname.endsWith("-buyers")) return answer({version: 1, requesters: buyers});

  const headers = {"X-ACM-PROD-Token": token, "Accept": "application/json"};
  const init = {method: request.method, headers, redirect: "manual", cache: "no-store"};
  let target = endpoint;
  let id = url.searchParams.get("request_id");
  if (request.method === "POST") {
    let data;
    try {
      const body = await request.text();
      if (body.length > 65536) throw new Error();
      data = JSON.parse(body);
    } catch { return answer({error: "Invalid request"}, 400); }
    id = data?.request_id;
    const {source_urls, target_domain, country, facebook_account, buyer, requester_id} = data || {};
    const match = buyers.find(row => row.name === buyer && row.requester_id === requester_id);
    if (!match || !uuid.test(id) || typeof id !== "string" || data.idempotency_key !== "acm-prod:" + id ||
        !Array.isArray(source_urls) || !source_urls.length || source_urls.length > 3 ||
        !source_urls.every(x => typeof x === "string" && /^https?:\/\//i.test(x)) ||
        typeof target_domain !== "string" || !target_domain || typeof country !== "string" || !country ||
        !(facebook_account === null || typeof facebook_account === "string"))
      return answer({error: "Invalid request or buyer mapping"}, 400);
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify({request_id: id, idempotency_key: "acm-prod:" + id,
      requester_id: match.requester_id, source_urls, target_domain, country, facebook_account});
  } else {
    if (!uuid.test(id)) return answer({error: "Invalid request ID"}, 400);
    target += "-status?request_id=" + id;
  }
  try {
    const upstream = await fetch(target, init);
    if (upstream.ok) {
      const result = await upstream.json();
      if (result && typeof result === "object" && !Array.isArray(result) &&
          (!result.request_id || result.request_id === id)) {
        const safe = {};
        for (const key of ["request_id", "status", "jira_issue_key", "jira_issue_url", "jira_status",
          "dispatch_state", "result_urls", "result_items", "error", "created_at", "updated_at",
          "completed_at", "stage", "stage_updated_at"])
          if (Object.hasOwn(result, key)) safe[key] = result[key];
        if (!containsToken(safe, token)) return answer(safe, upstream.status);
      }
    }
  } catch { /* Never echo upstream exceptions or credentials. */ }
  return answer({error: "PROD automation unavailable"}, 502);
}

function containsToken(value, token) {
  if (typeof value === "string") return value.includes(token);
  return value && typeof value === "object" &&
    Object.entries(value).some(([key, item]) => key.includes(token) || containsToken(item, token));
}
