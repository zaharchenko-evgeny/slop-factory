#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml>=6", "jinja2>=3"]
# ///
"""The target-neutral deploy plan of the nodes of the team definition (ADR-0014): each node's spec, prompts and
triggers, its model tier, and the labels the trackers must carry. A surface plugin (ADR-0026) turns it
into its own shape: `air` (factory_plugins/air/deploy.py: the Air automations and environments, their diff and
apply), `local` (factory_plugins/local/surface.py).

Usage: deploy.py [--target SURFACE] [ARGS]...
Runs the `deploy --target SURFACE` command of the surface `--target` names, else of the team's `surface:`, else of
`air` (`plan --target air`, `--dry-run`, `--apply`: factory_plugins/air/deploy.py).
"""
import fnmatch
import re
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config as config_mod
import definition
import effects as effects_mod
import plugins
import project as project_mod
import repo_ref
import scopes as scopes_mod
import surfaces
import vocab
from ports.system import TrackerSchema

ROOT = Path(__file__).resolve().parents[1]
SLOP_FIXTURE = ROOT / "factory/tests/fixtures/slop"
NUMBERLESS_EVENTS = ("push", "check_suite", "workflow_run.completed")
PR_TRIGGERED_NODES = {"review", "join", "fix", "update", "finish", "reopen"}
BOT_FILTERED = ("review-", "join", "reopen")  # start only for the bot's own PRs until `adopt` (#160) removes the filter


OUTCOME_WORDS = {
    "approve": "the change is ready",
    "changes": "list blocking findings",
    "proceed": "the ticket is ready for implementation",
    "grill": "list the questions that block work",
    "split": "propose independent ticket slices",
    "done": "the work is complete",
    "error": "the work needs the next tier",
    "blocked": "explain what blocks the work",
    "failed": "explain why the work failed",
    "not-actionable": "explain why the request cannot be acted on",
    "bug": "hand off the confirmed bug for implementation",
    "waiting": "the review round is still waiting",
    "approved": "all required reviewers approved",
}


# --- `factory begin` (cli.py) compiles one automation from the node graph, tiers and focuses included.
# The plan below never reads them.
def node_spec(name: str, n: dict, config: dict, tier: str | None, focus: str | None, nodes: dict, top: bool = True) -> dict:
    """What one automation's run needs from the node graph (ADR-0015): the node, its condition, its outcomes."""
    spec = {"engine": config.get("engine"), "node": name, "role": n["role"], "tier": tier, "focus": focus,
            "when": n.get("when"), "outcomes": n["outcomes"]}
    if n.get("routine"):
        spec["routine"] = True  # outside any ticket: `factory begin` needs no trigger payload
    if n.get("output") == "as-instructed":
        spec["output"] = n["output"]  # the run opens its PR itself: the gate prints and checks it (#1261)
    if n.get("tiers"):
        spec["tiers"] = n["tiers"]  # the ordered tiers the gate escalates through
    if any((o or {}).get("else") for o in n["outcomes"].values()):
        if (nodes["nodes"].get("fix") or {}).get("tiers"):  # old layout: the fix tier a red CI hands the ticket to
            spec["else_tier"] = nodes["nodes"]["fix"]["tiers"][0]
    if top and n["role"] == "script":  # a sweep applies the other script nodes (join, finish) too
        spec["runs"] = {k: node_spec(k, v, config, None, None, nodes, False) for k, v in nodes["nodes"].items()
                        if v["role"] == "script" and k != name and v.get("enabled") is not False and not v.get("routine")}
    if config.get("agents") and n["role"] not in project_mod.NO_AGENT_ROLES:  # without `agents:` the plan is unchanged
        agents = agents_of(nodes, config)
        persona = agents[name]["persona"]
        allowed = mention_allowlist(nodes, agents)[persona]
        spec.update(agent=agents[name]["id"], persona=persona, mentions=sorted(allowed), mentions_on=allowed)
    return spec


def agents_of(nodes: dict, config: dict) -> dict:
    """{node: agent} of the graph's agent nodes (ADR-0020); a bad `agents:` entry or `agent:` key is rejected."""
    agents, errors = project_mod.node_agents(config, nodes["nodes"])
    if errors:
        raise ValueError("; ".join(errors))
    return agents


def subject(name: str) -> str:
    """What a node acts on: `pr` for a PR-triggered node, else `ticket`."""
    return "pr" if name in PR_TRIGGERED_NODES else "ticket"


def wakes(a: dict, b: dict, a_name: str | None = None) -> bool:
    """True when an outcome effect of node `a` sets a stage in `b`'s `when.stage` or applies a label `b` triggers on,
    or `b` waits for the end of `a`'s run (`after`, ADR-0030)."""
    if a_name and any(str(t) == f"chain {a_name}" or (isinstance(t, dict) and t.get("after") == a_name)
                      for t in b.get("triggers") or []):
        return True
    def glob(label):
        return re.sub(r"<[^>]*>", "*", str(label))
    stages = (b.get("when") or {}).get("stage")
    stages = set(stages if isinstance(stages, list) else [stages]) - {None}
    labels = [glob(t.partition(" ")[2]) for t in map(str, b.get("triggers") or [])
              if t.partition(" ")[0] in ("issues.labeled", "pull_request.labeled", "youtrack.tagAdded")]
    for outcome in a["outcomes"].values():
        for e in (outcome or {}).get("effects") or []:
            if e.get("stage") in stages:
                return True
            if "label" in e and any(fnmatch.fnmatchcase(glob(e["label"]), t) or fnmatch.fnmatchcase(t, glob(e["label"]))
                                    for t in labels):
                return True
    return False


def mention_allowlist(nodes: dict, agents: dict) -> dict:
    """{persona: {persona: [subject]}} (ADR-0020): agent X may mention agent Y on a subject when a node of X and a node
    of Y both act on it and one wakes the other. Routines and `mention: false` nodes are outside the graph."""
    graph = {k: n for k, n in nodes["nodes"].items() if k in agents and not n.get("routine") and n.get("mention") is not False}
    allowed = {a["persona"]: {} for a in agents.values()}
    for x, nx in graph.items():
        for y, ny in graph.items():
            px, py = agents[x]["persona"], agents[y]["persona"]
            if px != py and subject(x) == subject(y) and (wakes(nx, ny, x) or wakes(ny, nx, y)):
                allowed[px].setdefault(py, set()).add(subject(x))
    return {p: {q: sorted(on) for q, on in sorted(m.items())} for p, m in allowed.items()}


def project_name(config: dict) -> str:
    return config["project"]["name"]


