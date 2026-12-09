# ACL-3132: closing delivered Merged Issues (2026-12-09)

[Task #2132](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2132).
This is a one-time operations record. It changes no source code.

## Why

The Tracker never closes a task Issue. `release close` only removes release labels,
and closing keywords are forbidden. So delivered Merged Issues stayed open
indefinitely. The engine guidance
([PROCESS_SUPPORT.md](PROCESS_SUPPORT.md), "ordinary Issue-close convention")
says to close them by the ordinary GitHub convention once native completion is verified.
The owner approved closing finished tasks on 2026-12-09.

## Selection

The selection came from a fresh read-only `python scripts/acl_task_tracker.py list`
plus `gh issue list --state all`. A task was selected only if all of these held:
phase `merged`, not archived, `complete: true`, delivery state `verified` or
`not-required`, and the Issue OPEN. ACL-2506 is never selected (verified but not complete).

An independent check built the same selection with its own code before anything
was applied.

## Method

- `gh issue close N --reason completed` only. No comment, and no label, body or
  checkbox change. `not_planned` was never used.
- Each Issue was re-read before closing it. It was skipped if it was already closed,
  if its status labels were not exactly `status:merged`, or if it had
  `flag:archived` / `flag:blocked`.
- The run was paced with 1 s between Issues and 60 s between chunks of 50. The GraphQL
  and core rate limits were checked before every chunk. The run stopped on the
  first unexpected error, logged one line per Issue and could resume from its log.
- It started with a pilot of 3 Issues and its readback, then ran 13 chunks.

## Result

| Group | Closed |
|---|---|
| Delivery `verified` | 584 |
| Delivery `not-required` | 19 |
| `historical` (pilot only: #12 ACL-102, #14 ACL-105) | 2 |
| **Total** | **605** |

The run had 0 errors and 0 skips.

**Readback** (fresh `list` and `gh issue list` after the run):
- All 605 Issues are `CLOSED` with reason `COMPLETED`.
- 603 of them read exactly as before in the Tracker: phase, `complete` and delivery state are unchanged.
- ACL-2506 is still open.

**Left open:**
- 39 `historical` tasks: out of scope, see below.
- ACL-2506.
- 6 archived Merged tasks.
- Tasks merged but with delivery still `pending`: ACL-3111, 3112, 3121 and 3124 at the time of the run.

## Historical tasks: closing changes their completion

The historical allowlist (`historical_completion` in `tracker/config.json`, see
[HISTORICAL_COMPLETION.md](HISTORICAL_COMPLETION.md)) binds each task to an
accepted-scope digest. That digest includes the Issue's `state`, `state_reason` and
`closed_at`. Closing a historical task therefore breaks the digest match, and the
task drops to `complete: false`, delivery `pending`. Reopening does not restore it,
because `state_reason` becomes `reopened`.

Verified and not-required tasks use a scope digest without the Issue state, so
closing them is safe. The 33 historical Issues that were closed before the audit
already carried the closed state in their digest.

The pilot showed this on #12 (ACL-102) and #14 (ACL-105). They are left as they are:
not reopened, and the config is not edited. The remaining 39 historical tasks are
**out of scope for ACL-3132** and stay open. Both wait for ACL-3143 (#2143), an engine change
that makes the digest ignore `state`, `state_reason` and `closed_at`. After that pin update,
ACL-102 and ACL-105 read complete again without a manual edit, and the 39 can be closed.

## Going forward

Delivered tasks are closed by the same convention right after their delivery is
recorded and verified: re-read in `list`, `gh issue close N --reason completed`,
and read back. Do not close historical tasks until ACL-3143 is in the pinned engine.
