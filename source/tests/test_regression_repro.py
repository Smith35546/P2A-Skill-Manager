"""Small original symptom checks, also run against v0.1 before applying fixes."""
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
import unittest
from unittest.mock import patch

from p2a.audit import Audit, verify
from p2a.audit_channel import AuditChannel
from p2a.contracts import DEFAULT
from p2a.supervisor import run
from p2a.winjob import Parent


class OriginalSymptoms(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.assertEqual(self.root.resolve().parent, Path(tempfile.gettempdir()).resolve())
        self.tmp.cleanup()

    def test_a02_summary_only_mutation_must_not_verify(self):
        summary = run(DEFAULT, self.root, os.getpid())
        path = self.root/'evidence'/(summary['experiment_id']+'.json')
        summary['allowed'] = 999
        path.write_text(json.dumps(summary), encoding='ascii')
        with self.assertRaises(ValueError):
            verify(self.root, summary['experiment_id'])

    def test_a01_revocation_audit_must_follow_worker_termination(self):
        original = AuditChannel.append
        handles = []
        alive_at_revocation = []

        def delay(audit, kind, details):
            if kind == 'worker_started':
                handles.append(Parent(details['pid']))
            if kind == 'lease_revoked':
                alive_at_revocation.append(handles[0].alive())
                time.sleep(0.1)
            return original(audit, kind, details)

        try:
            with patch.object(AuditChannel, 'append', delay):
                result = run(replace(DEFAULT, scenario='hang', max_seconds=1), self.root, os.getpid())
            self.assertTrue(result['worker_tree_empty'])
            self.assertEqual(alive_at_revocation, [False])
        finally:
            for handle in handles:
                handle.close()
