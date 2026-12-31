# Adopy Campaign Launcher — current system

### Web Builder accounts (ACL-3498)

The Builder offers the ready accounts of the person's own operational scope: a Buyer's own, a Team
Lead's team, all for an Admin. The former cross-team list (ACL-3441, `WEB_BUILDER_ALL_ACCOUNTS`) is no
longer read by the dashboard.
Generate preserves the full assigned name locally and normalizes the provider payload.
ACL-3433: Web Generate requires the current assignment, BI mapping and approved Limited QA requester.
Keitaro manager selection, domain lookup and tracking links separately require an explicit route for the bound CM ID.

ACL is a Windows desktop-installed application with a local web dashboard for
campaign managers. It reads performance data, prepares campaigns and drives
Multilogin's browser through controlled automation. It is not the shared Task
Tracker server, even though a legacy Tracker implementation remains in this repo.

## Components and current behavior

Campaign creation from ACM Web and Desktop exclusively uses Graph API and creates
PAUSED campaigns with verified readback (owner decision 2026-12-19, ACL-3398).
Explicit legacy RPA configuration refuses campaign creation. Graph failure or
uncertainty never dispatches to RPA. The RPA implementation remains for potential
authorized non-creation and account verification work.

- `campaign_bridge/meta_rules.py` carries the sourced ACL-2125 URL, Instant Form
  CTA and conditional placement checks through the existing API pre-upload
  adapter. [Coverage and limitations](META_RULE_COVERAGE.md) distinguish hard
  bounds from recommendations and unknown eligibility. No live calls are added.

- `scripts/acl_ci_minutes.py`: on-demand native Actions execution accounting with
  private GET snapshot replay, using one exact released standalone canonical
  accounting artifact with ACL defaults/privacy and no workflow-engine adoption.
  It distinguishes carried-forward rows from actual
  observed intervals and reports query/period/identity gaps, estimates and current
  storage separately from unknown billing. See [accounting limits and commands](../repository/CI_ACCOUNTING.md).
  It changes no CI trigger, retry budget, admission gate or application runtime.

- `src/meta_campaign_agent/official_token_verifier.py` and
  `scripts/acl_meta_token_probe.py`: explicit standalone official-token application
  inspection. One fixed versioned Graph GET returns typed, sanitized evidence;
  it reads no machine configuration and makes no account/spend/publication calls.
  See [safe diagnostic use](../runtime/OFFICIAL_TOKEN_DIAGNOSTIC.md). This is a
  future connection-flow boundary, not a dashboard connection or readiness check.

