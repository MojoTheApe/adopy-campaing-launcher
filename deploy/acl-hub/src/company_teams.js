// ACL-3556: GET /v1/company-teams — команды и байеры компании для фильтра трафика на Home.
// Читает любой активный юзер и получает один и тот же ответ. Только чтение.
// Email, роли, аккаунты и назначения не отдаются. match = sha256("acl-company-teams:" + email):
// сервер приложения по нему находит имя из статистики (web-карта BI знает email), в браузер он не уходит.
// ACL-3593: у тимлида без своей явной команды его список «My buyers» (lead_watch) тоже показывается командой.
// Это только фильтр: прав эта команда не даёт и в базе не хранится.
import { json } from "./respond.js";
import { sha256hex } from "./auth.js";
import { userFromRequest } from "./users.js";

const PRIVATE = { "cache-control": "no-store" };
export const reply = (body, status = 200) => json(body, status, PRIVATE);
export const ROLES = ["admin", "team_lead", "buyer"];
export const matchOf = (email) => sha256hex(`acl-company-teams:${email.toLowerCase()}`);

const TEAMS = "SELECT id, name FROM teams WHERE archived_at IS NULL ORDER BY name COLLATE NOCASE, id";
const BUYERS = "SELECT u.email, u.name, t.id AS team_id FROM users u "
  + "LEFT JOIN team_memberships m ON m.user_email = u.email AND m.removed_at IS NULL "
  + "AND (m.team_role = 'member' OR (m.team_role = 'lead' AND u.role = 'team_lead')) "
  + "LEFT JOIN teams t ON t.id = m.team_id AND t.archived_at IS NULL "
  + "WHERE u.disabled = 0 AND u.role IN ('buyer', 'team_lead') "
  + "ORDER BY u.name COLLATE NOCASE, u.email, t.name COLLATE NOCASE, t.id";

const WATCHED = "SELECT l.email AS lead_email, l.name AS lead_name, b.email AS email FROM lead_watch w "
  + "JOIN users l ON l.email = w.lead_email JOIN users b ON b.email = w.buyer_email "
  + "WHERE w.removed_at IS NULL AND b.email <> l.email AND l.disabled = 0 AND l.role = 'team_lead' "
  + "AND b.disabled = 0 AND b.role IN ('buyer', 'team_lead') AND NOT EXISTS (SELECT 1 FROM team_memberships m "
  + "JOIN teams t ON t.id = m.team_id WHERE m.user_email = l.email AND m.team_role = 'lead' "
  + "AND m.removed_at IS NULL AND t.archived_at IS NULL)";

// Имя, в котором лежит адрес почты, не отдаём.
export const displayName = (name) => {
  const text = String(name ?? "").trim();
  return text && !text.includes("@") ? text : null;
};

// Двоеточия в id явной команды не бывает (TEAM_ID в team_memberships.js), поэтому id не пересекаются.
async function addWatchTeams(rows, people, teams) {
  const leads = new Map();
  for (const row of rows) {
    const name = displayName(row.lead_name);
    if (!name) continue;
    if (!leads.has(row.lead_email)) leads.set(row.lead_email, { name: `${name}'s team`, members: [row.lead_email] });
    leads.get(row.lead_email).members.push(row.email);
  }
  for (const [email, lead] of leads) {
    const id = `lead:${(await sha256hex(`acl-company-teams:lead:${email.toLowerCase()}`)).slice(0, 32)}`;
    teams.push({ id, name: lead.name });
    for (const member of lead.members) people.get(member).team_ids.push(id);
  }
  if (leads.size) teams.sort((a, b) => a.name.toLowerCase().localeCompare(b.name.toLowerCase()));
}

export async function handleCompanyTeams(request, env) {
  try {
    const actor = await userFromRequest(request, env);
    if (!actor || !ROLES.includes(actor.role)) return reply({ error: "unauthorized" }, 401);
    const [teams, rows, watched] = await env.DB.batch(
      [env.DB.prepare(TEAMS), env.DB.prepare(BUYERS), env.DB.prepare(WATCHED)]);
    const people = new Map();
    for (const row of rows.results) {
      if (!people.has(row.email)) people.set(row.email, { name: displayName(row.name), team_ids: [] });
      if (row.team_id) people.get(row.email).team_ids.push(row.team_id);
    }
    const list = teams.results.map((t) => ({ id: t.id, name: t.name }));
    await addWatchTeams(watched.results, people, list);
    const buyers = await Promise.all([...people].map(async ([email, person]) => ({
      match: await matchOf(email), ...person,
    })));
    return reply({ teams: list, buyers });
  } catch (err) {
    console.error(`company-teams: ${err?.message || err}`);
    return reply({ error: "unavailable" }, 503);
  }
}
