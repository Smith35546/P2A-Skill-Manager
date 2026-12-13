"""Opt-in telemetry for catalog operations; never attributes bytes to tokens."""
from __future__ import annotations

import json
import math
from queue import Full, ShutDown
import re
from uuid import uuid4


class DiagnosticStream:
    """Single producer. One bounded queue, no waiting or extra I/O."""

    def __init__(self, queue, *, instance_id=None):
        self.queue = queue
        self.instance_id = instance_id or uuid4().hex
        self.sequence = 0
        self.rejections = 0

    def emit(self, event, encode):
        self.sequence += 1
        event.update(schema_version=2, instance_id=self.instance_id, sequence=self.sequence,
                     queue_rejections_total=self.rejections)
        try:
            self.queue.put_nowait(encode(event))
        except (Full, ShutDown):
            self.rejections += 1


OPERATIONS = {
    ("search_skills", None): "searches",
    ("list_skill_catalog", None): "catalog_lists",
    ("get_skill_content", "body"): "body_reads",
    ("get_skill_content", "attachment"): "attachment_reads",
}


def _record(row):
    if not isinstance(row, dict) or row.get("schema_version") != 2:
        return None
    instance, seq, lost = (row.get(k) for k in ("instance_id", "sequence", "queue_rejections_total"))
    size, duration = row.get("response_bytes"), row.get("duration_ms")
    if not isinstance(instance, str) or not re.fullmatch(r"[0-9a-f]{32}", instance):
        return None
    if type(seq) is not int or type(lost) is not int or not 0 <= lost < seq:
        return None
    if type(size) is not int or size < 0 or type(duration) not in (int, float):
        return None
    if not 0 <= duration <= 1e15 or not math.isfinite(duration):
        return None
    tool, op = row.get("tool"), row.get("operation")
    if not isinstance(tool, str) or (op is not None and not isinstance(op, str)):
        return None
    # Unknown calls still occupy sequence slots, but are not catalog operations.
    return (instance, seq), (OPERATIONS.get((tool, op)), lost, size, duration)


def summarize(rows):
    entries, conflicts = {}, set()
    invalid = 0
    for row in rows:
        record = _record(row)
        if record is None:
            invalid += 1
            continue
        key, payload = record
        if key in entries and entries[key] != payload:
            conflicts.add(key)
        else:
            entries[key] = payload

    observed = dict.fromkeys(OPERATIONS.values(), 0)
    observed.update(response_bytes=0, duration_ms=0.0)
    instances = {}
    for (instance, seq), (operation, lost, size, duration) in entries.items():
        if (instance, seq) in conflicts:
            continue
        state = instances.setdefault(instance, [0, 0, 0])
        state[0] = max(state[0], seq)
        state[1] += 1
        state[2] = max(state[2], lost)
        if operation is not None:
            observed[operation] += 1
            observed["response_bytes"] += size
            observed["duration_ms"] += duration
    observed["duration_ms"] = round(observed["duration_ms"], 3)
    return {"observed": observed, "token_usage": None,
            "quality": {"instances": len(instances), "invalid_records": invalid,
                        "conflicting_events": len(conflicts),
                        "missing_sequence_observed": sum(hi - count for hi, count, _ in instances.values()),
                        "queue_rejections_observed": sum(lost for _, _, lost in instances.values()),
                        "complete": None}}


def read_jsonl(stream):
    for line in stream:
        try:
            yield json.loads(line)
        except (ValueError, RecursionError):
            yield None
