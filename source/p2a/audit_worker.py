"""Trusted storage/trace helper. No Agent/Skill execution or network operations."""
import json
import os
from pathlib import Path
import sys
import threading
import time

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from p2a.audit import Audit, Store, now, prune, publication_paths, read_chain, rename_exclusive, stamp
from p2a.contracts import canonical
from p2a.evidence_schema import validate_events, validate_summary


def main():
    store = audit = None
    locked = False
    fault = None
    trace = recovery = False
    removed = {'logs': 0, 'evidence': 0}

    def inject(point):
        # Only supplied by trusted Python regression fixtures, never accepted in a manifest/CLI.
        if not fault or fault['at'] != point:
            return
        if fault['mode'] == 'raise':
            raise OSError('synthetic_io_failure')
        if fault['mode'] == 'block':
            threading.Event().wait()
        if fault['mode'] == 'delay':
            time.sleep(fault['seconds'])
        if fault['mode'] == 'stderr_block':
            # Trusted regression: actually fill an undrained OS pipe, not just sleep.
            sys.stderr.write('x' * 65536)
            sys.stderr.flush()

    try:
        for line in sys.stdin.buffer:
            message = json.loads(line)
            op = message['op']
            receipt = {}
            if op == 'init':
                store = Store(message['root'])
                run_id = message['experiment_id']
                trace, fault, recovery = message['trace'], message['fault'], message['recovery']
                if not recovery:
                    store.__enter__()
                    locked = True
                    removed = prune(store)
                marker = store.path('pending', run_id)
                if store.path('evidence', run_id).exists():
                    raise FileExistsError('evidence_already_exists')
                if not marker.exists():
                    with marker.open('x', encoding='ascii') as f:
                        f.write(canonical({'experiment_id': run_id, 'utc': stamp(now())}))
                        f.flush()
                        os.fsync(f.fileno())
                if not recovery:
                    audit = Audit(store, run_id)
            elif op == 'append':
                inject(message['kind'])
                audit.append(message['kind'], message['details'])
                if trace:
                    inject('stderr')
                    inject(message['kind']+'_stderr')
                    print(canonical({'event': message['kind'], 'details': message['details']}),
                          file=sys.stderr, flush=True)
            elif op == 'publish' and recovery:
                inject('publish')
                marker = store.path('pending', run_id)
                with marker.open(encoding='ascii') as stream:
                    proposal = validate_summary(json.load(stream))
                if proposal['experiment_id'] != run_id or not proposal['audit_complete']:
                    raise ValueError('invalid_pending_proposal')
                prepared, _ = publication_paths(store.root, run_id)
                rename_exclusive(marker, prepared)  # The proposal was already flushed and fsynced.
                receipt = {'prepared_id': run_id, 'prepared_tail': proposal['audit_tail']}
            elif op == 'finish':
                inject('summary')
                if audit:
                    audit.close()
                    summary = validate_summary(message['summary'])
                    events, tail = read_chain(store.path('logs', run_id), run_id)
                    if summary['audit_events'] != len(events) or summary['audit_tail'] != tail:
                        raise ValueError('audit_commit_mismatch')
                    validate_events(events, summary)
                target = store.path('evidence', run_id)
                if recovery:
                    if (message['summary']['audit_complete'] is not False
                            or message['summary']['experiment_id'] != run_id):
                        raise ValueError('invalid_recovery_summary')
                    marker = store.path('pending', run_id)
                    # Marker existence alone blocks verify, including during a
                    # crash or storage failure while saving the diagnosis.
                    with marker.open('w', encoding='ascii') as stream:
                        stream.write(canonical({'experiment_id': run_id, 'utc': stamp(now()),
                                     'reason': message['summary']['reason'], **message['diagnostic']}))
                        stream.flush()
                        os.fsync(stream.fileno())
                    if not target.exists():
                        store.summary(message['summary'])
                else:
                    # No complete evidence file is visible during writer cleanup.
                    with store.path('pending', run_id).open('w', encoding='ascii') as stream:
                        stream.write(canonical(summary) + '\n')
                        stream.flush()
                        os.fsync(stream.fileno())
                if locked:
                    store.__exit__(None, None, None)
                    locked = False
            else:
                raise ValueError('invalid_io_operation')
            print(canonical({'ok': True, 'count': audit.count if audit else 0,
                             'tail': audit.tail if audit else '0'*64, 'removed': removed, **receipt}), flush=True)
            if op in ('finish', 'publish'):
                return 0
    except Exception:
        print(canonical({'ok': False}), flush=True)
        return 2
    finally:
        if audit:
            audit.close()
        if locked:
            # Pending marker remains on all incomplete experiments.
            store.__exit__(None, None, None)


if __name__ == '__main__':
    raise SystemExit(main())