def flow_triggers(node: dict) -> str:
    words = []
    for trigger_text in node.get("triggers", []):
        event, _, label = str(trigger_text).partition(" ")
        event = (event.replace("issues.labeled", "ticket labeled")
                 .replace("pull_request.labeled", "pull request labeled")
                 .replace("pull_request_review.submitted", "pull request review submitted")
                 .replace("pull_request", "pull request").replace("workflow_run", "workflow run"))
        words.append(f"{event} {label}".strip())
    return " or ".join(words) or "manual invocation"


def by_filter(by: str, bot_login: str | None) -> dict:
    """The Air filter of a trigger's `by`: Air filters are positive matches with no NOT (docs/air-events.md), so a
    person is `sender_type: User`, the factory is its login (or `sender_type: Bot`) and a login is itself."""
    if by == "human":
        return {"sender_type": "User"}
    if by == "factory":
        return {"sender": bot_login} if bot_login else {"sender_type": "Bot"}
    return {"sender": by}


def native_trigger(text: str, tier: str | None = None, pr_author: str | None = None, focus: str | None = None,
                   repo: str | None = None, repo_tags: tuple = (), bot_login: str | None = None,
                   schedules: dict | None = None) -> dict | None:
    """Resolve one trigger string into a surface-neutral native event dict
    `{"source", "type", "filters": {...}, ...}`, or None for `manual`."""
    event, _, arg = str(text).partition(" ")
    if event == "manual":
        return None
    if event == "schedule":
        cron = ((schedules or {}).get(arg) or {}).get("cron")
        return {"source": "schedule", "type": "cron", "filters": {}, "name": arg,
                **({"cron": cron} if cron else {}), "timezone": "UTC"}
    if event == "webhook":
        return {"source": "webhook", "type": "webhook", "filters": {}, "name": arg}
    if event == "chain":  # ADR-0030: factory-native chain event
        return {"source": "factory", "type": "after", "filters": {}, "node": arg}
    arg = arg.replace("<tier>", tier or "")
    arg = arg.replace("<focus>", focus or "")
    if event.startswith("youtrack."):  # the filter value is case-sensitive: pass it through unchanged
        kind = event.partition(".")[2]
        if repo and arg in repo_tags:  # a per-repository stage tag: only this repository's node listens to it
            arg = f"{arg}-{repo}"
        if kind in ("tagAdded", "tagRemoved"):
            return {"source": "youtrack", "type": "issueUpdated", "filters": {kind: arg} if arg else {}}
        if kind == "fieldChanged":
            name, _, value = arg.partition("=")
            return {"source": "youtrack", "type": "issueUpdated", "filters": {name: value}}
        return {"source": "youtrack", "type": kind, "filters": {}}
    arg, words = definition.split_filters(f"{event} {arg}" if arg else event)
    arg = arg.partition(" ")[2]
    wanted = dict(w.partition("=")[::2] for w in words)
    if event == "workflow_run":  # ADR-0021 `ci: failed`: Air fires only on a failed run (AIRA-725)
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
    if pr_author and event.startswith("pull_request"):
        filters["pr_author"] = pr_author
    if "pr_author" in wanted:
        filters["pr_author"] = wanted["pr_author"]
    if "by" in wanted:
        filters.update(by_filter(wanted["by"], bot_login))
    if "state" in wanted:
        filters["review_state"] = wanted["state"]
    if "label" in wanted:
        filters["label"] = wanted["label"]
    return {"source": "github", "type": event, "filters": filters}


def trigger(text: str, tier: str | None, pr_author: str | None = None, focus: str | None = None,
            repo: str | None = None, repo_tags: tuple = (), bot_login: str | None = None) -> dict:
    """`issues.labeled factory:ready` → an EVENT trigger of create_automation (air-automations). `k=v` words after
    the event (`pull_request.synchronize by=human`) are the trigger's filters (docs/air-events.md)."""
    from factory_plugins.air.surface import AirSurface
    return AirSurface().trigger(native_trigger(text, tier, pr_author, focus, repo, repo_tags, bot_login))


def repository(r: dict) -> dict:
    """The `repository` input of create_automation from a repository of the compiled config."""
    url = r["url"].rstrip("/")
    return {"fullName": definition.full_name(url), "cloneUrl": url + ".git", "browseUrl": url,
            "provider": repo_ref.provider(url)}


INSTALLED_FACTORY = (" Run the installed `factory` command (`command -v factory`); never `uv run`, `python` or a path "
                     "into the engine checkout.")


def team_is_project(team: dict, config: dict) -> bool:
    """True when the team repository is also a descriptor project repository (ADR-0019)."""
    return bool(config.get("team_repository")) and any(
        repository(r)["fullName"] == repository(team)["fullName"] for r in config["repositories"])


def check_fixture_drift(config: dict, team: Path | None = None) -> int:
    """Fail before contacting Air when this engine's Slop fixture differs from its deployed team."""
    if not SLOP_FIXTURE.is_dir():
        return 0
    team = Path(team or config_mod.team_root())  # ADR-0021: the fixture is a copy of the team's files
    fixture = yaml.safe_load((SLOP_FIXTURE / "factory.yaml").read_text()) or {}
    if not (team / "factory.yaml").is_file() or \
            (yaml.safe_load((team / "factory.yaml").read_text()) or {}).get("name") != fixture.get("name"):
        return 0
    drift = [p.relative_to(SLOP_FIXTURE).as_posix() for p in sorted(SLOP_FIXTURE.rglob("*"))
             if p.is_file() and p.name != "SOURCE" and
             (not (team / p.relative_to(SLOP_FIXTURE)).is_file() or
              (team / p.relative_to(SLOP_FIXTURE)).read_bytes() != p.read_bytes())]
    for item in drift:
        print(f"fixture drift: {item}", file=sys.stderr)
    return 1 if drift else 0


def other_projects(main_repository: dict, team: dict, config: dict) -> list[dict]:
    """The descriptor's repositories other than the automation's main one, in order.

    The team repository is left out, unless it is a project repository (ADR-0019): then it is one project checkout."""
    skip = {main_repository["fullName"]} | (set() if team_is_project(team, config) else {repository(team)["fullName"]})
    return [r for r in config["repositories"] if repository(r)["fullName"] not in skip]


def additional_repositories(main_repository: dict, team: dict, config: dict) -> list[dict]:
    """Air's extra checkouts (ADR-0017): the other project repositories, then the read-only team repository
    unless it is itself a project repository (ADR-0019)."""
    projects = [{"repository": repository(r), "branch": r["default_branch"]}
                for r in other_projects(main_repository, team, config)]
    return projects if team_is_project(team, config) else projects + [{"repository": repository(team), "branch": "main"}]


