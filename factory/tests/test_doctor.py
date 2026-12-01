#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml>=6"]
# ///
"""Unit tests for factory/doctor.py with a stubbed gh. Run: uv run --quiet factory/tests/test_doctor.py"""
import base64
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE.parent))
import config as cfg  # noqa: E402
cfg.set_team(HERE / "fixtures/v2")
import definition  # noqa: E402
import doctor  # noqa: E402
import nodes  # noqa: E402
from factory_plugins.github import probes as github_probes  # noqa: E402
from factory_plugins.github import heartbeat  # noqa: E402
from factory_plugins.youtrack import probes as youtrack_probes  # noqa: E402

REPO = "o/r"
BOT = cfg.load()["targets"]["air"]["bot_login"]


class FakeGh:
    """In-memory GitHub: creates issues and a PR, records every call, fails the calls matching `deny`."""

    def __init__(self, deny=(), open_tickets=()):
        self.deny, self.calls, self.issues, self.prs, self.tokens = deny, [], {}, {}, []
        self.open_tickets = list(open_tickets)
        self.views = {}  # issue number -> the JSON of `issue view`

    def __call__(self, args, token=None):
        self.calls.append(args)
        self.tokens.append(token)
        text = " ".join(args)
        if any(d in text for d in self.deny):
            raise RuntimeError("HTTP 403: Resource not accessible by integration")
        if args[:2] == ["issue", "create"]:
            n = 10 + len(self.issues)
            self.issues[n] = args[args.index("--title") + 1]
            self.open_tickets.append((n, self.issues[n]))
            self.views[n] = {"body": args[args.index("--body") + 1], "createdAt": "2026-11-14T08:00:00Z",
                             "author": {"login": BOT}, "comments": []}
            return f"https://github.com/{REPO}/issues/{n}\n"
        if args[:2] == ["pr", "create"]:
            self.prs[50] = "open"
            return f"https://github.com/{REPO}/pull/50\n"
        if args[:2] == ["pr", "close"]:
            self.prs.pop(int(args[2]))
        if args[:2] == ["issue", "delete"]:
            self.issues.pop(int(args[2]))
        if args[:2] == ["issue", "comment"]:
            self.views.setdefault(int(args[2]), {"comments": []})["comments"].append(
                {"body": args[args.index("--body") + 1], "createdAt": getattr(self, "at", "2026-11-14T09:00:00Z"),
                 "author": {"login": BOT}})
        if args[:2] == ["issue", "view"]:
            return json.dumps(self.views.get(int(args[2]), {"comments": []}))
        if args[:2] == ["issue", "list"]:
            return json.dumps([{"number": n, "title": t} for n, t in self.open_tickets])
        if args[0] == "api" and "/issues?state=open" in args[-1]:
            items = [{"number": n, "title": t} for n, t in self.open_tickets]
            items = getattr(self, "pr_items", []) + items
            return json.dumps([items[i:i + 100] for i in range(0, len(items), 100)] or [[]])
        if args[0] == "api" and "/actions/runs" in args[-1]:
            return json.dumps({"workflow_runs": getattr(self, "runs", [{"id": 7}])})
        if args[:2] == ["run", "view"]:
            return "log line"
        if args[0] == "api" and args[-1].startswith(f"repos/{REPO}/commits/") and args[-1].count("/") == 4:
            return json.dumps({"sha": "b" * 40, "parents": [{"sha": "a" * 40}]})
        if args[0] == "api" and "contents/" in args[-1]:
            path = args[-1].split("contents/", 1)[1]
            content = (ROOT / path).read_text()
            return json.dumps({"content": base64.b64encode(content.encode()).decode()})
        if args[0] == "api" and "/issues/" in args[-1] and not args[-1].endswith("timeline"):
            return json.dumps({"id": 999})
        return ""


def run(gh, env="read", **kw):
    return {r["probe"]: r for r in doctor.run_probes(REPO, env, nodes.load(), gh, "risk:low", **kw)}


class YouTrackDoctorTest(unittest.TestCase):
    def test_missing_tag_is_reported_and_nothing_is_written(self):
        calls = []

        def yt(method, path, body=None):
            calls.append(method)
            if path.startswith("/api/admin/projects?"):
                return [{"id": "0-1", "shortName": "LME"}]
            if path.startswith("/api/tags"):
                return [{"name": "factory:implement-mid"}]
            return [{"field": {"name": "State"}, "bundle": {"values": [{"name": "In Progress"}]}}]
        settings = {"tracker": {"url": "u", "project": "LME"},
                    "states": {"in-dev": {"store": {"field": {"name": "State", "value": "In Progress"}}}},
                    "commands": {"implement-<tier>": {"store": {"tag": "factory:implement-<tier>"}},
                                 "close": {"store": {"tag": "close"}}}}
        got = {r["probe"]: r["result"] for r in youtrack_probes.youtrack_probes(settings, ["mid"], {"YOUTRACK_TOKEN": "x"}, yt)}
        self.assertEqual(got, {"youtrack:token:YOUTRACK_TOKEN": "ok", "youtrack:project:LME": "ok",
                               "youtrack:tag:close": "missing", "youtrack:tag:factory:implement-mid": "ok",
                               "youtrack:field:State=In Progress": "ok"})
        self.assertEqual(set(calls), {"GET"})

    def test_a_tag_past_the_first_page_is_found(self):  # #1315: youtrack.jetbrains.com has ~14,000 tags
        import re as _re
        names = [f"t{i}" for i in range(1500)] + ["factory:triage"]

        def yt(method, path, body=None):
            if path.startswith("/api/admin/projects?"):
                return [{"id": "0-1", "shortName": "LME"}]
            if path.startswith("/api/tags"):
                skip = int(_re.search(r"\$skip=(\d+)", path)[1])
                return [{"name": x} for x in names[skip:skip + 1000]]
            return []
        settings = {"tracker": {"url": "u", "project": "LME"}, "commands": {"triage": {"store": {"tag": "factory:triage"}}}}
        got = {r["probe"]: r["result"] for r in youtrack_probes.youtrack_probes(settings, [], {"YOUTRACK_TOKEN": "x"}, yt)}
        self.assertEqual(got["youtrack:tag:factory:triage"], "ok")

    def test_unset_token_is_missing(self):
        got = youtrack_probes.youtrack_probes({"tracker": {"url": "u", "project": "LME"}}, [], {})
        self.assertEqual([r["result"] for r in got], ["missing"])


