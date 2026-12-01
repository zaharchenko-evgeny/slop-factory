"""A repository as a definition spells it (ADR-0027): `owner/repo` for GitHub, or the git URL of any host — JetBrains
Space writes its repositories as `https://code.jetbrains.team/p/<project>/repositories/<repo>`. `url` is what Air and
`git` clone and browse; `key` is the identity the engine compares (a ticket place, a checkout, a writable
repository). One parser, so a URL and its key cannot disagree."""
import re
URL = re.compile(r"^(?:git\+)?https?://([^/]+)(/.*)?$", re.I)
SPACE_PATH = re.compile(r"^/p/([^/]+)/repositories/([^/]+)$")  # JetBrains Space: /p/<project>/repositories/<repo>
def _parts(repo):
    """(host, path segments) of a repository spelling: `owner/repo` is GitHub, an https URL its own host."""
    text = str(repo or "").strip().rstrip("/").removesuffix(".git")
    m = URL.match(text)
    host, path = (m.group(1).lower(), m.group(2) or "") if m else ("github.com", "/" + text.strip("/"))
    return host, [p for p in path.split("/") if p]
def url(repo):
    """The https URL of a repository spelling."""
    host, parts = _parts(repo)
    return f"https://{host}/" + "/".join(parts)
def key(repo):
    """The identity of a repository spelling: `owner/repo`, or `<project>/<repo>` for a Space URL."""
    host, parts = _parts(repo)
    if host != "github.com" and (m := SPACE_PATH.match("/" + "/".join(parts))):
        return f"{m.group(1)}/{m.group(2)}"
    return "/".join(parts[-2:])  # another host: its last two segments, as a GitHub name reads
def host(repo):
    """The host of a repository spelling."""
    return _parts(repo)[0]
def provider(repo):
    """Air's `provider` of a repository record: `github`, `space` (JetBrains Space), else `other`. Air refuses an
    `other` repository in `additionalRepositories` with a 503, and accepts the same record as `space` (#1631)."""
    host, parts = _parts(repo)
    if host == "github.com":
        return "github"
    return "space" if SPACE_PATH.match("/" + "/".join(parts)) or host.endswith(".jetbrains.space") else "other"
def is_url(repo):
    """Whether `repo` is an https URL rather than an `owner/repo` name."""
    return bool(URL.match(str(repo or "").strip()))
def valid(repo):
    """Whether a spelling is an https URL of a repository, or an `owner/repo` name (not `git@host:path`, not `ssh://`)."""
    text = str(repo or "").strip()
    if is_url(text):
        return len(_parts(text)[1]) >= 2
    return text.count("/") == 1 and _parts(text)[1] == [p for p in text.split("/") if p]
