"""End-to-end publication gates, including all 11 previous audit scenarios."""
from contextlib import nullcontext
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from p2a import audit_channel as channel_module, supervisor
from datetime import timedelta
from p2a.audit import Store, now, prune, verify
from p2a.contracts import DEFAULT

HOST = Path(__file__).with_name('publication_host.py')
CLI = HOST.parents[1]/'main.py'


def independent_verify(root, run_id):
    result = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-I', '-S', str(CLI),
                             'verify', '--store', str(root), run_id], capture_output=True, timeout=5)
    return result.returncode, json.loads(result.stdout or result.stderr)


class PublicationCommit(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def scenario(self, mode='normal', cleanup=False, recovery='normal'):
        phase, run_id = 'writer', None
        obs = {}
        publish, recover = supervisor.publish_completed, supervisor.persist_incomplete
        cls = channel_module.AuditChannel
        popen, call, close = subprocess.Popen, cls._call, cls.close

        def track_publish(*args, **kwargs):
            nonlocal phase, run_id
            run_id, phase = args[1], 'publisher'
            try:
                return publish(*args, **kwargs)
            finally:
                phase = 'writer'

        def start(args, **kwargs):
            if phase == 'publisher' and Path(args[-1]).name == 'audit_worker.py':
                args = [*args[:-1], str(HOST), 'publisher', str(self.root), run_id, mode]
            return popen(args, **kwargs)

        def rpc(ch, message):
            if phase == 'publisher' and message['op'] == 'publish' and mode in ('lost_ack', 'wrong_ack'):
                get = ch.inbox.get

                def intercept(*args, **kwargs):
                    reply = get(*args, **kwargs)
                    self.assertIs(reply['ok'], True)
                    obs['ack_intercepted'] = True
                    if mode == 'lost_ack':
                        raise queue.Empty
                    return {**reply, 'prepared_id': 'not-this-experiment'}

                with patch.object(ch.inbox, 'get', intercept):
                    return call(ch, message)
            if phase == 'recovery' and recovery == 'after_marker' and message['op'] == 'finish':
                obs['marker_recreated'] = (self.root/'pending'/(run_id+'.json')).is_file()
                raise channel_module.AuditUnavailable('fixture recovery write failed')
            return call(ch, message)

        def observe_close(ch):
            if phase != 'publisher':
                return close(ch)
            if mode.startswith('exit_'):
                obs['exit_code'] = ch.process.wait(timeout=2)
            fault = patch.object(ch.job, 'active', side_effect=OSError('fixture query')) if cleanup else nullcontext()
            try:
                with fault:
                    return close(ch)
            finally:
                target = self.root/'evidence'/(run_id+'.json')
                obs['visible_during_close'] = target.exists()
                obs['cleanup_errors'] = list(ch.cleanup_errors)
                obs['precommit_cli_exit'], _ = independent_verify(self.root, run_id)

        def track_recovery(*args):
            nonlocal phase
            phase = 'recovery'
            fault = (patch.object(channel_module, 'Job', side_effect=OSError('fixture init'))
                     if recovery == 'before_marker' else nullcontext())
            try:
                with fault:
                    obs['recovery_saved'] = recover(*args)
                return obs['recovery_saved']
            finally:
                phase = 'writer'

        with patch.object(supervisor, 'publish_completed', track_publish), patch.object(subprocess, 'Popen', start), \
             patch.object(cls, '_call', rpc), patch.object(cls, 'close', observe_close), \
             patch.object(supervisor, 'persist_incomplete', track_recovery):
            result = supervisor.run(DEFAULT, self.root, os.getpid())
        before, existed = json.loads((self.root/'before-ack.txt').read_text())
        rc, verified = independent_verify(self.root, run_id)
        reason = result['reason']
        print(json.dumps(dict(case=self._testMethodName, before_ack=before, formal_before_ack=existed,
                              reason=reason, cli_exit=rc, status=verified.get('status', verified.get('error')),
                              **obs)), flush=True)
        self.assertFalse(existed, 'a formal evidence file was published before ACK')
        self.assertNotEqual(before, 'verified_local_chain')
        self.assertFalse(obs['visible_during_close'])
        self.assertEqual(obs['precommit_cli_exit'], 2)
        if mode.startswith('exit_'):
            self.assertEqual(obs['exit_code'], 37)
        if mode in ('lost_ack', 'wrong_ack'):
            self.assertTrue(obs['ack_intercepted'])
        if cleanup:
            self.assertIn('job_empty_unconfirmed', obs['cleanup_errors'])
        if recovery == 'after_marker':
            self.assertTrue(obs['marker_recreated'])
        if mode == 'normal' and not cleanup:
            self.assertEqual((reason, result['audit_complete'], rc), ('completed', True, 0))
            self.assertEqual(verified['status'], 'verified_local_chain')
            self.assertEqual(verified['publication_status'], 'confirmed')
            self.assertEqual(verified['summary'], result)
        else:
            self.assertNotEqual(reason, 'completed')
            self.assertIs(result['audit_complete'], False)
            self.assertEqual(rc, 2)
            self.assertEqual(verified['verification_status'], 'unverified')
            self.assertEqual(obs['recovery_saved'], recovery == 'normal')
            final = self.root/'evidence'/(run_id+'.json')
            if final.exists():
                self.assertIs(json.loads(final.read_bytes())['audit_complete'], False)

    def test_control(self):
        self.scenario()

    def test_lost_ack_recovered(self):
        self.scenario('lost_ack')

    def test_cleanup_recovered(self):
        self.scenario(cleanup=True)

    def test_exit_before_ack_recovered(self):
        self.scenario('exit_before_ack')

    def test_lost_ack_no_recovery_marker(self):
        self.scenario('lost_ack', recovery='before_marker')

    def test_cleanup_no_recovery_marker(self):
        self.scenario(cleanup=True, recovery='before_marker')

    def test_exit_before_ack_no_recovery_marker(self):
        self.scenario('exit_before_ack', recovery='before_marker')

    def test_exit_and_cleanup_no_recovery_marker(self):
        self.scenario('exit_before_ack', cleanup=True, recovery='before_marker')

    def test_lost_ack_recovery_detail_failed(self):
        self.scenario('lost_ack', recovery='after_marker')

    def test_cleanup_recovery_detail_failed(self):
        self.scenario(cleanup=True, recovery='after_marker')

    def test_exit_after_ack(self):
        self.scenario('exit_after_ack')

    def test_ack_for_another_experiment(self):
        self.scenario('wrong_ack')

    def test_helper_still_alive_after_ack(self):
        self.scenario('hang_after_ack')

    def crash_at(self, boundary, code):
        proc = subprocess.run([sys.executable, '-I', '-S', str(HOST), 'crash', str(self.root), boundary],
                              capture_output=True, timeout=8)
        self.assertEqual(proc.returncode, code, proc.stderr)
        run_id = next((self.root/'logs').glob('*.jsonl')).stem
        rc, data = independent_verify(self.root, run_id)
        prepared = self.root/'evidence'/(run_id+'.prepared')
        if boundary == 'before_commit':
            self.assertTrue(prepared.is_file())
            self.assertEqual(rc, 2)
            self.assertEqual(data['verification_status'], 'unverified')
        else:
            self.assertFalse(prepared.exists())
            self.assertEqual(rc, 0)
            self.assertEqual(data['publication_status'], 'confirmed')

    def test_supervisor_crash_before_commit(self):
        self.crash_at('before_commit', 44)

    def test_supervisor_crash_after_commit(self):
        self.crash_at('after_commit', 45)

    def test_existing_final_wins_atomic_race(self):
        rename = os.rename
        sentinel = b'preexisting evidence bytes'

        def race(src, dst):
            if Path(src).suffix == '.prepared':
                with Path(dst).open('xb') as f:
                    f.write(sentinel)
            return rename(src, dst)

        with patch.object(os, 'rename', race):
            result = supervisor.run(DEFAULT, self.root, os.getpid())
        target = self.root/'evidence'/(result['experiment_id']+'.json')
        self.assertEqual(result['reason'], 'publication_conflict')
        self.assertIs(result['audit_complete'], False)
        self.assertEqual(target.read_bytes(), sentinel)
        self.assertTrue(target.with_suffix('.prepared').is_file())

    def test_unknown_commit_outcome_never_returns_success_to_caller(self):
        rename = os.rename
        for committed in (False, True):
            with self.subTest(committed=committed):
                def uncertain(src, dst):
                    if Path(src).suffix == '.prepared':
                        if committed:
                            rename(src, dst)
                        raise OSError('fixture indeterminate rename result')
                    return rename(src, dst)

                with patch.object(os, 'rename', uncertain):
                    result = supervisor.run(DEFAULT, self.root, os.getpid())
                self.assertEqual(result['reason'], 'publication_commit_unknown')
                self.assertIs(result['audit_complete'], False)
                rc, record = independent_verify(self.root, result['experiment_id'])
                self.assertEqual(rc, 0 if committed else 2)
                if committed:
                    self.assertEqual(record['publication_status'], 'confirmed')
                else:
                    self.assertEqual(record['verification_status'], 'unverified')

    def test_orphan_is_never_promoted_and_expires(self):
        self.crash_at('before_commit', 44)
        prepared, = (self.root/'evidence').glob('*.prepared')
        with Store(self.root) as store:
            self.assertEqual(prune(store)['evidence'], 0)
            self.assertTrue(prepared.exists())
            self.assertEqual(prune(store, now()+timedelta(days=31))['evidence'], 1)
        self.assertFalse(prepared.exists())
        self.assertFalse(prepared.with_suffix('.json').exists())

    def test_actual_frozen_false_success_stays_unconfirmed(self):
        fixture = HOST.with_name('legacy_publication')
        shutil.copytree(fixture, self.root, dirs_exist_ok=True)
        evidence, = (self.root/'evidence').glob('*.json')
        log = self.root/'logs'/(evidence.stem+'.jsonl')
        original = evidence.read_bytes(), log.read_bytes()
        rc, result = independent_verify(self.root, evidence.stem)
        self.assertEqual(rc, 2)
        self.assertEqual(result['status'], 'unverified_legacy_publication')
        self.assertEqual(result['publication_status'], 'legacy_unconfirmed')
        self.assertIs(result['result_verified'], False)
        self.assertEqual((evidence.read_bytes(), log.read_bytes()), original)
