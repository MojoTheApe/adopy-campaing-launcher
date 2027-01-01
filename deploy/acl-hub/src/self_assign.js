// ACL-3243: байер сам добавляет себе аккаунты (POST /v1/my-accounts/add {rows}, ключ юзера).
// Хаб — главный список назначений, карта машины — копия (ACL-3163, решение владельца Q3/Q4).
// По каждой строке: активна у другого юзера (имя без учёта регистра) → taken с его именем (без почты);
// активна у самого юзера → already_mine (строку не трогаем); иначе → added (assigned_by = сам юзер).
// Частичный успех разрешён; плохие строки — 400 без записи.
import { json } from "./respond.js";
import { userFromRequest, validRows } from "./users.js";
import { logRemove, logSelfAdd } from "./assignment_log.js";
import { bindingKeys, linked, sameAccount } from "./operational_scope.js";
import { KLD_MARK_OF_ASSIGNED, assignmentNameKey, kldAliasGroups, selfAddFree, similarName } from "./account_names.js";

export const SELF_ADD_MAX_ROWS = 500;

// Вставка с условием в самом SQL: если между проверкой и записью аккаунт успел взять другой юзер,
// строка не пишется (changes = 0). Своя снятая строка возвращается; своя активная не перезаписывается.
export function selfAddStatements(env, email, rows, nowIso, share = false) {
  return rows.map((r) => {
    const free = share ? { sql: "1 = 1", values: [] } : selfAddFree(r.account_name, email);
    return env.DB.prepare(
      "INSERT INTO account_assignments (user_email, account_name, ad_account_id, page_id, page_name, country, "
      + "multilogin_instance, folder_id, profile_id, assigned_by, assigned_at, removed_at) "
      + "SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL "
      + `WHERE ${free.sql} `
      // ACL-3601: a removed account added again by its name alone keeps the connection it had.
      + "ON CONFLICT (user_email, account_name) DO UPDATE SET "
      + BINDING_COLUMNS.map((c) => `${c} = CASE WHEN ${NAME_ONLY} THEN account_assignments.${c} ELSE excluded.${c} END, `).join("")
      + "assigned_by = excluded.assigned_by, "
      + "assigned_at = excluded.assigned_at, removed_at = NULL "
      + "WHERE account_assignments.removed_at IS NOT NULL",
    ).bind(email, r.account_name, r.ad_account_id, r.page_id, r.page_name, r.country, r.multilogin_instance,
      r.folder_id, r.profile_id, email, nowIso, ...free.values);
  });
}

// ACL-3498: Web asks with {share: true}: an account somebody else has is added as well, with the binding it already
// has there, so both people work with the same profile. Desktop does not ask and keeps the "taken" answer: two
// computers have no common guard against opening one profile at the same time.
const BINDING = ["ad_account_id", "page_id", "page_name", "multilogin_instance", "folder_id", "profile_id"];
const BINDING_COLUMNS = [...BINDING, "country"];
const NAME_ONLY = BINDING_COLUMNS.map((c) => `excluded.${c} IS NULL`).join(" AND ");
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
    const twin = (list) => [...list].find((o) => lower(o) !== lower(row) && linked(row, o));
    const mine = twin(own.values());
    if (mine) {
      // A second name of an account the person already has: the same binding, or nothing is written.
      const merged = filled(row, mine);
      return { row: merged, own: true, conflict: sameAccount({ ...merged, user_email: email }, mine) ? clash(merged) : mine };
    }
    // The person's own stored row, or its other name that comes later in this request: an empty value erases nothing.
    const before = stored.get(lower(row)) || twin(stored.values());
    if (before) row = filled(row, before);
    const other = others.find((o) => sameAccount({ ...row, user_email: email }, o));
    if (!other) return { row, conflict: clash(row) };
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
async function holdersOf(env, email, names) {
  const wanted = new Set(names.map(assignmentNameKey));
  const { results } = await env.DB.prepare(
    "SELECT a.account_name, a.user_email, u.name FROM account_assignments a "
    + "LEFT JOIN users u ON u.email = a.user_email WHERE a.removed_at IS NULL ORDER BY a.assigned_at").all();
  const out = new Map();
  out.own = new Set();
  out.rows = results;
  for (const r of results) {
    const k = assignmentNameKey(r.account_name);
    if (!wanted.has(k)) continue;
    const prev = out.get(k);
    if (r.user_email === email) { out.own.add(k); if (!prev) out.set(k, { mine: true }); }
    else if (!prev || prev.mine) out.set(k, { other_name: r.name || null });
  }
  return out;
}