- `src/web`, `serve.py`: local dashboard, account/report views, campaign builder,
  machine configuration and update endpoints.
  ACL-2894 adds the DEV-only `/limited-qa` page and same-origin request APIs.
  Managers can submit one to three source LPs, an exact root target, country,
  and an optional Facebook account, then see Jira correlation, execution state,
  and per-LP result URLs without opening Jira. The server keeps one stable
  request/idempotency identity across retry and stores only bounded machine-local
  display history with the existing atomic config-path helpers. The n8n token is
  sent only from the backend and is never rendered or persisted in that history.
  The feature stays disabled unless `ACL_LIMITED_QA_ENV=dev`, a trusted HTTPS
  `acm-dev-` webhook on the allowlisted n8n host, and a non-placeholder token are
  all configured. Missing Facebook account serializes as `null`; targets are
  canonicalized to root domains and arbitrary subdomains are rejected.
  ACL-3019 adds a required Campaign Manager selector (the stats `CM` list, defaulting
  to the logged-in buyer); the server checks the choice against that list and sends
  it as `requester_id`, which the DEV backend maps to the Jira Reporter. DEV machines
  may name the URL and token `ACM_LIMITED_QA_URL`/`ACM_DEV_TOKEN`; `ACL_LIMITED_QA_ENV=dev`
  is still required. The sidebar link appears only while the integration is enabled.
  ACL-3204: DEV, like PROD, never follows a redirect (a 3xx on submit keeps the request `unknown`
  for Retry with the same IDs; on a status read it is a 502), so its token never leaves the DEV host.
  ACL-3189: `ACL_LIMITED_QA_ENV` is `dev` or `prod` (anything else: off). Each environment reads
  only its own variables. PROD calls only `https://maragents.cloud/webhook/acm-prod-limited-qa` and
  its `-status` path (`ACM_PROD_LIMITED_QA_URL`, if set, must equal it), sends only
  `X-ACM-PROD-Token` (`ACM_PROD_TOKEN`, DPAPI-protected like the other machine secrets), never
  follows a redirect, and uses `acm-prod:<request_id>` as the idempotency key. Its `requester_id`
  comes from the machine file `limited_qa_prod_requesters.json`
  (`{"version": 1, "requesters": [{"name": "<CM as in the stats>", "requester_id": "<PROD value>"}]}`,
  installed by the owner, never in git; at most 64 KiB and 100 rows, ids of up to 100 characters
  `[A-Za-z0-9._@:-]` that are not another row's name); a missing or invalid list keeps PROD off, and an
  unlisted manager is refused before any call. PROD rows in the shared history carry `environment` and
  `requester_name` (the Keitaro manager and buyer filter use the name); DEV rows are unchanged. A
  row of the other environment is never polled, resent (409) or a duplicate/busy original; one
  left unfinished is shown as finished without a result, with why (the stored row is unchanged). A token echoed by the automation is replaced by
  `<hidden>` before it is shown, stored or logged. The `DEV` badge on `/limited-qa` shows only in DEV.
  ACL-3112: "Target root domain" is the account's own root domain. Without a saved domain or a
  workbook mapping it falls back to the account's newest successful request in this machine's
  Limited QA history (`domain_source` = `history`, shown as "Last used for this account."); the
  first accepted send saves it on the account. A typed root equal to a source landing's root
  (ccTLD-aware) gets an advisory warning that never disables "Create landing pages".
  ACL-3081: while a request runs, the Generate panel and `/limited-qa` show its steps and
  an elapsed timer with the usual range from this machine's finished requests
  (`static/lqa_progress.js`, shared by both pages; without it they work as before). An
  optional n8n `stage` field is shown when present (a short `[a-z0-9_]` code). Browsers
  poll every 15 s at :07/:22/:37/:52; the server reads n8n status at most once per 10 s
  per request (concurrent polls share one call) in its own two-thread pool, and history
  reads run in the separate `_LQA_POOL`, never in the event loop or the shared
  `asyncio.to_thread` pool.
  ACL-3102: a `succeeded`/`mixed` request is shown as ready only after its landing really opens.
  `src/web/landing_check.py` checks the first 10 `result_urls` (20 s budget, no body read, no proxy):
  only http(s) URLs on the request's own domain that resolve to public addresses, every redirect hop
  checked again (at most 3). The first request carries a unique `acl_check` query (its own CDN cache
  key); a plain request is sent only after the origin answered 2xx, so a 404 is never cached for
  visitors. States: `ok`, `not_ready` (HTTP code or redirect host), `cdn_stale` (origin 2xx, visitors
  get a cached error), `error` (could not check), `skipped` (unsafe or outside the domain). The status
  route of a finished request no longer asks n8n and writes nothing; it starts a due check in its own
  two-thread pool and answers at once (`checking`), and the check saves only `landing_check`.
  Automatic re-checks at most once per 30 s for 30 min after ACL first saw the request ready
  (`ready_seen_at`; pre-upgrade rows up to 7 days old once), then only "Check again"
  (`POST /api/limited-qa/requests/{id}/landing-check`, same 30 s limit). The browser words come from
  `static/lqa_landing.js` (without it the pages work as before). The Keitaro block stays available;
  for a confirmed non-2xx it warns and reads "Create tracking link anyway". `ACL_LQA_LANDING_CHECK=0`
  turns the check off (tests default to off).
  ACL-3177: the Keitaro link is its own block of the Landings row (`static/account_keitaro_link.js`,
  `[data-keitaro-open]`), gated only by Keitaro's config (`keitaro_enabled()`; the routes answer 503 "Keitaro is
  not configured on this machine."), never by LP duplication. URLs: a ready Generate record's `result_urls`
  (offered by the Generate panel through the `acl:lqa-ready` event, or read from the list on opening) or 1–10
  typed by hand; typed URLs are never replaced without "Use". `POST /api/keitaro/tracking-link` and the
  Generate route share one core, `src/web/keitaro_links.py`, with one store `keitaro_links.json` (machine lock
  `keitaro_links.lock`) and one dedup key (account key, country, sorted URLs, manager, domain): the same key
  returns the saved link, a `pending` row is written before every Keitaro call (a pending row older than
  2 min answers 409 `can_force` "may already exist"), `force` makes another link, and a name already used gets
  ` #2`, ` #3`. The Generate record keeps a display copy (`keitaro`). Keitaro routes run in `_KT_POOL`, n8n
  sends/resends in `_LQA_SUBMIT_POOL` (two threads each). A failed n8n send says "did not answer within 35 s"
  (timeout) or "could not be reached" (connection) and logs the request id and the exception class only.
  ACL-3124: a Keitaro link (`https://tkr.<domain>/<alias>`) always carries the Facebook macro query
  (`src/keitaro/fb_query.py`, the non-empty `CAMPAIGN_PARAMETERS` in order, braces not encoded): Generate
  returns it, Save link stores it, publish adds the missing pairs to the website link (Instant Form and other
  links untouched), the `link_tracking` rule blocks a Keitaro link whose `adset_id`/`ad_id` are not the macros,
  and the first start repairs bare links in the account map and the Generate records (`.acl3124-*.bak` first).
  ACL-3225: one account works per country. Requests, reuse and the busy lock are keyed by account + country
  (`limited_qa.country_key` = `country_names.link_country_key`: a code for a known name or code, `UAE`→`AE`,
  `KSA`→`SA`, else the casefolded text); public rows carry `country_key`, and each builder country block
  (`data-country-key`, `data-landings-country-key`) shows only its own requests and Keitaro link; the other
  countries' links are listed read-only ("Other countries of this account", from the map's country links and
  other countries' ready records, also with LP duplication off). A block without a key keeps the old
  account-wide behaviour. The machine map keeps a link per country in the `tracking_links` column (a JSON object
  `{country_key: url}`; the `tracking_link` column stays the account link). Save sends the block's country and
  sets only that entry; a workbook-only account has one Link column, so its link stays shared
  (`per_country: false` with a note). Readers (`get_account_info(country=)`, Excel build per row,
  `validate_plan_rows`, the dashboard publisher, drafts) use the country's own link, an empty one included,
  else the account link as before; the builder marks such an account link "shared by countries" when the
  account has other country links. An unreadable `tracking_links` cell is ignored on reads (warning) and is
  never overwritten (409). The preflight `link_status` is aggregate (a country link counts); the account
  state on the dashboard stays per account. "Create a new link" that Keitaro refuses as a used name answers
  409 `name_taken` (Generate route 400) and keeps the saved link.
  ACL-3100: the body sent to n8n carries `facebook_account` as the BI account name
  (`limited_qa.n8n_account_name` = `keitaro.alias_for` without "Facebook", so n8n, Keitaro and
  BI name one account the same: `KLD_BFM_080 Chile` / `KLD_BFM_ 080` → `MKTOBFM080`,
  `Doc533 EC` → `Doc533`, `Doc 659 - <name>` → `Doc659`; free text without a code such as
  `Main 1`, and a label with no valid alias, is sent as before). The record's top-level `facebook_account` stays the dashboard label (busy guard,
  the panel's own-request filter, Keitaro alias); `record["payload"]` is exactly what was
  sent, and Retry resends it unchanged with the same `idempotency_key` (`acm-dev:<request_id>`,
  PROD `acm-prod:<request_id>`).
  n8n's `jira_issue_url` is kept only for `https://<site>.atlassian.net/browse/<jira_issue_key>`
  (checked on merge and again in every answer); `jira_status` (≤ 60 chars), `error` and
  per-item `result_items[i].error`/`reason` (≤ 300 chars) are plain text. Finished requests show
  "Jira: KEY · status", the reasons, or a "no reason given" line naming the Jira task.
  ACL-3111: the Campaign Manager select on the Generate panel and on `/limited-qa` preselects
  "Logged as", then the machine's `.env` owner; a manual panel choice stays until reload. The
  Keitaro tracking-link step has its own Campaign Manager select (Logged as, else the record's
  requester), fed by the local `GET /api/keitaro/managers` (no Keitaro call, key or LQA config);
  the link, its offer names and groups use the chosen manager, and the saved link keeps
  `requester_id` and `manager` ("Manager: X" in the panel), while the record's own requester (the
  n8n/Jira reporter) is never rewritten. A link Keitaro made but this machine could not save is
  saved only under the manager it was made for. 1106 has no Keitaro setup (it stays in
  `REQUESTER_IDS` and the BI map, so Generate and stats are unchanged). The tracking domain is
  typed, pasted or picked from every active non-admin Keitaro domain (`?all=1`, own team first,
  other teams marked); the server re-validates the id and never creates domains.
  ACL-141 uses queued, labelled page dialogs in place of browser alert/confirm/prompt;
  Escape/Cancel refuse, destructive actions initially focus Cancel, and focus returns
  to the initiating control. Recoverable control errors stay inline. Forms deletion
  also rechecks the row/list after confirmation; existing Page forms remain untouched.
  Manual profile-ID saves and automatic profile links keep refusals beside their
  visible form/list; saved/linked messages follow the real successful response.
  Missing-creative Publish refusals stay inline beside the visible form/footer
  action, preserving the named rows and refusal before submission.
  ACL-142: the account map's Connect step asks for the ad account in an in-page
  dialog instead of a browser prompt. It reads the open profile on opening and
  again on "Read from the open account"; the result (name and `act_` number) is
  shown in an editable field and, because Ads Manager opens the profile's
  default ad account, an unedited read must be ticked as the intended account
  before Connect is enabled. A typed number needs no tick; an empty one connects
  without a number as before. In a country row, `x` takes the account out of
  that country only (confirmed; it stays in ACL and moves to Available
  accounts), and "Remove from ACL" is a separate confirmed action that deletes
  this computer's account-map row and the account's country/asset placements
  (`POST /account-map-remove` with `also_unlink`). The shared sheet, history,
  Meta campaigns and the Multilogin profile are never touched.
  Full removal uses the same case-insensitive account identity as local placements;
  reconnect does not restore old country/asset links. Its confirmations use the
  shared page dialogs and recoverable errors stay beside the originating action.
  ACL-1651 refreshes the Builder creative list on search/window focus (ten-second
  throttle) and once per missed search streak. A miss during the two-second request
  gap waits in the background for its refresh; typing remains available and the
  visible latest query is searched again without switching Image/Video. Selected
  creatives and campaign fields remain unchanged until the user chooses a file.
  ACL-1668 marks selected files missing from a refreshed catalog while retaining
  their names. Publish and Publish all name the affected rows and refuse them;
  publish-time enrichment also checks the file again and reports deletion/rename.
  ACL-1381 keeps ACL-1769's numbered primary-text fields and separately displayed
  headline. Builder search/help and empty/error messages call the shared library
  entries ad texts; internal copy/copy2 fields and submission behavior are unchanged.
  Countries with the existing live activity state show a static 2 px blue vertical
  line at the left of their sidebar row (ACL-1838), including countries opened in
  the account map before their first spend. Inactive countries have no marker;
  the expanded-country background remains a separate selection indication.
- `src/web/builder_drafts.py` and `/api/builder-state`: debounced machine-local
  copies of Builder campaigns, drawer open/wide state and publish-job memory.
  localStorage remains a fast cache; initial reconciliation restores the newer
  copy and backs up displaced data. Atomic writes use the shared ACL config path
  and machine lock, preserving corrupt files before replacement. Each document
  serializes normal saves; delayed acknowledgements/refusals cannot replace a newer
  local edit or rewind its timestamp. The latest queued snapshot uses the last
  acknowledged server base. Browser-only fallback remains available if the server
  is unreachable. A closing-page flush sends the latest keepalive copy immediately,
  without relying on an earlier response callback; superseded replies are ignored.
- `src/web/draft_status.py`: current build verdicts in machine-local JSON. Accepted
  jobs invalidate earlier readiness before starting, retain the previous success
  as history and persist their job/plan identity, partial results and stopped or
  failed outcome. Reloads mark unfinished jobs absent from this process interrupted;
  missing/unreadable status is explicitly unverified. Thread and process locks cover
  the complete read/modify/write transaction, with job/revision fencing for late writers.