def checkout_instructions(main_repository: dict | None, config: dict, tracker_repository: str | None = None) -> str:
    primary = next(r for r in config["repositories"] if r.get("role") == "primary")
    team = {"url": config.get("team_repository") or primary["url"]}
    if not main_repository:
        return ""
    if main_repository["fullName"] == repository(team)["fullName"]:
        # Air's gh picks its token from the working directory's origin: the tracker's checkout reaches the tracker.
        tracker = tracker_repository or (config.get("tracker") or {}).get("repository") or repository(primary)["fullName"]
        if tracker == main_repository["fullName"]:
            return ""
        return (f"## Working directory\n\nRun every command from `/workspaces/{tracker.rsplit('/', 1)[-1]}`: "
                "GitHub access there reaches the tracker. This automation's own checkout is the team repository.\n\n")
    project = main_repository["fullName"].rsplit("/", 1)[-1]
    home = repository(team)["fullName"].rsplit("/", 1)[-1]
    # Air runs only the main checkout's .air/cloud/startup.sh: the team's (engine, `factory setup`) runs here (#1315)
    boot = (f"First, when `factory` is not on PATH or `$HOME/factory-team` is missing, run "
            f"`cd /workspaces/{home} && sh .air/cloud/startup.sh` once: "
            "Air ran only this project's startup script. Put `$HOME/.local/bin` on PATH in every command "
            "(`export PATH=\"$HOME/.local/bin:$PATH\"`).\n\n")
    others = ", ".join(f"`/workspaces/{repository(r)['fullName'].rsplit('/', 1)[-1]}`"
                       for r in other_projects(main_repository, team, config))
    if team_is_project(team, config):
        name = repository(team)["fullName"].rsplit("/", 1)[-1]
        tail = (f"`/workspaces/{name}` is the team repository and a project repository: change it like any other. "
                "The factory reads its roles and skills from `$HOME/factory-team`, never from that checkout.\n\n")
    else:
        tail = "The factory repository is checked out beside it and is read-only.\n\n"
    return (f"## Project checkout\n\n{boot}Before running project commands, `cd /workspaces/{project}`. "
            + (f"The other project repositories are checked out beside it: {others}. " if others else "")
            + tail)


def node_repository_prefix(main_repository: dict | None, config: dict) -> str:
    """Select this ticket repository when a copied automation starts a factory command."""
    if not main_repository:
        return ""
    tracker = (config.get("tracker") or {}).get("repository")
    tickets = (config.get("tracker") or {}).get("repositories") or ([tracker] if tracker else [])
    repo = main_repository["fullName"]
    return f"FACTORY_NODE_REPO={repo} " if repo != tracker and repo in tickets else ""


def skill_lines(role: str) -> str:
    """One line per skill of the role: its name, its front-matter description and its file."""
    skills = config_mod.resolve(f"roles/{role}/skills.txt")
    lines = []
    for skill in skills.read_text().split() if skills.exists() else []:
        path = config_mod.resolve(f"skills/{skill}/SKILL.md")
        text = path.read_text()
        meta = yaml.safe_load(text.split("---")[1]) if text.startswith("---") else {}
        desc = " ".join(str(meta.get("description", "")).split())
        shown = path.relative_to(config_mod.team_root()).as_posix()
        lines.append(f"- {skill}: {desc} (file: `{shown}`)")
    return "\n".join(lines)


def this_step(node: dict, focus: str | None) -> str:
    outcomes = "\n".join(f"- `{o}`: {OUTCOME_WORDS.get(o, o.replace('-', ' '))}"
                         for o, v in node["outcomes"].items() if (v or {}).get("enabled") is not False)
    return f"Woken by: {flow_triggers(node)}.\n\nOutcomes:\n{outcomes}"


def begin_arg(node: str, n: dict) -> str:
    """The number a node begins with; a scheduled routine has no ticket or PR, so it takes none."""
    chained = [t for t in n["triggers"] if str(t).startswith("chain ")]
    if chained and not [t for t in n["triggers"] if str(t) != "manual" and not str(t).startswith(("chain ", "schedule ", "webhook "))]:
        # ADR-0030: a chained run has no issue or PR in its event; the previous run's pushed branch carries the number
        return "--branch <the branch the run that woke this one pushed>"
    if all(str(t).startswith("schedule ") for t in n["triggers"]):
        return ""
    if any(str(t).startswith("webhook ") for t in n["triggers"]):
        return "--issue <the `issue` field of the trigger payload>"
    events = [str(t) for t in n["triggers"] if str(t) != "manual" and not str(t).startswith("schedule ")]
    numberless = [t.startswith(NUMBERLESS_EVENTS) for t in events]  # a push or a branch CI run has no ticket or PR
    if events and all(numberless):
        return ""
    if node in PR_TRIGGERED_NODES:
        return "--pr <the pull request number>"
    on_pr = [t.startswith(("pull_request", "issue_comment", "workflow_run", "check_suite")) for t in events]
    if events and all(on_pr):  # ADR-0021: what wakes the node says what it begins with, not its name
        return "--pr <the pull request number>"
    if any(on_pr):
        return ("--pr <the pull request number> when a pull request woke this run, else "
                "--issue <the issue number>")
    return "--issue <the issue number>"


def ticket_arg(arg: str, main_repository: dict | None, config: dict) -> str:
    """`arg` with the YouTrack ticket id instead of the issue number when the main repository's tickets live in
    YouTrack: its gate owns only `<project>-<n>` ids (#1317)."""
    if not main_repository or main_repository["fullName"].lower() not in youtrack_repositories(config):
        return arg
    project = (config.get("tracker") or {}).get("project") or "ABC"
    return arg.replace("--issue <the issue number>", f"--issue <the YouTrack ticket id, such as {project}-123, never the number alone>")


def mcp_connectors(n: dict, config: dict, focus: str | None) -> list[str]:
    """The Air MCP connectors of an automation: its node's list, else its mode's, else its role's, else none."""
    role = (config["roles"].get(n["role"]) or {}) if isinstance(config["roles"], dict) else {}
    mode = ((role.get("modes") or {}).get(focus) or {}) if focus else {}
    for source in (n, mode, role):
        if source.get("mcp") is not None:
            return list(source["mcp"])
    return []


