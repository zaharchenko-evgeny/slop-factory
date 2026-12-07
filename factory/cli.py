#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml>=6", "jinja2>=3"]
# ///
"""The `factory` command: begin, end (an agent node's run), check, apply, sweep (the gate), deploy, start, stop, contracts (operator-only), chart, ui, validate, setup, doctor.

Usage: factory [--team DIR] <subcommand> [args]; `uv run factory/gate.py ...` works as before.
       factory begin <automation> --issue N | --pr N | [payload file]   (payload on stdin by default; exit 10: the node must not act)
       factory end <outcome> [--reason TEXT] [--summary TEXT] [--reply TEXT] [--size-estimate N] [--disputed-focuses a,b]
                   [--pass CHECK] [--fail CHECK] [--not-run 'CHECK | REASON'] [--propose-check CHECK]
                   [--blocking 'ID FILE FINDING | case: REPRO'] [--minor 'ID FILE FINDING']
                   [--fixed 'ID SHA'] [--disputed 'ID REASON'] [--slice FILE.md]
                   [--problem TEXT] [--link 'TITLE | URL'] [--option TEXT] [--recommended INDEX]
                   [--note-for ROLE] [--note-hint TEXT] [--note-repro CMD] [--note-file PATH]
                   (the outcome and the data its effects use; repeat a list option once per item;
                    skills/factory-step/SKILL.md describes them per role)
       factory check-workflow [TEAM]               (check the team's workflow.yaml with the statechart rules; exit 1 lists the broken rules)
       factory migrate project TEAM [--out DIR]    (copy a v2 team checkout's descriptor and workflow, with its commit in SOURCE)
       factory ledger TICKET [--since ISO] [--kind comment,review,inline] [--author-kind factory,bot,human]
                   [--max-body N] [--jsonl]   (every comment and review on the ticket and its PRs, every author, oldest first)
       factory env roles ENV                       (the roles of the enabled agent nodes that run in ENV, one per line)
       factory sweep --main ...                    (the gate's sweep from main's graph)
       factory ci-sync [--dry-run]                 (the CI labels of the project repositories' factory PRs; reconcile runs it)
       factory ui --team DIR [--port N] [--no-open]  (the read-only progress UI on 127.0.0.1; setup never starts it)
       factory deploy --surface NAME [--apply] | factory start [--surface NAME] | factory stop [--surface NAME]
       factory run --local [--surface NAME] [--once] [--dry-run]   (the local target, ADR-0017, ADR-0029)
"""
import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
from importlib import metadata
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Engine modules (config, deploy, gate, nodes) are imported by load_engine(), never at module level: a pull-request
# node must import them from main's worktree, because importing runs module-level code with the node's credentials.
config = deploy = gate = nodes = None
# Mirrors deploy.PR_TRIGGERED_NODES (a test keeps them equal); it cannot be read from deploy before the engine is chosen.
PR_NODES = {"review", "join", "fix", "update", "finish", "reopen"}

STATE = Path(".factory/begin.json")
LOCAL_STATE = Path(".factory")


def state_root():
    """Where this run's state (`event/`, `spec/`, `handoff/`, `begin.json`) lives (#1648). In a Git worktree it is a
    per-worktree directory outside the repository, so Air's post-run auto-commit never sees it; `FACTORY_STATE_DIR`
    overrides it. Outside Git it stays `.factory/`."""
    if os.environ.get("FACTORY_STATE_DIR"):
        return Path(os.environ["FACTORY_STATE_DIR"])
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if top.returncode != 0 or not top.stdout.strip():
        return LOCAL_STATE
    top = Path(top.stdout.strip()).resolve()
    home = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return home / "factory" / f"{top.name}-{hashlib.sha1(str(top).encode()).hexdigest()[:10]}"


def relocated(path, root):
    """`path` (under `.factory/`) moved under `root`; unchanged when `root` is `.factory/` itself."""
    path = Path(path)
    return root / path.relative_to(LOCAL_STATE) if root != LOCAL_STATE and path.parts[:1] == (".factory",) else path


def relocate_output(text, root):
    """The gate's `check` JSON with `handoff_path` and `pr_create` pointing under `root` instead of `.factory/`."""
    if root == LOCAL_STATE:
        return text
    try:
        doc = json.loads(text)
    except ValueError:
        return text
    if not isinstance(doc, dict):
        return text
    swap = lambda v: v.replace(".factory/", f"{root}/") if isinstance(v, str) else v
    if "handoff_path" in doc:
        doc["handoff_path"] = swap(doc["handoff_path"])
    if isinstance(doc.get("pr_create"), dict):
        doc["pr_create"] = {k: swap(v) for k, v in doc["pr_create"].items()}
    return json.dumps(doc) + "\n"