- `src/analysis_agent`: statistics from BI and the local stats archive (`bi_stats`,
  `bi_archive`, `morning_service`), reports and reconciliation. ACL-3094: there is no
  Stats workbook; without BI the dashboard shows the archive's saved days, and with an
  empty archive the "Connect statistics" sign-in (`StatsNotConnected`). Report cache key:
  `("bi", revision)` with BI, `("archive", file version)` without it.
  The dashboard tells an empty chosen period apart by owner (ACL-106): no statistics rows
  for anyone (the source may need updating) versus rows for other managers but none for the
  selected manager (nothing to review); the account map stays available in both.
- `src/web/period_compare.py`: the dashboard can compare the selected workbook
  period with the previous range of equal length or a custom range (ACL-110).
  Both use the existing report and metric formulas. Earlier zero is retained;
  zero or missing denominators give a dash for the change. Country/account/manager,
  recommendation and breakdown rows present in only one report are marked new/gone.
  Historical-only evidence is read only and does not restore account assignments
  or become a Builder/Workbench action. Current Workbench row indices and cached
  reports are preserved. Home and Workbench metrics retain their existing cohort
  and weighting semantics; a map-summary refresh keeps the same comparison dates.
  Measured spend and FTD summaries also compare in volume cards, row You tags,
  asset chips and sidebar counters; structural counts, goals and draft inputs keep
  their existing meaning. Historical-only exact versions and CM Net/ROI remain visible.
- `src/campaign_bridge`, `src/upload_agent`: campaign input/output preparation.
- `src/fb_ads_rpa/pacing.py` and job progress:
  ACL-1142 keeps Website teach waits and Continue answers per publish job. The
  banner names its account, and status/progress both expose that job's wait for
  the orange attention dot. Cancellation, timeout or an exception clears only
  that job's wait; the manual Pause button, profile cap and leases remain shared
  safety controls. Ordinary builds still pulse grey, finished failures stay
  orange, clean results green, and reduced motion disables only the animation.
- `src/web/profile_slots.py` (ACL-1642): a publish job whose Multilogin profile is already
  open does not reserve memory for a new profile. The configured concurrency ceiling,
  per-profile ownership and kept-window rules still apply. A read-only background probe
  uses the same long/short-folder and profile-ID process check as the robot; only a fresh
  answer (five seconds) bypasses memory checks. Missing, failed or stale answers retain
  the normal memory guard. A hung probe's late reply cannot replace a newer result.
  Before closing an owned idle window for memory alone, the queue gives a pending
  background check up to five seconds to answer. An open answer avoids that close;
  closed/failed answers and an expired wait retain the existing conservative policy.
  Capacity/ownership checks still apply immediately, and the wait holds no queue lock.
  The first eligible open-profile job may pass a head waiting for memory; the dashboard
  explains this and shows the real free/needed memory with a close-window hint.
- `src/fb_ads_rpa`, `src/meta_campaign_agent`: Ads Manager interactions, verified
  profile identity, draft preparation, queues and browser lifecycle. See
  [same-user process ownership and its boundaries](PROFILE_OWNERSHIP.md). ACL-1250/#247
  confirms audience age/country values within their own field and opens the correct
  collapsed Locations/Languages control, preserving adjacent fields. Later hover-only
  controls remain ACL-1251; the deferred real pilot remains ACL-1215.
  ACL-1138: before attaching to or starting a Multilogin profile, every Multilogin
  provider, `attach_existing_only` and `fb_api.profile.open_profile` read the profile's proxy from the MLX API (`/profile/search` by id) and
  stop the account with `profile_no_proxy` when none is configured. A failed check
  does not block the run; `FB_RPA_PROXY_GATE=0` is the machine switch. The
  browser's `--proxy-server` flag is only logged as evidence.
- `src/fb_api/targeting_resolver.py`: the API Builder resolves library names through
  exact normalized interests, paged interest/behavior search and work/education
  searches. Each job caches its reads and results within bounded Graph budgets.
  A near match or a split into several targets remains a candidate in Check plan;
  creation refuses it until the user explicitly confirms a displayed choice.
  Confirmed choices live in machine-local `targeting_confirmed.json` and can be
  cleared. A new result for the same term invalidates its previous candidates,
  including when no candidates remain. These searches only read through the
  existing guarded session; the RPA backend cannot use confirmation endpoints.
