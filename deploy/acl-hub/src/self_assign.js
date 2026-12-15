// ACL-3243: байер сам добавляет себе аккаунты (POST /v1/my-accounts/add {rows}, ключ юзера).
// Хаб — главный список назначений, карта машины — копия (ACL-3163, решение владельца Q3/Q4).
// По каждой строке: активна у другого юзера (имя без учёта регистра) → taken с его именем (без почты);
// активна у самого юзера → already_mine (строку не трогаем); иначе → added (assigned_by = сам юзер).
// Частичный успех разрешён; плохие строки — 400 без записи.
import { json } from "./respond.js";
import { userFromRequest, validRows } from "./users.js";
import { logSelfAdd } from "./assignment_log.js";
import { assignmentNameKey, selfAddAvailable } from "./account_names.js";

export const SELF_ADD_MAX_ROWS = 500;

// Вставка с условием в самом SQL: если между проверкой и записью аккаунт успел взять другой юзер,
// строка не пишется (changes = 0). Своя снятая строка возвращается; своя активная не перезаписывается.
export function selfAddStatements(env, email, rows, nowIso) {
  return rows.map((r) => {
    const available = selfAddAvailable(r.account_name);
    return env.DB.prepare(
      "INSERT INTO account_assignments (user_email, account_name, ad_account_id, page_id, page_name, country, "
      + "multilogin_instance, folder_id, profile_id, assigned_by, assigned_at, removed_at) "
      + "SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL "
      + "WHERE " + available.sql + " "
      + "ON CONFLICT (user_email, account_name) DO UPDATE SET ad_account_id = excluded.ad_account_id, "
      + "page_id = excluded.page_id, page_name = excluded.page_name, country = excluded.country, "
      + "multilogin_instance = excluded.multilogin_instance, folder_id = excluded.folder_id, "
      + "profile_id = excluded.profile_id, assigned_by = excluded.assigned_by, "
      + "assigned_at = excluded.assigned_at, removed_at = NULL "
      + "WHERE account_assignments.removed_at IS NOT NULL",
    ).bind(email, r.account_name, r.ad_account_id, r.page_id, r.page_name, r.country, r.multilogin_instance,
      r.folder_id, r.profile_id, email, nowIso, ...available.args);
  });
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
  for (const r of results) {
    const k = assignmentNameKey(r.account_name);
    if (!wanted.has(k)) continue;
    const prev = out.get(k);
    if (r.user_email === email) { if (!prev) out.set(k, { mine: true }); }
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
  if (v.rows.length > SELF_ADD_MAX_ROWS) return json({ error: "too many rows" }, 400);
  // Одно имя дважды (без учёта регистра) — одна строка и один ответ, по первому вхождению.
  const seen = new Set();
  const rows = v.rows.filter((r) => {
    const k = r.account_name.toLowerCase();
    if (seen.has(k)) return false;
    seen.add(k);
    return true;
  });
  let holders;
  try {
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
    if (holder) results.push(verdict(r.account_name, holder));
    else { results.push(null); toWrite.push({ row: r, at: results.length - 1 }); }
  }
  if (toWrite.length) {
    let res;
    try {
      // ACL-3249: перед каждой вставкой — строка журнала self_add с тем же условием, в том же batch.
      const nowIso = new Date().toISOString();
      const writes = selfAddStatements(env, user.email, toWrite.map((w) => w.row), nowIso);
      const out = await env.DB.batch(toWrite.flatMap((w, i) => [logSelfAdd(env, nowIso, user.email, w.row.account_name),
        writes[i]]));
      res = out.filter((_, i) => i % 2 === 1);
    } catch (err) {
      console.error(`self-add: batch of ${toWrite.length} rows failed: ${err?.message || err}`);
      return json({ error: "write failed" }, 500);
    }
    const lost = toWrite.filter((w, i) => {
      if (!res[i]?.meta?.changes) return true;
      results[w.at] = { account_name: w.row.account_name, status: "added" };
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
  for (const { at, first, name } of otherSpellings) {
    const result = results[first];
    results[at] = { ...result, account_name: name, status: result.status === "added" ? "already_mine" : result.status };
  }
  const count = (s) => results.filter((r) => r.status === s).length;
  return json({ ok: true, results, added: count("added"), already_mine: count("already_mine"), taken: count("taken"),
    retry: count("retry") });
}
