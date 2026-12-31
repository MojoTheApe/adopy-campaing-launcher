// JCloudFront records: parsing, normalization and the page-settings-v1 fingerprint (ACL-3623).
// Ported from the Python MCP reference. Fingerprints must match it byte for byte, so the Python rules
// for JSON numbers, key order, whitespace and URL splitting are reproduced here on purpose.

export const PROFILE = "page-settings-v1";
const FEATURES = ["autoplay_video", "cookie_policy_popup", "misrepresentation"];
const SETTINGS = ["page_type", "video_id", "exit_intent_type", "exit_splash_message", "back_button_uri",
  "ty_popup", "jquery_version"];

/** The upstream request failed or its data is unusable. `status` is the HTTP status, when there is one. */
export class CheckError extends Error {
  constructor(message, { status = 0, retryAfter = 0 } = {}) {
    super(message);
    this.status = status;
    this.retryAfter = retryAfter;
  }
}

/** A JSON number a JS number cannot represent the way Python prints it: a float or a big integer. */
class Num {
  constructor(source) {
    this.value = Number(source);
    this.text = /^-?\d+$/.test(source) ? BigInt(source).toString() : floatText(this.value);
  }
}

// Python repr(float): the same shortest digits as JS, other exponent rules.
function floatText(n) {
  if (!Number.isFinite(n)) return n > 0 ? "Infinity" : "-Infinity";
  const sign = n < 0 || Object.is(n, -0) ? "-" : "";
  const [mantissa, power] = Math.abs(n).toExponential().split("e");
  const digits = mantissa.replace(".", "");
  const exp = Number(power);
  if (exp < -4 || exp >= 16) {
    return `${sign}${mantissa}e${exp < 0 ? "-" : "+"}${String(Math.abs(exp)).padStart(2, "0")}`;
  }
  if (exp < 0) return `${sign}0.${"0".repeat(-exp - 1)}${digits}`;
  const whole = digits.slice(0, exp + 1).padEnd(exp + 1, "0");
  return `${sign}${whole}.${digits.slice(exp + 1) || "0"}`;
}

/** JSON.parse where only integer literals become JS numbers, so `typeof x === "number"` means a Python int. */
export function parseJson(text) {
  return JSON.parse(text, (_key, value, context) => {
    if (typeof value !== "number") return value;
    const plain = /^-?\d+$/.test(context.source) && Number.isSafeInteger(value);
    return plain ? value + 0 : new Num(context.source);
  });
}

function byCodePoint(a, b) {
  const x = Array.from(a), y = Array.from(b);
  for (let i = 0; i < Math.min(x.length, y.length); i++) {
    if (x[i] !== y[i]) return x[i].codePointAt(0) - y[i].codePointAt(0);
  }
  return x.length - y.length;
}

/** Python json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")). */
export function canonicalJson(value) {
  if (value instanceof Num) return value.text;
  if (Array.isArray(value)) return `[${value.map(canonicalJson).join(",")}]`;
  if (value && typeof value === "object") {
    const keys = Object.keys(value).sort(byCodePoint);
    return `{${keys.map((k) => `${JSON.stringify(k)}:${canonicalJson(value[k])}`).join(",")}}`;
  }
  return JSON.stringify(value ?? null);
}

export async function sha256(text) {
  const bytes = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)));
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

const SPACE = "[\\t-\\r\\x1c-\\x20\\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000]+";
const EDGES = new RegExp(`^${SPACE}|${SPACE}$`, "g");
export const strip = (s) => s.replace(EDGES, "");
export const fold = (s) => s.toLowerCase().replace(/ß/g, "ss").replace(/ς/g, "σ");
const clip = (s, limit) => Array.from(s).slice(0, limit).join("");
const isRecord = (v) => !!v && typeof v === "object" && !Array.isArray(v) && !(v instanceof Num);

function truthy(v) {
  if (v instanceof Num) return v.value !== 0;
  if (Array.isArray(v)) return v.length > 0;
  return isRecord(v) ? Object.keys(v).length > 0 : !!v;
}

/** The host name of a landing, checked and in lower case. */
export function domainName(value) {
  const name = strip(value).toLowerCase().replace(/\.+$/, "");
  const parts = name.split(".");
  if (name.length > 253 || parts.length < 2 || parts.some((p) => p.length > 63 || !/^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$/.test(p))) {
    throw new CheckError("domain");
  }
  return name;
}

