#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml>=6"]
# ///
"""Tests for factory/factory_plugins/youtrack/store.py with a stubbed runner. Run: uv run factory/tests/test_youtrack_tracker.py"""
import copy
import json
import sys
import unittest
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import test_gate_github as contract  # noqa: E402
from factory_plugins.youtrack import provision  # noqa: E402
from factory_plugins.youtrack import store as yt  # noqa: E402

FIXTURES = HERE / "fixtures/youtrack"
ISSUE = json.loads((FIXTURES / "issue.json").read_text())
ACTIVITIES = json.loads((FIXTURES / "activities.json").read_text())


def ms(at):
    return int(datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp() * 1000)


class FakeYouTrack:
    """Enough of the REST API for the store, over one issue `T-1` (plus its blockers); records each request."""

    def __init__(self, issue=None, activities=(), comments=(), tags=("docs", "factory:approved", "factory:in-review", "risk:low")):
        self.calls, self.activities, self.comments = [], list(activities), list(comments)
        self.issue = copy.deepcopy(issue or ISSUE)
        self.tags = {t: f"id:{t}" for t in tags}

    def __call__(self, method, path, body=None):
        self.calls.append((method, path, body))
        url, q = urlsplit(path), parse_qs(urlsplit(path).query)
        parts = url.path.split("/")[2:]
        if parts[0] == "tags" and len(parts) == 1:
            return [{"id": i, "name": t} for t, i in self.tags.items() if q["query"][0] in t]
        if parts[0] != "issues":
            raise AssertionError(path)
        if len(parts) == 1:
            return []
        if len(parts) == 2 and method == "GET":
            return copy.deepcopy(self.issue)
        if len(parts) == 2:  # custom field update
            for f in body["customFields"]:
                self.issue["customFields"] = [x for x in self.issue["customFields"] if x["name"] != f["name"]]
                self.issue["customFields"].append({"name": f["name"], "value": f["value"]})
                if f["name"] == "State" and f["value"] and f["value"]["name"] == "Done":
                    self.issue["resolved"] = 1
            return {}
        if parts[2] == "activities":
            return self.activities
        if parts[2] == "comments":
            if method == "POST":
                if len(parts) == 4:  # an edit of comment parts[3]
                    next(c for c in self.comments if c["id"] == parts[3])["text"] = body["text"]
                else:
                    self.comments.append({"id": str(len(self.comments)), "text": body["text"], "created": 2, "author": {"login": "factory"}})
                return {}
            return self.comments
        if parts[2] == "tags":
            if method == "POST":
                name = next(t for t, i in self.tags.items() if i == body["id"])
                self.issue["tags"].append({"id": body["id"], "name": name})
            else:
                self.issue["tags"] = [t for t in self.issue["tags"] if t["id"] != parts[3]]
            return {}
        raise AssertionError(path)


