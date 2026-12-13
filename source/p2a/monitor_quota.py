"""Explicit Codex quota read. No account identifiers, credits, or credential access."""
from datetime import datetime, timezone
import json
from pathlib import Path
import queue
import subprocess
import tempfile
from threading import Thread
import time

from p2a import __version__


class QuotaUnavailable(ValueError):
    pass


def project(result, *, now=None):
    if not isinstance(result, dict):
        raise QuotaUnavailable("No Codex quota result")
    now = time.time() if now is None else now
    buckets = result.get("rateLimitsByLimitId")
    if buckets is not None:
        bucket = buckets.get("codex") if isinstance(buckets, dict) else None
        allowed_id = (None, "codex")
    else:
        bucket = result.get("rateLimits")
        allowed_id = ("codex",)
    if not isinstance(bucket, dict) or bucket.get("limitId") not in allowed_id:
        raise QuotaUnavailable("No explicit Codex quota bucket")
    windows = {}
    for key in ("primary", "secondary"):
        window = bucket.get(key)
        if not isinstance(window, dict):
            continue
        used, duration, reset = (window.get(k) for k in
                                 ("usedPercent", "windowDurationMins", "resetsAt"))
        if type(duration) is not int or duration <= 0:
            continue
        if duration in windows:
            raise QuotaUnavailable("Ambiguous quota windows")
        windows[duration] = None
        if type(used) is int and 0 <= used <= 100 and type(reset) is int and now < reset <= 253402300799:
            windows[duration] = {"used_percent": used, "remaining_percent": 100-used,
                                 "duration_minutes": duration,
                                 "reset_at": datetime.fromtimestamp(reset, timezone.utc).isoformat()}
    values = [item for _, item in sorted(windows.items()) if item is not None]
    if not values:
        raise QuotaUnavailable("No usable Codex quota window")
    return {"source": "account_rate_limits_read", "status": "observed",
            "observed_at": datetime.fromtimestamp(now, timezone.utc).isoformat(), "windows": values}


def read_rpc(command, *, timeout=10, now=None):
    """Transport injectable for tests; CLI only accepts an explicit Codex executable."""
    deadline = time.monotonic() + timeout
    pending = queue.Queue(maxsize=64)
    with tempfile.TemporaryDirectory(prefix="p2a-quota-") as working:
        try:
            process = subprocess.Popen(command, cwd=working, stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            raise QuotaUnavailable("Could not start Codex app-server") from None

        def pump():
            try:
                for _ in range(64):
                    line = process.stdout.readline(262145)
                    if not line or len(line) > 262144 or not line.endswith(b"\n"):
                        break
                    pending.put_nowait(line)
            except (OSError, ValueError, queue.Full):
                pass
            finally:
                try:
                    pending.put_nowait(None)
                except queue.Full:
                    pass

        reader = Thread(target=pump, daemon=True)
        reader.start()

        def send(value):
            process.stdin.write(json.dumps(value, separators=(",", ":")).encode("ascii") + b"\n")
            process.stdin.flush()

        def receive(request_id):
            while time.monotonic() < deadline:
                raw = pending.get(timeout=max(0, deadline-time.monotonic()))
                if raw is None:
                    break
                row = json.loads(raw)
                if not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] != request_id:
                    continue
                if "error" in row or not isinstance(row.get("result"), dict):
                    break
                return row["result"]
            raise QuotaUnavailable("Codex app-server did not return a usable response")

        try:
            send({"id": 1, "method": "initialize",
                  "params": {"clientInfo": {"name": "p2a-monitor", "version": __version__}}})
            receive(1)
            send({"method": "initialized"})
            send({"id": 2, "method": "account/rateLimits/read"})
            return project(receive(2), now=now)
        except (OSError, queue.Empty, ValueError, RecursionError):
            raise QuotaUnavailable("Codex quota unavailable") from None
        finally:
            try:
                process.stdin.close()
            except OSError:
                pass
            try:
                process.wait(timeout=0.3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=1)
            reader.join(timeout=0.3)
            process.stdout.close()


def read_codex(executable):
    path = Path(executable)
    if not path.is_absolute() or not path.is_file() or path.name.lower() not in ("codex", "codex.exe"):
        raise QuotaUnavailable("Select an absolute path to a trusted Codex executable")
    return read_rpc([str(path), "app-server", "--listen", "stdio://"])
