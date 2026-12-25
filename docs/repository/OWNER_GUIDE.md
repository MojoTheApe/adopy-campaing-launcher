# ACL: requesting work and reading the Tracker

Phase-preserving Pause is active in ACL from 5 November 2026. A confirmed stop
keeps the task at its current stage and releases that executor's place. Resume
continues the same task through the supported commands.

Use the ACL board to see tasks and their recorded progress. GitHub keeps the
original task, proposed change, review and result. Master Repo provides shared
instructions; agents follow those instructions and ACL's existing local workflow.
You do not need to operate the development tools yourself.

## Request a task

Tell the agent what should improve, what happens today, and what a successful
result should look like. Include a screenshot or example when useful. For example:
"Keep the slot counts visible as 0/5 and remove the extra '5 free' text."
Say whether you want the agent to start or only record the idea for later.

The agent checks for an existing task, records the agreed requirements and gives
you its ACL task ID. Use that ID for follow-ups. Changes to the request belong in
that same task so earlier requirements and decisions remain visible.

## Read progress

| Label | What it means for you |
| --- | --- |
| Idea | A suggestion that still needs a decision. |
| Backlog | Recorded work waiting to be selected. |
| To Do | Selected work that has not started. |
| In Progress | An implementer has taken the task. Check the activity confirmation for what is happening now. |
| Needs fixes | A genuine review return is waiting in Backlog for its author. |
| Fixing | The author has actually taken the returned task in In Progress. Fresh independent Review follows the fix. |
| Paused | After the separate compatible live activation, an explicit stop keeps the card in its saved category and releases only that executor slot. The earlier stop procedure moves to To Do; installing support alone does not change it. |
| Needs clarification | The recorded work does not establish a ready review handoff or an active reviewer. Ask the agent to reconcile the saved work and task; it is not proof that review is running. |
| Ready for Review | A ready handoff is recorded in the review queue, waiting for an independent reviewer. |
| In Review | An independent reviewer holds the review assignment. |
| Ready for integration | Genuinely approved work waits in Delivery. Its native Approved status and original review remain recorded; it is not yet complete. |
| Integrating | Approved work is being combined and checked for main. |
| Awaiting Release | Required delivery is unfinished and no current release job is confirmed, or its result still needs the delivery confirmation. |
| Releasing | A current release verification job is confirmed for the accepted source. The task remains unfinished until delivery is verified. |
| Done | The task's required completion evidence has been recorded (the underlying repository status is Merged). For application work this includes the required verified package delivery; repository instructions can finish after checked publication on main. |
| Blocked | An additional flag: a specific obstacle prevents the next step. Read its reason and required action. |

Historical tasks marked **Accepted before adoption** retain their earlier
acceptance; they do not prove a verified installer.

An old task or an unavailable computer does not prove that work stopped. Your
direct confirmation that an agent has stopped is enough to establish that fact;
the agent does not need to bring the old computer online to ask again. It records
the pause through the existing procedure and checks that the requested assignment
was released. Without confirmation, it reports the uncertainty.

Pausing preserves the original task, branch, work location and history. Files on
an unavailable Windows computer remain uninspected, not lost or declared complete.
A voluntary pause alone is not Blocked; a real dependency or access obstacle stays
visible with its reason. To resume, ask the agent to continue the same task: it
first checks the saved work, current requirements and dependencies, then records
normal ownership with actual capacity and fresh authority. You do not need a new
task or a manual Tracker status change. The phase-preserving Pause commands need
separate live activation after every writer and the reader are compatible; this
source upgrade alone does not perform it.

An explicit stop is different from a missing activity record. "Status unconfirmed"
means the Tracker cannot establish a reliable current state from the available
record. Ask the agent to check the original task and ownership. Do not restart,
close or delete the task just to remove that label. Review is the group containing
Needs clarification, Ready for Review and In Review. Approved waiting work is in
Delivery as Ready for integration. Neither category proves an executor is working. The agent records changes through the existing
tools; the board does not offer direct status-edit buttons.

## Read the counters and time

