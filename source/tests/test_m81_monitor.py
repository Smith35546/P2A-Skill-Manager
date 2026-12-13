import json
from pathlib import Path
import tempfile
import time
import unittest

from test_m8_history import counts, token
from test_m8_usage import command, lines
from p2a.monitor_quota import QuotaUnavailable, project
from p2a.catalog import Catalog
from p2a.manager import Manager
from test_m4_mcp import initialize, request


class MonitorLifecycle(unittest.TestCase):
    def test_opt_in_local_diagnostics_file_keeps_mcp_stdout_unchanged(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            store, trace = base/"skills", base/"diagnostics.jsonl"
            with Manager(store), Catalog(store, writable=True):
                pass
            frames = b"\n".join([initialize(), request(None, "notifications/initialized"),
                request(2, "tools/call", name="search_skills", arguments={"query": "private-query-marker"})]).decode()+"\n"
            standard = command("mcp", "--store", store, input=frames)
            opted = command("mcp", "--store", store, "--diagnostics-file", trace, input=frames)
            self.assertEqual(opted.returncode, 0, opted.stderr)
            self.assertEqual(opted.stdout, standard.stdout)
            self.assertEqual(opted.stderr, "")
            output = trace.read_text(encoding="utf-8")
            self.assertNotIn("private-query-marker", output)
            self.assertEqual(json.loads(output)["schema_version"], 2)
            restarted = command("mcp", "--store", store, "--diagnostics-file", trace, input=frames)
            self.assertEqual(restarted.stdout, standard.stdout)
            self.assertEqual(len(trace.read_text(encoding="utf-8").splitlines()), 2)
            for name in ("unrelated.jsonl", "manager.sqlite3"):
                foreign = base / name
                foreign.write_bytes(b'{"private":true}\n')
                safe = command("mcp", "--store", store, "--diagnostics-file", foreign, input=frames)
                self.assertEqual(safe.stdout, standard.stdout)
                self.assertEqual(foreign.read_bytes(), b'{"private":true}\n')

    @unittest.skipUnless(__import__("os").name == "nt", "local Windows panel")
    def test_panel_refreshes_appended_diagnostics_and_expires_quota(self):
        import tkinter as tk
        from p2a.monitor_panel import open_panel
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            trace = base/"diagnostics.jsonl"
            fields = {"schema_version": 2, "instance_id": "a"*32, "queue_rejections_total": 0,
                      "response_bytes": 15, "duration_ms": 0.5, "tool": "search_skills"}
            trace.write_text(lines([fields | {"sequence": 1}]), encoding="utf-8")
            quota = {"source": "account_rate_limits_read","status": "observed",
                     "observed_at": "2025-11-03T12:30:00+00:00",
                     "windows": [{"used_percent": 23, "remaining_percent": 77,
                                  "duration_minutes": 300, "reset_at": "2025-11-03T17:00:00+00:00"}]}
            (base/"quota.json").write_text(json.dumps(quota), encoding="utf-8")
            root = tk.Tk()
            root.withdraw()
            callbacks = []
            root.after = lambda delay, f: callbacks.append(f)
            try:
                _, metrics, diag = open_panel(root, base/"not-observed.db", "sample", diagnostics=trace, state_dir=base)
                self.assertIn("检索 1", diag.get())
                self.assertIn("已重置", metrics.get())
                self.assertNotIn("77%", metrics.get())
                with trace.open("a", encoding="utf-8") as f:
                    f.write(lines([fields | {"sequence": 2}]))
                callbacks.pop(0)()
                self.assertIn("检索 2", diag.get())
                trace.unlink()
                callbacks.pop(0)()
                self.assertIn("无法读取", diag.get())
                self.assertNotIn("检索 2", diag.get())
            finally:
                root.destroy()

    def test_managed_summary_includes_only_authorized_independent_roots(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            state, home = base/"monitor", base/"codex"
            directory = home/"sessions"
            directory.mkdir(parents=True)
            candidates = [("visible", "11111111-2222-4333-8444-555555555555", None, 10),
                          ("child", "22222222-2222-4333-8444-555555555555", "11111111-2222-4333-8444-555555555555", 50),
                          ("other", "33333333-2222-4333-8444-555555555555", None, 99)]
            for alias, uid, parent, amount in candidates:
                header = {"type": "session_meta", "payload": {"id": uid, "source": "cli", "parent_thread_id": parent}}
                (directory/f"rollout-2026-12-11T10-00-00-{uid}.jsonl").write_text(
                    lines([header, token(1, counts(100, 50, 20)), token(2, counts(100+amount, 50, 20))]),
                    encoding="utf-8")
            selected = [part for alias, uid, _, _ in candidates for part in ("--session", f"{alias}={uid}")]
            args = ("--state-dir", state)
            try:
                before = command("monitor", "start", *args, "--codex-home", home, *selected)
                self.assertEqual(before.returncode, 0, before.stderr)
                deadline = time.monotonic()+10
                while time.monotonic() < deadline:
                    if len(json.loads(command("monitor", "status", *args).stdout).get("streams", {})) == 3:
                        break
                    time.sleep(0.15)
                result = command("monitor", "query", *args, "--aggregate", "--start", "2026-12-11",
                                 "--end", "2026-12-12")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["interval"]["total_tokens"], 109)
                store = base/"skill"
                with Manager(store), Catalog(store, writable=True):
                    pass
                frames = b"\n".join([initialize(), request(None, "notifications/initialized"),
                    request(2, "tools/call", name="get_usage_summary", arguments={}),
                    request(3, "tools/call", name="get_session_usage", arguments={"stream": "child"}),
                    request(4, "tools/call", name="get_session_usage", arguments={"stream": "other"})]).decode()+"\n"
                check = command("mcp", "--store", store, "--usage-db", state/"usage.sqlite3",
                                "--usage-stream", "visible", "--usage-stream", "child", input=frames)
                self.assertEqual(check.returncode, 0, check.stderr)
                results = {x["id"]: x["result"] for x in map(json.loads, check.stdout.splitlines())}
                aggregate = results[2]["structuredContent"]
                self.assertEqual(aggregate["interval"]["total_tokens"], 10)
                self.assertEqual(aggregate["excluded_streams"], 1)
                self.assertEqual(results[3]["structuredContent"]["origin"], "child")
                self.assertTrue(results[4]["isError"])
            finally:
                command("monitor", "stop", *args)

    def test_account_quota_projection_includes_observation_and_rejects_non_integer_percent(self):
        now = 1800000000
        snapshot = {"rateLimits": {"limitId": "codex", "primary": {
            "usedPercent": 23, "windowDurationMins": 300, "resetsAt": now + 100}}}
        r = project(snapshot, now=now)
        self.assertEqual(r["status"], "observed")
        self.assertTrue(r["observed_at"].endswith("+00:00"))
        self.assertEqual(r["windows"][0]["remaining_percent"], 77)
        for bad in (True, 23.0, "23", None, -1, 101):
            snapshot["rateLimits"]["primary"]["usedPercent"] = bad
            with self.subTest(percent=bad), self.assertRaises(QuotaUnavailable):
                project(snapshot, now=now)

    def test_start_stop_restart_reuses_selection_and_import_cursor(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            state, home = base / "monitor", base / "codex"
            directory = home / "sessions/2026/12/11"
            directory.mkdir(parents=True)
            thread = "11111111-2222-4333-8444-555555555555"
            log = directory / f"rollout-2026-12-11T10-00-00-{thread}.jsonl"
            header = {"type": "session_meta", "payload": {"id": thread, "source": "cli"}}
            log.write_text(lines([header, token(1, counts(7, 2, 1)), token(2, counts(17, 4, 3))]), encoding="utf-8")
            def run(action, *options):
                return command("monitor", action, "--state-dir", state, *options)
            def expect(delta):
                deadline = time.monotonic() + 12
                while time.monotonic() < deadline:
                    read = run("query", "--stream", "alpha")
                    if read.returncode == 0 and json.loads(read.stdout)["interval"]["total_tokens"] == delta:
                        return
                    time.sleep(0.15)
                self.fail(f"monitor did not observe expected interval {delta}")
            try:
                start = run("start", "--codex-home", home, "--session", "alpha="+thread)
                self.assertEqual(start.returncode, 0, start.stderr)
                expect(12)
                status = json.loads(run("status").stdout)
                self.assertEqual(status["state"], "running")
                self.assertNotIn(thread, str(status))
                result = run("stop")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(run("status").stdout)["state"], "stopped")
                with log.open("a", encoding="utf-8") as handle:
                    handle.write(lines([token(3, counts(24, 7, 5))]))
                restart = run("start")
                self.assertEqual(restart.returncode, 0, restart.stderr)
                expect(21)
                self.assertIsNotNone(json.loads(run("status").stdout)["last_update"])
            finally:
                run("stop")

    def test_first_partial_header_can_be_retried_without_adopting_unrelated_file(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            db, feed = base / "monitor.db", base / "feed.jsonl"
            header = {"type": "p2a_feed", "version": 1, "generation": "4"*32}
            full = lines([header, token(1, counts(5, 1, 1)), token(2, counts(9, 3, 2))])
            feed.write_text(full[:13], encoding="utf-8")
            opts = ("monitor-feed", "--feed", feed, "--history-db", db, "--stream", "sample")
            rejected = command(*opts)
            self.assertEqual(rejected.returncode, 2)
            feed.write_text(full, encoding="utf-8")
            retried = command(*opts)
            self.assertEqual(retried.returncode, 0, retried.stderr)
            self.assertEqual(json.loads(retried.stdout)["interval"]["total_tokens"], 5)
            foreign = base / "keep.db"
            foreign.touch()
            self.assertEqual(command("monitor-feed", "--feed", feed, "--history-db", foreign,
                                     "--stream", "sample").returncode, 2)
            self.assertEqual(foreign.read_bytes(), b"")