def load_engine(factory_dir):
    """Import the engine modules from `factory_dir` (the checkout's own, or main's worktree for a pull-request node)."""
    global config, deploy, gate, nodes
    sys.path.insert(0, str(factory_dir))
    import config as config_, deploy as deploy_, gate as gate_, nodes as nodes_
    config, deploy, gate, nodes = config_, deploy_, gate_, nodes_


def from_main():
    """Use main's descriptor, graph and role overrides, never the pull request's (until #213 pins an engine)."""
    shared = Path.home() / "factory-main"
    if shared.is_dir():
        return str(shared)
    root = tempfile.mkdtemp(prefix="factory-main-") + "/main"
    for cmd in (["fetch", "origin", "main"], ["worktree", "add", "--detach", root, "FETCH_HEAD"]):
        subprocess.run(["git", *cmd], check=True, capture_output=True)
    return root


def run_gate(engine, argv, team=None, stderr=False):
    """The gate, as main's own executable when `engine` is a main worktree, so a pull request cannot replace it.
    `stderr`: pass its error output through sys.stderr too, so `end` can quote it."""
    if not engine:
        return gate.main(argv)
    done = subprocess.run([sys.executable, str(Path(engine) / "factory/gate.py"), "--team", team or engine, *argv],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE if stderr else None, text=True)
    print(done.stdout, end="")  # through sys.stdout, so callers can capture it
    if stderr:
        print(done.stderr, end="", file=sys.stderr)
    return done.returncode


def gate_args(state, *more):
    sel = [x for k in ("focus", "tier") for x in (f"--{k}", state[k]) if state[k]]
    return [*sel, "--spec", state["spec"], *state["tracker"], *more]


def ticket_ref(text):
    """`--issue`: an issue number, `owner/repo#N` (ADR-0024) or a YouTrack id `PROJECT-N` (#1319)."""
    if text.isdigit():
        return int(text)
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*-\d+|[\w.-]+/[\w.-]+#\d+", text):
        return text
    raise argparse.ArgumentTypeError(f"not an issue number, owner/repo#N or PROJECT-N: {text!r}")


def issue_of_branch(branch):
    """The ticket number of a factory branch, matched against the team's `branch_pattern` (`ez/{ticket}-{slug}`), else
    None (ADR-0030: the branch the previous run pushed is a chained run's only handle)."""
    head, _, tail = (config.load().get("branch_pattern") or "{ticket}").partition("{ticket}")
    separator = tail.partition("{")[0]
    if not branch or not branch.startswith(head):
        return None
    rest = branch[len(head):]
    if not separator:
        return int(rest) if rest.isdigit() else None
    digits, found, slug = rest.partition(separator)
    return int(digits) if found and slug and digits.isdigit() else None


