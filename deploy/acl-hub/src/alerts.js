// Алерты владельцу: сбой кампании (сразу при приёме), зависшее задание и утренний дайджест (cron каждые 5 мин).
// ACL-3160: отчёты таблицей; в дайджесте — FTD из BI за вчера (или последний день в BI); разовое «💰 FTD», когда BI догрузит вчера.
import { broadcast, botReady, cut, escapeHtml as h, hubUrl, runLink, syncCommands } from "./telegram.js";
import { buyersBetween, summary } from "./report.js";
import { DASH, preTable, shortNames } from "./table.js";
import { biAlias, biLoaded, firstLoadedDay, ftdBetween, ftdBuyer, lastLoadedDay, loadAttribution, loadBuyers } from "./bi.js";

const HOLD_MS = 30 * 60 * 1000;          // один и тот же сбой — не чаще раза в 30 мин
const FRESH_MS = 2 * 3600 * 1000;         // сбой старше 2 ч (машина была без сети) — без алерта, он будет в дайджесте
const STUCK_MS = 45 * 60 * 1000;          // задание идёт дольше 45 мин без конца
const STUCK_LOOKBACK_MS = 3 * 3600 * 1000;
const DIGEST_AT_MIN = 9 * 60 + 20;        // дайджест после 09:20 по Израилю (ACL-3160)
const TZ = "Asia/Jerusalem";
const IN_LIST = 90;
const iso = (ms) => new Date(ms).toISOString().replace("Z", "+00:00");

// Смещение Израиля к UTC в минутах на момент ms (с учётом летнего времени).
export function israelOffsetMin(ms) {
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-US", { timeZone: TZ, hourCycle: "h23", year: "numeric",
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }).formatToParts(new Date(ms)).map((x) => [x.type, x.value]));
  const local = Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute);
  return Math.round((local - Math.floor(ms / 60000) * 60000) / 60000);
}
export const ownerDay = (now, shiftDays = 0) =>
  new Date(now + israelOffsetMin(now) * 60000 + shiftDays * 86400000).toISOString().slice(0, 10);
const localMinutes = (now) => { const d = new Date(now + israelOffsetMin(now) * 60000); return d.getUTCHours() * 60 + d.getUTCMinutes(); };
// Начало местного дня day (YYYY-MM-DD) в UTC, мс. Смещение берётся на саму полночь (в день перевода часов оно другое, чем в полдень).
export const dayStartMs = (day) => {
  const utc = Date.parse(day + "T00:00:00Z");
  const guess = utc - israelOffsetMin(Date.parse(day + "T12:00:00Z")) * 60000;
  return utc - israelOffsetMin(guess) * 60000;
};
const localTime = (ts) => new Date(ts).toLocaleTimeString("en-GB", { timeZone: TZ, hour: "2-digit", minute: "2-digit" });

// Антиспам: отправлять ли и сколько похожих было придержано.
async function admit(db, key, now) {
  const row = await db.prepare("SELECT last_sent_at, suppressed FROM alert_log WHERE key = ?").bind(key).first();
  if (row && now - Date.parse(row.last_sent_at) < HOLD_MS) {
    await db.prepare("UPDATE alert_log SET suppressed = suppressed + 1 WHERE key = ?").bind(key).run();
    return null;
  }
  await db.prepare("INSERT INTO alert_log (key, last_sent_at, suppressed) VALUES (?, ?, 0) "
    + "ON CONFLICT(key) DO UPDATE SET last_sent_at = excluded.last_sent_at, suppressed = 0").bind(key, iso(now)).run();
  return { held: row ? row.suppressed : 0 };
}

async function failedRows(db, ids) {
  const out = [];
  for (let i = 0; i < ids.length; i += IN_LIST) {
    const part = ids.slice(i, i + IN_LIST);
    const { results } = await db.prepare(
      "SELECT r.rowid AS rid, r.*, j.dry_run AS job_dry_run, m.until AS mute_until, fh.hint AS hint, "
      + "EXISTS (SELECT 1 FROM runs r3 WHERE r3.fingerprint = r.fingerprint AND r3.job_id IS NOT r.job_id "
      + "AND r3.finished_at <= r.finished_at) AS seen_before FROM runs r "
      + "LEFT JOIN jobs j ON j.job_id = r.job_id LEFT JOIN mutes m ON m.fingerprint = r.fingerprint "
      + "LEFT JOIN failure_hints fh ON fh.fingerprint = r.fingerprint "
      + `WHERE r.outcome = 'failed' AND r.run_id IN (${part.map(() => "?").join(", ")})`,
    ).bind(...part).all();
    out.push(...results);
  }
  return out;
}

