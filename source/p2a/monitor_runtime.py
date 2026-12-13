"""Manage one local Context Monitor reader and the authorized P2A projection."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from queue import Empty, Queue
import shutil
import sqlite3
import subprocess
import sys
from threading import Thread
import time
from uuid import UUID, uuid4

from p2a.monitor_history import APP_ID, STREAM, ingest


PROJECT = Path(__file__).resolve().parents[1]
DEFAULT_DIR = Path.home() / ("AppData/Local/P2A-monitor" if os.name == "nt" else ".local/state/P2A-monitor")
IDENTITY = "p2a-monitor-v1"


def now():
    return datetime.now(timezone.utc).isoformat()


def read(path):
    with path.open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("Unexpected local monitoring state size")
    return json.loads(raw)


def write(path, value):
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temp.open("x", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def parse_session(value):
    alias, separator, thread = value.partition("=")
    if not separator or not STREAM.fullmatch(alias):
        raise ValueError("Expected alias=UUID")
    return alias, str(UUID(thread))


def config(directory):
    settings = read(directory / "settings.json")
    if settings.get("application") != IDENTITY:
        raise ValueError("Not a P2A monitoring directory")
    return settings


@contextmanager
def try_lock(directory):
    target = directory / "worker.lock"
    if target.is_symlink():
        raise ValueError("Unexpected monitoring lock")
    with target.open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            obtain = lambda: msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            release = lambda: msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            obtain = lambda: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            release = lambda: fcntl.flock(lock, fcntl.LOCK_UN)
        try:
            obtain()
        except (PermissionError, BlockingIOError, OSError) as exc:
            if exc.errno not in (11, 13, 35, 36):
                raise
            yield False
            return
        try:
            yield True
        finally:
            lock.seek(0)
            release()


def status(directory, *, redact=True):
    try:
        config(directory)
    except FileNotFoundError:
        return {"state": "unconfigured", "last_update": None}
    try:
        current = read(directory / "runtime.json")
    except FileNotFoundError:
        current = {}
    with try_lock(directory) as free:
        state = current.get("state", "stopped")
        if free and state in ("starting", "running"):
            state = "stopped"
    result = current | {"state": state, "last_update": current.get("last_update")}
    if redact:
        for private in ("generation",):
            result.pop(private, None)
    return result


def configure(directory, codex_home, selections, current):
    directory.mkdir(parents=True, exist_ok=True)
    try:
        saved = config(directory)
    except FileNotFoundError:
        if any(directory.iterdir()):
            raise ValueError("Use an empty directory for a new P2A monitor")
        saved = {"application": IDENTITY, "sessions": {},
                 "codex_home": str(Path(os.environ.get("CODEX_HOME") or (Path.home()/".codex")).resolve())}
    if codex_home is not None:
        selected_home = str(codex_home.resolve())
        if saved["sessions"] and saved["codex_home"] != selected_home:
            raise ValueError("Use a separate monitoring directory for a different Codex home")
        saved["codex_home"] = selected_home
    if current:
        uid = os.environ.get("CODEX_THREAD_ID")
        if not uid:
            raise ValueError("Current chat ID unavailable; select a session once")
        selections = [*(selections or ()), f"{current}={uid}"]
    for option in selections or ():
        alias, uid = parse_session(option)
        if alias in saved["sessions"] and saved["sessions"][alias] != uid:
            raise ValueError("An existing alias cannot be rebound")
        if uid in [v for k, v in saved["sessions"].items() if k != alias]:
            raise ValueError("A selected chat may only have one alias")
        saved["sessions"][alias] = uid
    if not 1 <= len(saved["sessions"]) <= 32:
        raise ValueError("Configure between one and 32 authorized sessions")
    with try_lock(directory) as free:
        if not free:
            if codex_home or selections:
                raise ValueError("Stop the monitor before changing its selection")
            return saved
        previous = directory / "settings.json"
        if not previous.exists() or read(previous) != saved:
            write(previous, saved)
    return saved


class AdapterUnavailable(RuntimeError):
    pass


class Collector:
    """One long-lived PowerShell adapter using the existing rollout reader."""
    def __init__(self, home):
        pwsh = shutil.which("pwsh")
        shell = [pwsh, "-NoProfile"] if pwsh else [shutil.which("powershell.exe"), "-NoProfile",
                                                   "-ExecutionPolicy", "Bypass"]
        if not shell[0]:
            raise ValueError("PowerShell is required for the existing Context Monitor")
        execution = shell + ["-File", str(PROJECT/"monitor/CodexContextMonitor.ps1"), "-P2AStdio", "-CodexHome", home]
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self.child = subprocess.Popen(execution, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, creationflags=flags)
        self.lines = Queue()
        self.thread = Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self):
        while line := self.child.stdout.readline(16_000_000):
            self.lines.put(line)
            if not line.endswith(b"\n"):
                break
        self.lines.put(None)

    def poll(self, uid, cursor):
        self.child.stdin.write((json.dumps({"id": uid, "cursor": cursor}) + "\n").encode("ascii"))
        self.child.stdin.flush()
        line = self.lines.get(timeout=8)
        if line is None:
            raise AdapterUnavailable("Context Monitor adapter exited")
        return json.loads(line)

    def close(self):
        self.child.stdin.close()
        try:
            self.child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.child.terminate()
            self.child.wait(timeout=4)
        self.thread.join(timeout=2)
        self.child.stdout.close()


def checkpoint(path, alias):
    if not path.exists():
        return None
    with closing(sqlite3.connect(path.absolute().as_uri()+"?mode=ro", uri=True, timeout=0.2)) as db:
        if db.execute("PRAGMA application_id").fetchone()[0] != APP_ID:
            raise ValueError("Not a P2A monitoring database")
        found = db.execute("SELECT state FROM monitor_history WHERE stream=?", (alias,)).fetchone()
    if not found:
        return None
    cursor = json.loads(found[0]).get("feed")
    if not cursor or cursor.get("kind") != "codex_rollout":
        raise ValueError("Alias is already used by another data source")
    return cursor


def collect(collector, db, alias, uid):
    previous = checkpoint(db, alias)
    batch = collector.poll(uid, previous)
    if batch["status"] != "ready" or previous == batch["cursor"]:
        return ("ready" if batch["status"] == "ready" else batch["status"], False)

    def source(cursor, updated):
        if cursor != previous:
            raise ValueError("Another reader changed the checkpoint")
        updated.update(batch["cursor"])
        return (json.loads(row) for row in batch["rows"])
    ingest(db, alias, batch["origin"], None, feed_reader=source)
    return "ready", True


def worker(directory, generation):
    settings = config(directory)
    history = directory / "usage.sqlite3"
    with try_lock(directory) as acquired:
        if not acquired:
            return
        report = {"generation": generation, "state": "starting", "started_at": now(),
                  "last_update": None, "streams": {}}
        try:
            previous = read(directory/"runtime.json")
            report["last_update"] = previous.get("last_update")
            report["streams"] = {alias: {"state": "starting", "checked_at": None,
                                         "last_update": old.get("last_update")}
                                 for alias, old in previous.get("streams", {}).items()
                                 if alias in settings["sessions"]}
        except FileNotFoundError:
            pass
        def stopped():
            try:
                return read(directory/"stop.json").get("generation") == generation
            except FileNotFoundError:
                return False
        adapter = None
        try:
            write(directory/"runtime.json", report)
            adapter = Collector(settings["codex_home"])
            report["state"] = "running"
            write(directory/"runtime.json", report)
            while not stopped():
                for alias, uid in settings["sessions"].items():
                    if stopped():
                        break
                    try:
                        code, changed = collect(adapter, history, alias, uid)
                    except sqlite3.Error:
                        code, changed = "store_unavailable", False
                    except ValueError:
                        code, changed = "checkpoint_unavailable", False
                    checked = now()
                    last = report["streams"].get(alias, {}).get("last_update")
                    report["streams"][alias] = {"state": code, "checked_at": checked,
                                                 "last_update": checked if changed else last}
                    if changed:
                        report["last_update"] = checked
                write(directory/"runtime.json", report)
                for _ in range(10):
                    if stopped():
                        break
                    time.sleep(0.2)
        except (OSError, Empty, ValueError, AdapterUnavailable):
            report["state"] = "unavailable"
        finally:
            try:
                if adapter:
                    adapter.close()
            finally:
                if report["state"] != "unavailable":
                    report["state"] = "stopped"
                write(directory/"runtime.json", report)


def start(directory):
    # Only recover the observed all-NUL status in an owner-configured, idle directory.
    # No changes to the SQLite checkpoint, selected streams or any other malformed file.
    config(directory)
    runtime = directory/"runtime.json"
    with try_lock(directory) as free:
        if free and runtime.is_file() and not runtime.is_symlink() and runtime.stat().st_nlink == 1:
            with runtime.open("rb") as f:
                raw = f.read(65537)
            if 0 < len(raw) <= 65536 and not any(raw):
                runtime.rename(directory/f"runtime-invalid-{uuid4().hex}.bin")
    old = status(directory)
    if old["state"] in ("starting", "running"):
        return old
    generation = uuid4().hex
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    cmd = [sys.executable, "-B", "-X", "utf8", "-I", "-S", str(PROJECT/"main.py"), "monitor", "_worker",
           "--state-dir", str(directory), "--generation", generation]
    child = subprocess.Popen(cmd, cwd=PROJECT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, creationflags=flags, start_new_session=os.name != "nt")
    deadline = time.monotonic()+8
    while time.monotonic() < deadline and child.poll() is None:
        checked = status(directory, redact=False)
        if checked.get("generation") == generation and checked["state"] == "running":
            checked.pop("generation")
            return checked
        time.sleep(0.1)
    checked = status(directory)
    if checked["state"] == "running":  # A concurrent start may have won the worker lock.
        return checked
    raise ValueError("Monitoring worker did not start")


def stop(directory):
    before = status(directory, redact=False)
    if before["state"] in ("running", "starting"):
        write(directory/"stop.json", {"generation": before["generation"]})
        deadline = time.monotonic()+12
        while time.monotonic() < deadline:
            current = status(directory)
            if current["state"] not in ("running", "starting"):
                return current
            time.sleep(0.1)
        raise ValueError("Stop requested; the reader has not stopped")
    return status(directory)


def run_cli(args):
    from p2a.monitor_quota import QuotaUnavailable, read_codex
    from p2a.monitor_usage import aggregate, query
    directory = (args.state_dir or DEFAULT_DIR).resolve()
    action = args.monitor_action
    db = directory/"usage.sqlite3"
    try:
        if action == "start":
            selection = configure(directory, args.codex_home, args.session, args.current)
            report = start(directory)
            if args.panel:
                from p2a.monitor_panel import show
                show(db, next(iter(selection["sessions"])), diagnostics=args.diagnostics_file, state_dir=directory,
                     plugin_store=args.plugin_store, project=args.project)
                return 0
        elif action == "_worker":
            worker(directory, args.generation)
            return 0
        elif action == "stop":
            report = stop(directory)
        elif action == "status":
            report = status(directory)
        elif action == "quota":
            config(directory)
            try:
                report = read_codex(args.codex_exe)
            except QuotaUnavailable:
                report = {"source": "account_rate_limits_read", "status": "unavailable",
                          "attempted_at": now(), "windows": []}
            write(directory/"quota.json", report)
            if report["status"] != "observed":
                print(json.dumps(report, ensure_ascii=False, indent=2))
                return 2
        else:
            options = config(directory)["sessions"]
            if action == "query" and args.aggregate:
                if args.stream is not None:
                    raise ValueError("Choose a single session or the authorized aggregate")
                report = aggregate(db, options, start=args.start, end=args.end)
                print(json.dumps(report, ensure_ascii=False, indent=2))
                return 0
            stream = args.stream or (next(iter(options)) if len(options) == 1 else None)
            if stream not in options:
                raise ValueError("Select an authorized session")
            if action == "panel":
                from p2a.monitor_panel import show
                show(db, stream, start=args.start, end=args.end, diagnostics=args.diagnostics_file,
                     state_dir=directory, plugin_store=args.plugin_store, project=args.project)
                return 0
            report = query(db, stream, start=args.start, end=args.end)
            if report is None:
                raise ValueError("Selected session not observed yet")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, KeyError, sqlite3.Error, ImportError):
        print('{"error":"monitor_unavailable_or_invalid_selection"}', file=sys.stderr)
        return 2