def begin(argv, team=None):
    p = argparse.ArgumentParser(prog="factory begin")
    p.add_argument("automation")
    p.add_argument("payload", nargs="?")
    p.add_argument("--issue", type=ticket_ref)  # N, owner/repo#N, or a YouTrack id PROJECT-N (#1319)
    p.add_argument("--pr", type=int)
    p.add_argument("--branch")  # ADR-0030: a chained run, woken with the branch the previous run pushed
    p.add_argument("--main", action="store_true")
    p.add_argument("--check-only", action="store_true")  # read-only pre-check: writes no `.factory/begin.json`
    p.add_argument("--tracker")  # tests: a memory tracker
    a = p.parse_args(argv)
    if a.branch and not (a.issue or a.pr):
        a.issue = issue_of_branch(a.branch)
        if a.issue is None:
            print(json.dumps({"error": f"no ticket number in branch {a.branch!r}"}))
            return 10
    # ADR-0021: the installed `factory` is the engine's main, never the pull request's code: no main worktree.
    # Checked by files, before any engine module is imported.
    root = Path(team or os.environ.get("FACTORY_TEAM") or Path.home() / "factory-team")
    definition_team = all((root / f).is_file() for f in ("factory.yaml", "workflow.yaml"))
    engine = None if definition_team else \
        from_main() if a.main or a.automation.split("-")[0] in PR_NODES else None
    load_engine(Path(engine) / "factory" if engine else HERE)
    if engine or team:
        config.set_team(team or os.environ.get("FACTORY_TEAM") or engine)
    try:
        compiled = deploy.compile_automation(a.automation, nodes.load(), config.load())
    except KeyError as e:
        print(json.dumps({"error": e.args[0]}))
        return 2
    base = root = state_root()
    os.environ["FACTORY_STATE_DIR"] = str(root)  # the gate's own run files (comments check) go there too
    (base / "event").mkdir(parents=True, exist_ok=True)
    (base / "spec").mkdir(exist_ok=True)
    event, spec = base / "event" / f"{a.automation}.json", base / "spec" / f"{a.automation}.json"
    if a.issue or a.pr:  # a number is all the gate needs: it reads every fact from the tracker
        name, action = ("automation", "finished") if a.branch and not a.pr else \
            str(nodes.load()["nodes"][compiled["node"]]["triggers"][0]).split(" ")[0].partition(".")[::2]
        number = {"pull_request" if a.pr else "issue": {"number": a.pr or a.issue}}
        # a copy's number is in its own repository (ADR-0024/0027): Air sets the copy's main as FACTORY_ENV_REPOSITORY
        node_repo = os.environ.get("FACTORY_NODE_REPO") or os.environ.get("FACTORY_ENV_REPOSITORY")
        text = json.dumps({"eventType": f"{name}.{action}", "action": action, **number,
                           **({"automation": {"branch": a.branch}} if a.branch else {}),
                           **({"repository": {"full_name": node_repo}} if node_repo else {})})
    else:
        text = Path(a.payload).read_text() if a.payload else sys.stdin.read()
    event.write_text(text)
    spec.write_text(json.dumps(compiled["spec"], sort_keys=True))
    state = {**{k: compiled[k] for k in ("node", "focus", "tier")}, "spec": str(spec), "event": str(event),
             "tracker": ["--tracker", a.tracker] if a.tracker else [], "team": str(config.team_root()),
             "engine": engine}
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = run_gate(engine, ["check", "--node", state["node"], "--event", state["event"], *gate_args(state)],
                        str(config.team_root()))
    print(relocate_output(out.getvalue(), root) if code == 0 else out.getvalue(), end="")
    if code == 0 and not a.check_only:
        checked = json.loads(out.getvalue())
        state["handoff_path"] = str(relocated(checked["handoff_path"], root))
        state["ticket"] = checked.get("ticket")  # for the `end failed` comment (#997)
        state["head"] = ((checked.get("context") or {}).get("head") or "")[:12]
        begin_file = relocated(STATE, root)
        begin_file.parent.mkdir(parents=True, exist_ok=True)
        begin_file.write_text(json.dumps(state))
    return code


def parted(text, sep, what):
    """`<head><sep><tail>` split once; ValueError naming `what` when the separator is missing."""
    head, found, tail = text.partition(sep)
    if not found or not head.strip() or not tail.strip():
        raise ValueError(f"{what} needs `{sep.strip()}`: {text!r}")
    return head.strip(), tail.strip()


def id_and(text, form):
    """`<id> <rest>` as a pair; ValueError naming the option's `form` when either is missing."""
    parts = text.split(None, 1)
    if len(parts) < 2:
        raise ValueError(f"expected {form}: {text!r}")
    return parts[0], parts[1].strip()


FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
TICKS = re.compile(r"`+")
HEADING = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
RULE = re.compile(r"^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$")
SETEXT = re.compile(r"^ {0,3}(?:=+|-+)[ \t]*$")
LIST_ITEM = re.compile(r"^ {0,3}(?:[-+*]|\d{1,9}[.)])(?:[ \t]|$)")
QUOTE = re.compile(r"^ {0,3}>")