const verdict = (name, holder) => (holder.mine ? { account_name: name, status: "already_mine" }
  : { account_name: name, status: "taken", by_name: holder.other_name });

// ACL-3601: an account the person adds is in use; an old "hidden" mark of it must not remove it later.
// A KLD account has two spellings (ACL-3328): the marks under both are cleared, whichever one was sent.
function voidMarks(env, email, rows) {
  const names = rows.map((r) => r.account_name);
  return env.DB.prepare(
    "UPDATE user_hidden SET hidden = 0, updated_at = ? WHERE user_email = ? AND hidden = 1 "
    + "AND ((account_name IN (SELECT value FROM json_each(?)) AND account_name IN "
    + "(SELECT account_name FROM account_assignments WHERE user_email = ? AND removed_at IS NULL)) "
    + "OR " + KLD_MARK_OF_ASSIGNED + ")")
    .bind(new Date().toISOString(), email, JSON.stringify(names), email, JSON.stringify(kldAliasGroups(names)), email);
}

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
    const k = r.account_name.toLowerCase();
    if (seen.has(k)) return false;
    seen.add(k);
    return true;
  });
  let holders, sharing = null, shareOf = null;
  try {
    if (share) {
      // One row per account: the other KLD spelling in the same request is answered like the first one.
      const firsts = [...new Map([...rows].reverse().map((r) => [assignmentNameKey(r.account_name), r])).values()].reverse();
      sharing = await shareRows(env, user.email, firsts);
      shareOf = new Map(firsts.map((r, i) => [r, sharing.list[i]]));
    }
    holders = await holdersOf(env, user.email, rows.map((r) => r.account_name));
  } catch (err) {
    console.error(`self-add: cannot read assignments: ${err?.message || err}`);
    return json({ error: "read failed" }, 500);
  }
  const results = [];
  const toWrite = [];
  const firstByAccount = new Map();
  const otherSpellings = [];
  for (const r of rows) {
    const identity = assignmentNameKey(r.account_name);
    const first = firstByAccount.get(identity);
    if (first !== undefined) {
      // Older clients match answers by the name they sent. Reply to both spellings.
      otherSpellings.push({ at: results.length, first, name: r.account_name });
      results.push(null);
      continue;
    }
    firstByAccount.set(identity, results.length);
    const holder = holders.get(identity);
    // ACL-3720: a new name that differs from an existing one only by spaces is refused; the person's own stored row
    // (a removed account added again) is not new.
    // Web giving one more person somebody's account (`isShared`) is not a new account: only their own names count then.
    const shared = share && !holders.own.has(identity) && shareOf.get(r).isShared;
    const known = [...holders.rows.filter((x) => !shared || x.user_email === user.email),
      ...toWrite.map((w) => ({ account_name: w.row.account_name, user_email: user.email }))];
    const twin = similarName(r.account_name, known.map((x) => x.account_name));
    if (twin !== null && !(await env.DB.prepare(
      "SELECT 1 AS x FROM account_assignments WHERE user_email = ? AND account_name = ? LIMIT 1")
      .bind(user.email, r.account_name).first())) {
      const at = known.find((x) => x.account_name === twin);
      results.push({ account_name: r.account_name, status: "taken", by_name: at.name || null, similar_to: twin });
      continue;
    }
    if (share && !holders.own.has(identity)) {
      // A different account behind the same name, profile or ad account would break both: that stays refused.
      const { row, isShared, shared, conflict } = shareOf.get(r);
      if (conflict) { results.push(verdict(r.account_name, conflict.user_email === user.email ? { mine: true } : { other_name: conflict.holder || null })); continue; }
      results.push(null);
      toWrite.push({ row, at: results.length - 1, ...(isShared ? { with: shared } : {}) });
    } else if (share) results.push(verdict(r.account_name, { mine: true }));
    else if (holder) results.push(verdict(r.account_name, holder));
    else { results.push(null); toWrite.push({ row: r, at: results.length - 1 }); }
  }
  const answerOtherSpellings = () => {
    for (const { at, first, name } of otherSpellings) {
      const result = results[first];
      const status = result.status === "added" ? "already_mine" : result.status;
      // "shared with" belongs to the row that was written.
      results[at] = status === result.status ? { ...result, account_name: name } : { account_name: name, status };
    }
  };
  if (toWrite.length) {
    let res;
    try {
      // ACL-3249: перед каждой вставкой — строка журнала self_add с тем же условием, в том же batch.
      const nowIso = new Date().toISOString();
      const writes = selfAddStatements(env, user.email, toWrite.map((w) => w.row), nowIso, share);
      const statements = toWrite.flatMap((w, i) => [logSelfAdd(env, nowIso, user.email, w.row.account_name,
        share ? { sql: "1 = 1", values: [] } : selfAddFree(w.row.account_name, user.email)),
        writes[i]]);
      statements.push(voidMarks(env, user.email, rows));          // last: the rows above exist by then
      const out = await env.DB.batch(share ? [sharing.guard, ...statements] : statements);
      res = (share ? out.slice(1) : out).slice(0, -1).filter((_, i) => i % 2 === 1);
    } catch (err) {
      if (share && /malformed JSON/i.test(String(err?.message))) {
        // Somebody changed an assignment at the same moment: nothing was written, the person tries again.
        for (const w of toWrite) results[w.at] = { account_name: w.row.account_name, status: "retry" };
        answerOtherSpellings();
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
        const holder = now.get(assignmentNameKey(row.account_name));
        results[at] = holder ? verdict(row.account_name, holder) : { account_name: row.account_name, status: "retry" };
      }
    }
  }
  answerOtherSpellings();
  if (!toWrite.length) {
    try {
      await voidMarks(env, user.email, rows).run();
    } catch (err) {
      console.error(`self-add: cannot clear old marks: ${err?.message || err}`);
    }
  }
  const count = (s) => results.filter((r) => r.status === s).length;
  return json({ ok: true, results, added: count("added"), already_mine: count("already_mine"), taken: count("taken"),
    retry: count("retry") });
}

