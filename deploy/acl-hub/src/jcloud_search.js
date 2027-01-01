// Landing and stock search over the JCloudFront API (ACL-3623). The rules are those of the MCP reference.
// A large search spans several Hub requests: D1 keeps the pages and cards already read, and every request
// continues from there within the limits of JCloudApi, answering `pending` until the result is complete.
import { CheckError, PROFILE, canonicalJson, domainName, fold, landingCard, landingConfiguration, landingUri, rowsOf,
  sha256, strip } from "./jcloud_records.js";

const PAGE_SIZE = 50;
const MAX_CATALOG = 20000;
const MAX_CONFIGURATIONS = 2500;
const CATALOG_MS = 600_000;
const LOADING_MS = 300_000;   // a partial read without progress for this long is started again
const PARTIAL_MS = 1_800_000; // a partial read is never older than this, so pauses cannot keep stale pages alive
const CARD_MS = 1_800_000;
const GONE_MS = 600_000;      // a removed card; shorter would keep a search with many of them pending
const RETRY_S = 30;
const LEASE_MS = 30_000;
const PENDING_S = 3;
const READ_PAGES = 100;
const SAVE_PAGES = 10;        // a D1 parameter holds at most 2 MB

/** An answer the caller must see: its code and, when a repeat makes sense, the pause before it. */
class SearchError extends Error {
  constructor(code, retry = null) { super(code); this.code = code; this.retry = retry; }
}

const upstream = (err) => {
  if (!(err instanceof CheckError)) return err;
  if (err.message === "refused") return new SearchError("upstream_error", err.retryAfter);
  return new SearchError("upstream_error", Math.min(300, Math.max(RETRY_S, Math.ceil(err.retryAfter))));
};
const gone = (err) => err instanceof CheckError && (err.status === 404 || err.status === 410);
const parse = (text) => (text === null ? null : JSON.parse(text));

export async function findStocks(api, raw) {
  const query = fold(strip(raw));
  try {
    if (!query || Array.from(query).length > 100) throw new CheckError("query");
    const found = [];
    for (const row of rowsOf(await api.get("stocks"))) {
      const name = row.name || row.title;
      if (typeof name === "string" && /^\d+$/.test(String(row.id)) && fold(name).includes(query)) {
        found.push({ id: Number(row.id), name });
      }
    }
    const exact = found.filter((s) => fold(s.name) === query);
    const matches = exact.length ? exact : found;
    return { ok: true, matches: matches.length, stocks: matches.slice(0, 8) };
  } catch (err) {
    if (err instanceof CheckError && err === api.refusal) {
      return { ok: false, error: { code: "upstream_error", retry_after_seconds: err.retryAfter, paused: true } };
    }
    if (err instanceof CheckError) return { ok: false, error: {} };
    throw err;
  }
}

class Search {
  constructor(db, api) { this.db = db; this.api = api; this.owner = crypto.randomUUID(); this.leased = null; }

  // ── cards ──
  async readCard(id) {
    const now = Date.now();
    try {
      const rows = rowsOf(await this.api.get(`funnels/${id}`)).filter((row) => row.id === id);
      if (rows.length !== 1) return { id, landing: null, configuration: null, error: null, expires: now + GONE_MS };
      return { id, landing: landingCard(rows[0]), configuration: await landingConfiguration(rows[0]), error: null,
        expires: now + CARD_MS };
    } catch (err) {
      // A refusal says nothing about the card, so it is not stored with it.
      if (!(err instanceof CheckError) || err === this.api.refusal) throw err;
      const retry = gone(err) ? null : upstream(err).retry;
      return { id, landing: null, configuration: null, error: retry, expires: now + (retry ? retry * 1000 : GONE_MS) };
    }
  }

  async saveCards(cards) {
    if (!cards.length) return;
    await this.db.prepare(`INSERT OR REPLACE INTO jcloud_cards (landing_id, landing, configuration, error_retry, expires_at)
      SELECT value ->> 'id', value ->> 'landing', value ->> 'configuration', value ->> 'error', value ->> 'expires'
      FROM json_each(?)`).bind(JSON.stringify(cards.map((c) => ({ ...c, landing: c.landing && JSON.stringify(c.landing),
      configuration: c.configuration && JSON.stringify(c.configuration) })))).run();
  }

  async loadCards(ids) {
    const { results } = await this.db.prepare(`SELECT landing_id, landing, configuration, error_retry FROM jcloud_cards
      WHERE landing_id IN (SELECT value FROM json_each(?)) AND expires_at > ?`).bind(JSON.stringify(ids), Date.now()).all();
    return new Map(results.map((r) => [r.landing_id, { landing: parse(r.landing), configuration: parse(r.configuration),
      error: r.error_retry }]));
  }

