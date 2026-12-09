"""The GitHub vocabulary of the workflow triggers (open-plugins §1, §2): how a workflow key becomes the event string of
the node graph (`wake`), and how that string becomes the native event dict a surface compiles (`native`).

Both are named in `PLUGIN.events`. `place` is what the core resolved before: `wake` gets `prefix` (the stage label
prefix), `on_pr` (the labels a pull request carries) and `ci_workflow`; `native` gets `pr_author`, `repo`, `repo_tags`
`bot_login` and `ci_workflow` (the copy's own).
"""
import definition

WAKE_EVENTS = {("pr", "reviewed"): "pull_request_review.submitted", ("pr", "pushed"): "pull_request.synchronize",
               ("pr", "opened"): "pull_request.opened", ("pr", "merged"): "pull_request.merged",
               ("pr", "commented"): "issue_comment.created", ("ticket", "closed"): "issues.closed",
               ("ticket", "commented"): "issues.comment", ("pr", "reopened"): "pull_request.reopened",
               ("pr", "ready_for_review"): "pull_request.ready_for_review",
               ("pr", "converted_to_draft"): "pull_request.converted_to_draft", ("pr", "closed"): "pull_request.closed",
               ("pr", "review_requested"): "pull_request.review_requested", ("pr", "unlabeled"): "pull_request.unlabeled",
               ("pr", "edited"): "pull_request.edited", ("pr", "review_comment"): "pull_request_review_comment.created",
               ("ticket", "opened"): "issues.opened", ("ticket", "reopened"): "issues.reopened",
               ("ticket", "unlabeled"): "issues.unlabeled", ("ticket", "assigned"): "issues.assigned",
               ("ticket", "resolved"): "issues.resolved"}
CI_WAKES = {"failed": "workflow_run {}", "green": "workflow_run.completed {}", "checks_green": "check_suite.completed"}


def wake(key: str, value, filters: dict, place: dict) -> str:
    """The event string of the workflow trigger `{key: value, **filters}`."""
    if key == "stage":
        return f"issues.labeled {place['prefix']}{value}"
    if key == "label":
        return f"{'pull_request' if value in place['on_pr'] else 'issues'}.labeled {value}{definition.filter_tokens(filters)}"
    if key == "ci":
        return CI_WAKES[value].format(place["ci_workflow"])
    if key == "push":
        return f"push {value}{definition.filter_tokens(filters)}"
    return WAKE_EVENTS[(key, value)] + definition.filter_tokens(filters)


def by_filter(by: str, bot_login: str | None) -> dict:
    """The filter of a trigger's `by`: event filters are positive matches with no NOT (docs/air-events.md), so a
    person is `sender_type: User`, the factory is its login (or `sender_type: Bot`) and a login is itself."""
    if by == "human":
        return {"sender_type": "User"}
    if by == "factory":
        return {"sender": bot_login} if bot_login else {"sender_type": "Bot"}
    return {"sender": by}


def native(event: str, arg: str, place: dict) -> dict:
    """The native event dict of GitHub event string `event` with its `arg` (words after the event name)."""
    arg, words = definition.split_filters(f"{event} {arg}" if arg else event)
    arg = arg.partition(" ")[2]
    wanted = dict(w.partition("=")[::2] for w in words)
    if event == "workflow_run":  # ADR-0021 `ci: failed`: Air fires only on a failed run (AIRA-725)
        arg = place.get("ci_workflow") or arg  # #1259: the CI workflow of the copy's own environment
        return {"source": "github", "type": "workflow_run.failed", "filters": {"workflow_name": arg}}
    if event == "workflow_run.completed":  # `ci: green`: a completed run that passed (docs/air-events.md)
        return {"source": "github", "type": "workflow_run.completed",
                "filters": {"workflow_name": arg, "conclusion": "success"}}
    if event == "check_suite.completed":
        return {"source": "github", "type": "check_suite.completed", "filters": {"conclusion": "success"}}
    labeled = event.startswith("issues.") or event.startswith("pull_request.labeled")
    filters = {"label": arg} if labeled and arg else {}
    if event == "push":
        filters = {"branch": arg}
    if place.get("pr_author") and event.startswith("pull_request"):
        filters["pr_author"] = place["pr_author"]
    if "pr_author" in wanted:
        filters["pr_author"] = wanted["pr_author"]
    if "by" in wanted:
        filters.update(by_filter(wanted["by"], place.get("bot_login")))
    if "state" in wanted:
        filters["review_state"] = wanted["state"]
    if "label" in wanted:
        filters["label"] = wanted["label"]
    return {"source": "github", "type": event, "filters": filters}
