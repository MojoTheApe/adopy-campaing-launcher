# Moving ACL to the company account: move-day checklist

ACL-3138 / ACL-3176. This is the checklist for moving the ACL source repository
and the release repository to the company GitHub account.

## Words used here

| Word | Meaning |
|---|---|
| **OLD** | The GitHub account that owns the repositories today. |
| **NEW** | The **personal** GitHub account of the company. It is not an organization. |
| **Owner** | The person who decides and who controls NEW. |
| **OLD holder** | The person who controls OLD. |
| **Agent** | A coding agent. It prepares code and checks results. It does not change accounts. |
| **Source** | The repository `adopy-campaing-launcher`. |
| **Releases** | The repository `acl-releases`. |
| **Company copies** | The `migration-staging-*` repositories in NEW. |

Only the Owner and the OLD holder do account steps: transfers, secrets, tokens,
collaborators, Apps and settings. Accepting an ACL task never includes them.

Accounts are named only by the roles OLD and NEW.

## The decisions

- **Target.** NEW, a personal account. Only NEW itself is an administrator there.
  Everybody else is a collaborator with write access.
- **Later organization.** A move to an organization may come later. It needs a
  second change of addresses and new tokens.
- **Method.** GitHub **Transfer** of the original repositories. The company copies
  hold code only: no Issues, no pull requests, no releases. They are a backup. Do
  not rename them. Do not use them as the source.
- **Visibility.** Source and Releases stay **public** during and after this move.
  Making Source private is a separate later decision.
- **Releases must stay public.** An installed app follows the redirect from the
  old address without its token. A private repository would refuse it.
- **Update checks may fail now and then until the bridge release.** Without the
  token GitHub allows 60 requests per hour for one internet address, and an open
  app may check once a minute. Several PCs in one office share that limit. The
  app shows an error and tries again later. Installing the bridge release ends it.

| Wave | Repositories | When |
|---|---|---|
| 1 | Source first. Then Releases, after Source passed its checks. | One sitting. |
| 2 | `acl-lib`, `task-tracker`, `master-repo`, `ai-skills` | Later, as a separate task. Other projects use some of them. |

This checklist covers wave 1.

## Known risk: the old Source name may be retired

GitHub may retire a public `owner/name` for good when it had 100 or more clones,
or 100 or more uses in GitHub Actions, in the week before a transfer. The Source meets this condition. Measured on
25 December 2026:

| Repository | Clones |
|---|---|
| Source | about 30,700 in the current week, 87,000 in 14 days (mostly CI and agents) |
| Releases | 12 |

So GitHub may retire `OLD/adopy-campaing-launcher`. A retired name cannot be used
to create a repository. The documentation does not say whether a transfer back to
it works. A small rehearsal repository cannot prove it.

The redirects from the old address are documented to work as long as nobody
creates a repository or a fork there.

What follows from this:

- The **go / no-go point is right before step 5**, the Source transfer.
- After step 5 the plan is to **go forward**: finish the switch and fix problems
  under NEW. A transfer back may not be possible.
- **No answer from GitHub Support is expected.** A request was closed on
  26 December 2026 without an answer, because support needs a paid plan. The
  Owner decided the same day to move without it. Plan as if there is no way back.

## Before the day

Do not start the move until every line is true.

- [x] The tracker engine with rename support (TT-282) is released. ACL-3202 has
  pinned it in `tracker/engine.json`. In `main` since 26 December 2026.
- [x] ACL-3203 (repository id in the tracker settings) is in `main` since
  26 December 2026.
- [ ] ACL-3191 (release check by repository id) is released. **Every
  source-install PC** shows that release or a newer one in its badge. A PC without
  it can never update after the move.
- [ ] The switch PR (ACL-3192) is prepared and checked, but not merged. It sets
  NEW as the current name and OLD as a previous name. Its `tracker-link` check
  stays red until the Source is transferred.
- [ ] The ACL row on the tracker board already names the repository id
  `1346243985` (TT-291), and the board service was redeployed after that change.
- [ ] A rehearsal with a throw-away repository passed. It moved from OLD to NEW
  **and back**. See "Check in the rehearsal" at the end. It does not prove a
  transfer back of the real Source.
