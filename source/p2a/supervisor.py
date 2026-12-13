"""Control and native process termination never perform audit/terminal I/O."""
from __future__ import annotations
import argparse
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import uuid
from datetime import timedelta
if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from p2a.audit import now, stamp
from p2a.audit_channel import (AuditChannel, AuditUnavailable, CommitUncertain, HelperCleanupError,
                               persist_incomplete, publish_completed)
from p2a.evidence_schema import IDENTITY_POLICY
from p2a.role_broker import RoleBroker, UnknownSender
from p2a.skill_contracts import PROTOCOL_FAILURES
from p2a.contracts import MAX_MESSAGE, Manifest, Rejected, canonical, decode, digest
from p2a.policy import Experiment
from p2a.winjob import Job, Parent, wait_exited

STOP_TIMEOUT = 1.0
WORKER_TERMINATED = 0x503241  # Reserved for this Job; no trusted fixture returns this code.
# IO wait <= .5 s + termination verification <= 1 s + polling/scheduling allowance.
TERMINATION_BOUND = 2.0


def read_messages(stream, inbox, stop):
    try:
        while not stop.is_set():
            line = stream.readline(MAX_MESSAGE + 2)
            item = ('line', line) if line else ('eof', None)
            if len(line) > MAX_MESSAGE + 1 or (line and not line.endswith(b'\n')):
                item = ('invalid', None)
            while not stop.is_set():
                try:
                    inbox.put(item, timeout=.05)
                    break
                except queue.Full:
                    continue
            if item[0] != 'line':
                return
    except OSError:
        try:
            inbox.put_nowait(('invalid', None))
        except queue.Full:
            pass


def stop_worker(job, worker):
    """One bounded verification budget, no logging. Return (empty, clean_shutdown)."""
    until = time.monotonic() + STOP_TIMEOUT
    clean, empty = True, False
    try:
        if job:
            try:
                job.terminate()
            except OSError:
                clean = False
        if worker and worker.poll() is None:
            try:
                worker.kill()
            except OSError:
                clean = False
        if worker:
            try:
                worker.wait(timeout=max(.001, until-time.monotonic()))
                if not wait_exited(worker, max(0, until-time.monotonic())):
                    clean = False
            except (OSError, subprocess.TimeoutExpired):
                clean = False
        while job and job.active() and time.monotonic() < until:
            time.sleep(.01)
        empty = (not job or job.active() == 0) and (not worker or wait_exited(worker, 0))
    except OSError:
        clean = False
    finally:
        if job:
            try:
                job.close()
            except OSError:
                clean, empty = False, False
    return empty, clean and empty


def run(manifest, store_path, parent_pid, trace=False, *, io_fault=None, skill_only=False):
    """Only trusted fixtures. io_fault is a test seam, absent from CLI/manifests."""
    parent = Parent(parent_pid)
    try:
        return _run(manifest, store_path, parent, uuid.uuid4().hex, trace, io_fault, skill_only)
    finally:
        parent.close()