// Кнопки под алертом. callback_data ≤ 64 байт: rowid прогона вместо длинного run_id.
// group — кнопки относятся к первой кампании списка, это видно в подписи.
export function alertButtons(env, r, group = false) {
  const first = group ? " first" : "";
  return { reply_markup: { inline_keyboard: [
    [{ text: `Open${first} run`, url: runLink(env, r.run_id) }, { text: "Mute 24h", callback_data: `m:${r.fingerprint || "-"}` }],
    [{ text: `Explain${first}`, callback_data: `e:${r.rid}` }, { text: "Create task", callback_data: `t:${r.rid}` }],
  ] } };
}

// Новый — этот текст ошибки раньше не встречался ни в одном другом задании.
const isNew = (r) => Boolean(r.fingerprint) && !Number(r.seen_before);

function singleText(env, r, verdict, same) {
  return [
    `🔴 <b>Campaign failed</b>${isNew(r) ? " 🆕 NEW" : ""} — ${h(r.manager || r.machine_id || "unknown")} · at ${localTime(r.finished_at)}`,
    `${h(r.account || "—")} · ${h(r.campaign)}`,
    r.stop_kind ? `Stop: ${h(r.stop_kind)}` : null,
    h(cut(r.error || "no error text", 350)),
    same && same.n > 1 ? `Same error: ${same.n}× in 24 h on ${same.m} machine(s)` : null,
    r.hint ? `💡 Known fix: ${h(cut(r.hint, 300))}` : null,
    verdict.held ? `(${verdict.held} more like this were not sent in the last 30 min)` : null,
    `<a href="${h(runLink(env, r.run_id))}">Open run</a>${r.fingerprint ? ` · mute: /mute ${r.fingerprint}` : ""}`,
  ].filter(Boolean).join("\n");
}

function groupText(env, rows, verdict) {
  const first = rows[0];
  const fresh = rows.some(isNew) ? " 🆕 NEW" : "";
  const lines = [`🔴 <b>${rows.length} campaigns failed</b>${fresh} — ${h(first.manager || first.machine_id || "unknown")} · at ${localTime(first.finished_at)}`,
    h(first.account || "—")];
  for (const r of rows.slice(0, 5)) lines.push(`• ${h(cut(r.campaign, 60))} — ${h(cut(r.error || "no error text", 120))}`);
  if (rows.length > 5) lines.push(`…and ${rows.length - 5} more`);
  if (verdict.held) lines.push(`(${verdict.held} more like this were not sent in the last 30 min)`);
  const fps = [...new Set(rows.map((r) => r.fingerprint).filter(Boolean))].slice(0, 3);
  lines.push(`<a href="${h(runLink(env, first.run_id))}">Open first run</a>${fps.length ? " · mute: " + fps.map((f) => `/mute ${f}`).join(" ") : ""}`);
  return lines.join("\n");
}

// Сбои одной пачки: одно сообщение на задание (несколько упавших кампаний — одним списком).
export async function notifyFailedRuns(env, runIds, now = Date.now()) {
  if (!botReady(env) || !runIds.length) return;
  let rows;
  try {
    rows = (await failedRows(env.DB, [...new Set(runIds)])).filter((r) => r.job_dry_run !== 1
      && !(r.mute_until && Date.parse(r.mute_until) > now)
      && r.finished_at && now - Date.parse(r.finished_at) < FRESH_MS);
  } catch (err) {
    console.error(`alerts: cannot read runs: ${err?.message || err}`);
    return;
  }
  const byJob = new Map();
  for (const r of rows) (byJob.get(r.job_id) || byJob.set(r.job_id, []).get(r.job_id)).push(r);
  for (const [jobId, list] of byJob) {
    try {
      list.sort((a, b) => String(a.finished_at).localeCompare(String(b.finished_at)));
      if (list.length === 1) {
        const r = list[0];
        const verdict = await admit(env.DB, `fail:${r.fingerprint || r.run_id}`, now);
        if (!verdict) continue;
        const same = r.fingerprint ? await env.DB.prepare(
          "SELECT count(*) AS n, count(DISTINCT machine_id) AS m FROM runs WHERE fingerprint = ? AND finished_at >= ?",
        ).bind(r.fingerprint, iso(now - 24 * 3600000)).first() : null;
        await broadcast(env, singleText(env, r, verdict, same), alertButtons(env, r));
      } else {
        const verdict = await admit(env.DB, `job:${jobId}`, now);
        if (!verdict) continue;
        await broadcast(env, groupText(env, list, verdict), alertButtons(env, list[0], true));
      }
    } catch (err) {
      console.error(`alerts: job ${jobId}: ${err?.message || err}`);
    }
  }
}

