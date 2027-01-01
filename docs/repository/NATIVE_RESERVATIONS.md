# Native ACL reservations — one per Issue, one integration owner

This small coordination helper is for the expressly selected new ACL mode only.
Installing the file or merging its source does not switch the old writer. After
controlled cutover, the existing GitHub Issue `status:*` phase labels are the
only active phase source. A reservation is ownership, not a phase, approval,
queue slot, timer, delivery receipt, permission to merge or permission to release.
The frozen Tracker branch remains historical; do not edit or hydrate its giant
state for ordinary ownership operations. Paused and blocked Issues stay distinct.

## Worker

Pick a real open unblocked, unarchived, unpaused native Issue in Backlog/Todo or
In progress. Use its **actual GitHub Issue number** (not the displayed ACL ID
with its historical mapping/offset). Set one distinct nonsecret opaque actor and
session per actual agent; never publish human names, credentials, conversation
IDs or private context in these public reservations. From the selected checkout:

```sh
python3 scripts/acl_native_claim.py acquire issue-N --actor Worker-OPAQUE --session SESSION --cutover-record FILE
```

This atomically creates the reservation only if its ref is absent. Retain the
returned exact `claim_sha`, nonce and actual owner identifiers. If already held
by another actual attempt, choose another eligible Issue; never overwrite it.
The attempt nonce is printed before the push: if a reply is uncertain, inspect
`show` and retry only the same actual attempt (`--nonce NONCE`). The same actor,
session and nonce return the existing reservation; a new nonce is not the same
attempt. A failed read is not proof of an absent ref. If a pause, blocker or
frozen-ref drift appears during acquisition, stop; inspect the actual reservation
and use its genuine owner's explicit release if appropriate.

Transferred existing open Review/Approved work with no new reservation is not
ordinary selectable backlog. After actual authorized owner handoff (including a
verified stopped old owner at cutover), acquire only its real existing local
source PR using the same command plus `--adopt-existing SOURCE_PR_NUMBER`.
The helper verifies exactly one retained Review/Approved phase, the actual open
same-repository main source PR, and its explicit linkage to precisely this Issue.
It preserves the original phase and review evidence; it does not accept or
recreate an approval. A changed head still needs genuine current review/checks.
Never treat this explicit handoff as permission to take another active owner.

Set the selected Issue phase only through the ordinary native Issue procedure,
then implement on its isolated working branch. Keep the reservation through
handoff and review; reviewer does not become its owner. The source/integration
procedure reads the live exact claim SHA and actual owner. A claim remains valid
after compatible main changes; independent source admission proves current
content/base and CI separately. After verified source integration and recorded `Native merged` evidence (or a deliberate
stopped owner handoff), the actual owner explicitly releases the exact claim.
Package tasks remain open, awaiting real package verification:

```sh
python3 scripts/acl_native_claim.py release issue-N --claim-sha EXACT_SHA --actor Worker-OPAQUE --session SESSION --cutover-record FILE
```

The next actual Worker may acquire only after release. No elapsed time, session
silence, label change or guessed crash frees an Issue; do not reuse another
session's identifiers. Never continue work after release. If release is uncertain,
inspect with `show issue-N`; if a newer owner is present, do not retry deletion.

## Integration

One actual integrator acquires the `integration` reservation using the same
command and their distinct actor/session. It serializes admitted source changes,
not the work of individual agents. It has no task list, capacity, review queue or
batch size. Independently reviewed ready tasks may be integrated singly or in a
compatible subset under the existing actual source/installer and release checks.
Read the exact integration claim during final admission and keep it through the
actual controlled source integration. Release explicitly after the chosen operation
is settled and source evidence is recorded, without waiting to publish an
installer. Source review and tests may run in parallel while other Issues have
their independent ownership. When a cumulative package is requested, acquire the
same single integration reservation again for exact current-main publication;
release only when actual publication disposition is known. Existing package
verification and acceptance are unchanged; an earlier source claim is not
needed to verify a later signed package. Do not retain a lock for speculative
future tasks.

## Recovery and evidence

If actual owner cannot release, only the authorized operator may perform a
recovery. Establish that the old actual agent stopped and that no merge, write,
review return or external action remains uncertain. Record genuine authorization,
stop/accepted-result evidence and reason in an unedited same-repository Issue/PR
comment with one exact `Native claim recovery: EXACT_SHA` line (the original Issue
for an Issue claim; the relevant integration PR/Issue for integration). Then:

```sh
python3 scripts/acl_native_claim.py recover issue-N --claim-sha EXACT_SHA --actor Operator-OPAQUE --session SESSION --recovery-comment COMMENT_ID --cutover-record FILE
```

This verifies the actual live approved mode, saved cutover/ref, exact current
claim and unedited authorized collaborator report before conditional deletion.
The shared GitHub account cannot technically prove which person or agent stopped;
so the operator's real stop/authorization is required, not the marker alone.
Do not release an unresolved operation to make the dashboard clean. If a newer
claim appears, the old recovery cannot delete it. No blind retries or forced
replacement are supported.

## Mechanism and limits

Each resource has one dedicated `refs/heads/tracker-native-reservations/issue-N`
or `/integration` ref pointing to a unique orphan empty-tree commit. Commit
records contain only repository ID, resource, opaque actor/session, random
nonce and public main SHA at acquisition. These public metadata are not secrets.
Use Git's native compare-and-swap lease: acquisition expects no previous ref;
release expects the exact old commit. No ordinary command updates/force-replaces
a held ref or appends to a shared state file. The temporary local Git object store
is discarded. There is no new database, server, background task or new credential.
`show` is read-only and can diagnose even an uncertain cutover. Manual writes
require the approved non-secret private selection record, matching actual repository
variable and unchanged frozen legacy state ref; drift after a write stops work.

Current ACL CI/descriptor/installer push filters are only master/main/stage;
release listens to acl-release-* tags, complete-delivery only to main CI. The
reserved branch namespace is outside them and contains no workflows. The shared
board's push handler recognizes main and tracker-state, not these refs. Do not
open PRs from reservation branches or change their namespace without rechecking
those actual trigger boundaries. No new technical branch protection is claimed;
repo writers could circumvent the procedure under a shared account. This is a
small atomic coordination mechanism for cooperating approved sessions. Local
bare-Git concurrency tests verify compare-and-swap semantics, not an actual live
GitHub activation or throughput; the first real approved claim needs readback.
