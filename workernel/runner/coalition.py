"""Fail-closed Darwin resource coalition and launchd primitives."""

import ctypes as C
import errno
import math
import os
import re
import select
import struct
import subprocess
import time

PROC_PIDCOALITIONINFO = 20
PROC_PIDUNIQIDENTIFIERINFO = 17
PROC_UID_ONLY = 4


def _libproc():
    lib = C.CDLL('/usr/lib/libproc.dylib', use_errno=True)
    lib.proc_pidinfo.argtypes = [C.c_int, C.c_int, C.c_uint64, C.c_void_p, C.c_int]
    lib.proc_pidinfo.restype = C.c_int
    lib.proc_listpids.argtypes = [C.c_uint32, C.c_uint32, C.c_void_p, C.c_int]
    lib.proc_listpids.restype = C.c_int
    return lib


def _pidinfo(pid, flavor, words):
    buf = (C.c_uint64 * words)()
    C.set_errno(0)
    if _libproc().proc_pidinfo(pid, flavor, 0, buf, C.sizeof(buf)) != C.sizeof(buf):
        raise OSError(C.get_errno() or errno.EIO, 'proc_pidinfo failed')
    return bytes(buf)


def pid_coalition(pid):
    return struct.unpack_from('=Q', _pidinfo(pid, PROC_PIDCOALITIONINFO, 5))[0]


def pid_identity(pid):
    unique, _, version = struct.unpack_from('=QQI', _pidinfo(pid, PROC_PIDUNIQIDENTIFIERINFO, 7), 16)
    return unique, version


def list_members(coalition_id):
    lib = _libproc()
    size = lib.proc_listpids(PROC_UID_ONLY, os.geteuid(), None, 0)
    if size <= 0:
        raise OSError(C.get_errno() or errno.EIO, 'proc_listpids size failed')
    pids = (C.c_int * (size // C.sizeof(C.c_int) + 256))()
    count = lib.proc_listpids(PROC_UID_ONLY, os.geteuid(), pids, C.sizeof(pids))
    if not 0 < count < C.sizeof(pids) or count % C.sizeof(C.c_int):
        raise OSError(C.get_errno() or errno.EIO, 'Incomplete process inventory')
    members = {}
    for pid in pids[:count // C.sizeof(C.c_int)]:
        if pid <= 1:
            continue
        try:
            identity = pid_identity(pid)
            if pid_coalition(pid) == coalition_id:
                if pid_identity(pid) != identity:
                    raise OSError(errno.EAGAIN, 'Process identity changed during enumeration')
                members[pid] = identity
        except OSError as exc:
            if exc.errno != errno.ESRCH:
                raise
    return members


def coalition_info_resource_usage(coalition_id):
    fn = C.CDLL(None, use_errno=True).coalition_info_resource_usage
    fn.argtypes = [C.c_uint64, C.c_void_p, C.c_size_t]
    fn.restype = C.c_int
    counts = (C.c_uint64 * 2)()
    C.set_errno(0)
    rc = fn(coalition_id, counts, C.sizeof(counts))
    if rc:
        raise OSError(C.get_errno() or errno.EIO, 'coalition_info_resource_usage failed')
    started, exited = counts
    if exited > started:
        raise OSError(errno.EIO, 'Invalid coalition counters')
    return {'return_code': 0, 'tasks_started': started, 'tasks_exited': exited,
            'live_tasks': started - exited}


def signal_member(pid, identity, coalition_id, sig):
    if pid <= 1 or pid == os.getpid():
        raise OSError(errno.EPERM, 'Refusing to signal controller')
    if pid_identity(pid) != identity or pid_coalition(pid) != coalition_id:
        raise OSError(errno.EAGAIN, 'Process identity or coalition changed')
    fn = _libproc().proc_signal_with_audittoken
    fn.argtypes = [C.c_void_p, C.c_int]
    fn.restype = C.c_int
    token = (C.c_uint32 * 8)()
    token[5], token[7] = pid, identity[1]
    C.set_errno(0)
    rc = fn(token, sig)
    if rc:
        raise OSError(rc if rc > 0 else C.get_errno() or errno.EIO, 'Audit-token signal failed')


def launchctl(action, target):
    return subprocess.run(['/bin/launchctl', action, target], text=True,
                          capture_output=True, timeout=10)


def bootstrap(plist):
    return subprocess.run(['/bin/launchctl', 'bootstrap', f'gui/{os.getuid()}', str(plist)],
                          text=True, capture_output=True, timeout=10)


def service(label):
    return f'gui/{os.getuid()}/{label}'


def print_job(label):
    result = launchctl('print', service(label))
    if result.returncode:
        raise OSError(errno.EIO, result.stderr or 'launchctl print failed')
    return result.stdout


def discover_coalition(label):
    output = print_job(label)
    found = re.search(r'^\s*resource coalition\s*=\s*(\d+)\s*$', output, re.M)
    if found:
        return int(found[1])
    found = re.search(r'^\s*pid\s*=\s*(\d+)\s*$', output, re.M)
    if not found:
        raise OSError(errno.EIO, 'launchd coalition ownership unknown')
    return pid_coalition(int(found[1]))


def bootout(label):
    result = launchctl('bootout', service(label))
    if result.returncode:
        raise OSError(errno.EIO, result.stderr or 'launchctl bootout failed')


def wait_exit(pid, timeout_s):
    """Wait at most timeout_s; a disappeared PID is already exited."""
    if (isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float))
            or not math.isfinite(timeout_s) or timeout_s < 0):
        raise ValueError('Timeout must be finite and nonnegative')
    if hasattr(select, 'kqueue'):
        queue = select.kqueue()
        try:
            event = select.kevent(pid, filter=select.KQ_FILTER_PROC,
                                 flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                                 fflags=select.KQ_NOTE_EXIT)
            try:
                return bool(queue.control([event], 1, timeout_s))
            except ProcessLookupError:
                return True
        finally:
            queue.close()
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(min(.05, max(0, deadline - time.monotonic())))
    return False