async function stuckJobs(env, now) {
  const { results } = await env.DB.prepare(
    "SELECT * FROM jobs WHERE finished_at IS NULL AND started_at IS NOT NULL AND started_at < ? AND started_at > ? "
    + "AND NOT (coalesce(n_planned, 0) > 0 AND n_ok + n_failed + n_not_started >= n_planned)",
  ).bind(iso(now - STUCK_MS), iso(now - STUCK_LOOKBACK_MS)).all();
  for (const j of results) {
    const key = `stuck:${j.job_id}`;
    if (await env.DB.prepare("SELECT 1 FROM alert_log WHERE key = ?").bind(key).first()) continue;
    await env.DB.prepare("INSERT INTO alert_log (key, last_sent_at) VALUES (?, ?)").bind(key, iso(now)).run();
    const mins = Math.round((now - Date.parse(j.started_at)) / 60000);
    await broadcast(env, [
      `🟠 <b>Job running for ${mins} min</b> — ${h(j.manager || j.machine_id || "unknown")}`,
      `${h(j.account || "—")} · ${j.n_planned ?? "?"} campaign(s), ${j.n_ok} ok, ${j.n_failed} failed so far`,
      "No end reported: the dashboard may have stopped or the job is hanging.",
    ].join("\n"));
  }
}

const dayLabel = (day) => new Date(day + "T12:00:00Z").toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });

// День по байерам (карточка /buyer). day — YYYY-MM-DD по Израилю. Формат строк не меняется (ACL-3160 его не трогает).
export async function dayText(env, day, title) {
  const tz = israelOffsetMin(Date.parse(day + "T12:00:00Z"));
  const res = await summary(env, new URL(`https://x/?day=${day}&tz=${tz}`));
  const { buyers } = await res.json();
  const lines = [`<b>${h(title)} · ${dayLabel(day)}</b>`];
  if (!buyers.length) lines.push("No activity.");
  for (const b of buyers) {
    const hours = b.first_at ? ` · active ${b.active_h} h` : "";
    const warn = b.issues ? ` (${b.issues} with problems)` : "";
    lines.push(`${h(b.manager)}: ${b.campaigns} campaigns · ${b.ok} ok${warn} · ${b.failed} failed · ${b.not_started} not started`
      + ` · ${b.jobs} job(s)${hours}`);
  }
  return lines;
}

// ── ACL-3160: таблицы с FTD из BI ──
const ZERO = { campaign: 0, account: 0 };
const total = (v) => v.campaign + v.account;
// «2», «2*» (часть — по аккаунту, ад-сет Unknown), «–» (FTD нет данных)
const ftdCell = (v) => (v ? `${total(v)}${v.account ? "*" : ""}` : DASH);
const STAR_NOTE = "* в т.ч. FTD по аккаунту (ад-сет Unknown в BI)";

async function bi(env, fn, what = "BI FTD") {
  try { return { value: await fn() }; } catch (err) {
    console.error(`ftd: cannot read ${what}: ${err?.message || err}`);
    return { error: true };
  }
}

// Байеры операторов за окно [from, to): запуски по CM_ID аккаунта из BI ('' — аккаунта в BI нет) и имена байеров.
async function loadSplit(env, from, to) {
  const { accountCm, names } = await loadBuyers(env);
  const { results } = await env.DB.prepare(
    "SELECT manager, account, count(*) AS campaigns, sum(CASE WHEN outcome = 'ok' THEN 1 ELSE 0 END) AS ok, "
    + "sum(CASE WHEN outcome = 'failed' THEN 1 ELSE 0 END) AS failed FROM runs "
    + "WHERE finished_at >= ? AND finished_at < ? AND manager IS NOT NULL GROUP BY manager, account",
  ).bind(from, to).all();
  const runs = new Map();
  for (const r of results) {
    const cm = accountCm.get(biAlias(r.account).toLowerCase()) || "";
    const m = runs.get(r.manager) || runs.set(r.manager, new Map()).get(r.manager);
    const c = m.get(cm) || m.set(cm, { campaigns: 0, ok: 0, failed: 0 }).get(cm);
    c.campaigns += Number(r.campaigns) || 0;
    c.ok += Number(r.ok) || 0;
    c.failed += Number(r.failed) || 0;
  }
  return { runs, names, accountCm };
}

