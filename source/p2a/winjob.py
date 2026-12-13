"""Windows Job Objects manage ONLY built-in trusted fixtures, not hostile code."""
from __future__ import annotations

import ctypes as c
import os
from ctypes import wintypes as w


class JobError(OSError):
    pass


class BASIC(c.Structure):
    _fields_ = [("PerProcessUserTimeLimit", c.c_longlong), ("PerJobUserTimeLimit", c.c_longlong),
                ("LimitFlags", w.DWORD), ("MinimumWorkingSetSize", c.c_size_t),
                ("MaximumWorkingSetSize", c.c_size_t), ("ActiveProcessLimit", w.DWORD),
                ("Affinity", c.c_size_t), ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD)]


class IO(c.Structure):
    _fields_ = [(name, c.c_ulonglong) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class EXTENDED(c.Structure):
    _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO),
                ("ProcessMemoryLimit", c.c_size_t), ("JobMemoryLimit", c.c_size_t),
                ("PeakProcessMemoryUsed", c.c_size_t), ("PeakJobMemoryUsed", c.c_size_t)]


class CPU(c.Structure):
    _fields_ = [("ControlFlags", w.DWORD), ("CpuRate", w.DWORD)]


class ACCOUNT(c.Structure):
    _fields_ = [("TotalUserTime", c.c_longlong), ("TotalKernelTime", c.c_longlong),
                ("ThisPeriodTotalUserTime", c.c_longlong), ("ThisPeriodTotalKernelTime", c.c_longlong),
                ("TotalPageFaultCount", w.DWORD), ("TotalProcesses", w.DWORD),
                ("ActiveProcesses", w.DWORD), ("TotalTerminatedProcesses", w.DWORD)]


def kernel():
    if os.name != "nt":
        raise JobError("windows_required")
    k = c.WinDLL("kernel32", use_last_error=True)
    signatures = {
        "CreateJobObjectW": ([c.c_void_p, w.LPCWSTR], w.HANDLE),
        "SetInformationJobObject": ([w.HANDLE, c.c_int, c.c_void_p, w.DWORD], w.BOOL),
        "AssignProcessToJobObject": ([w.HANDLE, w.HANDLE], w.BOOL),
        "QueryInformationJobObject": ([w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.c_void_p], w.BOOL),
        "TerminateJobObject": ([w.HANDLE, w.UINT], w.BOOL),
        "OpenProcess": ([w.DWORD, w.BOOL, w.DWORD], w.HANDLE),
        "WaitForSingleObject": ([w.HANDLE, w.DWORD], w.DWORD),
        "CloseHandle": ([w.HANDLE], w.BOOL),
    }
    for name, (args, result) in signatures.items():
        getattr(k, name).argtypes = args
        getattr(k, name).restype = result
    return k


def check(ok):
    if not ok:
        raise JobError(c.get_last_error(), "windows_job_operation_failed")


def wait_exited(process, timeout):
    """GetExitCodeProcess may report an exit code before all threads finish.

    CPython Popen owns a Windows process handle; wait on that native handle even
    if Popen.returncode is already cached. Do not close the Popen-owned handle.
    """
    state = kernel().WaitForSingleObject(int(process._handle), max(0, int(timeout * 1000)))
    if state == 0xFFFFFFFF:
        raise JobError('process_wait_failed')
    return state == 0


class Parent:
    def __init__(self, pid):
        self.k = kernel()
        self.handle = self.k.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE only
        check(self.handle)

    def alive(self):
        state = self.k.WaitForSingleObject(self.handle, 0)
        if state == 0xFFFFFFFF:
            raise JobError("parent_wait_failed")
        return state == 258

    def close(self):
        if self.handle:
            self.k.CloseHandle(self.handle)
            self.handle = None


class Job:
    termination_code = 1

    def __init__(self, manifest):
        self.k = kernel()
        self.handle = self.k.CreateJobObjectW(None, None)
        check(self.handle)
        try:
            info = EXTENDED()
            # KILL_ON_JOB_CLOSE | ACTIVE_PROCESS | JOB_MEMORY. No breakaway flags.
            info.BasicLimitInformation.LimitFlags = 0x2000 | 0x8 | 0x200
            info.BasicLimitInformation.ActiveProcessLimit = manifest.process_limit
            info.JobMemoryLimit = manifest.memory_mb * 1024 * 1024
            check(self.k.SetInformationJobObject(self.handle, 9, c.byref(info), c.sizeof(info)))
            cpu = CPU(1 | 4, manifest.cpu_percent * 100)  # ENABLE | HARD_CAP
            check(self.k.SetInformationJobObject(self.handle, 15, c.byref(cpu), c.sizeof(cpu)))
        except BaseException:
            self.close()
            raise

    def assign(self, pid):
        handle = self.k.OpenProcess(0x100 | 0x1, False, pid)  # SET_QUOTA | TERMINATE
        check(handle)
        try:
            check(self.k.AssignProcessToJobObject(self.handle, handle))
        finally:
            self.k.CloseHandle(handle)

    def active(self):
        info = ACCOUNT()
        check(self.k.QueryInformationJobObject(self.handle, 1, c.byref(info), c.sizeof(info), None))
        return info.ActiveProcesses

    def terminate(self):
        check(self.k.TerminateJobObject(self.handle, self.termination_code))

    def close(self):
        if self.handle:
            check(self.k.CloseHandle(self.handle))
            self.handle = None
