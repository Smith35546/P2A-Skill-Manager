"""Trusted test orchestration. No plugin loading or manifest execution hooks."""
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from p2a import supervisor
from p2a.audit_channel import AuditChannel
from p2a.contracts import DEFAULT

PEER = Path(__file__).with_name('s1_peer.py')


def run_peer(root, case, *, budget=8, fault=None):
    if case not in ('permissions','ordering','budget','duplicate','oversized','bad_utf8','attribution'):
        raise ValueError('fixed fixture required')
    original = subprocess.Popen
    builtin = Path(supervisor.__file__).with_name('worker.py')

    def launch(args, **kwargs):
        if args == [sys.executable, '-I', '-S', str(builtin)]:
            args = [sys.executable, '-I', '-S', str(PEER), case]
        return original(args, **kwargs)

    with patch.object(subprocess, 'Popen', launch):
        return supervisor.run(replace(DEFAULT,max_requests=budget), root, os.getpid(),
                              io_fault=fault, skill_only=True)


def wait_during_skill(root):
    append = AuditChannel.append
    worker_pid = None

    def observe(channel, kind, details):
        nonlocal worker_pid
        append(channel, kind, details)
        if kind == 'worker_started':
            worker_pid = details['pid']
        if kind == 'request_received' and details['actor'] == 'skill':
            ready = root/'ready.tmp'
            ready.write_text(json.dumps([worker_pid, channel.process.pid, channel.id]), encoding='ascii')
            ready.rename(root/'ready')
            time.sleep(12)  # Bounded barrier; parent terminates this specific host.

    with patch.object(AuditChannel, 'append', observe):
        supervisor.run(DEFAULT, root, os.getppid())


if __name__ == '__main__':
    wait_during_skill(Path(sys.argv[1]))