- [ ] The rehearsal repository was connected to the tracker with the engine version
  that ACL pins, and the **whole route of step 11** passed on it after the
  transfer. The exact commands are written into step 11. Without this proof the
  answer at step 5 is "no go": a failure would show only after the transfer.
- [ ] Late evidence for tasks merged earlier (accepted source, isolated
  verification, artifact retention) is recorded. After the switch it can no longer
  be recorded under the OLD name.
- [ ] The OLD holder confirms that a copy of `ACL_RELEASE_SIGNING_KEY` exists
  outside GitHub. GitHub never shows a saved secret again. A new key would make
  installed apps refuse releases.
- [ ] The values of the other four secrets are in a password manager, or the
  person who can issue them again is named. See "Settings to compare".
- [ ] The account for the release request of step 14 is agreed and set up on the
  agent's PC. `batch request-delivery` needs a GitHub account with **maintain or
  admin** permission on the Source. Write permission is not enough: on 26 December
  2026 the tracker refused it. After the transfer that is NEW itself.
- [ ] NEW has no repository named `adopy-campaing-launcher` or `acl-releases`,
  and no fork of either one. NEW has two-factor sign-in on.
- [ ] The Owner can sign in to NEW and read its email. The acceptance expires
  after one day.
- [ ] The Owner read "Known risk" above and accepts it, including that nobody
  outside confirmed whether a transfer back would work.
- [ ] A time is agreed. Plan 1 to 2 hours (an estimate). The OLD holder, the Owner
  and an agent are all available.

## Move checklist

Do the steps in this order, in one sitting. If a step reaches its **Stop** line,
do not continue. Go to "Rollback". Up to step 4 stopping is safe. From step 5 the
way out is forward.

1. **Freeze.**
   - Who: Owner.
   - Do: ask everybody to push their work and stop. Pause the Codex release
     automation, the cloud Sentry task and other agents. Let running work finish.
   - Expected: no batch in integration, no release, no pending delivery, no
     running CI.
   - Stop: something is still running or cannot be paused.
2. **Reserve maintenance in the tracker.**
   - Who: Agent (the tracker coordinator).
   - Do: `maintenance reserve`. Save its identity, session and claim: only that
     owner can resume it, otherwise `maintenance transfer` is needed. It does not
     block a plain `git push`, so step 1 must hold.
   - Expected: the tracker shows maintenance. No new work is admitted.
   - Stop: the reservation is refused.
3. **Last backup and counts.**
   - Who: OLD holder runs the last mirror sync. Agent takes the backup.
   - Do: full mirror clone of both repositories. Export Issues and pull requests.
     Save the release files. Write down the numbers of branches, tags, Issues,
     pull requests, releases and release files. Write down the settings.
   - Expected: the company copies match the originals. The numbers are saved.
     The mirror clone and the exports open from disk.
   - Stop: a mismatch, or a backup that did not finish.
4. **Mirror off.**
   - Who: OLD holder.
   - Do: switch off the mirror on the OLD holder's computer for Source and
     Releases only. It runs every 30 minutes and only one way. It stops for a
     repository when branches diverge.
   - Expected: no new mirror run for these two repositories.
   - Stop: the mirror cannot be switched off.
5. **Transfer the Source.** This is the **go / no-go point**.
   - Who: OLD holder starts. Owner accepts from the email sent to NEW.
   - Do: first confirm that every line of "Before the day" is proved and that
     steps 1 to 4 passed. The Owner says "go". Then transfer
     `adopy-campaing-launcher` from OLD to NEW. Keep it public. Keep its name.
   - Expected: the repository opens under NEW. The old address redirects.
   - Stop: any line is not proved, no email, or GitHub refuses the transfer.
6. **Check the Source.**
   - Who: Agent.
   - Do: compare with step 3. Open some old Issues and pull requests. Check the
     `tracker-state` branch.
   - Expected: repository id `1346243985` is the same. All numbers match.
   - Stop: any number or the id differs.
7. **Check the Source settings.**
   - Who: Owner.
   - Do: compare with "Settings to compare". Re-enter what is missing. Check that
     Actions are on. Install the two GitHub Apps for NEW. Invite collaborators.
   - Expected: everything in the table is present. OLD is listed as a
     collaborator.
   - Stop: a secret is missing and nobody has its value.
