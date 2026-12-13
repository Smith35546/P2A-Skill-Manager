import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from p2a.catalog import Catalog
from p2a.manager import Manager
from test_m4_mcp import initialize, request
from test_m8_history import counts, token


MAIN = Path(__file__).resolve().parents[1] / "main.py"


def command(*args, input=None):
    return subprocess.run([sys.executable, "-X", "utf8", "-B", "-I", "-S", str(MAIN), *map(str, args)],
                          input=input, capture_output=True, encoding="utf-8", timeout=15)


def lines(rows):
    return "".join(json.dumps(row) + "\n" for row in rows)


class Usage(unittest.TestCase):
    def test_incremental_feed_retries_partial_and_refuses_unproven_rotation(self):
        with tempfile.TemporaryDirectory() as d:
            db, feed = Path(d, "history.db"), Path(d, "projection.jsonl")
            start = {"type": "p2a_feed", "version": 1, "generation": "a"*32}
            first = token(1, counts(10, 3, 4))
            next_row = token(2, counts(40, 8, 10))
            initial = lines([start, first])
            partial = lines([next_row])
            feed.write_text(initial + partial[:20], encoding="utf-8")
            args = ("monitor-feed", "--feed", feed, "--history-db", db, "--stream", "fixture")
            def poll():
                result = command(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                return json.loads(result.stdout)
            self.assertIsNone(poll()["interval"]["total_tokens"])
            with feed.open("a", encoding="utf-8") as f:
                f.write(partial[20:])
            self.assertEqual(poll()["interval"]["total_tokens"], 36)
            self.assertEqual(poll()["interval"]["total_tokens"], 36)
            feed.write_text(lines([start | {"generation": "b"*32}, next_row]), encoding="utf-8")
            self.assertEqual(command(*args).returncode, 2)
            self.assertEqual(json.loads(command("monitor-query", "--history-db", db, "--stream",
                                                "fixture").stdout)["interval"]["total_tokens"], 36)

    def test_usage_tools_default_off_and_selected_stream_only(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d, "usage.sqlite3")
            store = Path(d, "manager")
            with Manager(store), Catalog(store, writable=True):
                pass
            for alias, count in [("allowed", 25), ("private", 717)]:
                imported = command("monitor-history", "--history-db", db, "--stream", alias,
                                   input=lines([token(1, counts(5, 0, 1)), token(2, counts(count, 1, 1))]))
                self.assertEqual(imported.returncode, 0, imported.stderr)
            calls = (request(2, "tools/list"), request(3, "tools/call", name="get_session_usage",
                                                        arguments={"stream": "allowed"}),
                     request(4, "tools/call", name="get_session_usage", arguments={"stream": "private"}),
                     request(5, "tools/call", name="get_session_usage",
                             arguments={"stream": "allowed", "path": str(db)}),
                     request(6, "tools/call", name="get_usage_summary", arguments={}),
                     request(7, "tools/call", name="list_skill_catalog", arguments={}))
            payload = b"\n".join([initialize(), request(None, "notifications/initialized"), *calls]).decode() + "\n"
            default = command("mcp", "--store", store, input=payload)
            self.assertEqual(default.returncode, 0, default.stderr)
            normal = {row["id"]: row for row in map(json.loads, default.stdout.splitlines())}
            self.assertEqual(len(normal[2]["result"]["tools"]), 3)
            self.assertEqual(normal[3]["error"]["code"], -32602)
            options = ("--usage-db", db, "--usage-stream", "allowed")
            before = db.read_bytes()
            enabled = command("mcp", "--store", store, *options, input=payload)
            self.assertEqual(enabled.returncode, 0, enabled.stderr)
            results = {row["id"]: row for row in map(json.loads, enabled.stdout.splitlines())}
            self.assertEqual(len(results[2]["result"]["tools"]), 5)
            cli = command("monitor-query", "--history-db", db, "--stream", "allowed")
            self.assertEqual(results[3]["result"]["structuredContent"], json.loads(cli.stdout))
            self.assertEqual(results[6]["result"]["structuredContent"]["interval"]["input_tokens"], 20)
            for index in (4, 5):
                self.assertTrue(results[index]["result"]["isError"])
            self.assertNotIn("717", enabled.stdout)
            self.assertEqual(results[7], normal[7])
            self.assertEqual(db.read_bytes(), before)
            unavailable = command("mcp", "--store", store, "--usage-db", Path(d, "absent.db"),
                                  "--usage-stream", "allowed", input=payload)
            rows = {row["id"]: row for row in map(json.loads, unavailable.stdout.splitlines())}
            self.assertTrue(rows[3]["result"]["isError"])
            self.assertEqual(rows[7], normal[7])

    def test_import_query_uses_observation_date_and_never_adds_inherited_or_nested_counts(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d, "usage.sqlite3")
            a = token(2, counts(100, 60, 40, 20, 3))
            b = token(3, counts(125, 70, 48, 23, 6), counts(25, 10, 8, 3, 3))
            c = token(4, counts(140, 78, 55, 26, 7), counts(15, 8, 7, 3, 1))
            c["timestamp"] = "2026-12-12T12:30:00Z"
            rows = [dict(type="turn_context", ordinal=1, payload={"model": "gpt-fixture"}),
                    a, b, c, dict(type="compacted", ordinal=5, payload={"text": "private-marker"})]
            for _ in range(2):
                result = command("monitor-history", "--history-db", db, "--stream", "child", "--origin", "child",
                                 input=lines(rows))
                self.assertEqual(result.returncode, 0, result.stderr)
            result = command("monitor-query", "--history-db", db, "--stream", "child",
                             "--start", "2026-12-12", "--end", "2026-12-13")
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["interval"]["total_tokens"], 22)
            self.assertEqual(payload["interval"]["uncached_input_tokens"], 7)
            self.assertEqual(payload["interval"]["reasoning_output_tokens"], 3)
            self.assertEqual(payload["interval"]["cache_write_input_tokens"], 1)
            self.assertEqual(payload["observed_cumulative"]["total_tokens"], 195)
            self.assertIsNone(payload["attributable_total_tokens"])
            self.assertIsNone(payload["context"]["used_tokens"])
            self.assertEqual(payload["compactions_observed"], 1)
            self.assertEqual(payload["trend"][0]["date"], "2026-12-12")
            self.assertEqual(payload["models"][0]["model"], "gpt-fixture")
            self.assertNotIn(b"private-marker", db.read_bytes())
