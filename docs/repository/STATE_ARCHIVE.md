# Optional lossless state archive

This is an operator tool for a project's large private Tracker state. New projects
keep their existing state format and need no archive configuration. Archiving
changes storage only: it does not finish tasks, free occupied places, release
owners, clear blockers or supply review, acceptance or product delivery.

## Compatibility and activation

Publish and install a compatible central reader first. Upgrade every actual
project writer, including the author client and CI receipt helpers, before live
activation. The exported contract advertises `state_archive:[1]`; outer format9
preserves the incumbent state format and its existing guards. Old writers reject
format9. Publishing helpers alone does not activate an archive.

Use the existing Maintainer-owned idle maintenance window. With the same actual
owner, session and claim, preview `maintenance archive` and inspect its byte counts
and exact logical-state preservation. Apply with `--expected-archive` set to that
preview's binding and `--apply`. A changed state or main requires a fresh preview.
Resume maintenance with the same owner even if activation fails. Never clear
another owner's operation to obtain an idle window. The command's existing CLI
help supplies the selected repository and maintenance identity arguments.

## Explicit conservative repack

An already activated archive can be compacted without waiting for the hard
live-state bound. In an owned, idle maintenance window with no pending delivery,
preview `maintenance archive --recompact` using the actual owner/session/claim
and report. This command alone may run with retained, explicitly stopped Worker
implementation checkpoints (`kind: implementing`, resource `work`), without
reviving them; all other busy blockers (including review/integration pauses)
and pending delivery still refuse. The held gate prevents a paused task from
resuming during compaction. The repack preview reports `recompact_idle` and
`retained_worker_pauses`; general `maintenance show` and reservation `idle`
remain false with any retained checkpoint. Ordinary
activation and all policy/migration gates continue to reject pauses. This does not activate a new wire version and does not change task,
review, delivery or acceptance semantics. All non-verified delivery task rows
remain physically live, even if an earlier rotation archived them. Verified and
terminal historical records and history prefixes can move into storage only.
Inspect `live_bytes`, `archive_bytes`, `preserved`, `target_met` (50% of the live
bound), and the exact `expected_archive` binding. The target is advisory: never
remove obligations or evidence to reach it. Apply only the inspected preview
with `--expected-archive` and `--apply`; any main or state SHA change requires a
new preview. Repack rejects any logical-state difference and uses the existing
atomic non-forced state/archive transaction; prior archive objects and activation
metadata remain unchanged. After verification, resume the same maintenance
claim and check the new active size. If insufficient headroom remains, stop and
investigate a separate storage-format improvement instead of rewriting history.

## Repository rename or transfer — TT-282

Readers given the project's declared previous names accept an envelope or archive
written under one of them. Archive blobs are immutable and keep their original
name. The first write after a configuration flip re-stamps the envelope, task pause
and section anchors and appends one `repository-renamed` row per previous name; see
the engine guide `docs/REPOSITORY_RENAME.md` (moving a repository).

## What remains available

Closed records and old history prefixes move to an immutable
`.tracker-archive/<sha256>.json` blob on `tracker-state`. The live state retains
current work, ownership and guards, a verified archive pointer and recent events.
Every semantic reader restores the complete original logical state before making
decisions. Closed and archived tasks retain their actual status; neither becomes
Done through physical archiving. Original history and previous state blobs remain
reachable through Git history.

Native commands, exported PR/receipt readers, CI gates and central projection use
the same decoder. CI reads the archive selected by its immutable state commit,
even after later archive rotation. Modified historical records have explicit
whole-record overrides; deletions have explicit tombstones. Retained history is
append-only. Conflicting overlays, history rewrites, missing or corrupt archives
fail rather than returning partial or empty state.

## Size, cache and writes

Hydration and write planning report compact active JSON bytes on stderr from
80% of 1 MiB. The warning leaves stdout and the rotation threshold unchanged.

A cancelled or cancelled-before-merge batch can move to history despite shared
Issue numbers when all members are merged or archived and none holds a claim.
Approved members, pending work, merged or partial recovery records and live PR
or capture references keep the batch live. The outstanding delivery stays live
and hydration restores the cancelled batch in full.

A merged batch's delivery is pending until each member has a verified receipt
for the batch's main PRs. For a member carried by the batch's signed partial
recovery, the verified batch-part receipt in `member_receipts` also counts; a
part receipt of any other member does not.

The encoder reuses the immutable archive while the live representation fits
within1MiB. Rotation targets750KiB; active records may legitimately keep the result
above that target, so it is not the next rotation trigger. Ordinary writes upload
only the live envelope, retaining the same archive pointer. Active data that cannot
fit causes a measured refusal without discarding
records. Each immutable archive is bounded at48MiB. A verified private cache at
`$XDG_CACHE_HOME/task-tracker/state-archive` (or the user's `.cache` directory)
avoids repeated archive downloads. Cache absence or corruption cannot establish
authority; cold reads still fetch and restore the full history.

Ordinary writes retain the existing file-SHA compare-and-swap check. Rotation
checks the expected state SHA before uploading either blob, commits archive and
live state together against a fresh branch tree, then advances
the branch without force. A neighboring activity-file update is preserved. A real
state change aborts; a lost write response is reconciled by supported readback,
never a blind replay. Each native store retains codec context for the actual
repository and state blob rather than a shared mutable latest-snapshot pointer.

No application package release or repeated package acceptance is inherent in
archive activation. Existing product publication obligations remain unchanged.
