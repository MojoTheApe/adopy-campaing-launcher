// Validators describe only a freshly authorized, complete scoped representation.
import { sha256hex } from "./auth.js";

export async function conditionalJson(request, value) {
  const body = JSON.stringify(value);
  const etag = `"${await sha256hex(body)}"`;
  const headers = { "cache-control": "private, no-store", etag };
  if (request.headers.get("If-None-Match") === etag) return new Response(null, { status: 304, headers });
  return new Response(body, { headers: { ...headers, "content-type": "application/json" } });
}
