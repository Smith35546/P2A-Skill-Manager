"""Local measurements of catalog responses. Never allocate a host Token delta."""
from base64 import b64decode
from collections import Counter
from functools import lru_cache
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from queue import Empty, Full, Queue, ShutDown
import sqlite3
import sys
from threading import Thread

from p2a.monitor_diagnostics import DiagnosticStream
from p2a.monitor_history import APP_ID, HISTORY_TABLES
from p2a.monitor_usage import _day


ENCODING = "o200k_base"
COMPONENT = Path(__file__).resolve().parents[1]/"tokenizer"
WRITE_BUSY_SECONDS = 0.25  # SQLite busy handler, background writer only
LOSS_REFRESH_SECONDS = 0.5


@lru_cache(maxsize=1)
def encoder():
    """Use pinned local data only. Never invoke the URL-based registry loader."""
    try:
        data = (COMPONENT/"o200k_base.tiktoken").read_bytes()
        pattern = (COMPONENT/"pattern.txt").read_bytes()
        if (sha256(data).hexdigest() != "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
            or sha256(pattern).hexdigest() != "2d1b8dc11e89af71459b36004f698ab3693f59fd84f63e8ec2b49564ab857420"):
            return None
        sys.path.insert(0, str(COMPONENT))
        try:
            import tiktoken
        finally:
            sys.path.remove(str(COMPONENT))
        if tiktoken.__version__ != "0.12.0":
            return None
        ranks = {b64decode(key):int(value) for key,value in (line.split() for line in data.splitlines())}
        return tiktoken.Encoding(name=ENCODING, pat_str=pattern.decode(),
                                 mergeable_ranks=ranks, special_tokens={})
    except (ImportError, OSError, ValueError, AttributeError, RuntimeError):
        return None


def count_tokens(text):
    enc = encoder()
    return len(enc.encode_ordinary(text)) if enc is not None else None


def scope_key(catalog):
    # Same path after project replacement must not unlock the previous project's statistics.
    parts = [str(catalog.home), catalog._project_key, catalog._project_identity]
    return sha256(json.dumps(parts).encode()).hexdigest()


def mark_gap(path, scope, day, *, instance=None):
    """A busy store cannot record its own gap. Only mark a verified monitoring DB."""
    try:
        with closing(connect(path)):
            pass
        suffix = f"-{instance}" if instance else ""
        marker = path.with_name(f"{path.name}.p2a-gap-{scope}-{day}{suffix}")
        with marker.open("xb"):
            return marker
    except (ValueError, OSError, sqlite3.Error):
        pass  # No usable output channel. Coverage is never reported as complete.


def has_gap(path, scope, start, end):
    prefix = f"{path.name}.p2a-gap-{scope}-"
    for item in path.parent.iterdir():
        if item.name.startswith(prefix):
            day = item.name[len(prefix):][:10]
            if (not start or day >= start) and (not end or day < end):
                return True
    return False


