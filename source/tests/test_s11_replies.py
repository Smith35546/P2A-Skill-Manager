"""Drive the actual Agent loop. Captured artifact requests are never executed."""
import io
import json
import unittest
from unittest.mock import patch

from p2a import worker


def exchange(reply, arguments=(2, 3), plan_op='add'):
    plan = {'operation': plan_op, 'arguments': list(arguments), 'model': 'mock'}
    incoming = [{'experiment_id':'s11-fixture','scenario':'collaboration'},
                {'ok':True,'result':plan}, reply, {'ok':True,'result':{'stored':True}}]
    stream = io.StringIO(''.join(json.dumps(item)+'\n' for item in incoming))
    out = io.StringIO()
    code = 0
    with patch.object(worker.sys,'stdin',stream), patch.object(worker.sys,'stdout',out):
        try:
            worker.main()
        except SystemExit as exc:
            code = int(exc.code)
    return code, [json.loads(line) for line in out.getvalue().splitlines()]


class ReplyContract(unittest.TestCase):
    def rejected(self, reply, code, args=(2,3)):
        actual, frames = exchange(reply,args)
        self.assertEqual(actual,code)
        self.assertNotIn('artifact.put',[f['op'] for f in frames])
        return frames

    def test_literal_true_and_correct_sum(self):
        code, frames = exchange({'ok':True,'result':{'value':5}})
        self.assertEqual(code,0)
        self.assertEqual(frames[-1]['payload'],{'value':5})

    def test_literal_false_stops_even_with_a_correct_value(self):
        self.rejected({'ok':False,'result':{'value':5}},3)

    def test_flag_has_no_truthiness_or_numeric_coercion(self):
        for flag in ('false','true',0,1,0.0,1.0,None,''):
            with self.subTest(type=type(flag).__name__,flag=flag):
                self.rejected({'ok':flag,'result':{'value':5}},10)

    def test_missing_ok_and_nonobject_reply(self):
        for reply in ({'result':{'value':5}},None,[],True):
            with self.subTest(reply=reply):
                self.rejected(reply,10)

    def test_result_must_be_a_value_object(self):
        for reply in ({'ok':True}, *({'ok':True,'result':r} for r in
                       (None, [], 5, '5', {}, {'value':5,'extra':1}))):
            with self.subTest(reply=reply):
                self.rejected(reply,11)

    def test_value_is_a_strict_integer(self):
        for value in ('5',True,False,5.0,None,[],{}):
            with self.subTest(value=value):
                self.rejected({'ok':True,'result':{'value':value}},12)

    def test_value_outside_contract(self):
        for value in (-201,201):
            with self.subTest(value=value):
                self.rejected({'ok':True,'result':{'value':value}},13)

    def test_postcondition_uses_the_actual_operands(self):
        for args,value in [((2,3),4),((2,3),6),((1,1),5),((-100,100),1)]:
            with self.subTest(args=args,value=value):
                self.rejected({'ok':True,'result':{'value':value}},15,args)

    def test_sum_and_operand_boundaries(self):
        for args,value in [((-100,-100),-200),((100,100),200),((-100,100),0),((7,-2),5)]:
            with self.subTest(args=args):
                code, frames = exchange({'ok':True,'result':{'value':value}},args)
                self.assertEqual(code,0)
                self.assertEqual(frames[1]['payload'],dict(zip(('a','b'),args)))
                self.assertEqual(frames[-1]['payload'],{'value':value})

    def test_bad_operands_rejected_before_skill_or_artifact(self):
        for args in [(True,4),('2',3),(101,-100),(2,), (2,3,0)]:
            with self.subTest(args=args):
                frames = self.rejected({'ok':True,'result':{'value':5}},14,args)
                self.assertEqual([f['op'] for f in frames],['model.infer'])

    def test_unknown_plan_cannot_use_addition_contract(self):
        code, frames = exchange({'ok':True,'result':{'value':5}},plan_op='unregistered')
        self.assertEqual(code,16)
        self.assertEqual([f['op'] for f in frames],['model.infer'])