8. **Transfer Releases.**
   - Who: OLD holder starts. Owner accepts from the email.
   - Do: transfer `acl-releases` from OLD to NEW. Keep it public. Keep its name.
   - Expected: the repository opens under NEW.
   - Stop: GitHub refuses, or step 6 or 7 is not finished.
9. **Check Releases.**
   - Who: Agent, then the Owner on one installed PC.
   - Do: count releases and files. There were 252 releases and 1000 files on
     25 December 2026; compare with the numbers of step 3. Download one file
     through the **OLD** address. On the installed PC press "Check for updates".
   - Expected: the numbers match, the file downloads, the app answers without an
     error.
   - Stop: a release or file is missing, or the old address does not work.
10. **New tokens.**
    - Who: Owner, signed in to NEW.
    - Do: issue two new fine-grained tokens in NEW, for `acl-releases` only: one
      with write access (`ACL_RELEASES_TOKEN`), one read-only
      (`ACL_UPDATE_TOKEN`). Save them in the password manager. Put them into the
      Source's Actions secrets. Set the variable `ACL_RELEASES_REPO` to
      `NEW/acl-releases`; no release may be in progress then, because its final
      check compares this name exactly. Do **not** change
      `ACL_RELEASE_SIGNING_KEY`. Do **not** revoke any OLD token.
    - Expected: the secrets and the variable show a new "updated" time.
    - Stop: a token cannot be issued for NEW's repository.
11. **Merge the switch PR.**
    - Who: Agent. The tracker server owner updates the board.
    - Do: in this order:
      1. `maintenance resume` by the owner of step 2. Maintenance refuses a new
         review, intake and batch, so ACL-3192 cannot pass while it is held. The
         freeze of step 1 still holds: ACL-3192 is the only work.
      2. Claim the task, mark the pull request ready and hand it off. On a ready
         pull request `tracker-link` waits for the Review status, so run the
         checks again only now. They must turn green. Then review and approve.
      3. Intake, batch, independent integration review, full CI and merge, by the
         commands that passed the rehearsal. The Owner asks for this batch to be
         **source-only**: `batch begin` **without** `--deliver`. With `--deliver`
         the bridge release would start at once, before steps 12 to 14, and the
         task of step 13 would be refused until that delivery is verified.
      4. Use the right checkout. Until the merge run every tracker command from a
         clean checkout of `main` with the OLD configuration: a write from the
         ACL-3192 checkout would put the NEW name into the state too early. Only
         the assembly tool `scripts/acl_batch.py` runs from a checkout of the
         ACL-3192 branch. The copy in `main` still knows only the OLD name; it
         refuses every pull request with "Source PR changed", although nothing
         changed. After the merge update that checkout to the new `main` and
         restart every tracker session. A reverse switch needs the same care.
      5. Update the ACL row and webhook on the tracker board. Then redeploy the
         board and event service: a running service keeps the old row.
    - Expected: CI under NEW is green, including `tracker-link` and `descriptor`.
      The tracker reads its state, and the board shows a new event. Approvals and
      previews prepared under the OLD name are refused; make them again later.
    - Stop: CI stays red, the tracker cannot read its state, or a command differs
      from the rehearsal. Keep the freeze and go forward from "Rollback".
12. **Change the addresses.**
    - Who: each developer. The Owner changes agent rules and automations.
    - Do: `git remote set-url origin https://github.com/NEW/adopy-campaing-launcher.git`.
      Also change extra push addresses, the Web host clone, Claude permission
      rules and the Codex automation. In the cloud Sentry task select the
      repository again and paste the prompt from
      `docs/system/ROUTINE_SENTRY_PROMPT.md`.
    - Expected: `git remote -v` shows no OLD address for the Source.
    - Stop: none. The old address redirects. Finish the list later.
13. **Test one task.**
    - Who: Agent.
    - Do: take one small task from Issue to merge. Make this batch source-only too:
      `batch begin` without `--deliver`. Nothing is published
      before step 14. Keep the freeze and the automations off: another merge, intake or batch
      would block the release of step 14.
    - Expected: Issue, branch, pull request, review, batch, CI and merge all work.
    - Stop: any part fails.