class StoreTest(unittest.TestCase):
    def test_edit_comment_rewrites_the_comment_in_place(self):
        """#1531: a `comment` effect with `edit` posts once, then POSTs the new text to the comment's own URL."""
        from factory_plugins.github.gate import GitHubGateTracker
        fake = FakeYouTrack()
        store = yt.YouTrackTicketStore(fake, bots=["factory"])
        gate_tracker = GitHubGateTracker("o/r", contract.STAGES, "factory", tickets=store)
        e = {"ticket": "T-1", "kind": "comment", "edit": "status"}
        self.assertTrue(gate_tracker._fx_comment({**e, "value": "[factory] one"}, None))
        self.assertFalse(gate_tracker._fx_comment({**e, "value": "[factory] one", "run_id": "r2"}, None))
        self.assertTrue(gate_tracker._fx_comment({**e, "value": "[factory] two"}, None))
        self.assertEqual(len(fake.comments), 1)
        self.assertIn("two", fake.comments[0]["text"])
        self.assertIn("<!-- factory:edit status -->", fake.comments[0]["text"])
        self.assertIn("POST", [m for m, p, _ in fake.calls if p.startswith("/api/issues/T-1/comments/0")])

    def test_ticket_store_contract(self):
        def make(attrs, body, assignees, comments, events):
            issue = {"idReadable": "T-1", "summary": "t", "description": body, "resolved": None, "updated": 1,
                     "reporter": {"login": "author"}, "tags": [{"id": f"id:{a}", "name": a} for a in attrs],
                     "customFields": [{"name": "Assignee", "value": {"login": assignees[0]}}],
                     "links": [{"direction": "INWARD", "linkType": {"name": "Depend"}, "issues": [
                         {"idReadable": "T-2", "resolved": None}, {"idReadable": "T-3", "resolved": 1}]}]}
            acts = [{"timestamp": ms(e["at"]), "author": {"login": e["actor"]},
                     "category": {"id": "IssueResolvedCategory" if e["kind"] == "closed" else "TagsCategory"},
                     **({"added": True} if e["kind"] == "closed" else {"added": [{"name": e["value"]}], "removed": []})}
                    for e in events]
            cs = [{"text": c["body"], "created": ms(c["at"]), "author": {"login": c["author"]}} for c in comments]
            fake = FakeYouTrack(issue, acts, cs)
            return yt.YouTrackTicketStore(fake, bots=[contract.BOT], writers=["alice"]), "T-1"

        contract.ticket_store_contract(self, make)

    def test_events_map_tags_state_field_and_resolution_from_a_recorded_fixture(self):
        store = yt.YouTrackTicketStore(FakeYouTrack(activities=ACTIVITIES), state_field="State")
        got = [(e["kind"], e["value"], e["actor"]) for e in store.events("LME-1701")]
        self.assertEqual(got, [
            ("labeled", "factory:ready", "alice"), ("unlabeled", "factory:ready", "alice"),
            ("labeled", "factory:in-dev", "alice"), ("unlabeled", "Open", "bob"), ("labeled", "In Progress", "bob"),
            ("closed", None, "bob"), ("reopened", None, "alice")])
        self.assertEqual(store.events("LME-1701")[0]["at"], "2026-01-01T00:00:00Z")

    def test_links_read_from_a_recorded_fixture(self):
        store = yt.YouTrackTicketStore(FakeYouTrack())
        self.assertEqual(store.open_blockers("LME-1701"), ["LME-1700"])
        self.assertEqual(store.blocking("LME-1701"), [{"number": "LME-1702", "state": "open"}])
        self.assertEqual(store.parent("LME-1701"), "LME-1600")
        self.assertEqual(store.children("LME-1701"), [{"number": "LME-1703", "state": "closed", "not_planned": False,
                                                       "attrs": ["factory:done"]}])
        self.assertEqual(store.issue("LME-1701")["attrs"], ["factory:in-dev", "risk:low"])

    def test_request_shapes(self):
        fake = FakeYouTrack()
        store = yt.YouTrackTicketStore(fake, state_field="State", done_state="Done")
        calls = lambda: [(m, urlsplit(p).path, b) for m, p, b in fake.calls if m != "GET"]
        store.add_attr("LME-1701", "docs")
        store.remove_attr("LME-1701", "docs")
        store.comment("LME-1701", "hi")
        store.set_stage("LME-1701", "Review", ["In Progress"])
        store.close("LME-1701")
        self.assertEqual(calls(), [
            ("POST", "/api/issues/LME-1701/tags", {"id": "id:docs"}),
            ("DELETE", "/api/issues/LME-1701/tags/id:docs", None),
            ("POST", "/api/issues/LME-1701/comments", {"text": "hi"}),
            ("POST", "/api/issues/LME-1701", {"customFields": [{"name": "State", "$type": "StateIssueCustomField", "value": {"name": "Review"}}]}),
            ("POST", "/api/issues/LME-1701", {"customFields": [{"name": "State", "$type": "StateIssueCustomField", "value": {"name": "Done"}}]})])
        gets = [p for m, p, _ in fake.calls if m == "GET" and "/activities" not in p]
        self.assertTrue(all("fields=" in p for p in gets), gets)
        self.assertEqual(store.issue("LME-1701")["state"], "closed")

    def test_tag_stage_replaces_the_other_stage_tags_and_a_missing_tag_is_an_error(self):
        fake = FakeYouTrack()
        store = yt.YouTrackTicketStore(fake)
        self.assertTrue(store.set_stage("LME-1701", "factory:approved", ["factory:in-dev"]))
        self.assertEqual(sorted(t["name"] for t in fake.issue["tags"]), ["factory:approved", "risk:low"])
        self.assertFalse(store.set_stage("LME-1701", "factory:approved", ["factory:approved"]))
        with self.assertRaisesRegex(yt.MissingTag, "factory:nope"):
            store.add_attr("LME-1701", "factory:nope")

    def test_tickets_by_stage_queries_open_and_recently_resolved(self):
        fake = FakeYouTrack()
        yt.YouTrackTicketStore(fake).tickets_by_stage(["a:b", "c"])
        yt.YouTrackTicketStore(fake).tickets_by_stage(["c"], open_only=True)
        queries = [unquote(parse_qs(urlsplit(p).query)["query"][0]) for _, p, _ in fake.calls]
        self.assertEqual(queries, ["(tag: {a:b} or tag: {c}) and (#Unresolved or resolved date: {minus 48h} .. Now)",
                                   "(tag: {c}) and #Unresolved"])

    def test_token_comes_from_the_named_env_var_and_is_sent_as_a_bearer(self):
        import os
        from unittest.mock import patch, MagicMock
        sent = []
        resp = MagicMock()
        resp.__enter__.return_value.read.return_value = b"[]"
        with patch.dict(os.environ, {"MY_TOKEN": "secret"}), \
                patch("urllib.request.OpenerDirector.open", side_effect=lambda req, timeout=None: (sent.append(req), resp)[1]):
            store = yt.YouTrackTicketStore.from_config({"url": "https://yt.example/", "token_env": "MY_TOKEN"})
            store.comments("T-1")
        self.assertEqual((sent[0].full_url.startswith("https://yt.example/api/issues/T-1/comments?fields="),
                          sent[0].get_header("Authorization")), (True, "Bearer secret"))

    def test_redirect_does_not_forward_the_token(self):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer
        seen = []

        class Target(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.headers.get("Authorization"))
                self.send_response(200), self.end_headers(), self.wfile.write(b"[]")

            log_message = lambda *a: None

        target = HTTPServer(("127.0.0.1", 0), Target)

        class Redirect(Target):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{target.server_port}/api/issues")
                self.end_headers()

        origin = HTTPServer(("127.0.0.1", 0), Redirect)
        for s in (origin, target):
            threading.Thread(target=s.serve_forever, daemon=True).start()
        try:
            run = yt.urllib_runner(f"http://127.0.0.1:{origin.server_port}", "secret")
            with self.assertRaises(Exception):
                run("GET", "/api/issues")
        finally:
            origin.shutdown(), target.shutdown(), origin.server_close(), target.server_close()
        self.assertEqual(seen, [])

    def test_field_stage_child_gets_ready_in_the_state_field(self):
        fake = FakeYouTrack()
        store = yt.YouTrackTicketStore(fake, state_field="State")
        store._create = lambda title, body: "T-1"
        store._command = lambda *a: None
        store.open_blockers_all = lambda n: ["T-1"]
        store.create_children("T-9", [{"title": "c"}], "factory:ready")
        writes = [(m, b) for m, p, b in fake.calls if m == "POST"]
        self.assertEqual(writes, [("POST", {"customFields": [{"name": "State", "$type": "StateIssueCustomField",
                                                              "value": {"name": "factory:ready"}}]})])


