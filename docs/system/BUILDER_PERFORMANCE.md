# Builder performance — ACL-3314

## Current implementation

The builder retains the existing draft format and now mounts one complete editor.
Inactive campaigns have a compact projection of native controls, without the
editor labels, dropdown options, previews, schedule grids or their listeners.
This compatibility design preserves native successful-control/FormData semantics
and existing audit contracts. It is not a pure record-only store: control and
tree costs still grow with the active working set.

- Audit badges build one campaign index per refresh instead of rebuilding the
  entire tree once per badge. Readiness indicators also index slots once.
  An ordinary edit validates its account, including delayed editor/preview
  responses. Other accounts reuse display summaries; missing summaries block
  the UI gate. Global dependency/selection refreshes validate all campaigns.
  The pre-submit gate and public audit API always read fresh inputs and never
  authorize publication from display summaries.
- Input-driven readiness refresh is scoped to its account form; general job
  updates retain the full selection/lock refresh.
- Daily campaigns allocate a grid placeholder rather than 168 hour cells and
  their surrounding markup. Lifetime mounts the grid from the stored schedule;
  returning to Daily frees the grid without deleting that schedule.
- A preview checks missing creatives within its campaign. Changes to the
  creative library and complete publish checks retain their wider scope.
- Debounced autosave reads dirty account forms. Explicit saves, incoming server
  reconciliation and pagehide retain the complete flush. Existing entries and
  deletion tombstones retain the original merge rules.
- Creation and duplication assign stable campaign IDs immediately, independently
  of when the tree next paints.
- Publication snapshots retain account/campaign IDs instead of DOM nodes.
  Receipts resolve the current editor or saved record by that identity; a
  deleted ID cannot mark its replacement.
- Switching editors recreates only the chosen editor. Schedule enablement, typed
  text, unfinished searches, freshness and receipt-bound copy numbering survive.
  An unfinished Instant Form retains its small live panel and local file picker.
  Removed campaigns are compacted before the existing ten-second removal Undo.
  View swaps do not generate draft edits: real pending mutations are drained
  before the swap, and its generated observer/input events are excluded from
  autosave. This prevents hydration from overriding a newer server draft.
- Copy Undo retains IDs and content revisions, including unfinished search/form
  input. It resolves current controls after remount; edited copies are preserved.
  Multi-account Undo checks every target before removing any. Removal Undo keeps
  compact controls for its short recovery window, not complete editors.
- Archive/restore is explicit. Archived records remain in persisted drafts but
  leave the tree, validation and publication working set. The archive list shows
  account/name and Restore. An unfinished Instant Form blocks local archive until
  the user finishes or cancels it. If another tab archives the campaign meanwhile,
  this tab retains that small live form panel and file picker by campaign identity
  and restores it when the campaign returns. Like other unfinished local file
  selections, this in-memory recovery does not survive closing the tab.
- Buyer-scoped lifecycle revisions are stored separately from ordinary content.
  Stale or old-client-shaped saves cannot unarchive a campaign or erase that
  authority with a tombstone. A shared admission lock orders archive against job
  creation. Publication checks IDs, refuses archived records and refuses legacy
  requests without complete identities for affected accounts, across buyer changes.

## Measured baseline and targeted-stage result

Windows, Python 3.13, Playwright Chromium 149.0.7827.55. Real rendered template,
ten synthetic accounts, one ad per campaign, all HTTP mocked. The same script
created campaigns, opened the first editor, then dispatched twelve input events
with 450 ms between samples. Frame delay is measured through two animation-frame
callbacks; it is a lab proxy, not field INP. Runs are sequential and can vary with
machine load. The browser's rounded heap metric is not usable memory evidence.

| 50 campaigns | Main baseline `56270cddd` | Targeted stage |
|---|---:|---:|
| Synchronous input handler, observed range | 241–442 ms | 18–42 ms |
| Input through two frame callbacks, observed range | 377–864 ms | 36–113 ms |
| DOM elements after editor opened | 36,250 | 25,800 |
| Hour cells | 8,400 | 0 |

