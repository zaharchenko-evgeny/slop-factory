# ADR-0030: Chained edges
Status: accepted. Amends ADR-0013 (routing labels on a chained edge only). #1692 and #1693 are on `main`; #1694
(local surface and `reconcile`), #1696 (the first chained edges) and #1697 remain. This ADR is #1695.
Context: `docs/air-events.md` and `docs/targets.md` said Air has no automation-finished trigger (AIRA-1476). Air shipped
it: an ordinary EVENT trigger on the receiver, `{triggerType: EVENT, source: automation, eventType: automation.finished,
filters: {automation_id: <uuid>}}` (shape from AIRA-1543). It fires about one minute after the source run finishes
successfully, because Air first learns which branch the run pushed; dedupe is on `(triggerId, triggeredByRunId)`. The
input is text: the run's summary and links, the repository, the branch it started from, the branch it pushed and a link
to the run. It has no issue or PR number and no outcome filter, so a run that ended `blocked` or `error` still wakes
the receiver. The factory needs it for one race. The gate writes `stage` at `factory end`, before Air pushes
(`create-pr` for implement, `push-to-source` for fix), so a reviewer woken by the label can start against a branch or PR
that does not exist yet. AIRA-1626 is open: a chain across two projects shows one project's results to members of the
other.
Decision:
1. **Trigger.** A node may be woken by another node's run: `triggers: [{ after: <node> }]` in `workflow.yaml`. It is set
   on the receiver and compiles to the Air trigger above (the `after` branch of `_trigger` and `_wake` in
   `factory/definition.py`, `trigger_errors` beside them, `trigger` in `factory/deploy.py`; the catalog is
   `docs/air-events.md`). It is never combined with another wake: the
   errors `chain-with-label`, `chain-with-stage` and `chain-with-other` refuse it.
2. **Which edges.** Only `implement-{small,medium,large} -> review-{low,high}` and `fix -> review-{low,high}` are chained.
   They are the edges with the push race. Every other edge stays on the tracker stage.
3. **Labels.** On a chained edge the sender writes `stage` and its state labels but not the routing label
   (`factory:review-low|high`): one wake, one label fewer. ADR-0013 still holds, with its ADR-0028 amendment: a ticket
   attribute, and for most teams a label, is the state, and the stage stays that state. The narrowing is one kind of
   label only, the routing label on a chained edge, which no longer carries a wake and is not state.
4. **Start.** Air gives our code no payload, so a chained run starts with `factory begin <automation> --branch <branch the
   previous run pushed>`. The number comes from the team's `branch_pattern` (`ez/<issue>-<slug>`), and a branch outside
   it gets no number rather than a guess. The run does not check out that branch.
5. **Recovery (planned, #1694).** `factory reconcile` (`factory/reconcile.py`) already derives the expected next node
   from the ticket's state, and re-fires it as a label. #1694 makes it fire a chained node through `run_automation`,
   which takes a `payload`, and gives the local surface the same evaluator. Until then a chain event that Air never
   delivers is not recovered: a run that fails before it starts never fires `automation.finished`, and no sweep re-wakes
   its receiver.
6. **Loops.** A cycle in chained edges is allowed only when a counting guard bounds it. The only one that counts is the
   literal `fix-rounds` key (`definition.BOUNDED_GUARDS`; `factory/gate.py` holds `below-cap|at-cap`, the mechanism `fix`
   and `rounds-out` use), checked by removing the guarded nodes from the chain graph: a cycle that survives is an error,
   `chain-cycle-unbounded`.
7. **Deploy identity.** The identity of a chain edge is the node **and its copy**. The plan and the diff compare node
   names, so an automation recreated with another id is no difference; an id that resolves to no automation of the plan,
   or to another copy, stays in its live shape and so shows up as a difference to repair. The id is written at apply
   time, inside the receiver's own copy: pass one resolves every chain whose source already has an id, and pass two sets
   the triggers whose source was created in that same apply. A chain trigger whose node left the plan is pruned.
8. **Scope.** A chain stays inside one project and one copy of the factory (AIRA-1626).
Consequences:
- A reviewer no longer starts before the branch or PR exists, at the cost of about one minute of latency on those edges.
- Air may start a reviewer after an implement or fix run that ended `blocked` or `error`; `factory begin` reads the
  ticket's state and exits when no review is due.
- Without a payload, the branch name is the only link to the ticket. A branch outside the team's `branch_pattern`
  cannot be chained, and `factory begin` exits 10 rather than guess (`factory/cli.py:issue_of_branch`).
- `docs/air-events.md` and `docs/targets.md` no longer list automation chaining as missing.
- #1692 and #1693 are in the engine; until #1694 lands, a chained node runs on Air but not on the local surface, so a
  workflow must not drop a routing label for an edge it chains before that.
