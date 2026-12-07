"""Engine plugins (ADR-0026): what a team turns on, and which plugin owns each workflow key.

A plugin is a package that registers its `PLUGIN = Plugin(...)` declaration under the `slop_factory.plugins` entry
point group (the engine's own are `factory_plugins.<name>`, registered in pyproject.toml). Its `__init__.py` holds the
declaration and nothing else: code is named as `"module:function"` strings and imported only when the core calls it.
Discovery reads package metadata and imports nothing. Before any plugin module is imported (declaration or code) its
file is found without importing it and must lie in the engine environment's site-packages or in the tree this core
runs from, never a ticket or pull-request checkout or a `PYTHONPATH` entry (`untrusted-plugin`; ADR-0031). A pull-request
node imports the engine from main's worktree, so it also runs main's plugin code; a plugin that is off costs the core
one import of its declaration.

- `discovered()`: {name: "module:PLUGIN"} of every installed plugin; `trusted(module)`: the origin check.
- `selected(config, use)`: the plugins a config turns on: `plugins:` (alias `modules:`), the systems, surface and agent
  runners it names, the ones a command uses (`use`: `deploy --target local` uses the local surface, a local run its
  agent runner, `chart` the chart tool), and every `requires`, closed.
- `registry(config, use)`: the selection's effects, guards, triggers, outcomes, hooks, implementations and commands
  (cached per selection).
- `owner(key, of)`: the plugin, on or off, that owns a workflow key (two active owners are `plugin-clash`, checked when
  a registry is built; `event_owner(key, preferred)`: events may be declared by several plugins); `refusal(where, key)` is the one message used
  when it is off.
- `implied_names(interface)`: {name: plugin} a plugin's `provides` names and `aliases` turn on (no vendor name is
  written in the core); `event(key)`: the `events` entry of the plugin that owns a workflow key or an event family.
- `errors(config)`: the `plugins:` list checks of `factory validate`.
- `impl_error(config, interface, name, where)`: why no selected plugin provides an implementation (a `vcs:` name).
"""
import importlib
import importlib.metadata
import importlib.util
import sysconfig
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path


@dataclass(frozen=True)
class Plugin:
    name: str
    provides: dict = field(default_factory=dict)  # "tracker"|"vcs"|"surface"|"agent"|"executor"|"notifier"|"log" -> {impl: "mod:Class"}
    commands: dict = field(default_factory=dict)  # cli word -> "mod:function" (argv) -> exit code
    effects: dict = field(default_factory=dict)  # (kind, target) -> "mod:function"; a target in `triggers` is its own
    guards: dict = field(default_factory=dict)  # guard fact -> "mod:function" (value, facts, tracker, ticket) -> bool
    triggers: tuple = ()  # extra trigger / `on:` keys (comments: mention)
    outcomes: tuple = ()  # marker outcomes (comments: ask)
    hooks: dict = field(default_factory=dict)  # hook name -> "mod:function"
    requires: tuple = ()  # plugins turned on with this one
    agent_keys: tuple = ()  # agent settings in factory.yaml that only this plugin reads (comments: mentionable)
    config_keys: tuple = ()  # top-level factory.yaml keys that only this plugin reads (notify: notify)
    # key -> {"filters": (names...), "wake": "mod:fn", "native": "mod:fn", "errors": "mod:fn"}; the key is a workflow
    # trigger key (`wake`: fn(key, value, filters, place) -> the compiled event string; `errors`: fn(where, value,
    # filters) -> [error]) or an event family, the word of an event string before its first `.` (`native`:
    # fn(event, arg, place) -> {"source", "type", "filters": {...}}); `filters` names the filters the event takes;
    # `only`: (tracker adapter, its name) when the event fires only for that tracker's tickets; a key `ticket:resolved`
    # holds the entry of one value of a workflow key
    events: dict = field(default_factory=dict)
    aliases: dict = field(default_factory=dict)  # slot -> (names that turn this plugin on besides its `provides` names)
    loaders: dict = field(default_factory=dict)  # slot -> {impl: "mod:fn"} that builds an implementation from its settings


GROUP = "slop_factory.plugins"  # the entry point group a plugin registers its `PLUGIN` in
LISTS = ("plugins", "modules")  # `modules:` is the ADR-0025 name of `plugins:`
CATEGORIES = ("effect", "guard", "trigger", "outcome", "agent", "command", "config")  # "event" keys are asked for by `event`
SLOTS = ("tracker", "vcs", "surface", "agent", "executor", "notifier", "log", "tool")  # `provides` slots and `aliases` slots


