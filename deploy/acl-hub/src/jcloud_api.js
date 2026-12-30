// Read-only JCloudFront HTTPS API (ACL-3623). Only GET reads and the service login leave from here.
import { CheckError, parseJson } from "./jcloud_records.js";

const ORIGIN = "https://api.jcloudfront.com";
const REQUEST_MS = 8000;
const TOTAL_MS = 22000;     // the ACM client gives up after 25 s
const WORK_MS = 6000;       // after this no new upstream work starts: the caller gets `pending`
const MAX_CALLS = 32;       // a Worker request may make 50 external calls on the smallest plan
const MAX_BYTES = 1048576;
const PARALLEL = 4;

// Only the token string outlives a request, in this isolate's memory. It is never stored.
let cached = { key: "", token: "" };
// A refused login is not repeated at once, so that a wrong password does not lock the service account.
let refused = { key: "", until: 0, status: 0 };
const REFUSED_MS = 30_000;

/** Settings of the API, or null when the integration is off or incomplete. */
export function apiConfig(env) {
  const login = env.JCLOUD_API_LOGIN?.trim(), password = env.JCLOUD_API_PASSWORD;
  if (env.JCLOUD_API_ENABLED !== "1" || !login || !password?.trim()) return null;
  let url;
  try { url = new URL(env.JCLOUD_API_ORIGIN?.trim() || ORIGIN); } catch { return null; }
  if (url.protocol !== "https:" || url.username || url.password || url.pathname !== "/" || url.search || url.hash) return null;
  return { origin: url.origin, login, password, clientId: env.JCLOUD_API_CLIENT_ID?.trim() || "",
    clientSecret: env.JCLOUD_API_CLIENT_SECRET?.trim() || "" };
}

async function readJson(response) {
  const reader = response.body?.getReader();
  const decoder = new TextDecoder();
  let size = 0, text = "";
  while (reader) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.length;
    if (size > MAX_BYTES) { await reader.cancel(); throw new CheckError("size"); }
    text += decoder.decode(value, { stream: true });
  }
  let body;
  try { body = parseJson(text + decoder.decode()); } catch (err) {
    if (err instanceof SyntaxError) throw new CheckError("format");
    throw err;
  }
  if (!body || typeof body !== "object" || Array.isArray(body)) throw new CheckError("format");
  return body;
}

/** Upstream access for one Hub request, with its limits on time and number of calls. */
export class JCloudApi {
  constructor(config) {
    this.config = config;
    this.key = JSON.stringify(config);
    this.started = Date.now();
    this.calls = 0;
    this.logins = new Map();
  }

  /** Values that must never appear in an answer. */
  secrets() {
    const { login, password, clientSecret } = this.config;
    return [login, password, clientSecret, cached.key === this.key ? cached.token : ""].filter((s) => s.length >= 8);
  }

  canWork() { return this.calls < MAX_CALLS && Date.now() - this.started < WORK_MS; }

  async #request(path, init) {
    const left = this.started + TOTAL_MS - Date.now();
    if (left <= 0) throw new DOMException("deadline", "TimeoutError");
    this.calls++;
    try {
      const response = await fetch(this.config.origin + path, { ...init, headers: { ...init.headers, "user-agent": "acl-hub" }, redirect: "manual",
        signal: AbortSignal.timeout(Math.min(REQUEST_MS, left)) });
      if (!response.ok) {
        await response.body?.cancel();
        throw new CheckError("http", { status: response.status, retryAfter: Number(response.headers.get("retry-after")) || 0 });
      }
      return await readJson(response);
    } catch (err) {
      if (err instanceof CheckError) throw err;
      throw new CheckError("network");   // the original error may quote the request
    }
  }

  async #token(expired) {
    if (cached.key === this.key && cached.token && cached.token !== expired) return cached.token;
    // Parallel reads that lost the same token share one login.
    if (!this.logins.has(expired)) this.logins.set(expired, this.#signIn());
    return this.logins.get(expired);
  }

  async #signIn() {
    if (refused.key === this.key && Date.now() < refused.until) throw new CheckError("http", { status: refused.status });
    try {
      const { login, password, clientId, clientSecret } = this.config;
      const body = await this.#request("/oauth/v2/token", { method: "POST",
        headers: { accept: "application/json", "content-type": "application/json" },
        body: JSON.stringify({ grant_type: "password", username: login, password,
          ...(clientId && { client_id: clientId }), ...(clientSecret && { client_secret: clientSecret }) }) });
      if (typeof body.access_token !== "string" || !body.access_token) throw new CheckError("login");
      cached = { key: this.key, token: body.access_token };
      return cached.token;
    } catch (err) {
      if ([400, 401, 403].includes(err.status)) refused = { key: this.key, until: Date.now() + REFUSED_MS, status: err.status };
      console.error(`jcloud: service login failed (HTTP ${err.status || "-"})`);
      throw err;
    }
  }

  /** GET /api/v1/funnels/{resource}. A rejected token is renewed once per read. */
  async get(resource, params = {}) {
    const query = new URLSearchParams(Object.entries(params)).toString();
    const path = `/api/v1/funnels/${resource}${query && "?" + query}`;
    const read = (token) => this.#request(path, { headers: { accept: "application/json", authorization: "Bearer " + token } });
    const token = await this.#token();
    try { return await read(token); } catch (err) {
      if (err.status !== 401) throw err;
    }
    return read(await this.#token(token));
  }

  /** Runs `task` over `items`, a few at a time, while the limits allow. Stops at the first error and rethrows it. */
  async each(items, task) {
    let next = 0, failure = null;
    await Promise.all(Array.from({ length: PARALLEL }, async () => {
      while (!failure && next < items.length && this.canWork()) {
        const item = items[next++];
        try { await task(item); } catch (err) { failure ??= err; }
      }
    }));
    if (failure) throw failure;
  }
}