  /** The cards of all `ids`, or null while some are still unread. */
  async cards(ids, scope) {
    const known = await this.loadCards(ids);
    const failed = [...known.values()].find((c) => c.error !== null);
    if (failed) throw new SearchError("upstream_error", failed.error);
    const missing = ids.filter((id) => !known.has(id));
    if (!missing.length) return known;
    if (!await this.lease(scope)) return null;
    const read = [];
    let failure = null;
    await this.api.each(missing, async (id) => {
      const card = await this.readCard(id);
      read.push(card);
      known.set(id, card);
      if (card.error !== null) throw new SearchError("upstream_error", card.error);
    }).catch((err) => { failure = err; });
    await this.saveCards(read);
    if (failure) throw failure;
    return read.length === missing.length ? known : null;
  }

  async source(id) {
    let card = (await this.loadCards([id])).get(id);
    if (!card?.landing) {
      card = await this.readCard(id);
      if (card.error !== null) throw new SearchError("upstream_error", card.error);
      if (!card.landing) throw new SearchError("landing_not_found");
      await this.saveCards([card]);
    }
    if (!card.landing.template) throw new SearchError("template_unavailable");
    return card.landing;
  }

  // ── catalog ──
  /** One Hub request at a time works on a scope; the others answer `pending`. */
  async lease(scope) {
    if (this.leased === scope.key) return true;
    const now = Date.now();
    const { meta } = await this.db.prepare(`INSERT INTO jcloud_catalogs (scope, snapshot_id, expires_at, lease_owner, lease_until)
      VALUES (?, '', 0, ?, ?) ON CONFLICT (scope) DO UPDATE SET lease_owner = excluded.lease_owner,
      lease_until = excluded.lease_until WHERE lease_until < ?`).bind(scope.key, this.owner, now + LEASE_MS, now).run();
    if (meta.changes !== 1) return false;
    this.leased = scope.key;
    return true;
  }

  async release() {
    if (!this.leased) return;
    await this.db.prepare("UPDATE jcloud_catalogs SET lease_until = 0 WHERE scope = ? AND lease_owner = ?")
      .bind(this.leased, this.owner).run();
  }

  state(scope) {
    return this.db.prepare("SELECT * FROM jcloud_catalogs WHERE scope = ? AND expires_at > ?").bind(scope.key, Date.now()).first();
  }

  /** The complete filtered catalog, or null while it is still being read. */
  async catalog(scope) {
    let state = await this.state(scope);
    if (!state?.complete && !state?.error_code) {
      if (!await this.lease(scope)) return null;
      state = await this.state(scope);   // the previous holder may have finished meanwhile
      if (!state?.complete && !state?.error_code) {
        try {
          state = await this.loadCatalog(scope, state);
        } catch (err) {
          const error = upstream(err);
          // A refusal belongs to the Hub or to one person, not to this search: others may continue it.
          if (!(error instanceof SearchError) || this.api.refusal) throw error;
          await this.db.prepare(`UPDATE jcloud_catalogs SET complete = 0, error_code = ?, error_retry = ?, expires_at = ?
            WHERE scope = ? AND lease_owner = ?`).bind(error.code, error.retry,
            Date.now() + (error.retry ?? RETRY_S) * 1000, scope.key, this.owner).run();
          throw error;
        }
        if (!state) return null;
      }
    }
    if (state.error_code) throw new SearchError(state.error_code, state.error_retry);
    const rows = [...(await this.records(state)).values()].filter(Boolean);
    return { asOf: state.as_of, rows, unreadable: state.total - rows.length };
  }

  /** The records read so far by ID; a repeated ID keeps its last record. */
  async records(state) {
    const records = new Map();
    for (let from = 1; from <= state.pages; from += READ_PAGES) {
      const { results } = await this.db.prepare(`SELECT rows FROM jcloud_catalog_pages
        WHERE snapshot_id = ? AND page BETWEEN ? AND ? ORDER BY page`).bind(state.snapshot_id, from, from + READ_PAGES - 1).all();
      for (const { rows } of results) for (const [id, card] of JSON.parse(rows)) records.set(id, card);
    }
    return records;
  }

  async domainId(name) {
    const row = rowsOf(await this.api.get("domains", { page: 1, size: 25, domain: name }))
      .find((r) => String(r.domain || r.name || "").toLowerCase().replace(/\.+$/, "") === name);
    if (typeof row?.id !== "number") throw new CheckError("domain");
    return row.id;
  }

