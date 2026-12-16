import test from "node:test";
import assert from "node:assert/strict";
import worker from "../src/index.js";
import { makeUserKey } from "../src/users.js";

const env = { USER_KEY_SECRET: "fixture", JCLOUD_MCP_ENABLED: "1", JCLOUD_MCP_URL: "https://catalog.example/mcp",
  JCLOUD_MCP_TOKEN: "server-only-test", DB: { prepare: () => ({ bind: email => ({
    first: async () => ({ email, disabled: email.startsWith("disabled") }) }) }) } };

async function search(body, email = "employee@example.org", config = env) {
  const { key } = await makeUserKey(env, email, Math.floor(Date.now()/1000));
  return worker.fetch(new Request("https://hub.example/v1/jcloud/search", { method: "POST",
    headers: { authorization: "Bearer " + key }, body: JSON.stringify(body) }), config);
}
const body = { tool: "search_landing_catalog", args: { query: "i_1_sa", kind: "variant",
  page: 1, page_size: 20, group_by: "configuration" } };

test("reject disabled employees, arbitrary tools, oversized pages and unknown arguments", async () => {
  assert.equal((await search(body, "disabled@example.org")).status, 401);
  assert.equal((await search({ ...body, tool: "write" })).status, 400);
  for (const extra of [{ page_size: 90 }, { url: "evil" }, { stock_ids: [-1] }])
    assert.equal((await search({ ...body, args: { ...body.args, ...extra } })).status, 400);
  assert.equal((await search(body, undefined, { ...env, JCLOUD_MCP_TOKEN: "" })).status, 503);
});

test("initialize, SSE, safe projection, close", async t => {
  const calls = [];
  t.mock.method(globalThis, "fetch", async (url, opts) => {
    assert.equal(url, env.JCLOUD_MCP_URL);
    assert.equal(opts.headers.get("authorization"), "Bearer " + env.JCLOUD_MCP_TOKEN);
    assert.equal(opts.redirect, "error");
    if (opts.method === "DELETE") { calls.push("close"); return new Response(null); }
    const msg = JSON.parse(opts.body);
    calls.push(msg.method);
    if (msg.id === 1) return Response.json({ id: 1, result: { protocolVersion: "2025-06-18" } },
      { headers: { "mcp-session-id": "sid" } });
    assert.equal(opts.headers.get("mcp-session-id"), "sid");
    if (!msg.id) return new Response(null, { status: 202 });
    assert.deepEqual(msg.params.arguments, body.args);
    const result = { structuredContent: { items: [{ id: 42, private: env.JCLOUD_MCP_TOKEN }] } };
    return new Response("data: " + JSON.stringify({ id: 2, result }) + "\r\n\r\n",
      { headers: { "content-type": "text/event-stream" } });
  });
  const response = await search(body);
  assert.equal(response.status, 200);
  assert.deepEqual((await response.json()).items, [{ representative: { id: 42 }, configuration: {} }]);
  assert.deepEqual(calls, ["initialize", "notifications/initialized", "tools/call", "close"]);
});

test("reject missing session and oversized request", async () => {
  const anonymous = new Request("https://hub.example/v1/jcloud/search", { method: "POST" });
  assert.equal((await worker.fetch(anonymous, env)).status, 401);
  assert.equal((await search({ padding: "a".repeat(8193) })).status, 413);
});

test("stocks only expose names and IDs, upstream errors are private", async t => {
  const query = { tool: "find_stocks", args: { query: "abc" } };
  const mock = t.mock.method(globalThis, "fetch", async (_, opts) => {
    const { id } = JSON.parse(opts.body);
    if (id === 1) return Response.json({ id, result: { protocolVersion: "2025-06-18" } });
    if (!id) return new Response(null, { status: 202 });
    return Response.json({ id, result: { structuredContent: { stocks: [
      { name: "abc", id: 7, extra: env.JCLOUD_MCP_TOKEN }] } } });
  });
  assert.deepEqual((await (await search(query)).json()).stocks, [{ name: "abc", id: 7 }]);
  mock.mock.mockImplementation(async () => new Response(env.JCLOUD_MCP_TOKEN, { status: 401 }));
  const failed = await search(query);
  assert.equal(failed.status, 502);
  assert.deepEqual(await failed.json(), { error: "upstream" });
});

test("inactive or unsafe configuration makes no upstream request", async t => {
  const fetchMock = t.mock.method(globalThis, "fetch", async () => assert.fail("unexpected network"));
  for (const config of [{ JCLOUD_MCP_ENABLED: "0" }, { JCLOUD_MCP_TOKEN: " " },
    { JCLOUD_MCP_URL: "http://catalog.example/mcp" }, { JCLOUD_MCP_URL: "https://catalog.example/mcp?key=abc" }]) {
    const response = await search(body, undefined, { ...env, ...config });
    assert.equal(response.status, 503);
    assert.equal(response.headers.get("cache-control"), "no-store");
  }
  assert.equal(fetchMock.mock.callCount(), 0);
});

test("upstream timeout returns a fixed error", async t => {
  t.mock.method(globalThis, "fetch", async (_, opts) => {
    assert.ok(opts.signal instanceof AbortSignal);
    throw new DOMException("private upstream detail", "TimeoutError");
  });
  const response = await search(body);
  assert.equal(response.status, 504);
  assert.deepEqual(await response.json(), { error: "timeout" });
});
