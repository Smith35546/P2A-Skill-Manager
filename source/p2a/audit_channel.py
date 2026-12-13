"""Bounded I/O process: no filesystem writes or terminal output on the kill path."""
from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

from p2a.contracts import DEFAULT, canonical, Rejected
from p2a.audit import publication_paths, rename_exclusive
from p2a.winjob import Job, wait_exited

IO_TIMEOUT = 0.5
HELPER_STOP_TIMEOUT = 1.0


class AuditUnavailable(OSError):
    pass


class HelperCleanupError(AuditUnavailable):
    def __init__(self, steps):
        super().__init__('audit_helper_shutdown_failed')
        self.steps = tuple(steps)


class CommitUncertain(AuditUnavailable):
    """No destructive recovery after an indeterminate final filesystem operation."""


class AuditChannel:
    def __init__(self, root, run_id, trace=False, fault=None, recovery=False):
        self.count, self.tail = 0, '0' * 64
        self.removed = {'logs': 0, 'evidence': 0}
        self.process = self.job = self.reader = None
        self.failed = False
        self.closed = False
        self.cleanup_errors = []
        self.reader_close_failed = False
        self.root, self.id = str(root), run_id
        self.recovery = recovery
        self.inbox = queue.Queue(maxsize=1)
        try:
            self.job = Job(DEFAULT)
            self.process = subprocess.Popen(
                [sys.executable, '-X', 'utf8', '-I', '-S', str(Path(__file__).with_name('audit_worker.py'))],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, close_fds=True, bufsize=0,
                stderr=subprocess.PIPE if fault and fault.get('mode') == 'stderr_block' else None,
                creationflags=subprocess.CREATE_NO_WINDOW)
            self.job.assign(self.process.pid)
            self.reader = threading.Thread(target=self._read, daemon=True, name='p2a-audit-reader-'+run_id)
            self.reader.start()
            self._call({'op': 'init', 'root': self.root, 'experiment_id': self.id,
                        'trace': trace, 'fault': fault, 'recovery': recovery})
        except BaseException:
            self.close()
            raise

    def _read(self):
        # At most one request is outstanding. Killing the helper closes this pipe.
        try:
            while True:
                line = self.process.stdout.readline(8194)
                if not line:
                    self.inbox.put_nowait({'ok': False})
                    return
                if len(line) > 8193:
                    self.inbox.put_nowait({'ok': False})
                    return
                self.inbox.put_nowait(json.loads(line))
        except (OSError, ValueError, queue.Full):
            try:
                self.inbox.put_nowait({'ok': False})
            except queue.Full:
                pass
        finally:
            # The reader owns stdout. Closing it from a different thread while
            # readline holds its buffer lock can block that thread indefinitely.
            try:
                self.process.stdout.close()
            except Exception:
                self.reader_close_failed = True

    def _call(self, message):
        if self.failed or self.closed:
            raise AuditUnavailable('audit_unavailable')
        try:
            data = (canonical(message) + '\n').encode('ascii')
            if len(data) > 3500:
                raise AuditUnavailable('audit_message_too_large')
            # Single outstanding message < pipe capacity; helper is reading before init ACK.
            if self.process.stdin.write(data) != len(data):
                raise AuditUnavailable('short_audit_write')
            self.process.stdin.flush()
            reply = self.inbox.get(timeout=IO_TIMEOUT)
            if not reply.get('ok'):
                raise AuditUnavailable('audit_unavailable')
            self.count, self.tail = reply.get('count', self.count), reply.get('tail', self.tail)
            self.removed = reply.get('removed', self.removed)
            return reply
        except (OSError, ValueError, queue.Empty):
            self.failed = True
            raise AuditUnavailable('audit_unavailable') from None

    def append(self, kind, details):
        self._call({'op': 'append', 'kind': kind, 'details': details})

    def finish(self, summary):
        self._call({'op': 'finish', 'summary': summary})

    def close(self):
        if self.closed:
            if self.cleanup_errors:
                raise HelperCleanupError(self.cleanup_errors)
            return
        self.closed = True
        deadline = time.monotonic() + HELPER_STOP_TIMEOUT
        # Reserve half the same budget for KILL_ON_JOB_CLOSE and the native
        # process signal. Pipe EOF can precede that signal on Windows.
        direct_deadline = deadline - HELPER_STOP_TIMEOUT / 2

        def remaining():
            return max(0., deadline - time.monotonic())

        def attempt(name, operation):
            try:
                return operation()
            except Exception:
                self.cleanup_errors.append(name)
                return None

        job, proc = self.job, self.process
        if job:
            attempt('job_terminate', job.terminate)
        if proc:
            attempt('process_kill', proc.kill)
            attempt('process_wait', lambda: proc.wait(timeout=max(0., direct_deadline-time.monotonic())))
        if job:
            active = attempt('job_query', job.active)
            while active and time.monotonic() < direct_deadline:
                time.sleep(min(.01, max(0., direct_deadline-time.monotonic())))
                active = attempt('job_query', job.active)
            if active != 0:
                self.cleanup_errors.append('job_empty_unconfirmed')
            attempt('job_close', job.close)
            if job.handle:  # Job.close clears this only after successful CloseHandle.
                attempt('job_close_retry', job.close)
        if proc:
            signalled = attempt('process_signal', lambda: wait_exited(proc, remaining()))
            if not signalled:
                self.cleanup_errors.append('process_exit_unconfirmed')
        if self.reader and self.reader.ident is not None:
            attempt('reader_join', lambda: self.reader.join(timeout=remaining()))
            if self.reader.is_alive():
                self.cleanup_errors.append('reader_alive')
            elif self.reader_close_failed:
                self.cleanup_errors.append('stdout_close')
        if proc:
            for name in ('stdin', 'stdout', 'stderr'):
                stream = getattr(proc, name)
                if stream is None or stream.closed:
                    continue
                if name == 'stdout' and self.reader and self.reader.is_alive():
                    continue
                attempt(name + '_close', stream.close)
                if not stream.closed:
                    attempt(name + '_close_retry', stream.close)
            if signalled:
                # Cache the exit code before releasing CPython's owned handle.
                if attempt('process_poll', proc.poll) is not None:
                    attempt('process_handle_close', proc._handle.Close)
        if self.cleanup_errors:
            raise HelperCleanupError(self.cleanup_errors)


