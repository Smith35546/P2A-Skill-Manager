"""Trusted test host that exposes child PIDs for supervisor-death regression."""
import json
import os
from pathlib import Path
import sys
from dataclasses import replace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from p2a.audit_channel import AuditChannel
from p2a.contracts import DEFAULT
from p2a.supervisor import run

init, append = AuditChannel.__init__, AuditChannel.append


def observe_init(self, *args, **kwargs):
    init(self, *args, **kwargs)
    print(json.dumps({'io_pid': self.process.pid}), flush=True)


def observe_append(self, kind, details):
    if kind == 'worker_started':
        print(json.dumps({'worker_pid': details['pid']}), flush=True)
    return append(self, kind, details)


if __name__ == '__main__':
    with patch.object(AuditChannel, '__init__', observe_init), patch.object(AuditChannel, 'append', observe_append):
        run(replace(DEFAULT, scenario='hang', max_seconds=60), sys.argv[1], os.getppid())