// Байеры одного оператора: запуски и FTD по имени байера; неизвестный CM_ID или аккаунт вне BI — «?».
// [] — если среди байеров нет ни одного известного: тогда у оператора одна строка, без вложенных.
const UNKNOWN_BUYER = "?";
function buyersOf(m, split, res) {
  if (!split) return [];
  const label = (cm) => (cm && split.names.get(cm)) || UNKNOWN_BUYER;
  const map = new Map();
  const get = (l) => map.get(l) || map.set(l, { label: l, launched: false, campaigns: 0, ok: 0, failed: 0, ftd: { campaign: 0, account: 0 } }).get(l);
  for (const [cm, c] of split.runs.get(m) || []) {
    const b = get(label(cm));
    b.launched = true;
    b.campaigns += c.campaigns;
    b.ok += c.ok;
    b.failed += c.failed;
  }
  const fm = res && res.byManager.get(m);
  if (fm) {
    for (const [key, v] of fm.buyers) {
      const b = get(label(ftdBuyer(split.accountCm, key)));
      b.ftd.campaign += v.campaign;
      b.ftd.account += v.account;
    }
  }
  const list = [...map.values()];
  if (!list.some((b) => b.label !== UNKNOWN_BUYER)) return [];
  return list.sort((a, b) => (a.label === UNKNOWN_BUYER) - (b.label === UNKNOWN_BUYER) || b.campaigns - a.campaigns
    || total(b.ftd) - total(a.ftd) || a.label.localeCompare(b.label));
}
const INDENT = "  ";

// FTD для дневного отчёта: вчера, если BI его загрузил, иначе последний загруженный день не позже day (с подписью).
export async function dayFtd(env, day) {
  const attr = await loadAttribution(env);
  const loaded = await biLoaded(env, day);
  const ftdDay = loaded ? day : await lastLoadedDay(env, "0000-00-00", day);
  return { day, loaded, ftdDay, res: ftdDay ? await ftdBetween(env, attr, ftdDay, ftdDay) : null };
}

// Таблица: оператор (кто запускал) · Камп · OK · Fail [· FTD], под ним с отступом — его байеры (CM_ID из BI).
// Строка оператора — сумма его байеров. ftd: { res, error } | null (без колонки FTD); split: loadSplit() | null (без байеров).
// «Подробнее» (задания, часы, не начатые, с проблемами) — свёрнутой цитатой под таблицей.
function buyersTable(buyers, ftd, { hours = true, split = null } = {}) {
  const res = ftd && ftd.res;
  const withFtd = Boolean(ftd) && !ftd.error;
  const of = (m) => (res && res.byManager.get(m)) || null;
  const launched = new Set(buyers.map((b) => b.manager));
  const idle = res ? [...res.byManager.keys()].filter((m) => !launched.has(m) && total(of(m)) > 0)
    .sort((a, b) => total(of(b)) - total(of(a)) || a.localeCompare(b)) : [];
  const nested = new Map([...buyers.map((b) => b.manager), ...idle].map((m) => [m, buyersOf(m, split, res)]));
  const buyerLabels = [...nested.values()].flat().map((b) => b.label).filter((l) => l !== UNKNOWN_BUYER);
  const names = shortNames([...new Set([...buyers.map((b) => b.manager), ...idle, ...buyerLabels])]);
  const sub = (l) => INDENT + (l === UNKNOWN_BUYER ? l : names.get(l));
  const head = ["Менеджер", "Камп", "OK", "Fail", ...(withFtd ? ["FTD"] : [])];
  const cell = (m) => (res ? ftdCell(of(m) || ZERO) : DASH);
  const subRows = (m) => nested.get(m).map((b) => [sub(b.label), ...(b.launched ? [b.campaigns, b.ok, b.failed] : [DASH, DASH, DASH]),
    ...(withFtd ? [res ? ftdCell(b.ftd) : DASH] : [])]);
  const rows = [
    ...buyers.flatMap((b) => [[names.get(b.manager), b.campaigns, b.ok, b.failed, ...(withFtd ? [cell(b.manager)] : [])], ...subRows(b.manager)]),
    ...idle.flatMap((m) => [[names.get(m), DASH, DASH, DASH, cell(m)], ...subRows(m)]),
  ].map((r) => r.map(String));
  const sum = (k) => buyers.reduce((s, b) => s + b[k], 0);
  const ftdTotal = res ? `${res.total}${[...res.byManager.values()].some((v) => v.account) ? "*" : ""}` : DASH;
  const totalRow = rows.length ? ["Итого", sum("campaigns"), sum("ok"), sum("failed"), ...(withFtd ? [ftdTotal] : [])].map(String) : null;
  const out = rows.length ? [preTable(head, rows, totalRow)] : ["No activity."];
  if (res && [...res.byManager.values()].some((v) => v.account)) out.push(STAR_NOTE);
  const details = buyers.map((b) => {
    const parts = [`${b.jobs} job(s)`];
    if (hours && b.first_at) parts.push(`active ${b.active_h} h`);
    if (b.not_started) parts.push(`${b.not_started} not started`);
    if (b.issues) parts.push(`${b.issues} with problems`);
    return `${h(b.manager)}: ${parts.join(" · ")}`;
  });
  if (details.length) out.push(`<blockquote expandable>Подробнее\n${details.join("\n")}</blockquote>`);
  return out;
}

