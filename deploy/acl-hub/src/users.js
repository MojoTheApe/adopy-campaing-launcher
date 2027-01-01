// Юзеры и их аккаунты (ACL-2898): вход через Google, ключ юзера, «мои аккаунты», назначения админом.
// Токен Google нигде не хранится и не логируется: он живёт только внутри handleSession.
import { similarName } from "./account_names.js";
import { shareRows } from "./self_assign.js";
import { linksForPerson } from "./countries.js";
import { json } from "./respond.js";
import { bearer, isOwner, sameSecret, sha256hex } from "./auth.js";
import { verifyAccessJwt } from "./cf_access.js";
import { logAdd, logRemove } from "./assignment_log.js";

export const USER_TTL_S = 30 * 86400;
export const ROLES = ["admin", "team_lead", "buyer"];
// Поля строки назначения, которые можно писать. Всё остальное (в т.ч. proxy_*, tracking_link) — 400.
export const ROW_FIELDS = ["account_name", "ad_account_id", "page_id", "page_name", "country",
  "multilogin_instance", "folder_id", "profile_id"];

async function hmacHex(secret, text) {
  const key = await crypto.subtle.importKey("raw", new TextEncoder().encode(secret),
    { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(text));
  return [...new Uint8Array(sig)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

export async function makeUserKey(env, email, nowSec) {
  const exp = nowSec + USER_TTL_S;
  return { exp, key: `${email}.${exp}.${await hmacHex(env.USER_KEY_SECRET, `acl-hub-user:${email}.${exp}`)}` };
}

// Юзер по ключу из Bearer: подпись, срок, юзер есть и не отключён. Иначе null.
// Email может содержать точки, поэтому ключ разбирается справа: <email>.<exp>.<hmac>.
export async function userFromRequest(request, env, { allowDisabled = false } = {}) {
  const token = bearer(request);
  if (!token || !env.USER_KEY_SECRET) return null;
  const m = /^(.+)\.(\d{1,12})\.([0-9a-f]{64})$/.exec(token);
  if (!m || Number(m[2]) <= Math.floor(Date.now() / 1000)) return null;
  const expected = await hmacHex(env.USER_KEY_SECRET, `acl-hub-user:${m[1]}.${m[2]}`);
  if (!(await sameSecret(m[3], expected))) return null;
  const user = await env.DB.prepare("SELECT * FROM users WHERE email = ?").bind(m[1]).first();
  return user && (allowDisabled || !user.disabled) ? user : null;
}

// Кто зовёт: владелец (OWNER_KEY / cookie) — как админ; иначе юзер по ключу. { email, role, by } или null.
// by — что пишется в assigned_by / added_by.
export async function actorFrom(request, env) {
  if (await isOwner(request, env)) return { email: "owner", role: "admin", by: "owner" };
  const user = await userFromRequest(request, env);
  return user ? { email: user.email, role: user.role, by: user.email } : null;
}

// ACL-3242: единственная проверка «может ли actor читать и менять аккаунты targetEmail».
// admin — любого; team_lead — себя или активного (не отключённого) байера/тимлида из своего активного списка;
// buyer — только себя (там, где есть самообслуживание). Всё остальное — нет.
export async function canManage(env, actor, targetEmail) {
  const target = String(targetEmail ?? "").trim().toLowerCase();
  if (!actor || !target.includes("@")) return false;
  if (actor.role === "admin") return true;
  if (actor.role !== "team_lead" && actor.role !== "buyer") return false;
  if (target === String(actor.email).toLowerCase()) return true;
  if (actor.role !== "team_lead") return false;
  const row = await env.DB.prepare(
    "SELECT 1 AS ok FROM lead_watch w JOIN users u ON u.email = w.buyer_email "
    + "WHERE w.lead_email = ? AND w.buyer_email = ? AND w.removed_at IS NULL "
    + "AND u.disabled = 0 AND u.role IN ('buyer', 'team_lead')").bind(actor.email, target).first();
  return Boolean(row);
}

const domainOf = (email) => email.slice(email.lastIndexOf("@") + 1).toLowerCase();
const truthy = (v) => v === true || v === "true";

// Ключ юзера по уже проверенному email: юзер создаётся как buyer, отключённый не проходит.
async function issueUserKey(env, email, name) {
  const now = Math.floor(Date.now() / 1000);
  await env.DB.prepare("INSERT OR IGNORE INTO users (email, name, created_at) VALUES (?, ?, ?)")
    .bind(email, name ? String(name) : null, new Date(now * 1000).toISOString()).run();
  const user = await env.DB.prepare("SELECT * FROM users WHERE email = ?").bind(email).first();
  if (user.disabled) return json({ error: "user disabled" }, 403);
  const { key, exp } = await makeUserKey(env, email, now);
  return json({ key, email, role: user.role, expires_at: new Date(exp * 1000).toISOString() });
}

// ACL-3098: вход веб-шлюза. JWT Cloudflare Access хаб проверяет сам (подпись, iss, aud, срок), домен — по ALLOWED_EMAIL_DOMAINS.
async function handleAccessSession(env, jwt) {
  if (!env.USER_KEY_SECRET) return json({ error: "not configured" }, 503);
  const verdict = await verifyAccessJwt(jwt, env);
  if (!verdict.ok) return json({ error: verdict.error }, verdict.status);
  if (!allowedDomains(env).includes(domainOf(verdict.email))) return json({ error: "domain not allowed" }, 403);
  return issueUserKey(env, verdict.email, null);
}

// POST /v1/session {google_access_token} | {cf_access_jwt} -> {key, email, role, expires_at}
export async function handleSession(request, env) {
  let body = null;
  try { body = await request.json(); } catch (_) { /* пусто */ }
  if (body && typeof body === "object" && body.cf_access_jwt !== undefined) {
    const jwt = String(body.cf_access_jwt || "");
    if (!jwt) return json({ error: "cf_access_jwt required" }, 400);
    return handleAccessSession(env, jwt);
  }
  const token = String(body?.google_access_token || "");
  if (!token) return json({ error: "google_access_token required" }, 400);
  if (!env.USER_KEY_SECRET) return json({ error: "not configured" }, 503);
  let info;
  try {
    const resp = await fetch(`https://oauth2.googleapis.com/tokeninfo?access_token=${encodeURIComponent(token)}`,
      { headers: { "User-Agent": "acl-hub" } });
    if (resp.status >= 500) return json({ error: "google unavailable" }, 503);
    if (!resp.ok) return json({ error: "invalid token" }, 401);
    info = await resp.json();
  } catch (_) {
    return json({ error: "google unavailable" }, 503);
  }
  const email = String(info?.email || "").toLowerCase();
  const domains = allowedDomains(env);
  const client = env.GOOGLE_CLIENT_ID || "";
  if (!email.includes("@") || !truthy(info.email_verified)) return json({ error: "email not verified" }, 403);
  if (!domains.includes(domainOf(email))) return json({ error: "domain not allowed" }, 403);
  if (!client || (info.azp !== client && info.aud !== client)) return json({ error: "wrong client" }, 403);
  return issueUserKey(env, email, info.name);
}

// GET /v1/my-accounts: строки юзера, активные и снятые; ETag по содержимому.
export async function handleMyAccounts(request, env) {
  const user = await userFromRequest(request, env);
  if (!user) return json({ error: "unauthorized" }, 401);
  const { results } = await env.DB.prepare(
    "SELECT * FROM account_assignments WHERE user_email = ? ORDER BY account_name").bind(user.email).all();
  const body = JSON.stringify({ accounts: results });
  const etag = `"${(await sha256hex(body)).slice(0, 32)}"`;
  if (request.headers.get("If-None-Match") === etag) return new Response(null, { status: 304, headers: { etag } });
  return new Response(body, { headers: { "content-type": "application/json", etag } });
}

// ── ACL-3040: скрытия и привязки юзера (GET/POST /v1/my-settings) ──────────
export const SETTINGS_MAX_ROWS = 2000;
export const LINK_KINDS = ["country", "asset"];
const HIDDEN_FIELDS = ["account_name", "hidden"];
const LINK_FIELDS = ["account_name", "kind", "value", "removed"];
const NAME_MAX = 200;
const VALUE_MAX = 64;

// Проверка пачки настроек: { hidden, links } или { error }. Лишние поля (в т.ч. proxy_*, tracking_link) — ошибка.
function validSettings(body) {
  if (!body || typeof body !== "object" || Array.isArray(body)) return { error: "bad body" };
  for (const k of Object.keys(body)) if (k !== "hidden" && k !== "links") return { error: `unknown field: ${k}` };
  const hiddenIn = body.hidden === undefined ? [] : body.hidden;
  const linksIn = body.links === undefined ? [] : body.links;
  if (!Array.isArray(hiddenIn) || !Array.isArray(linksIn)) return { error: "hidden and links must be lists" };
  if (!hiddenIn.length && !linksIn.length) return { error: "nothing to write" };
  if (hiddenIn.length + linksIn.length > SETTINGS_MAX_ROWS) return { error: "too many rows" };
  const plain = (r) => r && typeof r === "object" && !Array.isArray(r);
  const hidden = [];
  for (const r of hiddenIn) {
    if (!plain(r)) return { error: "bad row" };
    for (const k of Object.keys(r)) if (!HIDDEN_FIELDS.includes(k)) return { error: `unknown field: ${k}` };
    const name = str(r.account_name);
    if (!name || name.length > NAME_MAX) return { error: "account_name required" };
    if (typeof r.hidden !== "boolean") return { error: "hidden must be true or false" };
    hidden.push({ name, hidden: r.hidden ? 1 : 0 });
  }
  const links = [];
  for (const r of linksIn) {
    if (!plain(r)) return { error: "bad row" };
    for (const k of Object.keys(r)) if (!LINK_FIELDS.includes(k)) return { error: `unknown field: ${k}` };
    const name = str(r.account_name);
    const value = str(r.value);
    if (!name || name.length > NAME_MAX) return { error: "account_name required" };
    if (!LINK_KINDS.includes(r.kind)) return { error: "kind must be country or asset" };
    if (!value || value.length > VALUE_MAX) return { error: "value required (up to 64 characters)" };
    if (r.removed !== undefined && typeof r.removed !== "boolean") return { error: "removed must be true or false" };
    links.push({ name, kind: r.kind, value, removed: r.removed === true });
  }
  return { hidden, links };
}

// GET /v1/my-settings: скрытия и привязки юзера, включая возвращённые и снятые; ETag по содержимому.
export async function handleMySettings(request, env) {
  const user = await userFromRequest(request, env);
  if (!user) return json({ error: "unauthorized" }, 401);
  const hidden = (await env.DB.prepare(
    "SELECT account_name, hidden, updated_at FROM user_hidden WHERE user_email = ? ORDER BY account_name")
    .bind(user.email).all()).results;
  const links = (await env.DB.prepare(
    "SELECT account_name, kind, value, removed_at, updated_at FROM user_links WHERE user_email = ? "
    + "ORDER BY account_name, kind, value").bind(user.email).all()).results;
  // ACL-3660: only this person's assignments decide what is sent about this person's countries.
  const assignments = (await env.DB.prepare(
    "SELECT account_name, country, assigned_at FROM account_assignments WHERE user_email = ? AND removed_at IS NULL "
    + "ORDER BY account_name").bind(user.email).all()).results;
  const body = JSON.stringify({ hidden, ...linksForPerson(links, assignments) });
  const etag = `"${(await sha256hex(body)).slice(0, 32)}"`;
  if (request.headers.get("If-None-Match") === etag) return new Response(null, { status: 304, headers: { etag } });
  return new Response(body, { headers: { "content-type": "application/json", etag } });
}

// POST /v1/my-settings {hidden:[{account_name,hidden}], links:[{account_name,kind,value,removed}]}.
// Повтор той же пачки безопасен; время записи ставит хаб, последняя запись выигрывает.
export async function handleMySettingsWrite(request, env) {
  const user = await userFromRequest(request, env);
  if (!user) return json({ error: "unauthorized" }, 401);
  let body = null;
  try { body = await request.json(); } catch (_) { return json({ error: "bad json" }, 400); }
  const v = validSettings(body);
  if (v.error) return json({ error: v.error }, 400);
  const nowIso = new Date().toISOString();
  const stmts = [
    ...v.hidden.map((r) => env.DB.prepare(
      "INSERT INTO user_hidden (user_email, account_name, hidden, updated_at) VALUES (?, ?, ?, ?) "
      + "ON CONFLICT (user_email, account_name) DO UPDATE SET hidden = excluded.hidden, updated_at = excluded.updated_at",
    ).bind(user.email, r.name, r.hidden, nowIso)),
    ...v.links.map((r) => env.DB.prepare(
      "INSERT INTO user_links (user_email, account_name, kind, value, updated_at, removed_at) VALUES (?, ?, ?, ?, ?, ?) "
      + "ON CONFLICT (user_email, account_name, kind, value) DO UPDATE SET "
      + "removed_at = excluded.removed_at, updated_at = excluded.updated_at",
    ).bind(user.email, r.name, r.kind, r.value, nowIso, r.removed ? nowIso : null)),
  ];
  await env.DB.batch(stmts);
  return json({ ok: true, hidden: v.hidden.length, links: v.links.length });
}

export const SEED_MAX_ROWS = 2000;

// POST /v1/my-accounts/seed {rows} (ACL-2901): первый вход юзера переносит его текущую карту с машины.
// Принимается, только пока у юзера нет ни одной строки назначений (в т.ч. снятых): после этого
// аккаунтами управляет админ. Поля — те же ROW_FIELDS, proxy_*/tracking_link дают 400.
export async function handleSeed(request, env) {
  const user = await userFromRequest(request, env);
  if (!user) return json({ error: "unauthorized" }, 401);
  let body = null;
  try { body = await request.json(); } catch (_) { return json({ error: "bad json" }, 400); }
  const v = validRows(body?.rows);
  if (v.error) return json({ error: v.error }, 400);
  if (v.rows.length > SEED_MAX_ROWS) return json({ error: "too many rows" }, 400);
  const has = await env.DB.prepare("SELECT 1 AS x FROM account_assignments WHERE user_email = ? LIMIT 1")
    .bind(user.email).first();
  if (has) return json({ error: "already has assignments" }, 409);
  const nowIso = new Date().toISOString();
  // Условие в каждой вставке: если админ успел назначить что-то между проверкой и вставкой,
  // сид не смешивается с его строками. Повтор того же сида (две машины разом) — DO NOTHING.
  const res = await env.DB.batch(v.rows.map((r) => env.DB.prepare(
    "INSERT INTO account_assignments (user_email, account_name, ad_account_id, page_id, page_name, country, "
    + "multilogin_instance, folder_id, profile_id, assigned_by, assigned_at, removed_at) "
    + "SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, 'seed', ?, NULL "
    + "WHERE NOT EXISTS (SELECT 1 FROM account_assignments WHERE user_email = ? AND assigned_by <> 'seed') "
    + "ON CONFLICT (user_email, account_name) DO NOTHING",
  ).bind(user.email, r.account_name, r.ad_account_id, r.page_id, r.page_name, r.country, r.multilogin_instance,
    r.folder_id, r.profile_id, nowIso, user.email)));
  return json({ ok: true, seeded: res.reduce((s, r) => s + r.meta.changes, 0) });
}

const allowedDomains = (env) => String(env.ALLOWED_EMAIL_DOMAINS || "").split(",")
  .map((d) => d.trim().toLowerCase()).filter(Boolean);

// GET /v1/library-access (ACL-2914): доступ к общей библиотеке (репозиторий и токен) для юзера ACL.
// Токен лежит только в секрете Worker `LIBRARY_TOKEN`: не в D1, не в логах, не в тексте ошибок.
// Нет/битый/просроченный ключ — 401; отключённый юзер или чужой домен — 403; секрет не задан — 503.
export async function handleLibraryAccess(request, env) {
  const user = await userFromRequest(request, env, { allowDisabled: true });
  if (!user) return json({ error: "unauthorized" }, 401);
  if (user.disabled || !allowedDomains(env).includes(domainOf(user.email))) return json({ error: "forbidden" }, 403);
  const token = String(env.LIBRARY_TOKEN || "").trim();
  const repo = String(env.LIBRARY_REPO || "").trim();
  if (!token || !repo) return json({ error: "not configured" }, 503);
  return new Response(JSON.stringify({ repo, token }),
    { headers: { "content-type": "application/json", "cache-control": "no-store" } });
}

// GET /api/users[?name=] (ACL-2919: name — точное совпадение без учёта регистра)
export async function listUsers(env, name = "") {
  const wanted = String(name || "").trim();
  const { results } = await env.DB.prepare(
    "SELECT u.email, u.name, u.role, u.created_at, u.disabled, "
    + "(SELECT count(*) FROM account_assignments a WHERE a.user_email = u.email AND a.removed_at IS NULL) AS active_accounts "
    + "FROM users u " + (wanted ? "WHERE u.name = ? COLLATE NOCASE " : "") + "ORDER BY u.email")
    .bind(...(wanted ? [wanted] : [])).all();
  return json({ users: results });
}

// GET /api/assignments?user_email= (ACL-2919): строки одного юзера, активные и снятые (у снятых removed_at),
// те же поля, что у /v1/my-accounts. Полей proxy_* и tracking_link в таблице нет.
async function listAssignments(env, url) {
  const email = String(url.searchParams.get("user_email") || "").trim().toLowerCase();
  if (!email.includes("@")) return json({ error: "user_email required" }, 400);
  const user = await env.DB.prepare("SELECT email, name FROM users WHERE email = ?").bind(email).first();
  if (!user) return json({ error: "unknown user" }, 404);
  const { results } = await env.DB.prepare(
    "SELECT * FROM account_assignments WHERE user_email = ? ORDER BY account_name").bind(email).all();
  return json({ user_email: user.email, name: user.name, accounts: results });
}

const str = (v) => (typeof v === "string" && v.trim() ? v.trim() : null);

// Проверка строк назначения: возвращает { rows } или { error }.
export function validRows(rows) {
  if (!Array.isArray(rows) || !rows.length) return { error: "rows required" };
  const out = [];
  for (const r of rows) {
    if (!r || typeof r !== "object" || Array.isArray(r)) return { error: "bad row" };
    for (const k of Object.keys(r)) if (!ROW_FIELDS.includes(k)) return { error: `unknown field: ${k}` };
    if (!str(r.account_name)) return { error: "account_name required" };
    out.push(Object.fromEntries(ROW_FIELDS.map((k) => [k, str(r[k])])));
  }
  return { rows: out };
}

// ACL-3247 (O1): аккаунты из names, активные у кого-то кроме email. Имя держателя (now_at) — только если actor
// может им управлять (canManage, один запрос на держателя), иначе ни имени, ни почты: чужой байер не раскрывается.
async function takenElsewhere(env, actor, email, names) {
  const { results } = await env.DB.prepare(
    "SELECT a.account_name, a.user_email, u.name FROM account_assignments a LEFT JOIN users u ON u.email = a.user_email "
    + "WHERE a.removed_at IS NULL AND a.user_email <> ? "
    + "ORDER BY a.account_name COLLATE NOCASE, a.assigned_at DESC").bind(email).all();
  // SQLite NOCASE folds ASCII only; match Unicode names in code, as self-add does.
  const wanted = new Set(names.map(n => n.toLowerCase()));
  const first = new Map();
  for (const r of results) {
    const key = r.account_name.toLowerCase();
    if (wanted.has(key) && !first.has(key)) first.set(key, r);
  }
  const may = new Map();
  const out = [];
  for (const r of first.values()) {
    if (!may.has(r.user_email)) may.set(r.user_email, await canManage(env, actor, r.user_email));
    out.push(may.get(r.user_email) ? { account_name: r.account_name, now_at: r.name || r.user_email }
      : { account_name: r.account_name });
  }
  return out;
}
const takenReply = (taken) => json({ error: "taken", ...taken[0], taken }, 409);

// Первая команда batch: если хоть один аккаунт запроса уже активен у другого юзера, json('taken') падает
// (это не JSON) и D1 откатывает весь batch — не пишутся ни юзер, ни одна строка. В SQL без триггеров RAISE нет,
// поэтому ошибка вызывается так. Список имён передаётся один раз, а не в каждую строку.
const TAKEN_GUARD = "SELECT CASE WHEN EXISTS (SELECT 1 FROM account_assignments WHERE removed_at IS NULL "
  + "AND user_email <> ? AND account_name IN (SELECT value FROM json_each(?))) THEN json('taken') END AS guard";

// POST /api/assignments {user_email, rows}. Неизвестного юзера создаём покупателем (buyer): админ может
// назначить аккаунты раньше, чем человек первый раз войдёт.
// ACL-2919: необязательное user_name попадает в users.name только пока имя пусто (имя из Google не перезаписывается);
// нового юзера создаём, только если домен его почты разрешён (как при входе).
// ACL-3247: аккаунт, активный у другого юзера, не назначается (и админом тоже) — 409 taken, ничего не пишется;
// переносить — через /api/assignments/transfer. Сбой D1 — 503 и строка в лог, не 400.
async function assign(env, admin, body) {
  const email = String(body?.user_email || "").trim().toLowerCase();
  if (!email.includes("@")) return json({ error: "user_email required" }, 400);
  const rawName = body?.user_name;
  const name = rawName === undefined || rawName === null ? null : str(rawName);
  if (rawName !== undefined && rawName !== null && (!name || name.length > 120)) return json({ error: "bad user_name" }, 400);
  const v = validRows(body.rows);
  if (v.error) return json({ error: v.error }, 400);
  const list = v.rows.map((r) => r.account_name);
  if (body.share !== undefined && typeof body.share !== "boolean") return json({ error: "bad share" }, 400);
  const share = body.share === true;      // ACL-3498: Web gives the account to one more person, nobody loses it
  try {
    const existing = await env.DB.prepare("SELECT email FROM users WHERE email = ?").bind(email).first();
    if (!existing && !allowedDomains(env).includes(domainOf(email))) return json({ error: "domain not allowed" }, 400);
    const sharing = share ? await shareRows(env, email, v.rows, true) : null;
    if (share) v.rows = sharing.list.map((s) => s.row);
    const conflicts = share ? sharing.list.filter((s) => s.conflict) : [];
    if (conflicts.length) return takenReply(await Promise.all(conflicts.map(async ({ row, conflict }) => ({ account_name: row.account_name,
      ...(conflict.account_name.toLowerCase() === row.account_name.toLowerCase() && await canManage(env, admin, conflict.user_email)
        ? { now_at: conflict.holder || conflict.user_email } : {}) }))));
    const taken = share ? [] : await takenElsewhere(env, admin, email, list);
    if (taken.length) return takenReply(taken);
    // ACL-3720: a new account may not differ from an existing one only by spaces; stored rows are not new.
    const { results: stored } = await env.DB.prepare(
      "SELECT account_name, user_email, removed_at FROM account_assignments").all();
    const active = stored.filter((o) => !o.removed_at).map((o) => o.account_name);
    const own = new Set(stored.filter((o) => o.user_email === email).map((o) => o.account_name.toLowerCase()));
    for (const [i, account] of list.entries()) {
      // Web giving the account to one more person (`isShared`) adds no new account: only their own names count then.
      const names = share && sharing.list[i].isShared
        ? stored.filter((o) => !o.removed_at && o.user_email === email).map((o) => o.account_name) : active;
      const twin = own.has(account.toLowerCase()) ? null : similarName(account, [...names, ...list.slice(0, i)]);
      if (twin !== null) {
        return json({ error: `an account named "${twin}" already exists; a new name cannot differ from it only by spaces` }, 409);
      }
    }
    const nowIso = new Date().toISOString();
    const stmts = [share ? sharing.guard : env.DB.prepare(TAKEN_GUARD).bind(email, JSON.stringify(list)),
      env.DB.prepare("INSERT OR IGNORE INTO users (email, name, created_at) VALUES (?, ?, ?)").bind(email, name, nowIso)];
    if (name) {
      stmts.push(env.DB.prepare("UPDATE users SET name = ? WHERE email = ? AND (name IS NULL OR name = '')").bind(name, email));
    }
    for (const r of v.rows) {
      // ACL-3249: строка журнала перед записью — только если у юзера эта строка ещё не активна.
      stmts.push(logAdd(env, nowIso, admin.by, email, r.account_name));
      stmts.push(env.DB.prepare(
        "INSERT INTO account_assignments (user_email, account_name, ad_account_id, page_id, page_name, country, "
        + "multilogin_instance, folder_id, profile_id, assigned_by, assigned_at, removed_at) "
        + "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL) "
        + "ON CONFLICT (user_email, account_name) DO UPDATE SET ad_account_id = excluded.ad_account_id, "
        + "page_id = excluded.page_id, page_name = excluded.page_name, country = excluded.country, "
        + "multilogin_instance = excluded.multilogin_instance, folder_id = excluded.folder_id, "
        + "profile_id = excluded.profile_id, assigned_by = excluded.assigned_by, "
        + "assigned_at = excluded.assigned_at, removed_at = NULL",
      ).bind(email, r.account_name, r.ad_account_id, r.page_id, r.page_name, r.country, r.multilogin_instance,
        r.folder_id, r.profile_id, admin.by, nowIso));
    }
    try {
      await env.DB.batch(stmts);
    } catch (err) {
      // Сработал TAKEN_GUARD (аккаунт у другого юзера, в том числе занятый параллельным запросом) — всё откатилось.
      if (share) {
        if (/malformed JSON/i.test(String(err?.message))) return json({ error: "changed; try again" }, 503);
        throw err;
      }
      const late = await takenElsewhere(env, admin, email, list);
      if (late.length) return takenReply(late);
      if (/malformed JSON/i.test(String(err?.message))) return takenReply(list.map((n) => ({ account_name: n })));
      throw err;
    }
    return json({ ok: true, assigned: v.rows.length, created: !existing });
  } catch (err) {
    console.error(`assign ${email} by ${admin.by}: ${err?.message || err}`);
    return json({ error: "unavailable" }, 503);
  }
}

// POST /api/assignments/remove {user_email, account_names}: мягкое снятие, строки не удаляются.
// ACL-3249: перед каждым снятием — строка журнала remove (только если строка активна), в том же batch.
async function removeAssignments(env, actor, body) {
  const email = String(body?.user_email || "").trim().toLowerCase();
  const names = body?.account_names;
  if (!email || !Array.isArray(names) || !names.length || names.some((n) => !str(n))) {
    return json({ error: "user_email and account_names required" }, 400);
  }
  const nowIso = new Date().toISOString();
  let res;
  try {
    res = await env.DB.batch(names.flatMap((n) => [logRemove(env, nowIso, actor.by, email, n.trim()),
      env.DB.prepare(
        "UPDATE account_assignments SET removed_at = ? WHERE user_email = ? AND account_name = ? AND removed_at IS NULL")
        .bind(nowIso, email, n.trim())]));
  } catch (err) {
    // Сбой D1 — не «плохой запрос»: 503 и строка в лог, как у assign (раньше общий catch отвечал 400).
    console.error(`remove ${email} by ${actor.by}: ${err?.message || err}`);
    return json({ error: "unavailable" }, 503);
  }
  return json({ ok: true, removed: res.reduce((s, r, i) => s + (i % 2 ? r.meta.changes : 0), 0) });
}

// POST /api/users/role {email, role}: OWNER_KEY (так задаётся первый админ) или админ (ACL-3242).
async function setRole(env, actor, body) {
  const email = String(body?.email || "").trim().toLowerCase();
  if (!email.includes("@") || !ROLES.includes(body?.role)) {
    return json({ error: `email and role (${ROLES.join("|")}) required` }, 400);
  }
  const serviceOwner = actor.email === "owner";
  const allowed = serviceOwner ? "1" : "EXISTS (SELECT 1 FROM users WHERE email = ? AND role = 'admin' AND disabled = 0)";
  const scope = serviceOwner ? [] : [actor.email];
  const [authority, target] = await env.DB.batch([
    env.DB.prepare("SELECT CASE WHEN " + allowed + " THEN 1 ELSE 0 END AS allowed").bind(...scope),
    env.DB.prepare("SELECT email FROM users WHERE email = ?").bind(email),
    env.DB.prepare("INSERT INTO team_audit (at, actor_email, action, user_email, old_value, new_value) "
      + "SELECT ?, ?, 'role_change', email, role, ? FROM users WHERE email = ? AND role <> ? AND " + allowed)
      .bind(new Date().toISOString(), actor.by, body.role, email, body.role, ...scope),
    env.DB.prepare("UPDATE users SET role = ? WHERE email = ? AND role <> ? AND " + allowed)
      .bind(body.role, email, body.role, ...scope),
  ]);
  if (!authority.results[0].allowed) return json({ error: "forbidden" }, 403);
  if (!target.results.length) return json({ error: "unknown user" }, 404);
  return json({ ok: true });
}

// Маршруты /api/users*, /api/assignments*. null — путь не наш.
// admin — админ или владелец. manage (ACL-3242) — ещё и тимлид, но только для цели, которую пропускает canManage;
// чужая цель — 403 not_on_your_list (приложение по нему перечитывает список). Байер — 403 forbidden.
export async function handleUserApi(request, env, url) {
  const method = request.method;
  const need = { "GET /api/users": "admin", "GET /api/assignments": "manage", "POST /api/assignments": "manage",
    "POST /api/assignments/remove": "manage", "POST /api/users/role": "admin" }[`${method} ${url.pathname}`];
  if (!need) return null;
  const actor = await actorFrom(request, env);
  if (!actor) return json({ error: "unauthorized" }, 401);
  const lead = need === "manage" && actor.role === "team_lead";
  if (actor.role !== "admin" && !lead) return json({ error: "forbidden" }, 403);
  try {
    let body = null;
    if (method === "POST") {
      try { body = await request.json(); } catch (_) { return json({ error: "bad json" }, 400); }
    }
    if (lead) {
      const target = String((method === "GET" ? url.searchParams.get("user_email") : body?.user_email) ?? "")
        .trim().toLowerCase();
      if (!target.includes("@")) return json({ error: "user_email required" }, 400);
      // Сбой D1 в проверке — не «плохой запрос»: 503 и строка в лог (кто и на кого), чтобы отличать от 400.
      let allowed = false;
      try { allowed = await canManage(env, actor, target); } catch (err) {
        console.error(`canManage ${actor.email} -> ${target}: ${err?.message || err}`);
        return json({ error: "unavailable" }, 503);
      }
      if (!allowed) return json({ error: "not_on_your_list" }, 403);
    }
    if (method === "GET") {
      return url.pathname === "/api/assignments" ? await listAssignments(env, url)
        : await listUsers(env, url.searchParams.get("name"));
    }
    if (url.pathname === "/api/assignments") return await assign(env, actor, body);
    if (url.pathname === "/api/assignments/remove") return await removeAssignments(env, actor, body);
    return await setRole(env, actor, body);
  } catch (err) {
    console.error(`user API ${method} ${url.pathname} by ${actor.by}: ${err?.message || err}`);
    return json({ error: "unavailable" }, 503);
  }
}
