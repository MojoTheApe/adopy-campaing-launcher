# ACL-3132: closing delivered Merged Issues (2026-12-09, 2026-12-17)

[Task #2132](https://github.com/MojoTheApe/adopy-campaing-launcher/issues/2132).
This is an operations record plus the standing closing step. It changes no source code.

## Why

The Tracker never closes a task Issue. `release close` only removes release labels
(see below), and closing keywords are forbidden. So delivered Merged Issues stayed open
indefinitely. The engine guidance
([PROCESS_SUPPORT.md](PROCESS_SUPPORT.md), "ordinary Issue-close convention")
says to close them by the ordinary GitHub convention once native completion is verified.
The owner approved closing finished tasks on 2026-12-09.

## `release close` readiness rules (pinned engine)

Engine: `MojoTheApe/task-tracker` at `0f38be0711f3c614d356b006f5e61790fb26ae66`
(`tracker/engine.json`).

- `tracker/releases.py:19-20`: `release close` refuses with "Release needs a nonempty,
  completed scope with resolved dependencies and metadata" unless
  `release_summary(tasks)['ready']` is true.
- `tracker/model.py:184-198` (`release_summary`): the scope is every task with
  `required` true and not `kind:initiative`. In this repository `required` equals
  `release:included` membership (`tracker/model.py:134` and `:148`). `ready` needs a
  nonempty scope, every member complete (`is_complete`, `tracker/model.py:180-181`:
  complete and not archived), no member blocked, every dependency complete, and
  **no member with any warning**.
- `tracker/model.py:137-138`: a merged task with any unticked checkbox gets the warning
  "Completed task has unfinished checklist items". That is why the 13-member release
  stayed `ready: false`: a single frozen, unticked box blocks the whole release.
- `tracker/releases.py:31-36`: even a ready close only removes `release:included` and
  `release:required` and appends release history. It never closes an Issue.

So `release close` is not a closing route. Ticking frozen boxes to make it ready is
forbidden. The supported route is the engine's own guidance: after verified native
completion, follow the ordinary Issue-close convention
([PROCESS_SUPPORT.md](PROCESS_SUPPORT.md), "ordinary Issue-close convention").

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

### First pass, 2026-12-09

| Group | Closed |
|---|---|
| Delivery `verified` | 584 |
| Delivery `not-required` | 19 |
| `historical` (pilot only: #12 ACL-102, #14 ACL-105) | 2 |
| **Total** | **605** |

The run had 0 errors and 0 skips. Readback from a fresh `list` and `gh issue list`:
all 605 Issues are `CLOSED` with reason `COMPLETED`, and 603 of them read exactly as
before in the Tracker (phase, `complete` and delivery state).

### Second pass, 2026-12-17

Tasks delivered after the first pass had stayed open, because the step below was not
yet in the delivery contract. The selection was recomputed from a fresh `list` and
built again by the independent Reviewer with its own code. Both gave the same 17
tasks, all delivery `verified`. None of them is open work: no task in progress, in
review or awaiting delivery or acceptance.

ACL-3173 #2173, ACL-3183 #2183, ACL-3199 #2199, ACL-3217 #2217, ACL-3252 #2252,
ACL-3264 #2264, ACL-3266 #2266, ACL-3270 #2270, ACL-3280 #2280, ACL-3314 #2314,
ACL-3324 #2324, ACL-3327 #2327, ACL-3334 #2334, ACL-3336 #2336, ACL-3339 #2339,
ACL-3340 #2340, ACL-3352 #2352.

The method was the same, with 1 s between Issues. Two `gh` calls failed with a network
error. They were retried after a fresh re-read. Readback: all 17 are
`CLOSED`/`COMPLETED`, and a fresh `list` shows phase, `complete` and delivery state
unchanged for all 17.

### Left open on 2026-12-17

Every open Merged Issue is in one of these groups:

- 39 `historical` tasks, live and complete: out of scope, see below.
- ACL-2506 #1506: delivery `verified`, but not complete.
- 6 archived tasks: ACL-1250 and ACL-1613 (delivery `pending`), and ACL-1778,
  ACL-1781, ACL-1783 and ACL-1786 (`requirements-changed`).

**Known regression:** ACL-102 #12 and ACL-105 #14 are closed but read `complete: false`,
delivery `pending` (see below). They are the only closed, non-archived Merged tasks
with that state, and they wait for ACL-3143.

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

## Release Lead step after every delivery

The Release Lead runs this in the same pass as recording a batch's delivery, after
`merged ... --reviewed-complete --apply` and the delivery readback. Run it from the
pinned tracker client (`python scripts/acl_task_tracker.py`, shortened to `T` here).

1. Fresh state: `T list > list.json` and
   `gh issue list --state open --limit 2000 --json number,labels > open.json`.
2. Select only Issues that are OPEN, phase `merged`, not archived, `complete: true` and
   delivery `verified` or `not-required`:

   ```sh
   python -c "import json;o={i['number'] for i in json.load(open('open.json'))};print(' '.join(str(t['number']) for t in json.load(open('list.json',encoding='utf-8'))['tasks'] if t['number'] in o and t['phase']=='merged' and not t['archive'] and t['complete'] and t['delivery_state'] in ('verified','not-required')))"
   ```

   Never select `historical` (until ACL-3143 is in the pinned engine), `pending`,
   `failed`, `requirements-changed` or incomplete tasks. Those stay open and are named
   in the delivery report.
3. For each selected Issue: re-read it with `gh issue view N --json state,labels`. Skip it
   unless it is OPEN with exactly `status:merged` and no `flag:archived` / `flag:blocked`.
   Then `gh issue close N --reason completed`. No comment, label, body or checkbox edit.
4. Read back: a fresh `T list` shows the same phase, `complete` and delivery state for
   every closed task, and `gh issue view N` shows CLOSED/COMPLETED.

The step is also in the delivery contract ([DELIVERY.md](DELIVERY.md)).

### First run after a real delivery, 2026-12-17

Batch f58ab1d0 delivered ACL-3049 and ACL-3221. The batch was PR #2362, merged into main
as `b197648a2`. Run 50082173864 ("Complete authorized delivery") succeeded, and release
`acl-release-2026-12-17.2362` was published at 15:15 UTC. Right after that delivery,
Coordinator-C1217R ran steps 1-4 above:

- **Step 2:** the fresh selection was exactly #2049 (ACL-3049) and #2221 (ACL-3221).
- **Step 3:** both were re-read as OPEN `status:merged` and closed with `--reason completed`.
- **Step 4:** both read CLOSED/COMPLETED. Fresh `list` snapshots before and after are
  unchanged: both tasks are `merged`, `complete: true` and delivery `verified`.

This is the per-delivery proof for acceptance item 3.
