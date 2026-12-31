// ACL-3250 (иерархия T5): что тимлид видит о своих байерах — одним вызовом, чтобы ACL тимлида
// никогда не писал чужие аккаунты в свою карту.
// GET /v1/team/overview?from=&to= — байеры из списка тимлида (админ: ?lead_email=), их аккаунты по странам
//   и счётчики по снимкам T10 (account_snapshots) за период; без периода — сегодня (UTC).
// GET /v1/team/accounts?user_email=&from=&to= — один байер в той же форме (обновить после записи).
// GET /v1/team/campaigns?user_email=&days= — последний run на (аккаунт, кампания) по активным аккаунтам байера.
// Права — canManage (users.js). Наружу не уходят proxy_*, tracking_link, кто записал снимок и валюта.
import { json } from "./respond.js";
import { sha256hex } from "./auth.js";
import { actorFrom, canManage } from "./users.js";
import { countriesOf } from "./countries.js";

export const MAX_RANGE_DAYS = 120;          // столько хранятся снимки (snapshots.js RETENTION_DAYS)
export const CAMPAIGN_DAYS = 14;
export const CAMPAIGN_DAYS_MAX = 90;
export const CAMPAIGNS_MAX = 500;
const STATES = ["active", "issue", "dead", "new", "unknown"];
const NO_COUNTRY = "--";
const DAY_RE = /^\d{4}-\d{2}-\d{2}$/;
const DAY_MS = 86400000;

const normEmail = (v) => String(v ?? "").trim().toLowerCase();
const lower = (v) => String(v).toLowerCase();
const money = (v) => Math.round(v * 100) / 100;
const byName = (a, b) => (a < b ? -1 : a > b ? 1 : 0);

function validDay(s) {
  if (!DAY_RE.test(s)) return false;
  const d = new Date(`${s}T00:00:00Z`);
  return !Number.isNaN(d.getTime()) && d.toISOString().slice(0, 10) === s;
}

// Период Home: оба конца или ни одного (тогда сегодня по UTC). ACL шлёт свой период Home в своих днях: снимки
// пишутся по местному дню машины, и UTC-«сегодня» в часы после местной полуночи ещё вчерашнее. { from, to } или { error }.
export function parseRange(url, nowMs = Date.now()) {
  const from = url.searchParams.get("from");
  const to = url.searchParams.get("to");
  if (from === null && to === null) {
    const today = new Date(nowMs).toISOString().slice(0, 10);
    return { from: today, to: today };
  }
  if (from === null || to === null) return { error: "from and to go together" };
  if (!validDay(from) || !validDay(to)) return { error: "from and to must be YYYY-MM-DD" };
  if (from > to) return { error: "from after to" };
  if ((Date.parse(`${to}T00:00:00Z`) - Date.parse(`${from}T00:00:00Z`)) / DAY_MS >= MAX_RANGE_DAYS) {
    return { error: `range longer than ${MAX_RANGE_DAYS} days` };
  }
  return { from, to };
}

// Сбой D1: JSON 503 и строка в лог (как watch.js), а не страница ошибки Cloudflare.
const guarded = (op, fn) => async (request, env, url) => {
  try { return await fn(request, env, url); } catch (err) {
    console.error(`${op} ${request.method}: ${err?.message || err}`);
    return json({ error: "unavailable" }, 503);
  }
};

// Тимлид или админ (владелец — как админ). { actor } или { res }.
async function leadOrAdmin(request, env) {
  const actor = await actorFrom(request, env);
  if (!actor) return { res: json({ error: "unauthorized" }, 401) };
  if (actor.role !== "admin" && actor.role !== "team_lead") return { res: json({ error: "forbidden" }, 403) };
  return { actor };
}

// Байер для одноюзерных маршрутов: тот, кем actor может управлять, существующий, не отключённый, buyer/team_lead.
// Иначе 403 not_on_your_list (и для админа: отключённого байера тимлид тоже не видит).
async function targetBuyer(env, actor, url) {
  const email = normEmail(url.searchParams.get("user_email"));
  if (!email.includes("@")) return { res: json({ error: "user_email required" }, 400) };
  const user = await env.DB.prepare(
    "SELECT email, name FROM users WHERE email = ? AND disabled = 0 AND role IN ('buyer', 'team_lead')").bind(email).first();
  if (!user || !(await canManage(env, actor, email))) return { res: json({ error: "not_on_your_list" }, 403) };
  return { user };
}

// Список тимлида: активные строки lead_watch, байер не отключён и buyer/team_lead — то же условие, что в canManage.
async function watchedBuyers(env, leadEmail) {
  const { results } = await env.DB.prepare(
    "SELECT u.email AS email, u.name AS name FROM lead_watch w JOIN users u ON u.email = w.buyer_email "
    + "WHERE w.lead_email = ? AND w.removed_at IS NULL AND u.disabled = 0 AND u.role IN ('buyer', 'team_lead')")
    .bind(leadEmail).all();
  return results;
}

