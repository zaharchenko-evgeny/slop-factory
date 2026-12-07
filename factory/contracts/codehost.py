"""The code host contract: pull requests, pushes and reviews."""

KEYS = ("pr", "push")
PR_EVENTS = ("reviewed", "pushed", "opened", "merged", "commented", "reopened", "ready_for_review",
             "converted_to_draft", "closed", "review_requested", "unlabeled", "edited", "review_comment")
REVIEW_STATES = ("approved", "changes_requested", "commented")
FILTERS = ("by", "state", "pr_author", "label")
EFFECTS = ("label", "unlabel", "comment", "review", "merge", "ready-for-review")
