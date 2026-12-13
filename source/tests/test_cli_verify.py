import json
import os
from datetime import timedelta
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from fixtures import evidence
from p2a.audit import Store, now, verify
from p2a.contracts import DEFAULT
from p2a.supervisor import run


class VerifyExitCode(unittest.TestCase):
    def test_verification_status_reaches_the_shell_without_changing_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            current = run(DEFAULT, root / 'current', os.getpid())['experiment_id']
            shutil.copytree(Path(__file__).with_name('legacy_publication'), root, dirs_exist_ok=True)
            frozen, = (root / 'evidence').glob('*.json')
            v1, historical, expired = ('1' * 32, '2' * 32, '3' * 32)
            with Store(root) as store:
                store.summary({'schema_version': 1, 'experiment_id': v1})
                evidence(store, historical, now())
                evidence(store, expired, now() - timedelta(days=8))
                store.path('logs', expired).unlink()

            cases = [
                (v1, 'unverified_legacy_v1', 2),
                (frozen.stem, 'unverified_legacy_publication', 2),
                (historical, 'verified_local_chain', 2),  # Publication was never confirmed.
                (expired, 'aggregate_only_logs_expired', 2),
                (current, 'verified_local_chain', 0),
            ]
            for run_id, status, code in cases:
                with self.subTest(run_id=run_id, status=status):
                    storage = root / 'current' if run_id == current else root
                    expected = verify(storage, run_id)
                    proc = subprocess.run(
                        [sys.executable, '-B', '-I', '-S', str(Path(__file__).resolve().parents[1] / 'main.py'),
                         'verify', '--store', str(storage), run_id], capture_output=True, timeout=5)
                    self.assertEqual(proc.stderr, b'')
                    self.assertEqual(json.loads(proc.stdout), expected)
                    self.assertEqual(expected['status'], status)
                    self.assertEqual(proc.returncode, code)
