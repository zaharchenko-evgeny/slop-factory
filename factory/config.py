"""The one config loader (ADR-0015): engine defaults overridden by the team definition (ADR-0021).

ENGINE_ROOT holds the engine and its template; TEAM_ROOT holds all runtime roles, skills, and project configuration.
"""
import inspect
import os
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

import plugins

DEFAULTS = "engine/defaults.yaml"
NODES = "engine/nodes.yaml"
_HERE = Path(__file__).resolve().parents[1]


def _find_engine():
    """FACTORY_ENGINE, else this checkout, else the assets an installed tool ships under its prefix."""
    if os.environ.get("FACTORY_ENGINE"):
        return Path(os.environ["FACTORY_ENGINE"])
    if (_HERE / DEFAULTS).exists():
        return _HERE
    installed = Path(sys.prefix) / "share/factory-engine"
    if installed.exists():
        return installed
    try:  # an overlay install (`uv run --with <wheel>`): the data files sit beside the package, not under sys.prefix
        from importlib import metadata
        hit = next((f for f in metadata.files("slop-factory") or [] if str(f).endswith("share/factory-engine/" + DEFAULTS)), None)
        if hit:
            return Path(hit.locate()).resolve().parents[len(Path(DEFAULTS).parts) - 1]
    except metadata.PackageNotFoundError:
        pass
    return _HERE


ENGINE_ROOT = _find_engine()
_team = None


def set_team(path):
    global _team
    _team = Path(path).resolve() if path else None


def team_root():
    if _team:
        return _team
    if os.environ.get("FACTORY_TEAM"):
        return Path(os.environ["FACTORY_TEAM"]).resolve()
    home = Path.home() / "factory-team"  # ADR-0019: never a project checkout, which may be the team repository
    if home.is_dir():
        return home.resolve()
    cwd = Path.cwd()
    if all((cwd / f).is_file() for f in ("factory.yaml", "workflow.yaml")):  # ADR-0021
        return cwd.resolve()
    raise SystemExit("factory: no team repository (set FACTORY_TEAM or run the installed factory)")


def engine_root():
    return ENGINE_ROOT


def resolve(rel):
    """Resolve runtime files only from the team repository."""
    return team_root() / rel


def shown(rel):
    """The resolved path as given to agents: relative to the working directory when inside it."""
    p = resolve(rel)
    try:
        return str(p.relative_to(Path.cwd()))
    except ValueError:
        return str(p)


def pop_team(argv):
    """Apply and strip a `--team DIR` option; returns the remaining arguments."""
    argv = list(argv)
    if "--team" in argv:
        i = argv.index("--team")
        set_team(argv[i + 1] if i + 1 < len(argv) else None)
        del argv[i:i + 2]
    return argv


def merge(defaults, descriptor):
    """The descriptor overrides the defaults key by key, one level deep."""
    out = dict(defaults)
    for k, v in descriptor.items():
        out[k] = {**out[k], **v} if isinstance(out.get(k), dict) and isinstance(v, dict) else v
    return out


def load():
    cfg = _load()
    import tag
    tag.configure(cfg.get("comment_tag"))  # every text the factory writes starts with it (#1366)
    return cfg


def _load():
    root = team_root()
    defaults = yaml.safe_load((engine_root() / "engine/defaults.yaml").read_text()) or {}
    import definition
    if not definition.present(root):
        raise SystemExit(f"factory: no factory definition at {root} (factory.yaml and workflow.yaml, ADR-0021)")
    import surfaces
    cfg = merge(defaults, definition.config(definition.load(root)))
    team_local = root / surfaces.LOCAL_FILE
    if team_local.resolve() != surfaces.LOCAL_FILE.resolve():
        cfg = surfaces.apply_override(cfg, team_local)
    return surfaces.apply_override(cfg)


def owner(cfg=None):
    """The GitHub login a person-wait is assigned to: `owner`, or the v1 descriptor's `notify.github_user`."""
    cfg = load() if cfg is None else cfg
    return cfg.get("owner") or (cfg.get("notify") or {}).get("github_user")


