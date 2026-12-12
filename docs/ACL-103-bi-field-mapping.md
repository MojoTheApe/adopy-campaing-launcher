# ACL-103 — BI to Stats workbook: field and granularity mapping

Source: MySQL `BI_Export`.`UF.Export` (read-only session, SELECT only). Target: the Stats
workbook schema, so the same pipeline runs (`compute_metrics`, `enrich_structure`).
Code: `src/analysis_agent/bi_stats.py` (`COLUMN_MAP`, `normalize`, `assign_cm`),
`bi_archive.py`, `bi_compare.py`. Connection settings come only from the machine `.env`
(`BI_MYSQL_HOST`, `BI_MYSQL_USER`, `BI_MYSQL_PASSWORD`; optional `BI_MYSQL_PORT`,
`BI_MYSQL_DATABASE`, `BI_MYSQL_TABLE`). They are never logged or shown.

## Fields

| Workbook column | BI column | Type after load | Notes |
|---|---|---|---|
| (CM name) | `CM_ID` | text, `Unknown` when empty | Code mapped to a name by the machine BI manager map (`bi_cm_map.json`, ACL-3162); see CM rules |
| Date | `DATE` | date | Daily label as delivered; source timezone is explicit metadata or unknown |
| Account Alias | `ACCOUNT_ALIAS` | text | The key used to compare with account readings |
| Adset Name | `ADSET_NAME` | text | |
| Ad Title | `AD_TITLE` | text | |
| Ad Asset | `AD_ASSET` | text | |
| Country | `COUNTRY` | text | |
| Variant | `VARIANT` | text | |
| # Leads | `LEADS` | integer, empty counts as 0 | |
| # FTDs | `FTDS` | integer, empty counts as 0 | |
| $ Spend | `SPEND` | decimal as float, empty counts as 0 | Money; currency see below |
| $ Net | `NET` | decimal as float, empty counts as 0 | Money; currency see below |

## Granularity

One BI row is one combination of day, account alias, ad set, ad (title and asset), country,
variant and CM code, with the metrics for that combination. This is read from the columns the
query selects; row uniqueness was not verified against the live table. The table is read in
full on every read (no date bound), then reduced to the workbook schema.

## CM rules

- A code in the machine map `bi_cm_map.json` becomes that manager's name.
- ACL-3162: the map holds employee names, so it lives only in the machine ACL folder
  (`config.paths.get_bi_cm_map_path()`). The repo has `config/bi_cm_map.example.json` only,
  and bundle verification rejects an installation that ships `_internal/config/bi_cm_map.json`.
  Existing installs copy it once from an older install; new computers get it from the
  `BI_CM_<code>` rows of the team connection file (docs/runtime/DELIVERY.md).
- A missing, broken or example map works like an empty map: no crash, rows are left out.
- `Unknown` takes the manager the same account has in its other BI rows (a foreign code on a
  shared account is not assigned to us).
- Remaining unmapped codes stay outside the selected-team mapping and are excluded by
  default; absence from that mapping does not prove their real team. `BI_STATS_ALL_CMS=1` keeps them as `CM <code>`.
- The map was derived from a six-day overlap with the workbook and is to be confirmed
  by BI. Excluded unresolved CM rows remain outside the selected team, with a visible
  incomplete-coverage warning; inference alone does not prove every excluded row is foreign.

## Currency and day boundary (103e)

The original selected BI columns do not establish currency/timezone. Their absence from a
projection does not prove the warehouse has no metadata. On the existing read-only connection,
the reader uses a SELECT against information_schema.COLUMNS to discover optional explicit
`STATS_CURRENCY`, `DATE_TIMEZONE` and `DAY_BOUNDARY` columns. `STATS_CURRENCY` declares the
unit of the source's monetary metrics, including spend and net. An `ACCOUNT_CURRENCY` or
spend-only currency field is deliberately not used to relabel harmonised BI figures or net.
A denied metadata lookup does not hide the statistics: normal SELECT still works and missing
metadata remains unknown. This is supported behavior, not evidence those columns exist live.

- Currency is a canonical three-letter code, independent of its displayed sign. Unknown or
  ambiguous signs are never silently interpreted as USD.
  **Owner decision 2026-10-26 (ACL-2204):** for the BI source and the stats workbook only, rows that
  declare no currency (`BI_CURRENCY` / `STATS_CURRENCY` / the row metadata are empty) are USD: their
  money figures show `$` and the source notice reads `currency: USD (default)`. An explicit declaration
  still wins and is shown with its own code; rows that declare different currencies stay `unknown` and
  are never merged. Per-account Meta reads whose currency Meta does not report are NOT relabelled
  (`currency unknown`, no difference calculated). Time zone and day boundary: see the next bullet.
  USD in some rows plus empty in others (e.g. BI stamped USD, workbook rows empty) resolves to USD and the notice reads
  `currency: USD` without `(default)`: `currency_defaulted` is true only when NO row declares anything.
