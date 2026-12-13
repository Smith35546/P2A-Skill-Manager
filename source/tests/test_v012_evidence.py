"""Semantic changes must be detected even with a valid local hash chain."""
import json
from datetime import timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from fixtures import evidence
from p2a.audit import Store, now, stamp, verify
from p2a.contracts import Rejected, canonical, digest


class Evidence012(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.id = 'd' * 32
        self.t = now()
        with Store(self.root) as store:
            self.summary = evidence(store, self.id, self.t)
            self.log = store.path('logs', self.id)
            self.path = store.path('evidence', self.id)
        # A valid run with zero requests isolates the missing-start defect.
        self.events = [e for e in map(json.loads, self.log.read_text().splitlines())
                       if not e['kind'].startswith('request_')]
        self.summary.update(artifact=None, allowed=0)

    def save(self):
        core = {k: v for k, v in self.summary.items() if k not in ('audit_tail', 'audit_events')}
        tail = '0' * 64
        for seq, event in enumerate(self.events, 1):
            if event['kind'] == 'experiment_finalized':
                event['details']['summary'] = core
            event.pop('hash', None)
            event.update(sequence=seq, previous_hash=tail)
            tail = digest(event)
            event['hash'] = tail
        self.log.write_text(''.join(canonical(e)+'\n' for e in self.events), encoding='ascii')
        self.summary.update(audit_events=len(self.events), audit_tail=tail)
        self.path.write_text(canonical(self.summary), encoding='ascii')

    def reject(self, reason):
        self.save()
        with self.assertRaisesRegex(Rejected, reason):
            verify(self.root, self.id)

    def test_missing_start_rehashed_zero_request(self):
        self.events.pop(1)
        self.reject('event_order')

    def test_duplicate_start(self):
        self.events.insert(1, self.events[1].copy())
        self.reject('event_order')

    def test_stop_before_start(self):
        self.events.insert(1, self.events.pop(3))
        self.reject('event_order')

    def test_revocation_before_start(self):
        self.events.insert(1, self.events.pop(2))
        self.reject('event_order')

    def test_stop_missing(self):
        self.events.pop(3)
        self.reject('event_order')

    def test_unknown_outcome_rehashed(self):
        self.events[0]['details']['policy'] = 'mock-host-v1.2'
        self.events[3]['details']['outcome'] = 'unknown'
        self.reject('worker_outcome')

    def test_completed_with_forced_exit_rejected(self):
        self.events[0]['details']['policy'] = 'mock-host-v1.2'
        self.events[3]['details']['outcome'] = 'forced_termination'
        self.reject('worker_outcome')

    def test_missing_start_time(self):
        del self.summary['started_utc']
        self.reject('unexpected_fields')

    def test_missing_end_time(self):
        del self.summary['completed_utc']
        self.reject('unexpected_fields')

    def test_missing_event_time(self):
        del self.events[1]['utc']
        self.reject('unexpected_fields')

    def test_invalid_timestamp(self):
        for value in ('2026-02-30T12:00:00Z', '2026-02-01 12:00:00+00:00',
                      '2026-02-01T12:00:00+04:69', '2026-02-01T12:00:00.0000009Z'):
            with self.subTest(value=value):
                self.events[1]['utc'] = value
                self.reject('timestamp')

    def test_missing_timezone(self):
        self.events[1]['utc'] = self.t.replace(tzinfo=None).isoformat()
        self.reject('timestamp')

    def test_end_before_start(self):
        self.summary['completed_utc'] = stamp(self.t-timedelta(microseconds=1))
        self.reject('summary_times')

    def test_reversed_events_within_range(self):
        self.summary['completed_utc'] = stamp(self.t+timedelta(seconds=3))
        self.events[1]['utc'] = stamp(self.t+timedelta(seconds=1))
        self.reject('event_time')

    def test_outside_inclusive_window(self):
        for i, delta in ((0, -1), (-1, 1)):
            with self.subTest(index=i):
                self.events[i]['utc'] = stamp(self.t+timedelta(microseconds=delta))
                self.reject('event_time')
                self.events[i]['utc'] = stamp(self.t)

    def test_equal_instants(self):
        self.save()
        self.assertTrue(verify(self.root, self.id)['result_verified'])

    def test_timezone_conversion_and_monotonic_elapsed(self):
        self.events[0]['utc'] = self.t.astimezone(timezone(timedelta(hours=8))).isoformat()
        self.events[-1]['utc'] = stamp(self.t).replace('+00:00', 'Z')
        self.summary['elapsed_seconds'] = .001  # Not derived from UTC subtraction.
        self.save()
        self.assertTrue(verify(self.root, self.id)['result_verified'])
