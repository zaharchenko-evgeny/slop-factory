"""The YouTrack vocabulary of the workflow triggers (open-plugins §1, §2): the `field` trigger, the event string it
compiles to (`wake`), its checks (`errors`; `only` marks what fires only for YouTrack tickets) and the native event dict of a `youtrack.*` event string
(`native`, case-sensitive: the filter value passes through unchanged). Named in `PLUGIN.events`.
"""
FIELD_NAMES = ("State", "Assignee", "Priority", "Subsystem")  # `field: {name, value}`; docs/air-events.md


def wake(key: str, value: dict, filters: dict, place: dict) -> str:
    """The event string of `field: {name, value}`."""
    return f"youtrack.fieldChanged {value['name']}={value['value']}"


def errors(where: str, value, filters: dict) -> list[str]:
    """`field: {name: <field>, value: <value>}`: both keys, nothing else, and a supported field name."""
    if not isinstance(value, dict) or set(value) != {"name", "value"}:
        return [f"bad-filter: {where}: field is {{name: <field>, value: <value>}}, got {value!r}"]
    name, val = value["name"], value["value"]
    if name not in FIELD_NAMES:
        return [f"unknown-event: {where}: field: {name!r}: supported fields: {', '.join(FIELD_NAMES)}"]
    if not isinstance(val, str) or not val:
        return [f"bad-filter: {where}: field {name} needs a non-empty value, got {val!r}"]
    return []


def native(event: str, arg: str, place: dict) -> dict:
    """The native event dict of YouTrack event string `event` with its `arg`."""
    kind = event.partition(".")[2]
    repo = place.get("repo")
    if repo and arg in place.get("repo_tags", ()):  # a per-repository stage tag: only this repository's node listens to it
        arg = f"{arg}-{repo}"
    if kind in ("tagAdded", "tagRemoved"):
        return {"source": "youtrack", "type": "issueUpdated", "filters": {kind: arg} if arg else {}}
    if kind == "fieldChanged":
        name, _, value = arg.partition("=")
        return {"source": "youtrack", "type": "issueUpdated", "filters": {name: value}}
    return {"source": "youtrack", "type": kind, "filters": {}}