def agent_prompt(name: str, n: dict, config: dict, aname: str, focus: str | None,
                 main_repository: dict | None = None, tier: str | None = None,
                 tracker_repository: str | None = None, payload: str | None = None,
                 ticket: str | None = None) -> str:
    """The prompt of one run. `payload` is the run's event file and `ticket` its ticket (a local run): a local run
    starts from that file, so the agent never has to guess the ticket from `.factory/begin.json` (a shared
    checkout keeps the last run's copy there)."""
    role = n["role"]
    servers = mcp_connectors(n, config, focus)
    who = f"You are the {role} of {project_name(config)}" + (f" ({focus} focus)" if focus else "") + "."
    checkout = checkout_instructions(main_repository, config, tracker_repository)
    import definition
    if definition.present(config_mod.team_root()):  # ADR-0021: the node's role body, rendered with its settings
        defn = definition.load(config_mod.team_root())
        agent = (defn["factory"].get("agents") or {}).get(((defn["workflow"].get("nodes") or {}).get(name) or {}).get("agent")) or {}
        if agent.get("run"):  # ADR-0021: a step with no judgement: the agent only runs the engine command
            prefix = node_repository_prefix(main_repository, config)
            repository_hint = (" The PR lookup uses this run's writable repository from `FACTORY_ENV_REPOSITORY`."
                               if agent["run"] == "decide" else "")
            return (f"{who}\n\n{checkout}Run `{prefix}factory {agent['run']} --node {name} {ticket_arg(begin_arg(name, n), main_repository, config)}` once, in the "
                    "foreground, and wait until it exits. Copy only that one number." + repository_hint + " It applies "
                    "the outcome itself: do not run `factory begin` or `factory end`, and change nothing yourself. "
                    "Report its JSON output." + INSTALLED_FACTORY)
        text = definition.render(defn, name, (main_repository or {}).get("fullName")).strip()
        skills = definition.skill_lines(defn, role)
        servers = [f"{k} (Air connector {e['connector']})" if "connector" in e else f"{k} (custom, from .mcp.json)"
                   for k, e in definition.mcp(defn, name).items()]
    else:
        text = "\n\n".join(config_mod.resolve(f).read_text().strip() for f in (f"roles/{role}/role.md", "roles/_common.md"))
        skills = skill_lines(role)
    mcp = ("## Your MCP servers\n\n" + "\n".join(f"- {c}" for c in servers) + "\n\n") if servers else ""
    arg = ticket_arg(begin_arg(name, n), main_repository, config)
    arg = f" {arg}" if arg else ""
    command_prefix = node_repository_prefix(main_repository, config)
    copy_hint = ("" if not arg else
                 " Copy only that branch name; never write the payload or any JSON." if "--branch" in arg else
                 " Copy only that one number; never write the payload or any JSON.")
    if payload:  # a local run: the loop hands the agent its own event file
        source = f"the ticket ({ticket})" if ticket else "the ticket"
        arg = f" {payload}"
        started = (f"1. Run `{command_prefix}factory begin {aname}{arg}`. That file is this run's event, the only source "
                   f"of {source}; never take the ticket from `.factory/begin.json` or another run's files. It prints the "
                   "facts and the branch or PR head. If it exits 10 the node must not act: report the reason and stop.\n")
    else:
        started = (f"1. Run `{command_prefix}factory begin {aname}{arg}`.{copy_hint} "
                   "It prints the ticket, the facts and the branch or PR head. "
                   "If it exits 10 the node must not act: report the reason and stop.\n")
    return (f"{who}\n\n{checkout}{text}\n\n## Your skills\n\n{skills}\n\n{mcp}## This step\n\n{this_step(n, focus)}\n\n"
            "## How you start and finish\n\n"
            + started +
            "2. Do the role's work. As the last thing you do, report one outcome above with `factory end <outcome>` "
            "and the data it needs, as the `factory-step` skill describes.")


def variants(name: str, n: dict, roles: dict, agent: dict | None = None) -> list[tuple[str, str | None, str, str | None]]:
    """(automation suffix, tier of the node, model tier, focus) per tier or focus of the node; the node's agent, when
    given, replaces its role's tiers."""
    role = agent or roles.get(n["role"], {})
    if n.get("tiers"):
        return [(f"{name}-{t}", t, t, None) for t in n["tiers"]]
    if n.get("focuses"):
        return [(f"{name}-{f}", None, role["modes"][f]["tier"], f) for f in n["focuses"]]
    return [(name, None, n.get("tier") or role.get("tier") or "cheap", None)]


def scope_filter(trig: dict, block: dict) -> dict:
    """An EVENT trigger of a project environment (#1069), narrowed to its scope where Air can filter on it: a YouTrack
    event also matches the scope field's value. A GitHub event has no filter on a label the issue already carries
    (`label` is the label the event adds), so the gate's scope check leaves another project's ticket alone."""
    for fn in plugins.registry({"tracker": block}).hook("deploy.scope_filter"):
        trig = fn(trig, block)
    return trig


def team_definition() -> dict | None:
    """The team's definition (ADR-0021), else None (a team with no factory.yaml and workflow.yaml)."""
    return definition.load(config_mod.team_root()) if definition.present(config_mod.team_root()) else None


def compile_automation(automation: str, nodes: dict, config: dict) -> dict:
    """The node, gate options and spec of one automation (`review-behaviour`, `fix-mid`) from the node graph."""
    roles, agents = config["roles"], agents_of(nodes, config)
    for name, n in nodes["nodes"].items():
        if n.get("enabled") is False or n["role"] in ("human", "script"):
            continue
        for aname, tier_arg, tier, focus in variants(name, n, roles, agents.get(name)):
            if aname == automation:
                return {"node": name, "focus": focus, "tier": tier_arg or (tier if focus else None),
                        "spec": node_spec(name, n, config, tier_arg or tier, focus, nodes)}
    raise KeyError(f"unknown automation: {automation}")


def tracker_schema(nodes: dict, config: dict, repositories=()) -> TrackerSchema:
    """The labels the trackers and code hosts must carry: the core's `labels()` and `label_specs()`, plus what the
    selected plugins' `deploy.schema` hooks add ({label: spec})."""
    names, specs = labels(nodes, config), label_specs(nodes, config)
    extra = {k: v for hook in plugins.registry(config).hook("deploy.schema") for k, v in hook(nodes, config).items()}
    if extra:
        names = sorted({*names, *extra})
        specs = {**{k: v for k, v in extra.items() if v}, **specs}
    return TrackerSchema(tuple(names), tuple(repositories), specs, tuple(owned_label_prefixes(config)))


def sync_wake_files(config: dict, run, apply: bool) -> int:
    """Hook `deploy.files`: each selected code host installs (or removes) the files that wake a node in its project
    repositories (github: the comment wake workflow and its script while the comments plugin is on, ADR-0025)."""
    for hook in plugins.registry(config).hook("deploy.files"):
        if code := hook(config, run, apply):
            return code
    return 0


