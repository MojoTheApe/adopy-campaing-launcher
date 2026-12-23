// ACL-3243: байер сам добавляет себе аккаунты (POST /v1/my-accounts/add {rows}, ключ юзера).
// Хаб — главный список назначений, карта машины — копия (ACL-3163, решение владельца Q3/Q4).
// По каждой строке: активна у другого юзера (имя без учёта регистра) → taken с его именем (без почты);
// активна у самого юзера → already_mine (строку не трогаем); иначе → added (assigned_by = сам юзер).
// Частичный успех разрешён; плохие строки — 400 без записи.
import { json } from "./respond.js";
import { userFromRequest, validRows } from "./users.js";
import { logSelfAdd } from "./assignment_log.js";
import { bindingKeys, canonicalId, nameKey, profileId, sameAccount } from "./operational_scope.js";

export const SELF_ADD_MAX_ROWS = 500;

// Вставка с условием в самом SQL: если между проверкой и записью аккаунт успел взять другой юзер,
// строка не пишется (changes = 0). Своя снятая строка возвращается; своя активная не перезаписывается.
// Профиль и кабинет сравниваются без разницы в написании: UUID с дефисами или без, act_ и ведущие нули.
export const FREE_FOR = "NOT EXISTS (SELECT 1 FROM account_assignments WHERE removed_at IS NULL AND user_email <> ? "
  + "AND (account_name = ? COLLATE NOCASE OR (? <> '' AND replace(lower(trim(profile_id)), '-', '') = ?) "
  + "OR (? <> '' AND ltrim(replace(lower(trim(ad_account_id)), 'act_', ''), '0') = ?)))";
export function freeForValues(email, row) {
  const profile = (profileId(row.profile_id) || "").replaceAll("-", "");
  const act = canonicalId(row.ad_account_id) || "";
  return [email, row.account_name, profile, profile, act, act];
}
export function selfAddStatements(env, email, rows, nowIso, share = false) {
  const free = share ? "1 = 1" : FREE_FOR;
  return rows.map((r) => env.DB.prepare(
    "INSERT INTO account_assignments (user_email, account_name, ad_account_id, page_id, page_name, country, "
    + "multilogin_instance, folder_id, profile_id, assigned_by, assigned_at, removed_at) "
    + "SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL "
    + `WHERE ${free} `
    + "ON CONFLICT (user_email, account_name) DO UPDATE SET ad_account_id = excluded.ad_account_id, "
    + "page_id = excluded.page_id, page_name = excluded.page_name, country = excluded.country, "
    + "multilogin_instance = excluded.multilogin_instance, folder_id = excluded.folder_id, "
    + "profile_id = excluded.profile_id, assigned_by = excluded.assigned_by, "
    + "assigned_at = excluded.assigned_at, removed_at = NULL "
    + "WHERE account_assignments.removed_at IS NOT NULL",
  ).bind(email, r.account_name, r.ad_account_id, r.page_id, r.page_name, r.country, r.multilogin_instance,
    r.folder_id, r.profile_id, email, nowIso, ...(share ? [] : freeForValues(email, r))));
}

// Ключ сравнения имён: без учёта регистра, в том числе для кириллицы (NOCASE в SQLite сворачивает только ASCII).
const keyOf = (name) => name.toLowerCase();

// ACL-3498: the same account under another spelling, or a profile / ad account somebody else already works with.
// Adding it would make both rows ambiguous and stop the other person's work, so it is "taken" as well.
const collisionKeys = bindingKeys;