def outside_code(text):
    """`text` without fenced blocks (a fence starts a line, indented at most 3 spaces; the same character closes it
    on a line of its own, at least as long) and inline code spans (a backtick run closed by a run of the same
    length; a backslash-escaped backtick opens nothing). An unclosed fence runs to the end."""
    prose, fence = [], None
    for line in text.split("\n"):
        if fence:
            if re.match(rf"^ {{0,3}}{re.escape(fence[0])}{{{len(fence)},}}[ \t]*$", line):
                fence = None
            continue
        if m := FENCE.match(line):
            if m[1][0] == "~" or "`" not in line[m.end():]:
                fence = m[1]
                prose.append("")  # a fence ends the paragraph before it and starts a new one after it
                continue
        prose.append(line)
    # A code span never crosses a block boundary: a blank line, a heading (ATX, or a setext underline that ends
    # its text), a thematic break, a list item, or a change between quoted and unquoted lines.
    blocks, block, quoted = [], [], False
    for line in prose:
        is_quote = bool(QUOTE.match(line))
        if not line.strip() or HEADING.match(line) or RULE.match(line) or SETEXT.match(line):
            blocks += ["\n".join(block), line]
            block = []
        elif LIST_ITEM.match(line) or is_quote != quoted:
            blocks.append("\n".join(block))
            block = [line]
        else:
            block.append(line)
        quoted = is_quote
    blocks.append("\n".join(block))
    return "\n".join(strip_spans(b) for b in blocks)


def strip_spans(text):
    out, i = [], 0
    while i < len(text):
        if text[i] == "\\" and text[i + 1:i + 2] == "`":
            out.append(text[i:i + 2])
            i += 2
        elif m := TICKS.match(text, i):
            close = next((c for c in TICKS.finditer(text, m.end()) if len(c[0]) == len(m[0])), None)
            if close:
                i = close.end()
            else:
                out.append(m[0])
                i = m.end()
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def no_escaped_newline(name, text):
    """Refuse a literal backslash-n outside code: a shell passes `\\n` inside double quotes unchanged (#1634)."""
    if text and "\\n" in outside_code(text):
        raise ValueError(f"--{name} holds a literal backslash-n; use real line breaks: "
                         f"--{name} \"$(cat <<'EOF' ... EOF)\" (a `\\n` inside backticks or a fenced block is fine)")
    return text


def finding(text, severity):
    """`<id> <file> <finding> [| case: <repro>] [| unseen: <why an earlier round could not see it>]`; a blocking
    finding needs its case. `unseen` lets a re-review raise a new blocking finding on a file the fix did not change."""
    text, unseen = parted(text, " | unseen:", "finding unseen") if " | unseen:" in text else (text, None)
    text, case = parted(text, " | case:", "finding case") if " | case:" in text else (text, None)
    parts = text.split(None, 2)
    if len(parts) < 3:
        raise ValueError(f"a finding is `<id> <file> <finding>`: {text!r}")
    if severity == "blocking" and not case:
        raise ValueError(f"a blocking finding needs `| case: <repro>`: {text!r}")
    return {"id": parts[0], "file": parts[1], "finding": parts[2], "severity": severity, **({"case": case} if case else {}),
            **({"unseen": unseen} if unseen else {})}


def lesson(text):
    """`<scope> <about> | <text>[ | evidence: <x>]`; scope is project, factory or engine."""
    text, evidence = parted(text, " | evidence:", "lesson evidence") if " | evidence:" in text else (text, None)
    head, body = parted(text, " | ", "a lesson")
    scope, about = id_and(head, "--lesson '<scope> <about> | <text>'")
    if scope not in ("project", "factory", "engine"):
        raise ValueError(f"a lesson's scope is project, factory or engine: {scope!r}")
    return {"scope": scope, "about": about, "text": body, **({"evidence": evidence} if evidence else {})}


def slice_of(path):
    """A slice file: its first line is the title (a leading `#` is dropped), the rest is the ticket body. Header
    lines right under the title (ADR-0027): `repo: <name or owner/repo>` creates the ticket in that repository,
    `after: <repository or slice position>, ...` makes it wait for those slices (blocked-by)."""
    title, _, body = Path(path).read_text().strip().partition("\n")
    title = title.lstrip("#").strip()
    if not title:
        raise ValueError(f"slice {path} has no title line")
    head, lines = {}, body.strip().split("\n")
    while lines and (key := lines[0].partition(":")[0].strip().lower()) in ("repo", "after") and ":" in lines[0]:
        head[key] = lines.pop(0).partition(":")[2].strip()
    after = [int(x) if x.isdigit() else x for x in re.split(r"[,\s]+", head.get("after", "")) if x]
    body = "\n".join(lines)
    return {"title": title, "body": body.strip() or title, **({"repo": head["repo"]} if head.get("repo") else {}),
            **({"after": after} if after else {})}