class EnvRepositoryTest(unittest.TestCase):
    """#1612: a YouTrack team's environment with no GitHub Issues repository probes and files in its own writable
    repository, which its token reaches, not in the code host."""
    DEFN = {"factory": {"tracker": {"adapter": "youtrack", "project": "LME"}, "environments": {
        "harbor-infra": {"repositories": [{"repo": "https://github.com/JetBrains/harbor-infra.git", "write": True},
                                          {"repo": "JetBrains/jbeval"}]},
        "read-only": {"repositories": [{"repo": "JetBrains/harbor-infra"}]}}}}
    SETTINGS = {"tracker": {"adapter": "youtrack"}, "code_host": {"repository": "JetBrains/jbeval"}}

    def repository(self, environ, settings=None):
        with mock.patch.dict(os.environ, environ):
            if "FACTORY_ENV_REPOSITORY" not in environ:
                os.environ.pop("FACTORY_ENV_REPOSITORY", None)
            return doctor.ticket_repository(settings or self.SETTINGS, None, self.DEFN)

    def test_the_writable_env_repository_wins_over_the_code_host(self):
        got = self.repository({"FACTORY_ENV": "harbor-infra", "FACTORY_ENV_REPOSITORY": "jetbrains/harbor-infra"})
        self.assertEqual(got, "JetBrains/harbor-infra")

    def test_an_env_repository_that_is_not_writable_keeps_the_old_fallback(self):
        self.assertEqual(self.repository({"FACTORY_ENV": "harbor-infra", "FACTORY_ENV_REPOSITORY": "JetBrains/other"}),
                         "JetBrains/jbeval")
        tracker_repo = {**self.SETTINGS, "tracker": {"adapter": "youtrack", "repository": "me/tickets"}}
        self.assertEqual(self.repository({"FACTORY_ENV": "read-only", "FACTORY_ENV_REPOSITORY": "JetBrains/harbor-infra"},
                                         tracker_repo), "me/tickets")

    def test_unset_env_repository_keeps_the_code_host(self):
        self.assertEqual(self.repository({"FACTORY_ENV": "harbor-infra"}), "JetBrains/jbeval")

    def test_a_given_environment_ignores_this_run_environment(self):
        with mock.patch.dict(os.environ, {"FACTORY_ENV": "harbor-infra", "FACTORY_ENV_REPOSITORY": "JetBrains/harbor-infra"}):
            self.assertEqual(doctor.ticket_repository(self.SETTINGS, "harbor-infra", self.DEFN), "JetBrains/jbeval")
            self.assertEqual(doctor.ticket_repository(self.SETTINGS, "harbor-infra", self.DEFN, "JetBrains/harbor-infra"),
                             "JetBrains/harbor-infra")

    def test_main_probes_and_files_in_the_environment_repository(self):
        seen = []
        env = {"FACTORY_ENV": "harbor-infra", "FACTORY_ENV_REPOSITORY": "JetBrains/harbor-infra"}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(doctor.nodes_mod, "load", lambda: {"environments": {"harbor-infra": {}}, "nodes": {}}), \
                mock.patch.object(doctor.config, "load", lambda: self.SETTINGS), \
                mock.patch.object(definition, "present", lambda root: True), \
                mock.patch.object(definition, "load", lambda root: self.DEFN), \
                mock.patch.object(doctor, "run_probes", lambda repo, *a, **k: seen.append(("probes", repo)) or []), \
                mock.patch.object(doctor, "health_issue", lambda repo, *a, **k: seen.append(("health", repo))):
            doctor.main([], run=lambda a: "")
        self.assertEqual(seen, [("probes", "JetBrains/harbor-infra"), ("health", "JetBrains/harbor-infra")])


class FactoryTicketsTeamTest(EnvRepositoryTest):
    """#1623: `tracker.factory_tickets: team` files every environment's tickets, and runs the repository probes, in
    the team repository, never in a project repository."""
    TEAM = {**EnvRepositoryTest.SETTINGS, "tracker": {"adapter": "youtrack", "factory_tickets": "team"},
            "team_repository": "https://github.com/JetBrains/offline-eval-factory.git"}

    def test_team_wins_over_the_env_repository_and_the_code_host(self):
        for environ in ({"FACTORY_ENV": "harbor-infra", "FACTORY_ENV_REPOSITORY": "JetBrains/harbor-infra"},
                        {"FACTORY_ENV": "read-only"}, {}):
            with self.subTest(environ):
                self.assertEqual(self.repository(environ, self.TEAM), "JetBrains/offline-eval-factory")
        self.assertEqual(doctor.ticket_repository(self.TEAM, "harbor-infra", self.DEFN, "JetBrains/harbor-infra"),
                         "JetBrains/offline-eval-factory")

    def test_environment_or_no_team_repository_keeps_the_old_place(self):
        env = {"FACTORY_ENV": "harbor-infra", "FACTORY_ENV_REPOSITORY": "JetBrains/harbor-infra"}
        explicit = {**self.TEAM, "tracker": {"adapter": "youtrack", "factory_tickets": "environment"}}
        no_team = {k: v for k, v in self.TEAM.items() if k != "team_repository"}
        self.assertEqual(self.repository(env, explicit), "JetBrains/harbor-infra")
        self.assertEqual(self.repository(env, no_team), "JetBrains/harbor-infra")

    def test_main_probes_and_files_in_the_team_repository(self):
        seen = []
        env = {"FACTORY_ENV": "harbor-infra", "FACTORY_ENV_REPOSITORY": "JetBrains/harbor-infra"}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(doctor.nodes_mod, "load", lambda: {"environments": {"harbor-infra": {}}, "nodes": {}}), \
                mock.patch.object(doctor.config, "load", lambda: self.TEAM), \
                mock.patch.object(definition, "present", lambda root: True), \
                mock.patch.object(definition, "load", lambda root: self.DEFN), \
                mock.patch.object(doctor, "run_probes", lambda repo, *a, **k: seen.append(("probes", repo)) or []), \
                mock.patch.object(doctor, "health_issue", lambda repo, *a, **k: seen.append(("health", repo))):
            doctor.main([], run=lambda a: "")
        self.assertEqual(seen, [("probes", "JetBrains/offline-eval-factory"), ("health", "JetBrains/offline-eval-factory")])


