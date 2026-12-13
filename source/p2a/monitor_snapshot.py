"""Allowlisted projection of a user-selected Context Monitor -Once export."""
from datetime import datetime, timezone
import math


def _count(value):
    return value if type(value) is int and 0 <= value <= (1 << 63) - 1 else None


def _time(value):
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        result = datetime.fromisoformat(value)
        return result if result.utcoffset() is not None else None
    except ValueError:
        return None


def _iso(value):
    return value.isoformat() if value is not None else None


def project(row, *, now=None):
    if not isinstance(row, dict):
        raise ValueError("Context Monitor snapshot must be a JSON object")
    current = datetime.now(timezone.utc) if now is None else _time(now)
    if current is None:
        raise ValueError("Expected a timestamp with a time zone")
    session, inp, cached, used, window = (
        _count(row.get(key)) for key in (
            "SessionTotalTokens", "LastInputTokens", "CacheHitTokens",
            "ContextTokens", "WindowTokens"))
    if inp is None or cached is None or cached > inp:
        cached = None
    observed, reset = _time(row.get("QuotaSampleAt")), _time(row.get("QuotaResetAt"))
    remaining = row.get("QuotaRemainingPercent")
    if (type(remaining) not in (int, float) or not 0 <= remaining <= 100
            or not math.isfinite(remaining) or observed is None or reset is None
            or not observed <= current < reset):
        remaining = None
    historical = None
    pending = _count(row.get("PendingWindowTokens"))
    if ("ContextPercent" in row and row["ContextPercent"] is None) or pending:
        historical, used, window = used, None, None
    return {
        "session": {"observed_total_tokens": session, "attributable_total_tokens": None,
                    "input_tokens": None, "output_tokens": None, "reasoning_tokens": None,
                    "cache_write_tokens": None, "parent_child_attribution": None},
        "last_request": {"input_tokens": inp, "cached_input_tokens": cached,
                         "uncached_input_tokens": inp - cached if cached is not None else None,
                         "cache_hit_percent": 100 * cached / inp if cached is not None and inp else None,
                         "sampled_at": _iso(_time(row.get("RequestSampleAt")))},
        "context": {"used_tokens": used, "window_tokens": window,
                    "historical_tokens": historical, "pending_window_tokens": pending,
                    "used_percent": 100 * used / window if used is not None and window else None,
                    "sampled_at": _iso(_time(row.get("ContextSampleAt")))},
        "quota": {"source": "observed_log_snapshot", "remaining_percent": remaining,
                  "sampled_at": _iso(observed), "reset_at": _iso(reset)},
    }