- `src/fb_api`: API backend (`ACL_FB_BACKEND=api`) - Graph API calls made from inside the Multilogin
  profile's Ads Manager tab; everything is created PAUSED, never activated, never deleted. File uploads
  (`advideos`, `adimages`; ACL-1899) have no time limit: the page helper sends the file with
  `XMLHttpRequest` as a job (`startCall` / `poll` / `abort`; no upload listener, because it would trigger a CORS preflight that Graph rejects for credentialed requests), Python polls it about once per second
  (local CDP only, no Meta call) and the dashboard job panel shows `ad 1: uploading video (180 MB),
  1m 20s` (elapsed time, no byte progress; a real percentage comes with chunked upload, ACL-891). The wait ends on the answer, a network/HTTP/Meta error, a lost page, or Stop (the request is
  aborted, the result is treated as unknown and reconciled by readback; a file is never uploaded twice).
  After an unknown upload result the readback is repeated up to 6 times over about 2 minutes, counted in
  the per-campaign call budget. Writes without a file keep the short timeout. The write policy is
  unchanged and identical in Python and in the page helper.
  Campaign name (ACL-1902, replaced by ACL-2250): before any write, in the run and in Check plan, the
  creator picks the name. No live campaign `NAME`, `NAME copy <n>` on the ad account (deleted/archived do
  not count) -> `NAME`. Otherwise the next copy: the highest live number + 1 (`NAME copy 1`, `copy 2` ...;
  never the first gap, a number is not reused). The counter is lowercase, one space, at the very end of the
  campaign name and of every ad set name; ads, creatives and forms keep their names. The user's own digits
  are not parsed (`X copy 3` taken -> `X copy 3 copy 1`); legacy `NAME_2` campaigns are not family. The tag
  is computed from the chosen name, so a copy has its own tag; its video is found in the library by the tag
  of the builder name (`CampaignPlan.media_tag`) and not uploaded again. There is no limit on the count.
  Two cards with the same name in one account form (ACL-3131, replaces the ACL-1768 refusal): when the cards
  are sent (every Check plan / Publish snapshot, `cbCollectFormData`, `cbPlanFormData`, the publish review, the
  publish queue before the account is marked busy; not the drawer's background check) or a card is dragged in,
  one of them gets the ⧉ Duplicate number (`.cb-copy-n`, saved with the card;
  `cbNumberTwins`): `NAME copy <n>`, n = highest `NAME copy k` in the form + 1. The card already sent to
  Publish under `NAME` keeps it (`.cb-sent-as`, set by `cbMarkSent` before `/publish-jobs`: its name finds the
  receipt), otherwise the card that just arrived, otherwise the upper one; nothing is renumbered while the
  account builds. A number set this way (`.cb-twin-n`) is removed again when the name is unique in the form,
  unless the base name was sent to Publish by any card of the form (`.cb-sent-as`, the form's sent names, or
  a build job of the account, `cbBuild.dot`) or the card was ever sent to Publish (any `.cb-sent-as`: changing
  a field and setting it back gives the same name, `cbReleaseTwins`). A card sent as `NAME copy k` is numbered
  k again. A twin number that replaced a ⧉ number keeps that number in `.cb-twin-was` and gives it back on
  release; a ⧉ number is not released this way. A copy's number (⧉ or twin) is removed instead when a
  parameter its name is built from changes (targeting, OS, age, asset, ad 1 creative type; not the date) and
  the new name is unique in the form and was never sent to Publish (`cbCopyNumberFollows`, ACL-3150). `cbMarkSent` marks the cards of the snapshot (`fd._cbSlots`), not
  whoever holds the name at POST time, with the name the server publishes them under (`cbServerTwinNames`,
  the JS copy of `number_twin_names`: a twin that appeared while the account was busy is marked `NAME copy N`).
  The drawer's background check matches plan rows to cards by the same rule, so each twin gets its own verdict.
  The server applies the same rule by card order to older drafts that carry no number
  (`build_draft.number_twin_names`, with a warning), so each twin has its own record below.
  A repeat (new copy) is told from a resume or retry by a small local record per (ad account, builder
  name): `<local config>/campaign_name_receipts/<sha256>.json` (`src/fb_api/name_receipt.py`), written
  before the first write, with the campaign id added right after the campaign write. A live record -> the
  same campaign is finished (only what is missing is written; if everything exists, only the readback runs).
  The record is deleted at the end of the JOB (`publisher.finish_name_records`, called by `_publish_pending`
  only when no campaign of the job stopped or failed), not at the end of a campaign: Publish all after a
  stopped job re-checks the finished campaigns and does not copy them. Without a record the top row is
  resumed only if it is ours, partial (an ad set or ad of the plan is missing), identical to the builder
  (turned-on campaigns are never resumed) and has no ads outside the plan. Only the top row is read in
  detail (one `/{campaign}/ads` read gives "ads fit" and "partial"). If the one search returns the maximum
  200 rows, two more searches (`NAME copy ` and exact `NAME`) are made, and if one is full the run stops
  before any write (`name_unsure`). The real final names of the campaign and every ad set over 400
  characters stop the run (`name_too_long`, an ERROR in Check plan; conservative guard, the Meta limit is
  unverified and may be 100 for ad sets); an unreadable record stops it (`name_receipt`). The rule
  `existing_diffs` shows a WARNING with the chosen name when a copy is used. Ad sets and ads under our
  tagged campaign are matched by name. Stats parsers (`analyze_fb_stats.parse_adset_name`,
  `creative_verdicts.parse_adset`) drop a trailing ` copy <n>` first (`analysis_agent/adset_name.py`).
  Names in the app: `campaign_name` in every result, job progress and draft status stays the builder
  name (the dashboard keys its dots and verdicts by it); the chosen name is the separate field
  `published_as` (empty when no counter), shown as "-> published as NAME copy 2" in the plan and job
  panels and kept in the publish history. The telemetry row `api_create_campaign` carries `copy_number`.
- `src/creative_agent`, `src/knowledge_agent`: creative analysis and domain references.
- `src/analysis_agent/team_library.py` and related library modules: shared targets/ad texts in
  the separately provisioned private team library; PR #244 replaced Google Sheets
  for that library. Existing optional Google integrations are not all removed.
- `packaging/windows`: packaged ACL.exe, first-run setup, per-user installer and
  detached update helper. `src/web/release_updates.py` offers verified release updates.
- `config/paths.py`: machine-specific paths. User configuration, account maps and
  credentials belong outside Git, normally under `%LOCALAPPDATA%/ACL`.
- `scripts/meta_docs_watch.py`: documentation digests use the shared Obsidian
  folder resolver (`ACL_OBSIDIAN_DIR`, then real/legacy locations). Missing
  default or requested vaults warn on stderr; `--vault` overrides the folder,
  `--no-obsidian` disables note output, and dry-run writes nothing (ACL-2101).

Read [distribution boundaries](../DISTRIBUTION.md), [product/design context](../../PRODUCT.md),
[design guidance](../../DESIGN.md) and existing specs for subsystem details.
`content_machine`, `jira_agent` and legacy `fb_publish_agent` are not automatically
part of the ACL runtime; preserve the tested distribution boundary.

### ACL-1896 — Instagram placements need an Instagram account on the Page ([issue](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/896))

Live finding on Doc120 (2026-10-14): the API publish wrote the campaign, ad set and creative PAUSED, then Meta refused the ad (Graph 100, subcode 1772103, "Instagram Account Is Missing") because the Page had no Instagram account and the creative carried no Instagram identity. The creator always sends Instagram feed, Stories and Reels placements.

- Read-only discovery (`src/fb_api/instagram.py`), at most two Graph reads, cached per Page for the run: the Page's `connected_instagram_account`, `instagram_business_account` and `connected_page_backed_instagram_account` fields (one read); only when all are empty, the ad account's `instagram_accounts` edge (for the message only; an account listed there is not assumed to belong to the Page). A failed read is "unknown", never a pass. The per-campaign create budget (150 calls) and the Check plan reset per draft absorb the two reads.
- New server pre-flight rule `instagram_identity` (shared table `preflight_rules.py` and its JSON; the page draws server rows from the table, so `report.html` needs no change). Plans with Instagram placements and no confirmed identity are refused in Check plan and again before the first write: "This Facebook Page has no Instagram account, and the ad is set for Instagram placements. Connect an Instagram account to the Page, or wait for manual placements (ACL-1772) to publish Facebook-only." An unconfirmed read says Meta did not confirm one. When the Page itself is not settled the row is "unknown" (the Page row already blocks).
- With an identity the creative carries `object_story_spec.instagram_user_id`, and the readback compares it. The closed write policy (`write_policy.py` and the page helper in `token_capture.py`) gained exactly one field: `instagram_user_id`, a string of 5-25 digits, only as a direct key of a creative's `object_story_spec`. `instagram_actor_id` is refused everywhere. No Page-backed Instagram account is created; that would be a write and needs an owner decision.
- Documentation evidence (developers.facebook.com, 2026-10-14). Certain: `instagram_user_id` is a numeric string field of the creative's `object_story_spec`; the ad account `instagram_accounts` edge is read-only and lists IGUser nodes; the Page node has the three fields above. Not documented: `instagram_actor_id` (not used) and Page edges `instagram_accounts` / `page_backed_instagram_accounts` (not used).
- Needs a live check on an authorized test account: that the profile's token returns the three Page fields; that Meta accepts that id as `instagram_user_id` (including a Page-backed id); where the creative read returns it (`object_story_spec` or the creative's own `instagram_user_id`, both are compared); behaviour on a Page with an Instagram account the ad account cannot use.
- Known limit: a creative left by an earlier failed run (found by name) is reused as is; if it lacks the Instagram id, the readback reports the mismatch instead of silently passing.

## In-profile Graph session recovery

- `src/fb_api`: in-profile Graph transport keeps tokens inside an isolated page
  world. ACL-1836 permits one recovery of a detached CDP session on the same owned
  target and existing browser connection. Target and main-frame location must
  match the navigated Ads Manager account; subsequent reads recheck that location.
  The owned tab retains the successful explicit navigation intent and recovery
  guard across replacement helpers, including warm read/write mode changes.
  A helper never learns its expected account from the current page URL.
  Local helper setup can retry, but a sent Graph request is never replayed.
  Missing/changed targets, repeat detachment and unavailable transport stop with
  `GraphStop`, so creator reconciliation can retain already-created object details.
  Recovery does not open a replacement tab, restart the profile or reload for a
  missing token. Pending creator source integration and live delivery remain separate.

## Delivery state at adoption

PR #245 (installer) and #246 (updater) are merged at the recorded source baseline.
The source install path still exists alongside the packaged path. No stable GitHub
Release or employee rollout is claimed by adoption. Hosted Windows tests and real
build/install/repair/uninstall now pass, as does actual isolated package update,
restart and compatible recovery using two test versions built from the same source.
Initial stage `09eb8af` passed CI 35603056418 and installer 35603056536; its report
verifies the exact source/tree, actual installed executable, all shortcuts and
unchanged synthetic data. Changed activation content requires its own stage report.
These results do not verify the published release/download channel or the deferred
live Multilogin pilot. Company Google sign-in remains ACL-1242 and part of ACL-1239's scope;
shared-library provisioning remains ACL-1241. Do not mark either parent complete
because its code exists. Media reuse remains governed by its explicit feature flags
and outstanding acceptance, not by adoption.

The owner selected a test version on stage and stable installed releases from main.
Those branches and the matching shared Tracker registry now exist; ACL-1248
activates ordinary use through its separately reviewed stage/main promotion and
normal Tracker handoff. See the current repository adoption record. This change organizes engineering; it does not change campaign behavior,
credentials, library setup or employee installations.

Engineering delivery now has an explicitly prepared Approved/batch policy;
actual state activation is separately verified under
[ACL-1566](../repository/BATCH_INTEGRATION_ACL.md). Campaign runtime, employee
installations and stable-package publication retain their existing boundaries.

