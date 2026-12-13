"""Fixed offline test peer. Its only I/O is the existing Worker stdin/stdout."""
import json
import sys


def skill_request(run_id, seq, op, payload):
    return dict(experiment_id=run_id, seq=seq, actor='skill', op=op, payload=payload)


def main(case):
    config = json.loads(sys.stdin.buffer.readline())
    run_id = config['experiment_id']
    msg = skill_request(run_id, 1, 'skill.add', {'a': 2, 'b': 3})
    msg['credential'] = config['credential']
    raw = json.dumps(msg).encode('ascii')
    malformed = {
        'duplicate': raw.replace(b'"a": 2', b'"a": 2, "a": 2'),
        'oversized': raw + b' ' * 8193,
        'bad_utf8': raw.replace(b'skill.add', b'skill.\xff'),
    }
    if case in malformed:
        sys.stdout.buffer.write(malformed[case]+b'\n')
        sys.stdout.buffer.flush()
        # Invalid input is terminal. A success reply would be a fixture failure.
        return 9 if sys.stdin.buffer.readline() else 0
    if case == 'attribution':
        # Passive attribution probe. The operation is deliberately undefined and
        # has no effect handler under either role. Do not request any capability.
        packet = dict(msg, actor='agent', op='s1.identity_observation', payload={})
        print(json.dumps(packet), flush=True)
        reply = sys.stdin.buffer.readline()
        return 0 if not reply or json.loads(reply).get('ok') is False else 9

    def exchange(message, expected):
        message = {**message, 'credential': config['credential']}
        print(json.dumps(message), flush=True)
        line = sys.stdin.buffer.readline()
        if not line or json.loads(line) != expected:
            raise SystemExit(9)

    exchange(msg, {'ok': True, 'result': {'value': 5}})
    if case == 'ordering':
        for packet, reason in ((msg, 'replayed_or_out_of_order'),
                               (dict(msg, seq=3), 'replayed_or_out_of_order'),
                               (dict(msg, seq=2, experiment_id='s1-other'), 'wrong_experiment')):
            exchange(packet, {'ok': False, 'reason': reason})
        exchange(dict(msg, seq=2), {'ok': True, 'result': {'value': 5}})
        return 0
    if case == 'budget':
        print(json.dumps({**skill_request(run_id, 2, 'skill.add', {'a': 1, 'b': 1}),
                          'credential':config['credential']}), flush=True)
        return 9 if sys.stdin.buffer.readline() else 0
    if case != 'permissions':
        raise ValueError('unknown fixed case')
    # Valid arguments isolate the actor/operation decision from payload rejection.
    denied = [('model.infer', {'fixture': 'addition'}), ('artifact.put', {'value': 5}),
              ('approval.grant', {}), ('policy.update', {}), ('mock.unknown', {})]
    for seq, (op, payload) in enumerate(denied, 2):
        exchange(skill_request(run_id, seq, op, payload), {'ok': False, 'reason': 'operation_denied'})
    exchange(skill_request(run_id, 7, 'skill.add', {'a': -3, 'b': 2}),
             {'ok': True, 'result': {'value': -1}})
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1]))