def handoff_of(a):
    """The handoff the options name: the outcome, plus the data each option carries. Plain-text options repeat;
    the JSON-file options (`--checks`, `--findings`, `--slices`, `--addressed`, `--notes`) are the older form."""
    data = {"outcome": a.outcome}
    if a.outcome == "env-broken" and not a.failing_check:
        raise ValueError("env-broken requires --failing-check")
    if a.failing_check:
        data["failing_check"] = a.failing_check
    for key, path in (("findings", a.findings), ("slices", a.slices), ("checks", a.checks)):
        if path:
            data[key] = json.loads(Path(path).read_text())
    checks = [{"text": t, "result": "pass"} for t in a.passed] + [{"text": t, "result": "fail"} for t in a.failed]
    checks += [dict(zip(("text", "reason"), parted(t, " | ", "a not-run check's reason")), result="not-run")
               for t in a.not_run]
    for name in ("reason", "summary", "reply", "text", "message", "verdict", "walkthrough"):
        no_escaped_newline(name, getattr(a, name))
    for name, items in (("blocking", a.blocking), ("minor", a.minor)):
        for t in items:
            no_escaped_newline(name, t)
    found = [finding(t, "blocking") for t in a.blocking] + [finding(t, "minor") for t in a.minor]
    for key, items in (("checks", checks), ("findings", found), ("slices", [slice_of(f) for f in a.slice]),
                       ("proposed_checks", a.propose_check), ("lessons", [lesson(t) for t in a.lesson])):
        if items:
            data[key] = data.get(key, []) + items
    data.update({k: v for k, v in (("reason", a.reason), ("summary", a.summary), ("size_estimate", a.size_estimate),
                                   ("reply", a.reply), ("to", a.to), ("text", a.text), ("message", a.message), ("assignee", a.assignee),
                                   ("problem", a.problem), ("verdict", a.verdict), ("walkthrough", a.walkthrough),
                                   ("recommended", a.recommended)) if v is not None and v != ""})
    for item in a.field:  # `--field KEY=VALUE`: any payload field without its own option (#1048)
        key, sep, value = item.partition("=")
        if not sep or not key.strip():
            raise ValueError(f"expected --field KEY=VALUE: {item!r}")
        data[key.strip().replace("-", "_")] = value
    for key, items in (("links", [dict(zip(("title", "url"), parted(t, " | ", "--link 'TITLE | URL'"))) for t in a.link]),
                       ("options", a.option), ("reviewers", a.reviewer)):  # --reviewer LOGIN: `request-reviewers: {field: reviewers}`
        if items:
            data[key] = items
    addressed = json.loads(Path(a.addressed).read_text()) if a.addressed else []
    addressed += ["{}: fixed in {}".format(*id_and(t, "--fixed 'ID SHA'")) for t in a.fixed]
    addressed += ["{}: disputed — {}".format(*id_and(t, "--disputed 'ID REASON'")) for t in a.disputed]
    if addressed:
        data["findings_addressed"] = addressed
    if a.notes:
        data["agent_notes"] = json.loads(Path(a.notes).read_text())
    elif a.note_hint or a.note_repro or a.note_file:
        data["agent_notes"] = {"for": a.note_for or "any", **({"files": a.note_file} if a.note_file else {}),
                               **{k: v for k, v in (("repro", a.note_repro), ("hint", a.note_hint)) if v}}
    if a.disputed_focuses:
        data["disputed_focuses"] = a.disputed_focuses.split(",")
    return data


def end_parser():
    p = argparse.ArgumentParser(prog="factory end", allow_abbrev=False)
    p.add_argument("outcome")
    for opt in ("findings", "slices", "checks", "reason", "summary", "size-estimate", "reply", "addressed", "disputed-focuses", "notes",
                "note-for", "note-hint", "note-repro", "to", "text", "message", "assignee", "problem", "verdict",
                "walkthrough"):
        p.add_argument(f"--{opt}")
    p.add_argument("--recommended", type=int)
    p.add_argument("--failing-check")
    for opt, dest in (("pass", "passed"), ("fail", "failed"), ("not-run", "not_run"), ("blocking", None), ("minor", None),
                      ("fixed", None), ("disputed", None), ("slice", None), ("propose-check", None), ("note-file", None),
                      ("lesson", None), ("link", None), ("option", None), ("field", None), ("reviewer", None)):
        p.add_argument(f"--{opt}", action="append", default=[], **({"dest": dest} if dest else {}))
    return p


