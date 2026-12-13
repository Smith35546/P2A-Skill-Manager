"""Trusted subprocess fixture: observe the actual publisher reply, or stop at rename."""
import builtins
import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from p2a import audit_worker, supervisor
from p2a.audit import verify
from p2a.contracts import DEFAULT, Rejected


def publisher(root, run_id, mode):
    replies = 0

    def observe(*args, **kwargs):
        nonlocal replies
        replies += 1
        if replies != 2 or json.loads(args[0]).get('ok') is not True:
            return builtins.print(*args, **kwargs)
        try:
            status = verify(root, run_id)['status']
        except Rejected as exc:
            status = str(exc)
        evidence = root/'evidence'/(run_id+'.json')
        (root/'before-ack.txt').write_text(json.dumps([status, evidence.exists()]))
        if mode == 'exit_before_ack':
            os._exit(37)
        builtins.print(*args, **kwargs)
        if mode == 'exit_after_ack':
            os._exit(37)
        if mode == 'hang_after_ack':
            time.sleep(30)

    with patch.object(audit_worker, 'print', observe, create=True):
        return audit_worker.main()


def crash(root, mode):
    rename = os.rename

    def interrupt(src, dst, *args, **kwargs):
        if Path(src).suffix == '.prepared' and Path(dst).suffix == '.json':
            if mode == 'before_commit':
                os._exit(44)
            rename(src, dst, *args, **kwargs)
            os._exit(45)
        return rename(src, dst, *args, **kwargs)

    with patch.object(os, 'rename', interrupt):
        supervisor.run(DEFAULT, root, os.getppid())
    return 3  # Never reached if the expected commit boundary was observed.


if __name__ == '__main__':
    if sys.argv[1] == 'publisher':
        raise SystemExit(publisher(Path(sys.argv[2]), sys.argv[3], sys.argv[4]))
    raise SystemExit(crash(Path(sys.argv[2]), sys.argv[3]))
