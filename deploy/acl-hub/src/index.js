// Хаб телеметрии ACL: роутер Worker.
//
// POST /v1/batch    — машина кладёт сжатую пачку событий (токен библиотеки команды).
// POST /v1/backfill — владелец переносит историю (OWNER_KEY).
// GET  /api/*       — владелец читает события и выводы (OWNER_KEY).
//
// POST /v1/session, GET /v1/my-accounts, POST /v1/my-accounts/seed (ACL-2901), POST /v1/my-accounts/remove и /api/hidden-conversion (ACL-3601), GET/POST /v1/my-settings (ACL-3040), GET /v1/library-access (ACL-2914), POST /v1/my-snapshots (ACL-3244), POST/GET /v1/builds, GET /v1/builds/<id> (ACL-3532), GET /v1/build-history (ACL-3534) — юзеры ACL (ключ юзера); /api/users, /api/assignments* — админ (ACL-2898), /api/assignments* ещё и тимлид для байеров из своего списка (ACL-3242).
// GET/POST /v1/my-watch, GET /v1/company-buyers — тимлид; GET/POST /api/watch?lead_email= — админ (ACL-3242).
// GET /v1/company-teams — любой активный юзер: команды и имена байеров без email и ролей (ACL-3556).
// GET /v1/company-accounts — любой активный юзер: назначенные аккаунты байеров со страной, без email, ролей и профилей (ACL-3633).
// POST /api/assignments/transfer — админ или тимлид: передача аккаунта одним batch, 409 moved (ACL-3247).
// GET /v1/team/overview, /v1/team/accounts, /v1/team/campaigns — тимлид (свой список) и админ: аккаунты байеров по странам и счётчики (ACL-3250).
// GET /api/assignment-log — история назначений, передач и списков: админ всё, тимлид своё и своих байеров (ACL-3249).
// POST /tg/webhook — команды Telegram-бота (секрет webhook).
// POST /v1/bi-ftd — задание BI кладёт FTD по дням (BI_PUSH_KEY, ACL-3160).
// POST /api/digest-preview — владелец: дайджест за вчера сейчас, с пометкой [preview], без дневной отметки (ACL-3160).
// POST /api/refresh — владелец: забрать новые пачки из старого журнала acl-event-log.
//
// Привязка: D1 `DB`. Секреты: `OWNER_KEY`, `TG_BOT_TOKEN`, `TG_WEBHOOK_SECRET`, `LEGACY_LOG_URL`, `LEGACY_READ_KEY`, `BI_PUSH_KEY`. Переменные: `LIBRARY_REPO`,
// `TG_ALLOWED_CHATS`, `HUB_URL`.
import { json } from "./respond.js";
import { handleBackfill, handleBatch } from "./ingest.js";
import { closeTaskRequest, handleApi } from "./api.js";
import { isOwner, sameSecret } from "./auth.js";
import { clearCookie, makeSession, setCookie } from "./session.js";
import { LOGIN_HTML, PAGE_HTML } from "./ui.js";
import { handleWebhook } from "./bot.js";
import { digestPreview, runScheduled } from "./alerts.js";
import { handleLibraryAccess, handleMyAccounts, handleMySettings, handleMySettingsWrite, handleSeed, handleSession, handleUserApi } from "./users.js";
import { handleRefresh } from "./legacy.js";
import { handleMySnapshots, pruneSnapshots } from "./snapshots.js";
import { handleBuilds } from "./builds.js";
import { handleBuildHistory } from "./build_history.js";
import { handleOperationalState, handleOperationalEvent, handleOperationalAudit, pruneOperationalState } from "./operational_state.js";
import { handleSelfAdd, handleSelfRemove } from "./self_assign.js";
import { handleHiddenConversion } from "./hidden_conversion.js";
import { handleBiPush } from "./bi.js";
import { handleAdminWatch, handleCompanyBuyers, handleMyWatch } from "./watch.js";
import { handleTransfer } from "./transfer.js";
import { handleCompanyTeams } from "./company_teams.js";
import { handleCompanyAccounts } from "./company_accounts.js";
import { handleJCloud } from "./jcloud.js";
import { pruneJCloud } from "./jcloud_search.js";
import { handleTeamAccounts, handleTeamCampaigns, handleTeamOverview } from "./team.js";
import { handleAssignmentLog } from "./assignment_log.js";
import { handleExplicitTeams } from "./team_memberships.js";
import { handleInventory } from "./inventory.js";
import { onboarding } from "./web_onboarding.js";
import { handleBuilderScope, handleOperationalScope, handleOperationalAssignment } from "./operational_scope.js";
import { handleOperationalFeed } from "./operational_feed.js";
import { handleBinding } from "./binding.js";
import { deviceExchange } from "./profile_devices.js";
import { handleProfileOwnership } from "./profile_ownership.js";