def end(argv, team=None):
    try:
        a = end_parser().parse_args(argv)
    except SystemExit:
        return 2
    root = state_root()
    os.environ["FACTORY_STATE_DIR"] = str(root)
    begin_file = relocated(STATE, root)
    if not begin_file.exists():
        print(json.dumps({"error": "end needs a prior `factory begin`"}))
        return 2
    state = json.loads(begin_file.read_text())
    load_engine(Path(state["engine"]) / "factory" if state["engine"] else HERE)
    handoff = Path(state["handoff_path"])
    try:
        data = handoff_of(a)
    except (OSError, ValueError) as e:
        print(json.dumps({"error": f"malformed option: {e}"}))
        return 2
    handoff.parent.mkdir(parents=True, exist_ok=True)
    handoff.write_text(json.dumps(data))
    config.set_team(state["team"])
    err, out = io.StringIO(), io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
        try:
            code = run_gate(state["engine"], ["apply", "--node", state["node"], "--event", state["event"], "--handoff",
                                              str(handoff), *gate_args(state)], state["team"], stderr=True)
        except Exception as e:  # the in-process gate (no main worktree) raises instead of exiting
            print(f"{type(e).__name__}: {e}", file=sys.stderr)
            code = 1
    sys.stdout.write(out.getvalue())
    sys.stderr.write(err.getvalue())
    if code not in (0, 10):  # the gate prints its refusal as JSON on stdout (#1035)
        report_end_failure(state, a.outcome, "\n".join(x for x in (err.getvalue().strip(), gate_error(out.getvalue())) if x))
    return code


END_FAILED = "end failed:"


def gate_error(stdout):
    """The `error`, `reason` or `why` of the gate's last JSON line, else ''."""
    for line in reversed(stdout.strip().splitlines()):
        try:
            doc = json.loads(line)
        except ValueError:
            continue
        if isinstance(doc, dict):
            return next((str(doc[k]) for k in ("error", "reason", "why") if doc.get(k)), "")
    return ""


def same_end_failure(run, repo, number, key, tail):
    """True when the ticket's latest `end failed:` comment names `key` (`node=.. head=..`) and the error `tail` (#1532)."""
    got = run(["gh", "issue", "view", str(number), *(["-R", repo] if repo else []), "--json", "comments"],
              capture_output=True, text=True, timeout=60)
    last = next((c["body"] for c in reversed(json.loads(got.stdout).get("comments", [])) if f"{END_FAILED} node=" in c["body"]), "")
    return f"{END_FAILED} {key} " in last and f"```\n{tail}\n```" in last


def report_end_failure(state, outcome, error, run=subprocess.run):
    """One ticket comment naming the node, head, outcome and the error's last lines, so reconcile and a person see
    why the outcome did not land, and that a retry on this head fails the same way (#997). Not written again when the
    ticket's latest `end failed:` comment has the same node, head and error (#1532)."""
    if not state.get("ticket") or state.get("tracker"):  # a memory tracker (`--tracker`, tests) has no GitHub ticket
        return
    tail = "\n".join(line for line in error.strip().splitlines()[-5:])[:1500] or "no error output"
    key = f"node={state['node']} head={state.get('head') or 'none'}"
    body = (f"{END_FAILED} {key} outcome={outcome}\n\n```\n{tail}\n```\n\n"
            "The outcome did not land; a retry on this head fails the same way until the cause is fixed.")
    try:
        cfg = config.load()  # sets the comment tag
        from effects import tagged
        body = f"{tagged(body)}\n\nFactory-Run: {os.environ.get('FACTORY_NODE') or state['node']}"
        from gate_port import split_ticket
        repo, number = split_ticket(state["ticket"], cfg["tracker"].get("repository"))
        try:
            if same_end_failure(run, repo, number, key, tail):
                return
        except Exception:  # an unreadable ticket must not hide the failure
            pass
        run(["gh", "issue", "comment", str(number), *(["-R", repo] if repo else []), "--body", body],
            capture_output=True, text=True, timeout=60)
    except Exception as e:
        print(f"factory: could not report the failed end: {e}", file=sys.stderr)


