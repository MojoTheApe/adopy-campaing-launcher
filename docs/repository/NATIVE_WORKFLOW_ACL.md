# ACL simple parallel GitHub workflow (prepared; not active by this source)

Activate only after the owner has approved the paired cutover: all old writers and
old delivery runs stopped, exact `tracker-state` ref and history retained (and
locked against old writes by the separately approved exact branch protection
where supported), all
existing tasks/approved-source evidence preserved, and reader/writer selection
verified. The actual repository Actions variable `TRACKER_NATIVE_WORKFLOW` and
private operator cutover record must agree. Old checkout/installations must not
restart their legacy writers. The variable is not a permission grant; a missing
or changed expected selection is a stop condition. Until activation the existing
AGENTS, Tracker commands and release flow remain authoritative.

## Normal work

1. Jenya records requirements and dependencies in a real GitHub Issue. Developers
   choose independent unblocked tasks. Reserve exactly one Issue through the
   [Git reservation helper](NATIVE_RESERVATIONS.md) before changing its branch; if another
   developer owns it choose another task. Existing `status:*` phase labels are the
   sole ACL task status authority (not GitHub planning statuses and not the old
   Tracker). Backlog/Todo are waiting, In Progress is work, Review is ready for
   independent review, Approved is ready for integration. A hold or pause never
   makes work complete. `flag:paused` preserves an actual explicit pause and
   prevents new reservation/admission until the genuine resume; it is not blocked. A stopped agent's reservation is not automatically stolen.
   A runtime prerequisite remains `needs: ACL-N` (actual completed delivery).
   For a prerequisite whose code alone is needed, explicitly use one
   `requires-source: ACL-N` line per Issue. Do not silently convert an existing
   delivery prerequisite or remove the human specification. The native claim
   and integration gates verify real integrated source ancestry, the recorded
   exact native admission or original retained legacy receipt, and current
   scope. Paused/blocked/incomplete source work cannot qualify. New code does
   not start merely because another Issue has an Approved or Merged label.
2. Use an isolated worktree and one task branch / source PR, preserving current
   naming and `Tracker issues:` linkage. Keep requirements, classifications and
   dependency links. Start automated tests and a different reviewing agent in
   parallel; do not wait for a review slot or a five-item batch. The reviewer
   records one genuine comment on the exact PR with the actual code/scope/claim
   identity and findings. One shared GitHub login is not independent identity
   proof: the operator must actually delegate review to another session. A
   reviewer does not write the patch. Real owner-only acceptance and live
   campaign/deployment controls remain unchanged.
3. An approved source's unchanged code and requirements keep that source review
   when main moves. A conflict-free exact Git merge of the reviewed source with
   the new base can be admitted without repeating source review. If the branch
   includes any changes beyond that clean result, the Issue scope changes, or
   there is a conflict, obtain genuine review of the changed work. Exact CI for
   the integration candidate still applies. Never declare a prior approval from
   an old label alone; retained approvals are read from their frozen evidence.
4. Whoever assembles/integrates takes the one integration reservation. Integrate
   one ready source directly when current main is included (choose `Native route: direct` in the PR before CI), or combine any ready
   sources in the existing `codex/batch-<id>` branch (one source can also use this
   route without rewriting its PR). Do not fill a batch to an arbitrary number.
   Keep the exact source tips and clean integration; genuinely independent review
   of the combined scope is still needed for a multi-source candidate. Main merge
   must use the exact admitted head/base/tree and real applicable hosted checks.
   After verified source integration and recorded evidence, the actual owner
   releases that integration reservation; the next ready batch can merge even
   while earlier tasks await an installer. Unrelated source work and review can
   continue. A stale claim or an uncertain result is not permission to retry a
   write blindly.
5. After actual main merge, `status:merged` means source integrated, not delivered.
   Proven instruction-only work completes after its exact reviewed main outcome;
   package work stays open until the actual signed stable release contains the
   task and the native Windows verification passes on the exact published bytes.
   The existing installer build/signing, updater trust, installation, update,
   restart, rollback and data-preservation gates remain mandatory. Record actual
   links and evidence in the Issue before closing completed. Do not equate merge,
   tag, artifact, or a passing source PR with a delivered installer. Do not claim
   employee rollout, production Hub change, or live advertising acceptance from
   isolated tests.

## What the central Tracker does

The dashboard reads GitHub and retained history. It does not allocate review slots,
run timers/heartbeats, freeze a queue, perform handoff/approval/merged state writes,
or store new shared JSON. Historical rows and old approvals stay immutable at the
recorded ref; active approved/review/paused/awaiting-package work is preserved. A
frozen-ref drift is visible and stops native admission. All unrelated projects and
the established legacy ACL route remain unchanged before the actual cutover.

## Agent entry points (no extra state writes)

Run final manual admission from a trusted exact current `main` checkout (not a
PR candidate script), with full Git history and source refs fetched;
missing reviewed Git objects are an explicit read/fetch condition, not reason to
change approval. The existing CI job checks native linkage automatically.

- Source PR body: one `Tracker issues: ACL-N` line and `Native claim: EXACT_SHA`.
  Obtain read-only `--review-context` from `python scripts/acl_native_link.py
  --pr PR --cutover-record FILE --review-context`; a different actual agent adds
  `verdict: approved`, their opaque `reviewer` identity and actual `report` to
  that exact JSON and posts one `Native review: <JSON>` line on the source PR.
  Record Approved only after genuine scope review and applicable hosted CI pass.
