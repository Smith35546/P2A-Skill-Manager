"""Live Windows Mock protocol, audit correlation, and terminal behavior."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from p2a import supervisor
from p2a.contracts import DEFAULT
from p2a.winjob import Parent
from s1_runtime_host import run_peer

HOST = Path(__file__).with_name('s1_runtime_host.py')
CLI = HOST.parents[1]/'main.py'


class SkillRuntime(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def events(self, run_id):
        return [json.loads(line) for line in (self.root/'logs'/(run_id+'.jsonl')).read_bytes().splitlines()]

    def verify(self, run_id, expected_exit):
        run = subprocess.run([sys.executable,'-I','-S',str(CLI),'verify','--store',str(self.root),run_id],
                             capture_output=True, timeout=8)
        self.assertEqual(run.returncode, expected_exit, (run.stdout,run.stderr))
        return json.loads(run.stdout or run.stderr)

    def test_skill_wire_replies_match_durable_decisions(self):
        # The fixed peer checks EACH real reply, including its value/reason.
        result = run_peer(self.root,'permissions')
        self.assertEqual((result['reason'],result['allowed'],result['denied'],result['artifact']),
                         ('completed',2,5,None))
        records = [e for e in self.events(result['experiment_id']) if e['kind'].startswith('request_')]
        expected = [('skill.add',True),('model.infer',False),('artifact.put',False),('approval.grant',False),
                    ('unknown',False),('unknown',False),('skill.add',True)]
        self.assertEqual(len(records), 2*len(expected))
        for i,(op,allowed) in enumerate(expected):
            received,decision = records[2*i:2*i+2]
            meta = dict(seq=i+1,actor='skill',op=op)
            self.assertEqual((received['kind'],received['details']), ('request_received',meta))
            self.assertEqual((decision['kind'],decision['details']),
                             ('request_allowed',meta) if allowed else
                             ('request_denied',{**meta,'reason':'operation_denied'}))
        report = self.verify(result['experiment_id'],0)
        self.assertEqual((report['publication_status'],report['summary']),('confirmed',result))

    def test_normal_worker_agent_skill_agent_artifact_bound(self):
        result = supervisor.run(DEFAULT,self.root,os.getpid())
        allowed = [e['details'] for e in self.events(result['experiment_id']) if e['kind']=='request_allowed']
        self.assertEqual([(e['seq'],e['actor'],e['op']) for e in allowed],
                         [(1,'agent','model.infer'),(2,'skill','skill.add'),(3,'agent','artifact.put')])
        self.assertEqual((allowed[-1]['artifact'],result['artifact'],result['reason']), (5,5,'completed'))
        self.assertEqual(self.verify(result['experiment_id'],0)['summary'],result)

    def test_role_attribution_for_undefined_operation(self):
        result = run_peer(self.root,'attribution')
        self.assertEqual(result['allowed'],0)
        records = self.events(result['experiment_id'])
        decisions = [e['details'] for e in records if e['kind']=='request_denied']
        if decisions:
            self.assertEqual(self.verify(result['experiment_id'],0)['summary'],result)
        # The sender is independently known to be the Skill-only test peer.
        # A verified record must not attribute its decision to an authenticated Agent.
        self.assertFalse(any(e['actor']=='agent' for e in decisions),
                         f'Skill-only peer; audit recorded {decisions}')

    def test_invalid_frames_end_experiment_without_normal_completion(self):
        for case, expected in [('duplicate','invalid_json'),('oversized','invalid_worker_protocol'),
                               ('bad_utf8','runtime_failure')]:
            with self.subTest(case=case):
                result = run_peer(self.root,case)
                self.assertEqual(result['reason'],expected)
                self.assertEqual((result['allowed'],result['denied'],result['artifact']),(0,0,None))
                self.assertTrue(result['worker_tree_empty'])
                events = self.events(result['experiment_id'])
                self.assertFalse(any(e['kind'].startswith('request_') for e in events))
                self.assertEqual(self.verify(result['experiment_id'],0)['summary']['reason'],expected)

    def test_budget_denial_recorded_on_terminal_request(self):
        result = run_peer(self.root,'budget',budget=1)
        self.assertNotEqual(result['reason'],'completed')
        self.assertEqual((result['allowed'],result['denied'],result['state']), (1,1,'REVOKED'))
        denied, = [e['details'] for e in self.events(result['experiment_id']) if e['kind']=='request_denied']
        self.assertEqual(denied,dict(seq=2,actor='skill',op='skill.add',reason='request_budget'))
        self.assertEqual(self.verify(result['experiment_id'],0)['summary'],result)

    def test_duplicate_gap_and_wrong_run_decisions_match_wire(self):
        result = run_peer(self.root,'ordering')
        self.assertEqual((result['reason'],result['allowed'],result['denied']),('completed',2,3))
        denied = [e['details'] for e in self.events(result['experiment_id']) if e['kind']=='request_denied']
        self.assertEqual([(d['seq'],d['reason']) for d in denied],
                         [(1,'replayed_or_out_of_order'),(3,'replayed_or_out_of_order'),(2,'wrong_experiment')])
        self.assertEqual(self.verify(result['experiment_id'],0)['summary'],result)

    def test_skill_audit_failure_at_receipt_and_decision(self):
        for point in ('request_received','request_allowed'):
            with self.subTest(point=point):
                result = run_peer(self.root,'permissions',fault={'at':point,'mode':'raise'})
                self.assertEqual((result['reason'],result['audit_complete'],result['artifact']),
                                 ('audit_unavailable',False,None))
                self.assertTrue(result['worker_tree_empty'])
                kinds = [e['kind'] for e in self.events(result['experiment_id'])]
                self.assertNotIn('request_allowed',kinds)
                self.assertEqual('request_received' in kinds,point=='request_allowed')
                self.assertEqual(self.verify(result['experiment_id'],2)['verification_status'],'unverified')

    def test_changed_skill_audit_record_rejected_by_independent_cli(self):
        result = run_peer(self.root,'permissions')
        rid = result['experiment_id']
        self.assertEqual(self.verify(rid,0)['summary'],result)
        path = self.root/'logs'/(rid+'.jsonl')
        data = path.read_bytes()
        self.assertIn(b'operation_denied',data)
        path.write_bytes(data.replace(b'operation_denied',b'other_reason',1))
        self.assertEqual(self.verify(rid,2)['error'],'audit_chain_mismatch')

    def test_supervisor_death_after_durable_skill_request(self):
        host = subprocess.Popen([sys.executable,'-I','-S',str(HOST),str(self.root)],
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        handles = []
        try:
            ready = self.root/'ready'
            end = time.monotonic()+6
            while not ready.exists() and host.poll() is None and time.monotonic()<end:
                time.sleep(.01)
            self.assertTrue(ready.is_file())
            worker, writer, rid = json.loads(ready.read_bytes())
            handles.append(Parent(worker))
            handles.append(Parent(writer))
            self.assertTrue(all(h.alive() for h in handles))
            host.terminate()
            host.communicate(timeout=4)
            end = time.monotonic()+2
            while any(h.alive() for h in handles) and time.monotonic()<end:
                time.sleep(.01)
            self.assertTrue(all(not h.alive() for h in handles))
            last = self.events(rid)[-1]
            self.assertEqual((last['kind'],last['details']),
                             ('request_received',dict(seq=2,actor='skill',op='skill.add')))
            self.assertTrue((self.root/'pending'/(rid+'.json')).exists())
            self.assertFalse((self.root/'evidence'/(rid+'.json')).exists())
            self.assertEqual(self.verify(rid,2)['verification_status'],'unverified')
        finally:
            if host.poll() is None:
                host.kill()
                host.communicate(timeout=4)
            for h in handles:
                h.close()