  async loadCatalog(scope, state) {
    const params = { size: PAGE_SIZE, sort: "-id" };
    if (scope.field) params[scope.field] = scope.value;
    if (scope.stock) params["stock_ids[]"] = scope.stock;
    const read = [];
    const readPage = async (page) => {
      const body = await this.api.get("funnels", { page, ...params });
      const rows = rowsOf(body);
      read.push([page, rows.filter((r) => typeof r.id === "number").map((r) => [r.id, landingCard(r)])]);
      return { rows, total: body.pagination?.total };
    };
    if (state) {
      if (state.domain_id) params["domain_ids[]"] = state.domain_id;
    } else {
      const domainId = scope.domain ? await this.domainId(scope.domain) : null;
      if (domainId) params["domain_ids[]"] = domainId;
      const { rows, total } = await readPage(1);
      if (typeof total !== "number" || total < rows.length || (total && !rows.length)) {
        throw new SearchError("upstream_incomplete", RETRY_S);
      }
      if (total > MAX_CATALOG) throw new SearchError("query_too_broad");
      state = { snapshot_id: crypto.randomUUID().replaceAll("-", ""), as_of: new Date(Date.now()).toISOString(), total,
        pages: rows.length ? Math.ceil(total / rows.length) : 0, domain_id: domainId, expires_at: Date.now() + LOADING_MS };
    }
    const { results } = await this.db.prepare("SELECT page FROM jcloud_catalog_pages WHERE snapshot_id = ?")
      .bind(state.snapshot_id).all();
    const have = new Set([...results.map((r) => r.page), ...read.map(([page]) => page)]);
    const missing = Array.from({ length: state.pages }, (_, i) => i + 1).filter((page) => !have.has(page));
    await this.api.each(missing, async (page) => {
      const { rows, total } = await readPage(page);
      if (total !== state.total || !rows.length) throw new SearchError("catalog_changed", RETRY_S);
      have.add(page);
    });
    const complete = missing.every((page) => have.has(page));
    // What was read must outlive a pause, so that the search continues after it.
    const pause = this.api.refusal ? this.api.refusal.retryAfter * 1000 : 0;
    // Until the list is complete, as_of is the time its first page was read.
    if (!complete && (read.length || pause)) {
      state.expires_at = Math.min(Date.now() + LOADING_MS + pause, Date.parse(state.as_of) + PARTIAL_MS);
    }
    if (complete) { state.expires_at = Date.now() + CATALOG_MS; state.as_of = new Date(Date.now()).toISOString(); }
    const parts = Array.from({ length: Math.ceil(read.length / SAVE_PAGES) }, (_, i) => read.slice(i * SAVE_PAGES, (i + 1) * SAVE_PAGES));
    await this.db.batch([
      ...parts.map((part) => this.db.prepare(`INSERT OR REPLACE INTO jcloud_catalog_pages (snapshot_id, page, rows)
        SELECT ?, value ->> 0, value ->> 1 FROM json_each(?)`).bind(state.snapshot_id, JSON.stringify(part))),
      this.db.prepare(`UPDATE jcloud_catalogs SET snapshot_id = ?, as_of = ?, total = ?, pages = ?, domain_id = ?, complete = 0,
        error_code = NULL, error_retry = NULL, expires_at = ? WHERE scope = ? AND lease_owner = ?`)
        .bind(state.snapshot_id, state.as_of, state.total, state.pages, state.domain_id, state.expires_at, scope.key, this.owner),
    ]);
    if (!complete) return null;
    if ((await this.records(state)).size !== state.total) throw new SearchError("upstream_incomplete", RETRY_S);
    await this.db.prepare("UPDATE jcloud_catalogs SET complete = 1 WHERE scope = ? AND lease_owner = ?")
      .bind(scope.key, this.owner).run();
    return state;
  }

  // ── search ──
  /** The answer while work remains. After a refusal polling is pointless, so the caller gets the pause instead. */
  pending(response, stage) {
    if (this.api.refusal) throw upstream(this.api.refusal);
    return { ...response, state: "pending", stage, retry_after_seconds: PENDING_S };
  }