// ACL-3498: Web asks with {share: true}: an account somebody else has is added as well, with the binding it already
// has there, so both people work with the same profile. Desktop does not ask and keeps the "taken" answer: two
// computers have no common guard against opening one profile at the same time.
const BINDING = ["ad_account_id", "page_id", "page_name", "multilogin_instance", "folder_id", "profile_id"];
//
// `conflict` is the row of somebody else that a written row would contradict (the same name with another profile, a
// profile or an ad account of a different account): such a row is never written, it would stop that person's work.
// `guard` goes first in the write batch: when any assignment changed after this read, nothing is written.
//
// Rows of one request are checked one after another, each against the ones before it. `overwrite` (assign) writes the
// person's existing rows again, so they are compared as they will be; without it (self-add) they stay as they are.
export async function shareRows(env, email, rows, overwrite = false) {
  const [revision, { results }] = await env.DB.batch([env.DB.prepare("SELECT version FROM inventory_revision WHERE id = 1"), env.DB.prepare(
    "SELECT a.*, u.name AS holder FROM account_assignments a LEFT JOIN users u ON u.email = a.user_email "
    + "WHERE a.removed_at IS NULL ORDER BY a.user_email <> ?, (a.profile_id IS NULL OR a.profile_id = ''), a.assigned_at").bind(email)]);
  const guard = env.DB.prepare("SELECT CASE WHEN version = ? THEN 1 ELSE json('stale') END FROM inventory_revision WHERE id = 1")
    .bind(revision.results[0].version);
  const meets = (row, o) => bindingKeys(row).some((key) => bindingKeys(o).includes(key));
  const lower = (row) => row.account_name.toLowerCase();
  const filled = (row, from) => ({ ...row, ...Object.fromEntries(BINDING.map((field) => [field, row[field] || from[field]])) });
  const stored = new Map(results.filter((o) => o.user_email === email).map((o) => [lower(o), o]));
  const others = results.filter((o) => o.user_email !== email);
  // The person's own rows as they are after the rows checked so far; rows still to be checked are not here yet.
  const own = new Map(overwrite ? [...stored].filter(([name]) => !rows.some((r) => lower(r) === name)) : stored);
  const check = (row) => {
    own.delete(lower(row));
    const against = [...own.values(), ...others];
    const clash = (merged) => against.find((o) => meets(merged, o) && !sameAccount({ ...merged, user_email: email }, o));
    const twin = (list) => [...list].find((o) => lower(o) !== lower(row) && nameKey(o.account_name) === nameKey(row.account_name));
    const mine = twin(own.values());
    if (mine) {
      // A second name of an account the person already has: the same binding, or nothing is written.
      const merged = filled(row, mine);
      return { row: merged, own: true, conflict: sameAccount({ ...merged, user_email: email }, mine) ? clash(merged) : mine };
    }
    const before = twin(stored.values());        // the other name comes later in this request
    if (before) row = filled(row, stored.get(lower(row)) || before);
    const other = others.find((o) => nameKey(o.account_name) === nameKey(row.account_name) && sameAccount({ ...row, user_email: email }, o));
    if (!other) return { row, conflict: against.find((o) => meets(row, o)) };
    const from = Object.fromEntries(BINDING.map((field) => [field, other[field] || row[field]]));
    const merged = { ...row, ...from, country: row.country || other.country };
    return { row: merged, shared: other.holder || null, isShared: true, conflict: clash(merged) };
  };
  const list = rows.map((row) => {
    if (!overwrite && stored.has(lower(row))) return { row, own: true };
    const result = check(row);
    if (!result.conflict) own.set(lower(row), { ...result.row, user_email: email });
    return result;
  });
  return { list, guard };
}

// Кто держит аккаунты сейчас: Map ключ → { mine } или { other_name }. Один запрос на весь вызов.
// Если аккаунт активен и у другого юзера, и у самого юзера (админ мог назначить двоим) — это taken.
// Почта другого юзера наружу не уходит.
// `used` — ключи строк других юзеров (имя по правилам, профиль, кабинет) с именем держателя.
async function holdersOf(env, email, names) {
  const wanted = new Set(names.map(keyOf));
  const { results } = await env.DB.prepare(
    "SELECT a.account_name, a.user_email, a.profile_id, a.ad_account_id, u.name FROM account_assignments a "
    + "LEFT JOIN users u ON u.email = a.user_email WHERE a.removed_at IS NULL ORDER BY a.assigned_at").all();
  const out = new Map();
  out.used = new Map();
  out.own = new Set();
  for (const r of results) {
    if (r.user_email !== email) for (const key of collisionKeys(r)) if (!out.used.has(key)) out.used.set(key, r.name || null);
    const k = keyOf(String(r.account_name));
    if (!wanted.has(k)) continue;
    const prev = out.get(k);
    if (r.user_email === email) { out.own.add(k); if (!prev) out.set(k, { mine: true }); }
    else if (!prev || prev.mine) out.set(k, { other_name: r.name || null });
  }
  return out;
}

const verdict = (name, holder) => (holder.mine ? { account_name: name, status: "already_mine" }
  : { account_name: name, status: "taken", by_name: holder.other_name });