The regression test failed on the original implementation with a median handler
duration of 418 ms. It checks handler duration only. Delayed validation, saving,
layout and painting need the separate profile; long tasks remain in this stage.
Reproduce the lab profile with
`python tests/builder_performance_probe.py --campaigns 10 50 --output output/builder-profile.json`.
Use `--campaigns 100 200` for the larger stress cases; do not run latency
measurements concurrently with other test suites.
The initial diagnostic run returned JSON for external script requests; its page
errors made that run unsuitable as evidence. The numbers above use the corrected
offline routing with no page errors.

A later six-sample stress run after the per-refresh validation reuse measured
53–65 / 107–148 / 274–461 ms handlers at 50 / 100 / 200 campaigns respectively.
The corresponding two-frame ranges were 134–202 / 350–433 / 661–1,264 ms, with
25,800 / 49,715 / 97,635 elements and no page errors. These sequential runs are
not controlled evidence for an incremental speedup from validation reuse.
The larger cases still need the model/editor migration; long tasks remain.

## Verification

`tests/test_builder_large_workspace_browser.py` covers the fifty-campaign input
handler, absent Daily grids, coalesced edits to two accounts, subsequent edits
preserving the other account, and Lifetime → Daily → Lifetime schedule retention.
Existing editor, lifetime, media and missing-file tests passed (107 checks before
the final schedule-unmount and ID refinements). After the ID fix, 96 selection,
drag/copy/Undo, identical-name and copy-number restore checks passed. The earlier
persistence run passed its 31 checks before exposing the ID issue in selection.
The explicit schedule remount regression also passed. Secret scanner and import
smoke passed. These are targeted checks, not the full hosted product matrix.
The validation-reuse follow-up passed 17 browser checks and the additional
50-campaign validation-count regression. Packaging ran 172 tests with five
environment errors caused by empty Git config values being dropped from child
process environments. Preserving those settings through GIT_CONFIG_PARAMETERS
made the two affected test methods (including their four subcases) pass; this
was not a second clean run of the complete packaging suite.
The identity-based receipt change passed 39 large-workspace and identical-name
browser checks; the three receipt-specific cases then passed with additional
coverage for an unmounted record and reservation of a deleted campaign's name.
The editor-remount case was reproduced failing before the change.
Another 33 selection, drawer and large-workspace checks passed after the receipt
change. Hosted verification of `ff1cd6df5` passed Windows and four Linux shards,
but failed two Linux shards. Two failures were test source-extraction markers
that assumed the previous audit signature. A copy-number failure was reproduced
deterministically by refreshing an edited name twice: the second refresh lost
the old name's build receipt. The slot now remembers that receipt match for its
current copy number. The event-log writer's extra-row failure did not reproduce
in its isolated nine-test run; it is not claimed fixed by the builder changes.
The follow-up run passed 190 copy/freshness/reload/audience/plan checks, then its
event-log test failed because that local command explicitly disabled logging.
The nine event-log tests passed separately with that switch removed. The local
disabled-log failure differs from the hosted extra-row failure above.

An intermediate selection test exposed an ID-assignment dependency on full tree
refresh: it read an unset ID immediately after adding a campaign. IDs are now
assigned at creation and duplication. Do not replace this behavior regression
with a fixed sleep.

## Single-editor measurements and limits

Pre-review offline Chromium runs, ten accounts, six input samples, one ad per
campaign. Thirty editor switches, twenty animation-frame scroll steps, five
campaign copies plus explicit save, and reload from the saved local draft follow.
DOM counters include retained browser nodes after explicit CDP garbage collection;
they are not heap-byte measurements. First-time initialization can add nodes.

| Active campaigns | Elements | Input handler | Input through two frames | 30 switches | Copy five + save | Reload restore |
|---|---:|---:|---:|---:|---:|---:|
| 50 | 11,785 | 23–31 ms | 53–93 ms | 3.85 s | 0.76 s | 2.20 s |
| 100 | 21,390 | 55–82 ms | 173–268 ms | 8.42 s | 1.90 s | 6.99 s |
| 200 | 40,690 | 187–279 ms | 449–924 ms | 26.17 s | 5.07 s | 20.54 s |