class SplitLinksTest(unittest.TestCase):
    """#1650: links go through `POST /api/commands`; a failed link is reported on the ticket; a retry reuses the child."""

    class Tracker:
        def __init__(self, existing=(), fail_on=None):
            self.calls, self.comments, self.fail_on = [], [], fail_on
            self.existing = list(existing)  # issues the searches find: {idReadable, summary, description, linked}
            self.stored = {}

        def __call__(self, method, path, body=None):
            self.calls.append((method, path, body))
            url = urlsplit(path)
            if url.path == "/api/commands":
                if self.fail_on and self.fail_on in body["query"]:
                    raise RuntimeError("404 boom")
                return {}
            if url.path == "/api/tags":
                return [{"id": "tag-1", "name": "triage"}] if method == "GET" else {}
            if method == "GET" and url.path == "/api/issues":
                q = unquote(parse_qs(url.query)["query"][0])
                if q.startswith("subtask of:"):
                    return [e for e in self.existing if e.get("linked")]
                if q.startswith("{<!--"):
                    return [e for e in self.existing if "factory:child" in e.get("description", "")]
                return []
            if method == "POST" and url.path == "/api/issues":
                return {"idReadable": f"T-{10 + len(self.stored)}"}
            if url.path.endswith("/comments"):
                self.comments.append(body["text"])
                return {}
            if method == "GET":
                return {"links": [], "customFields": [], "tags": []}
            return {}

    def store(self, **kw):
        t = self.Tracker(**kw)
        s = yt.YouTrackTicketStore(t, project="T")
        s.set_stage = lambda *a: True
        s.open_blockers_all = lambda n: []
        return t, s

    def commands(self, t):
        return [b for m, p, b in t.calls if p == "/api/commands"]

    def test_links_post_to_commands_never_execute(self):
        t, s = self.store()
        s.create_children("T-1", [{"title": "a"}, {"title": "b", "after": [1]}], "factory:ready")
        self.assertEqual(self.commands(t), [
            {"query": "subtask of T-1", "issues": [{"idReadable": "T-10"}]},
            {"query": "depends on T-10", "issues": [{"idReadable": "T-1"}]},
            {"query": "subtask of T-1", "issues": [{"idReadable": "T-10"}]},
            {"query": "depends on T-10", "issues": [{"idReadable": "T-10"}]},
            {"query": "depends on T-10", "issues": [{"idReadable": "T-1"}]}])
        self.assertFalse([p for m, p, b in t.calls if "execute" in p])

    def test_park_links_through_commands(self):
        t, s = self.store()
        s.park("T-1", "lint", "triage")
        self.assertEqual(self.commands(t)[-1]["query"], "depends on T-10")
        self.assertEqual(self.commands(t)[-1]["issues"], [{"idReadable": "T-1"}])

    def test_failed_link_comments_on_the_ticket_and_raises(self):
        t, s = self.store(fail_on="subtask of")
        with self.assertRaises(RuntimeError):
            s.create_children("T-1", [{"title": "a"}, {"title": "b"}], "factory:ready")
        self.assertEqual(len(t.comments), 1)
        for word in ("T-10", "subtask of T-1", "404 boom"):
            self.assertIn(word, t.comments[0])
        self.assertEqual(len(self.commands(t)), 1)  # the second child was never made

    def test_retry_reuses_an_unlinked_child_and_links_it(self):
        mark = yt.CHILD_MARK.format(n="T-1")
        cases = {"unlinked": dict(linked=False), "linked": dict(linked=True)}
        for name, kw in cases.items():
            with self.subTest(name):
                t, s = self.store(existing=[{"idReadable": "T-7", "summary": "a", "description": f"x\n\n{mark}", **kw}])
                s.create_children("T-1", [{"title": "a"}], "factory:ready")
                self.assertFalse([1 for m, p, b in t.calls if m == "POST" and p.startswith("/api/issues?")])  # no new child
                subtasks = [b for b in self.commands(t) if b["query"].startswith("subtask of")]
                self.assertEqual(subtasks, [] if kw["linked"] else [{"query": "subtask of T-1", "issues": [{"idReadable": "T-7"}]}])

    def test_a_child_marked_for_another_parent_is_not_reused(self):
        other = yt.CHILD_MARK.format(n="T-2")
        t, s = self.store(existing=[{"idReadable": "T-7", "summary": "a", "description": other, "linked": False}])
        s.create_children("T-1", [{"title": "a"}], "factory:ready")
        self.assertEqual(self.commands(t)[0]["issues"], [{"idReadable": "T-10"}])