  async run(args) {
    const { kind, page, page_size: size, group_by: groupBy = "none", source_landing_id: sourceId } = args;
    const query = args.query ? strip(args.query) : "";
    const stock = args.stock_ids?.[0] ?? null;
    if (Array.from(query).length > 500) throw new SearchError("invalid_query");
    const source = sourceId ? await this.source(sourceId) : null;
    const plan = queryPlan(query, kind, source);
    const scope = { field: plan.field, value: plan.value, domain: plan.domain, stock };
    scope.key = await sha256(canonicalJson([scope.field, scope.value, scope.domain, scope.stock]));

    const response = { ok: true, catalog_version: "1", profile: PROFILE, source };
    const catalog = await this.catalog(scope);
    if (!catalog) return this.pending(response, "catalog");
    // The upstream filters are hints: every condition is checked again on the returned records.
    let found = catalog.rows.filter((r) => (!plan.domain || r.domain === plan.domain)
      && (!stock || r.stock_ids.includes(stock)) && (!plan.url || landingUri(r.url) === plan.url)
      && (!source || (r.template && fold(r.template) === fold(source.template))));
    let variant = plan.variant;
    if (plan.path) {
      const exact = found.filter((r) => r.path === plan.path);
      if (exact.length || !variant) { found = exact; variant = ""; }
    }
    if (variant) {
      const token = new RegExp(`(?<![a-z0-9])${variant}(?![a-z0-9])`, "i");
      found = found.filter((r) => token.test(r.path));
    }
    found.sort((a, b) => (b.id === sourceId) - (a.id === sourceId) || b.id - a.id);

    response.catalog_as_of = catalog.asOf;
    let { unreadable } = catalog;
    let entries = found;
    if (groupBy === "configuration") {
      if (found.length > MAX_CONFIGURATIONS) throw new SearchError("query_too_broad");
      const cards = await this.cards(found.map((r) => r.id), scope);
      if (!cards) return this.pending(response, "configurations");
      const groups = new Map();
      for (const row of found) {
        const { landing, configuration } = cards.get(row.id);
        if (!landing || landing.template !== row.template || !configuration) { unreadable++; continue; }
        const group = groups.get(configuration.id);
        if (group) group.count++;
        else groups.set(configuration.id, { configuration, representative: landing, count: 1 });
      }
      entries = [...groups.values()];
    }
    // Made of the result alone, so paging survives a reload of the same data.
    const snapshot = (await sha256(canonicalJson([groupBy, size, entries]))).slice(0, 32);
    if (args.snapshot_id && args.snapshot_id !== snapshot) throw new SearchError("snapshot_changed");
    const start = (page - 1) * size;
    return { ...response, state: "ready", complete: unreadable === 0, unclassified_count: unreadable, snapshot_id: snapshot,
      group_by: groupBy, page, page_size: size, total: entries.length,
      matching_landings: groupBy === "configuration" ? entries.reduce((n, g) => n + g.count, 0) : entries.length,
      has_more: start + size < entries.length, items: entries.slice(start, start + size) };
  }
}

/** The upstream filter and the exact local conditions for what was asked. */
function queryPlan(query, kind, source) {
  const plan = { field: null, value: null, domain: null, url: "", path: "", variant: "" };
  if (kind === "url") {
    try { plan.url = landingUri(query); } catch { throw new SearchError("invalid_query"); }
    const slash = plan.url.indexOf("/");
    // JCloudFront takes a path here; some valid host/path values return HTTP 400.
    if (slash < 0) plan.domain = domainName(plan.url);
    else { plan.field = "funnel_uri"; plan.value = plan.url.slice(slash + 1); }
  } else if (kind === "path") {
    const path = query.replace(/^\/+|\/+$/g, "");
    if (!path || /[?#\\]/.test(path) || path.includes("://")) throw new SearchError("invalid_query");
    Object.assign(plan, { field: "funnel_uri", value: path, path: "/" + path });
    if (path.length <= 100 && /^[A-Za-z0-9]+(?:_[A-Za-z0-9]+){2,}$/.test(path)) plan.variant = path;
  } else if (kind === "variant") {
    if (!/^[A-Za-z0-9][A-Za-z0-9_-]{1,99}$/.test(query)) throw new SearchError("invalid_query");
    Object.assign(plan, { field: "funnel_uri", value: query, variant: query });
  } else if (source) {
    Object.assign(plan, { field: "funnel_template", value: source.template });
  }
  return plan;
}

export async function searchLandings(db, api, args) {
  const search = new Search(db, api);
  try {
    return await search.run(args);
  } catch (err) {
    let error = upstream(err);
    if (error instanceof SearchError) {
      // `paused`: the seconds are a real pause, not the default one before repeating a failed read. A parallel
      // read may have failed otherwise: the pause decides both the code and the seconds.
      if (api.refusal) error = upstream(api.refusal);
      const paused = api.refusal ? { paused: true } : {};
      return { ok: false, error: { code: error.code, retry_after_seconds: error.retry, ...paused } };
    }
    throw err;
  } finally {
    await search.release();
  }
}

/** Removes expired results; called by the Hub schedule. */
export async function pruneJCloud(env, now) {
  await env.DB.batch([
    env.DB.prepare("DELETE FROM jcloud_catalogs WHERE expires_at < ? AND lease_until < ?").bind(now, now),
    env.DB.prepare("DELETE FROM jcloud_catalog_pages WHERE snapshot_id NOT IN (SELECT snapshot_id FROM jcloud_catalogs)"),
    env.DB.prepare("DELETE FROM jcloud_cards WHERE expires_at < ?").bind(now),
  ]);
  await env.DB.prepare("DELETE FROM jcloud_limits WHERE expires_at < ?").bind(now).run();
}