class ProjectWriteProbeTest(unittest.TestCase):
    SETTINGS = {"repositories": [
        {"name": "main", "url": "https://github.com/o/r", "role": "primary"},
        {"name": "app", "url": "https://github.com/o/app", "role": "project"}]}

    def test_probe_label_is_created_and_deleted_with_the_write_token(self):
        gh = FakeGh()
        got = github_probes.project_write_probes(self.SETTINGS, "write", gh, {"FACTORY_WRITE_TOKEN": "pat"})
        self.assertEqual([(r["probe"], r["result"]) for r in got], [("write:label:o/app", "ok")])
        self.assertEqual([c[:2] + c[3:5] for c in gh.calls], [["label", "create", "-R", "o/app"], ["label", "delete", "-R", "o/app"]])
        self.assertEqual(gh.calls[0][2], gh.calls[1][2])
        self.assertEqual(gh.tokens, ["pat", "pat"])

    def test_issues_token_probe_uses_the_issues_token_and_names_a_missing_secret(self):
        settings = {**self.SETTINGS, "environments": {"read": {"secrets": [], "tokens": {"app": "FACTORY_ISSUES_TOKEN"}}}}
        gh = FakeGh()
        got = github_probes.project_write_probes(settings, "read", gh, {"FACTORY_ISSUES_TOKEN": "iss"})
        self.assertEqual([(r["probe"], r["result"]) for r in got], [("write:label:o/app", "ok")])
        self.assertEqual(gh.tokens, ["iss", "iss"])
        gh = FakeGh()
        got = github_probes.project_write_probes(settings, "read", gh, {})
        self.assertEqual(got, [{"probe": "write:label:o/app", "result": "fail",
                                "detail": "FACTORY_ISSUES_TOKEN is not set (token of o/app)"}])
        self.assertEqual(gh.calls, [])


class ReconcileHeartbeatProbeTest(unittest.TestCase):
    NOW = datetime(2026, 11, 3, 12, 0, tzinfo=timezone.utc)
    SETTINGS = {"tracker": {"repository": REPO, "map_label": "factory:map"},
                "targets": {"air": {"bot_login": "factory[bot]"}}}

    def test_probe_requires_a_recent_comment_from_the_configured_identity(self):
        body = heartbeat.comment_body("2026-11-03T11:00:00Z")
        cases = (("59 minutes", [{"user": {"login": "factory[bot]", "type": "Bot"}, "body": body,
                                   "updated_at": "2026-11-03T11:01:00Z"}], "ok"),
                 ("61 minutes", [{"user": {"login": "factory[bot]", "type": "Bot"}, "body": body,
                                   "updated_at": "2026-11-03T10:59:00Z"}], "fail"),
                 ("no comment", [], "fail"),
                 ("other bot", [{"user": {"login": "other[bot]", "type": "Bot"}, "body": body,
                                  "updated_at": "2026-11-03T11:59:00Z"}], "fail"),
                 ("human", [{"user": {"login": "person", "type": "User"}, "body": body,
                              "updated_at": "2026-11-03T11:59:00Z"}], "fail"),
                 ("marker missing", [{"user": {"login": "factory[bot]", "type": "Bot"},
                                       "body": body.replace(heartbeat.MARKER, ""),
                                       "updated_at": "2026-11-03T11:59:00Z"}], "fail"),
                 ("updated_at missing", [{"user": {"login": "factory[bot]", "type": "Bot"}, "body": body}], "fail"))

        for name, comments, want in cases:
            def gh(args, **_):
                if args[:2] == ["issue", "list"]:
                    return json.dumps([{"number": 404}])
                if args[0] == "api" and "issues/404/comments" in " ".join(args):
                    return "\n".join(json.dumps(c) for c in comments)
                return ""
            with self.subTest(name=name):
                got = heartbeat.doctor_probe(self.SETTINGS, gh, now=self.NOW)
                self.assertEqual(got["result"], want)

class ProjectWriteTokenProbeTest(unittest.TestCase):
    SETTINGS = ProjectWriteProbeTest.SETTINGS

    def test_a_token_declared_primary_repository_is_probed(self):
        """#1236 B2: `role: primary` is not a project repository, but its declared `token` is still probed."""
        settings = {**self.SETTINGS, "environments": {"team": {"secrets": [], "tokens": {"main": "FACTORY_ISSUES_TOKEN"}}}}
        gh = FakeGh()
        got = github_probes.project_write_probes(settings, "team", gh, {"FACTORY_ISSUES_TOKEN": "iss"})
        self.assertEqual([(r["probe"], r["result"]) for r in got], [("write:label:o/r", "ok")])
        self.assertEqual(gh.tokens, ["iss", "iss"])

    def test_push_probe_creates_and_deletes_a_branch_for_a_writable_repository_with_a_token(self):
        """#1237: only `write: true` plus `token` is push-probed; the branch is deleted at once, with the same token."""
        for name, env, pushed in (("writable", {"secrets": [], "tokens": {"app": "APP_TOKEN"}, "writable": ["app"]}, True),
                                  ("read-only", {"secrets": [], "tokens": {"app": "APP_TOKEN"}, "writable": ["main"]}, False)):
            with self.subTest(name):
                settings = {**self.SETTINGS, "environments": {"team": env}}
                class Gh(FakeGh):
                    def __call__(self, args, token=None):
                        out = super().__call__(args, token)
                        return json.dumps({"sha": "abc"}) if args[:2] == ["api", "repos/o/app/commits/HEAD"] else out
                gh = Gh()
                got = github_probes.project_write_probes(settings, "team", gh, {"APP_TOKEN": "tok"})
                self.assertEqual([(r["probe"], r["result"]) for r in got],
                                 [("write:label:o/app", "ok")] + ([("push:branch:o/app", "ok")] if pushed else []))
                refs = [c for c in gh.calls if c[:1] == ["api"] and "git/refs" in " ".join(c)]
                self.assertEqual([c[2] for c in refs], ["POST", "DELETE"] if pushed else [])
                if pushed:
                    self.assertEqual(refs[0][3], "repos/o/app/git/refs")
                    self.assertTrue(refs[1][-1].endswith(refs[0][5].removeprefix("ref=refs/heads/")))
                    self.assertEqual(set(gh.tokens), {"tok"})

    def test_the_environment_repository_is_not_probed_for_the_issues_token(self):
        """#1126: Air's own token writes the environment's repository, so the issues token is not needed there."""
        settings = {**self.SETTINGS, "environments": {"team": {"secrets": [], "tokens": {"app": "FACTORY_ISSUES_TOKEN"}}}}
        gh = FakeGh()
        self.assertEqual(github_probes.project_write_probes(settings, "team", gh, {"FACTORY_ENV_REPOSITORY": "O/App"}), [])
        self.assertEqual(gh.calls, [])

    def test_an_environment_that_declares_the_token_is_probed_whatever_its_name(self):
        settings = {**self.SETTINGS, "environments": {"engine": {"secrets": ["FACTORY_WRITE_TOKEN"]}, "team": {"secrets": []}}}
        got = github_probes.project_write_probes(settings, "engine", FakeGh(), {"FACTORY_WRITE_TOKEN": "pat"})
        self.assertEqual([(r["probe"], r["result"]) for r in got], [("write:label:o/app", "ok")])
        self.assertEqual(github_probes.project_write_probes(settings, "team", FakeGh(), {}), [])

    def test_denied_write_without_a_token_is_reported_and_read_env_is_not_probed(self):
        gh = FakeGh(deny=("label create",))
        got = github_probes.project_write_probes(self.SETTINGS, "ops", gh, {})
        self.assertEqual([(r["probe"], r["result"]) for r in got], [("write:label:o/app", "denied")])
        self.assertEqual(gh.tokens, [None])
        self.assertEqual(github_probes.project_write_probes(self.SETTINGS, "read", gh, {}), [])