class StateFieldTest(unittest.TestCase):
    """#1260: the stage is mirrored into State, a person's State can stop the work, an outcome fills Effort."""
    MIRROR = {"in-dev": "In progress", "in-review": "Reviewing", "blocked": "Wait for reply"}
    STAGES = {"in-dev": "factory:in-dev", "in-review": "factory:in-review", "blocked": "factory:blocked"}

    def store(self, activities=()):
        fake = FakeYouTrack(activities=activities, tags=("factory:in-dev", "factory:in-review", "factory:blocked", "risk:low"))
        return fake, yt.YouTrackTicketStore(fake, state_mirror=self.MIRROR, bots=["factory-bot"])

    def writes(self, fake):
        return [(m, urlsplit(p).path, b) for m, p, b in fake.calls if m != "GET"]

    def test_a_stage_change_writes_the_tag_and_the_state_and_a_repeat_writes_nothing(self):
        from types import SimpleNamespace
        from factory_plugins.youtrack import effects as yt_effects
        fake, store = self.store()
        system = SimpleNamespace(stages=self.STAGES, tickets=store)
        e = {"ticket": "LME-1701", "kind": "stage", "value": "in-review"}
        self.assertTrue(yt_effects.stage(system, dict(e), {}))
        self.assertIn(("POST", "/api/issues/LME-1701/tags", {"id": "id:factory:in-review"}), self.writes(fake))
        self.assertIn(("POST", "/api/issues/LME-1701", {"customFields": [
            {"name": "State", "$type": "StateIssueCustomField", "value": {"name": "Reviewing"}}]}), self.writes(fake))
        before = len(self.writes(fake))
        self.assertFalse(yt_effects.stage(system, dict(e), {}))
        self.assertEqual(len(self.writes(fake)), before)
        self.assertTrue(yt_effects.stage(system, {**e, "value": "blocked", "mirror": False}, {}))
        self.assertEqual(store.field_value("LME-1701", "State"), "Reviewing")  # a rule's `blocked` keeps the State

    def rules(self, author):
        acts = [{"timestamp": 5, "author": {"login": author}, "category": {"id": "CustomFieldCategory"},
                 "field": {"name": "State"}, "added": [{"name": "Won't fix"}], "removed": [{"name": "Open"}]}]
        fake, store = self.store(acts)
        store.tickets_by_stage = lambda attrs, open_only=False: ["LME-1701"]
        closed, applied = [], []
        tracker = __import__("types").SimpleNamespace(tickets=store, apply=applied.append,
                                                      close_prs=lambda n, note: closed.append((n, note)) or True)
        from factory_plugins.youtrack import state
        results = state.apply_rules(tracker, {"Won't fix": "stop", "To be discussed": "blocked"}, self.STAGES)
        return fake, results, closed

    def test_wont_fix_by_a_person_removes_the_stage_tag_and_closes_the_pr(self):
        fake, results, closed = self.rules("alice")
        self.assertEqual([(r["rule"], r["stage"]) for r in results], [("stop", "in-dev")])
        self.assertEqual([m for m, p, _ in self.writes(fake) if "/tags/" in p], ["DELETE"])  # the stage tag (fixture id)
        self.assertNotIn("factory:in-dev", [t["name"] for t in fake.issue["tags"]])
        self.assertEqual([n for n, _ in closed], ["LME-1701"])
        self.assertIn("State is Won't fix", closed[0][1])

    def test_a_gate_write_does_not_wake_the_rule(self):
        fake, results, closed = self.rules("factory-bot")
        self.assertEqual((results, closed, self.writes(fake)), ([], [], []))

    def test_a_rule_on_a_mirrored_value_is_rejected(self):
        from factory_plugins.youtrack import state
        defn = {"factory": {"tracker": {"state_mirror": {"ready": "Open"}, "state_rules": {"Open": "stop", "Obsolete": "drop"}}},
                "workflow": {"nodes": {"intake": {"outcomes": {"ready": {"effects": [{"field": {"name": "Effort"}}]}}}}}}
        errs = state.definition_errors(defn)
        self.assertEqual(len(errs), 3, errs)  # Open is mirrored, `drop` is no action, the field effect has no `from`

    def test_effort_is_written_from_the_size_estimate_and_never_overwritten(self):
        from types import SimpleNamespace
        from factory_plugins.youtrack import effects as yt_effects
        spec = {"name": "Effort", "from": "size_estimate", "sizes": {"XS": 50, "S": 150, "M": 400, "L": 1000, "XL": None}}
        e = {"kind": "field", "ticket": "LME-1701", "value": spec}
        for estimate, size in (("~40", "XS"), ("~120", "S"), ("399", "M"), ("~1000", "XL")):
            moved, _ = yt_effects.resolve_field([dict(e)], "intake", {"size_estimate": estimate}, {}, None, {}, "LME-1701")
            self.assertEqual(moved[0]["value"], {"name": "Effort", "value": size})
        fake, store = self.store()
        system = SimpleNamespace(stages=self.STAGES, tickets=store)
        effort = {"kind": "field", "ticket": "LME-1701", "value": {"name": "Effort", "value": "S"}}
        self.assertTrue(yt_effects.field(system, effort, {}))
        self.assertEqual(store.field_value("LME-1701", "Effort"), "S")
        self.assertFalse(yt_effects.field(system, {**effort, "value": {"name": "Effort", "value": "L"}}, {}))  # set: kept
        self.assertEqual(store.field_value("LME-1701", "Effort"), "S")

    def test_doctor_reports_a_mapped_state_value_the_project_lacks(self):
        from factory_plugins.youtrack import probes

        def run(method, path, body=None):
            if "/api/admin/projects?" in path:
                return [{"id": "p1", "shortName": "LME"}]
            if path.startswith("/api/tags"):
                return []
            return [{"field": {"name": "State"}, "bundle": {"values": [{"name": "Open"}, {"name": "In progress"}]}}]
        settings = {"tracker": {"adapter": "youtrack", "url": "https://yt", "project": "LME",
                                "state_mirror": {"ready": "Open", "in-review": "Reviewing"}}}
        got = {r["probe"]: r["result"] for r in probes.youtrack_probes(settings, [], {"YOUTRACK_TOKEN": "t"}, yt_run=run)}
        self.assertEqual((got["youtrack:field:State=Open"], got["youtrack:field:State=Reviewing"]), ("ok", "missing"))


