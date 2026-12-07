# Air event catalog

This page lists the `eventType` values and the filters that `create_automation` takes for `github` and `youtrack`
triggers, and how a workflow trigger compiles to them. The code is `TRIGGER_WAKES`, `EVENTS` and `trigger_errors` in
`factory/definition.py` and `trigger` in `factory/deploy.py`. The recorded Air contract is
`factory/tests/contracts/air-mcp.json`; probes are in [targets.md](targets.md).

Status: **probed** means an Air run or a recorded payload showed it. **in use** means `factory deploy` plans it today. **assumed** means the name follows GitHub's webhook names
and no run has shown it yet. `factory deploy plan` prints the compiled trigger. Check an assumed row on the first apply.

## Filters

Air filters are exact or substring matches, ANDed. There is no OR, no NOT and no glob.

| Workflow filter | Air filter | Applies to | Status |
| --- | --- | --- | --- |
| `label: <name>` | `label` | `issues.labeled`, `pull_request.labeled` (probed), `pull_request.unlabeled`, `issues.unlabeled` (assumed) | probed |
| `pr_author: <login>` | `pr_author` | every `pull_request*` event | probed (#152 probe 5) |
| `state: approved\|changes_requested\|commented` | `review_state` | `pull_request_review.submitted` | probed (recorded payload) |
| `by: <login>` | `sender` | every GitHub event | assumed |
| `by: factory` | `sender: <targets.air.bot_login>` | every GitHub event | assumed |
| `by: human` | `sender_type: User` | every GitHub event | assumed |
| `push: <branch>` | `branch` | `push` | assumed |
| (CI) | `workflow_name` | `workflow_run.failed`, `workflow_run.completed` | in use, assumed |
| (CI green) | `conclusion: success` | `workflow_run.completed`, `check_suite.completed` | assumed |
| (YouTrack) | `tagAdded`, `tagRemoved`, or a field name and value | `issueUpdated` | `tagAdded` and field: in use; `tagRemoved`: assumed |

`by: human` needs a positive filter because Air has no NOT. It matches the GitHub `sender.type` of `User`, so a push
or a comment by the factory's bot does not fire it. If Air does not expose `sender` or `sender_type`, Air refuses the trigger
or never matches it. Probe this before a team relies on `by`.

## GitHub events

| Workflow trigger | Air `eventType` | Status |
| --- | --- | --- |
| `{ stage: <s> }`, `{ label: <l> }` on an issue | `issues.labeled` | probed |
| `{ label: <l> }` on a PR | `pull_request.labeled` | probed |
| `{ ticket: closed }` | `issues.closed` | in use |
| `{ ticket: commented }` | `issues.comment` | in use |
| `{ pr: opened }` | `pull_request.opened` | probed |
| `{ pr: pushed }` | `pull_request.synchronize` | in use |
| `{ pr: merged }` | `pull_request.merged` | in use |
| `{ pr: reviewed }`, `{ pr: reviewed, state: <s> }` | `pull_request_review.submitted` | probed |
| `{ pr: commented }` | `issue_comment.created` | in use |
| `{ pr: reopened }` | `pull_request.reopened` | assumed |
| `{ pr: ready_for_review }` | `pull_request.ready_for_review` | assumed |
| `{ pr: converted_to_draft }` | `pull_request.converted_to_draft` | assumed |
| `{ pr: closed }` (closed without merge) | `pull_request.closed` | assumed |
| `{ pr: review_requested }` | `pull_request.review_requested` | assumed |
| `{ pr: unlabeled }` | `pull_request.unlabeled` | assumed |
| `{ pr: edited }` | `pull_request.edited` | assumed |
| `{ pr: review_comment }` | `pull_request_review_comment.created` | assumed |
| `{ ci: failed }` | `workflow_run.failed` | in use |
| `{ ci: green }` | `workflow_run.completed` | assumed |
| `{ ci: checks_green }` | `check_suite.completed` | assumed |
| `{ push: <branch> }` | `push` | assumed |
| `{ ticket: opened }` | `issues.opened` | assumed |
| `{ ticket: reopened }` | `issues.reopened` | assumed |
| `{ ticket: unlabeled }`, `{ ticket: unlabeled, label: <l> }` | `issues.unlabeled` | assumed |
| `{ ticket: assigned }` | `issues.assigned` | assumed |

`ci: green` and `ci: checks_green` compile to the `completed` events with a `conclusion: success` filter, because Air has no
green-only event. `ci: green` also carries the environment's CI `workflow_name`. `push` takes one branch name (no glob) and
accepts `by`. A node woken by `push` or `check_suite` has no PR or ticket number in its event.

`pr: closed` stands for a close without a merge. Air has a separate `pull_request.merged` event. Whether `pull_request.closed`
also fires for a merged PR is not probed; a node that must skip merged PRs checks the PR state in its `when`.

## Automation events

| Workflow trigger | Air trigger | Status |
| --- | --- | --- |
| `{ after: <node> }` | `{triggerType: EVENT, source: automation, eventType: automation.finished, filters: {automation_id: <uuid>}}` | shape probed (AIRA-1543); Air shipped it in AIRA-1476; planned, diffed and resolved by `factory deploy` per copy (#1693) |

The trigger is set on the **receiver**, and `automation_id` is the id of the source automation, the node named by `after`.
It fires about one minute after the source run finishes **successfully**, because Air first learns which branch the run
pushed. Air dedupes on `(triggerId, triggeredByRunId)`. A run whose outcome was `blocked` or `error` still finished
successfully, and there is no outcome filter, so it wakes the receiver too. The input is text: the run's summary and
links, the repository, the branch the run started from, the branch it pushed and a link to the run. It carries no issue or
PR number, so a chained node reads the number from the pushed branch (`ez/<issue>-<slug>`). The design is
[ADR-0030](adr/0030-chained-edges.md). AIRA-1626 is open: a chain across two projects shows one project's results to
members of the other, so keep a chain inside one project. `factory validate` refuses an `after` beside another wake
(`chain-with-label`, `chain-with-stage`, `chain-with-other`), an unknown node (`chain-unknown-node`), a node without a
`when` (`chain-needs-when`) and a loop no counting guard bounds (`chain-cycle-unbounded`).

A chain event Air never delivers is not recovered yet: `factory reconcile` still re-fires labels only (#1694).

## YouTrack events

A ticket trigger of a team whose tickets live in YouTrack compiles to a YouTrack trigger. `factory deploy plan` prints it.
Field names and values are case-sensitive. A YouTrack trigger takes no PR events, no `by` and no `state`.

| Workflow trigger | Air `eventType` and filters | Status |
| --- | --- | --- |
| `{ label: <tag> }`, `{ stage: <s> }` | `issueUpdated`, `tagAdded: <tag>` | in use |
| `{ ticket: unlabeled, label: <tag> }` | `issueUpdated`, `tagRemoved: <tag>` | assumed |
| `{ ticket: unlabeled }` | `issueUpdated`, no filter | assumed |
| `{ field: { name: State, value: Fixed } }` | `issueUpdated`, `State: Fixed` | in use |
| `{ ticket: opened }` | `issueCreated` | assumed |
| `{ ticket: commented }` | `commentAdded` | assumed |
| `{ ticket: resolved }` | `issueResolved` | assumed |

`field` takes `name` and `value`, both required. The supported names are `State`, `Assignee`, `Priority` and `Subsystem`.
`{ ticket: resolved }` and `field` need tickets in YouTrack: on a GitHub Issues team `factory validate` fails with
`unsupported-trigger`. `ticket: closed` and `ticket: assigned` stay GitHub events. Check an assumed row on the first apply.

## Events Air does not deliver

| Event | Fallback |
| --- | --- |
| PR labels on `pull_request.opened` and `synchronize` (AIRA-970) | The run checks the `ez/` branch prefix and exits at once otherwise. |
| A trigger with NOT or OR (`not by factory`, `a or b`) | Use `by: human`, or list two triggers. |
| Any event outside the tables above (a check run, a tag push, a deployment) | A `webhook` trigger, then a `schedule` trigger, then the reconcile sweep. |
| A missed event (Air down, a run that failed before it started, AIRA-1300) | The reconcile sweep reads the tracker and wakes the node again. |

## Validation

`factory validate` fails on an unknown trigger key, event or filter, and on a filter that does not fit its event
(`state` only fits `pr: reviewed`), and on a `field` with an unsupported name
or a missing value. The message names the supported values, for example
`unknown-event: nodes.x: pr: pushd: supported pr events: pr closed, ...`.

## Numberless events

A `push`, `ci: green` or `ci: checks_green` trigger has no ticket or PR number. A node woken only by such triggers
(or schedules) is a routine: `factory begin <node>` takes no number. Mixing these triggers with `pr`, `ticket` or
other numbered triggers on one node is a `mixed-triggers` validation error.
