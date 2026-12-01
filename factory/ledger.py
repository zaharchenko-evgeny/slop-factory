"""The ledger of a ticket: every comment and review on it and its pull requests, from every author, oldest first.

It is derived, never stored: the ticket's record from its tracker (GitHub, YouTrack) and each PR's record from the vcs
(conversation comments, reviews, inline review comments) merge into one list of entries. Every author is kept;
`author_kind` (factory|bot|human) says who wrote it, so a reader filters and never mistakes another bot's text for a
factory fact. Verdicts stay in the factory review marker, never in this list.

Usage: factory ledger <ticket> [--since ISO] [--author-kind factory,bot,human] [--kind comment,review,inline]
                               [--max-body N] [--jsonl]
"""
import argparse
import json

from gate_port import ticket_repositories
from ports.system import Subject
from scopes import OutOfScope

KINDS = ("comment", "review", "inline")
AUTHOR_KINDS = ("factory", "bot", "human")


def author_kind(c):
    return "factory" if c.get("author_is_factory") else "bot" if c.get("author_is_bot") or c.get("bot") \
        or c.get("author_type") == "Bot" or str(c.get("author") or "").endswith("[bot]") else "human"


def entries(ticket, prs, factory_login=None, host="tracker"):
    """The entries of a TicketRecord and its [(repo, PrRecord|None)], oldest first; ties keep source order.
    A review is the factory's only when `factory_login` wrote it: its marker alone is no proof (ADR-0028)."""
    out = [{"id": c.get("id"), "host": host, "where": "ticket", "kind": "comment", "at": c.get("at") or "",
            "author": c.get("author"), "author_kind": author_kind(c), "body": c.get("body") or "", "url": c.get("url")}
           for c in ticket.comments]
    for repo, pr in prs:
        if pr is None:
            continue
        where = f"{repo}#{pr.number}" if repo else f"#{pr.number}"
        base = {"host": "vcs", "where": where, "pr": pr.number, "repo": repo}
        out += [{**base, "id": c.get("id"), "kind": "comment", "at": c.get("at") or "", "author": c.get("author"),
                 "author_kind": author_kind(c), "body": c.get("body") or "", "url": c.get("url")} for c in pr.comments]
        out += [{**base, "id": r.get("id"), "kind": "review", "at": r.get("submitted_at") or "", "author": r.get("author"),
                 "author_kind": "factory" if factory_login and r.get("author") == factory_login else author_kind(r), "state": r.get("state"),
                 "head": r.get("commit_id"), "body": r.get("body") or ""} for r in pr.reviews]
        out += [{**base, "id": c.get("id"), "kind": "inline", "at": c.get("at") or "", "author": c.get("author"),
                 "author_kind": author_kind(c), "path": c.get("path"), "line": c.get("line"), "head": c.get("commit_id"),
                 "body": c.get("body") or "", "url": c.get("url")} for c in pr.review_comments or []]
    return sorted(out, key=lambda e: e["at"])  # stable: equal times keep ticket, then PR order


def records(tracker, vcs, n):
    """(TicketRecord, [(repo, PrRecord|None)], factory login) of ticket `n`, read the way the gate reads its facts."""
    if hasattr(tracker, "env_of"):  # scopes.ScopedTracker: the systems of the ticket's environment
        env = tracker.env_of(n)
        if env is None:
            raise OutOfScope(n)
        tracker, vcs = tracker.systems(env)
    prs_on = vcs if any(x.target == "pr" for x in getattr(vcs, "effects", ()) or ()) else tracker
    scope = getattr(tracker, "scope", None)
    ticket = tracker.read(Subject("ticket", n, scope=scope))
    names = list(getattr(tracker, "repositories", None) or {"primary": None})
    repos = tracker.ticket_repositories(n, ticket.body) if hasattr(tracker, "ticket_repositories") else \
        ticket_repositories(ticket.body, names, names[0])
    prs = [(name, prs_on.read(Subject("pr", n, name), frozenset({"review_comments"}))) for name in repos]
    return ticket, prs, getattr(prs_on, "bot", None)


def select(items, since=None, kinds=KINDS, author_kinds=AUTHOR_KINDS, max_body=None):
    out = []
    for e in items:
        if (since and e["at"] < since) or e["kind"] not in kinds or e["author_kind"] not in author_kinds:
            continue
        if max_body and len(e["body"]) > max_body:
            e = {**e, "body": e["body"][:max_body], "body_truncated": True}
        out.append(e)
    return out


def main(argv, systems):
    """`systems()` gives the (tracker, vcs) of the team config (gate.systems)."""
    p = argparse.ArgumentParser(prog="factory ledger")
    from cli import ticket_ref
    p.add_argument("ticket", type=ticket_ref)
    p.add_argument("--since")
    p.add_argument("--kind", default=",".join(KINDS))
    p.add_argument("--author-kind", default=",".join(AUTHOR_KINDS))
    p.add_argument("--max-body", type=int, default=2000)  # 0: whole bodies
    p.add_argument("--jsonl", action="store_true")
    a = p.parse_args(argv)
    n = a.ticket
    tracker, vcs = systems()
    ticket, prs, login = records(tracker, vcs, n)
    items = select(entries(ticket, prs, login), a.since, a.kind.split(","), a.author_kind.split(","), a.max_body or None)
    if a.jsonl:
        print("\n".join(json.dumps(e, sort_keys=True) for e in items))
    else:
        print(json.dumps({"ticket": n, "prs": [f"{r}#{p.number}" if r else p.number for r, p in prs if p], "entries": items}, indent=1))
    return 0