- **Owner decision 2026-10-27 (ACL-2248):** for the BI source and the stats workbook only, rows that declare no time zone / day boundary (`BI_TIMEZONE` / `STATS_TIMEZONE` / `BI_DAY_BOUNDARY` / `STATS_DAY_BOUNDARY` / `DATE_TIMEZONE` / `DAY_BOUNDARY` empty) use `Asia/Jerusalem` and `calendar_day`. The IANA name is used, never a fixed offset (Israel switches between GMT+2 and GMT+3). The notice reads `time zone: Asia/Jerusalem (default); day boundary: calendar day (default)` and `assumed` is no longer set for them. An explicit value wins and shows without `(default)`; rows declaring different values stay `unknown`. Per-account Meta reads keep their own time zone and are still compared with the source's, so a differing account is `day_boundary_mismatch`. `timezone_defaulted` / `day_boundary_defaulted` mirror `currency_defaulted`.
- Dates remain the delivered BI DATE/calendar labels. Daily aggregates cannot be shifted into
  another timezone without their underlying intraday data; no such shift occurs.
- Explicit machine source-contract declarations can supply `BI_CURRENCY`, `BI_TIMEZONE` and
  `BI_DAY_BOUNDARY`. The corresponding workbook declarations are `STATS_CURRENCY`,
  `STATS_TIMEZONE` and `STATS_DAY_BOUNDARY`. `calendar_day` means the calendar day in the
  stated timezone. Set these only from authentic source metadata/contract, not from the
  account's potentially different unit/timezone. Without a declaration the ACL-2248 defaults apply.
- Missing metadata is visible as unknown/incomplete in the report header, warning and API.
  The historical `BI_ASSUMPTIONS_CONFIRMED` flag cannot create facts and no longer turns a
  guessed USD/day into confirmed metadata. A new live or human approval ceremony is not needed
  to implement this safe state; authentic retained/schema/configuration evidence can supply facts.
- SQLite preserves row source and metadata. Additive migration retains old rows and workbook
  version receipts; old metadata-less rows stay unknown, rather than inheriting today's settings.
- Source table/Net/attribution/Workbench and Home amounts use their retained ISO unit (or
  explicit currency unknown); separate account money and Builder USD budgets are unchanged.
  Available-account amounts retain the source/unit of their own30-day activity window and
  canonical workbook alias, independently of the dates selected in the dashboard. Monetary
  period changes require comparable units/day bases; count changes remain available.
- The header, tooltips and API describe the selected period's actual workbook/BI/mixed rows,
  including during archive failure fallback. Archive is storage, not a new upstream provider.

## Source versus account figures (103d)

The collapsed **Saved source/account check** block that used to sit beneath the Account
map header was removed from the dashboard for everyone (ACL-2603): Ctrl+F for an account
name kept expanding it. The `/api/source-vs-account` endpoint is unchanged. Retained
account figures are never substituted from another period, and no Meta metric column or
manual read control is introduced.

`GET /api/source-vs-account?date_from=YYYY-MM-DD&date_to=YYYY-MM-DD` returns, per account alias,
the source spend (BI, archive or workbook, for the period) and the spend read from the account
(`account_spend` readings for the same inclusive period), separately, with per-account source
metadata. Account API currency/timezone is retained from the existing read without an additional
Graph call; display currency remains unchanged. Legacy ambiguous signs retain an unknown ISO code.
The gap (account minus source) and `differs` above0.01 exist only for known matching currency,
timezone and day basis. Missing readings, unknown metadata and confirmed currency/day mismatches
have distinct `comparison_state` values and an empty gap. Both original measured figures remain
available; unknown is not reported as a discrepancy or an artificial zero.
Each supplied date bound filters independently: an open end stays open in the figures
and label. An account figure is comparable only for the exact closed selected period;
a saved single-day reading is not reused for an onward period or Maximum. The API joins
different labels only through the existing explicit account-name rules and only when
the match is unique. Ambiguous identities retain the original figures without a gap.

## Discovery facts and retained history

The author's21October clarification records that BI retains roughly8days and the owner supplied
a year workbook: SQLite accumulates BI days, replaces restated BI days and seeds workbook-only
history once per file version. This remains required. A later BI-window metadata change does not
rewrite the unit of older archived rows. ACL-105/Issue14 period behavior remains intact.

Actual BI unit/day contract, grain uniqueness and CM mapping membership remain unconfirmed in
the retained records; a successful fixture or confirmation flag does not establish them. These
are concrete source facts, not an added owner-only/live/upload acceptance gate. Warehouse access
already answers the access route; an Adverity extract/API key is not required in parallel.
The300s local revision poll and MAX(DATE_INSERTED)/rowcount identify local fetch/revision behavior,
not the upstream ETL cadence. Keep the original discovery questions and known unknowns visible.
