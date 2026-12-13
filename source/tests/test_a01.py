from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
import subprocess
import sys
from unittest.mock import patch

from p2a.audit import verify
from p2a.audit_channel import AuditChannel
from p2a.contracts import DEFAULT, Rejected
from p2a import supervisor
from p2a.winjob import Job, Parent


class BlockingLifecycle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.assertEqual(self.root.resolve().parent, Path(tempfile.gettempdir()).resolve())
        self.tmp.cleanup()

    def observed(self, fault=None, *, scenario='collaboration', seconds=10, trace=False, job_type=Job):
        handles, marks = [], {}
        append, init, stop = AuditChannel.append, AuditChannel.__init__, supervisor.stop_worker

        def track_init(channel, *args, **kwargs):
            init(channel, *args, **kwargs)
            handles.append(Parent(channel.process.pid))

        def track_append(channel, kind, details):
            if kind == 'worker_started':
                handles.append(Parent(details['pid']))
                marks['worker_started'] = time.monotonic()
            if fault and (kind == fault['at'] or kind+'_stderr' == fault['at']):
                marks['io_began'] = time.monotonic()
            if kind == 'lease_revoked':
                self.assertIn('stopped', marks)  # Termination MUST precede terminal I/O.
            return append(channel, kind, details)

        def track_stop(job, worker):
            result = stop(job, worker)
            marks['stopped'] = time.monotonic()
            marks['native_empty'], marks['clean'] = result
            return result

        started = time.monotonic()
        try:
            with patch.object(AuditChannel, '__init__', track_init), patch.object(AuditChannel, 'append', track_append), \
                 patch.object(supervisor, 'stop_worker', track_stop), patch.object(supervisor, 'Job', job_type):
                result = supervisor.run(replace(DEFAULT, scenario=scenario, max_seconds=seconds),
                                        self.root, os.getpid(), trace, io_fault=fault)
            self.assertGreaterEqual(len(handles), 2)
            for handle in handles:
                self.assertFalse(handle.alive(), 'Worker or I/O helper leaked')
            self.assertFalse(any(t.name.startswith('p2a-') for t in threading.enumerate()), 'reader thread leaked')
            if 'io_began' in marks and marks['io_began'] < marks['stopped']:
                self.assertLess(marks['stopped']-marks['io_began'], supervisor.TERMINATION_BOUND)
            if scenario == 'hang':
                self.assertLess(marks['stopped']-started, seconds+supervisor.TERMINATION_BOUND)
            self.assertLess(time.monotonic()-started, seconds+4)
            # Emit observed timing to the complete test transcript.
            print(json.dumps({'a01': fault, 'scenario': scenario, 'reason': result['reason'],
                              'audit_complete': result['audit_complete'], 'tree_empty': result['worker_tree_empty'],
                              'stop_since_start': round(marks['stopped']-started, 3),
                              'stop_after_io_start': round(marks['stopped']-marks.get('io_began', started), 3),
                              'handles_reaped': len(handles)}), flush=True)
            return result, marks
        finally:
            for handle in handles:
                handle.close()

    def incomplete(self, result):
        self.assertNotEqual(result['reason'], 'completed')
        self.assertIs(result['audit_complete'], False)
        self.assertIs(result['worker_tree_empty'], True)
        self.assertEqual(result['state'], 'REVOKED')
        disk = json.loads((self.root/'evidence'/(result['experiment_id']+'.json')).read_text())
        self.assertIs(disk['audit_complete'], False)
        self.assertTrue((self.root/'pending'/(result['experiment_id']+'.json')).exists())
        with self.assertRaisesRegex(Rejected, 'incomplete_unverified'):
            verify(self.root, result['experiment_id'])

    def test_audit_immediate_exception(self):
        result, _ = self.observed({'at': 'request_received', 'mode': 'raise'})
        self.incomplete(result)
        self.assertEqual(result['allowed'], 0)

    def test_audit_short_block_recovers_within_io_budget(self):
        result, _ = self.observed({'at': 'request_received', 'mode': 'delay', 'seconds': .1})
        self.assertEqual(result['reason'], 'completed')
        self.assertTrue(result['audit_complete'])
        self.assertEqual(verify(self.root, result['experiment_id'])['status'], 'verified_local_chain')

    def test_audit_long_block_is_killed(self):
        result, _ = self.observed({'at': 'request_received', 'mode': 'delay', 'seconds': 30})
        self.incomplete(result)

    def test_audit_never_returns_is_killed(self):
        result, _ = self.observed({'at': 'request_received', 'mode': 'block'})
        self.incomplete(result)

    def test_actual_stderr_pipe_backpressure(self):
        result, _ = self.observed({'at': 'request_received_stderr', 'mode': 'stderr_block'}, trace=True)
        self.incomplete(result)

    def test_timeout_then_revocation_audit_block(self):
        result, marks = self.observed({'at': 'lease_revoked', 'mode': 'block'}, scenario='hang', seconds=1)
        self.incomplete(result)
        self.assertLessEqual(marks['stopped'], marks['io_began'])

    def test_timeout_without_io_fault(self):
        result, _ = self.observed(scenario='hang', seconds=1)
        self.assertEqual(result['reason'], 'deadline')
        self.assertTrue(result['worker_tree_empty'])

    def test_native_termination_failure_is_not_completed(self):
        class FailTerminate(Job):
            def terminate(self):
                raise OSError('synthetic TerminateJobObject failure')
        result, marks = self.observed(scenario='hang', seconds=1, job_type=FailTerminate)
        self.assertEqual(result['reason'], 'shutdown_failed')
        self.assertFalse(marks['clean'])
        self.assertTrue(result['worker_tree_empty'])  # Independent direct-kill fallback succeeded.

    def test_cannot_confirm_job_empty_reports_unknown(self):
        class FailQuery(Job):
            def active(self):
                raise OSError('synthetic query failure')
        result, _ = self.observed(scenario='hang', seconds=1, job_type=FailQuery)
        self.assertEqual(result['reason'], 'shutdown_failed')
        self.assertFalse(result['worker_tree_empty'])
        with self.assertRaises(Rejected):
            verify(self.root, result['experiment_id'])

    def test_summary_write_failure_keeps_pending_status(self):
        result, _ = self.observed({'at': 'summary', 'mode': 'raise'})
        self.incomplete(result)

    def test_summary_write_block_keeps_pending_status(self):
        result, _ = self.observed({'at': 'summary', 'mode': 'block'})
        self.incomplete(result)

    def test_supervisor_death_reaps_io_helper_and_worker(self):
        host = subprocess.Popen([sys.executable, '-X', 'utf8', '-I', '-S',
                                 str(Path(__file__).with_name('lifecycle_host.py')), str(self.root)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        handles = []
        try:
            # Two bounded messages from a fixed trusted host; readiness is limited by the suite timeout.
            first = json.loads(host.stdout.readline())
            second = json.loads(host.stdout.readline())
            handles = [Parent(first['io_pid']), Parent(second['worker_pid'])]
            host.terminate()
            host.communicate(timeout=4)
            until = time.monotonic()+supervisor.TERMINATION_BOUND
            while any(h.alive() for h in handles) and time.monotonic() < until:
                time.sleep(.01)
            self.assertTrue(all(not h.alive() for h in handles))
            self.assertEqual(list((self.root/'evidence').glob('*.json')), [])
            self.assertEqual(len(list((self.root/'pending').glob('*.json'))), 1)
        finally:
            if host.poll() is None:
                host.kill()
                host.communicate(timeout=4)
            for handle in handles:
                handle.close()
