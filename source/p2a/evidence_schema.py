"""Version 2 evidence is strict and commits all result claims into the final event."""
import math
import re
from datetime import datetime, timedelta, timezone

from p2a.contracts import Manifest, Rejected, canonical, digest, fields, integer

CORE = {'schema_version', 'experiment_id', 'backend', 'scenario', 'model', 'manifest', 'manifest_hash',
        'started_utc', 'completed_utc', 'log_expires_utc', 'state', 'reason', 'worker_tree_empty',
        'audit_complete', 'allowed', 'denied', 'artifact', 'elapsed_seconds', 'real_gateway_enabled',
        'os_network_isolation', 'security_boundary'}
SUMMARY = CORE | {'audit_events', 'audit_tail'}
HEX = re.compile(r'[0-9a-f]{64}\Z')
ID = re.compile(r'[0-9a-f]{32}\Z')
META = {'seq', 'actor', 'op'}
COMMIT_POLICY = 'mock-host-v1.2-atomic-publication'
IDENTITY_POLICY = 'mock-host-s1.1-bound-roles'
TIMESTAMP = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}'
                       r'(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])')


def timestamp(value):
    if type(value) is not str:
        raise Rejected('timestamp_type')
    if not TIMESTAMP.fullmatch(value):
        raise Rejected('timestamp_format_or_timezone')
    try:
        return datetime.fromisoformat(value).astimezone(timezone.utc)
    except (OverflowError, ValueError):
        raise Rejected('timestamp_format') from None


def validate_summary(obj, core=False):
    fields(obj, CORE if core else SUMMARY)
    integer(obj['schema_version'], 2, 2)
    if type(obj['experiment_id']) is not str or not ID.fullmatch(obj['experiment_id']):
        raise Rejected('experiment_identity')
    manifest = Manifest.parse(obj['manifest'])
    if (obj['manifest_hash'] != digest(manifest.to_dict()) or obj['backend'] != manifest.backend
            or obj['scenario'] != manifest.scenario or obj['model'] != manifest.model):
        raise Rejected('manifest_mismatch')
    for key in ('worker_tree_empty', 'audit_complete', 'real_gateway_enabled', 'os_network_isolation'):
        if type(obj[key]) is not bool:
            raise Rejected('boolean_type')
    if (obj['state'] != 'REVOKED' or obj['real_gateway_enabled'] or obj['os_network_isolation']
            or obj['security_boundary'] != 'none_trusted_fixtures_only'):
        raise Rejected('final_state_mismatch')
    if type(obj['reason']) is not str or not re.fullmatch(r'[a-z_]{1,64}', obj['reason']):
        raise Rejected('reason_type')
    integer(obj['allowed'], 0, 64)
    integer(obj['denied'], 0, 64)
    if obj['artifact'] is not None:
        integer(obj['artifact'], -200, 200)
    elapsed = obj['elapsed_seconds']
    if type(elapsed) not in (int, float) or not math.isfinite(elapsed) or elapsed < 0:
        raise Rejected('elapsed_type')
    start, end, expiry = (timestamp(obj[k]) for k in ('started_utc', 'completed_utc', 'log_expires_utc'))
    if end < start or expiry - start != timedelta(days=7):
        raise Rejected('summary_times_mismatch')
    if not core:
        integer(obj['audit_events'], 0, 128)
        if type(obj['audit_tail']) is not str or not HEX.fullmatch(obj['audit_tail']):
            raise Rejected('audit_tail_type')
    return obj