function dayFtdNote(f) {
  if (f.error) return "FTD: unavailable";
  if (!f.value.ftdDay) return "FTD: в BI ещё нет данных";
  if (!f.value.loaded) return `FTD — за ${dayLabel(f.value.ftdDay)}, последний день в BI`;
  return null;
}

// Отчёт за день таблицей: дайджест и /yesterday (с FTD), /today (без FTD — BI грузит день только на следующий).
export async function dayTable(env, day, title, { ftd = false } = {}) {
  const tz = israelOffsetMin(Date.parse(day + "T12:00:00Z"));
  const { buyers } = await (await summary(env, new URL(`https://x/?day=${day}&tz=${tz}`))).json();
  const f = ftd ? await bi(env, () => dayFtd(env, day)) : null;
  const start = Date.parse(day + "T00:00:00Z") - tz * 60000;   // то же окно, что у summary: суммы байеров = строке оператора
  const s = await bi(env, () => loadSplit(env, iso(start), iso(start + 86400000)), "BI buyers");
  const lines = [`<b>${h(title)} · ${dayLabel(day)}</b>`,
    ...buyersTable(buyers, f ? (f.error ? { error: true } : f.value) : null, { split: s.error ? null : s.value })];
  const note = f ? dayFtdNote(f) : null;
  if (note) lines.push(note);
  return { lines, ftd: f };
}

// Разовое «💰 FTD · <день>», когда BI догрузил день уже после дайджеста. null — этого самого дня в BI ещё нет
// (данные более раннего дня под заголовком этого дня не показываем).
export async function ftdFollowUpText(env, day) {
  const { loaded, ftdDay, res } = await dayFtd(env, day);
  if (!loaded || ftdDay !== day || !res) return null;
  const of = (m) => res.byManager.get(m) || ZERO;
  const list = [...res.byManager.keys()].filter((m) => total(of(m)) > 0)
    .sort((a, b) => total(of(b)) - total(of(a)) || a.localeCompare(b));
  // Байеры — те же, что в дайджесте: только по FTD этого дня (запуски здесь не нужны).
  // Таблицы байеров не читаются — сообщение всё равно уходит, по строке на оператора.
  const cms = await bi(env, () => loadBuyers(env), "BI buyers");
  const split = cms.error ? null : { runs: new Map(), names: cms.value.names, accountCm: cms.value.accountCm };
  const nested = new Map(list.map((m) => [m, buyersOf(m, split, res)]));
  const names = shortNames([...new Set([...list, ...[...nested.values()].flat().map((b) => b.label).filter((l) => l !== UNKNOWN_BUYER)])]);
  const star = list.some((m) => of(m).account);
  const rows = list.flatMap((m) => [[names.get(m), ftdCell(of(m))],
    ...nested.get(m).map((b) => [INDENT + (b.label === UNKNOWN_BUYER ? b.label : names.get(b.label)), ftdCell(b.ftd)])]);
  const lines = [`<b>💰 FTD · ${dayLabel(day)}</b>`,
    preTable(["Менеджер", "FTD"], rows, ["Итого", `${res.total}${star ? "*" : ""}`])];
  if (star) lines.push(STAR_NOTE);
  return lines.join("\n");
}

// Ждём день до FTD_WAIT_DAYS дней: BI может догрузить его после полуночи или только после выходных.
// Не дождались — так и пишем в бот (один раз), а не молчим.
export const FTD_WAIT_DAYS = 7;
const ftdExpiredText = (day) => `<b>💰 FTD · ${dayLabel(day)}</b>\nBI не загрузил этот день за ${FTD_WAIT_DAYS} дней — `
  + "FTD за него в дайджесте не будет. Если BI догрузит его позже, он войдёт в /mtd и /alltime.";

