import base64
import gzip
import http.server
import json
import os
import shutil
import signal
import tempfile
import threading
import time
import unittest
from unittest import mock

import coalesce_quality_dbt as q


def artifact(kind, invocation_id="inv-1", **extra):
    content = {
        "metadata": {
            "dbt_schema_version": "https://schemas.getdbt.com/dbt/%s/v1.json" % kind,
            "invocation_id": invocation_id,
        }
    }
    content.update(extra)
    return json.dumps(content)


class FakeServer:
    """Answers each POST with the next status in statuses, and keeps the requests."""

    def __init__(self, statuses):
        self.statuses = list(statuses)
        self.requests = []
        server = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                server.requests.append((self.path, dict(self.headers), body))
                status = server.statuses.pop(0) if server.statuses else 200
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        self.httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def body(self, i=-1):
        body = self.requests[i][2]
        return json.loads(gzip.decompress(body))


class UploadTest(unittest.TestCase):
    def setUp(self):
        self.project = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.project)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("QUALITY_", "AIRFLOW_CTX_", "DBT_"))}
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        delays = mock.patch.object(q, "_RETRY_DELAYS", (0, 0, 0))
        delays.start()
        self.addCleanup(delays.stop)

    def write(self, relpath, content):
        path = os.path.join(self.project, relpath)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(content)
        return path

    def server(self, statuses=()):
        server = FakeServer(statuses)
        self.addCleanup(server.close)
        return server

    def upload(self, server, **kwargs):
        kwargs.setdefault("token", "st-test")
        kwargs.setdefault("project_dir", self.project)
        kwargs.setdefault("git_context", False)
        return q.upload_dbt_artifacts(endpoint=server.url, **kwargs)

    def test_uploads_the_artifacts_of_the_target_dir(self):
        self.write("target/manifest.json", artifact("manifest"))
        self.write("target/run_results.json", artifact("run-results"))
        self.write("target/sources.json", artifact("sources"))
        self.write("target/catalog.json", artifact("catalog"))
        self.write("target/graph_summary.json", "{}")
        server = self.server()

        self.assertTrue(self.upload(server))

        path, headers, _ = server.requests[0]
        self.assertEqual("/api/ingest/dbt/v1/invocation", path)
        self.assertEqual("Bearer st-test", headers["Authorization"])
        self.assertEqual("gzip", headers["Content-Encoding"])
        body = server.body()
        self.assertEqual(
            [["manifestJson"], ["runResultsJson"], ["sourcesJson"], ["catalogJson"]],
            [list(a) for a in body["artifacts"]],
        )
        self.assertEqual(artifact("manifest"), base64.b64decode(body["artifacts"][0]["manifestJson"]).decode())
        self.assertEqual("coalesce-quality-dbt-python/" + q.__version__, body["uploaderVersion"])
        self.assertNotIn("args", body)
        self.assertNotIn("exitCode", body)

    def test_sends_the_run_details(self):
        self.write("target/run_results.json", artifact("run-results"))
        log = self.write("dbt.log", "1 of 1 OK")
        server = self.server()

        with mock.patch.dict(os.environ, {"AIRFLOW_CTX_DAG_ID": "dag", "OTHER": "x"}):
            self.upload(
                server,
                args="build --select 'my model'",
                exit_code=1,
                log_file=log,
                stderr="oops",
                environment_vars={"run": 7},
                git_context={"cloneUrl": "u", "branch": "b", "commitSha": "c"},
            )

        body = server.body()
        self.assertEqual(["build", "--select", "my model"], body["args"])
        self.assertEqual(1, body["exitCode"])
        self.assertEqual(b"1 of 1 OK", base64.b64decode(body["stdOut"]))
        self.assertEqual(b"oops", base64.b64decode(body["stdErr"]))
        self.assertEqual({"AIRFLOW_CTX_DAG_ID": "dag", "run": "7"}, body["environmentVars"])
        self.assertEqual({"cloneUrl": "u", "branch": "b", "commitSha": "c"}, body["gitContext"])

    def test_extra_artifacts_are_identified_by_their_metadata(self):
        self.write("target/manifest.json", artifact("manifest"))
        earlier = self.write("saved/seed_results.json", artifact("run-results", invocation_id="inv-0"))
        not_an_artifact = self.write("saved/other.json", "{}")
        server = self.server()

        same_as_target = self.write("saved/manifest.json", artifact("manifest"))

        self.upload(server, extra_artifacts=[earlier, not_an_artifact, same_as_target])

        self.assertEqual([["manifestJson"], ["runResultsJson"]], [list(a) for a in server.body()["artifacts"]])

    def test_old_artifacts_without_a_schema_version_are_identified_by_name(self):
        self.write("target/manifest.json", json.dumps({"nodes": {}}))
        self.write("target/run_results.json", "{not json")
        server = self.server()

        self.upload(server)

        self.assertEqual([["manifestJson"]], [list(a) for a in server.body()["artifacts"]])

    def test_target_dir_resolution_order(self):
        self.assertEqual(os.path.join(self.project, "target"), q.resolve_target_dir(self.project))
        self.write("dbt_project.yml", "name: p\ntarget-path: \"from_project\"  # comment\n")
        self.assertEqual(os.path.join(self.project, "from_project"), q.resolve_target_dir(self.project))
        with mock.patch.dict(os.environ, {"DBT_TARGET_PATH": "from_env"}):
            self.assertEqual(os.path.join(self.project, "from_env"), q.resolve_target_dir(self.project))
            args = ["run", "--target-path=from_args"]
            self.assertEqual(os.path.join(self.project, "from_args"), q.resolve_target_dir(self.project, args))
            with mock.patch.dict(os.environ, {"QUALITY_TARGET_DIR": "/abs/override"}):
                self.assertEqual("/abs/override", q.resolve_target_dir(self.project, args))

    def test_token_and_endpoint_from_the_environment(self):
        self.write("target/manifest.json", artifact("manifest"))
        server = self.server()

        with mock.patch.dict(os.environ, {"QUALITY_TOKEN": "st-env", "QUALITY_API_ENDPOINT": server.url}):
            self.assertTrue(q.upload_dbt_artifacts(project_dir=self.project, git_context=False))

        self.assertEqual("Bearer st-env", server.requests[0][1]["Authorization"])

    def test_tries_again_after_a_server_error(self):
        self.write("target/manifest.json", artifact("manifest"))
        server = self.server([503, 502])

        self.assertTrue(self.upload(server))
        self.assertEqual(3, len(server.requests))

    def test_does_not_try_again_when_the_token_is_refused(self):
        self.write("target/manifest.json", artifact("manifest"))
        server = self.server([401])

        self.assertFalse(self.upload(server))
        self.assertEqual(1, len(server.requests))

    def test_by_default_an_error_is_logged_and_never_raised(self):
        server = self.server()

        with self.assertLogs(q.logger, "ERROR") as logs:
            self.assertFalse(self.upload(server))
            self.assertFalse(q.upload_dbt_artifacts(project_dir=self.project))

        self.assertIn("no dbt artifacts found", logs.output[0])
        self.assertIn("no token", logs.output[1])
        self.assertEqual([], server.requests)

    def test_on_error_raise(self):
        self.write("target/manifest.json", artifact("manifest"))
        server = self.server([503, 503, 503, 503])

        with self.assertRaises(q.UploadError) as raised:
            self.upload(server, on_error="raise")

        self.assertEqual(503, raised.exception.status)
        self.assertEqual(4, raised.exception.attempts)

    def test_on_error_raise_when_nothing_was_sent(self):
        with self.assertRaises(q.UploadError) as raised:
            self.upload(self.server(), on_error="raise")

        self.assertIsNone(raised.exception.status)
        self.assertEqual(0, raised.exception.attempts)

    def test_on_error_warn(self):
        with self.assertWarns(q.UploadWarning):
            self.assertFalse(self.upload(self.server(), on_error="warn"))

    def test_on_error_ignore(self):
        with mock.patch.object(q.logger, "error") as log_error:
            self.assertFalse(self.upload(self.server(), on_error="ignore"))
        log_error.assert_not_called()

    def test_on_error_callable(self):
        self.write("target/manifest.json", artifact("manifest"))
        errors = []

        self.assertFalse(self.upload(self.server([401]), on_error=errors.append))

        self.assertEqual(1, len(errors))
        self.assertEqual(401, errors[0].status)
        self.assertEqual(1, errors[0].attempts)

    def test_on_error_must_be_known(self):
        with self.assertRaises(ValueError):
            self.upload(self.server(), on_error="loud")

    def test_cli_fails_only_when_asked(self):
        server = self.server([401, 401])
        env = {"QUALITY_TOKEN": "st-test", "QUALITY_API_ENDPOINT": server.url, "QUALITY_TARGET_DIR": self.project}
        self.write("manifest.json", artifact("manifest"))

        with mock.patch.dict(os.environ, env), mock.patch.object(q, "collect_git_context", return_value={}):
            self.assertEqual(0, q.main(["upload"]))
            self.assertEqual(1, q.main(["upload", "--fail-on-error"]))
            self.assertEqual(0, q.main(["upload", "--fail-on-error"]))  # The server accepts the third upload.

    def test_git_context_of_the_project(self):
        if shutil.which("git") is None:
            self.skipTest("git is not installed")
        q.subprocess.run(["git", "init", "-q", "-b", "main"], cwd=self.project, check=True)
        q.subprocess.run(["git", "remote", "add", "origin", "https://example.com/p.git"], cwd=self.project, check=True)
        q.subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "x"],
            cwd=self.project,
            check=True,
        )

        context = q.collect_git_context(self.project)

        self.assertEqual("https://example.com/p.git", context["cloneUrl"])
        self.assertEqual("main", context["branch"])
        self.assertEqual(40, len(context["commitSha"]))

    def test_wrap_mode_runs_dbt_and_keeps_its_exit_code(self):
        self.write("target/manifest.json", artifact("manifest"))
        fake_dbt = self.write("fake_dbt.py", "import sys\nprint('ran', sys.argv[1:])\nsys.exit(2)\n")
        server = self.server()
        env = {
            "QUALITY_TOKEN": "st-test",
            "QUALITY_API_ENDPOINT": server.url,
            "QUALITY_DBT_BIN": q.sys.executable,
        }
        cwd = os.getcwd()
        os.chdir(self.project)
        self.addCleanup(os.chdir, cwd)

        with mock.patch.dict(os.environ, env), mock.patch.object(q, "collect_git_context", return_value={}):
            exit_code = q.main([fake_dbt, "build"])

        self.assertEqual(2, exit_code)
        body = server.body()
        self.assertEqual([fake_dbt, "build"], body["args"])
        self.assertEqual(2, body["exitCode"])
        self.assertIn(b"ran ['build']", base64.b64decode(body["stdOut"]))

    def signal_wrapper_when_dbt_is_ready(self, ready_file, sig, delay=0.0):
        """Sends sig to this process, which runs the wrapper, once dbt wrote ready_file."""

        def send():
            for _ in range(500):
                if os.path.exists(ready_file):
                    time.sleep(delay)
                    os.kill(os.getpid(), sig)
                    return
                time.sleep(0.01)

        threading.Thread(target=send, daemon=True).start()

    def cancelled_wrap_mode(self, sig, dbt_script, grace_period="10"):
        self.write("target/manifest.json", artifact("manifest"))
        fake_dbt = self.write("fake_dbt.py", dbt_script)
        ready = os.path.join(self.project, "ready")
        server = self.server()
        env = {
            "QUALITY_TOKEN": "st-test",
            "QUALITY_API_ENDPOINT": server.url,
            "QUALITY_DBT_BIN": q.sys.executable,
            "QUALITY_DBT_CANCEL_GRACE_PERIOD": grace_period,
        }
        cwd = os.getcwd()
        os.chdir(self.project)
        self.addCleanup(os.chdir, cwd)
        self.signal_wrapper_when_dbt_is_ready(ready, sig)

        with mock.patch.dict(os.environ, env), mock.patch.object(q, "collect_git_context", return_value={}):
            exit_code = q.main([fake_dbt, ready])

        return exit_code, server

    # dbt traps SIGINT to cancel its queries, then exits with 130.
    TRAPS_SIGINT = (
        "import signal, sys, time\n"
        "def stop(*_):\n"
        "    print('cancelled the queries', flush=True)\n"
        "    sys.exit(130)\n"
        "signal.signal(signal.SIGINT, stop)\n"
        "open(sys.argv[1], 'w').close()\n"
        "time.sleep(30)\n"
    )

    @unittest.skipUnless(os.name == "posix", "process groups are POSIX only")
    def test_sigterm_cancels_dbt_and_still_uploads(self):
        exit_code, server = self.cancelled_wrap_mode(signal.SIGTERM, self.TRAPS_SIGINT)

        self.assertEqual(130, exit_code)
        body = server.body()
        self.assertEqual(130, body["exitCode"])
        self.assertIn(b"cancelled the queries", base64.b64decode(body["stdOut"]))

    @unittest.skipUnless(os.name == "posix", "process groups are POSIX only")
    def test_sigint_cancels_dbt_and_still_uploads(self):
        exit_code, server = self.cancelled_wrap_mode(signal.SIGINT, self.TRAPS_SIGINT)

        self.assertEqual(130, exit_code)
        self.assertEqual(130, server.body()["exitCode"])

    @unittest.skipUnless(os.name == "posix", "process groups are POSIX only")
    def test_dbt_that_ignores_sigint_is_killed_after_the_grace_period(self):
        ignores_sigint = (
            "import signal, sys, time\n"
            "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
            "open(sys.argv[1], 'w').close()\n"
            "time.sleep(30)\n"
        )
        started = time.monotonic()

        exit_code, server = self.cancelled_wrap_mode(signal.SIGTERM, ignores_sigint, grace_period="300ms")

        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(128 + signal.SIGKILL, exit_code)
        self.assertEqual(128 + signal.SIGKILL, server.body()["exitCode"])

    @unittest.skipUnless(os.name == "posix", "process groups are POSIX only")
    def test_snowflake_cancel_probe_cancels_its_query(self):
        # The probe of the Go wrapper's tests: it stands for dbt-snowflake, which
        # cancels its queries (cursor.cancel()) only when it gets SIGINT, not SIGKILL.
        probe = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "command", "testdata", "snowflake_cancel_probe.py")
        if not os.path.exists(probe):
            self.skipTest("the probe is in the synq-dbt repository only")
        ready = os.path.join(self.project, "ready")
        wrapper_probe = self.write(
            "probe.py",
            "import runpy, sys\nopen(%r, 'w').close()\nsys.argv = [%r]\nrunpy.run_path(%r, run_name='__main__')\n"
            % (ready, probe, probe),
        )
        self.write("target/manifest.json", artifact("manifest"))
        server = self.server()
        env = {"QUALITY_TOKEN": "st-test", "QUALITY_API_ENDPOINT": server.url, "QUALITY_DBT_BIN": q.sys.executable}
        cwd = os.getcwd()
        os.chdir(self.project)
        self.addCleanup(os.chdir, cwd)
        # The probe prints STARTED after its handler is set: wait for it, not only for the file.
        self.signal_wrapper_when_dbt_is_ready(ready, signal.SIGTERM, delay=0.5)

        with mock.patch.dict(os.environ, env), mock.patch.object(q, "collect_git_context", return_value={}):
            exit_code = q.main([wrapper_probe])

        stdout = base64.b64decode(server.body()["stdOut"]).decode()
        self.assertIn("STARTED", stdout)
        self.assertIn("SIGNAL_RECEIVED=%d" % signal.SIGINT, stdout)
        self.assertIn("FINAL_STATE=cancelled", stdout)
        self.assertNotIn("COMPLETED", stdout)
        self.assertEqual(130, exit_code)

    @unittest.skipUnless(os.name == "posix" and shutil.which("sh"), "process groups are POSIX only")
    def test_cancel_kills_a_grandchild_that_ignores_sigint(self):
        # A shell starts "cmd &" with SIGINT ignored, so only SIGKILL stops it.
        pid_file = os.path.join(self.project, "grandchild.pid")
        ready = os.path.join(self.project, "ready")
        os.environ["QUALITY_DBT_CANCEL_GRACE_PERIOD"] = "500ms"
        self.signal_wrapper_when_dbt_is_ready(ready, signal.SIGTERM)

        started = time.monotonic()
        q.run_dbt(["sh", "-c", "sleep 60 & echo $! > %s; touch %s; sleep 60" % (pid_file, ready)])

        self.assertLess(time.monotonic() - started, 10)
        pid = int(open(pid_file).read())
        time.sleep(0.2)
        try:
            os.kill(pid, 0)
            os.kill(pid, signal.SIGKILL)
            self.fail("the grandchild %d is still alive after the cancel" % pid)
        except ProcessLookupError:
            pass

    @unittest.skipUnless(os.name == "posix" and shutil.which("sh"), "needs sh")
    def test_a_grandchild_holding_the_output_does_not_hang_the_wrapper(self):
        os.environ["QUALITY_DBT_CANCEL_GRACE_PERIOD"] = "500ms"
        started = time.monotonic()

        exit_code, out, _ = q.run_dbt(["sh", "-c", "echo done; sleep 30 & exit 3"])

        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(3, exit_code)
        self.assertEqual(b"done\n", out)

    @unittest.skipUnless(shutil.which("sh"), "needs sh")
    def test_output_is_captured_whole(self):
        _, out, _ = q.run_dbt(["sh", "-c", "printf 'a\\n\\nb\\n'"])
        self.assertEqual(b"a\n\nb\n", out)

        _, out, _ = q.run_dbt(["sh", "-c", "head -c 102400 /dev/zero | tr '\\0' 'a'; echo; echo MARKER"])
        self.assertEqual(102400 + len("\nMARKER\n"), len(out))

        for _ in range(5):
            _, out, _ = q.run_dbt(["sh", "-c", "i=0; while [ $i -lt 5000 ]; do i=$((i+1)); echo line$i; done"])
            self.assertEqual(5000, out.count(b"\n"))

    def test_output_is_shown_in_a_notebook(self):
        # A notebook's sys.stdout takes str and has no binary buffer.
        class NotebookStream:
            def __init__(self):
                self.text = []

            def write(self, text):
                self.text.append(text)

            def flush(self):
                pass

        stream = NotebookStream()
        with mock.patch.object(q.sys, "stdout", stream):
            exit_code, out, _ = q.run_dbt([q.sys.executable, "-c", "print('héllo')"])

        self.assertEqual(0, exit_code)
        self.assertEqual("héllo\n", "".join(stream.text).replace("\r\n", "\n"))
        self.assertEqual("héllo", out.decode("utf-8").strip())

    def test_signal_handlers_are_restored(self):
        before = signal.getsignal(signal.SIGTERM)
        self.write("target/manifest.json", artifact("manifest"))

        q.run_dbt([q.sys.executable, "-c", "pass"])

        self.assertIs(before, signal.getsignal(signal.SIGTERM))

    def test_cancel_grace_period(self):
        for value, seconds in (("", 15), ("30", 30), ("30s", 30), ("1m", 60), ("500ms", 0.5), ("soon", 15), ("0", 15)):
            with mock.patch.dict(os.environ, {"QUALITY_DBT_CANCEL_GRACE_PERIOD": value}):
                self.assertEqual(seconds, q._cancel_grace_period(), value)

    def test_wrap_mode_fails_on_a_failed_upload_only_when_asked(self):
        self.write("target/manifest.json", artifact("manifest"))
        fake_dbt = self.write("fake_dbt.py", "import sys\nsys.exit(int(sys.argv[1]))\n")
        server = self.server([401, 401, 401])
        env = {"QUALITY_TOKEN": "st-test", "QUALITY_API_ENDPOINT": server.url, "QUALITY_DBT_BIN": q.sys.executable}
        cwd = os.getcwd()
        os.chdir(self.project)
        self.addCleanup(os.chdir, cwd)

        with mock.patch.dict(os.environ, env), mock.patch.object(q, "collect_git_context", return_value={}):
            self.assertEqual(0, q.main([fake_dbt, "0"]))
            with mock.patch.dict(os.environ, {"QUALITY_FAIL_ON_ERROR": "true"}):
                self.assertEqual(1, q.main([fake_dbt, "0"]))
                self.assertEqual(2, q.main([fake_dbt, "2"]))  # A failed dbt keeps its own exit code.


if __name__ == "__main__":
    unittest.main()
