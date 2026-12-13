"""Conservative historical Token projection for one owner-selected rollout feed.

No directory discovery, file following, quota calls, or saved raw rows.
"""
import copy
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile


METRICS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens",
           "output_tokens", "reasoning_output_tokens", "total_tokens")
APP_ID = 0x50324138
MAX_LINE = 262144
MAX_BATCH = 100000
STREAM = re.compile(r"[A-Za-z0-9_-]{1,64}")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,79}")
HISTORY_TABLES = {("table", "monitor_history"), ("table", "monitor_samples")}


def _count(value):
    return value if type(value) is int and 0 <= value <= (1 << 63)-1 else None


def _usage(value):
    if not isinstance(value, dict):
        return None
    result = {key: _count(value.get(key)) for key in METRICS}
    if result["total_tokens"] is None:
        return None
    inp, cached = result["input_tokens"], result["cached_input_tokens"]
    if inp is None or (cached is not None and cached > inp):
        result["cached_input_tokens"] = None
    return result


def _blank(origin):
    return {"origin": origin, "ordinal": -1, "current": None, "anchor": None,
            "interval": dict.fromkeys(METRICS), "advanced": False,
            "unsafe": False, "last_kind": None, "compactions": 0, "requests": 0}


def _delta(old, new):
    return {k: new[k] - old[k] if new[k] is not None and old[k] is not None else None
            for k in METRICS}


def _sample_time(value):
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is not None:
            return parsed.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        pass
    return None


def fold(rows, *, origin, prior=None, samples=None):
    if origin not in ("root", "child", "unknown") or (prior and origin != prior["origin"]):
        raise ValueError("The same stream must keep its origin")
    state = copy.deepcopy(prior) if prior else _blank(origin)
    malformed = 0
    for index, row in enumerate(rows):
        if index >= MAX_BATCH:
            raise ValueError("Batch limit exceeded; submit smaller bounded batches")
        if not isinstance(row, dict):
            malformed += 1
            continue
        p = row.get("payload")
        p = p if isinstance(p, dict) else {}
        message = p.get("type") if row.get("type") == "event_msg" else None
        compact = row.get("type") == "compacted"
        compact_notice = message == "context_compacted"
        model_event = row.get("type") in ("turn_context", "monitor_window") or message == "thread_settings_applied"
        if not compact and not compact_notice and not model_event and message not in ("token_count", "task_started", "turn_started"):
            continue
        ordinal = _count(row.get("ordinal"))
        info = p.get("info")
        if ordinal is None:
            malformed += 1
            continue
        if ordinal < state["ordinal"]:
            continue
        if model_event or compact_notice or message in ("task_started", "turn_started"):
            if ordinal > state.get("settings_ordinal", -1) and ordinal > state["ordinal"]:
                state["settings_ordinal"] = ordinal
                if compact_notice:
                    state["context"] = None
                if model_event and row.get("type") != "monitor_window":
                    model = p.get("model")
                    model = model if isinstance(model, str) and MODEL.fullmatch(model) else None
                    if model != state.get("model"):
                        state["model_changed"] = True
                    state["model"] = model
                window = _count(p.get("model_context_window"))
                context = state.get("context") or {}
                if window and context.get("window_tokens") != window:
                    state["context"] = None
                    state["pending_window"] = window
            continue
        if compact:
            if ordinal == state["ordinal"]:
                if state.get("last_kind") != "compacted":
                    state["unsafe"] = True
                continue
            state["compactions"] += 1
            state["ordinal"] = ordinal
            state["last_kind"] = "compacted"
            state["context"] = None
            continue
        if info is None:
            # Quota-only events may carry no token info.
            continue
        total = _usage(info.get("total_token_usage")) if isinstance(info, dict) else None
        if total is None:
            malformed += 1
            continue
        if ordinal == state["ordinal"]:
            if state.get("last_kind") != "token_count" or total != state["current"]:
                state["unsafe"] = True
            continue
        state["ordinal"] = ordinal
        state["last_kind"] = "token_count"
        old = state["current"]
        state["current"] = total
        at = _sample_time(row.get("timestamp"))
        state["sampled_at"] = at
        last = _usage(info.get("last_token_usage"))
        window = _count(info.get("model_context_window"))
        state["context"] = None
        if last and window and state.get("pending_window") in (None, window):
            state["context"] = {"used_tokens": last["total_tokens"], "window_tokens": window,
                                "sampled_at": at, "estimated": (
                                    True if last["input_tokens"] == 0 else None)}
            state["pending_window"] = None
        model = None if state.pop("model_changed", False) else state.get("model")
        if old is None:
            state["anchor"] = total
            continue
        diff = _delta(old, total)
        if any(v is not None and v < 0 for v in diff.values()):
            # Never treat a reset, fork or mismatched segment as new work.
            state["unsafe"] = True
        if state["unsafe"] or diff["total_tokens"] == 0:
            continue
        first = not state["advanced"]
        for key, change in diff.items():
            item = state["interval"][key]
            state["interval"][key] = (change if first else item + change
                                      if item is not None and change is not None else None)
        state["advanced"] = True
        comparable = ("input_tokens", "output_tokens", "total_tokens")
        if (last is not None and last["input_tokens"] and all(diff[k] is not None and diff[k] == last[k]
                                     for k in comparable)):
            state["requests"] += 1
            includes_reasoning = info.get("last_usage_includes_reasoning")
            state["last_request"] = last | {"sampled_at": at, "includes_reasoning": (
                includes_reasoning if type(includes_reasoning) is bool else None)}
        if samples is not None:
            samples.append((ordinal, at[:10] if at else None, model, json.dumps(diff, separators=(",", ":"))))

    return state, _report(state, malformed)


