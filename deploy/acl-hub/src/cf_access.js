// Проверка JWT Cloudflare Access (ACL-3098): RS256 по JWKS команды, iss, aud, exp/nbf с допуском 60 с.
// Хаб сам проверяет подпись и не верит никаким заголовкам. Сам JWT нигде не хранится и не логируется.

export const LEEWAY_S = 60;
const JWKS_TTL_MS = 60 * 60 * 1000;      // ключи свежи 1 час
const REFETCH_MIN_MS = 30 * 1000;        // перезапрос на незнакомый kid не чаще раза в 30 с
// ACL-3199 N6: ключи, которые сутки не удаётся обновить, не используются (503): отозванный ключ не живёт вечно.
export const JWKS_MAX_AGE_MS = 24 * 60 * 60 * 1000;

// Кэш ключей на изолят Worker: { url: { at, keys: Map(kid -> CryptoKey) } }.
const cache = new Map();
const failures = new Map();   // origin -> время последней неудачной загрузки
export function resetJwksCache() { cache.clear(); failures.clear(); }

// "<team>.cloudflareaccess.com" или "https://<team>.cloudflareaccess.com/" -> "https://<team>.cloudflareaccess.com".
export function teamOrigin(teamDomain) {
  const raw = String(teamDomain || "").trim().replace(/\/+$/, "");
  if (!raw) return "";
  return /^https:\/\//i.test(raw) ? raw.toLowerCase() : `https://${raw.toLowerCase()}`;
}

function b64urlBytes(part) {
  const b64 = part.replace(/-/g, "+").replace(/_/g, "/").padEnd(Math.ceil(part.length / 4) * 4, "=");
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}
const b64urlJson = (part) => JSON.parse(new TextDecoder().decode(b64urlBytes(part)));

class JwksUnavailable extends Error {}

async function fetchKeys(origin) {
  let resp;
  try {
    resp = await fetch(`${origin}/cdn-cgi/access/certs`, { headers: { "User-Agent": "acl-hub" } });
  } catch (_) {
    throw new JwksUnavailable("jwks fetch failed");
  }
  if (!resp.ok) throw new JwksUnavailable(`jwks status ${resp.status}`);
  let body;
  try { body = await resp.json(); } catch (_) { throw new JwksUnavailable("jwks not json"); }
  const keys = new Map();
  for (const jwk of Array.isArray(body?.keys) ? body.keys : []) {
    if (jwk?.kty !== "RSA" || !jwk.kid || !jwk.n || !jwk.e) continue;
    try {
      keys.set(jwk.kid, await crypto.subtle.importKey("jwk", { kty: "RSA", n: jwk.n, e: jwk.e, alg: "RS256", ext: true },
        { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["verify"]));
    } catch (_) { console.warn(`access key ${String(jwk.kid).slice(0, 12)} is malformed, skipped`); }
  }
  if (!keys.size) throw new JwksUnavailable("no usable keys");   // пустой ответ не стирает рабочие ключи
  return keys;
}

async function keyFor(origin, kid, nowMs) {
  let entry = cache.get(origin);
  const stale = !entry || nowMs - entry.at > JWKS_TTL_MS;
  const unknownKid = entry && !entry.keys.has(kid) && nowMs - entry.at > REFETCH_MIN_MS;
  const failedAt = failures.get(origin);
  const backoff = failedAt !== undefined && nowMs - failedAt <= REFETCH_MIN_MS;
  if ((stale || unknownKid) && !backoff) {
    try {
      entry = { at: nowMs, keys: await fetchKeys(origin) };
      cache.set(origin, entry);
      failures.delete(origin);
    } catch (err) {
      failures.set(origin, nowMs);   // повтор не чаще раза в 30 с, а не на каждый запрос
      if (!entry) throw err;      // нет ни одного ключа: 503
    }
  }
  if (!entry) throw new JwksUnavailable("no keys yet");
  if (nowMs - entry.at > JWKS_MAX_AGE_MS) {
    cache.delete(origin);
    console.error("access keys are older than 24 h and could not be refreshed");
    throw new JwksUnavailable("keys too old");
  }
  return entry.keys.get(kid) || null;
}

// -> { ok: true, email } | { ok: false, status, error }. status: 401 (нет/битый/чужой токен), 503 (нет ключей/настроек).
export async function verifyAccessJwt(token, env, nowMs = Date.now()) {
  const origin = teamOrigin(env.CF_ACCESS_TEAM_DOMAIN);
  const aud = String(env.CF_ACCESS_AUD || "").trim();
  if (!origin || !aud) return { ok: false, status: 503, error: "not configured" };
  const parts = String(token || "").split(".");
  if (parts.length !== 3 || parts.some((p) => !/^[A-Za-z0-9_-]+$/.test(p))) {
    return { ok: false, status: 401, error: "invalid access token" };
  }
  let header, payload, sig;
  try {
    header = b64urlJson(parts[0]);
    payload = b64urlJson(parts[1]);
    sig = b64urlBytes(parts[2]);
  } catch (_) {
    return { ok: false, status: 401, error: "invalid access token" };
  }
  if (header?.alg !== "RS256" || !header.kid) return { ok: false, status: 401, error: "invalid access token" };
  let key;
  try {
    key = await keyFor(origin, String(header.kid), nowMs);
  } catch (_) {
    return { ok: false, status: 503, error: "access keys unavailable" };
  }
  if (!key) return { ok: false, status: 401, error: "invalid access token" };
  const signed = new TextEncoder().encode(`${parts[0]}.${parts[1]}`);
  if (!(await crypto.subtle.verify("RSASSA-PKCS1-v1_5", key, sig, signed))) {
    return { ok: false, status: 401, error: "invalid access token" };
  }
  const now = Math.floor(nowMs / 1000);
  if (String(payload.iss || "").replace(/\/+$/, "").toLowerCase() !== origin) {
    return { ok: false, status: 401, error: "wrong issuer" };
  }
  const auds = Array.isArray(payload.aud) ? payload.aud : [payload.aud];
  if (!auds.includes(aud)) return { ok: false, status: 401, error: "wrong audience" };
  if (typeof payload.exp !== "number" || payload.exp + LEEWAY_S < now) return { ok: false, status: 401, error: "token expired" };
  if (typeof payload.nbf === "number" && payload.nbf - LEEWAY_S > now) return { ok: false, status: 401, error: "token not yet valid" };
  const email = String(payload.email || "").trim().toLowerCase();
  if (!email.includes("@")) return { ok: false, status: 401, error: "no email in token" };
  return { ok: true, email };
}
