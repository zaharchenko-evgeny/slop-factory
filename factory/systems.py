"""YAML wiring of systems (ADR-0026, open-plugins slice 4): the optional `systems:` and `bind:` of factory.yaml.

```yaml
plugins: [slack]                     # activation, as today
systems:                             # extra named instances; the settings are the plugin's
  chat: {use: slack, channel: "#factory"}
bind:                                # instance names only
  effects: {notify: chat}
  events: {message: chat}
```

An operation goes by default to the environment copy's own tracker or vcs (`route`): the ticket's tracker, the pull
request's vcs, after the ADR-0027 layering. `bind:` sends one operation to an extra instance instead. Two instances
that can still serve one operation in one copy and target with no `bind:` entry are `ambiguous-binding`.

- `instances(config)`: {name: {"use", ...settings}} of the well-formed `systems:` entries.
- `resolve(config, use)`: (slot, implementation, plugin) a selected plugin provides for `use`, else None.
- `load(config, name)`: extra instance `name` built by its plugin's loader, else its error lines.
- `errors(config)`: the `factory validate` lines of `systems:` and `bind:` (settings by the plugin's loader).
- `effect_op(effect)` / `route(config, copy, kind, op, target)`: an effect's operation and target, and its `Route`.
- `serving` / `ambiguity` / `event_ambiguity`: which extra instances serve an operation, and the ambiguity lines.
"""
from dataclasses import dataclass

import config as config_mod
import effects
import plugins

INSTANCE_SLOTS = ("tracker", "vcs", "notifier", "log")  # the slots an extra instance may fill
KINDS = ("effects", "events")  # what `bind:` routes: effect kinds, workflow event keys
DEFAULT_SLOT = {"ticket": "tracker", "pr": "vcs", "repo": "vcs"}  # the copy's own system that serves a target


@dataclass(frozen=True)
class Route:
    """Where one operation goes: `instance` is the bound extra instance's name, None for the copy's own `slot`
    system; `block` is that system's settings (the copy's `tracker:` / `vcs:` block, or the instance's)."""
    instance: str | None
    slot: str
    block: dict | None


def instances(config):
    """{name: entry} of the `systems:` entries that are mappings with a `use` name."""
    systems = (config or {}).get("systems")
    return {n: e for n, e in (systems.items() if isinstance(systems, dict) else ())
            if isinstance(e, dict) and isinstance(e.get("use"), str)}


def resolve(config, use):
    """(slot, implementation, plugin) of `use` among the selected plugins: an implementation name, else the name of a
    plugin that provides exactly one; None when `use` is neither or is ambiguous."""
    def provided(plugin):
        return [(slot, impl, plugin) for slot in INSTANCE_SLOTS for impl in plugin.provides.get(slot) or {}]

    selected = plugins.registry(config).plugins
    found = [x for p in selected.values() for x in provided(p) if x[1] == use]
    if not found and use in selected:
        found = provided(selected[use])
    return found[0] if len(found) == 1 else None


def load(config, name, build=True):
    """Extra instance `name` of `systems:`, built from its settings by its plugin (`config.load_plugin_config`), else
    its error lines. `build=False` (`factory validate`) only binds the settings to the constructor's signature."""
    entry = instances(config)[name]
    if (found := resolve(config, entry["use"])) is None:
        return [f"{name!r} is no selected system"]
    slot, impl, plugin = found
    settings = {k: v for k, v in entry.items() if k != "use"}
    return config_mod.load_plugin_config(plugin, slot, impl, settings, config_mod.Context(instance=name), build=build)


def _use_error(config, name, use):
    """Why `use` of instance `name` is no selected implementation: module-off for a known one whose plugin is off."""
    registry, where = plugins.registry(config), f"systems.{name}.use"
    for slot in INSTANCE_SLOTS:
        owner = plugins.implied_names(slot).get(use)
        if owner and not registry.is_on(owner):
            return plugins.refusal(where, use, owner)
    if use in plugins.discovered() and not registry.is_on(use):
        return plugins.refusal(where, use, use)
    return f"unknown-system: {where}: {use}: no selected plugin provides one such system"