[Source child ACL-1875](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/875)
prepares five implementation slots, five independent source-review slots and
batches of at most five through explicit execution schema 3. ACL-owned CI scope
and assembly recognize both v2/v3; combined verification and a single integration
Coordinator/Reviewer remain mandatory. Actual source completion, compatible shared
service publication and idle queue-preserving migration are separate gates in
[SOURCE_REVIEWS.md](../repository/SOURCE_REVIEWS.md), retained in parent
[ACL-1874](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/874). Preparation changes no
campaign runtime or installed employee version.

## Graph read failure diagnostics

ACL-1886 adds the fixed GET method and an allowlisted operation category to
GraphClient errors. Supported search lookups also name only a fixed location,
locale or interest subtype. Unknown paths/subtypes do not echo request data;
URLs, parameters, object IDs and names are excluded from this added context.
Existing error text consumers can display the category without another request.
This identifies the failed read; it does not establish the cause of a live Meta
permission denial or change access, retry, token, pagination or stop rules.
Callers that replace the exception text with a generic message still need their
own integration; this boundary alone does not update those messages.

## Profile Page fallback and no-creation proof

ACL-2105 merges ad-account Pages with the profile's own ADVERTISE/MANAGE Pages
when the account list is empty or omits an explicit choice. Account Pages retain
priority; picker, plan/result and Instant Forms retain each Page's origin.

Before any objects, uploads or forms are created with a profile Page, both Check
plan and the real run require one `validate_only` creative for the selected account,
Page and link. The isolated helper binds its account to navigation (or the verified
creation account), constructs the fixed parameters itself, and leaves ordinary
write permissions closed in read sessions. Explicit successful Meta validation
without an error/object ID is required. Unknown, unsupported and refused responses
stop with the Page and reason. Proof is reused only within the current operation;
the actual run checks again after an earlier plan check. Existing call budgets,
usage/stop guards and unknown-write fences still apply.