def _run(manifest, root, parent, run_id, trace, io_fault, skill_only):
    began, started = now(), time.monotonic()
    exp = Experiment(run_id, manifest)
    broker = RoleBroker('skill' if skill_only or manifest.scenario == 'permission_probe' else 'agent')
    worker = job = reader = audit = None
    stop, inbox = threading.Event(), queue.Queue(maxsize=8)
    reason, audit_ok, empty = 'initialization_failed', True, False
    worker_outcome, worker_started = 'not_started', False
    cleanup_errors = []
    allowed = denied = 0

    def record(kind, details):
        nonlocal audit_ok
        try:
            audit.append(kind, details)
        except Exception:
            audit_ok = False
            raise AuditUnavailable('audit_unavailable') from None

    try:
        audit = AuditChannel(root, run_id, trace, io_fault)
        record('experiment_started', {'manifest_hash': digest(manifest.to_dict()),
               'policy': IDENTITY_POLICY, 'backend': manifest.backend, 'model': 'mock',
               'supervisor_pid': os.getpid(), 'retention_removed': audit.removed})
        if not parent.alive():
            raise Rejected('controller_lost')
        job = Job(manifest)
        job.termination_code = WORKER_TERMINATED
        env = {k: os.environ[k] for k in ('SystemRoot', 'WINDIR') if k in os.environ}
        worker_outcome = 'start_failed'
        worker = subprocess.Popen([sys.executable, '-I', '-S', str(Path(__file__).with_name('worker.py'))],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  cwd=Path(__file__).parent, env=env, close_fds=True,
                                  creationflags=subprocess.CREATE_NO_WINDOW)
        job.assign(worker.pid)
        worker_outcome = 'unknown'
        record('worker_started', {'pid': worker.pid, 'job_assigned': True, **broker.registration()})
        worker_started, worker_outcome = True, 'unknown'
        exp.start()
        worker.stdin.write((canonical({'experiment_id': run_id, 'scenario': manifest.scenario,
                                       'credential': broker.pipe.credential})+'\n').encode())
        worker.stdin.flush()
        reader = threading.Thread(target=read_messages, args=(worker.stdout, inbox, stop), daemon=True,
                                  name='p2a-worker-reader-'+run_id)
        reader.start()
        while True:
            if not parent.alive():
                raise Rejected('controller_lost')
            exp.alive()
            try:
                kind, line = inbox.get(timeout=.02)
            except queue.Empty:
                continue
            if kind == 'eof':
                worker.wait(timeout=1)
                reason = 'completed' if worker.returncode == 0 else 'worker_failed'
                reason = PROTOCOL_FAILURES.get(worker.returncode, reason)
                break
            if kind != 'line':
                raise Rejected('invalid_worker_protocol')
            message, binding = broker.receive(decode(line.decode('utf-8')))
            known = {'model.infer', 'skill.add', 'artifact.put', 'file.read', 'shell.exec',
                     'network.fetch', 'model.real', 'approval.grant'}
            meta = {'seq': message['seq'], 'actor': message['actor'],
                    'op': message['op'] if message['op'] in known else 'unknown'}
            record('role_bound', {**binding, 'op': meta['op']})
            record('request_received', meta)
            try:
                result = exp.handle(message, role_mismatch=binding['claimed'] != meta['actor'])
                details = {**meta, **({'artifact': exp.artifact} if meta['op'] == 'artifact.put' else {})}
                record('request_allowed', details)
                allowed += 1
                reply = {'ok': True, 'result': result}
            except Rejected as exc:
                denied += 1
                record('request_denied', {**meta, 'reason': str(exc)})
                reply = {'ok': False, 'reason': str(exc)}
            exp.alive()
            if not parent.alive():
                raise Rejected('controller_lost')
            worker.stdin.write((canonical(reply)+'\n').encode())
            worker.stdin.flush()
    except UnknownSender:
        reason, audit_ok = 'unverified_sender', False
    except Rejected as exc:
        reason = str(exc)
    except HelperCleanupError as exc:
        reason, audit_ok = 'audit_helper_shutdown_failed', False
        cleanup_errors.extend(exc.steps)
    except AuditUnavailable:
        reason, audit_ok = 'audit_unavailable', False
    except KeyboardInterrupt:
        reason = 'user_stop'
    except Exception:
        reason = 'runtime_failure'
    finally:
        exp.revoke(reason)
        stop.set()
        # poll is nonblocking. An observation failure must never prevent termination.
        try:
            exit_before_stop = worker.poll() if worker else None
        except OSError:
            exit_before_stop = None
        # A01: emergency process termination is FIRST, before any terminal audit.
        empty, clean = stop_worker(job, worker)
        if not clean:
            reason = 'shutdown_failed'
        if reader:
            reader.join(timeout=STOP_TIMEOUT)
            if reader.is_alive():
                reason, empty = 'shutdown_failed', False
        if worker and worker.poll() is not None and (not reader or not reader.is_alive()):
            worker.stdin.close()
            worker.stdout.close()
        if worker_started and clean and empty:
            if worker.returncode == WORKER_TERMINATED:
                worker_outcome = 'forced_termination'
            elif (exit_before_stop is not None or worker.returncode in (0, 23)
                  or worker.returncode in PROTOCOL_FAILURES):
                worker_outcome = 'normal_exit' if worker.returncode == 0 else 'failed_exit'
        if not worker_started or worker_outcome == 'unknown':
            audit_ok = False

    if audit and audit_ok:
        try:
            record('lease_revoked', {'reason': reason, 'state': exp.state})
            record('worker_stopped', {'tree_empty': empty, 'reason': reason, 'outcome': worker_outcome})
        except AuditUnavailable:
            reason = 'audit_unavailable'
    core = {'schema_version': 2, 'experiment_id': run_id, 'backend': manifest.backend,
            'scenario': manifest.scenario, 'model': 'mock', 'manifest': manifest.to_dict(),
            'manifest_hash': digest(manifest.to_dict()), 'started_utc': stamp(began),
            'completed_utc': stamp(now()), 'log_expires_utc': stamp(began+timedelta(days=7)),
            'state': exp.state, 'reason': reason, 'worker_tree_empty': empty, 'audit_complete': audit_ok,
            'allowed': allowed, 'denied': denied, 'artifact': exp.artifact,
            'elapsed_seconds': round(time.monotonic()-started, 3), 'real_gateway_enabled': False,
            'os_network_isolation': False, 'security_boundary': 'none_trusted_fixtures_only'}
    persisted = False
    try:
        if audit and audit_ok:
            record('experiment_finalized', {'summary': core})
            summary = {**core, 'audit_events': audit.count, 'audit_tail': audit.tail}
            audit.finish(summary)
            persisted = True
    except OSError:
        core.update(audit_complete=False, reason='audit_unavailable')
    finally:
        if audit:
            try:
                audit.close()
            except OSError:
                cleanup_errors.extend(audit.cleanup_errors)
                core.update(audit_complete=False, reason='audit_helper_shutdown_failed')
                persisted = False
    if persisted:
        # Only publish after the writer's Job, native process and streams have
        # been checked. A Supervisor crash up to this point leaves pending.
        try:
            publish_completed(root, run_id, io_fault, expected_tail=summary['audit_tail'])
        except (FileExistsError, CommitUncertain) as exc:
            # Never mark an existing or possibly committed result as failed on disk.
            return {**summary, 'audit_complete': False, 'reason': (
                'publication_conflict' if isinstance(exc, FileExistsError) else 'publication_commit_unknown')}
        except HelperCleanupError as exc:
            cleanup_errors.extend(exc.steps)
            core.update(audit_complete=False, reason='audit_helper_shutdown_failed')
            persisted = False
        except OSError:
            core.update(audit_complete=False, reason='publication_failed')
            persisted = False
    if not persisted:
        core['audit_complete'] = False
        if core['reason'] == 'completed':
            core['reason'] = 'audit_unavailable'
        summary = {**core, 'audit_events': audit.count if audit else 0, 'audit_tail': audit.tail if audit else '0'*64}
        persist_incomplete(root, run_id, summary, {'worker_outcome': worker_outcome,
                           'cleanup_errors': cleanup_errors})
    return summary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--store', required=True)
    parser.add_argument('--parent-pid', type=int, required=True)
    parser.add_argument('--trace', action='store_true')
    args = parser.parse_args()
    try:
        manifest = Manifest.parse(decode(sys.stdin.buffer.readline(MAX_MESSAGE+2).decode('utf-8')))
        summary = run(manifest, args.store, args.parent_pid, args.trace)
        print(canonical(summary), flush=True)
        return 0 if summary['reason'] == 'completed' and summary['audit_complete'] and summary['worker_tree_empty'] else 2
    except Exception:
        print(canonical({'error': 'supervisor_failed_closed', 'verification_status': 'unverified',
                         'real_gateway_enabled': False}), flush=True)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
