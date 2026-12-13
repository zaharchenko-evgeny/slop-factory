"""The `air` log sink: the link to the run's page in Air, which keeps the transcript itself."""
from ports.log import RunLogContext


class AirLogSink:
    name = "air"
    needs = None

    def __init__(self, settings: dict) -> None:
        pass

    def put(self, run: RunLogContext, files: dict) -> str | None:
        url = run.metadata.get("run_url")
        return url if isinstance(url, str) and url.startswith("https://") else None