All cases have zero Daily hour cells and no browser exceptions. Retained nodes
before/after thirty switches were 66,704/68,206, 127,554/130,248 and
249,434/249,584 respectively. A separate warmed 45-switch regression checks
bounded growth (<500 nodes) after collection. Twenty scroll frames took
312/338/1,159 ms; at 200, background work still interrupts scrolling.

With three ads per campaign, the 100-campaign run measured 33,206 elements,
183–202 ms input handlers, 404–586 ms through two frames, 22.55 s for thirty
switches, 4.63 s to copy five/save and 18.08 s to reload. Retained nodes were
207,012/207,056. The initial 200-by-three run exceeded the probe's 30-second
click timeout; this is a recorded stress failure, not responsive performance.

Local validation includes 123 lifecycle/persistence/merge/reload checks; 63
cross-account copy/drag/Undo checks after the final revision guard; archive
reload/restore, stale-tab writes, failed requests, future clocks and both local
and remote unfinished-form recovery; schedule, multiple-adset, receipt and
warmed memory regressions. Existing browser fixtures now mount an editor before
interacting with editor-only buttons. Secret scanner and startup import smoke pass.

The reported 50-campaign case meets the proposed lab input target in these six
samples and averages 128 ms per switch. This is not a field percentile guarantee.
Large active sets still have long tasks; archive is the working-set control,
not a claim that 200 active campaigns are now equally fast. Full record-only
validation/persistence would be the next architectural change if large active
sets must stay responsive. A virtual rail alone cannot remove hidden control,
audit and serialization work. Workers cannot operate native controls; thumbnail
or module-loading changes do not address the measured synthetic input workload.
No speculative virtualization, worker or framework migration is included.

Formal review subsequently found an input path still triggering global audit.
That path is now scoped to the changed account, with regressions for delayed
preview responses, fresh submission checks and global-rule invalidation. The
table above records the earlier implementation, not measurements of that fix.
The follow-up 50-campaign run measured 23–28 ms handlers, 51–63 ms through
two frames, 11,785 elements, 4.01 s for thirty switches, 1.01 s copy/save and
3.44 s reload. There were no page errors. The source correction passed 224
preflight/archive/large-workspace/server-draft checks, the separate global-rule
invalidation regression, 15 focused server-reload/teach-dot/tree/scoped checks
and the previously failing workbench/video/copy helper scenarios.
Hosted checks of `7646c803e` passed Windows and installer verification; four
Linux shards exposed editor-fixture assumptions and two product issues (false
hydration edits and stale rail names for compact campaigns). Those findings were
fixed before the next source handoff; their old failed run is not release proof.

Full source review, hosted coverage, admitted integration and package verification
remain separate release gates. Local measurements are not release proof.

When replacing FormData, preserve successful-control semantics: draft snapshots
also store disabled and UI-only fields, which must not be blindly submitted.
Keep multi-tab deletion tombstones, unsaved active input, selected/all distinction,
busy-account locks and existing publication modes. No live ads are used as tests.

## Archive compatibility finding

An earlier archive prototype was tested locally, then removed from the source after
independent review found an unsafe merge contract. Putting `archived: true` on a
v4 campaign and using its ordinary `touched` value is insufficient: a stale client
can edit the same campaign later and send a newer record without that flag.
The existing `merge_keep` correctly chooses the newer content, but that also
silently unarchives the campaign. Older clients additionally render archived
records because their layout does not understand the flag.

The replacement uses separately versioned lifecycle intent and an authoritative
publication check. Regressions cover stale-client edits, old-client-shaped saves,
tombstones, optimistic revision conflicts, lost-response retry, restore/reload,
partial or duplicate publication IDs, legacy buyer changes, busy admission races,
and corrupt lifecycle data failing closed before any content write.