def publish_completed(root, run_id, fault=None, *, expected_tail):
    """Only the Supervisor can expose a fully prepared result."""
    prepared, final = publication_paths(root, run_id)
    channel = AuditChannel(root, run_id, fault=fault, recovery=True)
    try:
        receipt = channel._call({'op': 'publish'})
        if (receipt.get('ok') is not True or receipt.get('prepared_id') != run_id
                or receipt.get('prepared_tail') != expected_tail):
            raise AuditUnavailable('invalid_preparation_receipt')
        # Do not kill a publisher and then interpret its exit as a natural one.
        if not wait_exited(channel.process, HELPER_STOP_TIMEOUT) or channel.process.poll() != 0:
            raise AuditUnavailable('publisher_exit_unconfirmed')
    finally:
        channel.close()
    # One local metadata operation after all required cleanup. No retry, no replace.
    try:
        rename_exclusive(prepared, final)
    except FileExistsError:
        raise
    except OSError as exc:
        raise CommitUncertain('publication_commit_unknown') from exc


def persist_incomplete(root, run_id, summary, diagnostic=None):
    """Best effort, bounded; failure is never represented as a successful experiment."""
    channel = None
    saved = False
    try:
        channel = AuditChannel(root, run_id, recovery=True)
        channel._call({'op': 'finish', 'summary': summary, 'diagnostic': diagnostic or {}})
        saved = True
    except OSError:
        saved = False
    finally:
        if channel:
            try:
                channel.close()
            except OSError:
                saved = False
    return saved