const html = (body, status = 200, headers = {}) => new Response(body, { status,
  headers: { "content-type": "text/html; charset=utf-8", "cache-control": "no-store", "x-frame-options": "DENY",
    "referrer-policy": "no-referrer", "content-security-policy": "frame-ancestors 'none'", ...headers } });

async function handleLogin(request, env) {
  if (request.method === "GET") return html(LOGIN_HTML());
  let key = "";
  try { key = String((await request.formData()).get("key") || ""); } catch (_) { /* пусто */ }
  if (!(await sameSecret(key, env.OWNER_KEY || ""))) return html(LOGIN_HTML("Wrong key"), 401);
  const value = await makeSession(env, Math.floor(Date.now() / 1000));
  return new Response(null, { status: 303, headers: { location: "/", "set-cookie": setCookie(value) } });
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const { method } = request;
    if (url.pathname === "/login" && (method === "GET" || method === "POST")) return handleLogin(request, env);
    if (method === "POST" && url.pathname === "/logout") {
      return new Response(null, { status: 303, headers: { location: "/login", "set-cookie": clearCookie() } });
    }
    if (method === "GET" && url.pathname === "/") {
      if (!(await isOwner(request, env))) return new Response(null, { status: 302, headers: { location: "/login" } });
      return html(PAGE_HTML);
    }
    if (method === "POST" && url.pathname === "/v1/batch") return handleBatch(request, env, ctx);
    if (method === "POST" && url.pathname === "/tg/webhook") return handleWebhook(request, env);
    if (method === "POST" && url.pathname === "/v1/backfill") return handleBackfill(request, env);
    if (method === "POST" && url.pathname === "/api/refresh") return handleRefresh(request, env);
    if (method === "POST" && url.pathname === "/v1/bi-ftd") return handleBiPush(request, env);
    if (method === "POST" && url.pathname === "/api/digest-preview") {
      if (!(await isOwner(request, env))) return json({ error: "unauthorized" }, 401);
      const sent = await digestPreview(env);
      return json({ ok: sent > 0, sent }, sent > 0 ? 200 : 502);   // Telegram не принял ни в один чат — не «ok»
    }
    if (method === "POST" && url.pathname === "/v1/jcloud/search") return handleJCloud(request, env);
    if (method === "POST" && url.pathname === "/v1/session") return handleSession(request, env);
    if (method === "POST" && url.pathname === "/v1/web-onboarding") return onboarding(request, env);
    if (method === "GET" && url.pathname === "/v1/builder-scope") return handleBuilderScope(request, env);
    if (method === "GET" && url.pathname === "/v1/operational-scope") return handleOperationalScope(request, env);
    if (method === "GET" && url.pathname === "/v1/operational-feed") return handleOperationalFeed(request, env, url);
    if (method === "POST" && url.pathname === "/v1/operational-assignment") return handleOperationalAssignment(request, env);
    if (method === "GET" && url.pathname === "/v1/my-accounts") return handleMyAccounts(request, env);
    if (method === "POST" && url.pathname === "/v1/my-accounts/seed") return handleSeed(request, env);
    if (method === "POST" && url.pathname === "/v1/my-accounts/add") return handleSelfAdd(request, env);
    if (method === "POST" && url.pathname === "/v1/my-accounts/binding") return handleBinding(request, env);
    if (method === "POST" && url.pathname === "/v1/my-accounts/remove") return handleSelfRemove(request, env);
    if (method === "POST" && url.pathname === "/api/hidden-conversion") return handleHiddenConversion(request, env);
    if (method === "GET" && url.pathname === "/v1/my-settings") return handleMySettings(request, env);
    if (method === "POST" && url.pathname === "/v1/my-settings") return handleMySettingsWrite(request, env);
    if (method === "GET" && url.pathname === "/v1/library-access") return handleLibraryAccess(request, env);
    if (method === "POST" && url.pathname === "/v1/my-snapshots") return handleMySnapshots(request, env);
    if ((method === "GET" || method === "POST") && url.pathname === "/v1/builds") return handleBuilds(request, env, url);
    if (method === "GET" && url.pathname === "/v1/build-history") return handleBuildHistory(request, env, url);
    if (method === "GET" && url.pathname.startsWith("/v1/builds/")) return handleBuilds(request, env, url);
    if (method === "GET" && url.pathname === "/v1/operational-state") return handleOperationalState(request, env);
    if (method === "POST" && url.pathname === "/v1/operational-state/events") return handleOperationalEvent(request, env);
    if (method === "GET" && url.pathname === "/v1/operational-state/audit") return handleOperationalAudit(request, env);
    if (method === "POST" && url.pathname === "/v1/profile-device") return deviceExchange(request, env);
    if (method === "POST" && url.pathname === "/v1/profile-ownership") return handleProfileOwnership(request, env);
    if ((method === "GET" && ["/v1/teams", "/api/teams/migration-preview"].includes(url.pathname))
        || (method === "POST" && url.pathname === "/api/teams/memberships")) return handleExplicitTeams(request, env, url);
    if (method === "GET" && url.pathname === "/v1/team/overview") return handleTeamOverview(request, env, url);
    if (method === "GET" && url.pathname === "/v1/team/accounts") return handleTeamAccounts(request, env, url);
    if (method === "GET" && url.pathname === "/v1/team/campaigns") return handleTeamCampaigns(request, env, url);
    if ((method === "GET" || method === "POST") && url.pathname === "/v1/my-watch") return handleMyWatch(request, env);
    if (method === "GET" && url.pathname === "/v1/company-buyers") return handleCompanyBuyers(request, env);
    if (method === "GET" && url.pathname === "/v1/company-teams") return handleCompanyTeams(request, env);
    if (method === "GET" && url.pathname === "/v1/company-accounts") return handleCompanyAccounts(request, env);
    if ((method === "GET" || method === "POST") && url.pathname === "/api/watch") return handleAdminWatch(request, env, url);
    if (method === "POST" && url.pathname === "/api/assignments/transfer") return handleTransfer(request, env);
    if (method === "POST" && ["/api/inventory/reconcile", "/api/inventory/import"].includes(url.pathname)) return handleInventory(request, env, url.pathname.endsWith("/import"));
    if (method === "GET" && url.pathname === "/api/assignment-log") return handleAssignmentLog(request, env, url);
    if (url.pathname.startsWith("/api/")) {
      const res = await handleUserApi(request, env, url);
      if (res) return res;
    }
    if (method === "GET" && url.pathname.startsWith("/api/")) return handleApi(request, env, url);
    if (method === "POST" && url.pathname.startsWith("/api/task-requests/")) return closeTaskRequest(request, env, url);
    return json({ error: "not found" }, 404);
  },

  // Cron: каждые 5 мин — зависшие задания, дайджест за вчера после 09:20 по Израилю, разовое «💰 FTD», меню бота.
  // Чистка снимков аккаунтов (ACL-3244) идёт и без бота; её сбой не мешает дайджесту.
  async scheduled(event, env, ctx) {
    const now = event.scheduledTime || Date.now();
    try { await pruneSnapshots(env, now); } catch (err) { console.error(`snapshots prune: ${err?.message || err}`); }
    try { await pruneJCloud(env, now); } catch (_) { console.error("jcloud prune failed"); }
    try { await pruneOperationalState(env, now); } catch (_) { console.error("operational state prune failed"); }
    await runScheduled(env, event.cron, now);
  },
};
