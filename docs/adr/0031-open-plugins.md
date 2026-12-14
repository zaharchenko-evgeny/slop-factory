# ADR-0031: Open plugins: discovery, trust and activation

Status: accepted. Replaces [ADR-0026](0026-plugins.md) decisions 1-3 (what a plugin is, the main-worktree rule,
selection) and amends [ADR-0028](0028-state-stores-are-systems.md)'s canonical trigger names.

## Context

ADR-0026 made every plugin a package `factory_plugins.<name>` listed in `plugins.KNOWN`. The core named every plugin,
including planned ones with no package, so a plugin could not be installed from outside the engine. Opening that
list needs a rule for what the engine may import: a ticket or pull-request checkout must never supply plugin code.

## Decision

1. **Discovery is package metadata.** A plugin registers its declaration under the entry point group
   `slop_factory.plugins`: `name = "package.module:PLUGIN"`. The engine's own plugins are registered the same way in
   `pyproject.toml`. Discovery reads the metadata of the engine environment, and the engine checkout's
   `pyproject.toml` for the names the installed metadata does not list yet (the metadata wins for a name both list); it
   imports nothing.
   `plugins.KNOWN` and the planned-plugin fallback are gone. Two entry points of one name are `duplicate-plugin`.
2. **Trust is installation.** What the operator installed in the engine environment is trusted. There is no
   `trusted_plugins:` list: anyone who can edit `workflow.yaml` can edit `factory.yaml`, so a list there protects
   nothing. Version pinning belongs to the install step (the `engine:` spec and its extra requirements), not to
   activation. The engine never installs at runtime and never resolves a plugin from a ticket or pull-request
   checkout.
3. **Origin check.** Before a declaration or any handler (`plugins.load`) is imported, its module file is found with
   `importlib.util.find_spec` without importing it (the top package first, because finding a submodule imports its
   parents). The file must lie inside the environment's site-packages (`purelib`, `platlib`) or the engine's main
   worktree, the tree the core itself was loaded from (the rule ADR-0026 decision 2 set, kept here). A `PYTHONPATH` entry or a checkout is
   refused: `untrusted-plugin: <name>: <path>`, raised before any of its code runs.
4. **Activation is unchanged.** A plugin is on when `plugins:` (alias `modules:`) lists it, when a system, surface,
   agent runner or executor the config names is one of its `provides` names or `aliases`, when a command uses it, or
   when an active plugin `requires` it, closed. An unknown name is `unknown-plugin`; a `requires` outside the
   discovered plugins fails only the team that turns the requiring plugin on. A plugin that is off is never asked for
   code: only the active plugins' handlers, hooks, implementations (a `log:` sink, a `systems:` instance) and
   commands are imported, each through `plugins.load` and its origin check. The implied-name table and the event
   lookup read every trusted plugin's declaration, so an off plugin still costs one import of its declaration, as in
   ADR-0026. `factory validate` binds a `systems:` instance's settings to its constructor's signature and does not
   run the constructor.
5. **Collisions.** Two plugins of one name are `duplicate-plugin`. Two plugins that provide or alias one
   (slot, name), such as two `tracker: youtrack`, are `plugin-clash`. Two active plugins that own one guard, trigger,
   outcome, effect, command, agent or config key are `plugin-clash` when the team's registry is built; an installed
   plugin that is off never breaks another team. Two plugins that implement the same contract operation, or declare
   the same event key (`pr`, `ticket`, `stage`, `label`, `ci`, `push`), are not a collision: `event_owner(key,
   preferred)` takes the caller's preferred plugins first (the bind check prefers the copy's tracker and vcs; a
   registry prefers its selected plugins), else the engine's own plugin, then by name.
6. **Canonical trigger names** (amends ADR-0028). The canonical names are the contract's workflow keys: `stage`,
   `label`, `pr`, `ci`, `ticket`, `push`, `field`, `schedule`, `webhook`, `after`. GitHub event names
   (`issues.labeled`, `pull_request.synchronize`) live only in the github plugin, which maps its events to the
   contract names. The core still normalizes the workflow's own trigger spellings and the trigger keys it names above;
   it asks the plugins only for provider events and filters. ADR-0028's guarantees and `system_contract.py` stay.

## Consequences

- A third-party plugin is a distribution with an entry point, installed beside the engine. Its name, `provides` and
  `requires` are checked like an engine plugin's.
- A dev checkout runs from `pyproject.toml` even before its metadata is reinstalled.
- A team's configuration needs no change: no plugin list, `plugins: [comments]` and `modules:` select what they did.