/** `host/path` without scheme, query, fragment or trailing slash. `new URL` is not used: it rewrites paths. */
export function landingUri(value) {
  if (typeof value !== "string") throw new CheckError("url");
  let text = strip(value);
  if (!text.includes("://")) text = "https://" + text;
  text = text.replace(/^[\x00-\x20]+/, "").replace(/[\t\r\n]/g, "");
  const match = /^https?:\/\/([^/?#]*)([^?#]*)/i.exec(text);
  if (!match) throw new CheckError("url");
  const at = match[1].lastIndexOf("@");
  if (at > 0 && match[1].slice(0, at) !== ":") throw new CheckError("url");
  const [host, port = ""] = match[1].slice(at + 1).split(/:(.*)/s);
  if (!/^0*$/.test(port)) throw new CheckError("url");
  return domainName(host) + match[2].replace(/\/+$/, "");
}

const rowUrl = (row) => [row.funnel_url, row.funnel_uri].find(truthy) ?? "";

/** The list of records in an upstream answer. */
export function rowsOf(body) {
  let data = body.data;
  if (isRecord(data)) data = "list" in data ? data.list : "id" in data ? [data] : null;
  if (!Array.isArray(data) || !data.every(isRecord)) throw new CheckError("format");
  return data;
}

function language(row) {
  const code = isRecord(row.language) ? row.language.iso1 : row.language;
  return typeof code === "string" ? fold(strip(code)) || null : null;
}
const template = (row) => (typeof row.funnel_template === "string" ? strip(row.funnel_template) || null : null);

function short(value, limit = 160) {
  if (typeof value === "string") return clip(value, limit);
  return typeof value === "number" || typeof value === "boolean" ? value : null;
}

/** The public fields of a landing, or null when it has no usable ID or URL. */
export function landingCard(row) {
  let uri;
  try { uri = landingUri(rowUrl(row)); } catch { return null; }
  if (typeof row.id !== "number" || row.id <= 0) return null;
  const slash = uri.indexOf("/");
  const state = row.funnels_status;
  const stocks = Array.isArray(row.stock_id_list) ? row.stock_id_list : [];
  return {
    id: row.id, title: short(row.title),
    url: `${/^http:/i.test(strip(rowUrl(row))) ? "http" : "https"}://${uri}`,
    status: short(isRecord(state) ? state.name : state),
    stock_ids: stocks.slice(0, 20).filter((v) => ["number", "string"].includes(typeof v) && /^\d+$/.test(v)).map(Number),
    template: template(row), domain: slash < 0 ? uri : uri.slice(0, slash), path: slash < 0 ? "/" : uri.slice(slash),
    language: language(row), page_type: typeof row.page_type === "string" ? row.page_type : null,
  };
}

function enabled(value) {
  const v = value instanceof Num ? value.value : value;
  if (v === true || v === 1 || v === "1" || v === "true") return true;
  if (v === false || v === 0 || v === "0" || v === "false") return false;
  return null;
}

/** The comparison key of a card, or null when the card lacks the data to compare it. */
export async function landingConfiguration(row) {
  const layout = template(row);
  let attributes = row.funnel_atts;
  if (!layout || !Array.isArray(attributes) || !("content" in row)) return null;
  // Plain attribute names are a set; the order of expressions may matter, so it is kept.
  if (attributes.every((v) => typeof v === "string" && /^[\p{L}\p{N}]+$/u.test(v.replace(/[_-]/g, "")))) {
    attributes = [...new Set(attributes)].sort(byCodePoint);
  }
  const features = Object.fromEntries(FEATURES.map((k) => [k, enabled(row[k])]));
  const settings = Object.fromEntries(SETTINGS.map((k) => [k, row[k] ?? null]));
  const id = await sha256(canonicalJson({ profile: PROFILE, template: layout, language: language(row), attributes,
    content: row.content, features, settings }));
  return {
    profile: PROFILE, id, features, attribute_count: attributes.length, content_override: truthy(row.content),
    has_video: truthy(settings.video_id),
    exit_intent_type: typeof settings.exit_intent_type === "string" ? settings.exit_intent_type : null,
  };
}