def validate_events(events, summary):
    """Derive outcomes from a finite event sequence; compare every committed claim."""
    phase, worker, pending = 'start', False, None
    allowed = denied = 0
    artifact = None
    revoked = stopped = None
    previous = timestamp(summary['started_utc'])
    end = timestamp(summary['completed_utc'])
    policy = outcome = None
    registration = binding = None
    for event in events:
        kind, details = event['kind'], event['details']
        current = timestamp(event['utc'])
        if not previous <= current <= end:
            raise Rejected('event_time_order_or_range')
        previous = current
        if kind == 'experiment_started' and phase == 'start':
            fields(details, {'manifest_hash', 'policy', 'backend', 'model', 'supervisor_pid', 'retention_removed'})
            if (details['manifest_hash'] != summary['manifest_hash'] or details['backend'] != summary['backend']
                    or details['model'] != summary['model']
                    or details['policy'] not in ('mock-host-v1.1', 'mock-host-v1.2', COMMIT_POLICY, IDENTITY_POLICY)):
                raise Rejected('start_manifest_mismatch')
            policy = details['policy']
            integer(details['supervisor_pid'], 1, 2**32-1)
            fields(details['retention_removed'], {'logs', 'evidence'})
            for v in details['retention_removed'].values():
                integer(v, 0, 2**31-1)
            phase = 'active'
        elif kind == 'worker_started' and phase == 'active' and not worker and pending is None:
            expected = {'pid', 'job_assigned'}
            if policy == IDENTITY_POLICY:
                fields(details, expected | {'pipe_role','sessions'})
                sessions = details['sessions']
                fields(sessions, {'agent','skill'})
                if (details['pipe_role'] not in ('agent','skill')
                        or any(type(v) is not str or not ID.fullmatch(v) for v in sessions.values())
                        or sessions['agent'] == sessions['skill']):
                    raise Rejected('invalid_role_registration')
                registration = details
            else:
                fields(details, expected)
            integer(details['pid'], 1, 2**32-1)
            if details['job_assigned'] is not True:
                raise Rejected('job_assignment_mismatch')
            worker = True
        elif (kind == 'role_bound' and policy == IDENTITY_POLICY and phase == 'active'
                and worker and pending is None and binding is None):
            fields(details, {'session','caller_session','origin','claimed','seq','op'})
            integer(details['seq'], 1, 32)
            if details['claimed'] not in ('agent','skill'):
                raise Rejected('invalid_identity_claim')
            role = registration['pipe_role']
            if details['caller_session'] != registration['sessions'][role]:
                raise Rejected('caller_session_mismatch')
            if details['origin'] == 'local_add':
                if role != 'agent' or details['op'] != 'skill.add' or details['claimed'] != 'skill':
                    raise Rejected('invalid_delegation_binding')
                role = 'skill'
            elif details['origin'] != 'pipe':
                raise Rejected('unknown_identity_origin')
            if details['session'] != registration['sessions'][role]:
                raise Rejected('role_session_mismatch')
            binding = (role, details)
        elif kind == 'request_received' and phase == 'active' and worker and pending is None:
            fields(details, META)
            integer(details['seq'], 1, 32)
            if details['actor'] not in ('agent', 'skill') or type(details['op']) is not str:
                raise Rejected('request_event_type')
            if policy == IDENTITY_POLICY and (binding is None or details['actor'] != binding[0]
                    or any(details[k] != binding[1][k] for k in ('seq','op'))):
                raise Rejected('request_identity_mismatch')
            pending = details
        elif kind in ('request_allowed', 'request_denied') and phase == 'active' and pending is not None:
            extra = {'artifact'} if kind == 'request_allowed' and pending['op'] == 'artifact.put' else set()
            fields(details, META | extra | ({'reason'} if kind == 'request_denied' else set()))
            if canonical({k: details[k] for k in META}) != canonical(pending):
                raise Rejected('request_event_mismatch')
            if kind == 'request_allowed':
                if binding and binding[1]['claimed'] != binding[0]:
                    raise Rejected('untrusted_role_allowed')
                if (details['actor'], details['op']) not in {
                    ('agent', 'model.infer'), ('skill', 'skill.add'), ('agent', 'artifact.put')}:
                    raise Rejected('invalid_allow_event')
                allowed += 1
                if extra:
                    artifact = integer(details['artifact'], -200, 200)
            else:
                if type(details['reason']) is not str or not details['reason']:
                    raise Rejected('denial_reason_type')
                if binding:
                    mismatch = binding[0] != binding[1]['claimed']
                    if details['reason'] == 'role_mismatch' and not mismatch:
                        raise Rejected('unexpected_role_denial')
                    if mismatch and details['reason'] not in ('role_mismatch','wrong_experiment',
                            'replayed_or_out_of_order','request_budget','lease_inactive','deadline'):
                        raise Rejected('missing_role_denial')
                denied += 1
            pending = binding = None
        elif kind == 'lease_revoked' and phase == 'active' and worker and pending is None and binding is None:
            fields(details, {'reason', 'state'})
            revoked = details
            phase = 'revoked'
        elif kind == 'worker_stopped' and phase == 'revoked':
            expected = {'tree_empty', 'reason'}
            if policy in ('mock-host-v1.2', COMMIT_POLICY, IDENTITY_POLICY):
                fields(details, expected | {'outcome'})
                outcome = details['outcome']
                if (outcome not in ('normal_exit', 'failed_exit', 'forced_termination')
                        or (details['reason'] == 'completed' and outcome != 'normal_exit')
                        or (details['reason'] == 'worker_failed' and outcome != 'failed_exit')):
                    raise Rejected('worker_outcome_unverified')
            else:
                fields(details, expected)
            stopped = {k: details[k] for k in expected}
            phase = 'stopped'
        elif kind == 'experiment_finalized' and phase == 'stopped':
            fields(details, {'summary'})
            validate_summary(details['summary'], core=True)
            if canonical(details['summary']) != canonical({k: summary[k] for k in CORE}):
                raise Rejected('summary_commitment_mismatch')
            phase = 'final'
        else:
            raise Rejected('event_order_mismatch')
    if phase != 'final' or allowed != summary['allowed'] or denied != summary['denied'] or artifact != summary['artifact']:
        raise Rejected('event_totals_mismatch')
    if (canonical(revoked) != canonical({'reason': summary['reason'], 'state': summary['state']})
            or canonical(stopped) != canonical({'reason': summary['reason'], 'tree_empty': summary['worker_tree_empty']})):
        raise Rejected('termination_event_mismatch')
    return outcome or 'legacy_outcome_unrecorded'