async function buyerCard(u) {
  const name = (u.name && String(u.name).trim()) || u.email;
  return { email: u.email, name, initial: (Array.from(name)[0] || "?").toUpperCase(),
    color_key: (await sha256hex(lower(u.email))).slice(0, 8) };
}

const emptyCounters = () => ({ accounts: 0, active: 0, issue: 0, dead: 0, new: 0, unknown: 0, spend: 0, leads: 0, ftd: 0 });
function addTo(c, a) {
  c.accounts += 1;
  c[STATES.includes(a.state) ? a.state : "unknown"] += 1;
  c.spend = money(c.spend + a.spend);
  c.leads += a.leads;
  c.ftd += a.ftd;
}

// Тело overview для набора байеров (users-строки {email, name}).
async function overviewBody(env, users, range) {
  const buyers = (await Promise.all(users.map(buyerCard)))
    .sort((a, b) => byName(lower(a.name), lower(b.name)) || byName(a.email, b.email));
  const countries = {};
  if (buyers.length) {
    const list = JSON.stringify(buyers.map((b) => b.email));
    const IN_LIST = "IN (SELECT value FROM json_each(?))";
    const ACTIVE = `SELECT account_name FROM account_assignments WHERE removed_at IS NULL AND user_email ${IN_LIST}`;
    const [accounts, links, sums, latest] = await Promise.all([
      env.DB.prepare(
        "SELECT a.user_email, a.account_name, a.ad_account_id, a.profile_id, a.folder_id, a.multilogin_instance, a.country, "
        + "a.assigned_at "
        + `FROM account_assignments a WHERE a.removed_at IS NULL AND a.user_email ${IN_LIST} `
        + "AND NOT EXISTS (SELECT 1 FROM user_hidden h WHERE h.user_email = a.user_email "
        + "AND h.account_name = a.account_name AND h.hidden = 1)").bind(list).all(),
      env.DB.prepare(
        `SELECT user_email, account_name, value, removed_at FROM user_links WHERE kind = 'country' AND user_email ${IN_LIST}`)
        .bind(list).all(),
      // Цифры — сумма за период; NULL (дня без цифр) не считается.
      env.DB.prepare(
        "SELECT account_name, SUM(COALESCE(spend, 0)) AS spend, SUM(COALESCE(leads, 0)) AS leads, SUM(COALESCE(ftd, 0)) AS ftd "
        + `FROM account_snapshots WHERE day >= ? AND day <= ? AND account_name IN (${ACTIVE}) GROUP BY account_name`)
        .bind(range.from, range.to, list).all(),
      // Состояние — последний снимок не позже конца периода (может быть и раньше его начала: статус «на сейчас»).
      env.DB.prepare(
        "SELECT s.account_name, s.state, s.state_reason, s.at FROM account_snapshots s "
        + `WHERE s.account_name IN (${ACTIVE}) AND s.day = (SELECT MAX(t.day) FROM account_snapshots t `
        + "WHERE t.account_name = s.account_name AND t.day <= ?)").bind(list, range.to).all(),
    ]);
    const sumOf = new Map(sums.results.map((r) => [lower(r.account_name), r]));
    const lastOf = new Map(latest.results.map((r) => [lower(r.account_name), r]));
    const linksOf = new Map();
    for (const l of links.results) {
      const k = `${l.user_email}\n${lower(l.account_name)}`;
      if (!linksOf.has(k)) linksOf.set(k, []);
      linksOf.get(k).push(l);
    }
    // country → buyer → [account]
    const grouped = new Map();
    for (const a of accounts.results) {
      const key = lower(a.account_name);
      const s = sumOf.get(key);
      const last = lastOf.get(key);
      const row = { account_name: a.account_name, ad_account_id: a.ad_account_id ?? null, profile_id: a.profile_id ?? null,
        folder_id: a.folder_id ?? null, multilogin_instance: a.multilogin_instance ?? null,
        state: last ? last.state : "unknown", state_reason: last ? last.state_reason ?? null : null,
        spend: s ? money(Number(s.spend) || 0) : 0, leads: s ? Number(s.leads) || 0 : 0, ftd: s ? Number(s.ftd) || 0 : 0,
        snapshot_at: last ? last.at : null };
      const ccs = new Set();
      for (const v of countriesOf(a, linksOf.get(`${a.user_email}\n${key}`) || [])) {
        const cc = String(v ?? "").trim().toUpperCase();
        if (cc) ccs.add(cc);
      }
      if (!ccs.size) ccs.add(NO_COUNTRY);
      for (const cc of ccs) {
        if (!grouped.has(cc)) grouped.set(cc, new Map());
        const byBuyer = grouped.get(cc);
        if (!byBuyer.has(a.user_email)) byBuyer.set(a.user_email, []);
        byBuyer.get(a.user_email).push(row);
      }
    }
    const ccOrder = [...grouped.keys()].sort((a, b) => (a === NO_COUNTRY) - (b === NO_COUNTRY) || byName(a, b));
    for (const cc of ccOrder) {
      const byBuyer = grouped.get(cc);
      const totals = emptyCounters();
      const list2 = [];
      for (const b of buyers) {
        const rows = byBuyer.get(b.email);
        if (!rows) continue;
        rows.sort((x, y) => byName(lower(x.account_name), lower(y.account_name)) || byName(x.account_name, y.account_name));
        const counters = emptyCounters();
        for (const r of rows) { addTo(counters, r); addTo(totals, r); }
        list2.push({ buyer_email: b.email, counters, accounts: rows });
      }
      countries[cc] = { totals, buyers: list2 };
    }
  }
  return { range: { from: range.from, to: range.to }, buyers, countries };
}

