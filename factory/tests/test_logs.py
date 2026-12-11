"""Log sinks and the export boundary (logs.py, ports/log.py, the air and jsonl sinks): allowlisted metadata, supported
text files only, secret redaction before any sink, URL rejection, error isolation, no-PR and no-subject skips."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import logs  # noqa: E402
from factory_plugins.air.log import AirLogSink  # noqa: E402
from factory_plugins.jsonl.sink import JsonlLogSink  # noqa: E402
from ports.log import RunLogContext  # noqa: E402
from test_plugins import FakePlugins  # noqa: E402
import plugins  # noqa: E402

TOKEN = "ghp_supersecrettoken123"
ENV = {"MY_TOKEN": TOKEN, "HOME": "/root", "PLAIN": "visible-value"}


class Recorder:
    name = "rec"
    needs = None

    def __init__(self, url=None):
        self.url, self.calls = url, []

    def put(self, run, files):
        self.calls.append((run, files))
        return self.url


class Failing(Recorder):
    def put(self, run, files):
        raise RuntimeError(f"boom {TOKEN}")


def run_context(**kw):
    base = dict(run_id="r1", node="implement", subject_kind="ticket", subject_ref="#5", pr_ref="#7", outcome="done",
                model="m", tokens=10, duration_s=1.5)
    return RunLogContext(**{**base, **kw})


def publish(files=None, run=None, sinks=None, config=None):
    sinks = [("rec", Recorder())] if sinks is None else sinks
    return logs.publish(config or {}, run or run_context(), files or {}, environ=ENV, sinks=sinks), sinks


class ExportBoundary(unittest.TestCase):
    def test_only_allowlisted_metadata_reaches_a_sink(self):
        run = run_context(metadata={"branch": "ez/5-x", "prompt": "secret plan", "nested": {"a": 1}, "stage": "in-dev"})
        _, sinks = publish(run=run)
        self.assertEqual(sinks[0][1].calls[0][0].metadata, {"branch": "ez/5-x", "stage": "in-dev"})

    def test_supported_text_files_pass_and_others_are_skipped(self):
        files = {"a.md": "# a", "b.TXT": b"b", "c.json": "{}", "d.bin": b"\x00", "e.png": b"\x89PNG", ".env": "K=V"}
        result, sinks = publish(files)
        self.assertEqual(sorted(sinks[0][1].calls[0][1]), ["a.md", "b.TXT", "c.json"])
        self.assertEqual(sorted(result.skipped), sorted(f"log-skipped: {n}: unsupported type" for n in (".env", "d.bin", "e.png")))

    def test_undecodable_text_file_is_skipped(self):
        result, _ = publish({"a.txt": b"\xff\xfe"})
        self.assertEqual(result.skipped, ["log-skipped: a.txt: unsupported type"])

    def test_secret_is_redacted_in_metadata_and_text_files_and_names(self):
        run = run_context(subject_ref=f"#5 {TOKEN}", metadata={"branch": f"b-{TOKEN}"})
        _, sinks = publish({"a.md": f"token {TOKEN} and {TOKEN}", f"{TOKEN}.json": '{"k": "%s"}' % TOKEN}, run)
        seen, files = sinks[0][1].calls[0]
        self.assertNotIn(TOKEN, repr(seen) + repr(files))
        self.assertIn("[redacted]", files["a.md"])
        self.assertEqual(files["a.md"], "token [redacted] and [redacted]")

    def test_secret_names_come_from_factory_yaml(self):
        config = {"tracker": {"token_env": "YT"}, "secrets": ["OTHER"], "env": {"ENVSEC": {"secret": True}, "PLAIN": {}}}
        environ = {"YT": "yt-value-123", "OTHER": "other-value-1", "ENVSEC": "envsecret-1", "PLAIN": "plain-value"}
        self.assertEqual(set(logs.secret_values(config, environ)), {"yt-value-123", "other-value-1", "envsecret-1"})

    def test_short_values_and_plain_env_are_not_secrets(self):
        self.assertEqual(logs.secret_values({}, {"A_TOKEN": "x", "PLAIN": "visible-value"}), [])

    def test_sink_gets_redacted_text_before_compression(self):
        seen = []

        class Compressing(Recorder):
            def put(self, run, files):
                seen.append(files["a.md"].encode())
                return None

        publish({"a.md": TOKEN}, sinks=[("z", Compressing())])
        self.assertEqual(seen, [b"[redacted]"])


class ReturnedUrls(unittest.TestCase):
    def check(self, url):
        return publish(sinks=[("rec", Recorder(url))])[0]

    def test_plain_url_is_published_once(self):
        result, _ = publish(sinks=[("a", Recorder("https://air.example/run/1")), ("b", Recorder("https://air.example/run/1"))])
        self.assertEqual(result.urls, ["https://air.example/run/1"])
        self.assertEqual(logs.trailer_links(result), ["Log: https://air.example/run/1"])

    def test_secret_in_url_is_dropped(self):
        result = self.check(f"https://x.example/run?id={TOKEN}")
        self.assertEqual((result.urls, result.warnings), ([], ["log-url-dropped: rec: holds a secret"]))

    def test_signed_urls_are_dropped(self):
        for query in ("sig=abc", "Signature=abc", "X-Amz-Signature=abc", "token=abc", "access_token=abc"):
            with self.subTest(query):
                self.assertEqual(self.check(f"https://x.example/f?{query}").urls, [])

    def test_non_http_and_credential_urls_are_dropped(self):
        for url in ("file:///etc/passwd", "https://user:pw@x.example/", "javascript:alert(1)"):
            with self.subTest(url):
                self.assertEqual(self.check(url).urls, [])


class NonStringUrls(unittest.TestCase):
    def test_a_sink_returning_something_that_is_no_string_is_dropped_not_raised(self):
        for url in (5, ["https://x.example/"], b"https://x.example/", {"url": "https://x.example/"}):
            with self.subTest(url=url):
                result, _ = publish(sinks=[("rec", Recorder(url))])
                self.assertEqual((result.urls, result.warnings), ([], ["log-url-dropped: rec: not a string"]))
        self.assertEqual(logs.url_problem(None, []), "not a string")


class Dispatch(unittest.TestCase):
    def test_failing_sink_is_isolated_and_logged_without_the_secret(self):
        good = Recorder("https://x.example/ok")
        with self.assertLogs("factory.logs", "WARNING") as logged:
            result, _ = publish({"a.md": "x"}, sinks=[("bad", Failing()), ("good", good)])
        self.assertEqual(result.urls, ["https://x.example/ok"])
        self.assertEqual(result.warnings, ["log-sink-failed: bad: RuntimeError"])
        self.assertEqual(len(good.calls), 1)
        self.assertNotIn(TOKEN, "\n".join(logged.output))

    def test_pr_sink_skips_without_pr_and_ticket_sink_still_runs(self):
        pr, ticket = Recorder(), Recorder()
        pr.needs, ticket.needs = "pr", "ticket"
        publish(run=run_context(pr_ref=None), sinks=[("pr", pr), ("ticket", ticket)])
        self.assertEqual((len(pr.calls), len(ticket.calls)), (0, 1))

    def test_ticket_and_pr_sinks_skip_without_subject_but_plain_sinks_run(self):
        pr, ticket, plain = Recorder(), Recorder(), Recorder()
        pr.needs, ticket.needs = "pr", "ticket"
        publish(run=run_context(subject_kind=None, subject_ref=None, pr_ref=None), sinks=[("pr", pr), ("t", ticket), ("p", plain)])
        self.assertEqual((len(pr.calls), len(ticket.calls), len(plain.calls)), (0, 0, 1))

    def test_log_list_loads_air_and_jsonl_and_skips_unknown(self):
        with tempfile.TemporaryDirectory() as d, self.assertLogs("factory.logs", "WARNING"):
            path = Path(d) / "runs.jsonl"
            config = {"log": ["air", {"use": "jsonl", "path": str(path)}, "nope"]}
            result = logs.publish(config, run_context(metadata={"run_url": "https://air.example/r/1"}), {"a.md": "x"}, environ=ENV)
            self.assertEqual(result.urls, ["https://air.example/r/1"])
            self.assertEqual(len(path.read_text().splitlines()), 1)


class ThirdPartySink(FakePlugins):
    def test_a_third_party_sink_loads_through_the_registry_and_its_trust_check(self):
        self.plugin("chatty", 'provides={"log": {"chatlog": "fakeplug.chatty.impl:Sink"}}', """
            class Sink:
                def __init__(self, settings):
                    self.room = settings["room"]

                def put(self, run, files):
                    return "https://chat.example/" + self.room
            """)
        config = {"log": [{"use": "chatlog", "room": "ops"}]}
        self.assertEqual([n for n, _ in logs.load_sinks(config)], ["chatlog"])
        self.assertEqual(logs.publish(config, run_context(), {}, environ=ENV).urls, ["https://chat.example/ops"])

    def test_a_sink_from_an_untrusted_place_is_a_warning_not_a_load(self):
        self.plugin("chatty", 'provides={"log": {"chatlog": "fakeplug.chatty.impl:Sink"}}', "class Sink:\n    def __init__(self, s): pass\n")
        with patch.object(plugins, "trusted_roots", lambda: [ROOT]), self.assertLogs("factory.logs", "WARNING") as logged:
            plugins.reset()
            self.assertEqual(logs.load_sinks({"log": ["chatlog"]}), [])
        self.assertIn("untrusted-plugin", "\n".join(logged.output))


class BuiltInSinks(unittest.TestCase):
    def test_air_sink_returns_the_run_url_only_when_present_and_https(self):
        sink = AirLogSink({})
        self.assertEqual(sink.put(run_context(metadata={"run_url": "https://air.example/r/1"}), {}), "https://air.example/r/1")
        self.assertIsNone(sink.put(run_context(), {}))
        self.assertIsNone(sink.put(run_context(metadata={"run_url": "[redacted]"}), {}))

    def test_air_run_url_secret_is_redacted_before_the_sink(self):
        run = run_context(metadata={"run_url": f"https://air.example/r/{TOKEN}"})
        result, _ = publish(run=run, sinks=[("air", AirLogSink({}))])
        self.assertEqual(result.urls, ["https://air.example/r/[redacted]"])

    def test_jsonl_sink_appends_one_metadata_record_per_run_without_file_contents(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "sub" / "runs.jsonl"
            sink = JsonlLogSink({"path": str(path)})
            for n in (1, 2):
                logs.publish({}, run_context(run_id=f"r{n}", subject_ref=f"x {TOKEN}"),
                             {"a.md": f"body {TOKEN}", "b.bin": b"raw"}, environ=ENV, sinks=[("jsonl", sink)])
            text = path.read_text()
            rows = [json.loads(line) for line in text.splitlines()]
            self.assertEqual([r["run_id"] for r in rows], ["r1", "r2"])
            self.assertEqual(rows[0]["files"], ["a.md"])
            self.assertNotIn(TOKEN, text)
            self.assertNotIn("body", text)
            self.assertNotIn("raw", text)

    def test_jsonl_default_path(self):
        self.assertEqual(JsonlLogSink({}).path, Path(".factory/runs.jsonl"))


if __name__ == "__main__":
    unittest.main()