class DoctorTest(unittest.TestCase):
    def test_run_log_requests_latest_successful_run(self):
        api_calls = []
        run_calls = []

        def api(path):
            api_calls.append(path)
            return json.dumps({"workflow_runs": [{"id": 7}]})

        def run(args):
            run_calls.append(args)
            return "log line"

        self.assertEqual(github_probes.run_log(api, run, REPO), "log line")
        self.assertEqual(api_calls, [f"repos/{REPO}/actions/runs?per_page=1&status=success"])
        self.assertEqual(run_calls, [["run", "view", "7", "-R", REPO, "--log"]])

    def test_denied_write_reported_and_ticket_opened(self):
        gh = FakeGh(deny=("dependencies/blocked_by",))
        got = run(gh)
        self.assertEqual(got["write:blocked-by"]["result"], "denied")
        self.assertEqual(got["write:label"]["result"], "ok")
        failed = [r for r in got.values() if r["result"] != "ok" and r["probe"].startswith("write:")]
        doctor.file_tickets(REPO, failed, gh)
        self.assertIn("Doctor: write:blocked-by fails", [c[c.index("--title") + 1] for c in gh.calls if c[:2] == ["issue", "create"]])
        gh.open_tickets = [(7, "Doctor: write:blocked-by fails")]  # an open ticket is updated, not duplicated
        gh.calls.clear()
        doctor.file_tickets(REPO, failed, gh)
        self.assertEqual([c[:3] for c in gh.calls if c[:2] in (["issue", "create"], ["issue", "comment"])], [["issue", "comment", "7"]])

    def test_same_probe_twice_gives_one_issue_and_repeats_stay_quiet(self):
        at = lambda h, d=0: datetime(2026, 11, 14 + d, h, tzinfo=timezone.utc)  # noqa: E731
        probe = lambda detail: [{"probe": "read:commit-statuses", "result": "fail", "detail": detail}]  # noqa: E731
        count = lambda gh, verb: len([c for c in gh.calls if c[:2] == ["issue", verb]])  # noqa: E731
        gh = FakeGh()
        doctor.file_tickets(REPO, probe("403"), gh, "doctor:engine", now=at(8))
        doctor.file_tickets(REPO, probe("403"), gh, "doctor:engine", now=at(9))   # same probe, same detail
        doctor.file_tickets(REPO, probe("403"), gh, "doctor:engine", now=at(10))
        self.assertEqual((count(gh, "create"), count(gh, "comment")), (1, 0))
        doctor.file_tickets(REPO, probe("500"), gh, "doctor:engine", now=at(11))  # new detail, but the last report is under a day old
        self.assertEqual(count(gh, "comment"), 0)
        gh.at = "2026-11-15T09:00:00Z"
        doctor.file_tickets(REPO, probe("500"), gh, "doctor:engine", now=at(9, 1))  # new detail, a day later
        self.assertEqual((count(gh, "create"), count(gh, "comment")), (1, 1))
        doctor.file_tickets(REPO, probe("500"), gh, "doctor:engine", now=at(9, 3))  # same detail as the last comment
        self.assertEqual(count(gh, "comment"), 1)
        doctor.file_tickets(REPO, probe("403"), gh, "doctor:engine", now=at(9, 3))  # detail changed back, last comment over a day old
        self.assertEqual(count(gh, "comment"), 2)

    def test_matching_issue_after_the_first_page_and_pull_requests(self):
        title = "Doctor: x fails"
        filler = [(100 + i, f"other {i}") for i in range(250)]
        for name, tickets, pr_items, want in (
                ("match on page 3", filler + [(7, title)], [], (0, 1)),
                ("match on page 1", [(7, title)] + filler, [], (0, 1)),
                ("no match", filler, [], (1, 0)),
                ("same-titled PR ignored", filler, [{"number": 9, "title": title, "pull_request": {}}], (1, 0))):
            with self.subTest(name=name):
                gh = FakeGh(open_tickets=tickets)
                gh.pr_items = pr_items
                doctor.file_tickets(REPO, [{"probe": "x", "result": "fail", "detail": "d"}], gh, now=datetime(2026, 11, 14, tzinfo=timezone.utc))
                n = lambda v: len([c for c in gh.calls if c[:2] == ["issue", v]])  # noqa: E731
                self.assertEqual((n("create"), n("comment")), want)

    def test_a_comment_by_someone_else_does_not_silence_the_doctor(self):
        gh = FakeGh(open_tickets=[(7, "Doctor: x fails")])
        gh.views[7] = {"body": "a person wrote this", "createdAt": "2026-11-14T08:00:00Z", "author": {"login": "alice"},
                       "comments": [{"body": "[factory]\n`factory doctor` probe `x`: fail. d", "author": {"login": "alice"},
                                     "createdAt": "2026-11-14T08:30:00Z"}]}
        doctor.file_tickets(REPO, [{"probe": "x", "result": "fail", "detail": "d"}], gh, now=datetime(2026, 11, 14, 9, tzinfo=timezone.utc))
        self.assertEqual(len([c for c in gh.calls if c[:2] == ["issue", "comment"]]), 1)

    def test_new_ticket_starts_in_triage_and_a_passing_probe_closes_it(self):
        gh = FakeGh()
        doctor.file_tickets(REPO, [{"probe": "reconcile", "result": "fail", "detail": "boom"}], gh)
        create = next(c for c in gh.calls if c[:2] == ["issue", "create"])
        self.assertEqual(create[create.index("--label") + 1], "factory:triage")
        gh.open_tickets = [(7, "Doctor: reconcile fails"), (8, "Doctor: write:label fails")]
        doctor.close_ticket(REPO, "reconcile", gh)
        self.assertEqual([c[:3] for c in gh.calls if c[:2] == ["issue", "close"]], [["issue", "close", "7"]])

    def test_missing_secret_ticket_says_where_and_what_to_set(self):
        gh = FakeGh()
        doctor.file_tickets(REPO, [{"probe": "env:ISSUES_TOKEN", "result": "missing", "detail": "engine",
                                    "help": "Issues read/write"}], gh)
        create = next(c for c in gh.calls if c[:2] == ["issue", "create"])
        body = create[create.index("--body") + 1]
        self.assertTrue(body.startswith("[factory]\nSet `ISSUES_TOKEN` in the Air environment of `engine`."), body)
        self.assertIn("Issues read/write", body)
        self.assertIn("as a secret", body)

    def test_denied_failure_ticket_comment_is_reported(self):
        title = "Doctor: write:comment fails"
        gh = FakeGh(deny=("issue comment",), open_tickets=[(7, title)])
        failed = [{"probe": "write:comment", "result": "denied", "detail": "forbidden"}]
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            doctor.file_tickets(REPO, failed, gh)
        reports = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(len(reports), 1)
        self.assertEqual((reports[0]["probe"], reports[0]["result"]), ("report", "denied"))
        self.assertIn("write:comment", reports[0]["detail"])

    def test_denied_probe_branch_creation_does_not_create_issues(self):
        gh = FakeGh(deny=("git/refs",))
        got = run(gh)
        self.assertEqual(got["setup"]["result"], "denied")
        self.assertFalse(any(call[:2] == ["issue", "create"] for call in gh.calls))

    def test_missing_tool_reported_for_env(self):
        got = run(FakeGh(), "engine", which=lambda t: None if t == "uv" else "/bin/" + t, has_skill=lambda s: True)
        self.assertEqual(got["tool:uv"]["result"], "missing")
        self.assertEqual(got["tool:gh"]["result"], "ok")
        self.assertEqual(got["skill:ponytail"]["result"], "ok")  # a developer skill, only in `engine`
        self.assertNotIn("skill:ponytail", run(FakeGh(), "team", which=lambda t: "/bin/" + t,
                                                              has_skill=lambda s: True))

    def test_declared_variables_and_secrets_are_probed(self):
        data = nodes.load()
        data["environments"]["engine"] = {**data["environments"]["engine"], "variables": {"YOUTRACK_URL": "u"},
                                         "secrets": ["YOUTRACK_TOKEN", "OTHER"]}
        got = {r["probe"]: r for r in doctor.run_probes(REPO, "engine", data, FakeGh(), "risk:low",
                                                        environ={"YOUTRACK_URL": "u", "OTHER": ""})}
        self.assertEqual([got[f"env:{n}"]["result"] for n in ("YOUTRACK_URL", "YOUTRACK_TOKEN", "OTHER")],
                         ["ok", "missing", "missing"])

    def test_declared_empty_required_variable_is_reported_by_name_not_value(self):
        data = nodes.load()
        data["environments"]["engine"] = {**data["environments"]["engine"], "declared": [
            {"name": "TEAMCITY_URL", "secret": False, "required": True, "description": "TeamCity"},
            {"name": "TEAMCITY_TOKEN", "secret": True, "required": True, "description": ""},
            {"name": "FILLED", "secret": True, "required": True, "description": ""},
            {"name": "OPTIONAL", "secret": False, "required": False, "description": ""}]}
        environ = {"TEAMCITY_URL": "unset", "FILLED": "s3cret-value", "OPTIONAL": ""}  # `unset`: deploy's placeholder (#1310)
        results = doctor.run_probes(REPO, "engine", data, FakeGh(), "risk:low", environ=environ)
        got = {r["probe"]: r for r in results}
        self.assertEqual([got[f"env:{n}"]["result"] for n in ("TEAMCITY_URL", "TEAMCITY_TOKEN", "FILLED")],
                         ["missing", "missing", "ok"])
        self.assertNotIn("env:OPTIONAL", got)
        self.assertNotIn("s3cret-value", json.dumps(results))

    def test_main_exits_1_for_unset_declared_secret(self):
        data = nodes.load()
        data["environments"]["engine"] = {**data["environments"]["engine"], "secrets": ["YOUTRACK_TOKEN"]}
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"FACTORY_ENV": "engine"}), mock.patch.object(doctor.nodes_mod, "load", return_value=data), \
                contextlib.redirect_stdout(out):
            os.environ.pop("YOUTRACK_TOKEN", None)
            self.assertEqual(doctor.main(run=FakeGh()), 1)
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertTrue(any(r["probe"] == "env:YOUTRACK_TOKEN" and r["result"] == "missing" for r in lines), lines)

    def test_no_role_needs_a_local_agent_harness(self):
        """Air runs every agent (#523): no role's need_tools names a harness CLI."""
        for env in ("engine", "knowledge", "team"):
            self.assertFalse({"pi", "claude", "codex"} & set(doctor.env_needs(env, nodes.load())[0]), env)
        self.assertIn("uv", doctor.env_needs("engine", nodes.load())[0])

    def test_probes_use_the_declared_default_branch(self):
        """#1617: a repository whose default branch is `master` is probed against `master`, not `main`."""
        settings = {"repositories": [{"name": "r", "url": "https://github.com/O/R.git", "default_branch": "master"},
                                     {"name": "x", "url": "https://github.com/o/x", "default_branch": "dev"}]}
        self.assertEqual(github_probes.default_branch(settings, REPO), "master")
        self.assertEqual(github_probes.default_branch({"repositories": [{"url": "https://github.com/o/r"}]}, REPO), "main")
        self.assertEqual(github_probes.default_branch({}, REPO), "main")
        gh = FakeGh()
        got = {r["probe"]: r["result"] for r in github_probes.repo_probes(REPO, gh, "risk:low", base="master")}
        self.assertNotIn("setup", got)
        apis = [c[-1] for c in gh.calls if c[0] == "api"]
        self.assertIn(f"repos/{REPO}/commits/master", apis)
        self.assertIn(f"repos/{REPO}/rules/branches/master", apis)
        create = next(c for c in gh.calls if c[:2] == ["pr", "create"])
        self.assertEqual(create[create.index("--base") + 1], "master")
        self.assertFalse([a for a in apis if a.endswith("/main")])

    def test_an_expected_ci_permission_denial_is_skipped(self):
        """#1619: with CI read from an Actions workflow only, the app's missing checks/statuses permission files no
        ticket; with `ci.checks` named, or no `ci`, the gate needs the permission and the probe stays denied."""
        deny = ("check-runs", "/status")
        for label, ci, want in [("workflow only", {"workflow": "CI"}, "skipped"),
                                ("workflow and checks", {"workflow": "CI", "checks": ["t"]}, "denied"),
                                ("checks only", {"checks": ["t"]}, "denied"), ("no ci", None, "denied")]:
            with self.subTest(label):
                settings = {"environments": {"e": {**({"ci": ci} if ci else {})}}}
                got = github_probes.expected_ci_denials(github_probes.repo_probes(REPO, FakeGh(deny=deny), "risk:low"),
                                                        settings, "e")
                by = {r["probe"]: r for r in got}
                self.assertEqual((by["read:check-runs"]["result"], by["read:commit-statuses"]["result"]), (want, want))
                if want == "skipped":
                    self.assertIn("`CI`", by["read:commit-statuses"]["detail"])
                    self.assertFalse(doctor.failing(by["read:check-runs"]))
        settings = {"environments": {"e": {"ci": {"none": True}}}}  # #1626: no CI needs neither permission
        got = {r["probe"]: r for r in github_probes.expected_ci_denials(
            github_probes.repo_probes(REPO, FakeGh(deny=deny), "risk:low"), settings, "e")}
        self.assertEqual((got["read:check-runs"]["result"], got["read:commit-statuses"]["result"]), ("skipped", "skipped"))
        self.assertIn("ci: none", got["read:check-runs"]["detail"])
        other = github_probes.expected_ci_denials([{"probe": "read:check-runs", "result": "denied", "detail": "HTTP 500"}],
                                                  {"environments": {"e": {"ci": {"workflow": "CI"}}}}, "e")
        self.assertEqual(other[0]["result"], "denied")  # only the permission's 403 is expected

    def test_a_403_past_the_200_character_cut_is_still_a_missing_permission(self):
        """#1621: gh repeats the commit URL before its message, so the 200-character detail loses the 403; the
        permission is read from the whole error."""
        url = f"repos/JetBrains/swe-tasks-corpus/commits/{'b' * 40}/check-runs"  # as long as the real one

        class LongGh(FakeGh):
            def __call__(self, args, token=None):
                if args[0] == "api" and ("check-runs" in args[-1] or args[-1].endswith("/status")):
                    raise RuntimeError(f"gh api {url} {url}: gh: Resource not accessible by integration (HTTP 403)")
                return super().__call__(args, token)
        got = {r["probe"]: r for r in github_probes.expected_ci_denials(
            github_probes.repo_probes(REPO, LongGh(), "risk:low"), {"environments": {"e": {"ci": {"workflow": "CI"}}}}, "e")}
        self.assertEqual((got["read:check-runs"]["result"], got["read:commit-statuses"]["result"]), ("skipped", "skipped"))
        raw = []
        doctor.probe(raw, "read:check-runs", lambda: LongGh()(["api", url]))
        self.assertNotIn("403", raw[0]["detail"])  # the cut detail really lost it
        self.assertTrue(raw[0]["forbidden"])
        kept = {r["probe"]: r for r in github_probes.repo_probes(REPO, LongGh(), "risk:low")}
        self.assertIn("checks: read", kept["read:check-runs"]["detail"])  # missing_permission names it anyway

    def test_probe_objects_are_deleted(self):
        for deny in ((), ("blocked_by", "update-branch")):
            gh = FakeGh(deny=deny)
            run(gh)
            self.assertEqual((gh.issues, gh.prs), ({}, {}))
            self.assertTrue(any(c[:2] == ["pr", "close"] and "--delete-branch" in c for c in gh.calls))

    def test_published_text_has_trailer_and_run_log_is_fetched(self):
        gh = FakeGh()
        run(gh, run_id="run-9")
        bodies = [c[c.index("--body") + 1] for c in gh.calls if "--body" in c]
        self.assertTrue(bodies and all(b.endswith("Factory-Run: run-9") for b in bodies))
        self.assertIn(["run", "view", "7", "-R", REPO, "--log"], gh.calls)
        got = run(FakeGh(deny=("run view",)))
        self.assertEqual(got["read:actions-run-logs"]["result"], "denied")

    def test_no_successful_run_is_skipped_and_files_no_ticket(self):
        """#1611: a repository without CI or a green run has no log to read; that is not a denial."""
        gh = FakeGh()
        gh.runs = []
        got = run(gh)["read:actions-run-logs"]
        self.assertEqual((got["result"], got["detail"]), ("skipped", "no successful workflow run to read a log from"))
        self.assertFalse(doctor.failing(got))
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"FACTORY_ENV": "engine"}), contextlib.redirect_stdout(out):
            doctor.main(run=gh)
        titles = [c[c.index("--title") + 1] for c in gh.calls if c[:2] == ["issue", "create"]]
        self.assertNotIn("Doctor: read:actions-run-logs fails", titles)

    def test_skipped_alone_exits_0(self):
        gh = FakeGh()
        results = [{"probe": "read:issues", "result": "ok", "detail": ""},
                   {"probe": "read:actions-run-logs", "result": "skipped", "detail": "no run"}]
        with mock.patch.dict(os.environ, {"FACTORY_ENV": "engine"}), \
                mock.patch.object(doctor, "run_probes", return_value=results), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(doctor.main(run=gh), 0)
        titles = [c[c.index("--title") + 1] for c in gh.calls if c[:2] == ["issue", "create"]]
        self.assertEqual(titles, ["Factory health: engine"])