async function ftdFollowUp(env, now) {
  const days = Array.from({ length: FTD_WAIT_DAYS }, (_, i) => ownerDay(now, i - FTD_WAIT_DAYS));   // от старого к вчера
  const keys = days.flatMap((d) => [`ftdwait:${d}`, `ftd:${d}`]);
  const { results } = await env.DB.prepare(`SELECT k FROM bot_state WHERE k IN (${keys.map(() => "?").join(", ")})`).bind(...keys).all();
  const have = new Set(results.map((r) => r.k));
  for (const day of days) {
    if (!have.has(`ftdwait:${day}`) || have.has(`ftd:${day}`)) continue;
    try {   // каждый день отдельно: сбой одного дня не задерживает другой
      let text = await ftdFollowUpText(env, day);
      if (!text) {
        if (day !== days[0]) continue;   // ещё ждём
        text = ftdExpiredText(day);
      }
      if (await broadcast(env, text)) {
        await env.DB.prepare("INSERT OR IGNORE INTO bot_state (k, v) VALUES (?, ?)").bind(`ftd:${day}`, iso(now)).run();
      }
    } catch (err) { console.error(`ftd follow-up ${day}: ${err?.message || err}`); }
  }
}

// Отчёт за период (/mtd, /alltime) таблицей с FTD. fromDay = null — с самого начала.
export async function rangeText(env, now, { title, fromDay }) {
  const today = ownerDay(now);
  const from = fromDay ? iso(dayStartMs(fromDay)) : "";
  const to = iso(dayStartMs(ownerDay(now, 1)));
  const buyers = await buyersBetween(env, from, to, { activity: false });
  const head = fromDay ? `${dayLabel(fromDay)} – ${dayLabel(today)}` : `до ${dayLabel(today)}`;
  const f = await bi(env, async () => {
    const attr = await loadAttribution(env);
    const first = fromDay || (await firstLoadedDay(env));
    const through = await lastLoadedDay(env, fromDay || "0000-00-00", today);
    // С первого загруженного дня: недогруженные дни раньше него не попадают в сумму «с <first>».
    return { first, through, res: through ? await ftdBetween(env, attr, first, through) : null };
  });
  const s = await bi(env, () => loadSplit(env, from, to), "BI buyers");
  const lines = [`<b>${h(title)} · ${head}</b>`,
    ...buyersTable(buyers, f.error ? { error: true } : f.value, { hours: false, split: s.error ? null : s.value })];
  if (f.error) lines.push("FTD: unavailable");
  else if (!f.value.through) lines.push(fromDay ? "FTD: в BI ещё нет данных за этот месяц" : "FTD: в BI ещё нет данных");
  else if (fromDay) lines.push(`FTD — ${dayLabel(fromDay)} – ${dayLabel(f.value.through)}, последний день в BI`);
  else lines.push(`FTD с ${dayLabel(f.value.first)} по ${dayLabel(f.value.through)}: раньше данных BI в хабе нет`);
  return lines.join("\n");
}

// Весь текст дайджеста за day (и для предпросмотра владельцем).
async function digestText(env, day, now, prefix = "") {
  const { lines, ftd } = await dayTable(env, day, `${prefix}☀️ Вчера`, { ftd: true });
  lines.push("", "<b>Top failures (24 h)</b>", ...(await failuresText(env, now)));
  const { results: quiet } = await env.DB.prepare(
    "SELECT machine, manager FROM machines WHERE coalesce(last_heartbeat_at, last_event_at) < ? AND last_event_at > ?",
  ).bind(iso(now - 24 * 3600000), iso(now - 7 * 86400000)).all();
  if (quiet.length) lines.push("", "Quiet > 24 h: " + quiet.map((m) => h(m.machine || m.manager)).join(", "));
  let unfinished = [];
  try { unfinished = await unfinishedRuns(env, now); } catch (err) { console.error(`digest unfinished: ${err?.message || err}`); }
  if (unfinished.length) lines.push("", `⚠️ ${unfinished.length} unfinished campaign(s) left in Meta — /unfinished`);
  const open = await env.DB.prepare("SELECT count(*) AS n FROM task_requests WHERE status = 'open'").first("n");
  if (open) lines.push(`📝 ${open} open task request(s) — /tasks`);
  lines.push("", `<a href="${h(hubUrl(env))}/">Open Control Center</a>`);
  return { text: lines.join("\n"), waitFtd: Boolean(ftd.error) || !ftd.value.loaded };
}

// Владелец: дайджест за вчера прямо сейчас, с пометкой [preview]; дневную отметку не ставит (POST /api/digest-preview).
export async function digestPreview(env, now = Date.now()) {
  const { text } = await digestText(env, ownerDay(now, -1), now, "[preview] ");
  return broadcast(env, text);
}

