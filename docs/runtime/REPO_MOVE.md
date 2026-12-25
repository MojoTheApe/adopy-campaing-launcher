# Moving the source repository to the company organization

ACL-3138 / ACL-3176. This runbook moves the ACL **source** repository from the
current personal owner account to the company organization, and then makes it
private. In this document **OLD** is the current owner account and **ORG** is the
company organization. Accounts are named only by these roles.

Agents prepare code and documents only. Every GitHub account, billing, secret,
collaborator, transfer and visibility step is done by the owner or by the OLD
repository holder. The code acceptance of ACL tasks never includes these steps.

What moves now: only `adopy-campaing-launcher`. `acl-releases`, the shared tracker
engine, the master repository and the team library stay with OLD in this step
(phase 2 is a separate task, together with replacing the update token).

## Why the order matters

- **Tracker.** The pinned tracker engine compares the repository name exactly, in
  its state envelope, batch routing and CI evidence. From the moment of the transfer
  the tracker stops until the engine supports a renamed repository *and* ACL has
  flipped its configuration. The engine change is a separate task in the tracker
  engine repository; ACL pins its release before the transfer.
- **Source installs.** A clone (or a desktop copy of `Install ACL.bat`) accepts a
  release only when the release's CI run belongs to the ACL source repository.
  After a transfer GitHub reports every run, old ones included, under the ORG name.
  ACL-3191 makes the check use the repository id, which a transfer does not change.
  It must be released and installed on every source PC **before** the transfer:
  a clone without it can never reach the release that contains it.
- **Open recovery.** The pending recovery of batch #2171 must be signed by an admin
  of the repository and routed under the name the tracker knows. Before the
  transfer that is OLD. After it the recovery deadlocks (see the ACL-3176 plan, §4).

## Move checklist

Do the steps in this order. Steps 6 to 8 run back to back in one sitting.

1. **#2171 recovery.** The OLD repository holder signs and applies the #2171
   partial-batch recovery as already instructed, and its delivery completes.
2. **Copies of the Actions settings.** The owner stores the values of the five
   Actions secrets (`ACL_RELEASE_SIGNING_KEY`, `ACL_OAUTH_CLIENT_JSON`,
   `ACL_RELEASES_TOKEN`, `ACL_UPDATE_TOKEN`, `TRACKER_PROVIDER_READ_KEY`) and the
   `ACL_RELEASES_REPO` variable in a password manager. GitHub's documentation does
   not confirm that they move with the repository.
3. **Gate: code ready.** ACL-3176 and ACL-3191 (transfer-safe release verification)
   are released, and every source-install PC shows that release in its badge. The
   tracker engine release with rename support is pinned in ACL (`tracker/engine.json`).
4. **Quiet window.** No batch in integration, no pending delivery or promotion, no
   paused task. The tracker board shows nothing in Integrating.
5. **Organization setup.** In ORG: Actions enabled; a spending budget for Actions
   with an alert at 75%; repository role Admin for the release operator account.
6. **Transfer.** The OLD holder transfers the repository OLD → ORG. It **stays
   public**. The update token issued by OLD is **not** revoked and the OLD account is
   **not** deleted. Never create a new repository with the old name under OLD: that
   breaks GitHub's redirects.
7. **Check secrets.** In ORG: Settings → Secrets and variables → Actions. The five
   secrets and `ACL_RELEASES_REPO` are present; re-enter any missing value from
   step 2. Re-check collaborators and their roles.
8. **Agent flip.** The flip PR (the ORG name as the source, OLD as a previous name)
   is merged through the normal batch route. Hosted CI in ORG is green, including
   `tracker-link` and `descriptor`.
9. **Developer remotes.** On each developer PC, after the flip is in its clone:
   `git remote set-url origin https://github.com/ORG/adopy-campaing-launcher.git`.
   Until then the old URL keeps working through the redirect.
10. **Private.** The owner sets the repository to Private (Settings → Danger Zone →
    Change visibility). `acl-releases` stays public.

## Rollback

