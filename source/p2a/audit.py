"""Payload-free, hash-linked audit outside the fixture process.

Same-account administrators can rewrite it: NOT tamper-proof storage.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from p2a.contracts import Rejected, canonical, decode, digest, fields
from p2a.evidence_schema import COMMIT_POLICY, IDENTITY_POLICY, timestamp, validate_summary, validate_events

ID = re.compile(r"[0-9a-f]{32}\Z")
EVENTS = {"experiment_started", "worker_started", "request_received", "request_allowed",
          "request_denied", "lease_revoked", "worker_stopped", "experiment_finalized", "role_bound"}


def now():
    return datetime.now(timezone.utc)


def stamp(value):
    return value.astimezone(timezone.utc).isoformat()


def parse_time(value):
    return timestamp(value)


def checked(path):
    """Reject links/junctions in store paths; no hostile-writer race guarantee."""
    path = Path(os.path.abspath(path))
    for parent in (path, *path.parents):
        if parent.is_symlink() or parent.is_junction():
            raise Rejected("store_link_not_allowed")
    return path


def publication_paths(root, run_id):
    if not ID.fullmatch(run_id):
        raise Rejected('invalid_evidence_path')
    final = checked(Path(root) / 'evidence' / (run_id + '.json'))
    return checked(final.with_suffix('.prepared')), final


def rename_exclusive(source, target):
    # Windows os.rename uses MoveFileEx without MOVEFILE_REPLACE_EXISTING.
    # POSIX rename would replace an existing destination.
    if os.name != 'nt':
        raise OSError('windows_no_replace_rename_required')
    os.rename(source, target)


class Store:
    def __init__(self, root):
        self.root = checked(root)
        self.root.mkdir(parents=True, exist_ok=True)
        for name in ("logs", "evidence", "pending"):
            checked(self.root / name).mkdir(exist_ok=True)
        self.lock = None

    def __enter__(self):
        self.lock = checked(self.root / "store.lock").open("x", encoding="utf-8")
        try:
            self.lock.write(canonical({"pid": os.getpid(), "created_utc": stamp(now())}))
            self.lock.flush()
            os.fsync(self.lock.fileno())
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *_):
        if self.lock:
            self.lock.close()
            self.lock = None
            checked(self.root / "store.lock").unlink()

    def path(self, folder, run_id):
        if not ID.fullmatch(run_id) or folder not in ("logs", "evidence", "pending"):
            raise Rejected("invalid_evidence_path")
        return checked(self.root / folder / (run_id + (".jsonl" if folder == "logs" else ".json")))

    def summary(self, value):
        # Exclusive creation: never overwrite an earlier experiment's evidence.
        target = self.path("evidence", value["experiment_id"])
        with target.open("x", encoding="ascii", newline="\n") as stream:
            stream.write(canonical(value) + "\n")
            stream.flush()
            os.fsync(stream.fileno())


class Audit:
    def __init__(self, store, run_id, clock=now):
        self.id, self.clock = run_id, clock
        self.count, self.tail = 0, "0" * 64
        log = store.path("logs", run_id)
        self.witness = checked(log.with_suffix('.identity'))
        self.bound_roles = False
        self.stream = log.open("x", encoding="ascii", newline="\n")

    def append(self, kind, details):
        if kind not in EVENTS:
            raise Rejected("unknown_audit_event")
        body = {"experiment_id": self.id, "sequence": self.count + 1,
                "utc": (details["summary"]["completed_utc"] if kind == "experiment_finalized"
                        else stamp(self.clock())), "source": "supervisor",
                "kind": kind, "details": details, "previous_hash": self.tail}
        event_hash = digest(body)
        self.stream.write(canonical({**body, "hash": event_hash}) + "\n")
        self.stream.flush()
        os.fsync(self.stream.fileno())  # Persist before letting broker action proceed.
        self.count += 1
        self.tail = event_hash
        if kind == 'experiment_started':
            self.bound_roles = details.get('policy') == IDENTITY_POLICY
        if kind == 'experiment_finalized' and self.bound_roles:
            # Independent write-once local reference for offline CLI checking.
            # This is not a signature or a separate Windows security principal.
            with self.witness.open('x', encoding='ascii') as ref:
                ref.write(self.tail)
                ref.flush()
                os.fsync(ref.fileno())

    def close(self):
        self.stream.close()


def read_chain(path, run_id):
    tail, events = "0" * 64, []
    with checked(path).open("r", encoding="ascii") as stream:
        while True:
            line = stream.readline(16385)
            if not line:
                break
            if len(line) > 16384 or not line.endswith("\n") or len(events) >= 128:
                raise Rejected("invalid_audit_record")
            obj = decode(line)
            fields(obj, {"experiment_id", "sequence", "utc", "source", "kind", "details", "previous_hash", "hash"})
            stored_hash = obj.pop("hash")
            if (type(obj["sequence"]) is not int or obj["experiment_id"] != run_id or obj["sequence"] != len(events) + 1
                    or obj["previous_hash"] != tail or stored_hash != digest(obj)
                    or obj["source"] != "supervisor" or obj["kind"] not in EVENTS):
                raise Rejected("audit_chain_mismatch")
            parse_time(obj["utc"])
            tail = stored_hash
            events.append(obj)
    if not events or events[0]["kind"] != "experiment_started":
        raise Rejected("missing_start_record")
    return events, tail


def verify(root, run_id):
    store = Store(root)
    evidence = store.path("evidence", run_id)
    if not evidence.exists():
        raise Rejected("missing_summary_incomplete_experiment")
    with evidence.open('r', encoding='ascii') as f:
        summary = decode(f.read(8193))
    if type(summary) is dict and type(summary.get('schema_version')) is int and summary['schema_version'] == 1:
        if summary.get('experiment_id') != run_id:
            raise Rejected('summary_identity_mismatch')
        return {'status': 'unverified_legacy_v1', 'experiment_id': run_id,
                'integrity': 'legacy_result_claims_not_bound', 'summary': summary}
    validate_summary(summary)
    if summary["experiment_id"] != run_id:
        raise Rejected("summary_identity_mismatch")
    if store.path('pending', run_id).exists() or not summary['audit_complete']:
        raise Rejected('audit_incomplete_unverified')
    log = store.path("logs", run_id)
    if not log.exists():
        if now() < parse_time(summary["log_expires_utc"]):
            raise Rejected("audit_missing_before_expiry")
        return {"status": "aggregate_only_logs_expired", "experiment_id": run_id,
                "integrity": "full_chain_not_available", "result_verified": False, "summary": summary}
    events, tail = read_chain(log, run_id)
    if (summary["audit_tail"] != tail or summary["audit_events"] != len(events)
            or not summary["worker_tree_empty"] or not summary["audit_complete"]):
        raise Rejected("summary_or_shutdown_mismatch")
    outcome = validate_events(events, summary)
    policy = events[0]['details']['policy']
    witness = checked(log.with_suffix('.identity'))
    if policy == IDENTITY_POLICY or witness.exists():
        if policy != IDENTITY_POLICY or not witness.is_file():
            raise Rejected('identity_witness_missing_or_downgraded')
        with witness.open(encoding='ascii') as ref:
            if ref.read(65) != tail:
                raise Rejected('identity_witness_mismatch')
    if policy == 'mock-host-v1.2':
        return {'status': 'unverified_legacy_publication', 'experiment_id': run_id,
                'publication_status': 'legacy_unconfirmed', 'result_verified': False,
                'integrity': 'local_chain_consistent', 'worker_outcome': outcome, 'summary': summary}
    return {"status": "verified_local_chain", "experiment_id": run_id,
            "publication_status": "confirmed" if policy in (COMMIT_POLICY, IDENTITY_POLICY) else "legacy_unconfirmed",
            "identity_status": "bound_local_sessions" if policy == IDENTITY_POLICY else "legacy_unconfirmed",
            "worker_outcome": outcome,
            "integrity": "detects_corruption_not_privileged_rewrite", "result_verified": True, "summary": summary}


def prune(store, instant=None):
    """Must hold Store lock. Delete only validated, expired UUID files; no recursion."""
    if not store.lock:
        raise Rejected("store_lock_required")
    instant = instant or now()
    removed = {"logs": 0, "evidence": 0}
    for path in sorted((store.root / "logs").glob("*.jsonl")):
        if not ID.fullmatch(path.stem):
            continue
        events, _ = read_chain(path, path.stem)
        if instant >= parse_time(events[0]["utc"]) + timedelta(days=7):
            checked(path.with_suffix('.identity')).unlink(missing_ok=True)
            checked(path).unlink()
            removed["logs"] += 1
    for path in sorted((store.root / "evidence").iterdir()):
        if path.suffix not in ('.json', '.prepared') or not ID.fullmatch(path.stem):
            continue
        summary = json.loads(checked(path).read_text(encoding="ascii"))
        if summary["experiment_id"] != path.stem:
            raise Rejected("summary_identity_mismatch")
        if instant >= parse_time(summary["completed_utc"]) + timedelta(days=30):
            checked(path).unlink()
            removed["evidence"] += 1
    return removed
