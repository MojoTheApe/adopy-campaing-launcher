// «Best builds», часть 2 (ACL-3534): GET /v1/build-history - состав кампаний одной страны одним ограниченным чтением.
//
// records - записи ACL-3532; specs - кампании, у которых записи нет: план из события publish.spec и файлы из publish.stats.
// Читает любой активный вошедший юзер, кампании всех байеров. Наружу идут только поля из списков ниже: ссылки в них нет,
// а ссылка внутри текста теряет путь (cutLinks). Миграции не нужно: runs_finished, events_job и idx_build_records_*.
//
// ACL-3653: с параметром cursor (в первом запросе пустым) история читается частями, пока next не станет null. Каждая
// часть - следующая по порядку, того же объёма. Части одного чтения видят записи такими, какими их застала первая:
// новая запись той же кампании иначе убрала бы из следующих частей старую, а сама была бы уже выше прочитанного.
import { json } from "./respond.js";
import { userFromRequest } from "./users.js";
import { isMeta, noBetter } from "./build_rank.js";
import { cutLinks, PATTERNS } from "./build_fields.js";

export const MAX_ROWS = 600;              // на каждый вид, новые первыми
export const MAX_CHARS = 8_000_000;       // сумма документов каждого вида; дальше truncated
const MAX_COUNTRIES = 4;                  // имя и код одной страны
const DAY = 86400000;
const reply = (obj, status = 200) => json(obj, status, { "cache-control": "no-store" });

const T = "text";
const some = (names) => Object.fromEntries(names.split(" ").map((k) => [k, T]));
const PLACEMENTS = { mode: T, facebook_positions: [T], instagram_positions: [T] };
const SCHEDULE = [{ days: [T], ...some("start_minute end_minute timezone_type") }];
const AUDIENCE = { ...some("index name destination age_min age_max gender os os_min device start_time end_time"),
  languages: [T], interest_groups: [[T]], placements: PLACEMENTS, schedule: SCHEDULE };
const FORM_TEMPLATE = some("id name");
// Поля карточки проверены при записи (build_fields.js: FORM), новых там быть не может.
const ANY = "any";
export const RECORD = {
  ...some("build_id published_at account_name ad_account_id country asset partial source read_at"), omitted_fields: [T],
  missing_fields: [T],
  campaign: { ...some("id name base_name builder_name bid_strategy target_cpa"), budget: some("level type amount currency") },
  // ACL-3691: из sent наружу идёт только ставка (в младших единицах валюты), остальные поля Meta остаются в Hub.
  ad_sets: [{ ...AUDIENCE, ...some("id page_id pixel_id language"), sent: some("bid_amount"), ads: [{
    ...some("id index name kind file file_ref file_md5 button"), primary_texts: [T], headlines: [T], descriptions: [T],
  }] }],
  form: { fields: ANY, shown: ANY, hint: T, hints: [T], ads: T },
};
export const SPEC = {
  ...some("campaign_name daily_budget lifetime_budget budget_type country language currency bid_strategy target_cpa"),
  adsets: [AUDIENCE],
  ads: [{ ...some("index name kind title body description cta vertical"), titles: [T], bodies: [T], descriptions: [T],
    form_template: FORM_TEMPLATE }],
};

const isObject = (v) => !!v && typeof v === "object" && !Array.isArray(v);

