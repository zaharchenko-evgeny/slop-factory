"""Run-log export (open-plugins §7): the one boundary between a run's files and the `log` sinks (ports/log.py).

`publish(config, run, files)` gives each configured sink only allowlisted metadata and supported text files, with every
known runtime secret value redacted first (a sink that compresses does so after). Best-effort protection against
accidental disclosure, not a sandbox for in-process plugins. A sink error is logged and never changes the run or
replays a gate effect. A returned URL that holds a secret or a signed-URL parameter is dropped.
"""
import dataclasses
import logging
import os
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlsplit

import plugins

LOG = logging.getLogger("factory.logs")
METADATA_KEYS = ("environment", "repository", "branch", "stage", "harness", "run_url")
TEXT_EXTENSIONS = (".md", ".txt", ".json")
SIGNED_PARAMS = {"sig", "signature", "token", "access_token", "x-amz-signature", "x-amz-security-token", "x-goog-signature"}
SECRET_NAME_PARTS = ("TOKEN", "SECRET", "PASSWORD", "API_KEY")
MIN_SECRET_LENGTH = 6  # a shorter value would redact ordinary text
REDACTED = "[redacted]"


@dataclass
class LogResult:
    urls: list = field(default_factory=list)  # external links to publish once in the trailer
    skipped: list = field(default_factory=list)  # `log-skipped: <file>: unsupported type`
    warnings: list = field(default_factory=list)


def _config_secret_names(node):
    """Env var names factory.yaml marks as secrets: `token_env`/`token` values, `secrets` lists, `env` entries with `secret: true`."""
    if isinstance(node, list):
        for item in node:
            yield from _config_secret_names(item)
    elif isinstance(node, dict):
        for key, value in node.items():
            if key in ("token_env", "token") and isinstance(value, str):
                yield value
            elif key == "secrets" and isinstance(value, (list, dict)):
                yield from (n for n in value if isinstance(n, str))
            elif key == "env" and isinstance(value, dict):
                yield from (n for n, v in value.items() if isinstance(v, dict) and v.get("secret"))
            yield from _config_secret_names(value)


def secret_values(config, environ=None, extra=()):
    """The known runtime secret values, longest first: env vars factory.yaml names, env vars named like a secret, `extra`."""
    environ = os.environ if environ is None else environ
    names = set(_config_secret_names(config or {}))
    names |= {k for k in environ if any(p in k.upper() for p in SECRET_NAME_PARTS)}
    values = {environ[n] for n in names if environ.get(n)} | {s for s in extra if s}
    return sorted((v for v in values if len(v) >= MIN_SECRET_LENGTH), key=len, reverse=True)


def redact(text, secrets):
    for secret in secrets:
        text = text.replace(secret, REDACTED)
    return text


def _scalar(value, secrets):
    """A metadata or context value a sink may see: text redacted, a number, bool or None as is; anything else None."""
    if isinstance(value, str):
        return redact(value, secrets)
    return value if value is None or isinstance(value, (int, float, bool)) else None


def _text(name, content):
    """The text of run file `name` when its type is supported (`TEXT_EXTENSIONS`, UTF-8), else None."""
    if not name.lower().endswith(TEXT_EXTENSIONS):
        return None
    try:
        return content.decode("utf-8") if isinstance(content, bytes) else content
    except UnicodeDecodeError:
        return None


def export(run, files, secrets):
    """(the run context a sink may see, {name: redacted text}, [log-skipped lines])."""
    metadata = {k: _scalar(v, secrets) for k, v in (run.metadata or {}).items() if k in METADATA_KEYS}
    context = {f.name: _scalar(getattr(run, f.name), secrets) for f in dataclasses.fields(run) if f.name != "metadata"}
    safe = dataclasses.replace(run, metadata={k: v for k, v in metadata.items() if v is not None}, **context)
    out, skipped = {}, []
    for name, content in files.items():
        shown = redact(name, secrets)
        if (text := _text(name, content)) is None:
            skipped.append(f"log-skipped: {shown}: unsupported type")
        else:
            out[shown] = redact(text, secrets)
    return safe, out, skipped


def url_problem(url, secrets):
    """Why a sink's returned `url` must not be published, or None."""
    if not isinstance(url, str):
        return "not a string"
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        return "not a plain http(s) URL"
    if redact(url, secrets) != url:
        return "holds a secret"
    if any(k.lower() in SIGNED_PARAMS for k, _ in parse_qsl(parts.query + "&" + parts.fragment, keep_blank_values=True)):
        return "is a signed URL"
    return None


def load_sinks(config):
    """[(name, sink)] for the `log:` list of `config`; an entry that cannot be loaded is a warning, not an error."""
    sinks = []
    for entry in (config or {}).get("log") or []:
        name = entry.get("use") if isinstance(entry, dict) else entry
        settings = {k: v for k, v in entry.items() if k != "use"} if isinstance(entry, dict) else {}
        try:
            cls = plugins.registry(config, use=(("log", name),)).impl("log", name)
            if cls is None:
                raise ValueError("no plugin provides this log sink")
            sinks.append((name, cls(settings)))
        except Exception as e:  # shortcut: any load failure is isolated; a `factory validate` check for `log:` comes later
            LOG.warning("log-sink-unavailable: %s: %s", name, e)
    return sinks


def publish(config, run, files, environ=None, extra_secrets=(), sinks=None):
    """Give every `log:` sink the exported run; never raises."""
    result = LogResult()
    secrets = secret_values(config, environ, extra_secrets)
    safe, text_files, result.skipped = export(run, files, secrets)
    for line in result.skipped:
        LOG.warning(line)
    for name, sink in load_sinks(config) if sinks is None else sinks:
        need = getattr(sink, "needs", None)
        if (need and not safe.subject_kind) or (need == "pr" and not safe.pr_ref):
            continue
        try:
            url = sink.put(safe, dict(text_files))
        except Exception as e:
            result.warnings.append(f"log-sink-failed: {name}: {type(e).__name__}")
            LOG.warning("log-sink-failed: %s: %s", name, redact(str(e), secrets))
            continue
        if not url:
            continue
        problem = url_problem(url, secrets)
        if problem:
            result.warnings.append(f"log-url-dropped: {name}: {problem}")
            LOG.warning("log-url-dropped: %s: %s", name, problem)
        elif url not in result.urls:
            result.urls.append(url)
    return result


def trailer_links(result):
    """The lines a run's trailer adds for the external links of `result` (once each)."""
    return [f"Log: {url}" for url in result.urls]
