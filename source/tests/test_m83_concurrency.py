"""Concurrent real stdio servers against a single, synthetic P2A monitoring DB."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Barrier, Thread
import time
import unittest

from p2a.catalog import Catalog
from p2a.manager import Manager
from p2a.monitor_history import ingest
from p2a.plugin_usage import Recorder, connect, report, scope_key
from test_m4_mcp import initialize, request
from test_m8_history import counts, token

ROOT = Path(__file__).resolve().parents[1]


def concurrent_round(mode, source=ROOT):
    with tempfile.TemporaryDirectory() as directory:
        store = Path(directory, "catalog")
        db = Path(directory, "usage.sqlite3")
        with Manager(store), Catalog(store, writable=True):
            pass
        ingest(db, "demo", "root", [token(1, counts(10, 2, 3))])
        if mode == "existing":
            with closing(connect(db, writing=True)):
                pass
        start = Barrier(5 if mode == "monitor" else 4, timeout=15)
        payload = b"".join(request(i, "tools/call", name="list_skill_catalog",
                                   arguments={}) + b"\n" for i in range(1, 101))

        def client():
            cmd = [sys.executable, "-B", "-I", "-S", str(source/"main.py"), "mcp",
                   "--store", str(store), "--plugin-db", str(db)]
            with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE) as proc:
                try:
                    proc.stdin.write(initialize()+b"\n"+request(None, "notifications/initialized")+b"\n")
                    proc.stdin.flush()
                    assert json.loads(proc.stdout.readline())["id"] == "init"
                    start.wait()
                    out, err = proc.communicate(payload, timeout=12)
                    assert proc.returncode == 0 and not err
                    rows = [json.loads(row) for row in out.splitlines()]
                    assert [r["id"] for r in rows] == list(range(1, 101))
                    assert all("result" in r and not r["result"].get("isError") for r in rows)
                    return len(rows)
                finally:
                    if proc.poll() is None:
                        proc.kill()

        def monitor():
            start.wait()
            for i in range(2, 42):
                value = ingest(db, "demo", "root", [token(i, counts(9+i, 2, 3))])
                time.sleep(.01)
            return value["interval"]["total_tokens"]

        with ThreadPoolExecutor(max_workers=5) as pool:
            servers = [pool.submit(client) for _ in range(4)]
            writer = pool.submit(monitor) if mode == "monitor" else None
            responses = sum(f.result() for f in servers)
            session = writer.result() if writer else None
        with Catalog(store) as catalog:
            stats = report(db, catalog)
        with closing(sqlite3.connect(db)) as con:
            assert con.execute("PRAGMA quick_check").fetchone()[0] == "ok"
            groups = con.execute("""SELECT count(*),min(sequence),max(sequence) FROM plugin_events
                                    WHERE sequence>0 GROUP BY instance ORDER BY count(*)""").fetchall()
            samples = con.execute("SELECT count(*) FROM monitor_samples").fetchone()[0]
        return dict(mode=mode, responses=responses, persisted=stats["calls"], instances=groups,
                    quality=stats["quality"], session_delta=session, session_samples=samples)


class ConcurrentWrites(unittest.TestCase):
    def test_lock_outlasts_writer_has_unknown_loss_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp, "history.sqlite3")
            store = Path(tmp, "store")
            ingest(db, "demo", "root", [])
            with Manager(store), Catalog(store, writable=True) as catalog, closing(connect(db, writing=True)) as lock:
                lock.execute("BEGIN IMMEDIATE")
                sink = Recorder(db, scope_key(catalog))
                sink.submit({"tool":"list_skill_catalog"}, b'{}\n')
                sink.queue.shutdown()
                thread = Thread(target=sink.drain, daemon=True)
                thread.start()
                thread.join(2)
                self.assertFalse(thread.is_alive())
                lock.rollback()
                quality = report(db, catalog)["quality"]
                self.assertTrue(quality["write_gap_observed"])
                self.assertIsNone(quality["write_failures"])

    def test_confirmed_loss_saved_if_initialization_lock_released(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp, "history.sqlite3")
            store = Path(tmp, "store")
            ingest(db, "demo", "root", [])
            with Manager(store), Catalog(store, writable=True) as catalog, closing(sqlite3.connect(db)) as lock:
                lock.execute("BEGIN IMMEDIATE")
                sink = Recorder(db, scope_key(catalog))
                sink.submit({"tool":"list_skill_catalog"}, b'{}\n')
                thread = Thread(target=sink.drain, daemon=True)
                thread.start()
                until = time.monotonic()+2
                while not sink.processed and time.monotonic()<until:
                    time.sleep(.01)
                lock.rollback()
                sink.queue.shutdown()
                thread.join(2)
                self.assertFalse(thread.is_alive())
                r = report(db, catalog)
                self.assertEqual(r["calls"], 0)
                self.assertEqual(r["quality"]["write_failures"], 1)
                self.assertEqual(r["quality"]["coverage"], "partial")

    def test_concurrent_catalog_and_monitor(self):
        for mode in ("fresh", "existing", "monitor"):
            with self.subTest(mode=mode):
                r = concurrent_round(mode)
                self.assertEqual(r["responses"], 400)
                self.assertEqual(r["persisted"], 400, r)
                self.assertEqual(r["instances"], [(100, 1, 100)]*4)
                self.assertEqual(r["quality"]["queue_rejections"], 0)
                self.assertEqual(r["quality"]["write_failures"], 0)
                self.assertFalse(r["quality"]["write_gap_observed"])
                if mode == "monitor":
                    self.assertEqual((r["session_delta"], r["session_samples"]), (40, 40))
