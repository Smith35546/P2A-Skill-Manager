import io
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from p2a.monitor_history import fold, ingest, jsonl

def counts(i, c, o, r=0, w=0):
    return dict(input_tokens=i, cached_input_tokens=c, output_tokens=o,
                reasoning_output_tokens=r, cache_write_input_tokens=w, total_tokens=i+o)

def token(n, total, last=None):
    return dict(type="event_msg", ordinal=n, timestamp="2026-12-11T12:00:00Z",
                payload=dict(type="token_count", info=dict(total_token_usage=total,
                     last_token_usage=last, model_context_window=1000,
                     last_usage_includes_reasoning=None), ignored="secret"))

class History(unittest.TestCase):
    def test_replay_and_compaction_do_not_count_as_requests(self):
        first = token(1, counts(10, 5, 3, 2, 1))
        compressed = dict(ordinal=2, type="compacted", payload={"private":"secret"})
        repeated = token(3, counts(10, 5, 3, 2, 1))
        next_ = token(4, counts(15, 8, 5, 3, 2), counts(5, 3, 2, 1, 1))
        rows = [first, compressed, repeated, next_]
        state, report = fold(rows, origin="root")
        self.assertEqual(report["interval"]["input_tokens"], 5)
        self.assertEqual(report["interval"]["uncached_input_tokens"], 2)
        self.assertEqual(report["interval"]["total_tokens"], 7)
        self.assertEqual(report["compactions_observed"], 1)
        self.assertEqual(report["confirmed_request_samples"], 1)
        self.assertNotIn("secret", repr(state))
        second, after = fold(rows, origin="root", prior=state)
        self.assertEqual(after, report)
        self.assertEqual(second, state)

    def test_fork_and_reset_are_not_guessed(self):
        rows = [token(1, counts(20, 5, 2)), token(2, counts(30, 6, 3)),
                token(3, counts(5, 1, 1)), token(4, counts(7, 2, 2))]
        _, report = fold(rows, origin="child")
        self.assertIsNone(report["attributable_total_tokens"])
        self.assertEqual(report["interval"]["input_tokens"], 10)
        self.assertEqual(report["quality"]["counter_discontinuity"], True)
        self.assertEqual(report["observed_cumulative"]["input_tokens"], 7)

    def test_missing_cache_and_integrity(self):
        earlier = counts(10, 5, 2)
        later = counts(20, 10, 3)
        later.pop("cached_input_tokens")
        _, report = fold([token(1, earlier), token(2, later)], origin="root")
        self.assertIsNone(report["interval"]["cached_input_tokens"])
        self.assertIsNone(report["interval"]["uncached_input_tokens"])
        self.assertEqual(report["interval"]["total_tokens"], 11)

    def test_store_reopen_ignores_repeat_and_keeps_partial_for_retry(self):
        a = token(1, counts(10, 5, 2))
        b = token(2, counts(20, 10, 3))
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "history.sqlite3")
            self.assertEqual(ingest(path, "sample", "root", jsonl(io.StringIO(json.dumps(a))))["interval"]["input_tokens"], None)
            rows = jsonl(io.StringIO(json.dumps(a)+"\n"+json.dumps(b)+"\n"))
            first = ingest(path, "sample", "root", rows)
            again = ingest(path, "sample", "root", [a, b])
            self.assertEqual(first, again)
            self.assertEqual(again["interval"]["input_tokens"], 10)
            with self.assertRaises(ValueError):
                ingest(path, "sample", "child", [])
            other = Path(d, "existing.db")
            with closing(sqlite3.connect(other)) as db:
                with db:
                    db.execute("create table official (x)")
            before = other.read_bytes()
            with self.assertRaises(ValueError):
                ingest(other, "sample", "root", [a])
            self.assertEqual(before, other.read_bytes())

    def test_conflicting_current_ordinal_freezes_observed_interval(self):
        rows = [token(1, counts(10, 5, 2)), token(2, counts(20, 10, 3)),
                token(2, counts(21, 10, 3)), token(3, counts(25, 13, 5))]
        _, report = fold(rows, origin="root")
        self.assertTrue(report["quality"]["counter_discontinuity"])
        self.assertEqual(report["interval"]["input_tokens"], 10)
        self.assertEqual(report["observed_cumulative"]["input_tokens"], 25)

    def test_does_not_adopt_preexisting_empty_file(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, "other")
            f.touch()
            with self.assertRaises(ValueError):
                ingest(f, "sample", "root", [])
            self.assertEqual(f.read_bytes(), b"")