export async function failuresText(env, now, hours = 24, limit = 5) {
  const { results } = await env.DB.prepare(
    "SELECT fingerprint, count(*) AS n, count(DISTINCT machine_id) AS m, max(stop_kind) AS stop_kind, "
    + "(SELECT r2.error FROM runs r2 WHERE r2.fingerprint = runs.fingerprint ORDER BY r2.finished_at DESC LIMIT 1) AS err "
    + "FROM runs WHERE outcome = 'failed' AND fingerprint IS NOT NULL AND finished_at >= ? "
    + "GROUP BY fingerprint ORDER BY n DESC LIMIT ?",
  ).bind(iso(now - hours * 3600000), limit).all();
  if (!results.length) return [`No failures in the last ${hours} h.`];
  return results.map((f) => `• ${f.n}× on ${f.m} machine(s) — ${h(f.stop_kind || "")}: ${h(cut(f.err, 140))} (/mute ${f.fingerprint})`);
}

// Дайджест за вчера: после 09:20 по Израилю, один раз; отметка — только после удачной отправки (иначе повтор через 5 мин).
// BI не ждём: вчера не загружен — FTD за последний день в BI с подписью, а когда вчера загрузится,
// уходит одно «💰 FTD · <день>» (ключи ftdwait:/ftd:<день>).
async function digest(env, now) {
  if (localMinutes(now) < DIGEST_AT_MIN) return;
  const day = ownerDay(now, -1);
  const key = `digest:${day}`;
  if (await env.DB.prepare("SELECT 1 FROM bot_state WHERE k = ?").bind(key).first()) return;
  const { text, waitFtd } = await digestText(env, day, now);
  if (await broadcast(env, text)) {
    const mark = (k) => env.DB.prepare("INSERT OR IGNORE INTO bot_state (k, v) VALUES (?, ?)").bind(k, iso(now));
    await env.DB.batch([mark(key), ...(waitFtd ? [mark(`ftdwait:${day}`)] : [])]);   // обе отметки — одной транзакцией
  }
}

export async function runScheduled(env, cron, now) {
  if (!botReady(env)) return;
  try { await digest(env, now); } catch (err) { console.error(`digest: ${err?.message || err}`); }
  try { await ftdFollowUp(env, now); } catch (err) { console.error(`ftd follow-up: ${err?.message || err}`); }
  try { await stuckJobs(env, now); } catch (err) { console.error(`stuck jobs: ${err?.message || err}`); }
  try { await syncCommands(env, now); } catch (err) { console.error(`bot menu: ${err?.message || err}`); }
}

// Недоделанные кампании: последний сбой кампании на аккаунте оставил что-то в Meta,
// и после него этой кампании не было успеха. За 14 дней.
export async function unfinishedRuns(env, now = Date.now()) {
  const { results } = await env.DB.prepare(
    "SELECT max(r.rowid) AS rid, r.* FROM runs r WHERE r.outcome = 'failed' AND r.created_any = 1 AND r.finished_at >= ? "
    + "AND NOT EXISTS (SELECT 1 FROM runs r2 WHERE r2.account IS r.account AND r2.campaign = r.campaign "
    + "AND r2.outcome = 'ok' AND r2.finished_at > r.finished_at) "
    + "AND r.finished_at = (SELECT max(r4.finished_at) FROM runs r4 WHERE r4.account IS r.account "
    + "AND r4.campaign = r.campaign AND r4.outcome = 'failed' AND r4.created_any = 1) "
    + "AND NOT EXISTS (SELECT 1 FROM bot_state b WHERE b.k = 'cleared:' || r.run_id) "
    + "GROUP BY r.account, r.campaign ORDER BY r.finished_at DESC LIMIT 50",
  ).bind(iso(now - 14 * 86400000)).all();
  return results;
}

// ── /operator: один оператор, его байеры за период (Байер · Камп · Акк · FTD) ──
// Камп — кампании, созданные в Meta (есть id, не dry run); Акк — разные аккаунты; FTD — по дню депозита
// с любой кампании оператора, когда бы её ни запустили (та же привязка, что в /mtd). period: mtd | today | yesterday | all | YYYY-MM-DD.
const PERIOD_DAY_RE = /^\d{4}-\d{2}-\d{2}$/;
export function operatorPeriod(now, period) {
  const p = String(period || "mtd").trim().toLowerCase();
  const today = ownerDay(now);
  if (p === "mtd" || p === "month") return { fromDay: today.slice(0, 7) + "-01", toDay: today };
  if (p === "today") return { fromDay: today, toDay: today };
  if (p === "yesterday") { const y = ownerDay(now, -1); return { fromDay: y, toDay: y }; }
  if (p === "all" || p === "alltime") return { fromDay: null, toDay: today };
  const at = PERIOD_DAY_RE.test(p) ? Date.parse(p + "T12:00:00Z") : NaN;   // 2026-02-30 Date.parse переносит на март
  if (!Number.isNaN(at) && iso(at).slice(0, 10) === p && p <= today) return { fromDay: p, toDay: p };
  return null;
}