COMPLEXITY_DESCRIPTION = "Size grade set by intake; chooses the developer tier"


def owned_label_prefixes(config: dict) -> list[str]:
    """The label namespaces the deploy may remove from: the stage namespace (`factory:`) and the risk and complexity groups."""
    t = config.get("tracker") or {}
    ready = (t.get("stages") or {}).get("ready") or vocab.stage("ready")
    risks = (t.get("risk_labels") or {"low": "risk:low", "high": "risk:high"}).values()
    return sorted({t.get("label_prefix") or ready.partition(":")[0] + ":", "complexity:", *(r.partition(":")[0] + ":" for r in risks)})


def label_specs(nodes: dict, config: dict) -> dict:
    """{label: {color[, description]}} the repositories should carry. A label's color comes from its role (stage name
    or stage kind, risk, CI fact, group) in `labels.colors` of the config, then `labels.overrides`; a label with no
    mapped color has no entry and gets a random one when created. Every label of `labels()` that has no other role is a
    command."""
    t, c = config.get("tracker") or {}, config.get("labels") or {}
    colors, kinds = c.get("colors") or {}, t.get("stage_kinds") or {}
    group, out = colors.get("groups") or {}, {}

    def put(label, color):
        if label and color:
            out.setdefault(label, {"color": color})
    for key, label in (t.get("stages") or {}).items():
        put(label, (colors.get("stages") or {}).get(key) or (colors.get("stage_kinds") or {}).get(kinds.get(key)))
    for key, label in (t.get("risk_labels") or {"low": "risk:low", "high": "risk:high"}).items():
        put(label, (colors.get("risk") or {}).get(key))
    for key, label in (t.get("pr_fact_labels") or {}).items():
        put(label, (colors.get("pr_facts") or {}).get(key))
    put(t.get("needs_human_label"), group.get("needs-human"))
    put(t.get("map_label"), group.get("map"))
    for size in ("small", "medium", "large"):
        out[f"complexity:{size}"] = {**({"color": group["complexity"]} if group.get("complexity") else {}),
                                     "description": COMPLEXITY_DESCRIPTION}
    for label in [*labels(nodes, config), t.get("review_trigger"), t.get("hold_label")]:
        put(label, group.get("command"))
    for label, color in (c.get("overrides") or {}).items():
        out[label] = {**out.get(label, {}), "color": str(color).lower()}
    return out


def github_homes(config: dict) -> list[str]:
    """The repositories that hold tickets on their own GitHub issues: the top tracker's `repositories`, then each
    GitHub Issues `ticket_places` entry (#1325: a home under a YouTrack top tracker is a place of its own)."""
    t = config.get("tracker") or {}
    places = [p["repository"] for p in config.get("ticket_places") or []
              if scopes_mod.adapter(p.get("tracker") or {}) == "github-issues"]
    return list(dict.fromkeys([*(definition.full_name(r) for r in t.get("repositories") or []), *places]))


def youtrack_repositories(config: dict) -> set[str]:
    """The lowercase full names of the repositories whose tickets live in YouTrack: every repository with a YouTrack
    top-level tracker except the GitHub homes (`tracker.repositories`), and each `ticket_places` entry with a YouTrack tracker."""
    t = config.get("tracker") or {}
    homes = {r.lower() for r in github_homes(config)}
    out = {definition.full_name(p["repository"]).lower() for p in config.get("ticket_places") or []
           if scopes_mod.adapter(scopes_mod.merged(config, p.get("tracker") or {})) == "youtrack"}
    if t.get("adapter") == "youtrack":
        out |= {core_name for r in config.get("repositories") or [] if (core_name := repository(r)["fullName"].lower()) not in homes}
    return out


def pr_side_labels(config: dict) -> set[str]:
    """The labels that stay on the pull request: `pr_label` command stores, the PR fact labels and the review trigger."""
    t = config.get("tracker") or {}
    out = {c["store"]["pr_label"] for c in (config.get("commands") or {}).values() if "pr_label" in c.get("store", {})}
    out |= set((t.get("pr_fact_labels") or {}).values()) | {vocab.ci("ci-green"), vocab.ci("ci-red")}
    return {x for x in (*out, t.get("review_trigger")) if x}


def attribute_labels(config: dict) -> list[str]:
    """The labels the gate writes on a ticket besides its stage and commands: risk, complexity, lesson."""
    t = config.get("tracker") or {}
    risks = (t.get("risk_labels") or {"low": "risk:low", "high": "risk:high"}).values()
    return sorted({*risks, vocab.lesson(), *(f"complexity:{c}" for c in ("small", "medium", "large"))})


def env_checkout(config: dict, env_def: dict) -> dict | None:
    """The repository Air checks out for an environment of the node graph, and so its FACTORY_ENV_REPOSITORY (a copy
    in another repository runs in that repository's variant instead): its `repository` (`team`: the team
    repository), else the primary repository; None without either."""
    primary = next((r for r in config.get("repositories") or [] if r.get("role") == "primary"), None)
    repos = {r.get("name"): r for r in config.get("repositories") or []}
    if primary:
        repos["team"] = {"name": "team", "url": config.get("team_repository") or primary["url"]}
    return repos.get(env_def.get("repository")) or primary


def doctor_repositories(nodes: dict, config: dict, defn: dict | None) -> list[str]:
    """Every repository the doctor files GitHub issues in, without this process's environment (#1612): per
    environment, `doctor.ticket_repository` with each repository Air may check it out in (its `env_checkout`, and its
    writable repositories for the copies in another repository), plus the fallback of a run with no environment."""
    import doctor
    out = [doctor.ticket_repository(config, "", defn)]
    envs = {**dict.fromkeys((defn or {}).get("factory", {}).get("environments") or {}, {}),
            **(nodes.get("environments") or {})}
    for env, d in envs.items():
        checkout = env_checkout(config, d or {})
        owns = [*([definition.full_name(checkout["url"])] if checkout else []),
                *(r["repo"] for r in (definition.repositories(defn, env) if defn else []) if r["write"])]
        out += [doctor.ticket_repository(config, env, defn, own) for own in dict.fromkeys(owns)]
    return list(dict.fromkeys(out))


