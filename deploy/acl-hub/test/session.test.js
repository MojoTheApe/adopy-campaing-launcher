// Вход владельца по cookie: подпись, срок, смена ключа, страница входа, доступ к API и к странице.
import { test } from "node:test";
import assert from "node:assert/strict";
import { FakeD1 } from "./fake-d1.js";
import { checkSession, makeSession } from "../src/session.js";
import worker from "../src/index.js";

const MIGRATIONS = new URL("../migrations/", import.meta.url);
const OWNER = ["owner", "key", "y".repeat(20)].join("_");
const makeEnv = (key = OWNER) => ({ DB: new FakeD1().applyMigrations(MIGRATIONS), OWNER_KEY: key });
const now = () => Math.floor(Date.now() / 1000);

const cookieOf = (res) => (res.headers.get("set-cookie") || "").split(";")[0];

async function login(env, key = OWNER) {
  const body = new URLSearchParams({ key });
  return worker.fetch(new Request("https://hub/login", { method: "POST", body,
    headers: { "content-type": "application/x-www-form-urlencoded" } }), env);
}

test("session round trip", async () => {
  const env = makeEnv();
  const v = await makeSession(env, now());
  assert.equal(await checkSession(env, v, now()), true);
});

test("tampered session rejected", async () => {
  const env = makeEnv();
  const v = await makeSession(env, now());
  const [exp, sig] = v.split(".");
  assert.equal(await checkSession(env, `${Number(exp) + 999}.${sig}`, now()), false);
  // Последний символ подписи меняем на заведомо другой: замена на "0" ничего не меняла, если там уже был "0".
  const last = sig.slice(-1);
  const tampered = `${sig.slice(0, -1)}${last === "0" ? "1" : "0"}`;
  assert.notEqual(tampered, sig);
  assert.equal(await checkSession(env, `${exp}.${tampered}`, now()), false);
  assert.equal(await checkSession(env, "garbage", now()), false);
  assert.equal(await checkSession(env, "", now()), false);
});

test("expired session rejected", async () => {
  const env = makeEnv();
  const v = await makeSession(env, now() - 31 * 86400);
  assert.equal(await checkSession(env, v, now()), false);
});

test("session dies when OWNER_KEY changes", async () => {
  const v = await makeSession(makeEnv(), now());
  assert.equal(await checkSession(makeEnv("other_" + "k".repeat(30)), v, now()), false);
});

test("login sets secure cookie", async () => {
  const res = await login(makeEnv());
  assert.equal(res.status, 303);
  assert.equal(res.headers.get("location"), "/");
  const sc = res.headers.get("set-cookie");
  for (const flag of ["acl_hub_s=", "HttpOnly", "Secure", "SameSite=Strict", "Path=/", "Max-Age=2592000"]) {
    assert.ok(sc.includes(flag), flag);
  }
});

test("wrong key is 401", async () => {
  const res = await login(makeEnv(), "nope");
  assert.equal(res.status, 401);
  assert.match(await res.text(), /Wrong key/);
});

test("api accepts cookie", async () => {
  const env = makeEnv();
  const cookie = cookieOf(await login(env));
  const res = await worker.fetch(new Request("https://hub/api/machines", { headers: { cookie } }), env);
  assert.equal(res.status, 200);
  const bad = await worker.fetch(new Request("https://hub/api/machines", { headers: { cookie: "acl_hub_s=1.2" } }), env);
  assert.equal(bad.status, 401);
});

test("root without session redirects to login", async () => {
  const env = makeEnv();
  const res = await worker.fetch(new Request("https://hub/"), env);
  assert.equal(res.status, 302);
  assert.equal(res.headers.get("location"), "/login");
  const page = await worker.fetch(new Request("https://hub/login"), env);
  assert.equal(page.status, 200);
  assert.match(await page.text(), /<form/);
});

test("logout clears cookie", async () => {
  const res = await worker.fetch(new Request("https://hub/logout", { method: "POST" }), makeEnv());
  assert.equal(res.status, 303);
  assert.match(res.headers.get("set-cookie"), /acl_hub_s=; .*Max-Age=0/);
});

// ── ACL-3098: POST /v1/session {cf_access_jwt} — хаб сам проверяет JWT Cloudflare Access ──
import { resetJwksCache, verifyAccessJwt } from "../src/cf_access.js";