export async function operatorText(env, now, manager, { fromDay, toDay }) {
  const from = fromDay ? iso(dayStartMs(fromDay)) : "";
  const to = iso(dayStartMs(new Date(Date.parse(toDay + "T12:00:00Z") + 86400000).toISOString().slice(0, 10)));
  const head = !fromDay ? `до ${dayLabel(toDay)}` : fromDay === toDay ? dayLabel(toDay) : `${dayLabel(fromDay)} – ${dayLabel(toDay)}`;
  const b = await bi(env, () => loadBuyers(env), "BI buyers");
  const accountCm = b.error ? new Map() : b.value.accountCm;
  const names = b.error ? new Map() : b.value.names;
  const label = (cm) => (cm && names.get(cm)) || UNKNOWN_BUYER;
  const { results } = await env.DB.prepare(
    "SELECT r.account AS account, count(*) AS campaigns FROM runs r LEFT JOIN jobs j ON j.job_id = r.job_id "
    + "WHERE r.manager = ? AND r.campaign_id IS NOT NULL AND coalesce(j.dry_run, 0) = 0 AND r.finished_at >= ? AND r.finished_at < ? "
    + "GROUP BY r.account",
  ).bind(manager, from, to).all();
  const rows = new Map();
  const get = (l) => rows.get(l) || rows.set(l, { label: l, campaigns: 0, accounts: new Set(), ftd: { campaign: 0, account: 0 } }).get(l);
  const allAccounts = new Set();
  for (const r of results) {
    const alias = biAlias(r.account).toLowerCase();
    const x = get(label(accountCm.get(alias) || ""));
    x.campaigns += Number(r.campaigns) || 0;
    x.accounts.add(alias);
    allAccounts.add(alias);
  }
  const f = await bi(env, async () => {
    const through = await lastLoadedDay(env, fromDay || "0000-00-00", toDay);
    if (!through) return { through: null };
    const first = fromDay || (await firstLoadedDay(env));
    return { first, through, res: await ftdBetween(env, await loadAttribution(env), first, through) };
  });
  const mine = !f.error && f.value.res ? f.value.res.byManager.get(manager) : null;
  if (mine) for (const [key, v] of mine.buyers) { const x = get(label(ftdBuyer(accountCm, key))); x.ftd.campaign += v.campaign; x.ftd.account += v.account; }
  const withFtd = !f.error && Boolean(f.value.through);
  const list = [...rows.values()].sort((a, c) => (a.label === UNKNOWN_BUYER) - (c.label === UNKNOWN_BUYER)
    || c.campaigns - a.campaigns || total(c.ftd) - total(a.ftd) || a.label.localeCompare(c.label));
  const short = shortNames(list.map((x) => x.label).filter((l) => l !== UNKNOWN_BUYER));
  const lines = [`<b>👤 ${h(manager)} · ${h(head)}</b>`];
  if (!list.length) lines.push("No campaigns and no FTD in this period.");
  else {
    const star = list.some((x) => x.ftd.account);
    const sumFtd = list.reduce((s, x) => s + total(x.ftd), 0);
    const body = list.map((x) => [x.label === UNKNOWN_BUYER ? x.label : short.get(x.label), x.campaigns, x.accounts.size,
      ...(withFtd ? [ftdCell(x.ftd)] : [])].map(String));
    const totalRow = ["Итого", list.reduce((s, x) => s + x.campaigns, 0), allAccounts.size,
      ...(withFtd ? [`${sumFtd}${star ? "*" : ""}`] : [])].map(String);
    lines.push(preTable(["Байер", "Камп", "Акк", ...(withFtd ? ["FTD"] : [])], body, totalRow));
    if (star) lines.push(STAR_NOTE);
    if (b.error) lines.push("Buyers: unavailable");
    else if (list.some((x) => x.label === UNKNOWN_BUYER)) lines.push("? — аккаунта нет ни в BI, ни в назначениях ACM");
  }
  if (f.error) lines.push("FTD: unavailable");
  else if (!f.value.through) lines.push("FTD: в BI ещё нет данных за этот период");
  else if (f.value.through !== toDay || (fromDay && f.value.first !== fromDay)) {
    lines.push(`FTD — ${dayLabel(f.value.first)} – ${dayLabel(f.value.through)}, по дню депозита (последний день в BI)`);
  } else lines.push("FTD — по дню депозита, с любой кампании оператора");
  return lines.join("\n");
}
