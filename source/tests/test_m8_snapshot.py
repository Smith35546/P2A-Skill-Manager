import unittest
from p2a.monitor_snapshot import project


class MonitorSnapshot(unittest.TestCase):
    def test_counters_are_distinct_and_private_fields_do_not_escape(self):
        data = dict(SessionTotalTokens=1000, LastInputTokens=50, CacheHitTokens=40,
                    ContextTokens=80, WindowTokens=100, QuotaRemainingPercent=17,
                    QuotaSampleAt="2026-12-11T08:00:00+00:00",
                    QuotaResetAt="2026-12-11T13:00:00+00:00",
                    ThreadId="private", Prompt="secret")
        report = project(data, now="2026-12-11T09:00:00+00:00")
        self.assertEqual(report["session"]["observed_total_tokens"], 1000)
        self.assertIsNone(report["session"]["input_tokens"])
        self.assertEqual(report["last_request"]["uncached_input_tokens"], 10)
        self.assertEqual(report["context"]["used_percent"], 80)
        self.assertEqual(report["quota"]["remaining_percent"], 17)
        self.assertEqual(report["quota"]["source"], "observed_log_snapshot")
        self.assertNotIn("private", repr(report))
        self.assertNotIn("secret", repr(report))

    def test_invalid_missing_stale_and_fork_values_not_invented(self):
        report = project(dict(SessionTotalTokens=200, CacheHitTokens=90, LastInputTokens=2,
                              ContextTokens=None, WindowTokens=100,
                              QuotaRemainingPercent=17, QuotaSampleAt="2026-12-11T08:00:00+00:00",
                              QuotaResetAt="2026-12-11T13:00:00+00:00"),
                         now="2026-12-11T14:00:00+00:00")
        self.assertIsNone(report["last_request"]["cached_input_tokens"])
        self.assertIsNone(report["context"]["used_percent"])
        self.assertIsNone(report["quota"]["remaining_percent"])
        self.assertIsNone(report["session"]["attributable_total_tokens"])

    def test_pending_window_does_not_revive_historical_occupancy(self):
        for extra in ({"ContextPercent": None}, {"PendingWindowTokens": 2000},
                      {"ContextPercent": None, "PendingWindowTokens": 2000}):
            report = project(dict(ContextTokens=650, WindowTokens=1000, **extra))
            self.assertIsNone(report["context"]["used_tokens"])
            self.assertIsNone(report["context"]["used_percent"])
            self.assertEqual(report["context"]["historical_tokens"], 650)
