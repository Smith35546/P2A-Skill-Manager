import json
from datetime import timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from p2a.audit import Audit, Store, now, prune, read_chain, stamp, verify
from p2a.contracts import Rejected
from fixtures import evidence


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.id = "a" * 32

    def tearDown(self):
        # Test-owned temporary root is checked before recursive library cleanup.
        self.assertEqual(self.root.resolve().parent, Path(tempfile.gettempdir()).resolve())
        self.temp.cleanup()

    def create(self, age=0):
        time = now() - timedelta(days=age)
        with Store(self.root) as store:
            evidence(store, self.id, time)
        return Store(self.root)

    def test_valid_chain_and_tamper(self):
        store = self.create()
        self.assertEqual(verify(self.root, self.id)["status"], "verified_local_chain")
        path = store.path("logs", self.id)
        path.write_text(path.read_text().replace('"completed"', '"changed"'), encoding="ascii")
        with self.assertRaises(Rejected):
            verify(self.root, self.id)

    def test_truncated_tail_not_success(self):
        store = self.create()
        path = store.path("logs", self.id)
        path.write_text(path.read_text()[:-2], encoding="ascii")
        with self.assertRaises(Rejected):
            verify(self.root, self.id)

    def test_experiment_collision_does_not_overwrite(self):
        self.create()
        with Store(self.root) as store, self.assertRaises(FileExistsError):
            Audit(store, self.id)

    def test_active_store_refuses_concurrent_run_or_prune(self):
        with Store(self.root):
            with self.assertRaises(FileExistsError):
                with Store(self.root):
                    pass
        self.assertFalse((self.root / "store.lock").exists())

    def test_retention_7_and_30_days(self):
        store = self.create(age=8)
        unknown = self.root / "logs" / "user-file.jsonl"
        unknown.write_text("keep", encoding="ascii")
        with Store(self.root) as locked:
            self.assertEqual(prune(locked), {"logs": 1, "evidence": 0})
        self.assertEqual(verify(self.root, self.id)["status"], "aggregate_only_logs_expired")
        with Store(self.root) as locked:
            self.assertEqual(prune(locked, now() + timedelta(days=23)), {"logs": 0, "evidence": 1})
        self.assertEqual(unknown.read_text(), "keep")

    def test_missing_unexpired_log_is_failure(self):
        store = self.create()
        store.path("logs", self.id).unlink()
        with self.assertRaisesRegex(Rejected, "before_expiry"):
            verify(self.root, self.id)

    def test_audit_write_failure_propagates(self):
        with Store(self.root) as store:
            audit = Audit(store, self.id)
            try:
                with patch("p2a.audit.os.fsync", side_effect=OSError("disk full")):
                    with self.assertRaises(OSError):
                        audit.append("experiment_started", {})
            finally:
                audit.close()

    def test_invalid_id_cannot_escape_store(self):
        with self.assertRaises(Rejected):
            Store(self.root).path("logs", "../outside")


if __name__ == "__main__":
    unittest.main()
