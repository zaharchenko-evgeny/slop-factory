"""The GitHub checks of `factory doctor` (hook `doctor.probes`): every write the gate makes and every read it needs, on
a probe issue, a child issue and a probe PR that are deleted at the end; the comment wake files; and the project
write token."""
import base64
import json
import os
import uuid

import plugins
from doctor import Skip, probe
from effects import tagged
from factory_plugins.github import tracker as github_tracker
from factory_plugins.github import wake


def probes(settings, env, run, *, repo, risk_label, run_id="doctor", environ=os.environ, **_):
    """Hook `doctor.probes`: the repository probes, the comment wake files and the project write token."""
    results = expected_ci_denials(repo_probes(repo, run, risk_label, run_id, base=default_branch(settings, repo)),
                                  settings, env)
    from factory_plugins.github import heartbeat
    if heartbeat.applies(settings):
        results.append(heartbeat.doctor_probe(settings, run))
    try:
        results += comment_wake_probes(settings, run)
    except Exception as e:
        results.append({"probe": "project-files", "result": "denied", "detail": str(e)[:200]})
    return results + project_write_probes(settings, env, run, environ)


PERMISSION = {"read:check-runs": "checks", "read:commit-statuses": "statuses"}
SAME_PERMISSION = "same missing app permission as above"


def _forbidden(r):
    """Whether denied result `r` is a missing permission: `doctor.probe` marks it from the whole error (#1621)."""
    return r.get("forbidden") or "403" in r["detail"] or "not accessible" in r["detail"]


def missing_permission(results):
    """Name the app permission once when the check-run or commit-status read is denied (403, #1424): the gate then
    reads GitHub Actions CI from the Actions API (`ci.workflow`) and a commit status reads `unknown`."""
    lost = [r for r in results if r["probe"] in PERMISSION and r["result"] == "denied" and _forbidden(r)]
    for r in lost[1:]:
        r["detail"] = SAME_PERMISSION
    if lost:
        names = " and ".join(f"`{PERMISSION[r['probe']]}: read`" for r in lost)
        lost[0]["detail"] = (f"the GitHub app lacks {names}; set `ci.workflow` for Actions CI "
                             f"(read from the Actions API); a commit status reads unknown. {lost[0]['detail']}")[:400]


def expected_ci_denials(results, settings, env):
    """A 403 on `read:check-runs` or `read:commit-statuses` is `skipped` (no ticket) when environment `env` reads its CI
    only from an Actions workflow (`ci.workflow`, no `ci.checks`): the gate then needs neither permission (#1424,
    #1619). With `ci.checks` named, or no `ci`, the gate needs them and the result stays `denied`."""
    ci = (((settings.get("environments") or {}).get(env) or {}).get("ci")) or {}
    if not ci.get("none") and (not ci.get("workflow") or ci.get("checks")):
        return results
    for r in results:
        if r["probe"] in PERMISSION and r["result"] == "denied" and (_forbidden(r) or SAME_PERMISSION in r["detail"]):
            r["result"] = "skipped"
            why = "the environment has no CI (ci: none)" if ci.get("none") else \
                f"CI is read from Actions workflow `{ci['workflow']}` (ci.workflow)"
            r["detail"] = f"the GitHub app lacks `{PERMISSION[r['probe']]}: read`; not needed: {why}"[:200]
    return results


def run_log(api, run, repo):
    """Fetch the log of the latest successful workflow run (a run list alone does not need the logs permission)."""
    runs = json.loads(api(f"repos/{repo}/actions/runs?per_page=1&status=success"))["workflow_runs"]
    if not runs:
        raise Skip("no successful workflow run to read a log from")  # no CI or no green run yet: nothing to read
    return run(["run", "view", str(runs[0]["id"]), "-R", repo, "--log"])[:50]


def default_branch(settings, repo):
    """The `default_branch` that factory.yaml declares for `repo` (owner/repo, any case), else `main` (#1617)."""
    for r in settings.get("repositories") or []:
        if "/".join((r.get("url") or "").rstrip("/").removesuffix(".git").split("/")[-2:]).lower() == repo.lower():
            return r.get("default_branch") or "main"
    return "main"