// ACL-3601: POST /v1/my-accounts/remove {account_names} - the person removes their own accounts. Soft removal (the row
// stays), the same checks and log as adding. Their countries and ad assets of these accounts go in the same batch.
// Nobody else's rows are read for writing or changed; a repeat removes nothing and succeeds.
export async function handleSelfRemove(request, env) {
  const user = await userFromRequest(request, env);
  if (!user) return json({ error: "unauthorized" }, 401);
  let body = null;
  try { body = await request.json(); } catch (_) { return json({ error: "bad json" }, 400); }
  const names = body?.account_names;
  if (!body || Object.keys(body).some((k) => k !== "account_names") || !Array.isArray(names) || !names.length
      || names.some((n) => typeof n !== "string" || !n.trim() || n.length > 200)) {
    return json({ error: "account_names required" }, 400);
  }
  if (names.length > SELF_ADD_MAX_ROWS) return json({ error: "too many rows" }, 400);
  const wanted = new Set(names.map((n) => assignmentNameKey(n.trim())));
  try {
    const [rows, links] = await env.DB.batch([
      env.DB.prepare("SELECT account_name FROM account_assignments WHERE user_email = ? AND removed_at IS NULL").bind(user.email),
      env.DB.prepare("SELECT DISTINCT account_name FROM user_links WHERE user_email = ? AND removed_at IS NULL").bind(user.email),
    ]);
    const nowIso = new Date().toISOString();
    const mine = rows.results.map((r) => r.account_name).filter((n) => wanted.has(assignmentNameKey(n)));
    const linked_ = links.results.map((r) => r.account_name).filter((n) => wanted.has(assignmentNameKey(n)));
    const statements = [
      ...mine.flatMap((n) => [logRemove(env, nowIso, user.email, user.email, n), env.DB.prepare(
        "UPDATE account_assignments SET removed_at = ? WHERE user_email = ? AND account_name = ? AND removed_at IS NULL")
        .bind(nowIso, user.email, n)]),
      ...linked_.map((n) => env.DB.prepare(
        "UPDATE user_links SET removed_at = ?, updated_at = ? WHERE user_email = ? AND account_name = ? AND removed_at IS NULL")
        .bind(nowIso, nowIso, user.email, n)),
    ];
    if (statements.length) await env.DB.batch(statements);
    return json({ ok: true, removed: mine });
  } catch (err) {
    console.error(`self-remove: ${err?.message || err}`);
    return json({ error: "unavailable" }, 503);
  }
}

