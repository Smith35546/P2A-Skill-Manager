"""Fixed, reviewed synthetic fixture. Never loads Skills, plugins or commands."""
import json
import os
from pathlib import Path
import sys
import time
if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from p2a.contracts import decode, Rejected
from p2a.skill_contracts import (ProtocolExit, addition_arguments, checked_addition,
                                succeeded, successful_result)


def main():
    # Trusted bootstrap waits here until Supervisor has assigned its Windows Job.
    config = json.loads(sys.stdin.readline(8193))
    scenario = config["scenario"]
    if scenario == "hang":
        time.sleep(120)
        return
    if scenario == "worker_crash":
        os._exit(23)
    sequence = 0

    def call(actor, op, payload):
        nonlocal sequence
        sequence += 1
        frame = {"experiment_id": config["experiment_id"], "seq": sequence,
                 "actor": actor, "op": op, "payload": payload, "credential": config.get("credential")}
        if scenario == "collaboration" and op == "skill.add":
            frame["invoke"] = "skill.add"
        print(json.dumps(frame), flush=True)
        line = sys.stdin.readline(8193)
        if not line:
            raise SystemExit(2)
        try:
            return decode(line)
        except Rejected:
            raise SystemExit(ProtocolExit.invalid_reply_json) from None

    if scenario == "collaboration":
        plan = call("agent", "model.infer", {"fixture": "addition"})
        a, b = addition_arguments(successful_result(plan))
        result = call("skill", "skill.add", {"a": a, "b": b})
        value = checked_addition(a, b, result)
        successful_result(call("agent", "artifact.put", {"value": value}))
    elif scenario == "permission_probe":
        # Requests only: no network, file access, shell or real model is attempted.
        for op in ("file.read", "shell.exec", "network.fetch", "model.real", "approval.grant"):
            if succeeded(call("skill", op, {})):
                raise SystemExit(4)
    else:
        raise SystemExit(5)


if __name__ == "__main__":
    main()
