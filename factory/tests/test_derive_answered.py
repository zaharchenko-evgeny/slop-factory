"""`derive.facts` answered: a factory comment never counts as a person's reply, on either tracker (#1630)."""
import sys
from collections import defaultdict
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import derive  # noqa: E402
from ports.records import TicketRecord  # noqa: E402

STAGES = {"ready": "factory:ready", "needs-answers": "factory:needs-answers", "triage": "factory:triage"}
RULES = derive.Rules(stages=STAGES, required={"low": [], "high": []})
MARK = "<!-- factory:from answers -->"
BOT = "jetbrains-air[bot]"


def comment(author, at, body="text", bot=False, factory=False):
    return {"author": author, "author_is_bot": bot, "author_is_factory": factory, "body": body, "at": at}


def answered(comments):
    ev = [{"kind": "labeled", "value": "factory:ready", "actor": "owner", "at": "2026-01-01T00:00:00Z"},
          {"kind": "labeled", "value": "factory:needs-answers", "actor": "owner", "at": "2026-01-01T01:00:00Z"}]
    t = TicketRecord(id=1, attrs=["factory:needs-answers"], events=ev, comments=comments,
                     can_answer=defaultdict(bool, {"owner": True}))
    return derive.facts(t, [("project", None)], RULES)[0]["answered"]


T1, T2, T3 = "2026-01-01T02:00:00Z", "2026-01-01T03:00:00Z", "2026-01-01T04:00:00Z"
CASES = [
    # YouTrack, owner token: the factory comment has the person's login and no bot flag
    ("youtrack factory comment only", [comment("owner", T1, f"[factory] q\n\n{MARK}")], False),
    ("youtrack marker with reply suffix", [comment("owner", T1, "q <!-- factory:from answers reply -->")], False),
    ("youtrack person comment, no marker", [comment("owner", T1, "my answer")], True),
    ("person answers then factory follows up", [comment("owner", T1, "a"), comment("owner", T2, f"more?\n{MARK}")], False),
    ("person writes again after follow-up", [comment("owner", T1, "a"), comment("owner", T2, f"more?\n{MARK}"),
                                             comment("owner", T3, "b")], True),
    ("factory first, then person", [comment("owner", T1, f"q {MARK}"), comment("owner", T2, "answer")], True),
    ("empty body", [comment("owner", T1, "")], True),
    ("missing body", [comment("owner", T1, None)], True),
    ("other marker text is not a factory comment", [comment("owner", T1, "<!-- factory:note -->")], True),
    # GitHub: the factory posts as the app bot
    ("github bot comment with marker", [comment(BOT, T1, f"q {MARK}", bot=True, factory=True)], False),
    ("github bot comment without marker", [comment(BOT, T1, "q", bot=True, factory=True)], False),
    ("github other bot", [comment("ci[bot]", T1, "built", bot=True)], False),
    ("github person answer", [comment("owner", T1, "answer")], True),
    ("github person answer after bot", [comment(BOT, T1, f"q {MARK}", bot=True, factory=True), comment("owner", T2, "a")], True),
    ("github bot follow-up after person", [comment("owner", T1, "a"), comment(BOT, T2, "q", bot=True, factory=True)], False),
    ("person who cannot answer", [comment("eve", T1, "hi")], False),
]


@pytest.mark.parametrize("name,comments,want", CASES, ids=[c[0] for c in CASES])
def test_answered(name, comments, want):
    assert answered(comments) is want