14. **Publish the bridge release and end the freeze.**
    - Who: Agent publishes, signed in to the GitHub account agreed in "Before the
      day" for the request. Owner tests.
    - Do: after the Owner says "release", request the delivery of the merged step 13
      batch with `batch request-delivery` (preview first, then `--apply`; see
      `docs/repository/BATCH_INTEGRATION.md`). That batch must still be exactly the
      current `main`. The command needs maintain or admin permission
      on the Source under NEW. It only records the decision; then resume the
      delivery workflow with the exact `main` CI run. It builds with the new
      `ACL_RELEASES_REPO` and `ACL_UPDATE_TOKEN`. On a PC with an
      **older** installed version, check for updates and install it. Then check for
      updates again. Replace every shared
      copy of `Install ACL.command` and `Install ACL.bat` with the new files and
      ask people to delete old downloads. When the delivery is verified and the
      older PC has updated, turn the automations back on and tell everybody that
      the freeze is over.
    - Expected: the old version finds and installs the bridge release. The new
      version checks without an error.
    - Stop: the older version cannot update. Publish nothing else until fixed.

## After the day

- Run the "Per-PC checks" on every PC. Keep a list of confirmed PCs.
- Keep OLD, and its update token, for **at least 90 days** and until every PC is
  confirmed on the bridge release or newer. Only then decide about the token.
- **Never** create a repository named `adopy-campaing-launcher` or `acl-releases`
  under OLD. That permanently breaks the redirects.
- Keep the company copies. Their mirror stays off for the two moved repositories.
- Read Source and Releases with an account that has no access to OLD. This finds
  hidden dependencies.

## Rollback

Before step 5 nothing has moved, so stopping is safe.

After step 5 the **main way is forward**: keep the repositories under NEW, fix the
problem there and finish the switch. A transfer back may not be possible, because
the old Source name may be retired (see "Known risk"). Try it only if going
forward cannot work. The Owner
starts it and the OLD holder accepts it.

| Stage that failed | Main action: go forward | Only if a transfer back is possible |
|---|---|---|
| Steps 1 to 4, nothing moved yet | Stop. Switch the mirror on. `maintenance resume`. Turn automations on. | Not needed. |
| Steps 5 to 7, only Source moved | Keep the freeze. Restore settings, secrets and access under NEW. Then continue. | Transfer Source back. Compare settings and numbers. Switch the mirror on and resume. |
| Steps 8 and 9, both moved | Keep Releases public under NEW. Fix and check again. If a file is missing, upload it from the backup. | Transfer Releases back, then Source. Check "Check for updates" on one PC. |
| Step 10, new tokens | Issue the token again in NEW and save it. Publish nothing until it works. | Put working OLD tokens back into the two secrets and set the variable to the OLD name. A saved secret cannot be read, so use the password manager or issue new tokens in OLD. |
| Steps 11 to 13, switch | Fix the switch PR, CI or the tracker under NEW. Keep the freeze until the tracker reads its state. | As above, and merge a reverse switch: OLD is the current name, NEW is a previous name. Reverse the tracker board row. |
| Step 14, bridge release | Keep the freeze. Use "If the bridge release fails" below. | Do **not** move Releases back and do not revoke the NEW update token: updated apps use both. |
| Later, a secret or variable is missing | Enter it again. Until then a release fails before publishing. | Not needed. |
| Later, a PC refuses every release | It missed ACL-3191. Run the packaged installer on it. | Not needed. |
| Later, an app says "token missing or expired" | Its update token was revoked or expired. Issue a new token, publish a release with it, reinstall on that PC. | Not needed. |

If Source cannot be used at all and a transfer back fails, the backup of step 3
holds the code, the exports and the release files.

### If the bridge release fails

While a failed delivery is pending, the tracker refuses a new batch. Choose by the
cause:

- **Build, secret or network failure:** resume the same delivery with the same
  `main` CI run. If only the receipt failed, use `receipt_run`.
- **A code fix is needed and the delivery is not verified:** the Owner decides. The
  same Coordinator runs `batch delivery-cancel`. Then a new reviewed batch with
  `--deliver` carries the fix.
- **The delivery is verified, but the older PC cannot update:** do not cancel. A new
  reviewed batch with `--deliver` carries the fix.

## Per-PC checks

Run these after step 14.

### Packaged install
- "Check for updates" answers without an error.
- The badge shows the bridge release or newer.

### Source install
- The badge names the current release, not "release unknown".
- A new update arrives. The old address redirects, so nothing must be changed by
  hand.
- On a Mac, no old downloaded `Install ACL.command` is used. It accepts only
  releases made before the move: a new install gets an old version, and an updated
  one stops with "This installation has diverged from production".

