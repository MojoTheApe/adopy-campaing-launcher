import { userFromRequest } from "./users.js";
import { json } from "./respond.js";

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

// Streamable HTTP may return JSON or keep an SSE stream open after the reply.
async function readReply(response, id) {
  if (!response.headers.get("content-type")?.includes("text/event-stream")) return response.json();
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) throw new Error("missing response");
      pending += value;
      if (pending.length > 4_000_000) throw new Error("response limit");
      const events = pending.split(/\r?\n\r?\n/);
      pending = events.pop();
      for (const event of events) {
        const data = event.split(/\r?\n/).filter(s => s.startsWith("data:")).map(s => s.slice(5)).join("\n");
        if (!data) continue;
        const message = JSON.parse(data);
        if (message.id === id) return message;
      }
    }
  } finally {
    await reader.cancel();
  }
}

async function invoke(url, token, tool, args) {
  const headers = new Headers({ authorization: "Bearer " + token, "content-type": "application/json",
    accept: "application/json, text/event-stream" });
  const signal = AbortSignal.timeout(22000);
  async function rpc(method, params, id) {
    const res = await fetch(url, { method: "POST", headers, signal, redirect: "error",
      body: JSON.stringify({ jsonrpc: "2.0", method, params, id }) });
    if (!res.ok) throw new Error("upstream");
    if (id === undefined) { await res.body?.cancel(); return; }
    const msg = await readReply(res, id);
    if (msg.id !== id || !msg.result || msg.result.isError) throw new Error("invalid result");
    if (id === 1 && res.headers.has("mcp-session-id")) headers.set("mcp-session-id", res.headers.get("mcp-session-id"));
    return msg.result;
  }
  try {
    const init = await rpc("initialize", { protocolVersion: "2025-06-18", capabilities: {},
      clientInfo: { name: "acl-hub", version: "1" } }, 1);
    headers.set("mcp-protocol-version", init.protocolVersion);
    await rpc("notifications/initialized", {});
    const result = await rpc("tools/call", { name: tool, arguments: args }, 2);
    return result.structuredContent;
  } finally {
    if (headers.has("mcp-session-id")) {
      await fetch(url, { method: "DELETE", headers, redirect: "error", signal: AbortSignal.timeout(1500) })
        .then(r => r.body?.cancel()).catch(() => {});
    }
  }
}

const pick = (obj, keys) => Object.fromEntries(keys.filter(k =>
  ["number", "boolean", "string"].includes(typeof obj?.[k])).map(k => [k, obj[k]]));

function project(data, tool) {
  if (!data || typeof data !== "object" || Array.isArray(data)) throw new Error("bad data");
  if (data.ok === false) return { ok: false, error: pick(data.error, ["code", "retry_after_seconds"]) };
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
  if (!await userFromRequest(request, env)) return reply({ error: "session" }, 401);
  const token = env.JCLOUD_MCP_TOKEN?.trim();
  if (env.JCLOUD_MCP_ENABLED !== "1" || !token) return reply({ error: "unconfigured" }, 503);
  let url;
  try {
    url = new URL(env.JCLOUD_MCP_URL);
    if (url.protocol !== "https:" || url.username || url.password || url.search || url.hash) {
      return reply({ error: "unconfigured" }, 503);
    }
  } catch {
    return reply({ error: "unconfigured" }, 503);
  }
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
  try {
    const out = project(await invoke(url.href, token, tool, args), tool);
    if (!JSON.stringify(out).includes(token)) return reply(out);
  } catch (error) {
    // Keep upstream headers, errors and bodies private.
    if (error?.name === "TimeoutError") return reply({ error: "timeout" }, 504);
  }
  return reply({ error: "upstream" }, 502);
}
