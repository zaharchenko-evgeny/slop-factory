"""The `jsonl` log sink: appends one metadata record per run."""
import dataclasses
import json
from pathlib import Path

from ports.log import RunLogContext


class JsonlLogSink:
    name = "jsonl"
    needs = None

    def __init__(self, settings: dict) -> None:
        self.path = Path(settings.get("path") or ".factory/runs.jsonl")

    def put(self, run: RunLogContext, files: dict) -> str | None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({**dataclasses.asdict(run), "files": sorted(files)}, sort_keys=True) + "\n")
        return None
