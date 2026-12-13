"""Version 2 valid evidence fixture, independent of verifier internals."""
from datetime import timedelta
from p2a.audit import Audit, stamp
from p2a.contracts import DEFAULT, digest


def evidence(store, run_id, time):
    manifest = DEFAULT.to_dict()
    summary = {'schema_version': 2, 'experiment_id': run_id, 'backend': DEFAULT.backend,
               'scenario': DEFAULT.scenario, 'model': 'mock', 'manifest': manifest,
               'manifest_hash': digest(manifest), 'started_utc': stamp(time),
               'completed_utc': stamp(time), 'log_expires_utc': stamp(time+timedelta(days=7)),
               'state': 'REVOKED', 'reason': 'completed', 'worker_tree_empty': True,
               'audit_complete': True, 'allowed': 1, 'denied': 0, 'artifact': 5,
               'elapsed_seconds': 0.0, 'real_gateway_enabled': False,
               'os_network_isolation': False, 'security_boundary': 'none_trusted_fixtures_only'}
    audit = Audit(store, run_id, lambda: time)
    try:
        audit.append('experiment_started', {'manifest_hash': digest(manifest), 'policy': 'mock-host-v1.1',
                     'backend': DEFAULT.backend, 'model': 'mock', 'supervisor_pid': 1,
                     'retention_removed': {'logs': 0, 'evidence': 0}})
        audit.append('worker_started', {'pid': 2, 'job_assigned': True})
        meta = {'seq': 1, 'actor': 'agent', 'op': 'artifact.put'}
        audit.append('request_received', meta)
        audit.append('request_allowed', {**meta, 'artifact': 5})
        audit.append('lease_revoked', {'reason': 'completed', 'state': 'REVOKED'})
        audit.append('worker_stopped', {'tree_empty': True, 'reason': 'completed'})
        audit.append('experiment_finalized', {'summary': dict(summary)})
        summary.update(audit_tail=audit.tail, audit_events=audit.count)
        store.summary(summary)
    finally:
        audit.close()
    return summary