class TrackerFromConfigTest(unittest.TestCase):
    """#1069: the youtrack plugin's tracker is the vcs's gate tracker over the YouTrack store, built from a tracker
    config block."""

    def descriptor(self, **tracker):
        import shutil
        import tempfile
        import yaml
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        desc = {**contract.CONFIG, "code_host": {"repository": "o/code"},
                "tracker": {**contract.CONFIG["tracker"], "adapter": "youtrack", "url": "https://yt.example",
                            "project": "LME", **tracker}}
        path = Path(d, "factory.descriptor.yaml")
        path.write_text(yaml.safe_dump(desc))
        return path, desc

    def test_tickets_in_youtrack_and_pull_requests_on_the_code_host(self):
        from factory_plugins.youtrack.gate import YouTrackTracker
        path, _ = self.descriptor(bot_logins=["factory[bot]"])
        t = YouTrackTracker.from_config(path, run=lambda *a, **k: "", yt_run=FakeYouTrack())
        self.assertIsInstance(t, contract.GitHubGateTracker)
        self.assertIsInstance(t.tickets, yt.YouTrackTicketStore)
        self.assertEqual((t.repo, t.pr_repo, t.tickets.project, t.tickets.bots), ("o/code", "o/code", "LME", {"factory[bot]"}))
        self.assertEqual((t.state_kinds, t.command_kinds), (("field", "tag"), ("tag", "pr_label")))

    def test_a_tracker_block_names_the_youtrack_project(self):
        from factory_plugins.youtrack.gate import YouTrackTracker
        path, desc = self.descriptor()
        block = {**desc["tracker"], "project": "OPS", "done_state": "Closed"}
        t = YouTrackTracker.from_config(path, run=lambda *a, **k: "", tracker=block, yt_run=FakeYouTrack())
        self.assertEqual((t.tickets.project, t.tickets.done_state), ("OPS", "Closed"))

    def test_a_code_host_repository_is_required(self):
        import yaml
        from factory_plugins.youtrack.gate import YouTrackTracker
        path, desc = self.descriptor()
        path.write_text(yaml.safe_dump({k: v for k, v in desc.items() if k != "code_host"}))
        with self.assertRaisesRegex(ValueError, "code_host.repository is required with tracker.adapter youtrack"):
            YouTrackTracker.from_config(path, run=lambda *a, **k: "", yt_run=FakeYouTrack())


class LinkedProjectTest(unittest.TestCase):
    """#981: with `tracker.projects`, a ticket's repository comes from its YouTrack project."""

    def store(self, project, **kw):
        issue = copy.deepcopy(ISSUE)
        issue["project"] = {"shortName": project} if project else None
        fake = FakeYouTrack(issue, tags=("factory:ready", "factory:ready-api", "factory:ready-web"))
        return fake, yt.YouTrackTicketStore(fake, projects={"API": "o/api", "WEB": "O/Web"}, repositories=["api", "web"],
                                            full_names={"o/api": "api", "o/web": "web"}, **kw)

    def test_ticket_repository_from_linked_project(self):
        for project, want in (("API", "api"), ("WEB", "web"), ("api", None), ("OPS", None), (None, None)):
            repo, reason = self.store(project)[1].repository("T-1")
            if want:
                self.assertEqual((repo, reason), (want, None))
                self.assertEqual(self.store(project)[1].ticket_repositories("T-1"), [want])
            else:  # the short name is case-sensitive; an unlinked or missing project names itself
                self.assertIsNone(repo)
                self.assertIn(f"project {project!r} is not linked", reason)
                with self.assertRaisesRegex(ValueError, f"project {project!r} is not linked"):
                    self.store(project)[1].ticket_repositories("T-1")
        self.assertIsNone(yt.YouTrackTicketStore(FakeYouTrack()).ticket_repositories("T-1"))  # no links: the body decides

    def test_a_project_linked_to_another_repository_is_named(self):
        fake = FakeYouTrack({**copy.deepcopy(ISSUE), "project": {"shortName": "OPS"}})
        store = yt.YouTrackTicketStore(fake, projects={"OPS": "o/ops"}, repositories=["api", "web"])
        self.assertEqual(store.repository("T-1"), (None, "project 'OPS' links o/ops, not one of api, web"))

    def test_linked_project_names_the_repository_tag_over_the_repository_field(self):
        """The project's repository name (`api`), not `owner/repo` nor the field, names the stage tag `factory:ready-api`."""
        fake, store = self.store("API", repository_field="Repository", repo_stages=["factory:ready"])
        fake.issue["tags"], fake.issue["customFields"] = [], [{"name": "Repository", "value": {"name": "web"}}]
        self.assertTrue(store.set_stage("LME-1701", "factory:ready", []))
        self.assertEqual([t["name"] for t in fake.issue["tags"]], ["factory:ready-api"])
        self.assertEqual(store.issue("LME-1701")["attrs"], ["factory:ready"])

    def test_gate_reads_the_ticket_repositories_from_the_linked_project(self):
        import yaml
        from factory_plugins.youtrack.gate import YouTrackTracker
        path, desc = TrackerFromConfigTest.descriptor(self, projects={"API": "o/api"})
        desc["repositories"] = [{"name": "code", "url": "https://github.com/o/code", "role": "primary"},
                                {"name": "api", "url": "https://github.com/o/api", "role": "project"}]
        path.write_text(yaml.safe_dump(desc))
        for project, body, want in (("API", "", ["api"]), ("API", "repositories: code", ["api"])):
            fake = FakeYouTrack({**copy.deepcopy(ISSUE), "project": {"shortName": project}})
            t = YouTrackTracker.from_config(path, run=lambda *a, **k: "", yt_run=fake)
            self.assertEqual(t.ticket_repositories("T-1", body), want)
        fake = FakeYouTrack({**copy.deepcopy(ISSUE), "project": {"shortName": "OPS"}})
        with self.assertRaisesRegex(ValueError, "project 'OPS' is not linked"):
            YouTrackTracker.from_config(path, run=lambda *a, **k: "", yt_run=fake).ticket_repositories("T-1", "")
        desc["tracker"].pop("projects")
        path.write_text(yaml.safe_dump(desc))
        t = YouTrackTracker.from_config(path, run=lambda *a, **k: "", yt_run=FakeYouTrack())
        self.assertEqual(t.ticket_repositories("T-1", "repositories: code, api"), ["code", "api"])  # the body line