### Developer PC
- `git remote -v` names NEW for the Source. This includes every extra push
  address and every separate clone.
- `git fetch` and `git push --dry-run` work.

### Web host
- The `/health` page shows a commit that was built from the Source under NEW.

## What stays with OLD

- `acl-lib`, `task-tracker`, `master-repo` and `ai-skills` (wave 2). Their mirror
  keeps running.
- The library token used by the Hub and the PCs.
- The read key on `task-tracker` that `TRACKER_PROVIDER_READ_KEY` matches.
- The old update token. Installed apps use it until they update.
- The OLD account itself. Do not delete or rename it.

## Settings to compare

State on 25 December 2026. Take it again in step 3.

| Item | Source `adopy-campaing-launcher` | Releases `acl-releases` |
|---|---|---|
| Webhooks | 1, events: issues, label, milestone, push, workflow_job, workflow_run | none |
| Actions secrets | `ACL_RELEASE_SIGNING_KEY`, `ACL_OAUTH_CLIENT_JSON`, `ACL_RELEASES_TOKEN`, `ACL_UPDATE_TOKEN`, `TRACKER_PROVIDER_READ_KEY` | none |
| Actions variables | `ACL_RELEASES_REPO` | none |
| Deploy keys | none | none |
| Protected branches | none | none |

GitHub Apps on OLD: the ChatGPT Codex Connector and the tracker checks app. Both
must be installed for NEW.

After a transfer from a personal account, GitHub adds OLD as a collaborator and
keeps the other collaborators. GitHub documents that webhooks, secrets and deploy
keys stay with the repository. It does not say that for variables. Check them.

## Update-token ownership

`ACL_UPDATE_TOKEN` is the read token built into every packaged installer
(`packaging/windows/build_manifest.py`). Packaged apps use it to read the
releases. It is on every PC, so treat it as public.

| Fact | Today | After step 10 | Status |
|---|---|---|---|
| Kind | Fine-grained token | Fine-grained token | checked (ACL-3138) |
| Issued by | The OLD account | The NEW account | OLD holder, 25 December 2026 |
| Expiry | None | Owner chooses; an expired token stops updates | OLD holder, 25 December 2026 |
| Access | Read of `acl-releases` | Read of `acl-releases` only | today's scope: to confirm by the OLD holder |

A fine-grained token covers one account's repositories only. So the old release
token cannot write to NEW. The old update token should still read Releases,
because every such token can read public repositories. Check this in the
rehearsal. Never revoke the old token during the move.
See also [release trust](../RELEASE_TRUST.md).

## CI-minutes decision

Source stays public, and standard runners are free for public repositories. So the
move adds no CI bill.

This matters only if Source is made private later. Pricing as of 2026-12-09:
Linux $0.006 per minute, Windows $0.010 per minute. Measured use in the 10 days
before that date (`scripts/acl_ci_minutes.py`) gives about **$370 a month**.

Option A (default, to confirm by the owner when Source is made private): pay, with
an Actions budget and an alert at 75%. Check the storage cost of build files then
too.

## What the code already handles

- `src/github_repos.py` holds the Source name and its previous names. The
  installers keep one literal each.
- A clone whose origin uses a previous name is still recognised, in any letter
  case: release badge, `Install ACL.bat`, `Install ACL.command` and the batch
  check in `scripts/acl_batch.py`.
- The saved Git sign-in is looked up for each accepted name, current first.
- `Install ACL.command` escapes dots in names the same way under macOS bash 3.2
  and bash 5.

## Check in the rehearsal

The GitHub documentation
([Transferring a repository](https://docs.github.com/en/repositories/creating-and-managing-repositories/transferring-a-repository))
does not state these points:

- releases and release files move with the repository;
- Actions variables, protected branches, rulesets, Actions run history and
  GitHub App installations move;
- API calls and release download addresses redirect;
- the old update token still reads after the transfer;
- a transfer back works, without a waiting period (the rehearsal cannot prove it
  for a retired name);
- the tracker works between the transfer and the switch, and the whole route of
  step 11 passes: `maintenance resume`, review, batch, merge and the first state
  write under the new name. This is proved only if the throw-away repository is
  connected to the tracker with the engine version that ACL pins. Write the exact
  commands that worked into step 11.
