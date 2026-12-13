"""Read-only statistics for one owner-selected monitoring stream."""
from datetime import date
import json
from pathlib import Path
import re
import sqlite3

from p2a.monitor_history import APP_ID, METRICS, MODEL, STREAM, _count, _derived, _report, _sample_time


def _day(value):
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("Expected a UTC date in YYYY-MM-DD format")
    return date.fromisoformat(value).isoformat()


def _group(groups, identifier, sample):
    previous = groups.setdefault(identifier, {})
    for key in METRICS:
        amount = _count(sample.get(key))
        if key not in previous:
            previous[key] = amount
        elif previous[key] is None or amount is None:
            previous[key] = None
        else:
            previous[key] += amount


def _metrics(values):
    result = {key: _count((values or {}).get(key)) for key in METRICS}
    _derived(result)
    return result


def query(path, stream, *, start=None, end=None, detail=True):
    """Filter observed deltas by UTC date. Context and cumulative remain latest snapshots."""
    if not isinstance(stream, str) or not STREAM.fullmatch(stream):
        raise ValueError("Invalid local stream alias")
    start, end = _day(start), _day(end)
    if start is not None and end is not None and start >= end:
        raise ValueError("Expected start to precede the exclusive end")
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("Monitoring store unavailable")
    db = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.1)
    try:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA application_id").fetchone()[0] != APP_ID:
            raise ValueError("Not a monitoring store")
        saved = db.execute("SELECT state FROM monitor_history WHERE stream=?", (stream,)).fetchone()
        if saved is None:
            return None
        state = json.loads(saved[0])
        report = _report(state)
        context = state.get("context") or {}
        used, window = _count(context.get("used_tokens")), _count(context.get("window_tokens"))
        displayed = {"used_tokens": used, "window_tokens": window,
                     "used_percent": 100 * used / window if used is not None and window else None,
                     "sampled_at": _sample_time(context.get("sampled_at")),
                     "estimated": True if context.get("estimated") is True else None,
                     "pending_window_tokens": _count(state.get("pending_window"))}
        has_timeline = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='monitor_samples'").fetchone()
        bounds = [("day >= ?", start), ("day < ?", end)]
        clause = "".join(" AND " + predicate for predicate, value in bounds if value is not None)
        params = (stream, *(value for _, value in bounds if value is not None))
        totals, days, models = {}, {}, {}
        count = 0
        if has_timeline and (detail or start or end):
            for day, model, value in db.execute("SELECT day,model,delta FROM monitor_samples WHERE stream=?" + clause, params):
                sample = json.loads(value)
                if start or end:
                    _group(totals, "selected", sample)
                if detail and _day(day) is not None:
                    _group(days, day, sample)
                if detail:
                    _group(models, model if isinstance(model, str) and MODEL.fullmatch(model) else None, sample)
                count += 1
        quality = {"counter_discontinuity": state.get("unsafe") is True,
                   "invalid_records_observed": _count(state.get("invalid_records")),
                   "complete": None, "fork_attribution": None,
                   "capture_status": "observed" if state["current"] else "no_token_samples",
                   "timeline_available": bool(has_timeline), "host_session_link": None,
                   "source": ("codex_rollout" if state.get("feed", {}).get("kind") == "codex_rollout" else
                              "context_monitor_feed" if "feed" in state else "explicit_history")}
        last = state.get("last_request")
        result = {"origin": state["origin"] if state["origin"] in ("root", "child", "unknown") else "unknown",
                           "stream": stream, "quality": quality,
                           "attributable_total_tokens": None,
                           "compactions_observed": _count(state.get("compactions")),
                           "confirmed_request_samples": _count(state.get("requests")),
                           "observed_cumulative": _metrics(state["current"]) if state["current"] else None,
                           "cumulative_sampled_at": _sample_time(state.get("sampled_at")),
                           "last_request": (_metrics(last) | {
                               "sampled_at": _sample_time(last.get("sampled_at")),
                               "includes_reasoning": (last["includes_reasoning"] if type(last.get("includes_reasoning")) is bool else None)
                           }) if last else None,
                           "context": displayed,
                           "interval": _metrics(totals.get("selected")) if start or end else _metrics(report["interval"]),
                           "range": {"start_utc": start, "end_utc_exclusive": end,
                                     "basis": "delta_observation_date", "cumulative_and_context": "latest_observed"}}
        if detail:
            ordered_models = sorted(models, key=lambda k: (k is None, k or ""))
            result.update(samples_observed=count,
                          trend=[{"date": key, **_metrics(days[key])} for key in sorted(days)[-31:]],
                          models=[{"model": key, **_metrics(models[key])} for key in ordered_models[:16]],
                          trend_truncated=len(days) > 31, models_truncated=len(models) > 16)
        return result
    except (AttributeError, KeyError, TypeError, RecursionError):
        raise ValueError("Invalid monitoring store") from None
    finally:
        db.close()


def aggregate(path, streams, *, start=None, end=None):
    """Sum observed intervals for independently identified, explicitly authorized roots."""
    start, end = _day(start), _day(end)
    if start is not None and end is not None and start >= end:
        raise ValueError("Expected start to precede the exclusive end")
    pools, included, excluded = {}, 0, 0
    for alias in dict.fromkeys(streams):
        observed = query(path, alias, start=start, end=end, detail=False)
        if (observed is None or observed["origin"] != "root" or
                observed["quality"]["source"] != "codex_rollout" or observed["quality"]["counter_discontinuity"]):
            excluded += 1
            continue
        included += 1
        _group(pools, "root", observed["interval"])
    return {"scope": "authorized_observed_root_intervals", "included_streams": included,
            "excluded_streams": excluded, "interval": _metrics(pools.get("root")),
            "observed_cumulative": None, "context": None,
            "range": {"start_utc": start, "end_utc_exclusive": end, "basis": "delta_observation_date"},
            "quality": {"complete": None, "parent_child_attribution": None}}
