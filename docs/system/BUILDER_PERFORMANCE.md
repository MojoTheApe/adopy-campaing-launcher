# Builder performance — ACL-3314

## Current implementation

The targeted optimization stage retains the existing draft format and DOM-backed
editor. It is not the completed data-backed single-editor migration.

- Audit badges build one campaign index per refresh instead of rebuilding the
  entire tree once per badge. Readiness indicators also index slots once.
  Badge and publish-gate validation share a result only within that synchronous
  refresh; no validation result survives into a subsequent edit.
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
  deleted ID cannot mark its replacement. This is a migration prerequisite,
  not permission to unmount inactive sibling campaigns yet.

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

## Remaining accepted scope

ACL-3314 remains incomplete until these are implemented and verified:

1. Data-backed campaigns and one active full editor. Keep one authoritative
   draft model; move tree, selection and bulk commands off full form traversal.
2. ID/revision-based copy/Undo and publication snapshots. Receipts now use IDs,
   but ad-copy and bulk-remove Undo still retain DOM references; detaching
   editors alone is unsafe. Record-only receipts also need the store migration
   before unmounted siblings can safely coexist with mounted ones.
3. Explicit working sets/archive with restoration, clear publication scope,
   buyer isolation and concurrent-merge behavior. Archive is not deletion.
4. Reproducible 100/200-campaign and multiple-ad stress measurements, including
   restore, bulk copy, scrolling, retained memory and delayed work.
5. Apply virtualization, asynchronous per-entity persistence, workers, media
   thumbnails or module loading only to measured remaining bottlenecks.
6. Full source review, required hosted coverage, admitted integration and
   verified package delivery. These targeted measurements are not release proof.

When replacing FormData, preserve successful-control semantics: draft snapshots
also store disabled and UI-only fields, which must not be blindly submitted.
Keep multi-tab deletion tombstones, unsaved active input, selected/all distinction,
busy-account locks and existing publication modes. No live ads are used as tests.

## Archive compatibility finding

An archive prototype was tested locally, then removed from the source after
independent review found an unsafe merge contract. Putting `archived: true` on a
v4 campaign and using its ordinary `touched` value is insufficient: a stale client
can edit the same campaign later and send a newer record without that flag.
The existing `merge_keep` correctly chooses the newer content, but that also
silently unarchives the campaign. Older clients additionally render archived
records because their layout does not understand the flag.

Archive/restore therefore needs separately versioned lifecycle intent, preserved
independently of ordinary content edits, and an authoritative publication check
that handles old clients. Required regressions include stale-client edits after
archive, old-client-shaped saves, restore racing an edit, and publication from
an already-open old dashboard. The removed prototype is not a shipped feature.
