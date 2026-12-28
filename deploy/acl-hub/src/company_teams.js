// ACL-3556: GET /v1/company-teams — команды и байеры компании для фильтра трафика на Home.
// Читает любой активный юзер и получает один и тот же ответ. Только чтение.
// Email, роли, аккаунты и назначения не отдаются. match = sha256("acl-company-teams:" + email):
// сервер приложения по нему находит имя из статистики (web-карта BI знает email), в браузер он не уходит.
import { json } from "./respond.js";
import { sha256hex } from "./auth.js";
import { userFromRequest } from "./users.js";

const PRIVATE = { "cache-control": "no-store" };
const reply = (body, status = 200) => json(body, status, PRIVATE);

const TEAMS = "SELECT id, name FROM teams WHERE archived_at IS NULL ORDER BY name COLLATE NOCASE, id";
const BUYERS = "SELECT u.email, u.name, t.id AS team_id FROM users u "
  + "LEFT JOIN team_memberships m ON m.user_email = u.email AND m.removed_at IS NULL "
  + "AND (m.team_role = 'member' OR (m.team_role = 'lead' AND u.role = 'team_lead')) "
  + "LEFT JOIN teams t ON t.id = m.team_id AND t.archived_at IS NULL "
  + "WHERE u.disabled = 0 AND u.role IN ('buyer', 'team_lead') "
  + "ORDER BY u.name COLLATE NOCASE, u.email, t.name COLLATE NOCASE, t.id";

// Имя, в котором лежит адрес почты, не отдаём.
const displayName = (name) => {
  const text = String(name ?? "").trim();
  return text && !text.includes("@") ? text : null;
};

export async function handleCompanyTeams(request, env) {
  try {
    const actor = await userFromRequest(request, env);
    if (!actor || !["admin", "team_lead", "buyer"].includes(actor.role)) return reply({ error: "unauthorized" }, 401);
    const [teams, rows] = await env.DB.batch([env.DB.prepare(TEAMS), env.DB.prepare(BUYERS)]);
    const people = new Map();
    for (const row of rows.results) {
      if (!people.has(row.email)) people.set(row.email, { name: displayName(row.name), team_ids: [] });
      if (row.team_id) people.get(row.email).team_ids.push(row.team_id);
    }
    const buyers = await Promise.all([...people].map(async ([email, person]) => ({
      match: await sha256hex(`acl-company-teams:${email.toLowerCase()}`), ...person,
    })));
    return reply({ teams: teams.results.map((t) => ({ id: t.id, name: t.name })), buyers });
  } catch (err) {
    console.error(`company-teams: ${err?.message || err}`);
    return reply({ error: "unavailable" }, 503);
  }
}