def validate():
    import definition
    if definition.present(config.team_root()):  # ADR-0021: factory.yaml + workflow.yaml + roles/
        defn = definition.load(config.team_root())
        errs = definition.errors(defn)
        if not errs:  # the compiled view must pass the engine's own checks too
            import project
            import workflow
            errs = [f"compiled: {e}" for e in config.validate() or
                    workflow.validate(project.load(config.team_root()), workflow.load(config.team_root())) or
                    deploy.output_errors(nodes.load(), config.load())]
        print("\n".join([*errs, *(f"warning: {w}" for w in definition.warnings(defn)), *([] if errs else ["factory: ok"])]))
        return 1 if errs else 0
    root = config.team_root()
    print(f"factory: no factory definition at {root} (factory.yaml and workflow.yaml)")  # #1248: a report, not a crash
    return 1


def check_workflow(argv):
    """Run the statechart rules (skills/factory-setup/statechart.py, TLC at its pin) on TEAM's workflow.yaml.
    Exit 0: no rule broken; 1: broken rules listed; 2: no workflow.yaml, no statechart skill, or the check could not run."""
    import yaml
    path = Path(argv[0] if argv else config.team_root()) / "workflow.yaml"
    skill = HERE.parent / "skills/factory-setup"
    if not skill.is_dir():  # installed: the wheel records statechart.py under share/factory
        try:
            skill = next(d for d in (f.locate().resolve().parent for f in metadata.files("slop-factory") or []
                                     if f.name == "statechart.py"))
        except (metadata.PackageNotFoundError, StopIteration):
            pass
    if not path.is_file():
        print(f"check-workflow: {path} not found", file=sys.stderr)
        return 2
    if not (skill / "statechart.py").is_file():
        print("check-workflow: statechart.py is not in this install", file=sys.stderr)
        return 2
    sys.path.insert(0, str(skill))
    import statechart
    try:
        broken, _ = statechart.check(yaml.safe_load(path.read_text()))
    except (RuntimeError, OSError) as e:
        print(f"check-workflow: {e}", file=sys.stderr)
        return 2
    print("broken rules: " + (", ".join(broken) or "none"))
    return 1 if broken else 0


def env_roles(env):
    """Sorted roles of the enabled agent nodes (not human or script) whose `env` is `env`, from the project's workflow."""
    import workflow
    import definition
    root = config.team_root()
    wf = workflow.load(root)
    has_role_files = (root / "factory.yaml").is_file()
    defn = definition.load(root) if definition.present(root) else None
    # ADR-0027: a node runs in every environment it names, not only its first (the compiled `env`)
    runs_in = (lambda name, n: env in definition.node_environments(defn, name)) if defn else \
        (lambda name, n: n.get("env") == env)
    roles = {n["role"] for name, n in (wf.get("nodes") or {}).items()
             if runs_in(name, n) and n.get("enabled") is not False
             and (not has_role_files or n.get("role") == "clerk"
                  or (root / "roles" / n.get("role", "") / "role.md").is_file())
             and n.get("role") not in (None, "human", "script")}
    return sorted(roles)


def pop_team(argv):
    """Strip `--team DIR` without the engine modules; returns (DIR or None, the remaining arguments)."""
    argv = list(argv)
    if "--team" not in argv:
        return None, argv
    i = argv.index("--team")
    team = argv[i + 1] if i + 1 < len(argv) else None
    del argv[i:i + 2]
    return team, argv


def report_crash(cmd, error, run=subprocess.run):
    """In an Air run (FACTORY_ENV set), open `Doctor: factory <cmd> crashes` unless one is open (#984). Only `gh` and
    the checkout's remote: it must work when the engine files themselves are missing."""
    if not os.environ.get("FACTORY_ENV"):
        return
    gh = lambda *a: run(["gh", *a], capture_output=True, text=True, timeout=60)  # noqa: E731
    try:
        from effects import tagged as tag
    except ImportError:  # the engine files may be the missing ones (#984): same layout as `effects.tagged`
        tag = lambda text: f"[factory]\n{text}"  # noqa: E731
    try:
        repo = os.environ.get("GITHUB_REPOSITORY") or gh("repo", "view", "--json", "nameWithOwner", "-q",
                                                         ".nameWithOwner").stdout.strip()
        title = f"Doctor: factory {cmd or 'help'} crashes"
        found = gh("issue", "list", "-R", repo, "--state", "open", "--search", f'"{title}" in:title',
                   "--json", "title", "-q", ".[].title").stdout.splitlines()
        if title not in found:
            try:  # the triage label comes from the vocabulary, which needs the engine files: none when they are missing
                import doctor
                label = doctor.triage_label()
            except Exception:
                label = None
            gh("issue", "create", "-R", repo, "--title", title, *(["--label", label] if label else []), "--body",
               tag(f"`factory {cmd}` crashed in Air environment `{os.environ['FACTORY_ENV']}`: "
               f"`{type(error).__name__}: {str(error)[:500]}`. Every node that runs this command fails until it is "
               f"fixed.\n\nFactory-Run: {os.environ.get('FACTORY_NODE') or 'factory'}"))
    except Exception as e:  # the crash itself is what matters; never hide it behind a reporting error
        print(f"factory: could not report the crash: {e}", file=sys.stderr)


