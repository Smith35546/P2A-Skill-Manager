"""Wire errors are stable Worker exit codes; Supervisor reports their names."""
from enum import IntEnum


class ProtocolExit(IntEnum):
    invalid_reply_flag = 10
    invalid_reply_result = 11
    invalid_skill_value_type = 12
    invalid_skill_value_range = 13
    invalid_skill_arguments = 14
    skill_postcondition_failed = 15
    invalid_mock_plan = 16
    invalid_reply_json = 17


PROTOCOL_FAILURES = {int(code): code.name for code in ProtocolExit}


def succeeded(reply):
    if type(reply) is not dict or type(reply.get('ok')) is not bool:
        raise SystemExit(ProtocolExit.invalid_reply_flag)
    return reply['ok']


def successful_result(reply):
    if not succeeded(reply):
        raise SystemExit(3)
    if type(reply.get('result')) is not dict:
        raise SystemExit(ProtocolExit.invalid_reply_result)
    return reply['result']


def addition_arguments(plan):
    if plan.get('operation') != 'add' or plan.get('model') != 'mock':
        raise SystemExit(ProtocolExit.invalid_mock_plan)
    args = plan.get('arguments')
    if (type(args) is not list or len(args) != 2
            or any(type(v) is not int or not -100 <= v <= 100 for v in args)):
        raise SystemExit(ProtocolExit.invalid_skill_arguments)
    return tuple(args)


def checked_addition(a, b, reply):
    """Postcondition of the registered skill.add fixture only."""
    result = successful_result(reply)
    if set(result) != {'value'}:
        raise SystemExit(ProtocolExit.invalid_reply_result)
    value = result['value']
    if type(value) is not int:
        raise SystemExit(ProtocolExit.invalid_skill_value_type)
    if not -200 <= value <= 200:
        raise SystemExit(ProtocolExit.invalid_skill_value_range)
    if value != a + b:
        raise SystemExit(ProtocolExit.skill_postcondition_failed)
    return value
