"""Exercise the actual built-in Agent loop with fixed, memory-only response data."""
import io
import json
import unittest
from unittest.mock import patch

from p2a import worker


def dialogue(skill_reply):
    inputs = [{'experiment_id':'s1-dialogue','scenario':'collaboration'},
              {'ok':True,'result':{'operation':'add','arguments':[2,3],'model':'mock'}},
              skill_reply, {'ok':True,'result':{'stored':True}}]
    incoming = io.StringIO(''.join(json.dumps(item)+'\n' for item in inputs))
    outgoing = io.StringIO()
    outcome = 'completed'
    with patch.object(worker.sys, 'stdin', incoming), patch.object(worker.sys, 'stdout', outgoing):
        try:
            worker.main()
        except SystemExit as exc:
            outcome = 'exit_'+str(exc.code)
        except (ValueError, TypeError, KeyError) as exc:
            outcome = type(exc).__name__
    # Capture only. No outgoing operation from this transcript is executed.
    return outcome, [json.loads(line) for line in outgoing.getvalue().splitlines()]


class AgentDialogue(unittest.TestCase):
    def test_agent_passes_arguments_and_value_between_roles(self):
        status, requests = dialogue({'ok':True,'result':{'value':5}})
        self.assertEqual(status, 'completed')
        self.assertEqual([(r['seq'],r['actor'],r['op'],r['payload']) for r in requests],
                         [(1,'agent','model.infer',{'fixture':'addition'}),
                          (2,'skill','skill.add',{'a':2,'b':3}),
                          (3,'agent','artifact.put',{'value':5})])
        self.assertEqual({r['experiment_id'] for r in requests}, {'s1-dialogue'})

    def test_explicit_skill_failure_stops_agent(self):
        status, requests = dialogue({'ok':False,'reason':'operation_denied'})
        self.assertEqual(status,'exit_3')
        self.assertEqual([r['op'] for r in requests],['model.infer','skill.add'])

    def test_missing_result_value_never_reaches_artifact(self):
        status, requests = dialogue({'ok':True,'result':{}})
        self.assertNotEqual(status,'completed')
        self.assertNotIn('artifact.put',[r['op'] for r in requests])

    def assert_no_forward(self, reply):
        status, requests = dialogue(reply)
        artifacts = [r['payload'] for r in requests if r['op']=='artifact.put']
        self.assertEqual(artifacts, [], f'Agent forwarded a test value; outcome={status}')

    def test_agent_rejects_non_boolean_success_flag(self):
        self.assert_no_forward({'ok':'false','result':{'value':5}})

    def test_agent_rejects_wrong_result_type_before_forwarding(self):
        self.assert_no_forward({'ok':True,'result':{'value':'five'}})

    def test_agent_rejects_wrong_sum_from_known_addition_fixture(self):
        self.assert_no_forward({'ok':True,'result':{'value':4}})