const TEAM = "team-placeholder.cloudflareaccess.com";
const AUD = "aud-placeholder-0123456789";
const USER_SECRET = ["user", "secret", "w".repeat(20)].join("_");
const cfEnv = (extra = {}) => ({ DB: new FakeD1().applyMigrations(MIGRATIONS), OWNER_KEY: OWNER,
  USER_KEY_SECRET: USER_SECRET, ALLOWED_EMAIL_DOMAINS: "example.com", CF_ACCESS_TEAM_DOMAIN: TEAM, CF_ACCESS_AUD: AUD,
  ...extra });

const b64url = (bytes) => Buffer.from(bytes).toString("base64").replace(/=+$/, "").replace(/\+/g, "-").replace(/\//g, "_");
async function rsaKey(kid) {
  const pair = await crypto.subtle.generateKey({ name: "RSASSA-PKCS1-v1_5", modulusLength: 2048,
    publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" }, true, ["sign", "verify"]);
  const jwk = await crypto.subtle.exportKey("jwk", pair.publicKey);
  return { kid, privateKey: pair.privateKey, jwk: { kty: "RSA", kid, alg: "RS256", use: "sig", n: jwk.n, e: jwk.e } };
}
async function signJwt(key, claims, kid = key.kid) {
  const head = b64url(Buffer.from(JSON.stringify({ alg: "RS256", kid, typ: "JWT" })));
  const body = b64url(Buffer.from(JSON.stringify(claims)));
  const sig = await crypto.subtle.sign("RSASSA-PKCS1-v1_5", key.privateKey, new TextEncoder().encode(`${head}.${body}`));
  return `${head}.${body}.${b64url(new Uint8Array(sig))}`;
}
const forgedAlg = (alg, sig) => `${b64url(Buffer.from(JSON.stringify({ alg, kid: "kid-a", typ: "JWT" })))}.`
  + `${b64url(Buffer.from(JSON.stringify(claims())))}.${sig}`;
const claims = (over = {}) => ({ iss: `https://${TEAM}`, aud: [AUD], email: "buyer.one@example.com",
  exp: now() + 600, nbf: now() - 5, iat: now() - 5, sub: "sub-1", ...over });

let KEY_A, KEY_B, jwks, jwksCalls, savedFetch;
async function setupJwks() {
  KEY_A = KEY_A || await rsaKey("kid-a");
  KEY_B = KEY_B || await rsaKey("kid-b");
  resetJwksCache();
  jwks = { keys: [KEY_A.jwk] };
  jwksCalls = [];
  savedFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    jwksCalls.push(String(url));
    if (jwks === "down") throw new Error("down");
    if (typeof jwks === "number") return new Response("{}", { status: jwks });
    return new Response(JSON.stringify(jwks), { status: 200 });
  };
}
const restore = () => { globalThis.fetch = savedFetch; };
const cfSession = (env, jwt) => worker.fetch(new Request("https://hub/v1/session", { method: "POST",
  body: JSON.stringify({ cf_access_jwt: jwt }) }), env);

test("cf access: valid JWT gets a user key", async () => {
  await setupJwks();
  try {
    const env = cfEnv();
    const res = await cfSession(env, await signJwt(KEY_A, claims()));
    assert.equal(res.status, 200);
    const body = await res.json();
    assert.equal(body.email, "buyer.one@example.com");
    assert.equal(body.role, "buyer");
    assert.match(body.key, /^buyer\.one@example\.com\.\d+\.[0-9a-f]{64}$/);
    assert.deepEqual(jwksCalls, [`https://${TEAM}/cdn-cgi/access/certs`]);
  } finally { restore(); }
});

test("cf access: wrong aud, iss, expiry, nbf or signature is 401", async () => {
  await setupJwks();
  try {
    const env = cfEnv();
    const cases = [
      await signJwt(KEY_A, claims({ aud: ["other-aud"] })),
      await signJwt(KEY_A, claims({ iss: "https://other-team.cloudflareaccess.com" })),
      await signJwt(KEY_A, claims({ exp: now() - 120 })),
      await signJwt(KEY_A, claims({ nbf: now() + 600 })),
      await signJwt(KEY_B, claims(), "kid-a"),      // подпись чужим ключом под kid A
      "not.a.jwt",
      forgedAlg("none", ""),                         // подмена алгоритма: отказ до любого ключа
      forgedAlg("HS256", b64url(Buffer.alloc(32, 1))),
      await signJwt(KEY_A, claims({ email: undefined })),   // нет email в токене
    ];
    for (const jwt of cases) {
      const res = await cfSession(env, jwt);
      assert.equal(res.status, 401, jwt.slice(0, 20));
    }
    const users = await env.DB.prepare("SELECT COUNT(*) AS n FROM users").first();
    assert.equal(users.n, 0);
  } finally { restore(); }
});

test("cf access: exp within 60s leeway still passes", async () => {
  await setupJwks();
  try {
    const res = await cfSession(cfEnv(), await signJwt(KEY_A, claims({ exp: now() - 30 })));
    assert.equal(res.status, 200);
  } finally { restore(); }
});

test("cf access: disallowed domain is 403, disabled user is 403", async () => {
  await setupJwks();
  try {
    const env = cfEnv();
    const res = await cfSession(env, await signJwt(KEY_A, claims({ email: "someone@other.test" })));
    assert.equal(res.status, 403);
    assert.equal((await res.json()).error, "domain not allowed");
    await env.DB.prepare("INSERT INTO users (email, role, created_at, disabled) VALUES (?, 'buyer', 'x', 1)")
      .bind("buyer.one@example.com").run();
    const off = await cfSession(env, await signJwt(KEY_A, claims()));
    assert.equal(off.status, 403);
  } finally { restore(); }
});

test("cf access: missing env is 503, JWKS down with no cache is 503", async () => {
  await setupJwks();
  try {
    const jwt = await signJwt(KEY_A, claims());
    assert.equal((await cfSession(cfEnv({ CF_ACCESS_AUD: "" }), jwt)).status, 503);
    assert.equal((await cfSession(cfEnv({ CF_ACCESS_TEAM_DOMAIN: "" }), jwt)).status, 503);
    assert.equal((await cfSession(cfEnv({ USER_KEY_SECRET: "" }), jwt)).status, 503);
    jwks = "down";
    assert.equal((await cfSession(cfEnv(), jwt)).status, 503);
    jwks = 500;
    assert.equal((await cfSession(cfEnv(), jwt)).status, 503);
  } finally { restore(); }
});

test("cf access: empty jwt is 400; google path unchanged", async () => {
  await setupJwks();
  try {
    assert.equal((await cfSession(cfEnv(), "")).status, 400);
    const res = await worker.fetch(new Request("https://hub/v1/session", { method: "POST", body: "{}" }), cfEnv());
    assert.equal(res.status, 400);
    assert.equal((await res.json()).error, "google_access_token required");
  } finally { restore(); }
});

test("cf access: unknown kid refetches JWKS (key rotation)", async () => {
  await setupJwks();
  try {
    const env = cfEnv();
    assert.equal((await cfSession(env, await signJwt(KEY_A, claims()))).status, 200);
    jwks = { keys: [KEY_A.jwk, KEY_B.jwk] };
    // Кэш свежий, kid-b незнаком: перезапрос ограничен 30 с, поэтому сдвигаем часы через Date.now.
    const realNow = Date.now;
    Date.now = () => realNow() + 31_000;
    try {
      assert.equal((await cfSession(env, await signJwt(KEY_B, claims({ exp: now() + 600 })))).status, 200);
    } finally { Date.now = realNow; }
    assert.equal(jwksCalls.length, 2);
  } finally { restore(); }
});

test("cf access: empty JWKS answer keeps working keys; failures back off 30s", async () => {
  await setupJwks();
  try {
    const env = cfEnv();
    const t0 = Date.now();
    const jwt = await signJwt(KEY_A, claims({ exp: now() + 4 * 3600 }));   // still valid 2h later
    assert.equal((await verifyAccessJwt(jwt, env, t0)).ok, true);
    jwks = { keys: [] };                                   // Access answers with no usable key
    const later = t0 + 2 * 3600 * 1000;
    assert.equal((await verifyAccessJwt(jwt, env, later)).ok, true);
    const calls = jwksCalls.length;
    for (let i = 0; i < 5; i++) await verifyAccessJwt(jwt, env, later + 1000);
    assert.equal(jwksCalls.length, calls);                // no refetch per request while failing
  } finally { restore(); }
});

test("cf access: aud absent or exp absent is 401 (J9, J10)", async () => {
  await setupJwks();
  try {
    const env = cfEnv();
    const noAud = claims(); delete noAud.aud;
    const noExp = claims(); delete noExp.exp;
    for (const body of [noAud, noExp]) {
      const res = await cfSession(env, await signJwt(KEY_A, body));
      assert.equal(res.status, 401, JSON.stringify(Object.keys(body)));
    }
    const users = await env.DB.prepare("SELECT COUNT(*) AS n FROM users").first();
    assert.equal(users.n, 0);
  } finally { restore(); }
});

test("cf access: unknown kid within 30s of a fresh fetch does not refetch JWKS (J8)", async () => {
  await setupJwks();
  try {
    const env = cfEnv();
    const t0 = Date.now();
    assert.equal((await verifyAccessJwt(await signJwt(KEY_A, claims()), env, t0)).ok, true);
    assert.equal(jwksCalls.length, 1);
    jwks = { keys: [KEY_A.jwk, KEY_B.jwk] };
    const forB = await signJwt(KEY_B, claims());
    for (let i = 0; i < 5; i++) {
      const res = await verifyAccessJwt(forB, env, t0 + 1000 * (i + 1));
      assert.equal(res.ok, false);
      assert.equal(res.status, 401);
    }
    assert.equal(jwksCalls.length, 1);                    // a flood of unknown kids cannot hammer Access
    assert.equal((await verifyAccessJwt(forB, env, t0 + 31_000)).ok, true);
    assert.equal(jwksCalls.length, 2);
  } finally { restore(); }
});

test("cf access: keys that could not be refreshed for 24h are not trusted (N6)", async () => {
  await setupJwks();
  try {
    const env = cfEnv();
    const t0 = Date.now();
    const jwt = await signJwt(KEY_A, claims({ exp: now() + 30 * 3600 }));
    assert.equal((await verifyAccessJwt(jwt, env, t0)).ok, true);
    jwks = "down";
    assert.equal((await verifyAccessJwt(jwt, env, t0 + 23 * 3600 * 1000)).ok, true);   // ещё в пределах суток
    const old = await verifyAccessJwt(jwt, env, t0 + 25 * 3600 * 1000);
    assert.equal(old.ok, false);
    assert.equal(old.status, 503);
    jwks = { keys: [KEY_A.jwk] };                                                      // Access снова отвечает
    assert.equal((await verifyAccessJwt(jwt, env, t0 + 25 * 3600 * 1000 + 31_000)).ok, true);
  } finally { restore(); }
});

test("ACL-3391 isolated Access applications cannot exchange identities", async () => {
  const { readFileSync } = await import("node:fs");
  const { incumbent, stage } = JSON.parse(readFileSync(new URL("./staging-access.json", import.meta.url), "utf8"));
  const environment = p => cfEnv({
    CF_ACCESS_TEAM_DOMAIN: p.team, CF_ACCESS_AUD: p.aud, ALLOWED_EMAIL_DOMAINS: p.policy.domain,
  });
  const signed = (p, extra = {}) => signJwt(KEY_A, claims({
    iss: "https://" + p.team, aud: [p.aud], ...extra,
  }));
  await setupJwks();
  try {
    const old = environment(incumbent), candidate = environment(stage);
    const original = await signed(incumbent), next = await signed(stage);
    assert.equal((await cfSession(old, original)).status, 200);
    assert.equal((await cfSession(candidate, next)).status, 200);
    assert.equal((await cfSession(old, next)).status, 401);
    for (const override of [{ iss: "https://" + incumbent.team }, { aud: [incumbent.aud] }, { exp: now() - 120 }]) {
      assert.equal((await cfSession(candidate, await signed(stage, override))).status, 401);
    }
    assert.equal((await cfSession(candidate, await signed(stage, { email: "buyer@outside.invalid" }))).status, 403);
    assert.equal((await cfSession(old, original)).status, 200);
    for (const p of [incumbent, stage]) {
      assert.ok(jwksCalls.includes("https://" + p.team + "/cdn-cgi/access/certs"));
    }
  } finally { restore(); }
});
