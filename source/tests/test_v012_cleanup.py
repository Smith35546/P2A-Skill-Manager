"""Windows-native helper ownership, fault propagation, and Worker outcomes."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from p2a import supervisor
from p2a.audit import verify
from p2a.audit_channel import AuditChannel, AuditUnavailable, HELPER_STOP_TIMEOUT
from p2a.contracts import DEFAULT, Rejected
from p2a.winjob import Job, Parent


class Cleanup012(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def channel(self):
        channel = AuditChannel(self.root, 'e'*32, fault={'at': 'unused', 'mode': 'stderr_block'})
        handle = Parent(channel.process.pid)
        self.addCleanup(handle.close)
        return channel, handle

    def assert_reaped(self, channel, handle):
        self.assertFalse(handle.alive())
        self.assertIsNone(channel.job.handle)
        self.assertFalse(channel.reader.is_alive())
        self.assertTrue(channel.process._handle.closed)
        for stream in (channel.process.stdin, channel.process.stdout, channel.process.stderr):
            self.assertTrue(stream.closed)

    def test_clean_handles_and_idempotence(self):
        channel, handle = self.channel()
        channel.close()
        channel.close()
        self.assert_reaped(channel, handle)

    def test_job_close_failure_other_cleanup_continues(self):
        channel, handle = self.channel()
        close = channel.job.close
        calls = []

        def fail_once():
            calls.append(1)
            if len(calls) == 1:
                raise OSError('injected')
            close()

        with patch.object(channel.job, 'close', fail_once):
            with self.assertRaises(AuditUnavailable):
                channel.close()
            with self.assertRaises(AuditUnavailable):
                channel.close()
        self.assertEqual(len(calls), 2)
        self.assertIn('job_close', channel.cleanup_errors)
        self.assert_reaped(channel, handle)

    def test_pipe_close_failure(self):
        channel, handle = self.channel()
        stream = channel.process.stdin
        close = stream.close

        def fail_after_close():
            close()
            raise OSError('injected')

        with patch.object(stream, 'close', fail_after_close), self.assertRaises(AuditUnavailable):
            channel.close()
        self.assertIn('stdin_close', channel.cleanup_errors)
        self.assert_reaped(channel, handle)

    def test_helper_alive_at_wait_deadline(self):
        channel, handle = self.channel()
        started = time.monotonic()
        # Helper is genuinely alive and waiting on stdin. Kill-on-Job-close
        # is the fallback after the shared wait budget is spent.
        with patch.object(channel.job, 'terminate'), patch.object(channel.process, 'kill'), \
             self.assertRaises(AuditUnavailable):
            channel.close()
        self.assertLess(time.monotonic()-started, HELPER_STOP_TIMEOUT+1)
        self.assertIn('process_wait', channel.cleanup_errors)
        self.assertIn('job_empty_unconfirmed', channel.cleanup_errors)
        self.assert_reaped(channel, handle)

    def test_multiple_failures_preserve_each_step(self):
        channel, handle = self.channel()
        with patch.object(channel.job, 'terminate', side_effect=RuntimeError()), \
             patch.object(channel.job, 'active', side_effect=OSError()), \
             self.assertRaises(AuditUnavailable):
            channel.close()
        self.assertTrue({'job_terminate', 'job_query', 'job_empty_unconfirmed'} <= set(channel.cleanup_errors))
        self.assert_reaped(channel, handle)

    def run_mock(self, scenario='collaboration', seconds=10):
        return supervisor.run(replace(DEFAULT, scenario=scenario, max_seconds=seconds),
                              self.root, os.getpid())

    def pending(self, result):
        self.assertFalse(result['audit_complete'])
        with self.assertRaises(Rejected):
            verify(self.root, result['experiment_id'])
        return json.loads((self.root/'pending'/(result['experiment_id']+'.json')).read_text())

    def assert_no_started_worker(self, result, status):
        self.assertEqual(self.pending(result)['worker_outcome'], status)
        kinds = [json.loads(s)['kind'] for s in next((self.root/'logs').glob('*.jsonl')).read_text().splitlines()]
        self.assertEqual(kinds, ['experiment_started'])

    def test_worker_not_started(self):
        with patch.object(supervisor, 'Job', side_effect=OSError()):
            result = self.run_mock()
        self.assert_no_started_worker(result, 'not_started')

    def test_worker_launch_failure(self):
        popen = subprocess.Popen

        def fail_worker(args, **kwargs):
            if Path(args[-1]).name == 'worker.py':
                raise OSError('CreateProcess failed')
            return popen(args, **kwargs)

        with patch.object(subprocess, 'Popen', fail_worker):
            result = self.run_mock()
        self.assert_no_started_worker(result, 'start_failed')

    def test_native_normal_exit(self):
        result = self.run_mock()
        self.assertEqual(verify(self.root, result['experiment_id'])['worker_outcome'], 'normal_exit')

    def test_native_failed_exit(self):
        result = self.run_mock('worker_crash')
        self.assertEqual(verify(self.root, result['experiment_id'])['worker_outcome'], 'failed_exit')

    def test_native_forced_termination(self):
        result = self.run_mock('hang', 1)
        self.assertEqual(result['reason'], 'deadline')
        self.assertEqual(verify(self.root, result['experiment_id'])['worker_outcome'], 'forced_termination')

    def test_unconfirmed_worker_tree(self):
        class UnknownWorkerJob(Job):
            def active(self):
                raise OSError('job query failed')
        with patch.object(supervisor, 'Job', UnknownWorkerJob):
            result = self.run_mock()
        self.assertFalse(result['worker_tree_empty'])
        self.assertEqual(self.pending(result)['worker_outcome'], 'unknown')

    def test_worker_exited_helper_cleanup_fails(self):
        close = AuditChannel.close
        handles = []

        def fail_query(channel):
            if channel.recovery:
                return close(channel)
            handles.append(Parent(channel.process.pid))
            self.addCleanup(handles[-1].close)
            with patch.object(channel.job, 'active', side_effect=OSError()):
                return close(channel)

        with patch.object(AuditChannel, 'close', fail_query):
            result = self.run_mock()
        self.assertEqual(self.pending(result)['cleanup_errors'], ['job_query', 'job_empty_unconfirmed'])
        self.assertEqual(result['reason'], 'audit_helper_shutdown_failed')
        disk = json.loads(next((self.root/'evidence').glob('*.json')).read_text())
        self.assertEqual(result, disk)
        self.assertFalse(handles[0].alive())

    def test_blocked_publication_remains_unverified(self):
        started = time.monotonic()
        result = supervisor.run(DEFAULT, self.root, os.getpid(),
                                io_fault={'at': 'publish', 'mode': 'block'})
        self.assertLess(time.monotonic()-started, 4)
        self.assertEqual(result['reason'], 'publication_failed')
        self.assertEqual(self.pending(result)['worker_outcome'], 'normal_exit')

    def test_producer_clock_rollback_cannot_publish(self):
        began = supervisor.now()
        with patch.object(supervisor, 'now', side_effect=[began, began-timedelta(seconds=1)]):
            result = self.run_mock()
        self.assertEqual(result['reason'], 'audit_unavailable')
        self.assertEqual(self.pending(result)['worker_outcome'], 'normal_exit')

    def test_proposal_is_unverifiable_until_writer_reaped(self):
        close = AuditChannel.close
        observed = []

        def check_before_close(channel):
            if not channel.recovery:
                pending = self.root/'pending'/(channel.id+'.json')
                self.assertTrue(json.loads(pending.read_text())['audit_complete'])
                self.assertFalse((self.root/'evidence'/(channel.id+'.json')).exists())
                with self.assertRaises(Rejected):
                    verify(self.root, channel.id)
                observed.append(channel.id)
            return close(channel)

        with patch.object(AuditChannel, 'close', check_before_close):
            result = self.run_mock()
        self.assertEqual(observed, [result['experiment_id']])
        self.assertTrue(verify(self.root, observed[0])['result_verified'])

    def test_supervisor_death_after_worker_exit_before_helper_cleanup(self):
        # Pause after native Worker teardown, while the I/O helper is still live.
        host = subprocess.Popen([sys.executable, '-I', '-S', str(Path(__file__).resolve()),
                                 str(self.root)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        handle = None
        try:
            ready = self.root / 'ready'
            until = time.monotonic()+5
            while not ready.exists() and host.poll() is None and time.monotonic() < until:
                time.sleep(.01)
            self.assertTrue(ready.exists())
            handle = Parent(int(ready.read_text()))
            self.assertTrue(handle.alive())
            host.kill()
            host.communicate(timeout=3)
            until = time.monotonic()+2
            while handle.alive() and time.monotonic() < until:
                time.sleep(.01)
            self.assertFalse(handle.alive())
            run_id = next((self.root/'pending').glob('*.json')).stem
            with self.assertRaises(Rejected):
                verify(self.root, run_id)
        finally:
            if host.poll() is None:
                host.kill()
                host.communicate(timeout=3)
            if handle:
                handle.close()


if __name__ == '__main__':
    root = Path(sys.argv[1])
    append = AuditChannel.append

    def wait_after_stop(channel, kind, details):
        if kind == 'lease_revoked':
            stage = root / 'stage'
            stage.write_text(str(channel.process.pid))
            stage.rename(root / 'ready')
            time.sleep(15)
        append(channel, kind, details)

    with patch.object(AuditChannel, 'append', wait_after_stop):
        supervisor.run(DEFAULT, root, os.getppid())