def repo_probes(repo, run, risk_label, run_id="doctor", base="main"):
    """Every write and read probe on `repo`, against its default branch `base`. Probe objects are removed at the end,
    also when a probe fails."""
    api = lambda *a: run(["api", *a])  # noqa: E731
    note = lambda text: tagged(f"{text}\n\nFactory-Run: {run_id}")  # noqa: E731
    results, made = [], {"issues": [], "pr": None, "branch": None}
    issue = child = None
    try:
        def create_issue(title):
            n = int(run(["issue", "create", "-R", repo, "--title", title, "--body", note("doctor probe, deleted at once.")]).strip().rsplit("/", 1)[-1])
            made["issues"].append(n)
            return n
        head = json.loads(api(f"repos/{repo}/commits/{base}"))
        old = head["parents"][0]["sha"] if head.get("parents") else head["sha"]  # a branch behind main: update-branch has work
        branch = f"factory/doctor-probe-{uuid.uuid4().hex[:12]}"
        api("-X", "POST", f"repos/{repo}/git/refs", "-f", f"ref=refs/heads/{branch}", "-f", f"sha={old}")
        made["branch"] = branch
        issue, child = create_issue("Doctor probe"), create_issue("Doctor probe child")
        child_id = json.loads(api(f"repos/{repo}/issues/{child}"))["id"]
        api("-X", "PUT", f"repos/{repo}/contents/.factory-doctor-{issue}", "-f", "message=doctor probe", "-f", "content=eA==", "-f", f"branch={branch}")
        made["pr"] = int(run(["pr", "create", "-R", repo, "--head", branch, "--base", base, "--title", "Doctor probe", "--body", note("doctor probe, closed at once.")]).strip().rsplit("/", 1)[-1])
        pr = made["pr"]
        sha = head["sha"]
        probe(results, "write:label", lambda: run(["issue", "edit", str(issue), "-R", repo, "--add-label", risk_label]))
        probe(results, "write:comment", lambda: run(["issue", "comment", str(issue), "-R", repo, "--body", note("doctor probe")]))
        probe(results, "write:pr-review", lambda: run(["pr", "review", str(pr), "-R", repo, "--comment", "--body", note("doctor probe")]))
        probe(results, "write:sub-issue", lambda: api("-X", "POST", f"repos/{repo}/issues/{issue}/sub_issues", "-F", f"sub_issue_id={child_id}"))
        probe(results, "write:blocked-by", lambda: api("-X", "POST", f"repos/{repo}/issues/{issue}/dependencies/blocked_by", "-F", f"issue_id={child_id}"))
        probe(results, "write:update-branch", lambda: api("-X", "PUT", f"repos/{repo}/pulls/{pr}/update-branch"))
        probe(results, "read:actions-run-logs", lambda: run_log(api, run, repo))
        probe(results, "read:check-runs", lambda: api(f"repos/{repo}/commits/{sha}/check-runs"))
        probe(results, "read:commit-statuses", lambda: api(f"repos/{repo}/commits/{sha}/status"))
        missing_permission(results)
        probe(results, "read:branch-rules", lambda: api(f"repos/{repo}/rules/branches/{base}"))
        probe(results, "read:timeline", lambda: api(f"repos/{repo}/issues/{issue}/timeline"))
    except Exception as e:
        results.append({"probe": "setup", "result": "denied", "detail": str(e)[:200]})
    finally:
        results += cleanup(repo, made, run)
    return results


def cleanup(repo, made, run):
    """Delete the probe objects (an issue the token cannot delete is closed); report a `cleanup` failure."""
    out = []
    steps = ([["pr", "close", str(made["pr"]), "-R", repo, "--delete-branch"]] if made["pr"] else
             [["api", "-X", "DELETE", f"repos/{repo}/git/refs/heads/{made['branch']}"]] if made["branch"] else [])
    for n in made["issues"]:
        steps.append(["issue", "delete", str(n), "-R", repo, "--yes"])
    for args in steps:
        try:
            run(args)
        except Exception as e:
            fallback = ["issue", "close", args[2], "-R", repo] if args[:2] == ["issue", "delete"] else None
            try:
                if not fallback:
                    raise e
                run(fallback)
            except Exception:
                out.append({"probe": "cleanup", "result": "denied", "detail": f"{' '.join(args[:3])}: {e}"[:200]})
    return out


def writable_repositories(settings, env):
    """owner/repo (lower case) of the repositories `env` may push to (`write: true`) that have a `token`."""
    names = ((settings.get("environments") or {}).get(env) or {}).get("writable") or []
    tokens = github_tracker.repository_tokens(settings, {"FACTORY_ENV": env})
    urls = {r.get("name"): "/".join(r["url"].rstrip("/").removesuffix(".git").split("/")[-2:]).lower()
            for r in settings.get("repositories") or [] if r.get("url")}
    return {urls[n] for n in names if n in urls and urls[n] in tokens}


