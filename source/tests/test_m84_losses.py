"""A failed health write must recover while the producer stays idle."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
from threading import Event, Thread
import time
import unittest

from p2a.catalog import Catalog
from p2a.manager import Manager
from p2a.monitor_history import ingest
from p2a.plugin_usage import Recorder, mark_gap, report, scope_key


class ObservedRecorder(Recorder):
    """Signal only after SQLite actually refused the counter update."""
    def __init__(self, path, scope):
        super().__init__(path, scope)
        self.busy = Event()

    def save_losses(self, db):
        try:
            super().save_losses(db)
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode == sqlite3.SQLITE_BUSY:
                self.busy.set()
            raise


class LiveLossTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = folder / "usage.sqlite3"
        ingest(self.db, "demo", "root", [])
        self.enterContext(Manager(folder / "store"))
        self.catalog = self.enterContext(Catalog(folder / "store", writable=True))
        self.sink = ObservedRecorder(self.db, scope_key(self.catalog))
        self.worker = Thread(target=self.sink.drain, daemon=True)
        self.worker.start()
        self.addCleanup(self.stop)
        self.lock = self.enterContext(closing(sqlite3.connect(self.db)))

    def stop(self):
        self.sink.queue.shutdown()
        self.worker.join(3)
        self.assertFalse(self.worker.is_alive())

    def wait_for(self, condition, timeout=3):
        deadline = time.monotonic() + timeout
        while not condition():
            if time.monotonic() >= deadline:
                self.fail(f"Recorder did not refresh while idle: {self.stats()}")
            time.sleep(.02)

    def stats(self):
        return report(self.db, self.catalog)

    def block_loss_write(self):
        self.sink.submit({"tool":"list_skill_catalog"}, b'{}\n')
        self.wait_for(lambda: self.stats()["calls"] == 1, 5)
        self.lock.execute("BEGIN IMMEDIATE")
        self.sink.submit({"tool":"list_skill_catalog"}, b'{}\n')
        self.assertTrue(self.sink.busy.wait(3))
        self.assertEqual(sum(self.sink.failed.values()), 1)

    def test_idle_unlock_persists_one_loss_before_shutdown(self):
        self.block_loss_write()
        self.lock.rollback()
        self.wait_for(lambda: self.stats()["quality"]["write_failures"] == 1)
        self.assertTrue(self.worker.is_alive())
        self.assertEqual(self.stats()["calls"], 1)
        self.assertFalse(self.stats()["quality"]["write_gap_observed"])
        self.stop()
        self.assertEqual(self.lock.execute(
            "SELECT count(*),sum(failed) FROM plugin_events WHERE sequence=0").fetchone(), (1, 1))

    def test_busy_marker_does_not_hide_or_clear_another_gap(self):
        self.block_loss_write()
        self.wait_for(lambda: self.stats()["quality"]["write_gap_observed"])
        self.assertIsNone(self.stats()["quality"]["write_failures"])
        day = next(iter(self.sink.failed))
        mark_gap(self.db, self.sink.scope, day)
        self.lock.rollback()
        self.wait_for(lambda: self.lock.execute(
            "SELECT sum(failed) FROM plugin_events WHERE sequence=0").fetchone()[0] == 1)
        self.assertTrue(self.stats()["quality"]["write_gap_observed"])
        self.assertIsNone(self.stats()["quality"]["write_failures"])

    def test_rejected_only_frame_does_not_need_a_followup_call(self):
        self.sink.submit({"tool":"list_skill_catalog"}, b"x" * (4*1024*1024+1))
        self.wait_for(lambda: self.stats()["quality"]["queue_rejections"] == 1)
        self.assertEqual(self.stats()["calls"], 0)
        self.assertEqual(self.stats()["quality"]["write_failures"], 0)
