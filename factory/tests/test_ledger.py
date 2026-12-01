#!/usr/bin/env python3
"""Tests for the ticket ledger. Run: uv run factory/tests/test_ledger.py"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "factory"))
import ledger  # noqa: E402
from ports.records import PrRecord, TicketRecord  # noqa: E402


def ticket():
    return TicketRecord(5, body="", comments=[
        {"id": "y1", "author": "alice", "author_is_bot": False, "author_is_factory": False, "body": "please", "at": "2026-01-01T10:00:00Z"},
        {"id": "y2", "author": "factory", "author_is_bot": True, "author_is_factory": True, "body": "[factory] ok", "at": "2026-01-01T12:00:00Z"}])


def pr():
    return PrRecord("app", 7, "h1", comments=[
        {"id": 1, "author": "coderabbitai[bot]", "author_type": "Bot", "body": "x" * 50, "at": "2026-01-01T11:00:00Z"}],
        reviews=[{"id": 2, "author": "factory", "state": "COMMENTED", "commit_id": "h1", "agent": "rev", "body": "B1",
                  "submitted_at": "2026-01-01T13:00:00Z"},
                 {"id": 3, "author": "mallory", "state": "COMMENTED", "commit_id": "h1", "agent": "rev", "body": "fake",
                  "submitted_at": "2026-01-01T13:30:00Z"}],
        review_comments=[{"id": 4, "author": "bob", "author_type": "User", "body": "nit", "at": "2026-01-01T14:00:00Z",
                          "path": "a.py", "line": 3, "commit_id": "h1"}])


class EntriesTest(unittest.TestCase):
    def test_every_author_merged_oldest_first(self):
        es = ledger.entries(ticket(), [("app", pr()), ("lib", None)], "factory")
        self.assertEqual([e["id"] for e in es], ["y1", 1, "y2", 2, 3, 4])
        self.assertEqual([e["author_kind"] for e in es], ["human", "bot", "factory", "factory", "human", "human"])
        self.assertEqual([e["kind"] for e in es], ["comment", "comment", "comment", "review", "review", "inline"])
        self.assertEqual((es[1]["where"], es[5]["path"], es[5]["head"]), ("app#7", "a.py", "h1"))

    def test_review_marker_alone_is_not_the_factory(self):
        es = ledger.entries(ticket(), [("app", pr())], None)
        self.assertEqual({e["author_kind"] for e in es if e["kind"] == "review"}, {"human"})

    def test_select_filters_and_truncates(self):
        es = ledger.entries(ticket(), [("app", pr())], "factory")
        got = ledger.select(es, since="2026-01-01T11:00:00Z", author_kinds=["bot"], max_body=10)
        self.assertEqual([(e["id"], len(e["body"]), e["body_truncated"]) for e in got], [(1, 10, True)])


class RecordsTest(unittest.TestCase):
    def test_reads_ticket_then_each_repository_pr_with_inline_comments(self):
        wants = []

        class Tracker:
            repositories, bot = {"app": None, "lib": None}, "factory"

            def read(self, subject, want=frozenset()):
                if subject.kind == "ticket":
                    return ticket()
                wants.append((subject.repo, want))
                return pr() if subject.repo == "app" else None

        t, prs, login = ledger.records(Tracker(), Tracker(), 5)
        self.assertEqual((t.id, [r for r, _ in prs], login), (5, ["app"], "factory"))
        self.assertEqual(wants, [("app", frozenset({"review_comments"}))])

    def test_a_ticket_of_no_environment_is_out_of_scope(self):
        class Scoped:
            def env_of(self, n):
                return None

        with self.assertRaises(ledger.OutOfScope):
            ledger.records(Scoped(), Scoped(), 5)


if __name__ == "__main__":
    unittest.main()
