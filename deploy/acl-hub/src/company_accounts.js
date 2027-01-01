// ACL-3633: GET /v1/company-accounts — назначенные аккаунты байеров компании, для аккаунтов без спенда на Home.
// Читает любой активный юзер и получает один и тот же ответ. Только чтение.
// Отдаются только имя аккаунта, страна, match и имя байера (как в company_teams.js).
// Страны — из назначения и из user_links, где лежат поставленные в ACM (как в team.js): по строке на страну.
// Страна назначения, которую байер снял в ACM, не отдаётся (ACL-3651, countries.js).
import { userFromRequest } from "./users.js";
import { countriesOf } from "./countries.js";
import { displayName, matchOf, reply, ROLES } from "./company_teams.js";

const ACCOUNTS = "SELECT u.email, u.name, a.account_name, a.country, a.assigned_at, l.value AS linked, "
  + "l.removed_at AS linked_off FROM account_assignments a "
  + "JOIN users u ON u.email = a.user_email "
  + "LEFT JOIN user_links l ON l.user_email = a.user_email AND l.account_name = a.account_name "
  + "AND l.kind = 'country' "
  + "WHERE a.removed_at IS NULL AND u.disabled = 0 AND u.role IN ('buyer', 'team_lead') "
  + "ORDER BY a.account_name COLLATE NOCASE, u.email, l.value";

export async function handleCompanyAccounts(request, env) {
  try {
    const actor = await userFromRequest(request, env);
    if (!actor || !ROLES.includes(actor.role)) return reply({ error: "unauthorized" }, 401);
    const { results } = await env.DB.prepare(ACCOUNTS).all();
    const matches = new Map();
    const found = new Map();                 // байер и аккаунт → { строка, страны }
    for (const row of results) {
      // Имя или страна, в которых лежит адрес почты, не отдаются.
      const account = displayName(row.account_name);
      if (!account) continue;
      if (!matches.has(row.email)) matches.set(row.email, await matchOf(row.email));
      const id = `${row.email}\n${account.toLowerCase()}`;
      if (!found.has(id)) found.set(id, { account, match: matches.get(row.email), name: displayName(row.name), row, links: [] });
      if (row.linked !== null) found.get(id).links.push({ value: row.linked, removed_at: row.linked_off });
    }
    const accounts = [];
    for (const { account, match, name, row, links } of found.values()) {
      const countries = new Map();
      for (const country of countriesOf(row, links).map(displayName)) {
        if (country && !countries.has(country.toLowerCase())) countries.set(country.toLowerCase(), country);
      }
      for (const country of countries.size ? countries.values() : [""]) accounts.push({ account, country, match, name });
    }
    return reply({ accounts });
  } catch (err) {
    console.error(`company-accounts: ${err?.message || err}`);
    return reply({ error: "unavailable" }, 503);
  }
}