class RepositoryTagsTest(unittest.TestCase):
    """#896: the stages that wake a per-repository node are tags `<tag>-<repo>`, the repository is a ticket field."""

    def store(self, repo="api", **kw):
        issue = copy.deepcopy(ISSUE)
        issue["tags"] = []
        issue["customFields"] = [{"name": "Repository", "value": {"name": repo}}] if repo else []
        fake = FakeYouTrack(issue, tags=("factory:ready", "factory:ready-api", "factory:ready-web"))
        return fake, yt.YouTrackTicketStore(fake, repository_field="Repository", repo_stages=["factory:ready"],
                                            repositories=["api", "web"], **kw)

    def test_set_stage_writes_the_repository_tag_and_reads_it_back_as_the_stage(self):
        fake, store = self.store()
        self.assertTrue(store.set_stage("LME-1701", "factory:ready", []))
        self.assertEqual([t["name"] for t in fake.issue["tags"]], ["factory:ready-api"])
        self.assertEqual(store.issue("LME-1701")["attrs"], ["factory:ready"])
        self.assertFalse(store.set_stage("LME-1701", "factory:ready", ["factory:ready"]))

    def test_a_later_stage_removes_the_repository_tag(self):
        fake, store = self.store()
        store.set_stage("LME-1701", "factory:ready", [])
        fake.tags["factory:in-dev"] = "id:factory:in-dev"
        self.assertTrue(store.set_stage("LME-1701", "factory:in-dev", ["factory:ready"]))
        self.assertEqual([t["name"] for t in fake.issue["tags"]], ["factory:in-dev"])

    def test_a_ticket_without_the_field_or_with_an_unknown_value_is_blocked_by_name(self):
        for repo, want in ((None, "is empty"), ("other", "holds 'other'")):
            fake, store = self.store(repo)
            self.assertRegex(store.repository("LME-1701")[1], f"'Repository' {want}")
            with self.assertRaisesRegex(yt.MissingRepository, "'Repository'"):
                store.set_stage("LME-1701", "factory:ready", [])
            self.assertEqual(fake.issue["tags"], [])

    def test_tickets_by_stage_queries_every_repository_tag(self):
        fake, store = self.store()
        store.tickets_by_stage(["factory:ready"], open_only=True)
        self.assertEqual(unquote(parse_qs(urlsplit(fake.calls[-1][1]).query)["query"][0]),
                         "(tag: {factory:ready-api} or tag: {factory:ready-web}) and #Unresolved")

    def test_create_children_sets_the_repository_field_and_links_by_after(self):
        fake, store = self.store()
        ids, cmds = iter(["T-2", "T-3"]), []
        store._create = lambda title, body, tags=(), repo=None: (cmds.append(("create", title, repo)), next(ids))[1]
        store._command = lambda n, q: cmds.append((n, q))
        store.open_blockers_all = lambda n: []
        store.set_stage = lambda *a: True
        store.create_children("T-1", [{"title": "w", "repo": "web", "after": ["api"]}, {"title": "a", "repo": "api"}],
                              "factory:ready")
        self.assertEqual(cmds, [("create", "a", "api"), ("T-2", "subtask of T-1"), ("T-1", "depends on T-2"),
                                ("create", "w", "web"), ("T-3", "subtask of T-1"), ("T-3", "depends on T-2"),
                                ("T-1", "depends on T-3")])

    def test_create_children_links_by_one_based_position_in_after(self):
        fake, store = self.store()
        ids, cmds = iter(["T-2", "T-3"]), []
        store._create = lambda title, body, tags=(), repo=None: (cmds.append(("create", title, repo)), next(ids))[1]
        store._command = lambda n, q: cmds.append((n, q))
        store.open_blockers_all = lambda n: []
        store.set_stage = lambda *a: True
        store.create_children("T-1", [{"title": "a", "repo": "api"}, {"title": "w", "repo": "web", "after": [1]}],
                              "factory:ready")
        self.assertIn(("T-3", "depends on T-2"), cmds)


class TagInventoryTest(unittest.TestCase):
    def test_lists_creates_and_deletes_factory_tags_but_preserves_others(self):
        calls = []

        def run(method, path, body=None):
            calls.append((method, path, body))
            return [{"id": "1", "name": "factory:old"}, {"id": "2", "name": "bug"}] if method == "GET" else {}
        store = yt.YouTrackTicketStore(run)
        self.assertEqual(store.list_tags(), {"factory:old": "1", "bug": "2"})
        store.create_tag("factory:ready")
        store.delete_tag("factory:old", ["factory:"])
        with self.assertRaises(ValueError):
            store.delete_tag("bug", ["factory:"])
        self.assertEqual([c for c in calls if c[0] != "GET"],
                         [("POST", "/api/tags?fields=id,name", {"name": "factory:ready"}), ("DELETE", "/api/tags/1", None)])

    def test_used_outside_project_queries_other_projects_and_is_conservative_without_a_project(self):
        calls = []

        def run(method, path, body=None):
            calls.append(path)
            return [{"idReadable": "X-1"}]
        self.assertTrue(yt.YouTrackTicketStore(run, project="LME").used_outside_project("factory:old"))
        self.assertIn("project%3A%20-%7BLME%7D", calls[0])
        self.assertTrue(yt.YouTrackTicketStore(run).used_outside_project("factory:old"))
        self.assertEqual(len(calls), 1)
        self.assertFalse(yt.YouTrackTicketStore(lambda *a, **k: [], project="LME").used_outside_project("factory:old"))


