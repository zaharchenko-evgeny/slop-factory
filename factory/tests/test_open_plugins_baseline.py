"""Slice 0 baseline snapshot for `factory/tests/fixtures/slop/`: pins definition validation, Air deploy plan,
normalized outcomes, D1 (`pr: approved`), and serving-surface-only validation so later open-plugins slices prove
zero unintended semantic drift."""
import hashlib
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SLOP = ROOT / "tests/fixtures/slop"
sys.path.insert(0, str(ROOT))

import config as config_mod  # noqa: E402
import definition  # noqa: E402
import deploy  # noqa: E402
import gate  # noqa: E402
import nodes as nodes_mod  # noqa: E402
from factory_plugins.air.surface import AirSurface  # noqa: E402


def _canonical_air_plan(plan: dict) -> dict:
    return {
        "prefix": plan["prefix"],
        "automations": [
            {
                "name": a["name"],
                "environmentConfigId": a["environmentConfigId"],
                "repository": a["repository"]["fullName"],
                "additionalRepositories": [r["repository"]["fullName"] for r in a.get("additionalRepositories") or []],
                "triggers": a["triggers"],
                "triggerVcs": a["triggerVcs"],
                "agentAndModel": a["agentAndModel"],
                "mcpConnectors": a["mcpConnectors"],
                "spec": {k: a["spec"][k] for k in ("node", "role", "tier", "focus", "when", "outcomes", "output", "routine")
                         if k in a["spec"]},
            }
            for a in plan["automations"]
        ],
        "environments": [
            {
                "name": e["name"],
                "repository": e["repository"],
                "variables": e["variables"],
                "secrets": e["secrets"],
                "vm": e["vm"],
            }
            for e in plan["environments"]
        ],
        "label_plan": plan["label_plan"],
    }


def _digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


EXPECTED_PLAN_SHA256 = "64be5aafe9d612b2128f2ff5a0d656df37613b2c0b3504983d41458d54e83a46"
EXPECTED_OUTCOMES_SHA256 = "ea7c25f347cbe19aa31e4599a794c4b0ff401c0c893dbed9c1a90ee49af57321"
EXPECTED_ENV_COUNTS = {
    "[Slop factory] engine": 19,
    "[Slop factory] intake": 1,
    "[Slop factory] team": 22,
}


class OpenPluginsBaselineTest(unittest.TestCase):
    def setUp(self):
        self._prev_team = config_mod.team_root()
        config_mod.set_team(SLOP)
        self.defn = definition.load(SLOP)
        self.graph = nodes_mod.load()
        self.conf = config_mod.load()

    def tearDown(self):
        config_mod.set_team(self._prev_team)

    def test_slop_definition_and_air_validation_pass(self):
        self.assertEqual(definition.errors(self.defn), [])
        self.assertEqual(deploy.output_errors(self.graph, self.conf), [])

    def test_slop_air_deploy_plan_snapshot(self):
        plan = AirSurface().plan(self.graph, self.conf)
        view = _canonical_air_plan(plan)
        self.assertEqual(len(view["automations"]), 42)
        env_counts = {e["name"]: sum(1 for a in view["automations"] if a["environmentConfigId"] == e["name"])
                      for e in view["environments"]}
        self.assertEqual(env_counts, EXPECTED_ENV_COUNTS)
        self.assertEqual(sorted(view["label_plan"]),
                         ["zaharchenko-evgeny/slop-eval-factory", "zaharchenko-evgeny/slop-factory"])
        self.assertEqual(_digest(view), EXPECTED_PLAN_SHA256)

    def test_slop_normalized_outcomes_snapshot_and_d1_guard(self):
        outcomes = {name: node["outcomes"] for name, node in self.graph["nodes"].items()}
        self.assertEqual(len(outcomes), 26)
        self.assertEqual(_digest(outcomes), EXPECTED_OUTCOMES_SHA256)
        # D1: `accept-knowledge.outcomes.accepted` uses `if: {pr: approved}` and evaluates cleanly
        accepted = outcomes["accept-knowledge"]["accepted"]
        self.assertEqual(accepted, {"if": {"pr": "approved"}, "effects": [{"merge": "match-head"}]})
        approved_facts = {"pr_state": "open", "head": "abc",
                          "reviews": [{"agent": True, "commit_id": "abc", "verdict": "approve"}]}
        self.assertTrue(gate.guard_holds(accepted["if"], approved_facts))
        self.assertFalse(gate.guard_holds(accepted["if"], {**approved_facts, "reviews": []}))

    def test_slop_unused_local_surface_does_not_block_air_but_selected_local_reports_gaps(self):
        with_unused_local = {**self.conf, "surfaces": {"local-sbx": {"type": "local"}}}
        self.assertEqual(deploy.output_errors(self.graph, with_unused_local), [])
        with_selected_local = {**with_unused_local, "surface": "local-sbx"}
        errs = deploy.output_errors(self.graph, with_selected_local)
        self.assertTrue(any("unsupported-output: nodes.retro: output 'as-instructed'" in e for e in errs), errs)
        self.assertTrue(any(e.startswith("unsupported-trigger: nodes.human-reply env engine: issues.comment on local:") for e in errs), errs)
        self.assertTrue(any(e.startswith("unsupported-trigger: nodes.human-reply env team: issue_comment.created on local:") for e in errs), errs)
        self.assertTrue(any(e.startswith("unsupported-trigger: nodes.ticket-reply env engine: issues.comment on local:") for e in errs), errs)


if __name__ == "__main__":
    unittest.main()