def connect(path, *, writing=False):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("Monitoring store unavailable")
    mode = "rw" if writing else "ro"
    db = sqlite3.connect(path.absolute().as_uri()+"?mode="+mode, uri=True,
                         timeout=WRITE_BUSY_SECONDS if writing else 0.1)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA application_id").fetchone()[0] != APP_ID:
            raise ValueError("Not a P2A monitoring store")
        schema = set(db.execute("SELECT type,name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"))
        if schema not in (HISTORY_TABLES, HISTORY_TABLES | {("table","plugin_events")}):
            raise ValueError("Unexpected monitoring schema")
        if writing and schema == HISTORY_TABLES:
            # Serialize first use. A peer may have created the table while we waited.
            with db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""CREATE TABLE IF NOT EXISTS plugin_events(
                    scope TEXT, day TEXT, instance TEXT, sequence INTEGER, observed_at TEXT,
                    operation TEXT, skill TEXT, status TEXT, response_bytes INTEGER, content_bytes INTEGER,
                    repeated INTEGER, content_tokens INTEGER, wire_tokens INTEGER, encoding TEXT,
                    rejected INTEGER, failed INTEGER,
                    PRIMARY KEY(scope,day,instance,sequence)) WITHOUT ROWID""")
        return db
    except Exception:
        db.close()
        raise


class FrameQueue(Queue):
    """Bound both the number of small events and the total bytes of large replies."""
    def __init__(self):
        super().__init__(maxsize=512)
        self.size = 0

    # Queue calls both hooks under its mutex, including when shutdown drains it.
    def _put(self, item):
        size = len(item[1])
        if self.size + size > 4 * 1024 * 1024:
            raise Full
        self.size += size
        super()._put(item)

    def _get(self):
        item = super()._get()
        self.size -= len(item[1])
        return item


class Recorder(DiagnosticStream):
    """A separate bounded sink keeps a blocked stderr or disk off the response path."""
    def __init__(self, path, scope):
        super().__init__(FrameQueue())
        self.path, self.scope = Path(path), scope
        self.failed = Counter()
        self.rejected = Counter()
        self.accepted = Counter()
        self.processed = Counter()
        self.saved = {}
        self.pending_markers = {}
        self.retry_idle = True

    def submit(self, diagnostic, frame):
        operation = diagnostic.get("operation") or {
            "search_skills":"search", "list_skill_catalog":"catalog"}[diagnostic["tool"]]
        event = {"operation": operation, "skill_id": diagnostic.get("skill_id"),
                 "status": diagnostic.get("status","error"),
                 "time": datetime.now(timezone.utc).isoformat()}
        # Only the in-memory queue sees content. No paths, queries or request IDs in SQLite.
        before = self.rejections
        self.emit(event, lambda row: (row, frame))
        if self.rejections != before:
            self.rejected[event["time"][:10]] += 1
        else:
            self.accepted[event["time"][:10]] += 1

    def pending_losses(self):
        rejected = self.rejected.copy()
        for day in self.failed.keys() | rejected.keys():
            counts = (rejected[day], self.failed[day])
            if self.saved.get(day) != counts:
                yield day, counts

    def save_losses(self, db):
        # Sequence zero is a health record, never a catalog call.
        for day, counts in self.pending_losses():
            with db:
                db.execute("""INSERT OR REPLACE INTO plugin_events
                    (scope,day,instance,sequence,operation,rejected,failed) VALUES(?,?,?,0,'loss',?,?)""",
                    (self.scope,day,self.instance_id,*counts))
            self.saved[day] = counts
            # Only retire a marker this instance created, after the counter committed.
            marker = self.pending_markers.pop(day, None)
            if marker is not None:
                try:
                    marker.unlink()
                except OSError:
                    pass  # A stale marker is safer than claiming complete coverage.

    def flush_losses(self, db):
        if not any(self.pending_losses()):
            return db
        try:
            if db is None:
                db = connect(self.path, writing=True)
            self.save_losses(db)
            self.retry_idle = True
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.retry_idle = getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY
            for day, _ in self.pending_losses():
                if day not in self.pending_markers:
                    marker = mark_gap(self.path, self.scope, day, instance=self.instance_id)
                    if marker is not None:
                        self.pending_markers[day] = marker
        return db

    def drain(self):
        seen = set()
        db = None
        try:
            while True:
                try:
                    batch = [self.queue.get(timeout=LOSS_REFRESH_SECONDS)]
                except Empty:
                    # No request may follow a failed health write or a rejected frame.
                    if self.retry_idle and (self.failed or self.rejected):
                        db = self.flush_losses(db)
                    continue
                except ShutDown:
                    break
                for _ in range(31):
                    try:
                        batch.append(self.queue.get_nowait())
                    except (Empty, ShutDown):
                        break
                try:
                    if db is None:
                        db = connect(self.path, writing=True)
                    records = []
                    new = set()
                    for row, frame in batch:
                        blocks = json.loads(frame).get("result",{}).get("content",())
                        text = "".join(block["text"] for block in blocks if block["type"]=="text")
                        body = text.encode("utf-8")
                        logical = count_tokens(text)
                        wire = count_tokens(frame.decode("utf-8")) if logical is not None else None
                        key = None
                        if row["skill_id"] and row["operation"] in ("body","attachment"):
                            key = row["skill_id"],row["operation"],sha256(body).digest()
                        records.append((
                            self.scope,row["time"][:10],self.instance_id,row["sequence"],row["time"],
                            row["operation"],row["skill_id"],row["status"],len(frame),len(body),
                            int(key in seen or key in new),logical,wire,ENCODING if logical is not None else None,0,0))
                        if key is not None:
                            new.add(key)
                    with db:
                        db.executemany("INSERT INTO plugin_events VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", records)
                    seen.update(new)
                except (ValueError, OSError, sqlite3.Error, KeyError, TypeError, RuntimeError) as exc:
                    if db is None:
                        self.retry_idle = getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY
                    for item, _ in batch:
                        day = item["time"][:10]
                        self.failed[day] += 1
                self.processed.update(item["time"][:10] for item, _ in batch)
                if db is not None and self.queue.empty():
                    db = self.flush_losses(db)
        finally:
            if db is not None or self.retry_idle:
                db = self.flush_losses(db)
            else:
                for day, _ in self.pending_losses():
                    mark_gap(self.path, self.scope, day)
            if db is not None:
                db.close()


@contextmanager
def capture(path, catalog):
    if path is None:
        yield None
        return
    writer = Recorder(path, scope_key(catalog))
    worker = Thread(target=writer.drain, name="p2a-plugin-usage", daemon=True)
    try:
        worker.start()
    except RuntimeError:
        yield None
        return
    try:
        yield writer
    finally:
        writer.queue.shutdown()
        worker.join(timeout=1.5)
        if worker.is_alive():
            # Input is closed. Mark uncertain days without guessing how many rows committed.
            for day in ((writer.accepted - writer.processed.copy()).keys()
                        | writer.rejected.keys() | writer.failed.copy().keys()):
                mark_gap(writer.path, writer.scope, day)


def report(path, catalog, *, start=None, end=None):
    start, end = _day(start), _day(end)
    if start and end and start >= end:
        raise ValueError("Invalid date range")
    visible = {row["skill_id"] for row in catalog._visible_rows("SELECT skill_id FROM visible", ())}
    groups = []
    gap = has_gap(Path(path), scope_key(catalog), start, end)
    rejected = failed = 0
    with closing(connect(path)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='plugin_events'").fetchone():
            return {"calls":0,"groups":[],"content_tokens":None,"wire_tokens":None,
                    "response_bytes":None,"model_input_tokens":None,"subscription_consumption":None,
                    "quality":{"coverage":"partial" if gap else "unobserved","complete":False if gap else None,
                               "write_gap_observed":gap, "queue_rejections":None, "write_failures":None}}
        params = (scope_key(catalog), start or "", end or "9999-12-32")
        rejected, failed = db.execute("""SELECT COALESCE(SUM(rejected),0),COALESCE(SUM(failed),0)
            FROM plugin_events WHERE scope=? AND day>=? AND day<? AND sequence=0""",params).fetchone()
        rows = db.execute("""SELECT day,operation,skill AS skill_id,COUNT(*) calls,
            SUM(response_bytes) response_bytes, SUM(content_bytes) content_bytes,
            SUM(repeated) repeated_reads, SUM(status NOT IN ('ok','empty')) errors,
            SUM(content_tokens IS NULL) uncounted_calls,
            CASE WHEN COUNT(content_tokens)=COUNT(*) THEN SUM(content_tokens) END content_tokens,
            CASE WHEN COUNT(wire_tokens)=COUNT(*) THEN SUM(wire_tokens) END wire_tokens
            FROM plugin_events WHERE scope=? AND day>=? AND day<? AND sequence>0
            GROUP BY day,operation,skill ORDER BY day DESC,operation,skill""",
            params)
        for row in rows:
            if row["operation"] not in ("search","catalog","body","attachment") or not _day(row["day"]):
                raise ValueError("Invalid plugin record")
            if row["skill_id"] is None or row["skill_id"] in visible:
                groups.append(dict(row))
    totals = {key:sum(g[key] for g in groups) for key in
              ("calls","response_bytes","content_bytes","repeated_reads","errors")}
    missing = sum(g["uncounted_calls"] for g in groups)
    partial = bool(gap or missing or rejected or failed)
    for key in ("content_tokens","wire_tokens"):
        totals[key] = sum(g[key] for g in groups) if groups and not missing else None
    return {**totals, "groups":groups, "model_input_tokens":None, "subscription_consumption":None,
            "encoding":ENCODING if totals["calls"] > missing else None,
            "basis":"reference_encoding_only", "tokenizer":"tiktoken 0.12.0",
            "range":{"start_utc":start, "end_utc_exclusive":end}, "host_session_link":None,
            "quality":{"complete":False if partial else None,"uncounted_calls":missing,
                       "coverage":"partial" if partial else "observed" if groups else "unobserved",
                       "write_gap_observed":gap,"queue_rejections":None if gap else rejected,
                       "write_failures":None if gap else failed}}