class FieldInventoryTest(unittest.TestCase):
    BASE = "/api/admin/customFieldSettings/bundles/state/b1/values"

    def store(self, field="State"):
        calls = []

        def run(method, path, body=None):
            calls.append((method, path, body))
            if path.startswith("/api/admin/projects?"):
                return [{"id": "0-1", "shortName": "LME"}]
            if method == "GET":
                return [{"field": {"name": field}, "bundle": {"id": "b1", "values": [
                    {"id": "1", "name": "factory:old", "isResolved": False}, {"id": "2", "name": "Open"}]}}]
            return {}
        return yt.YouTrackTicketStore(run, project="LME"), calls

    def test_lists_creates_updates_and_deletes_factory_values_but_preserves_others(self):
        store, calls = self.store()
        self.assertEqual(store.list_field_values("State"), {"factory:old": {"id": "1", "resolved": False}, "Open": {"id": "2", "resolved": None}})
        store.create_field_value("State", "factory:ready", False)
        store.update_field_value("State", "factory:old", True)
        store.delete_field_value("State", "factory:old", ["factory:"])
        with self.assertRaises(ValueError):
            store.delete_field_value("State", "Open", ["factory:"])
        self.assertEqual([c for c in calls if c[0] != "GET"], [
            ("POST", self.BASE + "?fields=id,name", {"name": "factory:ready", "isResolved": False}),
            ("POST", self.BASE + "/1?fields=id,name", {"isResolved": True}),
            ("DELETE", self.BASE + "/1", None)])

    def test_missing_field_is_an_error_and_no_field_is_created(self):
        store, calls = self.store(field="Other")
        with self.assertRaises(yt.MissingField):
            store.list_field_values("State")
        with self.assertRaises(yt.MissingField):
            store.create_field_value("State", "factory:ready")
        self.assertEqual([c for c in calls if c[0] != "GET"], [])


if __name__ == "__main__":
    unittest.main()


class TagColorTest(unittest.TestCase):
    """#1363: tags get the palette color nearest to the planned hex; an owned tag of another color is recolored."""
    TRACKER = {"url": "https://y.example", "project": "LME"}

    def plan(self, tags, specs, owned=("factory:",)):
        return {"tags": tags, "tag_specs": specs, "owned_tag_prefixes": list(owned), "tag_tracker": self.TRACKER}

    def runner(self, have):
        calls = []

        def run(method, path, body=None):
            calls.append((method, path, body))
            if method == "GET" and path.startswith("/api/tags"):
                return [{"id": f"id:{n}", "name": n,  # `have` is {name: background}, as YouTrack returns it
                         **({"color": {"id": yt.TAG_COLORS[c], "background": "#" + c.upper()}} if c else {})}
                        for n, c in have.items()]
            return [] if method == "GET" else {}
        return run, calls

    def test_the_palette_is_the_live_one(self):  # read from youtrack.jetbrains.com (#1363)
        self.assertEqual(len(yt.TAG_COLORS), 35)
        self.assertEqual((yt.TAG_COLORS["1f8039"], yt.TAG_COLORS["315fbd"], yt.TAG_COLORS["27282e"]), ("3", "4", "35"))

    def test_tag_color_is_the_nearest_palette_color_and_none_without_a_valid_hex(self):
        for c in yt.TAG_COLORS:
            self.assertEqual((yt.tag_color(c), yt.tag_color("#" + c.upper())), (c, c))
        self.assertEqual(yt.tag_color("1d76db"), "3574f0")  # labels.colors.stages.in-dev
        for bad in (None, "", "zzzzzz", "fff", 5):
            self.assertIsNone(yt.tag_color(bad), bad)

    def test_a_created_stage_tag_carries_the_nearest_palette_color(self):
        run, calls = self.runner({})
        prov = provision.Provisioner(self.plan(["factory:in-dev"], {"factory:in-dev": "1d76db"}), run)
        self.assertEqual(prov.dry_run(), ["create tag factory:in-dev (#3574f0) in YouTrack"])
        self.assertEqual(prov.write(), ["created tag factory:in-dev (#3574f0) in YouTrack"])
        self.assertEqual([c for c in calls if c[0] == "POST"],
                         [("POST", "/api/tags?fields=id,name", {"name": "factory:in-dev", "color": {"id": "29"}})])

    def test_a_tag_with_no_mapped_color_is_created_without_a_color_field(self):
        for specs in ({}, {"factory:x": None}, {"factory:x": "not-a-color"}):
            run, calls = self.runner({})
            provision.Provisioner(self.plan(["factory:x"], specs), run).write()
            self.assertEqual([c[2] for c in calls if c[0] == "POST"], [{"name": "factory:x"}], specs)

    def test_an_owned_tag_of_another_color_is_recolored_once_in_dry_run_and_write(self):
        run, calls = self.runner({"factory:in-dev": "893e13", "factory:ready": None})
        plan = self.plan(["factory:in-dev", "factory:ready"], {"factory:in-dev": "1d76db", "factory:ready": "c2e0c6"})
        prov = provision.Provisioner(plan, run)
        ready = yt.tag_color("c2e0c6")
        self.assertEqual(prov.dry_run(), ["recolor tag factory:in-dev (#3574f0) in YouTrack",
                                          f"recolor tag factory:ready (#{ready}) in YouTrack"])
        self.assertEqual([c for c in calls if c[0] != "GET"], [])
        prov.write()
        self.assertEqual([c for c in calls if c[0] == "POST"],
                         [("POST", "/api/tags/id:factory:in-dev?fields=id", {"color": {"id": "29"}}),
                          ("POST", "/api/tags/id:factory:ready?fields=id", {"color": {"id": yt.TAG_COLORS[ready]}})])

    def test_a_tag_that_has_the_planned_color_is_left_alone(self):
        run, calls = self.runner({"factory:in-dev": "3574f0"})
        prov = provision.Provisioner(self.plan(["factory:in-dev"], {"factory:in-dev": "1d76db"}), run)
        self.assertEqual((prov.dry_run(), prov.write()), ([], []))

    def test_a_tag_outside_the_owned_prefixes_is_never_recolored(self):
        run, calls = self.runner({"bug": "893e13", "factory:a": "893e13"})
        prov = provision.Provisioner(self.plan(["bug", "factory:a"], {"bug": "ff0000", "factory:a": "ff0000"}), run)
        self.assertEqual(prov.dry_run(), [f"recolor tag factory:a (#{yt.tag_color('ff0000')}) in YouTrack"])
        with self.assertRaises(ValueError):
            yt.YouTrackTicketStore(run).recolor_tag("bug", "b95716", ["factory:"])
        run, calls = self.runner({"bug": "893e13"})
        self.assertEqual(provision.Provisioner(self.plan(["bug"], {"bug": "ff0000"}, owned=()), run).dry_run(), [])

    def test_a_tag_another_project_uses_is_not_recolored(self):  # tags are account-wide
        def run(method, path, body=None):
            if method == "GET" and path.startswith("/api/tags"):
                return [{"id": "id:factory:a", "name": "factory:a", "color": {"id": "1", "background": "#893E13"}}]
            return [{"idReadable": "OTHER-1"}] if method == "GET" and path.startswith("/api/issues") else {}
        prov = provision.Provisioner(self.plan(["factory:a"], {"factory:a": "1d76db"}), run)
        self.assertEqual((prov.dry_run(), prov.write()), ([], []))

    def test_recolor_reuses_the_listed_tag_id(self):
        run, calls = self.runner({"factory:in-dev": "893e13"})
        provision.Provisioner(self.plan(["factory:in-dev"], {"factory:in-dev": "1d76db"}), run).write()
        self.assertEqual(len([c for c in calls if c[0] == "GET" and c[1].startswith("/api/tags")]), 1)


