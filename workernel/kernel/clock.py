"""Darwin boot identity and sleep-inclusive lease clocks."""

import ctypes as C
import subprocess
import sys
import time


class _Timebase(C.Structure):
    _fields_ = [("numer", C.c_uint32), ("denom", C.c_uint32)]


def boot_session_uuid() -> str:
    if sys.platform != "darwin":
        raise NotImplementedError("kern.bootsessionuuid requires Darwin")
    value = subprocess.check_output(
        ["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"], text=True
    ).strip()
    if not value:
        raise OSError("kern.bootsessionuuid returned an empty identity")
    return value


def continuous_time_ns() -> int:
    if sys.platform != "darwin":
        raise NotImplementedError("mach_continuous_time requires Darwin")
    libc = C.CDLL(None)
    clock = libc.mach_continuous_time
    clock.argtypes = []
    clock.restype = C.c_uint64
    info = libc.mach_timebase_info
    info.argtypes = [C.POINTER(_Timebase)]
    info.restype = C.c_int
    timebase = _Timebase()
    if info(C.byref(timebase)) != 0 or not timebase.numer or not timebase.denom:
        raise OSError("mach_timebase_info failed")
    return clock() * timebase.numer // timebase.denom


def utc_now_ts() -> float:
    return time.time()