def refusal(where, key, plugin=None):
    """The one module-off message: `key`, used at `where`, needs plugin `plugin` (its owner by default)."""
    return f"module-off: {where}: {key} needs plugins: [{plugin or owner(key)}]"


def trusted_roots():
    """Where a plugin module may come from: the engine environment's site-packages, and the directory this core was
    loaded from (the engine's main worktree `factory/` in a checkout)."""
    paths = sysconfig.get_paths()
    return [Path(p).resolve() for p in {paths["purelib"], paths["platlib"], str(Path(__file__).resolve().parents[1])}]


@lru_cache(maxsize=None)
def trusted(module, name=None):
    """Raise `untrusted-plugin: <name>: <path>` unless the file of `module`, found without importing it, lies in a
    trusted root. The top package is checked first: finding a submodule imports its parents."""
    roots = trusted_roots()
    for part in dict.fromkeys((module.partition(".")[0], module)):
        try:
            spec = importlib.util.find_spec(part)
        except (ImportError, ValueError):
            spec = None
        paths = [spec.origin] if spec and spec.has_location else list(getattr(spec, "submodule_search_locations", None) or [])
        if not paths:
            raise ValueError(f"untrusted-plugin: {name or module}: {part} not found")
        for path in paths:
            if not any(Path(path).resolve().is_relative_to(root) for root in roots):
                raise ValueError(f"untrusted-plugin: {name or module}: {path}")


def load(spec):
    """The object a `"module:name"` string names, imported now, from a trusted place."""
    module, _, name = spec.partition(":")
    trusted(module)
    return getattr(importlib.import_module(module), name)


def _entry_points():
    """[(name, "module:PLUGIN")] the installed distributions register, and this checkout's pyproject.toml (a dev
    checkout whose installed metadata predates a plugin). Nothing is imported."""
    out = list(dict.fromkeys((ep.name, ep.value) for ep in importlib.metadata.entry_points(group=GROUP)))
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    if pyproject.is_file():
        project = tomllib.loads(pyproject.read_text()).get("project", {})
        if project.get("name") == "slop-factory":  # only the names the installed metadata lacks
            have = {name for name, _ in out}
            out += [(n, v) for n, v in project.get("entry-points", {}).get(GROUP, {}).items() if n not in have]
    return out


@lru_cache(maxsize=None)
def discovered():
    """{name: "module:PLUGIN"} of every installed plugin, on or off. Two plugins of one name are an error."""
    out = {}
    for name, value in _entry_points():
        if out.setdefault(name, value) != value:
            raise ValueError(f"duplicate-plugin: {name}: registered as {out[name]} and {value}")
    return out


@lru_cache(maxsize=None)
def declaration(name):
    """The `PLUGIN` of a discovered plugin, imported now, from a trusted place."""
    module, _, attr = discovered()[name].partition(":")
    trusted(module, name)
    plugin = getattr(importlib.import_module(module), attr or "PLUGIN")
    if plugin.name != name:
        raise ValueError(f"plugin {module}: declares the name {plugin.name!r}")
    return plugin


def keys(plugin):
    """{(category, key)} a plugin owns. An effect on one of its own triggers (`comment` `on: mention`) is owned by
    the trigger: the effect kind stays the core's."""
    out = {("guard", k) for k in plugin.guards} | {("trigger", k) for k in plugin.triggers}
    out |= {("outcome", k) for k in plugin.outcomes} | {("agent", k) for k in plugin.agent_keys}
    out |= {("command", k) for k in plugin.commands} | {("config", k) for k in plugin.config_keys}
    out |= {("event", k) for k in plugin.events}
    return out | {("effect", kind) for kind, target in plugin.effects if target not in plugin.triggers}


def _order():
    """Every discovered plugin name: the engine's own first, then by name (a stable tie-break)."""
    return sorted(discovered(), key=lambda n: (not discovered()[n].startswith("factory_plugins."), n))


@lru_cache(maxsize=None)
def owners(selected=None):
    """{(category, key): plugin}. Over `selected` (the active plugin names) two owners of one key are `plugin-clash`;
    over every discovered plugin (None) an installed plugin never breaks another team, so the first owner holds the
    key. Two plugins declaring one event key never clash (the contract's operations): see `event_owner`."""
    out = {}
    for name in _order() if selected is None else selected:
        for key in keys(declaration(name)):
            if out.setdefault(key, name) != name and selected is not None and key[0] != "event":
                raise ValueError(f"plugin-clash: {key[0]} {key[1]}: owned by {out[key]} and {name}")
    return out