def errors(config, where="factory.yaml"):
    """`bad-systems`, `bad-system`, `unknown-system`, `module-off`, `bad-setting: <instance>.<key>` and
    `missing-setting: <instance>.<key>` of `systems:`, and `bad-bind` / `unknown-instance` of `bind:`."""
    errs, systems, bind = [], (config or {}).get("systems"), (config or {}).get("bind")
    if systems is not None and not isinstance(systems, dict):
        errs.append(f"bad-systems: {where}: `systems` is a mapping of name to {{use: <plugin or system>, ...settings}}")
    for name, entry in (systems.items() if isinstance(systems, dict) else ()):
        if name not in instances(config):
            errs.append(f"bad-system: systems.{name}: a mapping with `use: <plugin or system>`")
        elif resolve(config, entry["use"]) is None:
            errs.append(_use_error(config, name, entry["use"]))
        else:
            checked = load(config, name, build=False)  # a plugin's own loader may build it anyway
            errs += checked if isinstance(checked, list) else []
    if bind is not None and not isinstance(bind, dict):
        errs.append(f"bad-bind: {where}: `bind` is {{effects: {{op: instance}}, events: {{op: instance}}}}")
    for kind, ops in (bind.items() if isinstance(bind, dict) else ()):
        if kind not in KINDS or not isinstance(ops, dict):
            errs.append(f"bad-bind: bind.{kind}: `bind` takes `effects` and `events`, each a mapping of op to instance")
            continue
        errs += [f"unknown-instance: bind.{kind}.{op}: {name!r} is no instance of `systems:`"
                 for op, name in ops.items() if name not in instances(config)]
    return errs


def effect_op(effect):
    """(kind, target) of a workflow effect: its first key that is no `on` / `edit`, and the target the core infers
    (`on: pr`, or a PR kind such as `review`; a compiled PR label carries `on: pr`); (None, None) for an empty one."""
    kind = next((k for k in effect if k not in ("on", "edit")), None)
    return kind, kind and effects.target({"kind": kind, "on": effect.get("on")})


def bound(config, kind, op):
    """The name of the extra instance `bind:` sends operation `op` of `kind` to, else None."""
    ops = ((config or {}).get("bind") or {}).get(kind)
    name = ops.get(op) if isinstance(ops, dict) else None
    return name if name in instances(config) else None


def route(config, copy, kind, op, target):
    """The `Route` of operation `op` (an effect kind or an event key) on `target` (`ticket`, `pr`, `repo`) in
    environment copy `copy` (`definition.copies`): the bound instance, else the copy's own tracker (ticket) or vcs."""
    if name := bound(config, kind, op):
        found = resolve(config, instances(config)[name]["use"])  # `errors` reports an unresolvable `use`
        return Route(name, found[0] if found else None, instances(config)[name])
    slot = DEFAULT_SLOT[target]
    return Route(None, slot, (copy or {}).get(slot))


def serving(config, kind, op, target=None):
    """The names of the extra instances that can serve `op`: an effect kind their class declares on `target`, an event
    key their plugin declares."""
    out = []
    for name, entry in instances(config).items():
        found = resolve(config, entry["use"])
        if found is None:
            continue
        slot, impl, plugin = found
        if kind == "events":
            hit = op in plugin.events
        else:
            cls = plugins.registry(config).impl(slot, impl)
            hit = any(x.kind == op and x.target == target for x in getattr(cls, "effects", ()) or ())
        if hit:
            out.append(name)
    return out


def ambiguity(config, kind, op, target, default):
    """`<op> on <target>: <instances> ...` when `default` (the copy's own system that serves it, else None) and the
    extra instances that serve it are more than one and `bind:` does not choose; else None."""
    names = serving(config, kind, op, target)
    if bound(config, kind, op) or len([*names, *([default] if default else [])]) < 2:
        return None
    return (f"{op} on {target}: {', '.join([*([default] if default else []), *names])} can all serve it; "
            f"name one under `bind.{kind}.{op}`")


def event_ambiguity(config, key, tracker, vcs):
    """`ambiguity` of workflow event `key` in a copy whose tracker and vcs are the adapters `tracker` and `vcs`: the
    copy's own system is the one whose plugin owns the key, the target the slot it fills; None when none owns it."""
    copy_systems = [(slot, name) for slot, name in (("tracker", tracker), ("vcs", vcs)) if name]
    owner = plugins.event_owner(key, [plugins.implied_names(slot).get(name) for slot, name in copy_systems])
    own = next(((slot, name) for slot, name in copy_systems if plugins.implied_names(slot).get(name) == owner), None)
    if own is None or bound(config, "events", key):
        return None
    slot, name = own
    names = [n for n in serving(config, "events", key) if resolve(config, instances(config)[n]["use"])[0] == slot]
    if not names:
        return None
    return f"{key} on {slot}: {', '.join([name, *names])} can all serve it; name one under `bind.events.{key}`"
