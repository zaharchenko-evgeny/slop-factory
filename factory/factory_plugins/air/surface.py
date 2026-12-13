"""The `air` surface (ports/surface.py): the Air plan, the live automations and environments, their diff and apply.

Only `outputs()` is answered here; the rest imports factory_plugins/air/deploy.py when called, so `factory validate`
checks a node's `output:` without loading the Air deploy code.
"""

# The `outputBehaviour` values of Air's create_automation (factory/tests/contracts/air-mcp.json)
OUTPUTS = ("read-only", "push-to-source", "push-to-new-branch", "create-pr", "as-instructed")


class AirSurface:
    """The Air automations and environments of the plan, through the air-automations (`automations`) and air-cloud
    (`cloud`) MCP clients, and the automation REST `backend` for additional repositories."""
    name = "air"

    def __init__(self, automations=None, cloud=None, backend=None):
        self.automations, self.cloud, self.backend = automations, cloud, backend
        self.last = None

    def plan(self, nodes, config):
        """The Air plan (`plan_air`): automations, environments, labels and files."""
        from factory_plugins.air.deploy import plan_air
        self.last = plan_air(nodes, config)
        return self.last

    def read_state(self):
        """(automations, environments) in Air under the last plan's prefix."""
        from factory_plugins.air.deploy import read_state, repository_urls
        return read_state(self.automations, self.cloud, self.last["prefix"], repository_urls(self.last),
                          backend=self.backend,
                          additional_names={a["name"] for a in self.last["automations"] if "additionalRepositories" in a})

    def diff(self, plan, state):
        """The creates, updates, replaces and deletes that turn `state` into `plan`."""
        from factory_plugins.air.deploy import diff
        self.last, self.state = plan, state
        return diff(plan, *state)

    def apply(self, diff):
        from factory_plugins.air.deploy import apply_diff, chain_ids, chain_nodes, repository_urls
        apply_diff(diff, self.automations, self.cloud, repository_urls(self.last), backend=self.backend,
                   env_repositories={e["name"]: e["repository"] for e in self.last["environments"]},
                   ids=chain_ids(self.last, self.state[0]), nodes=chain_nodes(self.last))

    def outputs(self):
        return set(OUTPUTS)

    def trigger(self, native: dict) -> dict | None:
        """Compile one resolved native event dict into an Air automation trigger, or None when unsupported."""
        if not isinstance(native, dict):
            return None
        source, event_type = native.get("source"), native.get("type")
        filters = dict(native.get("filters") or {})
        if source == "schedule" and event_type == "cron":
            if filters or not native.get("cron"):
                return None
            return {"triggerType": "SCHEDULED", "cronExpression": native["cron"],
                    "timezone": native.get("timezone", "UTC")}
        if source == "webhook" and event_type == "webhook":
            return None if filters else {"triggerType": "WEBHOOK"}
        if source == "factory" and event_type == "after":
            node = native.get("node")
            if filters or not (isinstance(node, str) and node):
                return None
            return {"triggerType": "EVENT", "source": "automation", "eventType": "automation.finished",
                    "filters": {}, "after": node}
        if source in ("github", "youtrack") and isinstance(event_type, str) and event_type:
            return {"triggerType": "EVENT", "source": source, "eventType": event_type, "filters": filters}
        return None

    def environment_errors(self, defn):
        """ADR-0027: Air pushes only to an automation's main repository, so an environment has one writable
        repository, plus any other that has a `token` (pushed to with that token)."""
        import definition
        return [f"several-writable: environments.{e}: {', '.join(writable)}: the air surface allows one writable "
                f"repository per environment"
                for e, spec in (defn["factory"].get("environments") or {}).items()
                if (writable := [definition.full_name(r) for r in definition.several_writable(spec)])]