def label_plan(nodes: dict, config: dict, tickets=(), defn=None) -> dict[str, list[str]]:
    """{repository: [labels]} for a definition with `tracker.repositories` (ADR-0024). Every ticket repository (those,
    then `tickets`) gets the tracker schema's labels and the hold and review-trigger labels; the tracker (the first one)
    also gets the map label. A project repository that holds no tickets maps to `[]`, so `reconcile_labels` removes
    the factory-owned labels it still has."""
    t = config.get("tracker") or {}
    tickets = list(dict.fromkeys([*github_homes(config), *tickets]))
    # The doctor files GitHub issues even when the factory's main tracker is not GitHub Issues.
    doctor_repos = []
    has_doctor_repository = t.get("repository") or config_mod.vcs(config).get("repository")
    if t.get("adapter") not in (None, "github-issues") and has_doctor_repository:
        doctor_repos = doctor_repositories(nodes, config, team_definition() if defn is None else defn)
    common = sorted({*tracker_schema(nodes, config).labels,
                     *(x for x in (t.get("hold_label"), t.get("review_trigger")) if x)})
    yt, pr_side = youtrack_repositories(config), pr_side_labels(config)
    out = {r: [x for x in common if x in pr_side] if r.lower() in yt else
           [*common, *([t["map_label"]] if i == 0 and t.get("map_label") else [])] for i, r in enumerate(tickets)}
    for r in config.get("repositories") or []:  # labels are GitHub's: `gh` cannot reach another host (#1631)
        if repository(r)["provider"] == "github":
            out.setdefault(repository(r)["fullName"], [])
    risks = (t.get("risk_labels") or {"low": "risk:low", "high": "risk:high"}).values()
    triage = (t.get("stages") or {}).get("triage") or vocab.stage("triage")
    for doctor_repo in doctor_repos:  # its tickets and its `write:label` probe need them, also in a YouTrack repository
        key = next((r for r in out if r.lower() == doctor_repo.lower()), None) or doctor_repo
        out[key] = sorted({*out.get(key, []), triage, *risks})
    return {r: sorted(set(ls)) for r, ls in out.items()}


def reconcile_labels(plan: dict, run=None, config=None) -> list[tuple]:
    """(action, repository, label, changed fields) per required label to create or update, and per factory-owned
    label no longer required to remove, from the selected plugins' `deploy.labels` hooks (github: each repository of
    the plan's `label_plan`, independently)."""
    schema = TrackerSchema.from_plan(plan)
    return [c for hook in plugins.registry(config).hook("deploy.labels") for c in hook(schema, run)]


def provision_labels(plan: dict, changes: list, apply: str, run=None, config=None) -> None:
    """Write label `changes` through the `deploy.provision` hooks: `apply` is `write` (create, update) or `remove`."""
    schema = TrackerSchema.from_plan(plan)
    for hook in plugins.registry(config).hook("deploy.provision"):
        for line in hook(schema, changes, apply, run):
            print(line)


def labels(nodes: dict, config: dict) -> list[str]:
    """Every label the gate may write or a trigger filters on: stage labels, risk and complexity labels, and
    the command labels of the config with `<tier>` expanded over every tier (a missing label makes
    `gh issue edit --add-label` fail, so the deploy creates them first)."""
    t = config.get("tracker") or {}
    out = set((t.get("stages") or {}).values()) | set((t.get("risk_labels") or {"low": "risk:low", "high": "risk:high"}).values())
    out.add(vocab.needs_human())
    out.add(vocab.lesson())  # ADR-0021: a ticket with uncollected lessons
    # ADR-0023: scripts/comment-wake-label.sh adds it; the comment node removes it. Kept while the comments module is
    # off (ADR-0025): a wake workflow an earlier deploy installed still adds it, and fails once the label is gone.
    out.add(vocab.comment())
    out |= {vocab.ci("ci-green"), vocab.ci("ci-red")}  # ci-sync writes them from the head checks (#1207)
    out |= {f"complexity:{c}" for c in ("small", "medium", "large")}
    facts = t.get("pr_fact_labels") or {}  # the labels the config's state and command stores name (ADR-0016)
    found = [s["store"].get("label") or s["store"].get("tag") or facts.get(s["store"].get("pr")) for s in config["states"].values()]
    found += [c["store"].get("label") or c["store"].get("tag") or c["store"].get("pr_label") for c in (config.get("commands") or {}).values()]
    found = [x for x in found if x]
    for x in found:
        if "<tier>" in x:
            out |= {x.replace("<tier>", tier) for tier in ("cheap", "mid", "strong")}
        elif "<" not in x:  # a `<focus>` label has no focus to expand over
            out.add(x)
    return sorted(out)


def surface_name(config: dict) -> str | None:
    """The surface the team deploys to (ADR-0026): `surface:`, else `air` when `targets.air` is set, else None."""
    sel = surfaces.types(config)
    return sel[0] if sel else None


def _matching_team_definition(config: dict) -> dict | None:
    defn = team_definition()
    if defn is None or not definition.adopted(defn):
        return None
    defn_envs = set((defn["factory"].get("environments") or {}).keys())
    cfg_envs = set((config.get("environments") or {}).keys())
    if not defn_envs or cfg_envs != defn_envs:
        return None
    return defn


def output_errors(nodes: dict, config: dict) -> list[str]:
    """Validate the compiled node graph against the serving surface(s) and environment systems:
    `deploy.errors` hooks, `surfaces.errors`, per-node serving surface checks (`environment_errors`,
    `unsupported-output`, `unsupported-trigger`), and per-node environment effect checks (`unsupported-effect`).
    Unused alternative surfaces are not checked; no serving surface skips surface checks."""
    errs = [e for hook in plugins.registry(config).hook("deploy.errors") for e in hook(nodes, config)]
    errs += surfaces.errors(config, nodes)
    defn = _matching_team_definition(config)
    if surfaces.selected(config):
        errs += _surface_errors(nodes, config, defn)
    errs += effect_errors(nodes, config, defn)
    return errs


def _unsupported_trigger_reason(native: dict | None, stype: str) -> str:
    if native is None:
        return f"trigger could not be resolved for surface {stype}"
    source, event_type = native.get("source"), native.get("type")
    filters = native.get("filters") or {}
    if source == "factory" and event_type == "after":
        return f"chain (`after`) triggers are not supported by surface {stype}"
    if source == "webhook":
        return f"webhook triggers are not supported by surface {stype}"
    if source == "schedule":
        return f"schedule trigger is not supported by surface {stype}"
    if filters and source == "github" and event_type in (
            "issues.labeled", "pull_request.labeled", "pull_request.merged", "pull_request.synchronize", "issues.closed"):
        extra = sorted(k for k in filters if not (event_type in ("issues.labeled", "pull_request.labeled") and k == "label"))
        if extra:
            return f"filters {', '.join(extra)} are not supported by surface {stype}"
    return f"{source} event {event_type} is not supported by surface {stype}"


