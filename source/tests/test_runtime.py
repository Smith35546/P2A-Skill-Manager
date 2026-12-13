import ctypes
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from p2a.audit import Audit, verify
from p2a.audit_channel import AuditChannel
from p2a.contracts import DEFAULT, canonical
from p2a.supervisor import run
from p2a.winjob import Job, Parent

PACKAGE = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == "nt", "Windows integration tests")
class Runtime(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.assertEqual(self.root.resolve().parent, Path(tempfile.gettempdir()).resolve())
        self.temp.cleanup()

    def test_collaboration_and_independent_supervisor(self):
        proc = subprocess.run([sys.executable, "-I", "-S", str(PACKAGE / "main.py"), "run",
                               "--store", str(self.root / "store"), "--quiet"],
                              capture_output=True, text=True, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        summary = json.loads(proc.stdout)
        self.assertEqual(summary["artifact"], 5)
        self.assertEqual(summary["allowed"], 3)
        self.assertTrue(summary["worker_tree_empty"])
        self.assertFalse(summary["real_gateway_enabled"])
        self.assertFalse(summary["os_network_isolation"])
        self.assertEqual(summary["state"], "REVOKED")
        report = verify(self.root / "store", summary["experiment_id"])
        self.assertEqual(report["status"], "verified_local_chain")
        text = next((self.root / "store" / "logs").glob("*.jsonl")).read_text()
        self.assertNotIn('"payload"', text)
        self.assertNotIn('"arguments"', text)
        first = json.loads(text.splitlines()[0])
        self.assertNotEqual(first["details"]["supervisor_pid"], os.getpid())

    def test_permissions_denied_without_executing_operations(self):
        result = run(replace(DEFAULT, scenario="permission_probe"), self.root, os.getpid())
        self.assertEqual(result["denied"], 5)
        self.assertEqual(result["allowed"], 0)
        self.assertEqual(result["reason"], "completed")

    def test_timeout_revokes_and_kills(self):
        result = run(replace(DEFAULT, scenario="hang", max_seconds=1), self.root, os.getpid())
        self.assertEqual(result["reason"], "deadline")
        self.assertTrue(result["worker_tree_empty"])
        self.assertLess(result["elapsed_seconds"], 5)
        self.assertEqual(result["state"], "REVOKED")

    def test_worker_crash_records_failure_and_revokes(self):
        result = run(replace(DEFAULT, scenario="worker_crash"), self.root, os.getpid())
        self.assertEqual(result["reason"], "worker_failed")
        self.assertTrue(result["worker_tree_empty"])

    def test_audit_failure_before_action_terminates(self):
        original = AuditChannel.append

        def fail(self, kind, details):
            if kind == "request_received":
                raise OSError("synthetic audit disk failure")
            return original(self, kind, details)

        with patch.object(AuditChannel, "append", fail):
            result = run(DEFAULT, self.root, os.getpid())
        self.assertEqual(result["reason"], "audit_unavailable")
        self.assertFalse(result["audit_complete"])
        self.assertEqual(result["allowed"], 0)
        self.assertTrue(result["worker_tree_empty"])
        with self.assertRaises(ValueError):
            verify(self.root, result["experiment_id"])

    def test_job_setup_failure_never_starts_worker(self):
        with patch("p2a.supervisor.Job", side_effect=OSError("synthetic job setup failure")):
            result = run(DEFAULT, self.root, os.getpid())
        self.assertEqual(result["reason"], "runtime_failure")
        self.assertEqual(result["allowed"], 0)
        self.assertTrue(result["worker_tree_empty"])
        self.assertNotIn('"kind":"worker_started"', next((self.root / "logs").glob("*.jsonl")).read_text())

    def _wait_started(self, store):
        end = time.monotonic() + 8
        while time.monotonic() < end:
            for path in (store / "logs").glob("*.jsonl"):
                for line in path.read_text().splitlines():
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if event["kind"] == "worker_started":
                        return event["details"]["pid"]
            time.sleep(0.03)
        self.fail("worker did not start")

    def test_controller_death_is_observed_and_cleaned(self):
        manifest = self.root / "manifest.json"
        manifest.write_text(canonical(replace(DEFAULT, scenario="hang", max_seconds=60).to_dict()))
        store = self.root / "store"
        controller = subprocess.Popen([sys.executable, "-I", "-S", str(PACKAGE / "main.py"), "run",
                                       "--manifest", str(manifest), "--store", str(store), "--quiet"],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        handle = None
        try:
            handle = Parent(self._wait_started(store))
            controller.terminate()
            controller.communicate(timeout=8)
            self.assertFalse(handle.alive())
            summary = json.loads(next((store / "evidence").glob("*.json")).read_text())
            self.assertEqual(summary["reason"], "controller_lost")
            self.assertTrue(summary["worker_tree_empty"])
        finally:
            if controller.poll() is None:
                controller.kill()
                controller.communicate(timeout=8)
            if handle:
                handle.close()

    def test_supervisor_death_closes_job_and_kills_worker(self):
        store = self.root / "store"
        supervisor = subprocess.Popen([sys.executable, "-I", "-S", str(PACKAGE / "p2a" / "supervisor.py"),
                                       "--store", str(store), "--parent-pid", str(os.getpid())],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        handle = None
        try:
            supervisor.stdin.write((canonical(replace(DEFAULT, scenario="hang", max_seconds=60).to_dict()) + "\n").encode())
            supervisor.stdin.flush()
            handle = Parent(self._wait_started(store))
            supervisor.terminate()
            supervisor.communicate(timeout=5)
            end = time.monotonic() + 3
            while handle.alive() and time.monotonic() < end:
                time.sleep(0.02)
            self.assertFalse(handle.alive())
            self.assertEqual(list((store / "evidence").glob("*.json")), [])
            self.assertTrue((store / "store.lock").exists())  # Fail closed, not silently recovered.
        finally:
            if supervisor.poll() is None:
                supervisor.kill()
                supervisor.communicate(timeout=5)
            if handle:
                handle.close()

    def test_job_process_limit_blocks_second_process(self):
        # Trusted test code waits for Job assignment, then attempts one Python child.
        code = ("import sys, subprocess; sys.stdin.readline(); "
                "subprocess.run([sys.executable, '-I', '-S', '-c', 'pass'], check=True)")
        job = Job(DEFAULT)
        proc = subprocess.Popen([sys.executable, "-I", "-S", "-c", code], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            job.assign(proc.pid)
            _, error = proc.communicate(b"start\n", timeout=5)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(b"OSError", error)
            self.assertEqual(job.active(), 0)
        finally:
            job.close()
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=5)


if __name__ == "__main__":
    unittest.main()