def project_write_probes(settings, env, run, environ=os.environ):
    """One `write:label:<owner/repo>` probe per `role: project` repository the environment writes with a token: one
    with a `token` in `env` (ADR-0027), or any when `env` declares $FACTORY_WRITE_TOKEN (github_tracker.token_env).
    Each probe creates a label, then deletes it, with that token (github_tracker.ProjectWriteRun). A `token` secret
    that is not set is a `fail` that names it, and nothing is written. The environment's own repository
    ($FACTORY_ENV_REPOSITORY) is not probed: Air's token writes it."""
    tokens = github_tracker.repository_tokens(settings, {**environ, "FACTORY_ENV": env})
    declared = github_tracker.project_repositories(settings)
    declared += [r for r in tokens if r not in {x.lower() for x in declared}]  # a token-declared repository of any role
    repos = github_tracker.foreign_projects(declared, environ)
    if not github_tracker.token_env(env, settings):
        repos = [r for r in repos if r.lower() in tokens]
    if not repos:
        return []
    run = github_tracker.ProjectWriteRun(run, repos, environ, tokens)
    writable = writable_repositories(settings, env)
    results = []
    for repo in repos:
        name = f"write:label:{repo}"
        secret = tokens.get(repo.lower())
        if secret and not environ.get(secret) and not environ.get(github_tracker.WRITE_TOKEN):
            results.append({"probe": name, "result": "fail", "detail": f"{secret} is not set (token of {repo})"})
            continue
        label = f"factory-doctor-probe-{uuid.uuid4().hex[:12]}"
        probe(results, name, lambda: run(["label", "create", label, "-R", repo, "--description", "doctor probe, deleted at once"]))
        if results[-1]["result"] == "ok":
            try:
                run(["label", "delete", label, "-R", repo, "--yes"])
            except Exception as e:
                results.append({"probe": "cleanup", "result": "denied", "detail": f"label delete {repo}: {e}"[:200]})
        if repo.lower() in writable and environ.get(secret or ""):
            results += push_probe(run, repo, environ[secret])
    return results


def push_probe(run, repo, token):
    """`push:branch:<owner/repo>`: with `token`, create a throwaway branch at the head of the default branch (the
    API call `git push` makes), then delete it at once. A branch that cannot be deleted is a `cleanup` failure."""
    name, branch, results = f"push:branch:{repo}", f"factory/doctor-probe-{uuid.uuid4().hex[:12]}", []
    probe(results, name, lambda: run(["api", "-X", "POST", f"repos/{repo}/git/refs", "-f", f"ref=refs/heads/{branch}", "-f",
                                      "sha=" + json.loads(run(["api", f"repos/{repo}/commits/HEAD"], token=token))["sha"]]))
    if results[-1]["result"] == "ok":
        try:
            run(["api", "-X", "DELETE", f"repos/{repo}/git/refs/heads/{branch}"])
        except Exception as e:
            results.append({"probe": "cleanup", "result": "denied", "detail": f"branch delete {repo}: {e}"[:200]})
    return results


def comment_wake_probes(settings, run):
    """Check that each GitHub project repository has the current wake files `wake.wake_rules` installs (the comment
    wake workflow and script while the comments plugin is on)."""
    paths = wake.wake_rules(plugins.selected(settings))["install"]
    expected = {path: (wake.ROOT / path).read_text() for path in paths}
    results = []
    repos = ["/".join(r["url"].rstrip("/").split("/")[-2:]) for r in settings.get("repositories", [])
             if r.get("role") in ("primary", "project") and "github.com" in r.get("url", "")]
    for repo in repos:
        for path, text in expected.items():
            name = f"project-file:{repo}/{path}"

            def check(repo=repo, path=path, text=text):
                data = json.loads(run(["api", f"repos/{repo}/contents/{path}"]))
                if base64.b64decode(data.get("content", "")).decode() != text:
                    raise RuntimeError("file content differs from factory source")
            probe(results, name, check)
    return results


def frontier():
    """Hook `doctor.frontier`: the function that returns the issue numbers of the GitHub tracker's frontier."""
    return github_tracker.GitHubTracker.from_config()._frontier