// Сайт кампании узнаём в тексте и без http, с любым окончанием, портом и закодированными знаками: остаётся только он сам.
const { COLON, BREAK } = PATTERNS;
function siteOnly(text, site) {
  const host = site.trim().replace(/:\d+$/, "");
  if (!/^[^\s\\/?#%:@"<>]{4,253}$/.test(host)) return text;
  const name = host.replace(/[.*+?^${}()|[\]]/g, "\\$&");
  return text.replace(new RegExp(`(${name})(?:${COLON}[0-9]{1,5})?${BREAK}[^\\s"<>]*`, "gi"), "$1");
}

// Только поля из списка; значение другого вида, чем в списке, не проходит.
export function pick(value, spec, site = "") {
  if (value === null || value === undefined) return null;
  if (Array.isArray(spec)) return Array.isArray(value) ? value.map((v) => pick(v, spec[0], site)) : null;
  if (spec === ANY) return isObject(value) ? Object.fromEntries(Object.entries(value).map(([k, v]) => [k, pick(v, T)])) : null;
  if (spec === T) return typeof value === "string" ? siteOnly(cutLinks(value), site) : typeof value === "object" ? null : value;
  if (!isObject(value)) return null;
  const out = {};
  for (const [k, kind] of Object.entries(spec)) if (Object.hasOwn(value, k)) out[k] = pick(value[k], kind, site);
  return out;
}

const specOf = (event) => {
  const spec = parse(event?.payload || "");
  return pick(spec, SPEC, typeof spec?.link?.domain === "string" ? spec.link.domain : "");
};
const parse = (s) => { try { const v = JSON.parse(s); return isObject(v) ? v : null; } catch (_) { return null; } };
const day = (v) => {
  const ms = /^\d{4}-\d{2}-\d{2}$/.test(v) ? Date.parse(`${v}T00:00:00Z`) : NaN;
  return Number.isFinite(ms) && new Date(ms).toISOString().slice(0, 10) === v ? ms : null;
};

const earliest = (a, b) => (b && Date.parse(b) < Date.parse(a) ? b : a);

function media(raw) {
  const found = parse(raw || "");
  const out = {};
  for (const [index, m] of Object.entries(isObject(found?.ad_media) ? found.ad_media : {})) {
    if (/^\d{1,4}$/.test(index) && isObject(m)) out[index] = pick(m, { ad_id: T, file_md5: T });
  }
  return out;
}

// Пусто - имя с номером копии неизвестно: клиент такую кампанию со статистикой не сопоставляет.
const publishedAs = (event) => { const v = parse(event?.payload || "")?.published_as; return typeof v === "string" ? v : ""; };

// Строки до предела по объёму: одна большая страна не отдаёт сотню мегабайт. least - столько строк при любом размере.
function within(rows, size, least = 0) {
  let sum = 0;
  let n = 0;
  while (n < rows.length && n < MAX_ROWS && (sum += rows[n][size]) <= MAX_CHARS) n++;
  return rows.slice(0, Math.max(n, least));
}

// Место, где кончилась прошлая часть: "<последняя запись снимка>|<время>|<build_id>|<время>|<строка runs>"; время "" -
// с начала, "-" - этот вид прочитан. Имён кампаний в нём нет: адрес запроса попадает в журналы. null - строка не та.
const DONE = "-";
function placeOf(cursor) {
  if (cursor === "") return { seen: null, record: ["", ""], run: ["", 0] };
  const [seen, at, id, runAt, row, ...rest] = cursor.split("|");
  if (rest.length || !/^\d{1,15}$/.test(seen) || !/^\d{1,15}$/.test(row || "") || cursor.length > 200) return null;
  return { seen: Number(seen), record: [at, id], run: [runAt, Number(row)] };
}

export async function handleBuildHistory(request, env, url) {
  const user = await userFromRequest(request, env);
  if (!user) return reply({ error: "unauthorized" }, 401);
  const countries = url.searchParams.getAll("country").map((c) => c.trim()).filter(Boolean);
  if (!countries.length || countries.length > MAX_COUNTRIES || countries.some((c) => c.length > 100)) {
    return reply({ error: "bad country" }, 400);
  }
  const from = day(url.searchParams.get("from") || "");
  const to = day(url.searchParams.get("to") || "");
  if (from === null || to === null || to < from) return reply({ error: "bad period" }, 400);
  const args = [...countries, new Date(from).toISOString(), new Date(to + DAY).toISOString()];
  const places = countries.map(() => "?").join(", ");
  const place = url.searchParams.has("cursor") ? placeOf(url.searchParams.get("cursor")) : null;
  if (url.searchParams.has("cursor") && !place) return reply({ error: "bad cursor" }, 400);
  const { record: [recordAt, recordId], run: [runAt, runRow] } = place || placeOf("");
  let seen = place?.seen ?? null;
  if (place && seen === null) seen = (await env.DB.prepare("SELECT COALESCE(MAX(rowid), 0) AS n FROM build_records").first()).n;
  const inSight = (x) => (place ? `${x}.rowid <= ${seen}` : "1");
  const least = place ? 1 : 0;

  // Сначала размеры, потом сами документы: предел по объёму действует до чтения текста.
  const picked = recordAt === DONE ? { results: [] } : await env.DB.prepare(
    "SELECT b.build_id, b.published_at, LENGTH(b.record) AS size FROM build_records b "
    + `WHERE b.country COLLATE NOCASE IN (${places}) AND b.published_at >= ? AND b.published_at < ? `
    + `AND ${inSight("b")} AND ${noBetter(inSight("n"))} `
    + (recordAt ? "AND (b.published_at < ? OR (b.published_at = ? AND b.build_id < ?)) " : "")
    + `ORDER BY b.published_at DESC, b.build_id DESC LIMIT ${MAX_ROWS + 1}`)
    .bind(...args, ...(recordAt ? [recordAt, recordAt, recordId] : [])).all();
  const wanted = within(picked.results, "size", least);
  const last = wanted[wanted.length - 1];
  const records = last ? (await env.DB.prepare(
    "SELECT b.record, b.campaign_id, COALESCE(NULLIF(u.name, ''), b.user_email) AS person, "
    + "(SELECT MIN(f.published_at) FROM build_records f WHERE f.campaign_id = b.campaign_id "
    // A collected record of another ad account says nothing about when this one began (ACL-3559).
    + `AND (NOT ${isMeta("f")} OR f.ad_account_id = b.ad_account_id)) AS first FROM build_records b `
    + "LEFT JOIN users u ON u.email = b.user_email "
    + "WHERE b.build_id IN (SELECT value FROM json_each(?)) ORDER BY b.published_at DESC, b.build_id DESC")
    .bind(JSON.stringify(wanted.map((r) => r.build_id))).all()).results : [];

  const runs = runAt === DONE ? { results: [] } : await env.DB.prepare(
    "SELECT r.rowid AS run_row, r.run_id, r.campaign_id, r.published_as, r.finished_at, r.account, r.manager, "
    + "MIN(r.finished_at) OVER (PARTITION BY r.campaign_id) AS first, "
    + "(SELECT MAX(e.seq_id) FROM events e INDEXED BY events_job WHERE e.job_id = r.job_id AND e.campaign = r.campaign "
    + "AND e.type = 'publish.spec') AS spec_id, "
    + "(SELECT MAX(e.seq_id) FROM events e INDEXED BY events_job WHERE e.job_id = r.job_id AND e.campaign = r.campaign "
    + "AND e.type = 'publish.stats') AS stats_id "
    + `FROM runs r WHERE r.country COLLATE NOCASE IN (${places}) AND r.finished_at >= ? AND r.finished_at < ? `
    + "AND r.campaign_id <> '' AND NOT EXISTS (SELECT 1 FROM build_records b WHERE b.campaign_id = r.campaign_id AND NOT "
    + `${isMeta("b")} AND ${inSight("b")}) `
    + (runAt ? "AND (r.finished_at < ? OR (r.finished_at = ? AND r.rowid < ?)) " : "")
    + `ORDER BY r.finished_at DESC, ${place ? "r.rowid" : "r.run_id"} DESC LIMIT ${MAX_ROWS + 1}`)
    .bind(...args, ...(runAt ? [runAt, runAt, runRow] : [])).all();
  const page = place ? runs.results.slice(0, MAX_ROWS) : runs.results;
  const known = page.filter((r) => r.spec_id !== null).slice(0, MAX_ROWS);
  const eventsOf = async (rows, column) => new Map((await env.DB.prepare(
    `SELECT seq_id, ${column} FROM events WHERE seq_id IN (SELECT value FROM json_each(?))`)
    .bind(JSON.stringify(rows.flatMap((r) => [r.spec_id, r.stats_id]).filter((x) => x !== null))).all()).results.map((e) => [e.seq_id, e]));
  const sizes = await eventsOf(known, "LENGTH(payload) AS size");
  const sized = known.map((r) => ({ ...r, size: (sizes.get(r.spec_id)?.size || 0) + (sizes.get(r.stats_id)?.size || 0) }));
  const kept = within(sized, "size", least);
  const byId = await eventsOf(kept, "payload");

  // Первая публикация сохранённой кампании могла пройти ещё до записей: тогда о ней знают только прогоны.
  const begun = new Map((await env.DB.prepare(
    "SELECT campaign_id, MIN(finished_at) AS first FROM runs WHERE finished_at >= ? AND finished_at < ? "
    + "AND campaign_id IN (SELECT value FROM json_each(?)) GROUP BY campaign_id")
    .bind(...args.slice(-2), JSON.stringify(records.map((r) => r.campaign_id))).all()).results.map((r) => [r.campaign_id, r.first]));

  const moreRecords = wanted.length < picked.results.length;
  const moreRuns = runs.results.length > MAX_ROWS || kept.length < sized.length;
  const lastRun = kept.length < sized.length ? kept[kept.length - 1] : page[page.length - 1];
  const next = !place || (!moreRecords && !moreRuns) ? null : [seen, ...(moreRecords ? [last.published_at, last.build_id] : [DONE, ""]),
    ...(moreRuns ? [lastRun.finished_at, lastRun.run_row] : [DONE, 0])].join("|");

  return reply({
    me: user.name || user.email,
    records: records.map((r) => ({ person: r.person, first_published_at: earliest(r.first, begun.get(r.campaign_id)), build: pick(parse(r.record), RECORD) })).filter((r) => r.build),
    specs: kept.map((r) => ({
      person: r.manager || "", account_name: r.account || "", campaign_id: r.campaign_id, name: r.published_as || publishedAs(byId.get(r.stats_id)),
      published_at: r.finished_at, first_published_at: r.first, spec: specOf(byId.get(r.spec_id)),
      media: media(byId.get(r.stats_id)?.payload),
    })).filter((r) => r.spec),
    truncated: moreRecords || moreRuns,
    ...(place ? { next } : {}),
  });
}
