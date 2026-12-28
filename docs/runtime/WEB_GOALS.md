# Shared Web KPI planning

All employee processes of a **single Web host** must use one server-owned
ACL_SHARED_ENV directory. The kpi-planning.sqlite journal beside that file is
the one shared planning authority for this host. Keep that directory private
and persistent. Do not start independent hosts with separate copies, place it
on a network share or synchronize live database files. Multiple hosts require a
coordinated storage migration first. Back up with the SQLite backup API.

The Hub user email key identifies each manager. Current Hub membership determines
who may access that manager on every read and write. A display name, dashboard filter
or Desktop team lead flag cannot grant access. Web KPI goals are fetched by the
home panel independently of stored reports. A seven-second active tab poll uses
conditional snapshots. Reconnection requests a full snapshot. Saves carry a
per-manager revision and an operation ID. After a conflict reopen the current
goal before applying edits. Planning values cannot launch campaigns or change spend.

## Controlled import

Use the existing administrator Web process in an isolated environment first.
No browser endpoint accepts legacy files or mappings. The administrator must
review the proposed mapping from legacy manager labels to lists of Hub email
keys. Multiple candidates, absent users and multiple labels for one account
remain unresolved. Keep the original Desktop file unchanged.

Pass the decoded legacy goals.json object and the reviewed mapping to
`src.web.shared_goals.import_legacy(document, mapping)`. Inspect the returned
dry run, then supply `apply=True` only after authorization and backup. The
import skips managers with existing history and records an exact digest for
reruns. Invalid rows abort the entire transaction. No automatic migration runs
during application startup.

## Isolated pilot

Run tests/test_acl3385_shared_goals.py with tests/test_goals.py and
tests/test_targeting_integration.py. The pilot uses temporary storage, a
synthetic Hub scope, two guarded browser sessions and an in-memory team
library. Verify current goals, revoked membership and the team scope of preset
add, edit, delete and restore operations. Live adoption is a separate step.