def owner(key, of=None):
    """The plugin that owns workflow key `key` in category `of` (any category when None), whether on or off."""
    table = owners()
    return next((table[(c, key)] for c in ([of] if of else CATEGORIES) if (c, key) in table), None)


@lru_cache(maxsize=None)
def _implied_table():
    out = {}
    for name in discovered():
        plugin = declaration(name)
        for slot in SLOTS:
            for impl in (*(plugin.provides.get(slot) or {}), *plugin.aliases.get(slot, ())):
                if out.setdefault(slot, {}).setdefault(impl, name) != name:
                    raise ValueError(f"plugin-clash: {slot} {impl}: provided by {out[slot][impl]} and {name}")
    return out


def implied_names(interface):
    """{name: plugin} the plugins turn on when a config names `name` as `interface` (a system, surface, agent runner,
    executor or development tool): each plugin's `provides` names and `aliases`."""
    return _implied_table().get(interface, {})


def event_owner(key, preferred=()):
    """The plugin that declares event `key`: the first of `preferred` that does, else the first by `_order`; None
    when none does. Several plugins may declare one contract event (`pr`, `ticket`, ...)."""
    declared = [n for n in _order() if key in declaration(n).events]
    return next((n for n in preferred if n in declared), declared[0] if declared else None)


def event(key, preferred=()):
    """The `events` entry of the plugin that owns workflow trigger key or event family `key`, else None."""
    name = event_owner(key, preferred)
    return declaration(name).events[key] if name else None


def listed(config):
    """The names `plugins:` and `modules:` list, in order; a value that is not a list lists nothing."""
    out = []
    for key in LISTS:
        value = (config or {}).get(key)
        if isinstance(value, list):
            out += [n for n in value if isinstance(n, str) and n not in out]
    return out


def _named(value):
    """The adapter name of a `tracker:`/`vcs:` value: a mapping's `adapter`, or the string itself."""
    return value.get("adapter") if isinstance(value, dict) else value if isinstance(value, str) else None


def implied(config):
    """The plugins a config turns on by naming a system, a surface or an agent runner (github when none is named)."""
    config = config or {}
    names = [("tracker", _named(config.get("tracker")) or "github-issues"),
             ("vcs", _named(config.get("vcs") or config.get("code_host")) or "github"),
             *(("surface", n) for n in (config.get("surface") if isinstance(config.get("surface"), list) else [config.get("surface")])),
             *(("surface", v.get("type", k)) for k, v in (config.get("surfaces") or {}).items() if isinstance(v, dict)),
             *(("executor", v.get("type", k)) for k, v in (config.get("executors") or {}).items() if isinstance(v, dict))]
    envs = config.get("environments")
    names += [("vcs", _named(e.get("vcs"))) for e in (envs.values() if isinstance(envs, dict) else [])
              if isinstance(e, dict) and e.get("vcs")]
    names += [("tracker", _named(e.get("tracker")) or "github-issues") for e in (envs.values() if isinstance(envs, dict) else [])
              if isinstance(e, dict) and isinstance(e.get("tracker"), dict)]  # an environment's own tracker (#1069)
    repos = [r for e in (envs.values() if isinstance(envs, dict) else []) if isinstance(e, dict)
             for r in e.get("repositories") or [] if isinstance(r, dict)]
    names += [(kind, _named(r.get(kind))) for r in repos for kind in ("tracker", "vcs")
              if r.get(kind) not in (None, "none", False)]  # a repository's own tracker or vcs (ADR-0027)
    names += [("tracker", _named(p.get("tracker")) or "github-issues") for p in config.get("ticket_places") or []
              if isinstance(p, dict) and isinstance(p.get("tracker"), dict)]  # a compiled definition's YouTrack places (ADR-0027)
    models = config.get("models")
    names += [("agent", m.get("harness")) for m in (models.values() if isinstance(models, dict) else [])
              if isinstance(m, dict)]
    return [implied_names(i)[n] for i, n in names if isinstance(n, str) and n in implied_names(i)]


