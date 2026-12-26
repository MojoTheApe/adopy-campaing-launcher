# Windows installation, stable releases and recovery

Profile: package. Target identities are the isolated Windows stage installation and
the stable ACL installer/update channel. Neither Git storage nor a source merge
changes employee installations. See the [current ACL workflow](../repository/WORKFLOW.md#current-workflow)
for the active integration route.

Moving the source and release repositories to the company GitHub account follows
the [repository-move runbook](REPO_MOVE.md): move-day checklist, rollback, per-PC
checks, update-token ownership and CI-minutes decision.

## Existing maintained mechanism

Use the [Windows packaging guide](../../packaging/windows/README.md) and the
[installation instructions](../SETUP-NEW-PC.md). The
[stable release channel](https://github.com/MojoTheApe/acl-releases/releases/latest)
is the current distribution record.
Packaged ACL.exe uses src/web/release_updates.py and packaging/windows/updater.py:
validate manifest/version/size/hash, serialize an update, avoid active campaign
jobs, run the installer, verify the new process/version, and recover the previous
version/shortcuts when the known failure permits it. Keep machine data/configuration.
The updater installs into, looks in and starts the current user's own
`%LOCALAPPDATA%\Programs\ACL` (the installer's folder), never the folder of the
running ACL.exe, which may belong to another Windows profile through an old taskbar
pin (ACL-3145). The Update dialog warns when the running copy is outside that folder.
After every successful update the desktop, Start Menu and pinned taskbar shortcuts
are pointed at the new own copy; only taskbar pins whose target is some
`…\AppData\Local\Programs\ACL\versions\<v>\ACL.exe` are rewritten. A failure there
is recorded as `"shortcuts": "not_repointed"` and is not a rollback. Explorer may
keep showing the old pin target until it restarts or the user signs in again. A
rollback points the shortcuts at the user's own previous copy when it exists, and at
the running copy only as a last resort. The other profile's copy is never changed;
`last_update.json` names it without the profile name.
Source checkouts retain their own gated update path; do not replace it with packaged
logic. The adoption changes their stable branch reference to main, with the old-master
bridge described in the cutover runbook.

## Stable release

After the admitted configured route (temporary direct main; Stage when re-enabled),
obtain successful full CI on the exact main
release commit. Record scope and limitations in the release notes. Create the
existing annotated acl-release-* tag with its genuine SHA/success/run URL under the
project's release authorization. scripts/acl_publish_release.py verifies tag, HEAD,
current main and the successful exact-main CI through GitHub. If that main run reused
earlier results, their successful jobs and any successful jobs in the main run must
together prove the full matrix of the exact release tree. A push or workflow_dispatch
run requires a matching Git tree; a pull_request run additionally requires its own
tested-tree annotation and a verified binding to a PR merged into that tree.
The main scope job records reused run IDs in an annotation; older successful scope
jobs retain them in their classifier JSON log. The gate fetches those runs directly
and validates every source. Complete ID proof needs no run-list lookup; missing
coverage retains bounded discovery retries, and unresolved PR-binding API errors
stop publication. The full
matrix is the ACL-1582 layout: every `linux tests (py, shard)` job, `windows tests (3.13)` and
`ACL verification`; runs of the older all-Windows layout are refused. Never repoint tags,
replace releases, accept stale evidence or treat a merge waiver as release authority.
The release workflow builds/tests the package, stages its assets as a draft and
publishes only verified complete artifacts. Preserve the existing checks.

The verified release repository is `MojoTheApe/acl-releases`; the source Actions
variable `ACL_RELEASES_REPO` selects it. On 2026-10-15, read-only setup inspection
confirmed the names `ACL_RELEASES_TOKEN`, `ACL_RELEASE_SIGNING_KEY` and
`ACL_UPDATE_TOKEN` exist; no secret values were read. Existing stable publications
include signed `acl-release-2026-10-08b`. Keep the read-only updater token scoped to
that release channel; source/library access remains separate. Actual permission,
trust and download success are proven by a real run, not a secret-name inventory.

Standing owner approval of ACL integration/main merge includes package delivery
unless explicitly source-only/skip-release. The agent records `batch begin --deliver` with
`.github/workflows/complete-delivery.yml` and job `Verify published Windows package`.
After actual main admission and successful exact-main CI, this durable workflow
uses the existing reusable publisher and then downloads previous/current published
installers through the configured updater trust path. It verifies actual isolated
Windows update/restart/recovery and preserved data before a native-log-validated
Tracker receipt records the frozen tasks’ delivery. Use [the repository runbook](../repository/POST_MAIN_DELIVERY.md)
for exact scope, pending/failure recovery and the separately recorded source/live
activation boundary. `workflow_dispatch` with the same successful CI run resumes
an existing authorized request; it grants no new scope. Missing/failed checks never
produce Delivered. Preserve immutable tags/releases and inspect incomplete drafts.

Complete the agreed Windows installation/update/restart/recovery check before recording
verified package delivery. Keep a real report for the exact release. `record-delivery`
records evidence; it does not install, publish or infer success. Employees can update
later; completion does not assert every workstation is current. Required unfinished
business acceptance (including company sign-in) stays unfinished.

## Data and staging

Use STAGING.md. Preserve %LOCALAPPDATA%/ACL, local workbooks, creatives and machine
credentials. A code rollback must not overwrite newer business data. Keep recovery
material and the prior usable installation until verified replacement. Unknown
partial actions need inspection before retry. Do not use production accounts or
shared browser sessions for a test. The standing manual-pilot deferral is a recorded
limitation, never a claim that installation passed or a release approval.

### Protected tokens and going back to an older version (ACL-1358)

Since ACL-1358 the Multilogin automation tokens (`MULTILOGIN_AUTOMATION_TOKEN_*` in
`%LOCALAPPDATA%\ACL\.env`, stored as `dpapi:v1:...`) and the Google token files
(`token_accounts.json`, `token_telemetry.json`, header `ACLDPAPI1`) are encrypted with
Windows DPAPI for the current user. An encrypted copy of each plain file is kept in
`%LOCALAPPDATA%\ACL\protected-backup\` first.

When the tokens are protected:
- `serve.py` (the installed `ACL.exe` and the source launcher) does **not** protect them at
  start. It protects them about 15 seconds after the dashboard's own `/health` first
  answers as the updater accepts it (app ACL, ok, this version), The updater starts a new version, waits for `/health` and otherwise starts the
  previous version again; so a first update that fails before it is healthy never touches
  the tokens, and the old version keeps reading plain files.
- `ensure_machine_config`, `scripts/acl_migrate_config.py` and scripts that call
  `load_env()` outside the dashboard protect immediately.

Going back to a version older than ACL-1358 after a *healthy* update (manual reinstall or
downgrade), as the same Windows user:

1. Stop the dashboard: `ACL.exe --stop-server`. A running dashboard would protect the
   tokens again.
2. Installed app: `ACL.exe --unprotect-tokens`. Source checkout:
   `python scripts/acl_migrate_config.py --unprotect`. The tokens are plain text again.
3. Install or start the older version. A current version protects them again on its next
   start.

If a file cannot be opened, the newest readable encrypted backup is used. `--from-backup`
forces the backup for every file; for `.env` only the token lines are put back (other
settings stay as they are now), but a token connected after the backup was taken is
replaced by the older one. Last resort when nothing can be restored (another Windows user,
no backup): reconnect Multilogin in the app and sign in to Google again.

The default machine folder `%LOCALAPPDATA%\ACL` is shared by every instance on the
machine. Once a current version has protected the tokens, an older instance using the same
folder (for example 9090/main) reads ciphertext until `--unprotect-tokens` is run or
Multilogin and Google are connected again. Give a test instance its own `ACL_CONFIG_DIR`.

### BI manager map (ACL-3162)

The BI manager map (`CM_ID` -> campaign manager name) holds employee names, so it is
not in the repository or the installer any more. It lives only in the machine folder:
`%LOCALAPPDATA%\ACL\bi_cm_map.json` (or `<ACL_CONFIG_DIR>\bi_cm_map.json`). The repo
keeps `config/bi_cm_map.example.json` with example names; it is never read as data.

- **Existing installs** copy the map once at start (`config_unify.prepare_config_dir`):
  a packaged build from the newest older `Programs\ACL\versions\<v>\_internal\config`
  folder that still has a real map; a source install from the old checkout file or, after
  the update deleted it, from git history. The copy never overwrites or merges an existing
  machine file and never blocks start-up.
- **New computers** get it from the team connection file: rows `BI_CM_<code> | <name>`
  in its `connection` tab are written to the machine map at sign-in and at every
  dashboard start. A file without such rows leaves the machine map as it is. The lead's
  Publish writes the rows from the lead's own map, and keeps the file's rows when that
  map is empty. Older builds ignore the rows. The file's list replaces the machine map,
  so add or rename managers in the team connection file, not in the local file.
- Without a map, BI rows without a manager are left out (as before with an unknown code),
  the saved archive keeps them by code, and Connections shows
  "Manager map: missing — sign in to the team connection file".

### Statistics history on a new computer (ACL-3094)

ACL has no Stats workbook any more: statistics come only from BI and the local stats
archive `%LOCALAPPDATA%\ACL\bi_stats_archive.sqlite3` (or `BI_ARCHIVE_PATH`). BI returns
only about the last 8 days; every read is saved into the archive, so history exists only
on machines that have been reading BI. A new computer or the VPS starts with about 8 days.

To give it the history once: close ACL on both computers, copy `bi_stats_archive.sqlite3`
from the computer with the longest history (its archive holds every manager's rows) into
the new computer's ACL folder, then start ACL there. Do not copy the file while either ACL
is running. Rows an older ACL imported from the workbook stay in the archive and are shown
as "Saved history".

A computer without a BI connection shows its saved days with the note "BI is not
connected on this computer — showing saved days." If its archive is empty (for example a
machine that used `FB_STATS_SOURCE=excel` and never collected BI days), it shows the
"Connect statistics" Google sign-in screen, like a new installation. `FB_STATS_EXCEL` and
`FB_STATS_SOURCE` in an existing `.env` are ignored and left as they are.
