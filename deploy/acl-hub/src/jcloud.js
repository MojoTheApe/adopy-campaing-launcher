import { userFromRequest } from "./users.js";
import { json } from "./respond.js";
import { JCloudApi, apiConfig } from "./jcloud_api.js";
import { findStocks, searchLandings } from "./jcloud_search.js";

const reply = (body, status = 200) => json(body, status, { "cache-control": "no-store" });
const positive = n => Number.isSafeInteger(n) && n > 0;
const text = s => typeof s === "string" && s.trim().length && s.length <= 2048;

function valid(tool, a) {
  if (!a || typeof a !== "object" || Array.isArray(a)) return false;
  if (tool === "find_stocks") return Object.keys(a).length === 1 && text(a.query) && a.query.trim().length >= 2;
  if (tool !== "search_landing_catalog") return false;
  const keys = ["query", "kind", "page", "page_size", "group_by", "stock_ids", "snapshot_id", "source_landing_id"];
  if (Object.keys(a).some(k => !keys.includes(k)) || !positive(a.page)) return false;
  if (a.kind === "url") return text(a.query) && a.page === 1 && a.page_size === 1 && Object.keys(a).length === 4;
  if (a.group_by !== "configuration" || a.page_size !== 20) return false;
  if ("snapshot_id" in a && !text(a.snapshot_id)) return false;
  if ("stock_ids" in a && !(Array.isArray(a.stock_ids) && a.stock_ids.length === 1 && positive(a.stock_ids[0]))) return false;
  if ("query" in a || "kind" in a)
    return text(a.query) && ["variant", "path"].includes(a.kind) && !("source_landing_id" in a);
  return "source_landing_id" in a ? positive(a.source_landing_id) : !!a.stock_ids;
}

const pick = (obj, keys) => Object.fromEntries(keys.filter(k =>
  ["number", "boolean", "string"].includes(typeof obj?.[k])).map(k => [k, obj[k]]));

function project(data, tool) {
  if (!data || typeof data !== "object" || Array.isArray(data)) throw new Error("bad data");
  if (data.ok === false) return { ok: false, error: pick(data.error, ["code", "retry_after_seconds", "paused"]) };
  if (tool === "find_stocks") return { ok: true, ...pick(data, ["matches"]),
    stocks: data.stocks.slice(0, 10).map(s => pick(s, ["id", "name"])) };
  const out = pick(data, ["state", "stage", "retry_after_seconds", "page", "total", "matching_landings",
    "has_more", "snapshot_id", "complete", "unclassified_count"]);
  if (data.state === "pending") return out;
  out.items = data.items.slice(0, 20).map(row => ({
    representative: pick(row.representative ?? row, ["id", "title", "url", "domain", "path", "template",
      "language", "status", "page_type"]),
    ...pick(row, ["count"]), configuration: pick(row.configuration, ["id"]),
  }));
  return out;
}

export async function handleJCloud(request, env) {
  const user = await userFromRequest(request, env);
  if (!user) return reply({ error: "session" }, 401);
  const config = apiConfig(env);
  if (!config) return reply({ error: "unconfigured" }, 503);
  let body;
  try {
    const reader = request.body.getReader();
    const bytes = new Uint8Array(8192);
    let size = 0;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (size + value.length > bytes.length) {
        await reader.cancel();
        return reply({ error: "size" }, 413);
      }
      bytes.set(value, size);
      size += value.length;
    }
    body = JSON.parse(new TextDecoder().decode(bytes.subarray(0, size)));
  } catch { return reply({ error: "invalid" }, 400); }
  const { tool, args } = body ?? {};
  if (!valid(tool, args)) return reply({ error: "invalid" }, 400);
  const api = new JCloudApi(config, env.DB, user.email);
  try {
    const out = project(tool === "find_stocks" ? await findStocks(api, args.query) : await searchLandings(env.DB, api, args), tool);
    const answer = JSON.stringify(out);
    if (!api.secrets().some((s) => answer.includes(JSON.stringify(s).slice(1, -1)))) return reply(out);
    console.error(`jcloud: ${tool} failed (credential in the answer)`);
  } catch (error) {
    // Upstream and database errors stay private: the log gets the operation and a fixed category.
    if (error?.name === "TimeoutError") return reply({ error: "timeout" }, 504);
    const message = String(error?.message);
    const category = /no such (table|column)/i.test(message) ? "missing migration" : /D1_|SQLITE_/.test(message) ? "database" : "internal";
    console.error(`jcloud: ${tool} failed (${category})`);
  }
  return reply({ error: "upstream" }, 502);
}
