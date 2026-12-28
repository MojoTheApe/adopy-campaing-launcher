# Five independent source reviews

[Parent ACL-1874](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/874)
records completed service publication, state migration and fresh protected-board proof.
[Source child ACL-1875](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/875)
implemented the owner's 2026-10-13 Flow change. Shared standard support is
[MR-22](https://github.com/MojoTheApe/master-repo/issues/22); the compatible Tracker
engine is
[TT-97](https://github.com/MojoTheApe/task-tracker/issues/97).
Maintained service/registry rollout uses its linked Tracker operations, including
compatible publication alongside other reviewed shared work.
**Live ACL execution now uses schema 3 with five Workers, five source reviews and
batches of five; the separate integration review capacity remains one.**

## Cross-machine dispatch (ACL-3476)

Use one real release coordinator for the current selection across all machines.
Before dispatch, confirm that executor is available in the shared release thread
and match its actor and session against the shared execution board. Registration
alone does not establish liveness. Use the same reviewed ACL checkout on both
machines. The ACL adapter checks the registered Coordinator role and nonempty
session on each `start`, `work` and `execution review-acquire`. For a queued
source PR, the review coordinator must match the task coordinator.
If the read fails, retry after checking the shared board. Never invent an actor
or reuse another session. This is a scheduling check, not a grant of authority.

Before selecting reviews, after each main change and before changing machines,
run `python scripts/acl_task_tracker.py coordination-check` from the repository
root. It reads the shared execution snapshot and GitHub main without changing
either. Exit zero means no warnings. On nonzero inspect the messages. A changed
approval baseline needs a native compatibility check. A missing registration
does not mean the old executor stopped. These findings do not authorize editing
the board or block unrelated work. Recheck the actual board before admission.

For handover, record the outgoing and incoming coordinator, selection, exact
main and PR heads, current claims, review states and unfinished checks in the
shared release thread. Confirm the incoming session before new dispatches.
Keep existing ownership until the recorded coordinator or actual intake/batch
owner completes a native return or authorized takeover. For an unregistered
coordinator on an Approved task follow [TT-209](BATCH_INTEGRATION.md#owner-authorized-unregistered-coordinator-recovery--tt-209)
only when its prerequisites hold. Otherwise escalate with the task ID and
reason. Do not bypass recovery or reset claims.

## Final review for the next batch

This standing ACL scheduling instruction applies to every coordinator and
reviewer before dispatch, acquisition, resumption and approval. The shared
Tracker still enforces its native claims and checks. A scheduling decision
grants no authority to change a task.

1. Keep up to five implementation slots busy independently. Workers may
   implement, test, check conflicts, open PRs and hand off later work into
   the normal review queue. Leave it queued without a reviewer claim.
   Preliminary feedback does not count as final approval.
2. One release coordinator records one ordered selection in the shared
   release coordination thread before dispatch. Include the coordinator,
   current main SHA, one to five task IDs, PRs, head SHAs and any existing
   approvals. Give urgent owner priorities first, then dependency order,
   priority and queue age. Use a smaller batch when necessary. Share the
   same selection with every reviewer. Conflicting or missing selections
   block new final reviews until reconciled by that coordinator.
3. Each reviewer checks live Tracker execution and GitHub against that
   selection before taking a slot. Count distinct selected tasks across
   queued, reviewing, returned for fixes and approved states. An approval
   releases a reviewer slot but keeps its batch place. Never admit a sixth
   task by replacing a completed review. Leave existing approvals and
   active claims intact. Reconcile prior work before opening another group.
4. During frozen intake, integration or pending main confirmation, defer
   other batches. Only review required repairs of the current batch through
   the existing return and refresh procedure. For an urgent change before
   freeze, the coordinator may replace an unreviewed, unclaimed entry and
   must publish the revised selection before dispatch. Once frozen, follow
   native recovery rules. Never silently change membership.
5. Recheck main, PR tips, scope, ownership, policy, required CI and current
   approvals before explicit intake of the selected IDs. Stop on drift.
   Reuse only evidence accepted by the current engine. Return stale work
   through its authorized coordinator for author checks and independent
   review. Never copy approvals, impersonate a prior owner or reset claims.
6. After the merge is recorded, the line is free and the new main is
   confirmed, resolve the next group against that main. Schedule direct
   instruction-only reviews separately between groups because they also
   change main. Keep the existing independent integration review and all
   deployment gates.

With 15 queued tasks and stable inputs, select 1–5, then 6–10 against the
new main, then 11–15. If 2 needs changes, its place remains reserved.
If main changes before intake, pause admission and revalidate the group
before proceeding. The limit counts tasks, including those with multiple
review attempts. It does not promise a fixed number of CI runs.

The original ACL-1875 cutover selected reviewed, merged Tracker
`46283b8a6fe444065838e136c89ef4ed64bd1528` ([TT-97 / PR98](https://github.com/MojoTheApe/task-tracker/pull/98)).
Its portable read-only helpers were exported from that exact clean official checkout;
ACL retains its guarded client and relocated checker configuration path. The
matching reviewed merged Master/Action pin was
`8ce271dc289b6a7ef24498ed3d9d92cb78694a3d` ([MR-22 / PR23](https://github.com/MojoTheApe/master-repo/pull/23)).
Those original descriptor/lock and Action pins matched their actual clean official sources.
Updating source pins cannot mutate old live state or prove compatible service publication.
The earlier independently reviewed shared runtime `919b5f6d` preserved the selected
Tracker engine bytes. The maintained publication below supplies the actual activation
prerequisite; it does not replace the consumer engine pin.

ACL-1892 updates the common standard/Action to reviewed merged Master
`eca8a857d9f7f81160bf248f9f9e3109a21ade49` ([MR-26 / PR27](https://github.com/MojoTheApe/master-repo/pull/27))
and compatible engine `0d1fad44f5fdbef64b061324e9a1292fb77fb725`
([TT-107 / PR108](https://github.com/MojoTheApe/task-tracker/pull/108)). This compatible
source upgrade preserves the already active schema-3 configuration and ownership;
it does not repeat the dated migration below or enable optional maintenance/CI
evidence policies. Follow [VERIFICATION.md](VERIFICATION.md) while retaining ACL's
bounded local collector and full applicable Windows/installer acceptance.

## Verified live activation — 2026-10-13

Source child ACL-1875 completed its genuine old-v2 independent source review,
combined review, full applicable Linux/Windows/installer checks, isolated exact-tree
stage verification and normal Merged handoff through [source PR876](https://github.com/MojoTheApe/adopy-campaing-launcher/pull/876),
[combined PR877](https://github.com/MojoTheApe/adopy-campaing-launcher/pull/877) and
[unchanged main promotion PR878](https://github.com/MojoTheApe/adopy-campaing-launcher/pull/878).
Authoritative main is `72a2d2c21aa42f1a388d32ea27ba2c8253ee7854`, tree
`07b36d28348a356324df59951442177253074ac8`.

[TT-102 / PR103](https://github.com/MojoTheApe/task-tracker/pull/103) aligned the
maintained ACL fallback; [TT-104](https://github.com/MojoTheApe/task-tracker/issues/104)
verified actual compatible publication at
`57b1674d34049b88490908fc69c25747059a27d4`, preserving authentication, data,
the accepted interface and the sole event writer.

After owner-confirmed development pauses and supported ownership handoffs,
idle `execution migrate --preserve-review-queue --preserve-closed-review-handoffs`
adopted schema 3 at **14:52:32 UTC**. An independent non-implementing Reviewer
accepted the complete private before/after comparison and fresh protected canonical
and root ACL projections synchronized at **14:52:52 UTC**, observed at 14:54:01 UTC.
They expose implementation5 / source-review5 / integration-review1 / batch5.
Canonical digest is `ed2b97db938f0898abd8573f8545d5329e673560f9b8dfa1bda84673ea3ef73a`;
root digest is `4f8adca16c7fa97fcf69a9f1fccf6c237514fbb1ab44e2a198f7fac480fd1c4b`.

The 37-item queue/order, actors/authors, handoffs, approvals/history, completion and
delivery records, new ACL-1879/1880 stopped-work and intake-dedup history are preserved.
Closed unmerged source pairs 406/407 and 433/439 remain unfinished. Only the supported
policy change, empty source-review pool and one adoption audit were added. Other
owner-paused tasks remain paused. All 71 aliases, +1000 IDs, six modules, 74 historical
completions, pristine template ancestry and the delivery fingerprint remain intact.
Private state and raw evidence remain access-controlled. This activation supplies
no stable ACL release, employee rollout, browser or live advertising/pilot receipt.

## Selected policy and independent ownership

Both `delivery.json.workflow.execution` and `tracker/config.json.execution_policy`
select exactly:

```json
{"schema_version": 3, "implementation_limit": 5, "review_limit": 5, "batch_limit": 5}
```

Schema 3 permits implementation capacity 1..16, source review capacity 1..5 and
batch size 1..5. Schemas 1/2 retain review_limit 1. ACL keeps five Workers,
five source Reviewers, one integration Coordinator and one independent combined
Reviewer as separate limits. Every simultaneous source/integration lane belongs
to a distinct actual Reviewer run; a single run cannot manufacture independence.
A host's real available agent capacity may be smaller than the repository limit.

Each source retains its genuine Worker/branch/claim, singleton PR and current
independent scope/head/base/tree review. Acquire by `execution review-acquire --pr`,
and resume/return/approve using that lane's claim. `record-review` identifies the
same PR/lane/session. `batch approve` releases only that source slot; returned,
stopped or uncertain operations preserve the other owners and their evidence.
The sixth source waits until one of the five slots is released.

Source review and approval may continue while the combined-batch Reviewer holds
the separate integration lane. Approved backlog remains unbounded; only the frozen
batch of at most five reaches stage. Source checks never prove the combined tree.
ACL's CI selector preserves affected checks for one-task sources and full applicable
checks for batch/stage/promotion, manual/release or uncertain policy/routes. The
batch helper preserves exact frozen tips and supports v2/v3; unrelated source
reviews do not block assembly, while an integration review blocks reassembly.

Instruction-only review consumes one source slot and retains it through admitted
main/Merged. Every held process lane blocks new intake/batch creation. Its direct
main admission also waits for stage/intake/integration to be idle, as described in
[PROCESS_INSTRUCTIONS.md](PROCESS_INSTRUCTIONS.md). These rules prevent a process
merge from silently changing an existing frozen baseline.

## Preserved old-policy source handoff and migration procedure

At original intake the live state was v2 with implementation5/review1/batch5; two
genuine Workers and one assembling integration batch were active. The steps below
retain the completed cutover procedure and its recovery controls. Never steal,
release or edit another run's ownership, infer that it stopped, or clear state.
The original ACL-1874 author preparation is preserved through its supported
stopped handoff and a fresh ACL-1875 source claim by the same genuine Worker run
in a separate isolated checkout. The original branch, worktree and full parent
acceptance remain intact. Source child ACL-1875 used free implementation capacity;
its Merged handoff released source integration ownership before parent migration.
Source merge alone left migration/verification open until the dated acceptance above.

1. Finish source child ACL-1875 under the genuine current main v2 configuration and
   exact old engine `086aaa98f2e807d640105be2929714d0b7331f21`. Keep the actual
   config and raw evidence privately with access controls. Use its genuine Worker
   claim -> handoff -> independent source review -> Approved -> Coordinator batch
   -> independent combined review and complete applicable hosted Linux/Windows/
   installer checks -> actual stage -> exact-tree isolated package verification
   -> unchanged main promotion -> normal per-task Merged handoff. New head policy
   cannot operate on old live state; never fabricate a transitional config.
   For post-main completion only, GitHub may automatically mark the main-targeted
   source PR merged when the real promotion contains its frozen tip. The old
   `086aaa98f2e807d640105be2929714d0b7331f21` engine predates the reviewed
   [TT-89 containment fix](https://github.com/MojoTheApe/task-tracker/issues/89)
   and can then refuse normal `merged`. Keep the existing genuine v2 config,
   source approvals, Coordinator/review ownership and exact stage/main evidence.
   Invoke the clean reviewed fixed engine
   `46283b8a6fe444065838e136c89ef4ed64bd1528` explicitly from its checkout with
   `python -m tracker --config /absolute/genuine-old-v2-config.json`, followed by
   the same `merged` preview/apply and `batch close-sources` arguments from its
   pinned guide. This bounded recovery verifies unchanged source scope/review/tips
   and actual containment in that exact admitted main promotion before normal
   durable completion/cleanup releases ownership. Approval, intake and pre-main
   admission still require open unmerged sources. It neither migrates state nor
   selects the prepared schema-3 configuration. Do not patch the old runtime,
   change its lock or use a mismatched `TASK_TRACKER_HOME`; the project launcher
   enforces its exact pin. Never hand-edit claims or completion records.
2. Before actual migration, verify publication of the reviewed compatible Tracker
   service through its maintained route
   and align the maintained ACL fallback via the reviewed shared companion. Verify
   authentication, protected snapshots, last-good data and the single event writer.
   Do not infer deployment or migration from a source pin or registry edit.
3. Let every genuine Worker, source/integration Reviewer, intake, batch and stage
   owner finish normally. Reconcile stale Approved sources against current main
   under the old rules before migration; preserve queued authors and original
   handoffs. Source and reviewed compatible pins must be integrated consistently.
4. Save a private before-state snapshot. From actual reviewed merged ACL source and
   its exact compatible engine, preview `execution migrate --preserve-review-queue
   --preserve-closed-review-handoffs`, then apply the same options with `--apply`
   only after inspecting the unchanged queue/Approved/history and explicit closed
   pairs. Implementation and batch capacities stay five. Closed unmerged historical
   sources remain unfinished; the preservation flag supplies no ready PR/approval.
   Review, approval and admission still require a current open ready source.
5. Compare private before/after state, preserving queue order, handoff actors/authors,
   verified approval history, task/completion/delivery records, six modules, 71 aliases,
   +1000 IDs and the 74 historical completions. Only supported policy/pool and
   migration history changes are permitted. Never hand-edit or overwrite state.
6. Verify a fresh digest-covered protected ACL board showing capacity five and
   distinct source/integration occupancy/owners, with retained queue and delivery
   projection. Keep tokens, claim/session IDs, paths, raw reports and private
   evidence out of public artifacts. Browser verification remains excluded by the
   owner's existing decision. Record actual server-side evidence and limitations.

Pristine `.workflow/template-base.json` and project-owned system/runtime files
are preserved; this explicit policy adoption does not regenerate them. Descriptor
draft status remains because standard VERSION1.0.0 has no published release.
Delivery fingerprint remains
`302d13abcb245858eb810380630d4a2845b1d0f516981281bb4c9dfa950dae21`.
Frozen compatibility master, installer/updater, machine data, backups/recovery and
draft-only campaign controls retain their actual procedures and authorization.
