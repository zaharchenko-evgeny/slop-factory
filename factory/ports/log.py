"""The `log` slot (open-plugins §7): a sink that keeps the files of one run (transcript, summary, report).

A plugin provides one as `provides={"log": {<name>: "mod:Class"}}`; `log:` in factory.yaml lists the active ones, each
a name or `{use: <name>, ...settings}`. The core (logs.py) redacts and filters what a sink gets: it never sees a
secret value or an unsupported file, and its failure never changes the run.
"""
from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class RunLogContext:
    run_id: str
    node: str
    subject_kind: str | None = None  # "ticket" | "pr" | None (a scheduled routine has no subject)
    subject_ref: str | None = None
    pr_ref: str | None = None  # the published PR, when it is known yet
    outcome: str | None = None
    model: str | None = None
    tokens: int | None = None
    duration_s: float | None = None
    metadata: dict = field(default_factory=dict)  # only the keys of logs.METADATA_KEYS reach a sink


class LogSink(Protocol):
    name: str
    needs: str | None  # None | "ticket" (skipped without a subject) | "pr" (skipped without a published PR)

    def __init__(self, settings: dict) -> None:
        """`settings` is the `log:` entry without `use`."""

    def put(self, run: RunLogContext, files: dict[str, bytes | str]) -> str | None:
        """Keep `files` ({name: content}, redacted, supported text only). Returns an external link to publish once in
        the trailer, or None (a sink that writes its own ticket/PR comment returns None: it is not re-published)."""
