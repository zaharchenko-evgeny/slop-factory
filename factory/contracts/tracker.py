"""The tracker contract: tickets, their stage and their labels."""

KEYS = ("stage", "label", "ticket")
TICKET_EVENTS = ("opened", "closed", "commented", "reopened", "unlabeled", "assigned", "resolved")
FILTERS = ("label",)
EFFECTS = ("stage", "label", "unlabel", "comment", "assign", "unassign")