class ClosePassingTest(unittest.TestCase):
    """#1611: a probe from `run_probes` that passes closes its ticket when this environment reported it last."""
    TITLE = "Doctor: env:X fails"
    OK = [{"probe": "env:X", "result": "ok", "detail": "engine"}]

    def gh(self, body_run, comment_runs=(), comment_author=BOT):
        gh = FakeGh(open_tickets=[(7, self.TITLE), (8, "Doctor: env:Y fails")])
        report = lambda r: f"[factory]\nSet `X`.\n\nFactory-Run: {r}"  # noqa: E731
        gh.views[7] = {"body": report(body_run), "createdAt": "2026-11-14T08:00:00Z", "author": {"login": BOT},
                       "comments": [{"body": report(r), "createdAt": "2026-11-14T09:00:00Z",
                                     "author": {"login": comment_author}} for r in comment_runs]}
        return gh

    def closes(self, gh):
        return [c for c in gh.calls if c[:2] == ["issue", "close"]]

    def test_latest_report_from_this_environment_closes_the_ticket(self):
        gh = self.gh("doctor:engine")
        doctor.close_passing(REPO, self.OK, gh, "doctor:engine")
        closes = self.closes(gh)
        self.assertEqual([c[2] for c in closes], ["7"])
        self.assertEqual(closes[0][closes[0].index("--comment") + 1],
                         "[factory]\n`env:X` passes again.\n\nFactory-Run: doctor:engine")
        self.assertEqual([c[2] for c in gh.calls if c[:2] == ["issue", "view"]], ["7"])  # only the matching ticket
        self.assertEqual(len([c for c in gh.calls if c[0] == "api"]), 1)  # one list call

    def test_another_environment_reported_last_stays_open(self):
        for name, gh in (("body names another env", self.gh("doctor:team")),
                         ("latest bot comment names another env", self.gh("doctor:engine", ["doctor:team"]))):
            with self.subTest(name):
                doctor.close_passing(REPO, self.OK, gh, "doctor:engine")
                self.assertEqual(self.closes(gh), [])

    def test_a_later_router_comment_is_not_a_report(self):
        for name, comments in (("intake trailer", ["intake 123"]), ("no trailer", None)):
            with self.subTest(name):
                gh = self.gh("doctor:engine", ["intake 123"])
                if comments is None:
                    gh.views[7]["comments"][0]["body"] = "[factory]\nRouted to triage."
                doctor.close_passing(REPO, self.OK, gh, "doctor:engine")
                self.assertEqual([c[2] for c in self.closes(gh)], ["7"])
        gh = self.gh("doctor:team", ["intake 123"])  # the router comment does not hide another env's report either
        doctor.close_passing(REPO, self.OK, gh, "doctor:engine")
        self.assertEqual(self.closes(gh), [])

    def comments(self, gh):
        return [c[c.index("--body") + 1] for c in gh.calls if c[:2] == ["issue", "comment"]]

    def test_a_suppressed_report_of_another_env_keeps_the_ticket_open_until_it_passes(self):
        """#1611 review: team files a 403; engine fails with the same detail weeks later. Engine's report is not
        silenced by team's, so team's pass does not close a ticket engine still fails."""
        gh = FakeGh()
        fail = [{"probe": "read:issues", "result": "denied", "detail": "403"}]
        ok = [{"probe": "read:issues", "result": "ok", "detail": ""}]
        doctor.file_tickets(REPO, fail, gh, "doctor:team", now=datetime(2026, 11, 14, 9, tzinfo=timezone.utc))
        gh.at = "2026-12-01T09:00:00Z"
        doctor.file_tickets(REPO, fail, gh, "doctor:engine", now=datetime(2026, 12, 1, 9, tzinfo=timezone.utc))
        self.assertEqual(len(self.comments(gh)), 1)  # engine's own report, not suppressed by team's
        doctor.close_passing(REPO, ok, gh, "doctor:team")
        self.assertEqual(self.closes(gh), [])
        self.assertEqual(self.comments(gh)[-1], "[factory]\n`read:issues` passes in `team`; still open for "
                                                 "doctor:engine.\n\nFactory-Run: doctor:team")
        doctor.close_passing(REPO, ok, gh, "doctor:team")  # a pass comment is not reposted
        self.assertEqual((len(self.comments(gh)), self.closes(gh)), (2, []))
        doctor.close_passing(REPO, ok, gh, "doctor:knowledge")  # never reported it: does nothing
        self.assertEqual((len(self.comments(gh)), self.closes(gh)), (2, []))
        doctor.close_passing(REPO, ok, gh, "doctor:engine")
        self.assertEqual([c[2] for c in self.closes(gh)], ["10"])

    def test_two_envs_with_the_same_detail_each_post_once(self):
        gh = FakeGh(open_tickets=[(7, "Doctor: x fails")])
        fail = [{"probe": "x", "result": "fail", "detail": "d"}]
        for day in (14, 16, 18):
            gh.at = f"2026-11-{day}T09:00:00Z"
            for env in ("doctor:team", "doctor:engine"):
                doctor.file_tickets(REPO, fail, gh, env, now=datetime(2026, 11, day, 9, tzinfo=timezone.utc))
        self.assertEqual([doctor._run_of(b) for b in self.comments(gh)], ["doctor:team", "doctor:engine"])

    def test_bot_login_unset_is_reported_once(self):
        gh = self.gh("doctor:engine")
        out = io.StringIO()
        with mock.patch.object(doctor, "_bot", return_value=None), contextlib.redirect_stdout(out):
            doctor.close_passing(REPO, self.OK, gh, "doctor:engine")
        self.assertEqual([json.loads(line) for line in out.getvalue().splitlines()],
                         [{"probe": "report", "result": "denied",
                           "detail": "targets.air.bot_login unset: passing Doctor tickets are not closed"}])
        self.assertEqual(gh.calls, [])

    def test_a_person_s_comment_does_not_count_and_skipped_does_not_close(self):
        gh = self.gh("doctor:engine", ["doctor:team"], comment_author="alice")
        doctor.close_passing(REPO, self.OK, gh, "doctor:engine")
        self.assertEqual([c[2] for c in self.closes(gh)], ["7"])
        gh = self.gh("doctor:engine")
        doctor.close_passing(REPO, [{**self.OK[0], "result": "skipped"}], gh, "doctor:engine")
        self.assertEqual(gh.calls, [])

    def test_main_closes_a_passing_env_probe_ticket(self):
        gh = self.gh("doctor:engine")
        with mock.patch.dict(os.environ, {"FACTORY_ENV": "engine"}), \
                mock.patch.object(doctor, "run_probes", return_value=self.OK), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(doctor.main(run=gh), 0)
        self.assertEqual([c[2] for c in self.closes(gh)], ["7"])

    def test_a_denied_close_is_reported_not_raised(self):
        gh = self.gh("doctor:engine")
        gh.deny = ("issue close",)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            doctor.close_passing(REPO, self.OK, gh, "doctor:engine")
        report = json.loads(out.getvalue())
        self.assertEqual((report["probe"], report["result"]), ("report", "denied"))
        self.assertIn(self.TITLE, report["detail"])



