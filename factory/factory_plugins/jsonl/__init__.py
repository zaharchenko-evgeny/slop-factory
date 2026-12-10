"""The jsonl plugin: the `jsonl` log sink, one metadata line per run in a local index file (`path:`, default
`.factory/runs.jsonl`). It keeps no file contents."""
from plugins import Plugin

PLUGIN = Plugin(name="jsonl", provides={"log": {"jsonl": "factory_plugins.jsonl.sink:JsonlLogSink"}})