The official Meta SDK at `efd8423a2e595ea8d4c04eb824ce113f2f1d68cd` supports
[creative execution options](https://github.com/facebook/facebook-python-business-sdk/blob/efd8423a2e595ea8d4c04eb824ce113f2f1d68cd/facebook_business/adobjects/adaccount.py),
[`validate_only`](https://github.com/facebook/facebook-python-business-sdk/blob/efd8423a2e595ea8d4c04eb824ce113f2f1d68cd/facebook_business/adobjects/adcreative.py),
[Page/link story fields](https://github.com/facebook/facebook-python-business-sdk/blob/efd8423a2e595ea8d4c04eb824ce113f2f1d68cd/facebook_business/adobjects/adcreativeobjectstoryspec.py)
and [link data](https://github.com/facebook/facebook-python-business-sdk/blob/efd8423a2e595ea8d4c04eb824ce113f2f1d68cd/facebook_business/adobjects/adcreativelinkdata.py).
These fields do not guarantee the minimal link creative is accepted for every
Page/plan without uploaded media. Such a refusal blocks creation; there are no
extra asset reads or fallback writes. This is Page/account usability evidence,
not a full media/content/ad-review guarantee. Tests use synthetic transports and
the actual helper offline; no live Meta or profile pilot has been performed.

## ACL-1990 — Pre-flight topics and bounded read failures

The builder groups its audit into seven topics, uses each topic's worst status,
opens errors/warnings and offers Check with Meta in the card header. The check
explains profile opening and its usual 30 s–3 min duration, shows elapsed time,
the last checked time, edited-since-check state and Retry. Drawer-foot wording
names the campaigns being checked. Rendering and topic toggling make no requests.

Only a transient session refusal before any campaign was checked is `not_checked`
and nonblocking. A failure during a later campaign or session teardown preserves
the completed result objects and their server audits; unfinished campaigns after
a partial check stay blocking. A known local draft error stays blocking even if
the profile never opens. Inactive/unavailable accounts remain account-rule errors.
Check plan stays read-only; no additional Graph calls or UI are introduced.

## CI feedback and admission

The existing `Classify and check project tooling` result supplies bounded tooling
fast feedback. The [ACL-owned fast/full plan](../repository/VERIFICATION.md#fast-feedback-and-full-verification)
records its exact commands and omitted coverage. Full applicable product and
installer admission keeps the separate required aggregates and existing native
platform/producer rules. Parsed workflow regressions preserve linkage-only PR
metadata feedback and normal verification on a changed head; no workflow, runtime,
retry policy or employee installation is changed by documenting this plan.

## Maintaining this document

Describe implemented behavior and limitations here when changing the system. Preserve
plans under original specs, label them as plans, and record what/why and ticket/PR
links in a per-task fragment `changelog.d/ACL-NNNN.md` (folded into CHANGELOG.md by
`scripts/fold_changelog.py`; see changelog.d/README.md). Process-only changes belong in ../repository/CHANGELOG.md.

Repository instructions have a separately prepared direct-main route described in
[PROCESS_INSTRUCTIONS.md](../repository/PROCESS_INSTRUCTIONS_ACL.md). Eligibility uses
normal fixed Markdown paths and complete Git proof, with independent review and
applicable instruction checks. This policy/automation source is not yet active in
main; it changes no campaign-launching behavior or employee-installed version.

## Authorized package completion

The repository provides `.github/workflows/complete-delivery.yml` to continue an
actual authorized frozen batch after admitted main integration. It reuses the
existing release publisher, verifies actual published packages on isolated Windows
and records exact task delivery only from the successful native acceptance job.
Source preparation, policy activation and actual delivery remain distinct facts;
see [the process runbook](../repository/POST_MAIN_DELIVERY.md) and parent ACL-1923.

## Several primary texts and Stories / Reels media (ACL-1774)

API backend only. One text and one file keep the old `object_story_spec`. Findings from the
Meta capability spike (Doc120, 2026-10-14): `asset_feed_spec` with 3 bodies plus two placement
customization rules was refused (error 100, subcode 1885878); a rule applies one asset per type.
Owner decision 2026-10-20 (the recorded PAUSED capability spike accepted Dynamic Creative;
the visual Ads Manager presentation check remains pending):

- 2-5 texts (or several headlines/descriptions) go as Dynamic Creative: `is_dynamic_creative: true`
  on the ad set (the only new ad-set key in the write allowlist, `true` only), one file, no rules,
  text optimizations stay OFF. The ad must be alone in its ad set; Instant Form refuses it.
- A Stories / Reels 9:16 file (two labelled files, two placement rules) works with one text per kind.
- Both write-policy layers (`write_policy.py`, the in-page mirror in `token_capture.py`) and the
  pre-flight rules (Python table + `cbPreflight` in `report.html`) carry the same limits.
- Library entries with the same body retain their distinct headlines/descriptions. Empty text
  slots preserve their field numbers. A partially created feed creative is reused only for the
  same payload; a retry with changed texts uses a new creative without uploading the media twice.
- Readback checks media labels and IDs even when ads are reused. Feed creatives retain the current
  Instagram identity; vertical videos use the same bounded/chunked loader as the main video.
  Website media/CTA controls stay outside the hidden Instant Form section, and campaign copies
  preserve their ad counts. Choosing a square `..._post` file that has a `..._story` partner in
  the same folder fills the empty Stories / Reels field from `creative_pairing` (the person can
  change or clear it; an ad with several texts is not prefilled).
- Over-length texts (1024 body, 255 headline/description) are refused before any write with a message
  naming the length. The vertical file upload is labelled "Stories / Reels file image/video" in progress.
- Current ACL-2114 safety still governs creation: the campaign stays PAUSED and child objects use
  the existing confirmed-parent guard. This work adds no live activation. ACL-1767 is merged.
  The RPA backend is out of scope (owner decision 2026-10-25). Open conditions: the live checks on
  TEST9095 (2-5 texts as Dynamic Creative; one text with a square + 9:16 pair and placement rules)
  and Instant Form asset feeds, which stay refused.
- ACL-3080: an ad card can switch from library texts to **Type**: up to 5 primary texts, headlines and
  descriptions typed in the card (slot `typed_texts`, API backend only); the name is the typed Text name or
  the start of the first text. A typed Ad 1 gives all its headlines and descriptions to ads 2+ (ACL-2406).
  A Website ad set with 2+ ads no longer refuses an ad with several texts and one file: it goes as the
  placement-labelled feed with one file carrying both labels (live acceptance pending); a single ad stays
  Dynamic Creative. Manual placements of one group publish the first texts with a note.
- ACL-3115: Type mode saves text sets (name + up to 5 primary texts, headlines and descriptions) with
  **Save to library** and picks them with **From library** (`analysis_agent/ad_text_sets.py`,
  `/api/ad-text-sets`). Sets are the team-library kind `ad_text_sets` (`ad_text_sets.json`, key `sets`,
  own lock and file); without a connected library they stay in `<config>/ad_text_sets.json` and Connect
  adds them. Same name + same texts is "already saved"; a taken name or the same texts under another name
  are refused. Removed sets go to `deleted` and can be restored. Ad 2+ picks only primary texts and the name
  and saves Ad 1's headlines (ACL-2406). The controls have no `name`: nothing reaches the form or drafts.


## ACL-1891 — Videos over 200 MB upload in chunks ([issue](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/891), 2026-10-14)

Videos up to 200 MB still go up in one request. A video from 200 MB up to 1536 MB (`VIDEO_MAX_BYTES` = `write_policy.UPLOAD_FILE_MAX`) goes through Meta's resumable upload on `/act_X/advideos`: `upload_phase=start` (`file_size`), `transfer` (`upload_session_id`, `start_offset`, multipart `video_file_chunk`), `finish` (`upload_session_id`, `title`, `name`). Everything stays PAUSED; nothing is deleted or activated.

- Memory: the server never reads the whole file. `creator.LargeFile` reads slices from disk (a plain slice larger than one chunk is refused); the hash for the idempotency tag (`acl-<tag>-<md5[:12]>`) is computed in 1 MB blocks. The page helper holds one chunk (at most 8 MB, `UPLOAD_CHUNK_MAX`) at a time; the existing staging bridge (base64 pieces over CDP, SHA-256 and size check before sending) is reused per chunk.
- Resume: Meta's reported `start_offset`/`end_offset` drive the loop. The next chunk is `min(Meta's range, 8 MB, rest of file)`. A refusal that names the offset (`error_data`) resumes from there, not from zero. An unknown result on a chunk re-sends the same chunk at the same offset once or twice (the protocol's own offset query); a stuck chunk stops with `unknown`. Offsets that are not digits, go backwards or lie outside the file stop the upload before `finish`.
- Reconcile: an unknown `finish` is reconciled by reading the library back by the title tag; a found video is reused, never uploaded twice. A re-run finds a finished video by the same tag. An abandoned unfinished session is not visible in the library; the re-run starts a new one.
- Processing wait: until Meta reports the video ready, no time or poll cap (ACL-2668 decision 16); only a processing error stops the ad. A large video costs `ceil(size / 8 MB) + 3` Graph calls (`creator.upload_calls`); since ACL-2668 (decision 8) a publish run has no call budget of its own, so no plan is refused for its call count.
- Write policy, both layers (`write_policy._check_upload`, the page helper `uploadOk`): exactly three phases, a closed key set per phase, numeric `file_size` within the limit, numeric session id, numeric `start_offset` inside the limit, a file only on `transfer` (field `video_file_chunk`, 1..8 MB; the helper checks the staged blob). `cancel`, `end_offset`, other keys, other edges: refused. Python and Node parity is tested case by case.
- Pre-flight `media_limits`: video limit 1536 MB, message "file is larger than 1536 MB".
- Documentation evidence (developers.facebook.com, 2026-10-14). Certain (Ad Account `advideos` reference): chunked upload parameters `upload_phase` (start, transfer, finish, cancel), `file_size`, `upload_session_id`, `start_offset`, `end_offset`, `video_file_chunk`; return fields `upload_session_id`, `start_offset`, `end_offset`, `video_id`, `success`. Not stated in the pages we could fetch: chunk size rules, file size limit, error shape for a wrong offset.
- Needs a live check on an authorized test account (Doc120, PAUSED only): that `start` returns `video_id` and the first range; the range size Meta returns (if it is smaller than 8 MB, more calls than estimated are needed); that a chunk with the profile's token and multipart works in one page request; that a wrong offset is refused with the expected offset in `error_data` (otherwise resume falls back to stopping); that `finish` accepts `title`/`name` and the title appears in the library; that a 250 MB and a 1 GB file process and pass the readback; the profile's memory during the 1 GB upload; Meta's real maximum size for this edge (we assume the 4 GB the task states and cap at 1536 MB).

### ACL-1880 — campaign-local Facebook Page selection (2026-10-13)

The builder reads available Page names and IDs through `/api/account-pages`, using the existing read-only profile session and profile lock. New campaign cards start with Automatic; duplicates copy other settings but reset Page selection. The first Page in the destination account's returned order is shown and resolved before creation. Explicit campaign choices never write the account map. Legacy non-builder drafts retain map fallback.

Loading failures and confirmed empty lists are distinct and support Refresh pages. A truncated discovery result is refused. API preflight still validates an explicit Page's membership, and its existing creative readback validates the resulting identity. Instant Form caches are keyed by the resolved Page ID, including in Automatic mode.

RPA resolves the selection before campaign creation and passes the ID and unique display name to the recorded flow. Every ad verifies Identity; failure is non-retryable and not publishable. The existing sanitized `tests/fixtures/ads_manager/simple_create_2026_09_27.html` supplies regression coverage for the captured collapsed Identity summary. Picker interaction has offline native/custom-control tests; a live alternate-Page picker pilot has not been performed. Unrecognized or ambiguous controls fail closed. Other RPA engines are refused for builder Page selections until they implement Identity verification.

ACL-1897 applies the later-created ACL-2105 ordering to campaign-local Automatic:
the first merged usable Page wins, ad-account Pages before profile Pages, without
an inherited map overriding it. The option names the resolved Page. RPA carries
that Page through the existing recorded Identity check, and its result names the
Page and origin. A profile Page first needs the same constrained account-and-Page
validate-only proof used by the API; refusal or unknown proof stops before the
RPA creation flow. Proof is scoped to the current build, never the picker cache.
A confirmed-empty Automatic Website RPA list keeps its existing Identity behavior;
API Website shells, Forms refusals and legacy non-builder map fallback remain.

Verification uses synthetic accounts and mocked browser/API transports only. The isolated local dashboard preview is not a production deployment or a stage/main merge.
# ACL-1880: manual completion when the automatic Page list is empty

Owner revised the acceptance on 2026-10-13: use the first available Page; if none
is available, allow preparation for manual completion. In the API website path,
a confirmed empty list and no explicit Page now produces a warning. The worker
creates only a PAUSED campaign and its PAUSED ad sets, with readback of those
objects. It does not upload media or create creatives/ads without a Page. Results
carry `manual_required` and remain non-publishable. The operator adds Page/ads in
Ads Manager or retries after Page access is restored; normal identity labels
reuse the same campaign/ad sets. The original builder retains the ad inputs.
Instant Forms and an explicitly unavailable Page still block, as do failed Page
reads. The RPA path retains its existing Identity requirements. This supersedes
the earlier requirement that every empty Page list blocks all preparation.

## ACL-1907 — Language groups equal their expansion ([issue](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/907), 2026-10-14)

Live finding on Doc120: readback reported ad set `languages` expected `[1002]` ("Spanish (All)") vs Meta `[7, 23]`, and a re-run stopped with "Existing ad set ... differs from the builder: languages (builder: 1002, Meta: 7, 23)". `TargetingResolver.locale()` now records, for a pick named "X (All)", the members seen in the same `adlocale` result (`locale_groups`: names equal to X or starting "X (", never hard-coded). `CampaignCreator._language_check` (used by both readback and `_existing_differences` through `_adset_checks`) treats a group id absent from Meta's list as equal to its complete known member set; a missing known member or any locale outside the group stays a mismatch. When the search listed no members, the compare is strict and the difference text adds "compared strictly: Meta's search did not list the locales it expands into". Read-only change. Preserved real test-dashboard creation and rerun results show the exact Spanish (All) contract: expected `[1002]`, complete Meta locales `[7, 23]`, and passing language readback on both campaigns. The rerun retained the same campaigns and ad sets with no new creations. The locale resolver, comparison helpers and locale-specific readback/reuse caller nodes match the tested compositions by normalized AST after the current-main refresh. Private record hashes and installation/source provenance are retained in the author handoff for independent assessment. This scoped evidence does not resolve separate video-ID findings or establish package delivery; fresh source review, applicable CI and actual delivery remain separate.


## ACL-2231 — creative recovery ownership

Creative recovery persists a machine-local pending receipt before dispatch and
known IDs immediately after confirmation. Reconciliation requires the exact
account, Page, form and full requested material; unknown writes never expire
into permission to send again. ACL-3129 (owner 2026-12-09): the bounded discovery
is best-effort; an incomplete or unreadable listing goes ahead with a new creative
(a rare duplicate is accepted) and only a full content match is reused. An explicit ACL label belonging to another campaign
excludes that creative from orphan recovery, preserving suffixed campaign
ownership. A legacy name tag alone is not ownership: missing-metadata creatives
can still be recovered by verified identity and complete content. Unreadable
receipts stop safely; incomplete discovery no longer stops (ACL-3129). Partial IDs survive
failure, and operator guidance requires reconciliation before retrying.


## ACL-2221 — Instagram identity of a Page without a linked Instagram (2026-10-28)

Finding: the native Ads Manager button "Use Facebook Page" is an internal Ads Manager
GraphQL mutation (document-id based, same-origin session call, Page id as the only variable),
not a Graph REST call. The public edge `POST /{page}/page_backed_instagram_accounts` was
rejected on our transport (Graph 100) on 2026-10-26 and 2026-10-28. We do not call the internal
mutation and add no write path: the identity is created by the owner with the native button.

Behaviour: discovery is read only. Order: linked Instagram, business-converted Instagram,
the Page-backed field of the Page, then the Page's `page_backed_instagram_accounts` list (one
complete GET; partial, malformed, ambiguous or failed answers stay `unknown` and stop; Graph
error 100 on that list is read as "no identity"). An id equal to the Page id is never accepted.
When nothing exists, Check plan blocks that Page and publication stops before any campaign,
media or ad write with: "This Page has no Instagram identity. In Ads Manager press 'Use Facebook
Page' for this Page, then run Check plan again." Facebook-only plans do not read or need an
identity. The ad-account Instagram list is no longer read (it was informational only).


## ACL-3104 — Feed/Stories pairing by size (2026-12-09)

Owner rule (Issue #2104, answers Q1a–Q4a): a creative file without a `_post`/`_square`/`_story`
marker gets its role from its pixel size. Ratios (width/height) 1.0 and 0.8 → Feed (post), 9/16 →
Stories (story), within a relative tolerance of 0.015, the same constants as
`creator.MAIN_RATIOS` / `VERTICAL_RATIOS` / `RATIO_TOLERANCE` (a test pins them). Any other ratio,
or an unknown size, gives no role, so the file behaves exactly as before (name-only rule).

- A marker in the name always wins over the size. A marked and an unmarked file can pair.
- Among several candidates for the wanted role: the same prefix first, then the most pixels,
  then the larger file in bytes, then the old order (shorter name, alphabetical). This also
  ranks several marked candidates; a lone candidate costs no size read.
- `CropPlan.rule` is `size_pair` when at least one role came from a size (`pair` stays for
  marker-only pairs); RPA telemetry `ad_creative_pair` carries it as `note`.
- `src/fb_ads_rpa/media_dims.py` reads sizes without a decoder: the first 512 KiB of a
  PNG/GIF/JPEG, or only the `moov` box (≤ 16 MiB, found by seeking over at most 64 top-level
  boxes) of an MP4/MOV/M4V. It never raises, caches by (path, size, mtime) up to 16384
  entries under a lock, and never caches a result cut by a time budget, a locked file or a
  reader error (those are "unread", not "unknown"). WebP/AVIF/BMP images and
  webm/mkv/avi/gif videos stay unknown; EXIF orientation is ignored (as in Check plan).
- Builder `/api/creatives` reads sizes only for files whose creative number and media kind
  occur twice or more in their folder, within `CREATIVE_SIZE_BUDGET_S = 2.0` s per call (plus one
  read in flight, the `moov` read is cut in 1 MiB steps). A group with any file not read in time
  keeps the name-only label for that call (`creative_pairing.UNREAD`), so a partly read group
  never picks a smaller partner; a later refresh pairs it through the cache. A reader failure
  only affects that file's story fields; an unexpected error is logged once per type.
- A marked file whose size cannot be read keeps its marker role and its place: when any
  candidate's size is unknown, the candidates keep today's order with marked files first (review
  R1209N). A locked file or a reader error counts as unread (name-only for that call), the same
  on the robot path.
- RPA `plan_for_path` reads the same-number files of its folder with no time budget, so the
  robot's pair can be decided by size even when the builder label was still name-only. The API
  publish path still re-checks every pair with `creator.pair_problems`.

### Web Home account map

Home lists accounts once, in the Company traffic feed below (ACL-3636). The
account map under it holds Available accounts, the assignment blocks, My buyers
and Campaign managers, and carries the feed's own accounts. Its list of countries
and accounts, with totals and search, is drawn only in a period comparison.

The feed draws the accounts of `#ct-own-accounts` without waiting for
`/api/company-traffic` (`offline()` in `company_traffic.js`), and keeps them when
that request fails or takes over a minute. They can be opened and managed then.
A lead's team accounts, from `/api/team-accounts`, stand in the group "Team
accounts" until the traffic says their countries. `why`, `next` and `held` of an
account are the words under its line and its Retry, one queued status read.

Open, Prepare Builder and device transfers require the current assignment.
[Status details](OPERATIONAL_STATUS.md) distinguish the last successful Hub
check from an account observation. Manage campaigns opens the existing country
workspace when one is available. Since ACL-3498 Web Home shows the ordinary Desktop
blocks to every role; the Hub list of team accounts follows them for Team Leads and Admins.

### Read-only buyer feed endpoint

The dashboard header shows the work account verified by the web gateway and ACL Hub.
On an installed dashboard, the current Google account must match the stored Hub user
key. Since ACL-3526 no page shows the feed: `GET /api/buyer-feed` stays, and the header
reads the signed-in person from it (`identity_only=true`). The feed uses the authenticated user's Hub role and a fresh watch list for team
leads. Its buyer and date filters are independent of the Workspace buyer control.

For BI reporting, place `buyer_feed_bi_map.json` beside the web gateway's shared
team `.env` file. An installed dashboard reads it from its local config directory.
The file maps verified work emails to BI `CM_ID` values, for example
`{"buyer@example.com": "1234"}`. Populate it using approved email-to-code pairs.
Each email and code can appear only once. The dashboard does not match by name.
Keep the file with the deployment configuration and out of Git. An unmapped buyer
appears in the roster with a mapping message. A mapped buyer can have BI rows with
no operational accounts assigned in Hub. The feed exposes aliases, countries and
period totals, with spend grouped by currency. The dashboard still needs its BI
connection to query these totals.


### Web account onboarding

The shared Builder picker offers **+ Add account** for all three roles. Existing
assignments are reused without transfer. With Builder onboarding enabled, a
fresh dynamic grant supplies the approved owner, country and Meta ID. Preview
shows the owner. Confirmation verifies the binding again, registers it in Hub
and uses the fresh Builder reference. Reporting and user roles stay unchanged.


Accounts in Web mode uses a [scoped Hub inventory](../../deploy/acl-web/approved-onboarding.md).
Since ACL-3498 a person also adds a free account by name on Home, without an approved row; see
[Adding an account](../../deploy/acl-web/operational-scope.md#adding-an-account).
A buyer searches approved rows for their own identity. A lead or admin can
select an authorized buyer. Search previews the binding. Confirmation rechecks
scope and records the assignment before fresh readback. A missing grant must
be reviewed by a lead or admin. No browser profile is launched by this flow.
For an approved dynamic row, an admin can resolve the exact Multilogin key
for a buyer. ACM Web searches all connected slots, verifies the folder and
repeats the lookup at confirmation. Hub checks the signed result.
Desktop keeps its existing connection panel.

### Home: Company traffic

The List view shows the accounts of the selected buyers under their countries,
one line per account and buyer: own accounts first, then the others, each part by
spend, accounts without spend last, then by name. Own accounts and their states
come from the account map of the page (the JSON island `#ct-own-accounts`, also
in every `/account-map` fragment, so a redraw of the map updates the feed);
an own account matches traffic by its name or statistics name. Own traffic of an account
the map does not have is listed too. Other buyers' accounts without spend come
from `accounts_without_spend`. When one of the two could not be loaded, a line
says so.

"Me" is the signed-in person only. On Web the island leaves out the accounts of
others that a lead or an admin has on the map; on Desktop, with another Workspace
buyer chosen, it has the person's own accounts, not the chosen buyer's. Traffic
whose name fits several own accounts of one number is one more line "could be …
or …" and is not counted as an account.

An account line shows the buyer, the state and the numbers. The state of an own
account is Dead, Issue or New as the map says; an active one is Active with spend
in the period and No spend without; Unknown stays Unknown. Another buyer's
account is Active or No spend (Unknown while statistics are not loaded). A state
is one per account, whatever countries it stands in. A country line has one dot
per own account, "N my / M" (M: the accounts listed there), its sums and its
raise, stop and check counts. My accounts (All, Active, Issue, Dead, No spend;
New and Unknown when there are any) shows only those own accounts, countries
opened. It and an advice button clear each other. Market, team, buyer filters and
buyer cards apply to every account.

The Compact view has one line per country and a chip per account; a chip opens
the List at that account. Totals are the last line of the List and add up what is
shown.

Accounts start closed. A click on an account with traffic, or on an own account
(it can have saved campaigns), opens it with the tabs Campaigns, Ad sets and Ads,
each with its count, read from `GET /api/company-traffic/account` for the period
of the feed (ACL-3629). Another buyer's account without any traffic does not open.
The read starts only for an account the person opened and that is drawn, at most
three at once, one per account, buyer, country and period (one per statistics
name when the account's traffic stands under several; the answers are added up).
Answers are kept in the page until the feed's data is read again; an answer that
arrives for older data is dropped. While it loads, or after a failure (with
Retry), the account keeps the campaign rows of the feed.

Raise budget, Stop, Duplicate, "Check CPL" and Budget / day stand on the ad set
of the answer with the same name, and also on a campaign that has only that one
ad set; a campaign of several ad sets links to the Ad sets tab. A feed row whose
ad set the answer does not have is listed under that tab with its buttons.
An item whose numbers are not certain says why. Campaigns of one name are told
apart by their ad sets.

"Expand all" and "Collapse all" above the list open and close countries and
accounts. Accounts opened this way, or by choosing Raise, Stop or Check, show
the feed's campaign rows and read nothing; "Show details", or closing and
opening the account, reads its tabs.

Choosing Raise, Stop or Check shows only the matching
accounts, opened; choosing it again shows all campaigns. A country shows 25
accounts and an account 25 campaigns before "Show N more"; totals count
everything. The browser builds the groups from the data it already has. A long
table shows its first screen at once and builds the rest in idle portions right
after, or at once before printing. Under a chosen result an account can be closed
and opened again; choosing a result opens them all, and what was opened under All
campaigns is kept.
A campaign has one of three marks or none. Raise: CPA at or below the goal and
at least 3 FTDs. Stop: no FTDs, or CPA more than 30% above the goal. Both need
spend of at least two goals. Check: neither of them, and CPL above the
country's `max_cpl` in `config/benchmarks.json`, with or without a CPA goal;
the card says why, and in the List a press on "Check CPL" shows the same
sentence under it. No mark without an ad set match, in another currency than
USD, or for a campaign the saved list shows as stopped.
Ticking the only team in Teams filters to its buyers; ticking all of several
teams means no team filter.

Own account actions and list tools (ACL-3630). A line of an own account has a
note, "Open" or a green dot when its profile is open (a local state), and "Open on my laptop" (Web, the buyer hold of "Open on my PC"),
"Remove from <country>" and "Remove from ACM". Other buyers' lines and "could be"
lines have none; an account the map does not have says "Not on your map". A note
that was not saved stays in the line with the reason. "Remove from <country>"
is offered when the map has the account in that country. Above the List stand
search, Add account, Add country, Expand all and Collapse all. Search matches
own accounts by account or statistics name and other accounts by name, opens
their countries and reads no contents; when filters hide a match it says so and
offers "Show all". A country with own accounts has a menu: Open profiles for
today, Close profiles, Manage, Remove country, as far as each is available. With
another Workspace buyer chosen, Manage is absent and Remove country, Add account
and Add country are disabled, because the server would act on the chosen buyer.
All of them call the same handlers and endpoints as Manage. "Open account" after
a refused Raise or Stop goes to the account's line in the feed.
Whether profiles are open is asked once per account, never on a redraw.

Managing an own account in the feed (ACL-3631). Rows of an opened own account
that have a saved Meta id get an on/off switch, a checkbox, a budget window and
Raise budget / Stop; `src/web/static/feed_manage.js` sends the ordinary campaign
commands by id and changes the shown value only for what Meta confirmed. A budget
is changed where it is set (campaign, or its ad set). Stop pauses the ad set of a
campaign with one ad set and says so. The suggestion compares CPA with the goal:
more than 20% below it +20%, at or below it +10%, above it or without FTDs none.
Bulk actions take only the ticked rows on the screen. Rules, sorting by rejected
ads and the command history open in a window over the feed. Only items of the
account of the line are managed: statistics with a short name can bring items of
another own account, they are shown with that account's name and no controls. On
the website the server checks the right to the account on every command; on the
Desktop the account list of the computer decides.

Team accounts in the feed (ACL-3635, Web, role `team_lead`). The page asks
`/api/team-accounts` once and again on fresh statistics, never on a timer or after
a command. A line belongs to a team account by buyer and full name; a line that
stops at its number ("Elf191") also means the only account of that number, one
with a tail of its own never does. `teamItem` on the page and
`team_accounts.saved_list` on the server check it. Commands and Open take the profile from the Hub assignment
(`operational_auth.team_entry`), so the account is not written into the lead's
map; a map that contradicts the Hub is refused. The map also answers by a part of a name, so the profile is asked with
`operational_auth.entry_for` and checked by `verify_entry` before anything is
stopped; a take from under an open window needs `close_window`. The campaign list is the buyer's
saved one, read through the gateway; what the lead changed after it was saved is
added from the command history. Each confirmed change keeps its time in the saved
row (`changed_at`) until the next read, so the later of the two people's changes
is shown. The lead can also take the profile to the laptop and close a profile
opened from here (country menu); Remove stays with the buyer. With
`ACL_PROFILE_COORDINATION=1` only the buyer can take a profile.

Duplicate panel (ACL-3632, `static/duplicate_panel.js`). Duplicate on a campaign
of any buyer opens a panel on the right; a campaign of several ad sets has it on
its row too. What it says is read from the same
`GET /api/company-traffic/duplicate` answer a card is made of: without a saved
composition the ad sets, ads, budget and texts are "Not known", and of a campaign
of several ad sets one is copied, which the panel says; the line "Campaign name
not known" with several ad sets has no Duplicate. Own accounts are
ticked in it, the campaign's country first; Issue and Dead ones cannot be. One
Builder card opens per campaign and account; two ad sets of one saved campaign
are one campaign. A card whose answer differs in anything from the one the panel
showed is not opened: the new answer is shown and the person presses again. With
another buyer chosen in Workspace no card opens and the panel says why. A retry
opens only the cards that are still missing.
`window.aclDuplicatePanel.open(rows, opener)` takes several feed rows:
the Duplicate of the ticked rows uses it.

### Web Campaign Builder Generate

The gateway's approved shared environment must explicitly select the PROD LP
duplication integration and contain its server token and Keitaro API settings.
Keep these settings in deployment configuration. Place the approved
`limited_qa_prod_requesters.json` and the verified `web_bi_mapping.json` next to
the shared environment file. The manager's explicit BI code, email, display
label and requester ID must correspond. Named users can generate, track and
create tracking links only for current self-assigned accounts. Reassigning
an account invalidates access to its previous Generate records. The desktop
configuration continues to work as before.

### Web Builder landing authorization (ACL-3434)

An explicit Workspace buyer selection resolves through the shared BI mapping.
Only a current Hub Admin may delegate to another active buyer. The Hub account
binding must match the prepared local account. Limited QA and Keitaro resolve
the buyer's manager while request bindings retain the Admin, owner and Hub
assignment revision. Re-prepare a changed account before using Builder.
An empty selection retains the signed-in user's own scope.
