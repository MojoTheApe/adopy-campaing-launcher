// Read-only JCloudFront HTTPS API (ACL-3623). Only GET reads and the service login leave from here.
import { CheckError, parseJson } from "./jcloud_records.js";

const ORIGIN = "https://api.jcloudfront.com";
const REQUEST_MS = 8000;
const TOTAL_MS = 22000;     // the ACM client gives up after 25 s
const WORK_MS = 6000;       // after this no new upstream work starts: the caller gets `pending`
const MAX_CALLS = 32;       // a Worker request may make 50 external calls on the smallest plan
const MAX_BYTES = 1048576;
const PARALLEL = 4;
const MIN_SECRET = 8;       // a shorter value could match ordinary text, so answers cannot be checked for it
// Placeholder until JCloudFront states its quota: the largest search (400 list pages and 2500 cards) fits in one window.
// Cards are kept for 30 minutes, about three windows: with a limit below 1000 a large search may never finish.
const PERSON_CALLS = 3000;
const PERSON_MS = 600_000;
const PAUSE_S = [30, 300];  // bounds of the pause after HTTP 429

// Only the token string outlives a request, in this isolate's memory. It is never stored.
let cached = { key: "", token: "" };
// A refused login is not repeated at once, so that a wrong password does not lock the service account.
let refused = { key: "", until: 0, status: 0 };
const REFUSED_MS = 30_000;

/** Settings of the API, or null when the integration is off or incomplete. */
export function apiConfig(env) {
  const login = env.JCLOUD_API_LOGIN?.trim(), password = env.JCLOUD_API_PASSWORD;
  const clientSecret = env.JCLOUD_API_CLIENT_SECRET?.trim() || "";
  if (env.JCLOUD_API_ENABLED !== "1" || !login || !password?.trim() || password.length < MIN_SECRET) return null;
  if (clientSecret && clientSecret.length < MIN_SECRET) return null;
  let url;
  try { url = new URL(env.JCLOUD_API_ORIGIN?.trim() || ORIGIN); } catch { return null; }
  if (url.protocol !== "https:" || url.username || url.password || url.pathname !== "/" || url.search || url.hash) return null;
  return { origin: url.origin, login, password, clientId: env.JCLOUD_API_CLIENT_ID?.trim() || "", clientSecret };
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

/** Upstream access for one Hub request of `person`, with its limits on time and number of calls. */
export class JCloudApi {
  constructor(config, db, person) {
    this.config = config;
    this.db = db;
    this.person = "person:" + person;
    this.refusal = null;   // set once the shared pause or the person's limit stops this request
    this.key = JSON.stringify(config);
    this.started = Date.now();
    this.calls = 0;
    this.logins = new Map();
  }

  /** Values that must never appear in an answer. Only a login shorter than MIN_SECRET is left out. */
  secrets() {
    const { login, password, clientSecret } = this.config;
    return [login, password, clientSecret, cached.key === this.key ? cached.token : ""].filter((s) => s.length >= MIN_SECRET);
  }

  canWork() { return !this.refusal && this.calls < MAX_CALLS && Date.now() - this.started < WORK_MS; }

  #refuse(seconds) {
    this.refusal ??= new CheckError("refused", { retryAfter: seconds });
    return this.refusal;
  }

  /** Counts one upstream call for the person, unless the Hub is paused or the person's limit is used up. */
  async #admit() {
    if (this.refusal) throw this.refusal;
    const now = Date.now();
    const { meta } = await this.db.prepare(`INSERT INTO jcloud_limits (key, used, expires_at)
      SELECT ?1, 1, ?2 WHERE NOT EXISTS (SELECT 1 FROM jcloud_limits WHERE key = 'pause' AND expires_at > ?3)
      ON CONFLICT (key) DO UPDATE SET used = CASE WHEN expires_at > ?3 THEN used + 1 ELSE 1 END,
      expires_at = CASE WHEN expires_at > ?3 THEN expires_at ELSE excluded.expires_at END
      WHERE expires_at <= ?3 OR used < ?4`).bind(this.person, now + PERSON_MS, now, PERSON_CALLS).run();
    if (this.refusal) throw this.refusal;   // a parallel call was refused meanwhile
    if (meta.changes === 1) return;
    // The pause goes first: it stops everyone, whatever the person has used.
    const row = await this.db.prepare(`SELECT expires_at FROM jcloud_limits WHERE key IN ('pause', ?) AND expires_at > ?
      ORDER BY key = 'pause' DESC LIMIT 1`).bind(this.person, now).first();
    throw this.#refuse(Math.max(1, Math.ceil(((row?.expires_at ?? now) - now) / 1000)));
  }

  /** HTTP 429 stops all upstream calls of the Hub, in every isolate. */
  async #pause(retryAfter) {
    const seconds = Math.min(PAUSE_S[1], Math.max(PAUSE_S[0], Math.ceil(retryAfter)));
    const refusal = this.#refuse(seconds);
    const stored = await this.db.prepare(`INSERT INTO jcloud_limits (key, expires_at) VALUES ('pause', ?)
      ON CONFLICT (key) DO UPDATE SET expires_at = max(expires_at, excluded.expires_at)
      RETURNING expires_at`).bind(Date.now() + seconds * 1000).first();
    // A longer pause stored meanwhile (another isolate) is the one the caller has to wait out.
    refusal.retryAfter = Math.max(refusal.retryAfter, Math.ceil((stored.expires_at - Date.now()) / 1000));
    console.error(`jcloud: HTTP 429, all calls paused for ${seconds} s`);
    return refusal;
  }

  async #request(path, init) {
    const left = this.started + TOTAL_MS - Date.now();
    if (left <= 0) throw new DOMException("deadline", "TimeoutError");
    this.calls++;
    await this.#admit();
    let response;
    try {
      response = await fetch(this.config.origin + path, { ...init, headers: { ...init.headers, "user-agent": "acl-hub" }, redirect: "manual",
        signal: AbortSignal.timeout(Math.min(REQUEST_MS, left)) });
      if (response.ok) return await readJson(response);
      await response.body?.cancel();
    } catch (err) {
      if (err instanceof CheckError) throw err;
      throw new CheckError("network");   // the original error may quote the request
    }
    const { status } = response, retryAfter = Number(response.headers.get("retry-after")) || 0;
    if (status === 429) throw await this.#pause(retryAfter);
    throw new CheckError("http", { status, retryAfter });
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
      if (typeof body.access_token !== "string" || body.access_token.length < MIN_SECRET) throw new CheckError("login");
      cached = { key: this.key, token: body.access_token };
      return cached.token;
    } catch (err) {
      if ([400, 401, 403].includes(err.status)) refused = { key: this.key, until: Date.now() + REFUSED_MS, status: err.status };
      if (err instanceof CheckError && err !== this.refusal) console.error(`jcloud: service login failed (HTTP ${err.status || "-"})`);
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

  /** Runs `task` over `items`, a few at a time, while the limits allow. Stops at the first error and rethrows it.
   *  A refusal only stops the work: the caller saves what was read and then reports it. */
  async each(items, task) {
    let next = 0, failure = null;
    await Promise.all(Array.from({ length: PARALLEL }, async () => {
      while (!failure && next < items.length && this.canWork()) {
        const item = items[next++];
        try { await task(item); } catch (err) { if (err !== this.refusal) failure ??= err; }
      }
    }));
    if (failure) throw failure;
  }
}
