#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml>=6", "jinja2>=3"]
# ///
"""Tests for the YAML wiring of factory.yaml (open-plugins slice 4): engine keys apart from adapter settings, the
plugin config loaders, and `systems:` / `bind:` with the per-copy, per-target routing.
Run: uv run pytest factory/tests/test_yaml_wiring.py"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import config  # noqa: E402
import definition  # noqa: E402
import deploy  # noqa: E402
import effects  # noqa: E402
import plugins  # noqa: E402
import systems  # noqa: E402
from ports.system import Effect  # noqa: E402
from test_plugins import FakePlugins  # noqa: E402

FIXTURE = ROOT / "tests/fixtures/v2"
MAIN, OTHER = "zaharchenko-evgeny/slop-factory", "zaharchenko-evgeny/slop-eval-factory"
YOUTRACK = {"adapter": "youtrack", "url": "https://yt.example", "project": "LME", "token_env": "YOUTRACK_TOKEN",
            "done_state": "Done", "state_mirror": {"ready": "Open"}, "state_rules": {"Closed": "stop"},
            "label_prefix": "team:", "factory_tickets": "team"}

MAIL = """
from dataclasses import dataclass

@dataclass
class Mail:
    channel: str
    token_env: str = "MAIL_TOKEN"
    retries: int = 3
"""
LOUD = """
class Loud:
    def __init__(self, level):
        self.level = level

def load(raw, ctx):
    if raw.get("level") not in ("low", "high"):
        return [f"bad-setting: {ctx.instance}.level: low or high"]
    return Loud(raw["level"])
"""
TRACKER = """
from ports.system import Effect

class Tracker:
    effects = (Effect("chat-post", "ticket", "fakeplug.{name}.impl:post"),{extra})

def post(system, e, ctx):
    return True
