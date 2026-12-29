"""Lifecycle and resource limits for a Windows process tree (64-bit Python)."""

import ctypes as c
from ctypes import wintypes as w
import os


class BasicLimits(c.Structure):
    _fields_ = [
        ("ProcessTime", c.c_longlong), ("JobTime", c.c_longlong), ("Flags", w.DWORD),
        ("MinWorkingSet", c.c_size_t), ("MaxWorkingSet", c.c_size_t),
        ("ActiveProcessLimit", w.DWORD), ("Affinity", c.c_size_t),
        ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD),
    ]


class ExtendedLimits(c.Structure):
    _fields_ = [
        ("Basic", BasicLimits), ("IoCounters", c.c_ulonglong * 6),
        ("ProcessMemory", c.c_size_t), ("JobMemory", c.c_size_t),
        ("PeakProcessMemory", c.c_size_t), ("PeakJobMemory", c.c_size_t),
    ]


class CpuLimit(c.Structure):
    _fields_ = [("Flags", w.DWORD), ("Rate", w.DWORD)]


kernel = c.WinDLL("kernel32", use_last_error=True)
kernel.CreateJobObjectW.argtypes = [c.c_void_p, w.LPCWSTR]
kernel.CreateJobObjectW.restype = w.HANDLE
kernel.SetInformationJobObject.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
kernel.CloseHandle.argtypes = [w.HANDLE]


class Job:
    def __init__(self, spec):
        self.handle = kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise c.WinError(c.get_last_error())
        try:
            limits = ExtendedLimits()
            limits.Basic.Flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if spec:
                limits.Basic.Flags |= 0x200 | 0x100 | 0x2  # JOB_MEMORY, PROCESS_MEMORY, PROCESS_TIME
                limits.Basic.ProcessTime = spec["cpu"] * 10_000_000
                limits.JobMemory = limits.ProcessMemory = spec["memory"] * 1024 * 1024
                cpus = os.cpu_count() or 1
                if spec["cpus"] < cpus:
                    # JobObjectCpuRateControlInformation, ENABLE | HARD_CAP
                    self._set(15, CpuLimit(5, max(1, spec["cpus"] * 10000 // cpus)))
            self._set(9, limits)  # JobObjectExtendedLimitInformation
        except BaseException:
            self.close()
            raise

    def _set(self, kind, value):
        if not kernel.SetInformationJobObject(self.handle, kind, c.byref(value), c.sizeof(value)):
            raise c.WinError(c.get_last_error())

    def assign(self, proc):
        if not kernel.AssignProcessToJobObject(self.handle, int(proc._handle)):
            code = c.get_last_error()
            if proc.poll() is None:
                raise c.WinError(code)

    def close(self):
        if self.handle:
            kernel.CloseHandle(self.handle)
            self.handle = None