def _vcs_block(value):
    """A `vcs:` value as a block: a mapping as it is, a name as `{adapter: name}`."""
    return {"adapter": value} if isinstance(value, str) else dict(value) if isinstance(value, dict) else {}


def vcs(cfg, env=None):
    """The `vcs:` block that hosts the pull requests (`code_host:` is its old name); {} when neither is set. With
    `env`, environment `env`'s own `vcs:` (#1070) overrides it: unset keys come from the top-level block when the
    adapters match, else only the environment's keys count."""
    top = (cfg or {}).get("vcs") or (cfg or {}).get("code_host") or {}
    envs = (cfg or {}).get("environments")
    own = ((envs.get(env) if isinstance(envs, dict) else None) or {}).get("vcs") if env else None
    if not own or not isinstance(own, (str, dict)):
        return _vcs_block(top) if isinstance(top, str) else top
    top, own = _vcs_block(top), _vcs_block(own)
    if (own.get("adapter") or top.get("adapter") or "github") == (top.get("adapter") or "github"):
        return {**top, **own}
    return own


# The keys of a `tracker:` / `vcs:` block that the engine owns (they survive a switch of adapter); every other key is
# the adapter's setting (`repository`, `scope`, `repository_scopes`, a third-party plugin's own keys).
TRACKER_ENGINE_KEYS = frozenset({
    "adapter", "label_prefix", "factory_tickets", "map_label", "review_trigger", "risk_labels", "docs_impact_label",
    "hold_label", "pr_fact_labels", "needs_human_label", "lesson_label", "comment_label",
    "stages", "stage_kinds", "commands"})  # the compiled config's stages, their kinds and commands (definition.config)
VCS_ENGINE_KEYS = frozenset({"adapter"})


def split_block(block, kind="tracker"):
    """(engine keys, adapter settings) of a `tracker:` (or, with `kind="vcs"`, `vcs:`) block."""
    block = block if isinstance(block, dict) else {}
    engine = TRACKER_ENGINE_KEYS if kind == "tracker" else VCS_ENGINE_KEYS
    return ({k: v for k, v in block.items() if k in engine},
            {k: v for k, v in block.items() if k not in engine})


def carried(block, kind="tracker"):
    """The keys of `block` that stay when a narrower block names another adapter: the engine's, but not `adapter`."""
    return {k: v for k, v in split_block(block, kind)[0].items() if k != "adapter"}


@dataclass(frozen=True)
class Context:
    """What a plugin loader may read besides its settings: the `instance` being built (its name in error lines), the
    environment `copy`, the team `root`, and `secret(name)`. Secrets stay references (`token_env: NAME`) in the
    settings and are looked up here, at run time."""
    instance: str = ""
    copy: dict | None = None
    root: Path | None = None

    def secret(self, name):
        return os.environ.get(name)


def load_plugin_config(plugin, slot, name, raw, ctx, build=True):
    """The implementation `name` of `slot` that `plugin` provides, built from its settings `raw`, or the list of its
    `bad-setting` / `missing-setting` lines. The plugin's own loader (`plugin.loaders[slot][name]`: `fn(raw, ctx)`)
    decides when it declares one; else `raw` maps by name onto the constructor (or dataclass) fields. `build=False`
    (`factory validate`) only binds `raw` to the constructor's signature: the constructor never runs, and an empty list
    is returned when `raw` fits."""
    where = ctx.instance or name
    if not isinstance(raw, dict):
        return [f"bad-setting: {where}: settings are a mapping"]
    if spec := (plugin.loaders.get(slot) or {}).get(name):
        return plugins.load(spec)(raw, ctx)
    spec = (plugin.provides.get(slot) or {}).get(name)
    if not spec:
        return [f"bad-setting: {where}: plugin {plugin.name} provides no {slot} {name}"]
    cls = plugins.load(spec)
    fields = {k: p for k, p in inspect.signature(cls).parameters.items()
              if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)}
    open_ended = any(p.kind == p.VAR_KEYWORD for p in inspect.signature(cls).parameters.values())
    errs = [f"bad-setting: {where}.{k}: {name} has no such setting" for k in raw if k not in fields and not open_ended]
    errs += [f"missing-setting: {where}.{k}: {name} needs it" for k, p in fields.items()
             if p.default is p.empty and k not in raw]
    if errs:
        return errs
    try:
        inspect.signature(cls).bind(**raw)
    except TypeError as e:
        return [f"bad-setting: {where}: {e}"]
    return cls(**raw) if build else []