class ListTagsPagingTest(unittest.TestCase):  # list_tags pages past the first 1000
    def test_finds_a_tag_past_the_first_page(self):
        import re as _re
        names = [f"t{i}" for i in range(2500)] + ["risk:low"]

        def run(method, path, body=None):
            skip = int((_re.search(r"\$skip=(\d+)", path) or [0, 0])[1])
            return [{"id": f"id-{n}", "name": n} for n in names[skip:skip + 1000]]
        store = yt.YouTrackTicketStore(run)
        self.assertEqual(store.list_tags()["risk:low"], "id-risk:low")
        self.assertEqual(len(store.list_tags()), 2501)


class BeginEventTest(unittest.TestCase):  # #1321: `factory begin --issue LME-7` writes the id as the number
    def test_a_youtrack_ticket_id_is_the_ticket(self):
        import gate
        for extra in ({}, {"repository": {"full_name": "o/app"}}):
            got = gate.from_trigger({"eventType": "issue.event", "issue": {"number": "LME-7"}, **extra})
            self.assertEqual(got["ticket"], "LME-7")

    def test_other_text_is_still_refused(self):
        import gate
        with self.assertRaises(gate.MissingNumber):
            gate.from_trigger({"eventType": "issue.event", "issue": {"number": "seven"}})


class HttpErrorDetailTest(unittest.TestCase):  # #1323: the error names the failing request, never the token
    def test_a_403_names_the_method_path_and_body(self):
        import io
        import urllib.error
        from unittest import mock
        from factory_plugins.youtrack import store as yt_store
        err = urllib.error.HTTPError("https://yt/api/issues/LME-7/comments?fields=id", 403, "Forbidden", {},
                                     io.BytesIO(b'{"error":"Forbidden","error_description":"no Create Comment"}'))
        with mock.patch.object(yt_store._OPENER, "open", side_effect=err):
            run = yt_store.urllib_runner("https://yt", "perm-secret")
            with self.assertRaises(urllib.error.HTTPError) as got:
                run("POST", "/api/issues/LME-7/comments?fields=id", {"text": "x"})
        text = str(got.exception)
        self.assertIn("POST /api/issues/LME-7/comments", text)
        self.assertIn("no Create Comment", text)
        self.assertNotIn("perm-secret", text)


class TriggerFiltersTest(unittest.TestCase):  # #1327: Air's YouTrack triggers take no custom field filter
    def test_a_scoped_block_filters_by_project_only(self):
        from factory_plugins.youtrack import contract
        block = {"project": "LME", "scope": {"field": "Subsystem", "value": "Harbor"}}
        self.assertEqual(contract.TRACKER.filters(block), {"youtrack": {"projectShortName": "LME"}})
