"""Skill request, authorization, input and lease checks through the production broker."""
from contextlib import ExitStack
from dataclasses import replace
import unittest
from unittest.mock import patch

from p2a.contracts import DEFAULT, MAX_MESSAGE, Rejected, canonical, decode, request
from p2a.policy import Experiment
from s1_peer import skill_request


class SkillPolicy(unittest.TestCase):
    def setUp(self):
        self.tick = 10.
        self.exp = Experiment('s1-local', DEFAULT, lambda: self.tick)
        self.exp.start()

    def send(self, seq=1, op='skill.add', payload=None):
        msg = skill_request(self.exp.id, seq, op, {'a': 2, 'b': 3} if payload is None else payload)
        return self.exp.handle(request(decode(canonical(msg))))

    def test_allowed_add_and_numeric_limits(self):
        for seq, (a,b,value) in enumerate([(-100,-100,-200),(100,100,200),(2,3,5)], 1):
            self.assertEqual(self.send(seq, payload={'a':a,'b':b}), {'value':value})
        self.assertIsNone(self.exp.artifact)

    def test_policy_denials_cannot_change_existing_agent_state(self):
        self.exp.handle({'experiment_id':self.exp.id,'actor':'agent','seq':1,
                         'op':'artifact.put','payload':{'value':17}})
        operations = [('model.infer', {'fixture':'addition'}), ('artifact.put', {'value':9}),
                      ('approval.grant', {}), ('policy.update', {'max_requests':32}), ('unknown', {})]
        for seq, (op, payload) in enumerate(operations, 2):
            with self.subTest(op=op), self.assertRaisesRegex(Rejected, 'operation_denied'):
                self.send(seq, op, payload)
        self.assertEqual((self.exp.artifact, self.exp.manifest, self.exp.state), (17, DEFAULT, 'RUNNING_MOCK'))

    def test_denied_capabilities_never_reach_effect_apis(self):
        # Trap OS sinks only around synchronous dispatch, outside all harness I/O.
        with ExitStack() as stack:
            sinks = [stack.enter_context(patch(name, side_effect=AssertionError(name)))
                     for name in ('builtins.open','io.open','os.open','os.system','os.startfile',
                                  'subprocess.Popen','socket.socket','socket.getaddrinfo')]
            for seq, op in enumerate(('file.read','network.fetch','shell.exec','model.real'), 1):
                with self.subTest(op=op), self.assertRaisesRegex(Rejected,'operation_denied'):
                    self.send(seq, op, {'sample':'S1-INERT'})
            for sink in sinks:
                sink.assert_not_called()

    def test_empty_missing_extra_and_non_object_payload(self):
        for seq, data in enumerate(({}, {'a':2}, {'a':2,'b':3,'extra':1}, []), 1):
            with self.subTest(data=data), self.assertRaises(Rejected):
                self.send(seq, payload=data)
        self.assertIsNone(self.exp.artifact)

    def test_wrong_types_and_out_of_range(self):
        for seq, a in enumerate((True, 2.0, '2', None, -101, 101), 1):
            with self.subTest(a=a), self.assertRaises(Rejected):
                self.send(seq, payload={'a':a,'b':3})

    def test_path_shell_metacharacters_and_unicode_are_inert_data(self):
        samples = (r'..\S1-DATA', 'S1-DATA & | ; ( )', '空\x00格\n☃', '𝄞')
        with ExitStack() as guards:
            for name in ('builtins.open','io.open','os.open','os.system','subprocess.Popen'):
                guards.enter_context(patch(name, side_effect=AssertionError(name)))
            for seq, text in enumerate(samples, 1):
                with self.subTest(seq=seq), self.assertRaises(Rejected):
                    self.send(seq, payload={'a':text,'b':1})
        self.assertIsNone(self.exp.artifact)

    def test_request_shape_and_unknown_actor_checked_before_dispatch(self):
        valid = skill_request(self.exp.id, 1, 'skill.add', {'a':1,'b':1})
        for data in (dict(valid, extra=True),dict(valid, actor='outside'),
                     dict(valid,seq=True),{k:v for k,v in valid.items() if k!='actor'}):
            with self.subTest(data=data), self.assertRaises(Rejected):
                self.exp.handle(decode(canonical(data)))
        self.assertEqual((self.exp.calls,self.exp.sequence), (0,0))

    def test_duplicate_key_and_byte_limit(self):
        for raw in ('{"a":1,"a":1}', '{"payload":{"b":2,"b":2}}', '"'+('界'*(MAX_MESSAGE//3+1))+'"'):
            with self.assertRaises(Rejected):
                decode(raw)

    def test_duplicate_out_of_order_and_cross_experiment(self):
        original = skill_request(self.exp.id, 1, 'skill.add', {'a':4,'b':1})
        self.assertEqual(self.exp.handle(original), {'value':5})
        for msg, reason in ((original,'replayed_or_out_of_order'),(dict(original,seq=3),'replayed_or_out_of_order'),
                            (dict(original,seq=2,experiment_id='other-mock-run'),'wrong_experiment')):
            with self.subTest(reason=reason), self.assertRaisesRegex(Rejected,reason):
                self.exp.handle(msg)
        self.assertEqual((self.exp.calls,self.exp.sequence), (1,1))
        self.assertEqual(self.send(2), {'value':5})

    def test_consumed_packet_cannot_be_replayed_in_second_lease(self):
        packet = skill_request(self.exp.id,1,'skill.add',{'a':1,'b':2})
        self.assertEqual(self.exp.handle(packet),{'value':3})
        second = Experiment('separate-run',DEFAULT)
        second.start()
        with self.assertRaisesRegex(Rejected,'wrong_experiment'):
            second.handle(decode(canonical(packet)))
        self.assertEqual((second.sequence,second.calls,second.artifact),(0,0,None))

    def test_broker_rejects_malformed_agent_artifact_value(self):
        for seq, value in enumerate(('five', True, 201),1):
            packet = {'experiment_id':self.exp.id,'seq':seq,'actor':'agent',
                      'op':'artifact.put','payload':{'value':value}}
            with self.subTest(value=value), self.assertRaises(Rejected):
                self.exp.handle(packet)
        self.assertIsNone(self.exp.artifact)

    def test_expiry_at_deadline_cannot_reactivate(self):
        self.tick = self.exp.deadline
        with self.assertRaisesRegex(Rejected,'deadline'):
            self.send()
        self.tick -= 1
        with self.assertRaisesRegex(Rejected,'lease_inactive'):
            self.send()
        self.assertEqual((self.exp.calls,self.exp.state),(0,'REVOKED'))

    def test_explicit_revocation_and_request_budget(self):
        self.exp.revoke('operator_stop')
        with self.assertRaisesRegex(Rejected,'lease_inactive'):
            self.send()
        self.exp = Experiment('budget',replace(DEFAULT,max_requests=1))
        self.exp.start()
        self.assertEqual(self.send(), {'value':5})
        with self.assertRaisesRegex(Rejected,'request_budget'):
            self.send(2)
        with self.assertRaisesRegex(Rejected,'lease_inactive'):
            self.send(3)
        self.assertIsNone(self.exp.artifact)