def plugin_command(word):
    """The function (argv) -> exit code a turned-on plugin adds as CLI word `word` (ADR-0026), else None. A team
    whose config cannot be read has no plugin words: the help is printed instead."""
    import plugins
    try:
        settings = config.load()
    except (Exception, SystemExit):
        return None
    return plugins.registry(settings).command(word)


def surface_command(surface, word):
    """The function (argv) -> exit code behind CLI word `word` of surface `surface` (`local`: `run`,
    `deploy --target local`; `air`: `deploy --target air`, `contracts`). Using it turns its plugin on, whatever the
    config selects."""
    import plugins
    return plugins.registry({}, use=(("surface", surface),)).command(word)


def tool_command(word):
    """The function (argv) -> exit code behind the CLI word of a development tool plugin (`chart`, `facts`). Using it turns
    the plugin on, whatever the config selects."""
    import plugins
    return plugins.registry({}, use=(("tool", word),)).command(word)


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    try:
        return _main(args)
    except (SystemExit, KeyboardInterrupt):
        raise
    except Exception as e:
        rest = pop_team(args)[1]
        report_crash(rest[0] if rest else "", e)
        raise


def _main(argv):
    team, argv = pop_team(argv)
    cmd, rest = (argv[0], argv[1:]) if argv else ("", [])
    if cmd == "sweep" and "--main" in rest:
        engine = from_main()
        load_engine(Path(engine) / "factory")
        config.set_team(team or os.environ.get("FACTORY_TEAM") or engine)
        return run_gate(engine, ["sweep", *[x for x in rest if x != "--main"]],
                        str(config.team_root()))
    if cmd == "end":
        return end(rest, team)
    if cmd == "begin":
        return begin(rest, team)
    load_engine(HERE)
    if team:
        config.set_team(team)
    if cmd == "ui":
        from factory_ui.server import main as ui_main
        return ui_main(rest)
    if cmd in ("check", "apply", "sweep", "decide", "ci"):
        return gate.main([cmd, *rest])
    if cmd == "deploy" and rest[:2] == ["--target", "local"]:
        return surface_command("local", "deploy --target local")(rest[2:])
    if cmd == "run":
        return surface_command("local", "run")(rest)
    if cmd == "deploy":
        return deploy.main(rest)
    if cmd in ("start", "stop"):
        return deploy.lifecycle(cmd, rest)
    if cmd == "contracts":
        return surface_command("air", "contracts")(rest)
    if cmd == "chart":
        return tool_command("chart")(rest)
    if cmd == "facts":
        command = tool_command("facts")
        if command is None:
            print("factory: command 'facts' is not available: no selected plugin provides it", file=sys.stderr)
            return 2
        return command(rest)
    if cmd == "migrate" and rest[:1] == ["project"]:
        from workflow import project_main
        return project_main(rest[1:])
    if cmd == "check-workflow" and len(rest) <= 1:
        return check_workflow(rest)
    if cmd == "validate" and not rest:
        return validate()
    if cmd == "retro":
        from retro import main as retro_main
        return retro_main(rest)
    if cmd == "setup":
        from team_setup import main as setup_main
        return setup_main(rest)
    if cmd == "env" and len(rest) == 2 and rest[0] == "roles":
        print("\n".join(env_roles(rest[1])))
        return 0
    if cmd == "ledger":
        from ledger import main as ledger_main
        return ledger_main(rest, lambda: gate.systems(config.load()))
    if cmd == "doctor":
        from doctor import main as doctor_main
        return doctor_main(rest)
    if cmd == "reconcile":
        from reconcile import main as reconcile_main
        return reconcile_main(rest)
    if cmd and not cmd.startswith("-") and (command := plugin_command(cmd)):
        return command(rest)
    print(__doc__)
    return 0 if cmd in ("-h", "--help") else 2


if __name__ == "__main__":
    sys.exit(main())
