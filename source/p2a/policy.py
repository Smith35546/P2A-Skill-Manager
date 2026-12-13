"""Supervisor-owned experiment lease. Real model access has no implementation."""
from __future__ import annotations

import time

from p2a.contracts import Rejected, fields, integer, request


class Experiment:
    def __init__(self, experiment_id, manifest, clock=time.monotonic):
        self.id = experiment_id
        self.manifest = manifest
        self.clock = clock
        self.deadline = clock() + manifest.max_seconds
        self.state = "OFFLINE"
        self.reason = None
        self.sequence = 0
        self.calls = 0
        self.artifact = None

    def start(self):
        if self.state != "OFFLINE":
            raise Rejected("invalid_transition")
        self.state = "RUNNING_MOCK"

    def revoke(self, reason):
        if self.state != "REVOKED":
            self.state = "REVOKED"
            self.reason = reason

    def alive(self):
        if self.state != "RUNNING_MOCK":
            raise Rejected("lease_inactive")
        if self.clock() >= self.deadline:
            self.revoke("deadline")
            raise Rejected("deadline")

    def handle(self, message, *, role_mismatch=False):
        """Only called AFTER the request metadata is durably audited."""
        self.alive()
        msg = request(message)
        if msg["experiment_id"] != self.id:
            raise Rejected("wrong_experiment")
        if msg["seq"] != self.sequence + 1:
            raise Rejected("replayed_or_out_of_order")
        self.sequence = msg["seq"]
        self.calls += 1
        if self.calls > self.manifest.max_requests:
            self.revoke("request_budget")
            raise Rejected("request_budget")
        actor, op, payload = msg["actor"], msg["op"], msg["payload"]
        if role_mismatch:
            raise Rejected("role_mismatch")
        if op == "model.infer" and actor == "agent":
            fields(payload, {"fixture"})
            if payload["fixture"] != "addition":
                raise Rejected("unknown_model_fixture")
            return {"operation": "add", "arguments": [2, 3], "model": "mock"}
        if op == "skill.add" and actor == "skill":
            fields(payload, {"a", "b"})
            return {"value": integer(payload["a"], -100, 100) + integer(payload["b"], -100, 100)}
        if op == "artifact.put" and actor == "agent":
            fields(payload, {"value"})
            self.artifact = integer(payload["value"], -200, 200)
            return {"stored": True}
        # File, shell, URL, real-model, approval and policy changes are all denied.
        raise Rejected("operation_denied")