"""


def tracker_plugin(case, name, impl, extra="", events=""):
    """A plugin `name` providing tracker `impl` that declares the effect `chat-post` on a ticket (plus `extra`)."""
    case.plugin(name, f"provides={{'tracker': {{{impl!r}: 'fakeplug.{name}.impl:Tracker'}}}}" + events,
                TRACKER.format(name=name, extra=extra))


class WiringTest(FakePlugins):
    def setUp(self):
        super().setUp()
        self.root = self.tmp / "team"
        shutil.copytree(FIXTURE, self.root)

    def edit(self, name, change):
        path = self.root / name
        data = yaml.safe_load(path.read_text())
        change(data)
        path.write_text(yaml.safe_dump(data, sort_keys=False))

    def envs(self, **envs):
        """Replace the environments: {name: [(repo, {keys})]}."""
        def change(f):
            base = {k: v for k, v in f["environments"]["engine"].items() if k != "repositories"}
            f["environments"] = {n: {**base, "repositories": [{"repo": r, **extra} for r, extra in rs]}
                                 for n, rs in envs.items()}
        self.edit("factory.yaml", change)

    def node_envs(self, name, *envs):
        self.edit("workflow.yaml", lambda w: w["nodes"][name].update(environments=list(envs)))

    def defn(self):
        return definition.load(self.root)


class EngineAndAdapterKeysTest(WiringTest):
    def test_tracker_block_splits_into_engine_keys_and_adapter_settings(self):
        engine, settings = config.split_block(YOUTRACK)
        self.assertEqual(engine, {"adapter": "youtrack", "label_prefix": "team:", "factory_tickets": "team"})
        self.assertEqual(sorted(settings), ["done_state", "project", "state_mirror", "state_rules", "token_env", "url"])

    def test_vcs_block_splits_the_same_way(self):
        engine, settings = config.split_block({"adapter": "space", "repository": "p/r", "token_env": "SPACE_TOKEN"})
        self.assertEqual((engine, settings), ({"adapter": "space"}, {"repository": "p/r", "token_env": "SPACE_TOKEN"}))

    def test_any_key_the_engine_does_not_own_is_an_adapter_setting(self):
        block = {"adapter": "x", "label_prefix": "t:", "repository_scopes": {"a": 1}, "my_plugin_key": True, "stages": {}}
        self.assertEqual(config.split_block(block)[0], {"adapter": "x", "label_prefix": "t:", "stages": {}})
        self.assertEqual(sorted(config.split_block(block)[1]), ["my_plugin_key", "repository_scopes"])
        self.assertEqual(config.carried(block), {"label_prefix": "t:", "stages": {}})
        self.assertEqual(config.split_block({"adapter": "x", "label_prefix": "t:"}, "vcs"),
                         ({"adapter": "x"}, {"label_prefix": "t:"}))

    def test_a_third_party_setting_does_not_survive_an_adapter_switch(self):
        self.edit("factory.yaml", lambda f: f.update(tracker={**YOUTRACK, "my_plugin_key": 1}))
        self.envs(engine=[(MAIN, {"write": True, "tracker": {"adapter": "github-issues"}})])
        (main,) = definition.repositories(self.defn(), "engine")
        self.assertNotIn("my_plugin_key", main["tracker"])

    def test_carried_keys_are_the_engine_ones_without_the_adapter(self):
        self.assertEqual(config.carried(YOUTRACK), {"label_prefix": "team:", "factory_tickets": "team"})
        self.assertEqual(config.carried(None), {})

    def test_engine_keys_survive_a_youtrack_to_github_switch_and_adapter_settings_do_not(self):
        self.edit("factory.yaml", lambda f: f.update(tracker=dict(YOUTRACK), vcs={"adapter": "github", "repository": MAIN}))
        self.envs(engine=[(MAIN, {"write": True, "tracker": {"adapter": "github-issues"}}), (OTHER, {})])
        main, other = definition.repositories(self.defn(), "engine")
        self.assertEqual(main["tracker"], {"adapter": "github-issues", "label_prefix": "team:", "factory_tickets": "team"})
        self.assertEqual(other["tracker"]["adapter"], "youtrack")  # same adapter: the settings come with it
        self.assertEqual(other["tracker"]["project"], "LME")

    def test_a_github_ticket_is_closed_before_it_is_done_after_the_switch(self):
        """ADR-0026 §7 holds on the adapter the switch lands on: its tracker declares both effects and the core orders them."""
        self.edit("factory.yaml", lambda f: f.update(tracker=dict(YOUTRACK)))
        self.envs(engine=[(MAIN, {"write": True, "tracker": {"adapter": "github-issues"}})])
        self.node_envs("implement-small", "engine")
        defn = self.defn()
        (copy,) = definition.copies(defn, "implement-small")
        got = systems.route({}, copy, "effects", "stage", "ticket")
        self.assertEqual((got.instance, got.slot, got.block["adapter"]), (None, "tracker", "github-issues"))
        declared = {(x.kind, x.target) for x in plugins.registry(defn["factory"]).impl("tracker", "github-issues").effects}
        self.assertTrue({("close", "ticket"), ("stage", "ticket")} <= declared)
        calls = []
        stub = type("Stub", (), {"effects": (Effect("close", "ticket", lambda s, e, c: calls.append("close") or True),
                                             Effect("stage", "ticket", lambda s, e, c: calls.append("stage") or True))})()
        effects.apply(stub, {"kind": "stage", "value": "done"})
        self.assertEqual(calls, ["close", "stage"])


class ProjectCheckPluginsTest(WiringTest):
    def test_the_schema_accepts_any_plugin_name_and_plugins_errors_rejects_the_unknown(self):
        import project
        descriptor = definition.to_project(self.defn())[0]
        for names in (["chart", "facts", "jsonl"], ["comments", "custom"]):
            with self.subTest(names=names):
                self.assertEqual(project.check({**descriptor, "plugins": names, "modules": names}), [])
        self.plugin("custom", "")
        self.assertEqual(plugins.errors({"plugins": ["chart", "facts", "jsonl", "custom"]}), [])
        self.assertEqual(plugins.errors({"plugins": ["nope"]}), ["unknown-plugin: plugins: nope"])


class PluginLoaderTest(WiringTest):
    def mail(self):
        self.plugin("mail", "provides={'notifier': {'mail': 'fakeplug.mail.impl:Mail'}}", MAIL)
        return plugins.declaration("mail")

    def load(self, plugin, impl, raw, slot="notifier"):
        return config.load_plugin_config(plugin, slot, impl, raw, config.Context(instance="chat"))

    def test_the_default_loader_maps_yaml_keys_onto_the_constructor_fields(self):
        got = self.load(self.mail(), "mail", {"channel": "#factory", "retries": 5})
        self.assertEqual((got.channel, got.retries, got.token_env), ("#factory", 5, "MAIL_TOKEN"))

    def test_validation_binds_the_settings_and_never_runs_the_constructor(self):
        self.plugin("boom", "provides={'notifier': {'boom': 'fakeplug.boom.impl:Boom'}}", """
            class Boom:
                def __init__(self, level="low"):
                    raise RuntimeError("constructor ran")
            """)
        boom = plugins.declaration("boom")
        check = lambda raw: config.load_plugin_config(boom, "notifier", "boom", raw, config.Context(instance="chat"), build=False)
        self.assertEqual(check({"level": "high"}), [])
        self.assertEqual(check({"color": "red"}), ["bad-setting: chat.color: boom has no such setting"])
        with self.assertRaisesRegex(RuntimeError, "constructor ran"):
            self.load(boom, "boom", {"level": "high"})  # building runs it
        self.assertEqual(self.wire_errors({"chat": {"use": "boom", "level": "high"}}), [])

    def wire_errors(self, systems):
        self.edit("factory.yaml", lambda f: f.update(plugins=["boom"], systems=systems))
        return [e for e in definition.errors(self.defn()) if "chat" in e]

    def test_an_unknown_key_is_a_bad_setting(self):
        self.assertEqual(self.load(self.mail(), "mail", {"channel": "#f", "color": "red"}),
                         ["bad-setting: chat.color: mail has no such setting"])

    def test_a_missing_required_field_is_a_missing_setting(self):
        self.assertEqual(self.load(self.mail(), "mail", {}), ["missing-setting: chat.channel: mail needs it"])

    def test_settings_must_be_a_mapping(self):
        self.assertEqual(self.load(self.mail(), "mail", "x"), ["bad-setting: chat: settings are a mapping"])

    def test_a_secret_stays_a_reference_until_the_context_looks_it_up(self):
        got = self.load(self.mail(), "mail", {"channel": "#f", "token_env": "MAIL_SECRET"})
        self.assertEqual(got.token_env, "MAIL_SECRET")  # the name, never the value
        with patch.dict(os.environ, {"MAIL_SECRET": "s3cret"}):
            self.assertEqual(config.Context().secret(got.token_env), "s3cret")
        self.assertNotIn("s3cret", repr(got))

    def test_a_declared_loader_replaces_the_default(self):
        self.plugin("loud", "provides={'notifier': {'loud': 'fakeplug.loud.impl:Loud'}}, "
                            "loaders={'notifier': {'loud': 'fakeplug.loud.impl:load'}}", LOUD)
        loud = plugins.declaration("loud")
        self.assertEqual(self.load(loud, "loud", {"level": "high"}).level, "high")
        self.assertEqual(self.load(loud, "loud", {"level": "mad", "other": 1}), ["bad-setting: chat.level: low or high"])

    def test_a_github_tracker_needs_its_repository_through_the_adapters_hook(self):
        self.assertEqual(config.tracker_errors({"tracker": {"adapter": "github-issues"}}, "factory.yaml"),
                         ["factory.yaml.tracker.repository: required with adapter github-issues"])
        self.assertEqual(config.tracker_errors({"tracker": {"adapter": "github-issues", "repository": "o/r"}}, "x"), [])


class SystemsAndBindTest(WiringTest):
    def wire(self, **keys):
        self.edit("factory.yaml", lambda f: f.update(keys))
        return definition.errors(self.defn())

    def test_a_settings_typo_of_an_extra_instance_is_a_bad_setting_of_that_instance(self):
        self.plugin("mail", "provides={'notifier': {'mail': 'fakeplug.mail.impl:Mail'}}", MAIL)
        errs = self.wire(plugins=["mail"], systems={"chat": {"use": "mail", "channel": "#f", "chanel": "x"}})
        self.assertEqual([e for e in errs if "chat" in e], ["bad-setting: chat.chanel: mail has no such setting"])
        self.assertEqual(self.wire(plugins=["mail"], systems={"chat": {"use": "mail", "channel": "#f"}}), [])

    def test_a_missing_setting_and_a_plugin_that_is_off_are_reported(self):
        self.plugin("mail", "provides={'notifier': {'mail': 'fakeplug.mail.impl:Mail'}}", MAIL)
        self.assertIn("missing-setting: chat.channel: mail needs it",
                      self.wire(plugins=["mail"], systems={"chat": {"use": "mail"}}))
        self.assertIn("module-off: systems.chat.use: mail needs plugins: [mail]",
                      self.wire(plugins=[], systems={"chat": {"use": "mail", "channel": "#f"}}))

    def test_an_unknown_system_and_a_malformed_entry_are_reported(self):
        errs = self.wire(systems={"a": {"use": "nope"}, "b": "mail", "c": {"channel": "#f"}})
        self.assertIn("unknown-system: systems.a.use: nope: no selected plugin provides one such system", errs)
        self.assertIn("bad-system: systems.b: a mapping with `use: <plugin or system>`", errs)
        self.assertIn("bad-system: systems.c: a mapping with `use: <plugin or system>`", errs)

    def test_bind_takes_instance_names_only(self):
        self.plugin("mail", "provides={'notifier': {'mail': 'fakeplug.mail.impl:Mail'}}", MAIL)
        errs = self.wire(plugins=["mail"], systems={"chat": {"use": "mail", "channel": "#f"}},
                         bind={"effects": {"notify": "chat", "post": "elsewhere"}, "events": {"message": "github"}, "x": {}})
        self.assertEqual(sorted(e for e in errs if e.startswith(("unknown-instance", "bad-bind"))), [
            "bad-bind: bind.x: `bind` takes `effects` and `events`, each a mapping of op to instance",
            "unknown-instance: bind.effects.post: 'elsewhere' is no instance of `systems:`",
            "unknown-instance: bind.events.message: 'github' is no instance of `systems:`"])

    def test_systems_and_bind_reach_the_compiled_config_and_its_schema(self):
        self.plugin("mail", "provides={'notifier': {'mail': 'fakeplug.mail.impl:Mail'}}", MAIL)
        self.wire(plugins=["mail"], systems={"chat": {"use": "mail", "channel": "#f"}}, bind={"effects": {"notify": "chat"}})
        compiled = definition.config(self.defn())
        self.assertEqual((compiled["systems"], compiled["bind"]),
                         ({"chat": {"use": "mail", "channel": "#f"}}, {"effects": {"notify": "chat"}}))
        import project
        self.assertEqual([e for e in project.check({**project.merged(compiled)}) if "systems" in e or "bind" in e], [])

    def test_a_team_without_systems_has_none_of_it(self):
        self.assertEqual((systems.instances({}), systems.errors({})), ({}, []))
        self.assertNotIn("systems", definition.config(self.defn()))


class RoutingTest(WiringTest):
    def copy(self, node, env):
        return next(c for c in definition.copies(self.defn(), node) if c["env"] == env)

    def test_an_lme_scope_copy_routes_tickets_to_its_youtrack_scope_and_prs_to_its_vcs(self):
        scope = {"field": "Subsystem", "value": "S3"}
        self.envs(lme=[(OTHER, {"write": True, "tracker": {"adapter": "youtrack", "url": "https://yt", "project": "LME",
                                                              "scope": scope}}), (MAIN, {"tracker": "none"})])
        self.node_envs("implement-small", "lme")
        copy = self.copy("implement-small", "lme")
        ticket, pr = systems.route({}, copy, "effects", "comment", "ticket"), systems.route({}, copy, "effects", "review", "pr")
        self.assertEqual((ticket.slot, ticket.block["adapter"], ticket.block["scope"]), ("tracker", "youtrack", scope))
        self.assertEqual((pr.slot, pr.block["adapter"]), ("vcs", "github"))

    def test_the_team_copy_routes_to_github_issues(self):
        self.envs(engine=[(MAIN, {"write": True})], team=[(OTHER, {"write": True})])
        self.node_envs("implement-small", "engine", "team")
        got = {c["env"]: systems.route({}, c, "effects", "stage", "ticket").block["adapter"]
               for c in definition.copies(self.defn(), "implement-small")}
        self.assertEqual(got, {"engine": "github-issues", "team": "github-issues"})

    def test_a_ci_label_is_a_pr_effect_by_the_existing_inference(self):
        self.edit("workflow.yaml", lambda w: w["nodes"]["implement-small"]["outcomes"]["error"]["effects"].extend(
            [{"label": "factory:ci-red"}, {"label": "risk:low"}]))
        self.node_envs("implement-small", "engine")
        defn = self.defn()
        copy = definition.copies(defn, "implement-small")[0]
        compiled = definition.nodes(defn)["nodes"]["implement-small"]["outcomes"]["error"]["effects"]
        routed = {e["label"]: systems.route({}, copy, "effects", *systems.effect_op(e)).slot
                  for e in compiled if "label" in e}
        self.assertEqual(routed, {"factory:ci-red": "vcs", "risk:low": "tracker", "factory:implement-medium": "tracker"})

    def test_bind_sends_an_operation_to_its_instance_whatever_the_copy(self):
        self.plugin("mail", "provides={'notifier': {'mail': 'fakeplug.mail.impl:Mail'}}", MAIL)
        config_ = {"plugins": ["mail"], "systems": {"chat": {"use": "mail", "channel": "#f"}},
                   "bind": {"effects": {"notify": "chat"}}}
        self.envs(engine=[(MAIN, {"write": True})])
        self.node_envs("implement-small", "engine")
        copy = self.copy("implement-small", "engine")
        bound = systems.route(config_, copy, "effects", "notify", "ticket")
        self.assertEqual((bound.instance, bound.slot, bound.block["channel"]), ("chat", "notifier", "#f"))
        self.assertIsNone(systems.route(config_, copy, "effects", "comment", "ticket").instance)  # unbound: the copy's own


class AmbiguousBindingTest(WiringTest):
    NODES = {"nodes": {"post": {"env": "e", "outcomes": {"done": {"effects": [{"chat-post": "hi"}]}}}}}

    def check(self, config_, nodes=None):
        return deploy.effect_errors(nodes or self.NODES, config_)

    def two_trackers(self):
        tracker_plugin(self, "ta", "ta-issues")
        tracker_plugin(self, "tb", "tb-issues")
        return {"plugins": ["ta", "tb"], "systems": {"a": {"use": "ta-issues"}, "b": {"use": "tb-issues"}}}

    def test_two_extra_instances_serving_one_operation_without_bind_are_ambiguous(self):
        self.assertEqual(self.check(self.two_trackers()), [
            "ambiguous-binding: nodes.post env e: chat-post on ticket: a, b can all serve it; "
            "name one under `bind.effects.chat-post`"])

    def test_a_bind_entry_settles_it(self):
        self.assertEqual(self.check({**self.two_trackers(), "bind": {"effects": {"chat-post": "b"}}}), [])

    def test_one_extra_instance_serves_what_the_copys_own_system_cannot(self):
        tracker_plugin(self, "ta", "ta-issues")
        self.assertEqual(self.check({"plugins": ["ta"], "systems": {"a": {"use": "ta-issues"}}}), [])
        self.assertEqual(self.check({}), ["unsupported-effect: nodes.post env e: chat-post on ticket: no handler"])

    def test_an_extra_instance_that_repeats_what_the_copys_own_tracker_does_is_ambiguous(self):
        tracker_plugin(self, "ta", "ta-issues", extra=' Effect("comment", "ticket", "fakeplug.ta.impl:post"),')
        nodes = {"nodes": {"post": {"env": "e", "outcomes": {"done": {"effects": [{"comment": "hi"}]}}}}}
        self.assertEqual(self.check({"plugins": ["ta"], "systems": {"a": {"use": "ta-issues"}}}, nodes), [
            "ambiguous-binding: nodes.post env e: comment on ticket: github-issues, a can all serve it; "
            "name one under `bind.effects.comment`"])

    def test_the_target_is_resolved_first_so_a_ticket_instance_is_no_rival_on_a_pr(self):
        nodes = {"nodes": {"post": {"env": "e", "outcomes": {"done": {"effects": [{"chat-post": "hi", "on": "pr"}]}}}}}
        self.assertEqual(self.check(self.two_trackers(), nodes),
                         ["unsupported-effect: nodes.post env e: chat-post on pr: no handler"])

    def test_events_two_systems_of_one_slot_can_serve_one_event_key(self):
        self.plugin("chatty", "provides={'tracker': {'chatty-issues': 'fakeplug.chatty.impl:Tracker'}}, "
                              "events={'chat': {'filters': ()}}", "class Tracker:\n    effects = ()\n")
        config_ = {"plugins": ["chatty"], "tracker": {"adapter": "chatty-issues"},
                   "systems": {"x": {"use": "chatty-issues"}}}
        self.assertEqual(systems.event_ambiguity(config_, "chat", "chatty-issues", "github"),
                         "chat on tracker: chatty-issues, x can all serve it; name one under `bind.events.chat`")
        self.assertIsNone(systems.event_ambiguity({**config_, "bind": {"events": {"chat": "x"}}}, "chat", "chatty-issues", "github"))
        self.assertIsNone(systems.event_ambiguity(config_, "stage", "chatty-issues", "github"))  # github's key: no rival


if __name__ == "__main__":
    unittest.main()
