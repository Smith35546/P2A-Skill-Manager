"""Strict input contracts: manifests describe fixtures, never executable commands."""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass

MAX_MESSAGE = 8192
SCENARIOS = {"collaboration", "permission_probe", "hang", "worker_crash"}


class Rejected(ValueError):
    pass


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def digest(value):
    return hashlib.sha256(canonical(value).encode("ascii")).hexdigest()


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Rejected("duplicate_json_key")
        result[key] = value
    return result


def decode(data):
    if len(data.encode("utf-8")) > MAX_MESSAGE:
        raise Rejected("message_too_large")
    try:
        return json.loads(data, object_pairs_hook=_pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(Rejected("non_finite_number")))
    except (ValueError, TypeError) as exc:
        raise Rejected("invalid_json") from exc


def fields(obj, expected):
    if type(obj) is not dict or set(obj) != set(expected):
        raise Rejected("unexpected_fields")


def integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise Rejected("integer_out_of_range")
    return value


@dataclass(frozen=True)
class Manifest:
    schema_version: int
    backend: str
    model: str
    scenario: str
    max_seconds: int
    max_requests: int
    memory_mb: int
    process_limit: int
    cpu_percent: int

    @classmethod
    def parse(cls, data):
        fields(data, cls.__dataclass_fields__)
        integer(data["schema_version"], 1, 1)
        if data["backend"] != "trusted_mock_process" or data["model"] != "mock":
            raise Rejected("backend_or_model_not_implemented")
        if type(data["scenario"]) is not str or data["scenario"] not in SCENARIOS:
            raise Rejected("unknown_fixture")
        integer(data["max_seconds"], 1, 60)
        integer(data["max_requests"], 1, 32)
        integer(data["memory_mb"], 64, 512)
        integer(data["process_limit"], 1, 4)
        integer(data["cpu_percent"], 1, 50)
        return cls(**data)

    def to_dict(self):
        return asdict(self)


DEFAULT = Manifest(1, "trusted_mock_process", "mock", "collaboration", 10, 8, 128, 1, 20)


def request(data):
    fields(data, {"experiment_id", "seq", "actor", "op", "payload"})
    integer(data["seq"], 1, 32)
    if data["actor"] not in ("agent", "skill") or type(data["op"]) is not str:
        raise Rejected("invalid_actor_or_operation")
    if type(data["experiment_id"]) is not str or type(data["payload"]) is not dict:
        raise Rejected("invalid_request")
    if len(data["op"]) > 64:
        raise Rejected("invalid_operation")
    return data