def _node_trigger_targets(k: str, n: dict, defn: dict | None) -> list[tuple]:
    """[(env, event_fn, contract_filters, ci_workflow)] for validating node `k`'s triggers."""
    if defn is not None and definition.adopted(defn) and k in (defn["workflow"].get("nodes") or {}):
        found = definition.copies(defn, k)
        if found:
            out = []
            for c in found:
                contract = definition.contract(defn, "tracker", c["tracker"]) if c["tracker"] else None
                ev_fn = contract.event if contract and hasattr(contract, "event") else None
                c_filters = contract.filters(c["tracker"]) if contract and hasattr(contract, "filters") else {}
                ci = definition.ci_block(((defn["factory"].get("environments") or {}).get(c["env"]) or {}).get("ci"))
                out.append((c["env"], ev_fn, c_filters, ci.get("workflow")))
            return out
        return [(e, None, {}, None) for e in definition.node_environments(defn, k) or [n.get("env") or "default"]]
    return [(n.get("env") or "default", None, {}, None)]


def _surface_errors(nodes: dict, config: dict, defn: dict | None) -> list[str]:
    sel = surfaces.selected(config)
    inst = surfaces.instances(config)
    use = tuple(("surface", (inst.get(s) or {"type": s})["type"]) for s in sel)
    registry = plugins.registry(config, use=use)
    errs, serving, seen_types = [], [], set()
    for sname in sel:
        cfg_i = inst.get(sname) or {"type": sname}
        stype = cfg_i["type"]
        cls = registry.impl("surface", stype)
        if cls is None:
            errs.append(plugins.impl_error(config, "surface", stype, "surface"))
            continue
        surf = cls()
        serving.append((sname, stype, cfg_i, surf))
        if stype not in seen_types:
            seen_types.add(stype)
            if hasattr(surf, "environment_errors") and defn is not None and definition.adopted(defn):
                errs += surf.environment_errors(defn)
    scheds = nodes.get("schedules") or {}
    bot = ((config.get("targets") or {}).get("air") or {}).get("bot_login")
    repo_tags = tuple(tag for hook in plugins.registry(config).hook("deploy.repo_tags") for tag in hook(config))
    for k, n in (nodes.get("nodes") or {}).items():
        if n.get("enabled") is False or n.get("role") == "human":
            continue
        node_surfaces = [(sname, stype, surf) for sname, stype, cfg_i, surf in serving if surfaces.serves(cfg_i, k)]
        if not node_surfaces:
            continue
        targets = _node_trigger_targets(k, n, defn) if n.get("triggers") else []
        tier_arg = (n.get("tiers") or [None])[0]
        focus = (n.get("focuses") or [None])[0]
        for _, stype, surf in node_surfaces:
            supported = surf.outputs()
            if n.get("output") and n["output"] not in supported:
                errs.append(f"unsupported-output: nodes.{k}: output {n['output']!r} is not supported by surface {stype} "
                            f"(supported: {', '.join(sorted(supported))})")
            for env, ev_fn, c_filters, c_ci in targets:
                for t in n.get("triggers") or []:
                    if str(t) == "manual":
                        continue
                    resolved = t
                    if not str(t).startswith(("schedule ", "webhook ")):
                        if ev_fn:
                            resolved = ev_fn(resolved)
                        if str(resolved).startswith("workflow_run ") and c_ci:
                            resolved = f"workflow_run {c_ci}"
                    native = native_trigger(resolved, tier_arg, None, focus, None, repo_tags, bot, schedules=scheds)
                    if native is not None and c_filters:
                        more = c_filters.get(native.get("source")) or {}
                        if more:
                            native = {**native, "filters": {**native.get("filters", {}), **more}}
                    if native is None or surf.trigger(native) is None:
                        msg = (f"unsupported-trigger: nodes.{k} env {env}: {resolved} on {stype}: "
                               f"{_unsupported_trigger_reason(native, stype)}")
                        if msg not in errs:
                            errs.append(msg)
    return errs


def _node_effect_targets(k: str, n: dict, config: dict, defn: dict | None) -> list[tuple]:
    """Unique (env, tracker_adapter, vcs_adapter) tuples for checking node `k`'s outcome effects."""
    out = []
    if defn is not None and definition.adopted(defn) and k in (defn["workflow"].get("nodes") or {}):
        found = definition.copies(defn, k)
        if found:
            for c in found:
                env = c["env"]
                if c["tracker"] is not None or c["vcs"] is not None:
                    t_adapter = c["tracker"].get("adapter") if c["tracker"] else None
                    v_adapter = c["vcs"].get("adapter") if c["vcs"] else "github"
                else:
                    env_repos = definition.repositories(defn, env)
                    r0 = (next((r for r in env_repos if r["write"]), None)
                          or next((r for r in env_repos if r["tracker"]), None)
                          or (env_repos[0] if env_repos else None))
                    t_adapter = (r0["tracker"] or {}).get("adapter") if r0 and r0["tracker"] else None
                    v_adapter = (r0["vcs"] or {}).get("adapter") if r0 and r0["vcs"] else "github"
                if (env, t_adapter, v_adapter) not in out:
                    out.append((env, t_adapter, v_adapter))
            return out
        envs = definition.node_environments(defn, k) or [definition.default_environment(defn) or "default"]
        for env in envs:
            env_repos = definition.repositories(defn, env) if env in (defn["factory"].get("environments") or {}) else []
            r0 = (next((r for r in env_repos if r["write"]), None)
                  or next((r for r in env_repos if r["tracker"]), None)
                  or (env_repos[0] if env_repos else None))
            t_adapter = (r0["tracker"] or {}).get("adapter") if r0 and r0["tracker"] else scopes_mod.adapter(config.get("tracker"))
            v_adapter = (r0["vcs"] or {}).get("adapter") if r0 and r0["vcs"] else (config_mod.vcs(config, env).get("adapter") or "github")
            if (env, t_adapter, v_adapter) not in out:
                out.append((env, t_adapter, v_adapter))
        return out
    env = n.get("env") or (definition.default_environment(defn) if defn else None) or "default"
    env_cfg = (config.get("environments") or {}).get(env) or {}
    raw_t = env_cfg.get("tracker") if "tracker" in env_cfg else config.get("tracker")
    t_adapter = None if raw_t in ("none", False) else scopes_mod.adapter(raw_t)
    v_adapter = config_mod.vcs(config, env).get("adapter") or "github"
    return [(env, t_adapter, v_adapter)]