export async function handleSelfAdd(request, env) {
  const user = await userFromRequest(request, env);
  if (!user) return json({ error: "unauthorized" }, 401);
  let body = null;
  try { body = await request.json(); } catch (_) { return json({ error: "bad json" }, 400); }
  const v = validRows(body?.rows);
  if (v.error) return json({ error: v.error }, 400);
  if (body.share !== undefined && typeof body.share !== "boolean") return json({ error: "bad share" }, 400);
  const share = body.share === true;
  if (v.rows.length > SELF_ADD_MAX_ROWS) return json({ error: "too many rows" }, 400);
  // Одно имя дважды (без учёта регистра) — одна строка и один ответ, по первому вхождению.
  const seen = new Set();
  const rows = v.rows.filter((r) => {
    const k = keyOf(r.account_name);
    if (seen.has(k)) return false;
    seen.add(k);
    return true;
  });
  let holders, sharing = null;
  try {
    if (share) sharing = await shareRows(env, user.email, rows);
    holders = await holdersOf(env, user.email, rows.map((r) => r.account_name));
  } catch (err) {
    console.error(`self-add: cannot read assignments: ${err?.message || err}`);
    return json({ error: "read failed" }, 500);
  }
  const results = [];
  const toWrite = [];
  for (const [i, r] of rows.entries()) {
    const holder = holders.get(keyOf(r.account_name));
    const clash = holder ? null : collisionKeys(r).find((key) => holders.used.has(key));
    if (share && !holders.own.has(keyOf(r.account_name))) {
      // A different account behind the same name, profile or ad account would break both: that stays refused.
      const { row, isShared, shared, conflict } = sharing.list[i];
      if (conflict) { results.push(verdict(r.account_name, conflict.user_email === user.email ? { mine: true } : { other_name: conflict.holder || null })); continue; }
      results.push(null);
      toWrite.push({ row, at: results.length - 1, ...(isShared ? { with: shared } : {}) });
    } else if (share) results.push(verdict(r.account_name, { mine: true }));
    else if (holder) results.push(verdict(r.account_name, holder));
    else if (clash) results.push(verdict(r.account_name, { other_name: holders.used.get(clash) }));
    else { results.push(null); toWrite.push({ row: r, at: results.length - 1 }); }
  }
  if (toWrite.length) {
    let res;
    try {
      // ACL-3249: перед каждой вставкой — строка журнала self_add с тем же условием, в том же batch.
      const nowIso = new Date().toISOString();
      const writes = selfAddStatements(env, user.email, toWrite.map((w) => w.row), nowIso, share);
      const statements = toWrite.flatMap((w, i) => [logSelfAdd(env, nowIso, user.email, w.row.account_name,
        share ? { sql: "1 = 1", values: [] } : { sql: FREE_FOR, values: freeForValues(user.email, w.row) }),
        writes[i]]);
      const out = await env.DB.batch(share ? [sharing.guard, ...statements] : statements);
      res = (share ? out.slice(1) : out).filter((_, i) => i % 2 === 1);
    } catch (err) {
      if (share && /malformed JSON/i.test(String(err?.message))) {
        // Somebody changed an assignment at the same moment: nothing was written, the person tries again.
        for (const w of toWrite) results[w.at] = { account_name: w.row.account_name, status: "retry" };
        const n = (s) => results.filter((r) => r.status === s).length;
        return json({ ok: true, results, added: 0, already_mine: n("already_mine"), taken: n("taken"), retry: n("retry") });
      }
      console.error(`self-add: batch of ${toWrite.length} rows failed: ${err?.message || err}`);
      return json({ error: "write failed" }, 500);
    }
    const lost = toWrite.filter((w, i) => {
      if (!res[i]?.meta?.changes) return true;
      results[w.at] = { account_name: w.row.account_name, status: "added", ...("with" in w ? { shared: true, by_name: w.with } : {}) };
      return false;
    });
    if (lost.length) {
      // Строка не записалась: аккаунт успели взять между проверкой и записью. Говорим, у кого он теперь.
      // Записанные строки уже в базе: ошибка этого чтения не должна превратить ответ в «ничего не вышло».
      let now = new Map();
      try {
        now = await holdersOf(env, user.email, lost.map((w) => w.row.account_name));
      } catch (err) {
        console.error(`self-add: cannot re-read ${lost.length} lost rows: ${err?.message || err}`);
      }
      for (const { row, at } of lost) {
        const clash = now.used && collisionKeys(row).find((key) => now.used.has(key));
        const holder = now.get(keyOf(row.account_name)) || (clash && { other_name: now.used.get(clash) });
        results[at] = holder ? verdict(row.account_name, holder) : { account_name: row.account_name, status: "retry" };
      }
    }
  }
  const count = (s) => results.filter((r) => r.status === s).length;
  return json({ ok: true, results, added: count("added"), already_mine: count("already_mine"), taken: count("taken"),
    retry: count("retry") });
}