class FakeGate:
    """A gate tracker with fixed facts per ticket."""

    def __init__(self, facts):
        self._facts = facts

    def sweep_tickets(self, stages, open_only=False):
        return [n for n, f in self._facts.items() if f["stage"] in stages]

    def facts(self, n):
        return self._facts[n]

    stale_facts = facts


class EngineProbeTest(unittest.TestCase):
    def test_ci_label_against_ci_fact_names_ticket_and_both_values(self):
        gate = FakeGate({7: {"stage": "in-review", "ci": "none", "pr_labels": ["factory:ci-green"]}})
        got = doctor.facts_probe(gate, ["in-review"], lambda: [])
        self.assertEqual(got["result"], "fail")
        self.assertIn("#7 ci: gate fact none, GitHub label factory:ci-green", got["detail"])

    def test_merged_pr_before_merged_stage_and_missing_frontier_fail(self):
        gate = FakeGate({8: {"stage": "approved", "ci": "green", "pr_state": "merged", "pr": 3, "pr_labels": []},
                         9: {"stage": "ready", "blockers_open": 0, "assignees": []}})
        got = doctor.facts_probe(gate, ["approved", "ready"], lambda: [])
        self.assertIn("#8 stage: gate fact approved, GitHub PR #3 merged", got["detail"])
        self.assertIn("#9 frontier", got["detail"])
        self.assertEqual(doctor.facts_probe(gate, ["approved", "ready"], lambda: [9])["detail"].count("#9"), 0)

    def test_matching_facts_pass(self):
        gate = FakeGate({7: {"stage": "in-review", "ci": "green", "pr_labels": ["factory:ci-green"]}})
        self.assertEqual(doctor.facts_probe(gate, ["in-review"], lambda: [])["result"], "ok")

    def test_deploy_drift_allows_only_label_description_updates(self):
        labels = "update label factory:ready in o/r (description)\nunchanged\n"
        self.assertEqual(doctor.drift_probe(lambda: (labels, 0))["result"], "ok")
        got = doctor.drift_probe(lambda: (labels + "update automation [factory:review] (prompt)\n", 0))
        self.assertEqual((got["result"], got["detail"]), ("fail", "update automation [factory:review] (prompt)"))
        self.assertEqual(doctor.drift_probe(lambda: ("update label x in o/r (color, description)\n", 0))["result"], "fail")
        self.assertEqual(doctor.drift_probe(lambda: ("", 1))["result"], "fail")

    def test_probe_that_passes_again_closes_its_ticket_with_a_comment(self):
        gh = FakeGh(open_tickets=[(5, "Doctor: factory:facts fails"), (6, "Doctor: deploy:drift fails")])
        doctor.report_engine(REPO, [{"probe": "factory:facts", "result": "ok", "detail": ""},
                                    {"probe": "deploy:drift", "result": "fail", "detail": "x"}], gh)
        closes = [c for c in gh.calls if c[:2] == ["issue", "close"]]
        self.assertEqual([c[2] for c in closes], ["5"])
        self.assertIn("passes again", closes[0][closes[0].index("--comment") + 1])
        self.assertTrue(any(c[:3] == ["issue", "comment", "6"] for c in gh.calls))

    def test_stuck_ticket_is_listed_with_its_failing_guard(self):
        old = {"ready": "2026-01-01T00:00:00Z"}
        facts = {"stage": "ready", "attrs": ["factory:ready"], "label_at": {"factory:ready": "2026-01-01T00:00:00Z"},
                 "ci": "none", "blockers_open": 0}
        nodes = {"dev": {"when": {"stage": "in-dev"}}}
        now = datetime(2026, 1, 1, 7, tzinfo=timezone.utc)
        got = doctor.stuck_tickets(FakeGate({4: facts}), [4], [("dev", "factory:ready", 30)], nodes, now)
        self.assertEqual([n for n, _ in got], [4])
        self.assertIn("dev when.stage", got[0][1])
        soon = datetime(2026, 1, 1, 5, tzinfo=timezone.utc)
        self.assertEqual(doctor.stuck_tickets(FakeGate({4: facts}), [4], [("dev", "factory:ready", 30)], nodes, soon), [])