- Integration: one `Native integration claim: EXACT_SHA` in the actual PR body.
  For grouped PR keep existing batch marker and ordered Issue list. Use
  `python scripts/acl_native_link.py --pr PR --cutover-record FILE --source SOURCE_PR:COMMENT_ID`
  (repeat `--source` in order; old exact frozen approval uses `SOURCE_PR:legacy`
  with its actual adopted Issue reservation and `Native claim` PR marker).
  For a multi-source review first append `--integration-context` and give that
  context to the actual independent integrator-reviewer while CI runs. They post
  `Native integration-review: <JSON>` with verdict, reviewer and report; add
  `--combined-review COMMENT_ID` for final admission. The final read-only command
  requires exact applicable hosted CI, including full exact integrated package
  candidate coverage via the maintained tested-tree evidence. Post its successful
  JSON once as `Native integration: <JSON>` on that actual PR **before** merge.
  Merge only the admitted exact head using GitHub merge commit (not squash/rebase);
  read back original base/head/tree and actual main.
- Source completion: `python scripts/acl_native_release.py merged --pr PR
  --admission-comment ID --cutover-record FILE` verifies the admitted actual
  merge and its inclusion in current main, independently of any old live claim.
  While the current integration owner still owns the original claim, record
  its exact JSON once on the merged PR as an unedited `Native merged: <JSON>`
  line (unchanged values), point each linked Issue to that canonical PR comment
  with `Native merged: https://github.com/maragents/adopy-campaing-launcher/pull/PR#issuecomment-ID`,
  and set `status:merged`. Existing full Issue receipts and the existing coordinator
  `Merged to main in PR ... as .... Verified result: URL` format remain valid. The receipt is
  source integration evidence, not delivery. The actual owner explicitly
  releases their claim and the actual workers release their Issue claims after
  their verified source handoff. Never force release a foreign or uncertain
  claim. Proven instruction-only tasks complete after actual source acceptance;
  package tasks stay open. Old native source receipts can be checked again after
  main advances; the next source integration need not wait for an installer.
- Cumulative package delivery: when a release is requested, take the existing
  integration reservation for publication and select actual current main. Use
  `release-context --pr PR --admission-comment ID --claim-sha CLAIM --run RUN`
  with the latest applicable admitted package PR (its source may be an ancestor
  of current main), the current reservation and actual successful CI on that
  exact current main. Add `--cutover-record FILE` as usual. Annotate its
  deterministic tag with existing `CI success <run URL>` and one
  `Native release: <JSON>` line returned by that command. Create the immutable
  annotated source tag only under authorized integration delivery, never repoint
  a tag. Existing signed release workflow checks that exact authorization and
  full main tree tests. Keep the current reservation until actual publication
  disposition is known. Nothing changes the installer or its signature checks.
  Run existing **Verify published release tag** for the actual latest stable tag
  and recorded previous tag once. Use `published-evidence --pr PR
  --admission-comment ID --run VERIFY_RUN --cutover-record FILE` for each included
  admitted package PR (optional repeated `--issue N` restricts to still-open
  members during reconciliation). The exact signed manifest and successful
  Windows proof must include each requested Issue/PR and actual earlier source
  merge ancestry. Post actual `Native delivery: <JSON>` and links before
  checking acceptance/closing only fully satisfied Issues. The same genuine
  verifier can cover many batches; no fake intermediate installer or repeat CI
  is required. A newer trusted verifier main is allowed but cannot substitute
  another package or source PR. Keep unmet/indeterminate tasks open.
- A transferred pre-cutover Merged/pending Issue **does not** need a fake new PR.
  If the actual latest signed stable manifest still contains its original admitted
  source PR, one genuine native published-tag verification can serve every
  individually proven old receipt. Use `retained-delivery --issue N` (repeat only
  eligible raw GitHub numbers) `--claim-sha SHA --run VERIFY_RUN --cutover-record FILE`.
  It reads frozen original scope/receipt/PR/tree and actual signed manifest+job
  log; output includes immutable original receipt provenance. Missing scope,
  expired/unknown proof, policy mismatch or absent signed manifest coverage stays
  pending. Preserve all old history and existing release/installer controls. This
  recovery path is optional and is never part of ordinary new task delivery.
  For the already published Dec26 stable release `.2550`, the original verified
  Windows run `52012117442` is accepted only through this retained-delivery
  route: exact original successful job and receipt, transferred numeric repository
  and release IDs, unchanged installer asset digest, and exact signed manifest
  bytes independently verified against the publisher key. The signed issue/PR
  mapping and original frozen scope/ancestry remain mandatory. No new installer
  or repeated Windows test is required for this historical reconciliation.

## One-time controlled cutover source (not a general workflow exception)

The native workflow source itself changes local control scripts and existing CI
workflows outside the current pinned process-support file declaration. That old
rule does not self-authorize this new source, and there is no product change to
publish. Use one **explicitly owner-authorized** administrative source-only
bootstrap after the genuine old terminal integration handoff and every old writer
and delivery run is settled/fenced. Review the exact control-only candidate,
verify unchanged product/runtime/packager/pins and all applicable hosted CI on
its exact head/tree, bind the actual PR and paired frozen state in the cutover
record, and record its actual accepted main and reviewed source evidence directly
on the bootstrap Issue. Do not create a product release or a fictitious old
Tracker receipt. If the owner has not explicitly approved that exact exception,
retain the old workflow and do not activate. This is not a generic skip/override
for subsequent ordinary work, and cannot waive any genuine product requirement.