- **Work 2/5** means two recorded implementation assignments out of five available
  slots. It is not a live measurement of two running agents.
- [Final review](SOURCE_REVIEWS.md#final-review-for-the-next-batch) is
  reserved for the next batch of up to five tasks. Later work can be ready
  and queued while review slots appear free. Development continues.
- **Source review 0/5** means no source-review slots are held out of five.
- **Review queue 6** means six tasks are waiting in the review queue. This is a task
  count, not six occupied reviewer slots.
- **Integration 0/1** means the single slot for combining approved changes is free.

The counters stay visible. A separate "free" suffix is unnecessary because the
ratio already shows capacity. Work time now uses confirmations from the actual
executor. Waiting and gaps without confirmation do not add work time. After five
minutes without confirmation the timer freezes: **Connection lost** means a prior
confirmation expired, and **Activity unconfirmed** means no confirmation exists;
the assignment stays reserved until the normal stop or handoff procedure releases
it. **Waiting for checks or input** and **Executor stopped** explain a confirmed
wait or stop. Historical time without activity evidence remains incomplete.

The task's category stays separate: a task can remain in Review while its reviewer
waits, stops or has unconfirmed activity. Updating the shared client does not
restart existing agents or prove that they are running.

Open **Task history** to see status labels added or removed, the task,
when and the GitHub actor that changed them. A genuine approval moves waiting
work from Review to Delivery as Ready for integration. Its waiting age starts at
the current real approval; missing history stays unknown. The history window is bounded;
an incomplete or unavailable history is marked and earlier records remain linked
from each GitHub task. A shared GitHub account does not identify an individual agent.

Open the task and its linked GitHub Issue/PR for supporting records. **Batches**
shows recorded composition and integration. A reservation records ownership; it
does not prove confirmed execution or eligibility for the next step. Batch size
and waiting approval describe composition and queue state. These facts alone do
not ask you to act: a real blocker names its obstacle and the specific help needed.
Check a stale or unavailable board against the original GitHub task.

## Find the result or help with a blocker

Open the task and follow its GitHub task and pull request links. The final update
should say what changed, which checks passed, where the result is available and
what remains unfinished. Ask for that information if it is missing.

For instructions, the result is the published document on the main branch. For an
ACL application change, a merged source change alone is insufficient: look for the
verified stable release and installation/update evidence in the task. Completion
does not claim that every employee's machine has already updated.

Process updates are delivered separately from the application. A proven isolated
update to shared agent or task tooling keeps independent review and the required
checks, then records its real result on main. **Process updated** means that work
is complete; it does not claim a new ACL installer. Product changes and an explicit
request to publish the product still need their actual verified delivery.

If work is blocked, the agent should give you one concrete request, such as
restoring access to the Windows computer, and continue any independent work.
Unavailable Windows access leaves the affected verification open; it does not
require stopping unrelated documentation or interface work.

## Try the normal workflow

Use your next real ACL task to check whether the instructions make the process
clearer. No separate demonstration task is needed. The agent should group related
fixes, arrange independent review and reuse valid evidence where the existing
project allows it. GitHub will still run its configured automatic checks.

If a check repeats or a transition is confusing, the agent briefly records what
happened on that task with the relevant PR/run link and the known reason or
uncertainty. There is no extra report for every job. Tell the agent what felt
unnecessary; the current instruction update does not itself change Actions,
settings or software, schedule an audit or claim a measured saving. Further
investigation follows your requested scope. Your later tasks are not prerequisites
for completing this instruction update.

## Main project and related resources

ACL is the main project. **Related Resources** links its **acl-lib** shared targeting/ad-text data and
**acl-releases** release repository. Those links help find supporting data and
published packages; they do not claim separate active tasks or completed tests.
The current rollout is limited to this ACL family. Other projects are deferred;
React Forge and The Source are excluded from the requested connections.

For agents implementing work, the detailed rules remain in [WORKFLOW.md](WORKFLOW.md),
the [selected Tracker guide](TRACKER.md) and [DELIVERY.md](DELIVERY.md). This guide
explains the existing process; it adds no scripts, policies or new automation.