| What went wrong | What to do |
|---|---|
| Anything breaks after step 10 (private) | Make the repository public again. It is immediate and changes nothing else. |
| The tracker or CI fails after step 6, before the flip | Finish step 8 (the flip). If that is blocked, transfer the repository back ORG → OLD; the old name is still free because OLD never reused it. |
| A secret or the variable is missing after step 6 | Re-enter it from the copies of step 2. Until then a release run fails before publishing; nothing reaches the managers. |
| The Actions budget is used up | Raise the budget in ORG billing. While CI cannot run, delivery is blocked, installed apps are not affected. |
| A source PC refuses every release after step 6 | It missed ACL-3191. Run the packaged installer on it, or update the clone by hand from a PC that has the release. |
| A packaged app reports "token missing or expired" | The OLD-issued update token was revoked or the OLD account removed. Issue a new token with the same read access, publish a release with it, and reinstall on each PC. |

## Per-PC checks

Run after step 8 and again after step 10.

### Packaged install
- In ACL, "Check for updates" answers without "token missing or expired".
- The next release installs by itself. Packaged apps read `acl-releases`, which does
  not move, so nothing changes for them.

### Source install
- The badge in the header names the current release, not "release unknown".
- After step 10 a source clone needs a GitHub credential to fetch. Either sign in to
  GitHub on that PC (Git Credential Manager) or switch it to the packaged installer
  before step 10. Delete old copies of `Install ACL.bat` kept on desktops.

### Developer PC
- `git fetch` works; after step 9 `git remote -v` names ORG.
- The release badge still names the current release.

### GitHub
- The last CI run in ORG is green; Complete authorized delivery and Tracker linkage
  passed.

## Update-token ownership

`ACL_UPDATE_TOKEN` is the read token embedded in every packaged installer
(`packaging/windows/build_manifest.py`). Packaged apps use it to read the releases
of `acl-releases`. It is shipped to every PC, so treat it as public.

| Fact | Value | Status |
|---|---|---|
| Kind | Fine-grained personal access token | checked (ACL-3138) |
| Issued by | The OLD account | to confirm by the owner |
| Expiry | None | to confirm by the owner |
| Access | Read of `acl-releases` releases | to confirm by the owner |
| Who reads it | The release operator stores it as an Actions secret; release builds embed it | checked (ACL-3138) |

What breaks if it is revoked, expires or OLD is deleted: every installed packaged
app answers "token missing or expired" and stops updating. There is no anonymous
fallback. Moving the source repository does not touch this token, because
`acl-releases` stays with OLD. Therefore: never revoke it during the move, never
delete the OLD account, and copy the secret before the transfer (step 2).
Replacing it with an ORG-issued token that has an expiry and a rotation date is
part of phase 2 (see [release trust](../RELEASE_TRUST.md)).

## CI-minutes decision

Pricing as of 2026-12-09 (GitHub-hosted runners, private repositories):
Linux $0.006 per minute, Windows $0.010 per minute. Included per month: about
2,000 minutes on the Free plan, about 3,000 on Team. Public repositories are free,
so the cost starts at step 10.

Measured use (last 10 days before 2026-12-09, `scripts/acl_ci_minutes.py`): about
16,000 Linux and 3,200 Windows minutes, which is about 48,000 Linux and 9,500 Windows
minutes a month, roughly **$370 a month**.

| Option | What it means |
|---|---|
| **Option A: pay** | Keep CI as it is. Set an Actions budget with an alert at 75% (step 5). |
| Option B: self-hosted runner on an office PC | Not recommended: code from any branch runs next to ACL working data, and CI stops when the PC sleeps. |
| Option C: a dedicated CI machine | Cheaper, but needs upkeep. Revisit if the bill is high. |
| Option D: trim CI | A separate task can cut roughly half without weakening the required checks. |

Decision: **Option A** — pay, with a budget and an alert at 75%. Status: default,
to confirm by the owner. The plan stays Free: Team adds little for CI and branch
protection is not used today.

## What the code already handles

- `src/github_repos.py` holds the source name and its previous names; every Python
  caller reads them from there and the installers keep one bound literal each.
- A clone whose origin names the project under a previous name, in any letter
  case, is still recognised: the release badge, `Install ACL.bat`,
  `Install ACL.command` and the batch Coordinator's origin check
  (`scripts/acl_batch.py`).
- The stored Git credential is looked up for each accepted name, current first,
  in the update gate and in `Install ACL.bat`.
- `Install ACL.command` escapes dots in names with `sed`, which behaves the same
  under macOS bash 3.2 and bash 5.