async function withEtag(request, obj) {
  const body = JSON.stringify(obj);
  const etag = `"${(await sha256hex(body)).slice(0, 32)}"`;
  if (request.headers.get("If-None-Match") === etag) return new Response(null, { status: 304, headers: { etag } });
  return new Response(body, { headers: { "content-type": "application/json", "cache-control": "private, no-cache", etag } });
}

// GET /v1/team/overview — тимлид: свой список (lead_email в запросе не читается); админ: ?lead_email= обязателен.
export const handleTeamOverview = guarded("team/overview", async (request, env, url) => {
  const { actor, res } = await leadOrAdmin(request, env);
  if (res) return res;
  let lead = actor.email;
  if (actor.role === "admin") {
    lead = normEmail(url.searchParams.get("lead_email"));
    if (!lead.includes("@")) return json({ error: "lead_email required" }, 400);
    if (!(await env.DB.prepare("SELECT 1 AS ok FROM users WHERE email = ?").bind(lead).first())) {
      return json({ error: "unknown user" }, 404);
    }
  }
  const range = parseRange(url);
  if (range.error) return json({ error: range.error }, 400);
  return withEtag(request, await overviewBody(env, await watchedBuyers(env, lead), range));
});

// GET /v1/team/accounts?user_email= — один байер в форме overview.
export const handleTeamAccounts = guarded("team/accounts", async (request, env, url) => {
  const { actor, res } = await leadOrAdmin(request, env);
  if (res) return res;
  const t = await targetBuyer(env, actor, url);
  if (t.res) return t.res;
  const range = parseRange(url);
  if (range.error) return json({ error: range.error }, 400);
  return withEtag(request, await overviewBody(env, [t.user], range));
});

// GET /v1/team/campaigns?user_email=&days= — последний run на (аккаунт, кампания), имя аккаунта без регистра,
// только активные и не скрытые аккаунты байера; days 1..90, по умолчанию 14.
export const handleTeamCampaigns = guarded("team/campaigns", async (request, env, url) => {
  const { actor, res } = await leadOrAdmin(request, env);
  if (res) return res;
  const t = await targetBuyer(env, actor, url);
  if (t.res) return t.res;
  const raw = url.searchParams.get("days");
  const days = raw === null ? CAMPAIGN_DAYS : /^\d{1,3}$/.test(raw) ? Number(raw) : NaN;
  if (!(days >= 1 && days <= CAMPAIGN_DAYS_MAX)) return json({ error: `days must be 1..${CAMPAIGN_DAYS_MAX}` }, 400);
  const since = new Date(Date.now() - days * DAY_MS).toISOString();
  const { results } = await env.DB.prepare(
    "SELECT a.account_name AS account_name, r.campaign, r.campaign_id, r.outcome, r.finished_at, r.country, "
    + "r.daily_budget, r.n_ads, r.published_as FROM runs r JOIN account_assignments a ON a.account_name = r.account "
    + "WHERE a.user_email = ? AND a.removed_at IS NULL AND r.campaign IS NOT NULL AND r.finished_at >= ? "
    + "AND NOT EXISTS (SELECT 1 FROM user_hidden h WHERE h.user_email = a.user_email "
    + "AND h.account_name = a.account_name AND h.hidden = 1) "
    + "ORDER BY r.finished_at DESC, r.run_id").bind(t.user.email, since).all();
  const seen = new Set();
  const campaigns = [];
  let truncated = false;
  for (const r of results) {
    const k = `${lower(r.account_name)}\n${r.campaign}`;
    if (seen.has(k)) continue;
    if (campaigns.length >= CAMPAIGNS_MAX) { truncated = true; break; }
    seen.add(k);
    campaigns.push(r);
  }
  return json({ user_email: t.user.email, days, truncated, campaigns });
});