def selected(config, use=()):
    """The sorted names of the plugins `config` turns on, every `requires` included. Unknown names are left out
    (`errors` reports them). `use`: (interface, name) pairs a command uses, whose plugins are on for it."""
    used = [implied_names(i)[n] for i, n in use if n in implied_names(i)]
    todo = [n for n in [*listed(config), *implied(config), *used] if n in discovered()]
    out = set()
    while todo:
        name = todo.pop()
        if name not in out:
            out.add(name)
            for need in declaration(name).requires:
                if need not in discovered():
                    raise ValueError(f"plugin {name}: requires unknown plugin {need}")
            todo += declaration(name).requires
    return tuple(sorted(out))


def errors(config, where="factory.yaml"):
    """`plugins:` (or `modules:`) must be a list of known plugins."""
    errs = []
    for key in LISTS:
        value = (config or {}).get(key)
        if value is None:
            continue
        if not isinstance(value, list):
            errs.append(f"bad-plugins: {where}: `{key}` must be a list, for example [comments]")
        else:
            errs += [f"unknown-plugin: {key}: {n}" for n in value if n not in discovered()]
    return errs


def impl_error(config, interface, name, where):
    """Why no selected plugin provides `interface` `name` (a `vcs:` adapter, ...), else None: the module-off refusal
    for a known implementation whose plugin is off, else `unknown-<interface>` naming the known ones."""
    if name in registry(config).impls(interface):  # nothing is imported
        return None
    if name in implied_names(interface):
        return refusal(where, name, implied_names(interface)[name])
    return (f"unknown-{interface}: {where}: {name}: no selected plugin provides this {interface} "
            f"(known: {', '.join(sorted(implied_names(interface)))})")


class Registry:
    """What the selected plugins add. Code is imported only when a caller asks for it."""

    def __init__(self, names):
        self.names = tuple(names)
        self.plugins = {n: declaration(n) for n in self.names}
        owners(self.names)  # plugin-clash among the active plugins only

    def is_on(self, name):
        return name in self.plugins

    def owner(self, key, of=None):
        return owner(key, of)

    def event_owner(self, key, preferred=None):
        """`event_owner` among every plugin, the selected ones first (or `preferred`)."""
        return event_owner(key, self.names if preferred is None else preferred)

    def refusal(self, where, key, of=None):
        return refusal(where, key, owner(key, of))

    def effect(self, kind, target="ticket"):
        """The handler spec of effect `kind` on `target` (`ticket`, `pr`, or a plugin trigger such as `mention`)."""
        return next((p.effects[(kind, target)] for p in self.plugins.values() if (kind, target) in p.effects), None)

    def effect_kinds(self):
        """The effect kinds the selected plugins add (a kind on their own trigger is the core's)."""
        return {k for p in self.plugins.values() for k, t in p.effects if t not in p.triggers}

    def guards(self):
        return {k: v for p in self.plugins.values() for k, v in p.guards.items()}

    def triggers(self):
        return {k for p in self.plugins.values() for k in p.triggers}

    def outcomes(self):
        return {k for p in self.plugins.values() for k in p.outcomes}

    def hook(self, name, plugin=None):
        """The callables the selected plugins (only `plugin`, when given) attach to hook `name`, imported now."""
        return [load(p.hooks[name]) for n, p in self.plugins.items() if name in p.hooks and plugin in (None, n)]

    def impl(self, interface, name):
        """The class a selected plugin provides as `interface` `name`, imported now; None when none does."""
        spec = next((p.provides[interface][name] for p in self.plugins.values()
                     if name in (p.provides.get(interface) or {})), None)
        return load(spec) if spec else None

    def impls(self, interface):
        """The names of every `interface` the selected plugins provide, sorted; nothing is imported."""
        return sorted({n for p in self.plugins.values() for n in p.provides.get(interface) or {}})

    def command(self, word):
        """The function behind CLI word `word`, imported now; None when no selected plugin adds it."""
        spec = next((p.commands[word] for p in self.plugins.values() if word in p.commands), None)
        return load(spec) if spec else None


@lru_cache(maxsize=None)
def _registry(names):
    return Registry(names)


def registry(config, use=()):
    """The registry of the plugins `config` turns on (and those `use` names), cached per selection."""
    return _registry(selected(config, use))


def reset():
    """Forget the cached declarations and registries (tests that change the discovered plugins)."""
    for cached in (trusted, discovered, declaration, owners, _implied_table, _registry):
        cached.cache_clear()
