import unittest
from dataclasses import replace

from p2a.contracts import DEFAULT, Manifest, Rejected, decode
from p2a.policy import Experiment


class Contracts(unittest.TestCase):
    def test_unknown_executable_is_rejected(self):
        with self.assertRaises(Rejected):
            Manifest.parse({**DEFAULT.to_dict(), "command": "ignored"})

    def test_real_model_and_sandbox_have_no_fallback(self):
        for key, value in (("model", "real"), ("backend", "windows_sandbox")):
            with self.subTest(key=key), self.assertRaises(Rejected):
                Manifest.parse({**DEFAULT.to_dict(), key: value})

    def test_invalid_values(self):
        for key, value in (("max_seconds", True), ("max_requests", 0), ("memory_mb", 1024),
                           ("cpu_percent", 100), ("scenario", "external.py")):
            with self.subTest(key=key), self.assertRaises(Rejected):
                Manifest.parse({**DEFAULT.to_dict(), key: value})

    def test_duplicate_keys_nonfinite_and_oversize_rejected(self):
        for value in ('{"a":1,"a":2}', '{"a":NaN}', '"' + 'x' * 8192 + '"'):
            with self.assertRaises(Rejected):
                decode(value)


class Policy(unittest.TestCase):
    def setUp(self):
        self.time = 1.0
        self.exp = Experiment("run-a", DEFAULT, lambda: self.time)
        self.exp.start()

    def msg(self, seq=1, actor="agent", op="model.infer", payload=None):
        return {"experiment_id": "run-a", "seq": seq, "actor": actor, "op": op,
                "payload": {"fixture": "addition"} if payload is None else payload}

    def test_agent_skill_interaction(self):
        plan = self.exp.handle(self.msg())
        result = self.exp.handle(self.msg(2, "skill", "skill.add", dict(zip(("a", "b"), plan["arguments"]))))
        self.exp.handle(self.msg(3, "agent", "artifact.put", result))
        self.assertEqual(self.exp.artifact, 5)

    def test_skill_cannot_call_agent_model_or_approve(self):
        for seq, op in enumerate(("model.infer", "approval.grant", "file.read", "shell.exec", "network.fetch", "model.real"), 1):
            with self.assertRaisesRegex(Rejected, "operation_denied"):
                self.exp.handle(self.msg(seq, "skill", op, {}))

    def test_expiry_and_revoke_prevent_reuse(self):
        self.time = 11.0
        with self.assertRaisesRegex(Rejected, "deadline"):
            self.exp.handle(self.msg())
        self.time = 1.0
        with self.assertRaisesRegex(Rejected, "lease_inactive"):
            self.exp.handle(self.msg())

    def test_cross_experiment_and_replay(self):
        with self.assertRaisesRegex(Rejected, "wrong_experiment"):
            self.exp.handle({**self.msg(), "experiment_id": "run-b"})
        self.exp.handle(self.msg())
        with self.assertRaisesRegex(Rejected, "replayed"):
            self.exp.handle(self.msg())

    def test_request_budget_is_terminal(self):
        exp = Experiment("run-a", replace(DEFAULT, max_requests=1))
        exp.start()
        exp.handle(self.msg())
        with self.assertRaisesRegex(Rejected, "request_budget"):
            exp.handle(self.msg(2))
        self.assertEqual(exp.state, "REVOKED")

    def test_no_lease_renewal(self):
        self.exp.revoke("completed")
        with self.assertRaises(Rejected):
            self.exp.start()


if __name__ == "__main__":
    unittest.main()
