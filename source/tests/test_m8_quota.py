import sys
import tempfile
import unittest
from pathlib import Path
from p2a.monitor_quota import QuotaUnavailable, project, read_rpc

NOW = 1800000000
GOOD = dict(limitId="codex", primary=dict(usedPercent=23, windowDurationMins=300, resetsAt=NOW+500))


class ReadQuota(unittest.TestCase):
    def test_prefers_explicit_bucket_and_does_not_leak_account_fields(self):
        report = project(dict(accountId="secret", rateLimits=dict(limitId="other"),
                              rateLimitsByLimitId=dict(codex=GOOD)), now=NOW)
        self.assertEqual(report["windows"][0]["remaining_percent"], 77)
        self.assertNotIn("secret", repr(report))

    def test_unknown_bucket_ambiguous_windows_and_expired_window(self):
        for value in (
            {"rateLimits": {"primary": GOOD["primary"]}},
            {"rateLimits": GOOD, "rateLimitsByLimitId": {"another": GOOD}},
            {"rateLimits": dict(GOOD, secondary=GOOD["primary"])},
            {"rateLimits": dict(GOOD, primary=dict(GOOD["primary"], resetsAt=NOW))},
        ):
            with self.subTest(value=value), self.assertRaises(QuotaUnavailable):
                project(value, now=NOW)

    def test_transport_only_sends_initialize_and_read(self):
        source = """import json, sys
one = json.loads(sys.stdin.readline())
assert one['id'] == 1 and one['method'] == 'initialize'
print(json.dumps({'id': 1, 'result': {}}), flush=True)
assert json.loads(sys.stdin.readline()) == {'method': 'initialized'}
assert json.loads(sys.stdin.readline()) == {'id': 2, 'method': 'account/rateLimits/read'}
print(json.dumps({'id': 2, 'result': {'rateLimits': %r}}), flush=True)
assert not sys.stdin.readline()
""" % GOOD
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, "fake.py")
            f.write_text(source, encoding="utf-8")
            report = read_rpc([sys.executable, str(f)], now=NOW)
        self.assertEqual(report["windows"][0]["duration_minutes"], 300)

    def test_transport_timeout(self):
        with self.assertRaises(QuotaUnavailable):
            read_rpc([sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.1, now=NOW)