def _report(state, malformed=0):
    interval = dict(state["interval"])
    _derived(interval)
    return {"origin": state["origin"], "observed_cumulative": state["current"],
            "interval": interval, "attributable_total_tokens": None,
            "compactions_observed": state["compactions"],
            "confirmed_request_samples": state["requests"],
            "quality": {"counter_discontinuity": state["unsafe"],
                        "invalid_records_in_batch": malformed,
                        "complete": None, "fork_attribution": None}}


def _derived(interval):
    a, b = interval["input_tokens"], interval["cached_input_tokens"]
    if a is None or b is None or b > a:
        interval["cached_input_tokens"] = None
        interval["uncached_input_tokens"] = None
    else:
        interval["uncached_input_tokens"] = a-b
    interval["cache_hit_percent"] = 100 * b / a if a and b is not None and b <= a else None


def jsonl(stream):
    while line := stream.readline(MAX_LINE+1):
        if len(line) > MAX_LINE:
            while line and not line.endswith("\n"):
                line = stream.readline(MAX_LINE+1)
            yield None
        elif not line.endswith("\n"):
            # The producer must retry a final incomplete line, not advance past it.
            break
        else:
            try:
                yield json.loads(line)
            except (ValueError, RecursionError):
                yield None


@contextmanager
def _destination(path):
    path = Path(path)
    path.parent.resolve(strict=True)
    if path.is_symlink():
        raise ValueError("History database must not be a symbolic link")
    if path.exists():
        readonly = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)
        try:
            if readonly.execute("PRAGMA application_id").fetchone()[0] != APP_ID:
                raise ValueError("Not a P2A monitoring history store")
        finally:
            readonly.close()
        yield path, False
        return
    # Publish a committed file without ever replacing a pre-existing destination.
    with tempfile.TemporaryDirectory(prefix=".p2a-history-", dir=path.parent) as temporary:
        staged = Path(temporary, "history.sqlite3")
        yield staged, True
        if os.name == "nt":
            os.rename(staged, path)  # Windows rename fails if the destination already exists.
        else:
            os.link(staged, path)


def ingest(path, stream_id, origin, rows, *, feed_reader=None):
    """Save a checkpoint only in a dedicated history DB, never the catalog DB."""
    if not isinstance(stream_id, str) or not STREAM.fullmatch(stream_id):
        raise ValueError("Use an opaque local stream alias")
    with _destination(path) as (destination, created):
        return _ingest(destination, created, stream_id, origin, rows, feed_reader)


def _ingest(path, created, stream_id, origin, rows, feed_reader):
    db = sqlite3.connect(path.absolute().as_uri() + ("?mode=rwc" if created else "?mode=rw"), uri=True)
    try:
        db.execute("BEGIN IMMEDIATE")
        app_id = db.execute("PRAGMA application_id").fetchone()[0]
        objects = set(db.execute("SELECT type,name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"))
        if created and app_id == 0 and not objects:
            db.execute(f"PRAGMA application_id = {APP_ID}")
            db.execute("CREATE TABLE monitor_history (stream TEXT PRIMARY KEY, state TEXT NOT NULL)")
        elif app_id != APP_ID or objects not in (HISTORY_TABLES, {("table", "monitor_history")},
                                                 HISTORY_TABLES | {("table", "plugin_events")}):
            raise ValueError("Not a P2A monitoring history store")
        db.execute("CREATE TABLE IF NOT EXISTS monitor_samples (stream TEXT NOT NULL, ordinal INTEGER NOT NULL,"
                   " day TEXT, model TEXT, delta TEXT NOT NULL, PRIMARY KEY(stream,ordinal))")
        saved = db.execute("SELECT state FROM monitor_history WHERE stream=?", (stream_id,)).fetchone()
        prior = json.loads(saved[0]) if saved else None
        checkpoint = {}
        if feed_reader is not None:
            if prior and "feed" not in prior:
                raise ValueError("Use a new alias for this feed")
            rows = feed_reader((prior or {}).get("feed"), checkpoint)
        elif prior and "feed" in prior:
            raise ValueError("Use the original feed for this alias")
        samples = []
        state, report = fold(rows, origin=origin, prior=prior, samples=samples)
        if checkpoint:
            state["feed"] = checkpoint
        state["invalid_records"] = state.get("invalid_records", 0) + report["quality"]["invalid_records_in_batch"]
        db.executemany("INSERT INTO monitor_samples VALUES (?,?,?,?,?)",
                       ((stream_id, *row) for row in samples))
        if prior != state:
            db.execute("INSERT INTO monitor_history VALUES (?,?) ON CONFLICT(stream) DO UPDATE SET state=excluded.state",
                       (stream_id, json.dumps(state, separators=(",", ":"))))
        db.commit()
        return report
    finally:
        db.close()
