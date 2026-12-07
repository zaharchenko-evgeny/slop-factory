"""The CI contract: a workflow run that failed or passed, a check suite that passed."""

KEYS = ("ci",)
EVENTS = ("failed", "green", "checks_green")