def effect_errors(nodes: dict, config: dict, defn: dict | None = None) -> list[str]:
    """Check every outcome effect against the node environment's tracker/vcs `Effect` declarations and enabled
    feature resolvers (`Plugin.effects`). Reports `unsupported-effect: nodes.<name> env <env>: <kind> on <target>: no handler`."""
    registry = plugins.registry(config)
    defn_reg = plugins.registry(defn["factory"]) if defn is not None else None
    feat_triggers = registry.triggers() | (defn_reg.triggers() if defn_reg is not None else set())
    cache, errs = {}, []

    def handlers(t_adapter, v_adapter):
        key = (t_adapter, v_adapter)
        if key in cache:
            return cache[key]
        t_cls = (registry.impl("tracker", t_adapter) or (defn_reg.impl("tracker", t_adapter) if defn_reg else None)) if t_adapter else None
        v_cls = (registry.impl("vcs", v_adapter) or (defn_reg.impl("vcs", v_adapter) if defn_reg else None)) if v_adapter else None
        if t_adapter is None:
            ticket_kinds = set()
        elif t_cls is None:
            ticket_kinds = None  # unknown tracker adapter already reported elsewhere
        else:
            t_declared = list(getattr(t_cls, "effects", ()) or ())
            if getattr(t_cls, "delegates_to_vcs", False) and v_cls is not None:
                t_declared += list(getattr(v_cls, "ticket_effects", ()) or ())
            ticket_kinds = {x.kind for x in t_declared if x.target == "ticket"}
        if v_adapter is None:
            pr_kinds = set()
        elif v_cls is None:
            pr_kinds = None  # unknown vcs adapter already reported elsewhere
        else:
            v_declared = getattr(v_cls, "effects", ()) or ()
            if any(x.target == "pr" for x in v_declared):
                pr_declared = v_declared
            else:
                pr_declared = getattr(v_cls, "pr_effects", ()) or tuple(
                    x for x in (getattr(t_cls, "effects", ()) or ()) if x.target == "pr")
            pr_kinds = {x.kind for x in pr_declared if x.target == "pr"}
        cache[key] = (ticket_kinds, pr_kinds)
        return cache[key]

    for k, n in (nodes.get("nodes") or {}).items():
        if n.get("enabled") is False:
            continue
        node_effects = [e for oc in (n.get("outcomes") or {}).values()
                        for e in (oc or {}).get("effects") or [] if isinstance(e, dict)]
        if not node_effects:
            continue
        for env, t_adapter, v_adapter in _node_effect_targets(k, n, config, defn):
            ticket_kinds, pr_kinds = handlers(t_adapter, v_adapter)
            for e in node_effects:
                kind = next((key for key in e if key not in ("on", "edit")), None)
                if not kind:
                    continue
                on = e.get("on")
                tgt = on if on in feat_triggers else effects_mod.target({"kind": kind, "on": on})
                if registry.effect(kind, tgt) is not None:
                    continue
                if tgt == "ticket":
                    if ticket_kinds is None or kind in ticket_kinds or effects_mod.ANY in ticket_kinds:
                        continue
                elif tgt == "pr":
                    if pr_kinds is None or kind in pr_kinds or effects_mod.ANY in pr_kinds:
                        continue
                msg = f"unsupported-effect: nodes.{k} env {env}: {kind} on {tgt}: no handler"
                if msg not in errs:
                    errs.append(msg)
    return errs


def main(argv: list[str]) -> int:
    """`factory deploy`: the `deploy --target <surface>` command of the surface `--target` names, else of the team's
    (`surface_name`; `air` when the config names none, or cannot be read). `plan` is Air's: only it renders a plan."""
    argv = config_mod.pop_team(argv)
    names = None
    for flag in ("--surface", "--target"):  # `--target` is the deprecated name of `--surface`
        if argv[:1] == [flag] and len(argv) > 1 and (flag == "--surface" or argv[1] in plugins.IMPLIED["surface"]
                                                      or "," in argv[1]):
            names, argv = argv[1].split(","), argv[2:]
            break
    if names is None and argv[:1] in (["plan"], ["--target"]):  # Air's usage names any other target
        names = ["air"]
    if names is None:
        try:
            config = config_mod.load()
        except (Exception, SystemExit):  # the surface's own deploy reports it, as before
            config = {}
        names = surfaces.selected(config) or ["air"]
    if len(names) > 1 or names[0] not in plugins.IMPLIED["surface"]:
        try:
            config = config_mod.load()
        except (Exception, SystemExit):
            config = {}
        errs = surfaces.errors(config, team_nodes(), names)
        for err in errs:
            print(err, file=sys.stderr)
        if errs:
            return 1
        code = 0
        for name in names:
            kind = (surfaces.instances(config).get(name) or {"type": name})["type"]
            code = main_one(kind, name, argv) or code
        return code
    return main_one(names[0], names[0], argv)


def team_nodes():
    try:
        import nodes as nodes_mod
        return nodes_mod.load()
    except (Exception, SystemExit):
        return None


def lifecycle(action: str, argv: list[str]) -> int:
    """`factory start` / `factory stop`: enable/disable Air automations, or start/stop local surface loops."""
    argv = config_mod.pop_team(list(argv))
    names = None
    for flag in ("--surface", "--target"):
        if flag in argv:
            i = argv.index(flag)
            if i + 1 >= len(argv):
                print(f"{action}: {flag} needs a surface name", file=sys.stderr)
                return 2
            names = argv[i + 1].split(",")
            argv = argv[:i] + argv[i + 2:]
            break
    try:
        config = config_mod.load()
    except (Exception, SystemExit):
        config = {}
    if names is None:
        names = surfaces.selected(config) or ["air"]
    errs = surfaces.errors(config, team_nodes(), names)
    for err in errs:
        print(err, file=sys.stderr)
    if errs:
        return 1
    code = 0
    inst = surfaces.instances(config)
    for name in names:
        kind = (inst.get(name) or {"type": name})["type"]
        surface_argv = ["--surface", name, *argv] if name != kind else list(argv)
        command = plugins.registry({}, use=(("surface", kind),)).command(f"{action} --surface {kind}")
        if command is None:
            print(f"{action}: surface {kind} does not support `{action}`", file=sys.stderr)
            return 2
        code = command(surface_argv) or code
    return code


def main_one(surface, name, argv):
    """Deploy surface instance `name` of plugin type `surface`; a local instance other than `local` gets `--surface`."""
    if surface == "local" and name != "local":
        argv = ["--surface", name, *argv]
    command = plugins.registry({}, use=(("surface", surface),)).command(f"deploy --target {surface}")
    if command is None:
        print(f"deploy: no plugin deploys surface {surface}", file=sys.stderr)
        print(__doc__)
        return 2
    return command(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
