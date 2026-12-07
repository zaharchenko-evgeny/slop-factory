"""The shared contract vocabulary (open-plugins §1): the workflow keys, filters and effects that `workflow.yaml` spells
the same way on every tracker, code host and CI.

It is plain data and a common vocabulary, not a whitelist: a plugin adds its own events and effects through
`Plugin.events` and `Plugin.effects` (youtrack `field`, github `create-issues`, `mirror-stage`, `request-reviewers`,
`update-branch`, `park-behind-main-red`). Core names no vendor event string such as `issues.labeled`.

- `tracker`: ticket events and effects (`stage`, `label`, `ticket`).
- `codehost`: pull request and push events, review states and effects (`pr`, `push`).
- `ci`: CI events (`ci`).
"""

# Filters beside the one main key of a trigger (`{pr: pushed, by: human}`): `by` is `human`, `factory` or a login; `state`
# is the review state of `pr: reviewed`; `pr_author` and `label` narrow the PR events. `docs/air-events.md` lists them.
# The plugin that owns a main key lists the filters it takes (`Plugin.events[key]["filters"]`).
FILTERS = ("by", "state", "pr_author", "label")

# Workflow trigger keys the core compiles itself; the plugins own the others (`Plugin.events`).
CORE_KEYS = ("stage", "label", "schedule", "webhook", "after")

from . import ci, codehost, tracker  # noqa: E402,F401  (`contracts.ci` is read as an attribute)
