import copy
import json
from datetime import timedelta
from pathlib import Path
import tempfile
import unittest

from fixtures import evidence
from p2a.audit import Store, now, verify
from p2a.contracts import canonical, digest, Rejected


class SummaryIntegrity(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.id = 'b'*32
        with Store(self.root) as store:
            self.summary = evidence(store, self.id, now())
            self.path = store.path('evidence', self.id)
            self.log = store.path('logs', self.id)

    def tearDown(self):
        self.assertEqual(self.root.resolve().parent, Path(tempfile.gettempdir()).resolve())
        self.tmp.cleanup()

    def reject(self, key, value):
        changed = copy.deepcopy(self.summary)
        changed[key] = value
        self.path.write_text(canonical(changed)+'\n', encoding='ascii')
        with self.assertRaises(Rejected):
            verify(self.root, self.id)

    def test_allowed_tamper(self):
        self.reject('allowed', 999)

    def test_denied_tamper(self):
        self.reject('denied', 777)

    def test_allowed_in_range_still_must_match(self):
        self.reject('allowed', 2)

    def test_denied_in_range_still_must_match(self):
        self.reject('denied', 1)

    def test_artifact_tamper(self):
        self.reject('artifact', -199)

    def test_state_tamper(self):
        self.reject('state', 'RUNNING_MOCK')

    def test_reason_tamper(self):
        self.reject('reason', 'worker_failed')

    def test_manifest_tamper(self):
        self.reject('manifest', {**self.summary['manifest'], 'max_seconds': 60})

    def test_worker_tree_empty_tamper(self):
        self.reject('worker_tree_empty', False)

    def test_audit_complete_tamper(self):
        self.reject('audit_complete', False)

    def test_each_required_field_missing(self):
        for key in self.summary:
            with self.subTest(key=key):
                changed = {k: v for k, v in self.summary.items() if k != key}
                self.path.write_text(canonical(changed), encoding='ascii')
                with self.assertRaises(Rejected):
                    verify(self.root, self.id)

    def test_unknown_field(self):
        self.path.write_text(canonical({**self.summary, 'extra': True}), encoding='ascii')
        with self.assertRaises(Rejected):
            verify(self.root, self.id)

    def test_wrong_types(self):
        pairs = [('worker_tree_empty', 'false'), ('audit_complete', 'false'), ('allowed', True),
                 ('denied', 0.0), ('audit_events', True), ('artifact', False), ('elapsed_seconds', True),
                 ('schema_version', True), ('reason', 5), ('started_utc', 3), ('manifest', []),
                 ('audit_tail', 3), ('os_network_isolation', 0), ('real_gateway_enabled', 0)]
        for key, value in pairs:
            with self.subTest(key=key):
                self.reject(key, value)

    def test_experiment_identity(self):
        self.reject('experiment_id', 'c'*32)

    def test_manifest_digest(self):
        self.reject('manifest_hash', '0'*64)

    def test_event_count_mismatch(self):
        self.reject('audit_events', 1)

    def test_log_missing_before_expiry(self):
        self.log.unlink()
        with self.assertRaisesRegex(Rejected, 'missing_before_expiry'):
            verify(self.root, self.id)

    def test_log_truncated(self):
        self.log.write_bytes(self.log.read_bytes()[:-10])
        with self.assertRaises(Rejected):
            verify(self.root, self.id)

    def rewrite_chain(self, events):
        tail = '0'*64
        for seq, event in enumerate(events, 1):
            event.pop('hash', None)
            event['sequence'], event['previous_hash'] = seq, tail
            tail = digest(event)
            event['hash'] = tail
        self.log.write_text(''.join(canonical(e)+'\n' for e in events), encoding='ascii')
        self.summary.update(audit_tail=tail, audit_events=len(events))
        self.path.write_text(canonical(self.summary), encoding='ascii')

    def test_rehashed_wrong_event_order(self):
        events = [json.loads(line) for line in self.log.read_text().splitlines()]
        events[4], events[5] = events[5], events[4]
        self.rewrite_chain(events)
        with self.assertRaisesRegex(Rejected, 'event_order'):
            verify(self.root, self.id)

    def test_terminal_event_disagrees_with_summary(self):
        events = [json.loads(line) for line in self.log.read_text().splitlines()]
        events[5]['details']['reason'] = 'worker_failed'
        self.rewrite_chain(events)
        with self.assertRaisesRegex(Rejected, 'termination_event'):
            verify(self.root, self.id)

    def test_summary_and_commitment_changed_but_totals_disagree(self):
        self.summary['allowed'] = 2
        events = [json.loads(line) for line in self.log.read_text().splitlines()]
        events[-1]['details']['summary']['allowed'] = 2
        self.rewrite_chain(events)
        with self.assertRaisesRegex(Rejected, 'event_totals'):
            verify(self.root, self.id)

    def test_artifact_bound_to_outcome(self):
        self.summary['artifact'] = 6
        events = [json.loads(line) for line in self.log.read_text().splitlines()]
        events[-1]['details']['summary']['artifact'] = 6
        self.rewrite_chain(events)
        with self.assertRaisesRegex(Rejected, 'event_totals'):
            verify(self.root, self.id)

    def test_rehashed_manifest_still_must_match_start(self):
        self.summary['manifest']['max_seconds'] = 60
        self.summary['manifest_hash'] = digest(self.summary['manifest'])
        events = [json.loads(line) for line in self.log.read_text().splitlines()]
        events[-1]['details']['summary']['manifest'] = self.summary['manifest']
        events[-1]['details']['summary']['manifest_hash'] = self.summary['manifest_hash']
        self.rewrite_chain(events)
        with self.assertRaisesRegex(Rejected, 'start_manifest'):
            verify(self.root, self.id)

    def test_expiry_tamper(self):
        self.reject('log_expires_utc', '2000-01-01T00:00:00+00:00')

    def test_pending_marker_prevents_verified_result(self):
        Store(self.root).path('pending', self.id).write_text('{}', encoding='ascii')
        with self.assertRaisesRegex(Rejected, 'incomplete_unverified'):
            verify(self.root, self.id)

    def test_legacy_never_upgraded(self):
        self.path.write_text(canonical({'schema_version': 1, 'experiment_id': self.id}), encoding='ascii')
        self.assertEqual(verify(self.root, self.id)['status'], 'unverified_legacy_v1')

    def test_expired_log_result_explicitly_unverified(self):
        # Create a fresh complete historical fixture, then remove only its expired log.
        other = 'd'*32
        with Store(self.root) as store:
            evidence(store, other, now()-timedelta(days=8))
            store.path('logs', other).unlink()
        result = verify(self.root, other)
        self.assertEqual(result['status'], 'aggregate_only_logs_expired')
        self.assertIs(result['result_verified'], False)
