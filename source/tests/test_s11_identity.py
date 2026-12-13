"""Trusted role-boundary tests; the only process selected is this fixed fixture."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from p2a import supervisor
from p2a.contracts import DEFAULT, canonical, digest, Rejected
from p2a.role_broker import RoleBroker, UnknownSender


def fixed_peer(case):
    config = json.loads(sys.stdin.buffer.readline())
    request = {'experiment_id':config['experiment_id'],'seq':1,'actor':'agent',
               'op':'artifact.put','payload':{'value':8},'credential':config['credential']}
    if case == 'missing':
        del request['credential']
    elif case != 'mismatch':
        raise ValueError('unknown test case')
    print(canonical(request),flush=True)
    line = sys.stdin.buffer.readline()
    if case == 'missing':
        return 0 if not line else 9
    return 0 if json.loads(line) == {'ok':False,'reason':'role_mismatch'} else 9


class BoundIdentity(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def cli(self, rid):
        p = subprocess.run([sys.executable,'-I','-S',str(Path(__file__).resolve().parents[1]/'main.py'),
                            'verify','--store',str(self.root),rid],capture_output=True,timeout=6)
        return p.returncode, json.loads(p.stdout or p.stderr)

    def run_peer(self, case):
        popen = subprocess.Popen
        worker = Path(supervisor.__file__).with_name('worker.py')

        def launch(args, **kwargs):
            if args == [sys.executable,'-I','-S',str(worker)]:
                args = [sys.executable,'-I','-S',str(Path(__file__).resolve()),case]
            return popen(args, **kwargs)

        with patch.object(subprocess,'Popen',launch):
            return supervisor.run(DEFAULT,self.root,os.getpid(),skill_only=True)

    def records(self,rid):
        return [json.loads(s) for s in (self.root/'logs'/(rid+'.jsonl')).read_bytes().splitlines()]

    def test_skill_claim_cannot_authorize_agent_only_artifact(self):
        result = self.run_peer('mismatch')
        self.assertEqual((result['allowed'],result['denied'],result['artifact'],result['reason']),
                         (0,1,None,'completed'))
        rid = result['experiment_id']
        records = self.records(rid)
        claimed, = [e['details'] for e in records if e['kind']=='role_bound']
        denial, = [e['details'] for e in records if e['kind']=='request_denied']
        self.assertEqual((claimed['claimed'],denial['actor'],denial['reason']),('agent','skill','role_mismatch'))
        rc, verified = self.cli(rid)
        self.assertEqual((rc,verified['identity_status']),(0,'bound_local_sessions'))

    def test_missing_credential_fails_closed_without_request_identity(self):
        result = self.run_peer('missing')
        self.assertEqual((result['reason'],result['audit_complete'],result['allowed']),
                         ('unverified_sender',False,0))
        rid = result['experiment_id']
        self.assertFalse(any(e['kind']=='request_received' for e in self.records(rid)))
        self.assertEqual(self.cli(rid)[0],2)

    def test_role_credentials_are_not_interchangeable(self):
        for role, other in [('agent','skill'),('skill','agent')]:
            with self.subTest(role=role):
                broker = RoleBroker(role)
                packet = dict(experiment_id='example',seq=1,actor=role,op='audit.probe',payload={},
                              credential=broker.sessions[other].credential)
                with self.assertRaisesRegex(UnknownSender,'unverified_sender'):
                    broker.receive(packet)
                packet['credential'] = RoleBroker(role).pipe.credential
                with self.assertRaises(UnknownSender):
                    broker.receive(packet)

    def test_skill_endpoint_cannot_delegate_as_agent(self):
        broker = RoleBroker('skill')
        with self.assertRaisesRegex(Rejected,'invalid_skill_invocation'):
            broker.receive(dict(experiment_id='example',seq=1,actor='skill',op='skill.add',
                                payload={'a':2,'b':3},invoke='skill.add',credential=broker.pipe.credential))

    def test_agent_credential_cannot_authenticate_the_internal_skill_call(self):
        broker = RoleBroker('agent')
        packet = dict(experiment_id='example',seq=1,actor='skill',op='skill.add',
                      payload={'a':2,'b':3},credential=broker.pipe.credential)
        with patch.object(broker.local_add,'invocation',return_value=packet.copy()):
            with self.assertRaisesRegex(UnknownSender,'unverified_sender'):
                broker.receive({**packet,'invoke':'skill.add'})

    def test_agent_and_registered_skill_have_separate_origins(self):
        result = supervisor.run(DEFAULT,self.root,os.getpid())
        rid = result['experiment_id']
        records = self.records(rid)
        bindings = [e['details'] for e in records if e['kind']=='role_bound']
        registration, = [e['details'] for e in records if e['kind']=='worker_started']
        agent, skill = (registration['sessions'][k] for k in ('agent','skill'))
        self.assertNotEqual(agent,skill)
        self.assertEqual([(b['origin'],b['caller_session'],b['session']) for b in bindings],
                         [('pipe',agent,agent),('local_add',agent,skill),('pipe',agent,agent)])
        self.assertEqual(result['artifact'],5)
        self.assertEqual(result['allowed'],3)
        self.assertEqual(self.cli(rid)[0],0)

    def rehash(self,rid,records):
        tail = '0'*64
        for seq, record in enumerate(records,1):
            record.pop('hash',None)
            record.update(sequence=seq,previous_hash=tail)
            tail = digest(record)
            record['hash'] = tail
        (self.root/'logs'/(rid+'.jsonl')).write_text(''.join(canonical(r)+'\n' for r in records),'ascii')
        path = self.root/'evidence'/(rid+'.json')
        summary = json.loads(path.read_bytes())
        summary.update(audit_events=len(records),audit_tail=tail)
        path.write_text(canonical(summary),'ascii')

    def test_rehashed_request_and_decision_actor_disagree_with_bound_session(self):
        rid = self.run_peer('mismatch')['experiment_id']
        records = self.records(rid)
        for event in records:
            if event['kind'] in ('request_received','request_denied'):
                event['details']['actor'] = 'agent'
        self.rehash(rid,records)
        rc, decision = self.cli(rid)
        self.assertEqual((rc,decision['error']),(2,'request_identity_mismatch'))

    def test_rehashed_swapped_session_binding_rejected(self):
        rid = supervisor.run(DEFAULT,self.root,os.getpid())['experiment_id']
        records = self.records(rid)
        bindings = [r['details'] for r in records if r['kind']=='role_bound']
        bindings[1]['session'] = bindings[0]['session']
        self.rehash(rid,records)
        rc, decision = self.cli(rid)
        self.assertEqual((rc,decision['error']),(2,'role_session_mismatch'))

    def test_consistent_registry_rewrite_still_disagrees_with_local_witness(self):
        rid = supervisor.run(DEFAULT,self.root,os.getpid())['experiment_id']
        records = self.records(rid)
        registration, = [r['details'] for r in records if r['kind']=='worker_started']
        old = registration['sessions']['agent']
        new = '0'*32 if old != '0'*32 else '1'*32
        registration['sessions']['agent'] = new
        for event in records:
            if event['kind'] == 'role_bound':
                for key in ('session','caller_session'):
                    if event['details'][key] == old:
                        event['details'][key] = new
        self.rehash(rid,records)
        rc, decision = self.cli(rid)
        self.assertEqual((rc,decision['error']),(2,'identity_witness_mismatch'))

    def test_missing_identity_witness_rejected(self):
        rid = supervisor.run(DEFAULT,self.root,os.getpid())['experiment_id']
        (self.root/'logs'/(rid+'.identity')).unlink()
        self.assertEqual(self.cli(rid)[0],2)

    def test_live_agent_postcondition_error_is_reported_without_artifact(self):
        original = supervisor.Experiment.handle
        def wrong_answer(experiment, message, **kwargs):
            result = original(experiment,message,**kwargs)
            return {'value':4} if message['op']=='skill.add' else result

        with patch.object(supervisor.Experiment,'handle',wrong_answer):
            result = supervisor.run(DEFAULT,self.root,os.getpid())
        self.assertEqual((result['reason'],result['artifact'],result['allowed']),
                         ('skill_postcondition_failed',None,2))
        rid = result['experiment_id']
        ops = [r['details']['op'] for r in self.records(rid) if r['kind']=='request_received']
        self.assertEqual(ops,['model.infer','skill.add'])
        rc, evidence = self.cli(rid)
        self.assertEqual((rc,evidence['worker_outcome'],evidence['summary']['reason']),
                         (0,'failed_exit','skill_postcondition_failed'))


if __name__ == '__main__':
    raise SystemExit(fixed_peer(sys.argv[1]))
