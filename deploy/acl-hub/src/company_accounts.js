// ACL-3633: GET /v1/company-accounts — назначенные аккаунты байеров компании, для аккаунтов без спенда на Home.
// Читает любой активный юзер и получает один и тот же ответ. Только чтение.
// Отдаются только имя аккаунта, страна, match и имя байера (как в company_teams.js).
import { userFromRequest } from "./users.js";
import { displayName, matchOf, reply, ROLES } from "./company_teams.js";

const ACCOUNTS = "SELECT u.email, u.name, a.account_name, a.country FROM account_assignments a "
  + "JOIN users u ON u.email = a.user_email "
  + "WHERE a.removed_at IS NULL AND u.disabled = 0 AND u.role IN ('buyer', 'team_lead') "
  + "ORDER BY a.account_name COLLATE NOCASE, u.email";

export async function handleCompanyAccounts(request, env) {
  try {
    const actor = await userFromRequest(request, env);
    if (!actor || !ROLES.includes(actor.role)) return reply({ error: "unauthorized" }, 401);
    const { results } = await env.DB.prepare(ACCOUNTS).all();
    const matches = new Map();
    const accounts = [];
    for (const row of results) {
      // Имя или страна, в которых лежит адрес почты, не отдаются.
      const account = displayName(row.account_name);
      if (!account) continue;
      if (!matches.has(row.email)) matches.set(row.email, await matchOf(row.email));
      accounts.push({ account, country: displayName(row.country) || "", match: matches.get(row.email),
        name: displayName(row.name) });
    }
    return reply({ accounts });
  } catch (err) {
    console.error(`company-accounts: ${err?.message || err}`);
    return reply({ error: "unavailable" }, 503);
  }
}
