import json
from queue import Queue
import unittest

from p2a.catalog_mcp import _write_diagnostic
from p2a.monitor_diagnostics import DiagnosticStream, summarize


class MonitorDiagnostics(unittest.TestCase):
    def test_queue_loss_is_reported_without_waiting(self):
        queue = Queue(maxsize=1)
        stream = DiagnosticStream(queue, instance_id="a" * 32)
        def emit():
            _write_diagnostic(stream, {"tool": "search_skills"}, response={},
                              scope="global", response_bytes=8, elapsed_ns=500_000)
        emit()
        emit()
        first = json.loads(queue.get_nowait())
        emit()
        third = json.loads(queue.get_nowait())
        self.assertEqual(first["sequence"], 1)
        self.assertEqual(third["sequence"], 3)
        self.assertEqual(third["queue_rejections_total"], 1)
        result = summarize([first, first, third])
        self.assertEqual(result["observed"]["searches"], 2)
        self.assertEqual(result["observed"]["response_bytes"], 16)
        self.assertEqual(result["quality"]["missing_sequence_observed"], 1)
        self.assertEqual(result["quality"]["queue_rejections_observed"], 1)
        self.assertIsNone(result["quality"]["complete"])
        self.assertIsNone(result["token_usage"])

    def test_instances_independent_and_conflicts_excluded(self):
        one = dict(schema_version=2, instance_id="a" * 32, sequence=1,
                   queue_rejections_total=0, tool="get_skill_content",
                   operation="body", response_bytes=8, duration_ms=0.5)
        two = dict(one, instance_id="b" * 32, operation="attachment")
        report = summarize([one, dict(one, response_bytes=99), two, {"arbitrary": "secret"}])
        self.assertEqual(report["observed"]["body_reads"], 0)
        self.assertEqual(report["observed"]["attachment_reads"], 1)
        self.assertEqual(report["quality"]["conflicting_events"], 1)
        self.assertEqual(report["quality"]["invalid_records"], 1)
        self.assertNotIn("secret", json.dumps(report))
