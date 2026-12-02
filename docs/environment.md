# Environment variables

One row per variable. Tests exclude `factory/tests/`; `test_readme.py` fails when a `FACTORY_*` name in `factory/*.py` has no row here.

| Variable | Set by | Read in | Required |
|---|---|---|---|
| `FACTORY_ENV` | Air deploy: the only variable of a planned environment (`factory deploy` owns an environment's whole variable set) | `factory/doctor.py`, `factory/factory_plugins/air/deploy.py` (written to the plan) | required in an Air run (`read`, `write` or `ops`) |
| `FACTORY_NODE` | Air deploy: only in the environment of a node with custom MCP servers | `factory/team_setup.py` | optional; the node whose custom MCP servers `factory setup` writes to `.mcp.json`; unset: no file |
| `FACTORY_ENV_REPOSITORY` | Air deploy: the main repository of the environment's copies (#1112: a copy in another repository runs in that repository's variant) | `factory/factory_plugins/github/tracker.py` (Air's token writes it), `factory/cli.py` (`factory begin --issue` reads the issue there), `factory/doctor.py` (`ticket_repository`: the doctor's probes and tickets, and reconcile's `Doctor:` tickets, go there when it is a writable repository of an environment with no GitHub Issues repository, #1612; not with `tracker.factory_tickets: team`, #1623) | set in every Air run |
| `FACTORY_NODE_REPO` | `factory setup` (from the checkout's `origin`: the main repository of the automation copy, ADR-0024) | setup scripts (`environments/*/setup.sh`, `roles/*/setup.sh`); `factory begin` (exit 10 for a ticket of another repository) | optional; unset without an `origin` |
| `FACTORY_TEAM` | the startup wrapper of `factory` (internal) | `factory/config.py`, `factory/cli.py`, `factory/factory_plugins/local/surface.py` | optional; defaults to the `factory-team` directory in the home directory when it exists, else the working directory |
| `FACTORY_ENGINE_DIR` | tests and development | `.air/cloud/startup.sh` of the team repository | optional; an engine checkout whose `factory-step` skill the startup script installs; defaults to the `factory-main` directory in the home directory |
| `FACTORY_ENGINE` | tests and development | `factory/config.py` | optional; defaults to this checkout |
| `FACTORY_WRITE_TOKEN` | a person, in Air: an optional secret of an environment; `factory deploy` no longer adds it (#983) | `factory/factory_plugins/github/tracker.py` (the GH_TOKEN of a write to a `role: project` repository), `factory/factory_plugins/github/probes.py` | optional; unused when unset |
| `token` (a repository key in `environments.<env>.repositories[]`; e.g. `FACTORY_ISSUES_TOKEN`) | a person, in Air: the secret it names, with Issues read/write on that repository; `factory deploy` adds it to the environment | `factory/factory_plugins/github/tracker.py` (the GH_TOKEN of the gate's issue, label and comment writes to that repository, before `FACTORY_WRITE_TOKEN`), `factory/factory_plugins/github/probes.py` (`write:label:<repo>`, `push:branch:<repo>` for `write: true`), `factory/team_setup.py` (the git credential of a `write: true` checkout), `factory/factory_plugins/air/deploy.py` (by name) | required for a repository that holds tickets and is not the environment's own (`factory validate`) |
| `FACTORY_WORKSPACES` | Air (where a run's repositories are checked out) | `factory/team_setup.py` (the checkouts whose git credential `factory setup` sets), `factory/factory_plugins/github/tracker.py` | optional; defaults to the parent directory of the checkout, else the `workspaces` directory of the file system root |
| `FACTORY_STATE_DIR` | tests and development | `factory/cli.py` (where `factory begin` and `end` keep `event/`, `spec/`, `handoff/` and `begin.json`, #1648) | optional; defaults to a per-worktree directory under `$XDG_STATE_HOME/factory` (else `~/.local/state/factory`) in a Git checkout, else `.factory/` |
| `FACTORY_GH` | tests and development | `factory/factory_plugins/github/tracker.py` | optional; defaults to `gh` |
| `FACTORY_DRY` | tests and development | no code reads it today | optional |
| `FACTORY_BASE` | CI (`.github/workflows/quality-gates.yml`) for the descriptor checks | the checks' `run` commands | optional; defaults to `main` |
| `FACTORY_MCP_AIR_AUTOMATIONS` | the operator, for `factory contracts refresh`; optional for `factory deploy` (with `FACTORY_MCP_AIR_CLOUD` it deploys through MCP instead of REST) | `factory/factory_plugins/air/deploy.py`, `factory/factory_plugins/air/contracts.py` | required for `contracts refresh` |
| `FACTORY_MCP_AIR_CLOUD` | the operator, for `factory contracts refresh`; optional for `factory deploy` (see above) | `factory/factory_plugins/air/deploy.py`, `factory/factory_plugins/air/contracts.py` | required for `contracts refresh` |
| `FACTORY_AIR_AUTOMATIONS_TOKEN`, `FACTORY_AIR_BACKEND_TOKEN` | an unattended `factory deploy` (CI, a service account) | `factory/factory_plugins/air/deploy.py` | optional: without them deploy asks `jcp-mcp-bridge` for the operator tokens |

## Team variables

A team declares its own variables and secrets per environment in `factory.project.yaml`:

```yaml
environments:
  write:
    variables: {YOUTRACK_URL: https://example.youtrack.cloud}   # name: non-secret value
    secrets: [YOUTRACK_TOKEN]                                   # names only, never values
```

- `factory validate` rejects a variable whose name starts with `FACTORY_` (reserved for the factory).
- An environment's `roles` (#1377) lists roles that people or agents use there outside the workflow, such as an Air Mate.
  `factory deploy` plans such an environment even when no node runs in it, and `factory setup` installs those roles'
  skills and `roles/<role>/setup.sh`. `factory validate` rejects a role that `roles` does not declare. The `env` (variables and secrets) of such a
  role is not planned: declare it on the environment. Only definition teams (`factory.yaml`) have this key.
- `factory deploy` plans an environment's variables as the declared ones plus `FACTORY_ENV`. A person sets each secret's value in Air;
  `deploy --dry-run` lists one that is missing as `set by a person: <env> secret <NAME>` and does not fail.
  Air's API cannot delete a variable: `deploy` prints `remove by hand in Air: <env> variable <NAME>` for one the plan lacks,
  does not fail on it, and a person removes it in the environment's settings.
- The plan of an Air environment also lists every variable that the merged `env` of its nodes declares (defaults, environment,
  role, agent, node), with `secret`, `required` and `description`. `deploy --apply` creates each one the environment lacks with an
  empty value (`isSecret` for a secret one) and never changes or deletes one that exists. `--dry-run` lists
  `create variable <NAME> (empty, secret) in <env>`.
- `factory doctor` probes `env:<NAME>` for every declared variable and secret of `FACTORY_ENV` (an `env` entry with `required: false` is skipped): `ok` when set and non-empty,
  `missing` otherwise. A missing probe fails the doctor.

# What the Air image provides

`uv`, `gh`, `git`, `python3`, `node`/`npx` and `curl` are installed; `conftest` and `shellcheck` are not. The startup script downloads `uv` and `gh` only when missing. Startup is checked on Air itself by the `doctor` automations (#610).