class SkillInstalledTest(unittest.TestCase):
    def test_skill_installed_by_factory_setup(self):
        import tempfile
        with tempfile.TemporaryDirectory() as home:
            self.assertFalse(doctor.skill_installed("tdd", home, definition_team=True))
            (Path(home) / ".agents/skills/tdd").mkdir(parents=True)
            (Path(home) / ".agents/skills/tdd/SKILL.md").write_text("x")
            self.assertTrue(doctor.skill_installed("tdd", home, definition_team=True))


if __name__ == "__main__":
    unittest.main()


class MissingPermissionTest(unittest.TestCase):
    """The doctor names the missing app permission once (#1424)."""

    def test_table(self):
        from factory_plugins.github import probes
        d = "HTTP 403: Resource not accessible by integration"
        for label, results, want in [
                ("both denied: named once", [("read:check-runs", "denied", d), ("read:commit-statuses", "denied", d)], 2),
                ("one denied", [("read:check-runs", "denied", d)], 1),
                ("a non-403 denial is left alone", [("read:check-runs", "denied", "HTTP 500")], 0),
                ("ok", [("read:check-runs", "ok", "")], 0)]:
            with self.subTest(label):
                rs = [{"probe": p, "result": r, "detail": x} for p, r, x in results]
                probes.missing_permission(rs)
                self.assertEqual(sum("lacks" in r["detail"] for r in rs), 1 if want else 0)
                if want == 2:
                    self.assertIn("`checks: read` and `statuses: read`", rs[0]["detail"])