def _check(schema, value, where, errs, root_schema=None):
    root_schema = schema if root_schema is None else root_schema
    if "$ref" in schema:
        target = root_schema
        for key in schema["$ref"].removeprefix("#/").split("/"):
            target = target[key]
        _check(target, value, where, errs, root_schema)
        return
    t = schema.get("type")
    kinds = {"object": dict, "array": list, "string": str, "boolean": bool, "integer": int, "number": (int, float)}
    if t:
        types = t if isinstance(t, list) else [t]
        valid = any(kind in kinds and isinstance(value, kinds[kind])
                    and (kind == "boolean" or not isinstance(value, bool)) for kind in types)
        if not valid:
            errs.append(f"{where}: must be {' or '.join(types)}")
            return
    if "enum" in schema and value not in schema["enum"]:
        errs.append(f"{where}: {value!r} is not one of {', '.join(schema['enum'])}")
    if "oneOf" in schema:
        matches = 0
        for option in schema["oneOf"]:
            option_errors = []
            _check(option, value, where, option_errors, root_schema)
            matches += not option_errors
        if matches != 1:
            errs.append(f"{where}: must match exactly one schema")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errs.append(f"{where}.{key}: required")
        if "properties" in schema or "additionalProperties" in schema:
            for k, v in value.items():
                if k in schema.get("properties", {}):
                    _check(schema["properties"][k], v, f"{where}.{k}", errs, root_schema)
                else:
                    extra = schema.get("additionalProperties")
                    if extra is False:
                        errs.append(f"unknown-key: {where}.{k}")
                    elif isinstance(extra, dict):
                        _check(extra, v, f"{where}.{k}", errs, root_schema)
    if isinstance(value, list) and "items" in schema:
        for i, v in enumerate(value):
            _check(schema["items"], v, f"{where}[{i}]", errs, root_schema)


def tracker_errors(descriptor, where):
    """Cross-field errors of `tracker` the schema cannot say: the `config.tracker_errors` hook of the plugin of its
    adapter answers (youtrack: `url`, `project` and `vcs.repository`; github-issues: `repository`)."""
    t = descriptor.get("tracker") if isinstance(descriptor, dict) else None
    if not isinstance(t, dict):
        return []
    for fn in plugins.registry(descriptor).hook("config.tracker_errors"):
        if (found := fn(descriptor, t, where)) is not None:
            return found
    return []


def mcp_errors(roles, connectors, nodes):
    """`unknown-mcp-connector` errors: a connector named by a role, a mode or a node and missing from
    `targets.air.mcp_connectors` (`connectors`)."""
    known, errs = set(connectors or []), []
    named = []
    for role, r in (roles or {}).items():
        r = r if isinstance(r, dict) else {}
        named.append((f"roles.{role}", r.get("mcp")))
        named += [(f"roles.{role}.modes.{m}", (v or {}).get("mcp")) for m, v in (r.get("modes") or {}).items()]
    named += [(f"nodes.{n}", (v or {}).get("mcp")) for n, v in ((nodes or {}).get("nodes") or {}).items()]
    for where, names in named:
        errs += [f"unknown-mcp-connector: {where}: {c}" for c in names or [] if c not in known]
    return errs


def validate():
    """Error lines for the team's compiled definition."""
    import project
    return project.validate(team_root())