class HealthIssueTest(unittest.TestCase):
    """offline-eval-factory Q4: one `Factory health: <env>` issue, rewritten in place, no stage label."""

    def test_creates_then_edits_only_on_change(self):
        gh = FakeGh()
        ok = [{"probe": "read:issues", "result": "ok", "detail": ""}]
        bad = [*ok, {"probe": "env:X", "result": "missing", "detail": "unset | here\nnext"}]
        doctor.health_issue(REPO, "team", ok, gh, "r1")
        create = [c for c in gh.calls if c[:2] == ["issue", "create"]]
        self.assertEqual(len(create), 1)
        self.assertNotIn("--label", create[0])
        body = create[0][create[0].index("--body") + 1]
        self.assertIn("**0 of 1 checks fail** in `team`", body)
        self.assertIn("nothing, for your information", body)
        gh.pr_items = [{"number": 10, "title": "Factory health: team", "body": body.replace("r1", "r2")}]
        gh.open_tickets = []
        gh.calls.clear()
        doctor.health_issue(REPO, "team", ok, gh, "r2")
        self.assertFalse([c for c in gh.calls if c[:2] in (["issue", "create"], ["api", "-X"])])  # same text
        doctor.health_issue(REPO, "team", bad, gh, "r3")
        patch_call = next(c for c in gh.calls if c[:3] == ["api", "-X", "PATCH"])
        self.assertTrue(patch_call[3].endswith("/issues/10"))
        self.assertIn("**1 of 2 checks fail**", patch_call[-1])
        self.assertIn("unset \\| here next", patch_call[-1])

    def test_skipped_is_shown_but_does_not_count_as_failing(self):
        body = doctor.health_body("team", [{"probe": "read:issues", "result": "ok", "detail": ""},
                                           {"probe": "read:actions-run-logs", "result": "skipped", "detail": "no run"}], "r1")
        self.assertIn("**0 of 2 checks fail**", body)
        self.assertIn("| `read:actions-run-logs` | skipped | no run |", body)
