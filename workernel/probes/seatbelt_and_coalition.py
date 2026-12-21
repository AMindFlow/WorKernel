"""macOS Seatbelt, launchd resource rooms, and Unix socket probes."""

import ctypes as C
import errno
import json
import os
import plistlib
import signal
import socket
import struct
import sys
import time
import uuid
from pathlib import Path

from ._common import DARWIN, command, observation, restricted, temporary_directory

AT_FDCWD = -2
O_NOFOLLOW = 0x00000100
O_NOFOLLOW_ANY = 0x20000000
SOL_LOCAL = 0
LOCAL_PEERPID = 0x002
PROC_PIDUNIQIDENTIFIERINFO = 17
PROC_PIDCOALITIONINFO = 20
SANDBOX = "/usr/bin/sandbox-exec"
ALLOW = "(version 1)(allow default)"


def probe_seatbelt_nesting():
    if not DARWIN:
        return observation("unsupported_platform", nested_allowed=False)
    single = command([SANDBOX, "-p", ALLOW, "/usr/bin/true"])
    nested = command([SANDBOX, "-p", ALLOW, SANDBOX, "-p", ALLOW, "/usr/bin/true"])
    if single["exit_code"] != 0:
        status = "sandbox_restricted" if restricted(single) else "fail"
    else:
        # A known denial of nesting is also a successful measurement.
        status = "pass" if nested["exit_code"] == 0 or restricted(nested) else "fail"
    return observation(status, unsandboxed=single, nested=nested,
                       exit_code=nested["exit_code"], stderr=nested["stderr"],
                       nested_allowed=single["exit_code"] == nested["exit_code"] == 0)


def _open_relative(fd, path, flags):
    try:
        opened = os.open(path, os.O_RDONLY | flags, dir_fd=fd)
        with os.fdopen(opened, "rb") as stream:
            return {"errno": 0, "content": stream.read().decode()}
    except OSError as exc:
        return {"errno": exc.errno, "error": str(exc)}


def probe_openat_nofollow():
    if not DARWIN:
        return observation("unsupported_platform")
    with temporary_directory() as directory:
        root = Path(directory)
        (root / "real").mkdir()
        (root / "real" / "data").write_text("inside")
        (root / "leaf").symlink_to("real/data")
        (root / "parent").symlink_to("real", target_is_directory=True)
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            combined = {name: _open_relative(fd, path, O_NOFOLLOW | O_NOFOLLOW_ANY)
                        for name, path in (("regular", "real/data"), ("leaf", "leaf"), ("parent", "parent/data"))}
            effective = {name: _open_relative(fd, path, O_NOFOLLOW_ANY)
                         for name, path in (("regular", "real/data"), ("leaf", "leaf"), ("parent", "parent/data"))}
        finally:
            os.close(fd)

        def safe(checks):
            return (checks["regular"].get("content") == "inside"
                    and checks["leaf"]["errno"] == checks["parent"]["errno"] == errno.ELOOP)

        return observation("pass" if safe(effective) else "fail", combined=combined,
                           combined_flags_supported=safe(combined), nofollow_any=effective,
                           nofollow_any_passed=safe(effective))


def probe_seatbelt_symlink_and_openat():
    if not DARWIN:
        return observation("unsupported_platform")
    openat = probe_openat_nofollow()
    with temporary_directory() as directory:
        root = Path(directory).resolve()
        box = root / "box"
        box.mkdir()
        outside = root / "outside"
        outside.mkdir()
        secret = outside / "secret"
        secret.write_text("secret fixture")
        (box / "inside").write_text("inside")
        (box / "existing-link").symlink_to(secret)
        # The outside fixture stands in for a protected directory, without reading real secrets.
        profile = (ALLOW + "(deny file-write-create (vnode-type SYMLINK))"
                   + f"(deny file-read* (subpath {json.dumps(str(outside))}))")
        script = """import errno, json, os, sys
box, outside = sys.argv[1:]
results = {}
for name, action in (('symlink', lambda: os.symlink(outside, box + '/jump')),
                     ('outside_read', lambda: open(outside).read()),
                     ('symlink_read', lambda: open(box + '/existing-link').read()),
                     ('inside_read', lambda: open(box + '/inside').read())):
    try:
        action()
    except OSError as exc:
        results[name] = exc.errno
    else:
        results[name] = 0
print(json.dumps(results))
"""
        execution = command([SANDBOX, "-p", profile, sys.executable, "-B", "-c", script,
                             str(box), str(secret)])
        if execution["exit_code"] != 0:
            return observation("sandbox_restricted" if restricted(execution) else "fail",
                               execution=execution, openat=openat)
        checks = json.loads(execution["stdout"])
        passed = (checks["symlink"] in (errno.EPERM, errno.EACCES)
                  and checks["outside_read"] in (errno.EPERM, errno.EACCES)
                  and checks["symlink_read"] in (errno.EPERM, errno.EACCES)
                  and checks["inside_read"] == 0 and not os.path.lexists(box / "jump")
                  and openat["nofollow_any_passed"])
        return observation("pass" if passed else "fail",
                           checks=checks, effective_protection_passed=passed,
                           execution=execution, openat=openat)


def _peer_pid(sock):
    return struct.unpack("=i", sock.getsockopt(SOL_LOCAL, LOCAL_PEERPID, 4))[0]


def probe_socket_rebind():
    if not DARWIN:
        return observation("unsupported_platform")
    with temporary_directory() as directory:
        ipc = Path(directory) / "ipc"
        ipc.mkdir()
        live, staged = ipc / "broker.sock", ipc / "next.sock"
        try:
            with (socket.socket(socket.AF_UNIX) as old, socket.socket(socket.AF_UNIX) as new,
                  socket.socket(socket.AF_UNIX) as first, socket.socket(socket.AF_UNIX) as second):
                for sock in (old, new, first, second):
                    sock.settimeout(5)
                old.bind(str(live))
                old.listen(1)
                new.bind(str(staged))
                new.listen(1)
                first.connect(str(live))
                with old.accept()[0] as old_conn:
                    old_conn.settimeout(5)
                    old_pid = _peer_pid(old_conn)
                    os.replace(staged, live)
                    second.connect(str(live))
                    with new.accept()[0] as new_conn:
                        new_conn.settimeout(5)
                        new_pid = _peer_pid(new_conn)
                        # The existing connection must survive while the new path reaches the replacement.
                        old_conn.sendall(b"old")
                        new_conn.sendall(b"new")
                        passed = (first.recv(3) == b"old" and second.recv(3) == b"new"
                                  and old_pid == new_pid == os.getpid() and not staged.exists())
                    return observation("pass" if passed else "fail", old_peer_pid=old_pid,
                                       new_peer_pid=new_pid, client_pid=os.getpid(), atomic_rebind=passed)
        except OSError as exc:
            return observation("sandbox_restricted" if exc.errno in (errno.EPERM, errno.EACCES) else "fail",
                               errno=exc.errno, error=str(exc))


def _libproc():
    lib = C.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    lib.proc_pidinfo.argtypes = [C.c_int, C.c_int, C.c_uint64, C.c_void_p, C.c_int]
    lib.proc_pidinfo.restype = C.c_int
    lib.proc_listpids.argtypes = [C.c_uint32, C.c_uint32, C.c_void_p, C.c_int]
    lib.proc_listpids.restype = C.c_int
    return lib


def _pidinfo(lib, pid, flavor, words):
    buffer = (C.c_uint64 * words)()
    C.set_errno(0)
    size = lib.proc_pidinfo(pid, flavor, 0, buffer, C.sizeof(buffer))
    if size != C.sizeof(buffer):
        code = C.get_errno() or errno.EIO
        raise OSError(code, os.strerror(code))
    return bytes(buffer)


def _coalition(lib, pid):
    # The first of the five IDs identifies the resource coalition.
    return struct.unpack_from("=Q", _pidinfo(lib, pid, PROC_PIDCOALITIONINFO, 5))[0]


def _identity(lib, pid):
    # UUID, unique ID, parent unique ID, and PID version.
    unique_id, _, version = struct.unpack_from("=QQI", _pidinfo(lib, pid, PROC_PIDUNIQIDENTIFIERINFO, 7), 16)
    return unique_id, version


def _list_room(lib, coalition):
    # PROC_UID_ONLY limits discovery to the current user's processes.
    uid = os.geteuid()
    C.set_errno(0)
    size = lib.proc_listpids(4, uid, None, 0)
    if size <= 0:
        raise OSError(C.get_errno() or errno.EIO, "proc_listpids size query failed")
    pids = (C.c_int * (size // C.sizeof(C.c_int) + 256))()
    C.set_errno(0)
    count = lib.proc_listpids(4, uid, pids, C.sizeof(pids))
    if not 0 < count < C.sizeof(pids) or count % C.sizeof(C.c_int):
        raise OSError(C.get_errno() or errno.EIO, "proc_listpids incomplete")

    members = {}
    for pid in pids[:count // C.sizeof(C.c_int)]:
        if pid <= 1:
            continue
        try:
            identity = _identity(lib, pid)
            if _coalition(lib, pid) == coalition and _identity(lib, pid) == identity:
                members[pid] = identity
        except OSError as exc:
            if exc.errno not in (errno.ESRCH, errno.EPERM, errno.EACCES):
                raise
    return members


def _resource_usage(coalition):
    # XNU's first two uint64 counters are tasks started and tasks exited.
    fn = C.CDLL(None, use_errno=True).coalition_info_resource_usage
    fn.argtypes = [C.c_uint64, C.c_void_p, C.c_size_t]
    fn.restype = C.c_int
    counts = (C.c_uint64 * 2)()
    C.set_errno(0)
    rc = fn(coalition, counts, C.sizeof(counts))
    if rc:
        return {"return_code": rc, "errno": C.get_errno()}
    started, exited = counts
    return {"return_code": rc, "errno": 0, "tasks_started": started,
            "tasks_exited": exited, "live_tasks": started - exited}


def _kill_member(lib, pid, identity, coalition):
    if _identity(lib, pid) != identity or _coalition(lib, pid) != coalition:
        raise OSError(errno.ESRCH, "probe process identity changed")
    # The audit token fences PID reuse in the kernel itself.
    fn = getattr(lib, "proc_signal_with_audittoken", None)
    if fn is None:
        os.kill(pid, signal.SIGKILL)
        return
    fn.argtypes = [C.c_void_p, C.c_int]
    fn.restype = C.c_int
    token = (C.c_uint32 * 8)()
    token[5], token[7] = pid, identity[1]
    error = fn(token, signal.SIGKILL)
    if error:
        raise OSError(error, os.strerror(error))


_JOB = """import ctypes as C, json, os, struct, sys, time
lib = C.CDLL(None, use_errno=True)
lib.proc_pidinfo.argtypes = [C.c_int, C.c_int, C.c_uint64, C.c_void_p, C.c_int]
lib.proc_pidinfo.restype = C.c_int
def info(flavor, words):
    buffer = (C.c_uint64 * words)()
    if lib.proc_pidinfo(os.getpid(), flavor, 0, buffer, C.sizeof(buffer)) != C.sizeof(buffer):
        raise OSError(C.get_errno(), 'proc_pidinfo failed')
    return bytes(buffer)

# Capture the wrapper's coalition before either fork.
data = {'wrapper_pid': os.getpid(), 'coalition_id': struct.unpack_from('=Q', info(20, 5))[0]}
if os.fork():
    os._exit(0)
os.setsid()
if os.fork():
    os._exit(0)
unique, _, version = struct.unpack_from('=QQI', info(17, 7), 16)
data.update(pid=os.getpid(), identity=[unique, version])
with open(sys.argv[1] + '.new', 'w') as stream:
    json.dump(data, stream)
os.replace(sys.argv[1] + '.new', sys.argv[1])
time.sleep(60)
"""


def _probe_coalition():
    with temporary_directory() as directory:
        root = Path(directory).resolve()
        record, plist = root / "pid.json", root / "job.plist"
        label = "com.coco.workernel.m0probe." + uuid.uuid4().hex
        domain = f"gui/{os.getuid()}"
        service = f"{domain}/{label}"
        plist.write_bytes(plistlib.dumps({"Label": label, "ProgramArguments": [sys.executable, "-B", "-c", _JOB,
                         str(record)], "RunAtLoad": True, "AbandonProcessGroup": True,
                         "StandardErrorPath": str(root / "job.stderr")}))
        result = observation("fail", label=label)
        grandchild = None
        identity = None
        coalition = None
        lib = None
        try:
            lib = _libproc()
            bootstrap = command(["/bin/launchctl", "bootstrap", domain, str(plist)])
            result["bootstrap"] = bootstrap
            if bootstrap["exit_code"] != 0:
                blocked = restricted(bootstrap)
                # launchctl can collapse policy denials into EIO. Preserve that error
                # and check whether the surrounding environment also denies Seatbelt.
                if bootstrap["exit_code"] == errno.EIO:
                    baseline = command([SANDBOX, "-p", ALLOW, "/usr/bin/true"])
                    result["sandbox_baseline"] = baseline
                    blocked = blocked or restricted(baseline)
                result["status"] = "sandbox_restricted" if blocked else "fail"
                return result

            deadline = time.monotonic() + 5
            while not record.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            if not record.exists():
                result["error"] = "grandchild never reported"
                stderr = root / "job.stderr"
                if stderr.exists():
                    result["job_stderr"] = stderr.read_text()
                return result
            data = json.loads(record.read_text())
            grandchild, identity = data["pid"], tuple(data["identity"])
            coalition = data["coalition_id"]
            result.update(grandchild_pid=grandchild, grandchild_identity=identity, coalition_id=coalition,
                          wrapper_pid=data["wrapper_pid"])
            if not coalition or coalition in (_coalition(lib, os.getpid()), _coalition(lib, 1)):
                result["error"] = "resource coalition is not uniquely isolated from caller/launchd"
                return result

            deadline = time.monotonic() + 5
            while True:
                ppid = command(["/bin/ps", "-o", "ppid=", "-p", str(grandchild)], timeout=2)
                if ppid["stdout"] == "1" or time.monotonic() >= deadline:
                    break
                time.sleep(0.05)
            result["parent_exited"] = ppid["exit_code"] == 0 and ppid["stdout"] == "1"

            members = _list_room(lib, coalition)
            usage = _resource_usage(coalition)
            result.update(member_pids=sorted(members), resource_usage=usage,
                          grandchild_found=members.get(grandchild) == identity)
            if not result["parent_exited"] or not result["grandchild_found"]:
                return result
            if usage["return_code"] != 0:
                result["status"] = "sandbox_restricted" if usage["errno"] in (errno.EPERM, errno.EACCES) else "fail"
                return result
            # This fixture has exactly one surviving task. Never signal an unexpected process.
            if members != {grandchild: identity} or usage["live_tasks"] != 1:
                result["error"] = "unexpected coalition membership"
                return result

            _kill_member(lib, grandchild, identity, coalition)
            deadline = time.monotonic() + 5
            while True:
                final_usage = _resource_usage(coalition)
                if final_usage.get("live_tasks") == 0 or final_usage["return_code"] or time.monotonic() >= deadline:
                    break
                time.sleep(0.05)
            result["final_resource_usage"] = final_usage
            result["zero_orphans"] = final_usage.get("live_tasks") == 0
            result["status"] = "pass" if result["zero_orphans"] else (
                "sandbox_restricted" if final_usage["errno"] in (errno.EPERM, errno.EACCES) else "fail")
            return result
        except OSError as exc:
            result.update(status="sandbox_restricted" if exc.errno in (errno.EPERM, errno.EACCES) else "fail",
                          errno=exc.errno, error=str(exc))
            return result
        finally:
            # If an earlier measurement failed, reap the recorded fixture only.
            try:
                if (lib is not None and grandchild is not None and grandchild > 1
                        and grandchild != os.getpid() and identity is not None
                        and coalition is not None and not result.get("zero_orphans")):
                    try:
                        _kill_member(lib, grandchild, identity, coalition)
                    except OSError as exc:
                        if exc.errno != errno.ESRCH:
                            result["grandchild_cleanup_error"] = str(exc)
                            result["status"] = "fail"
            finally:
                bootout = command(["/bin/launchctl", "bootout", service])
                result["bootout"] = bootout
                if result.get("bootstrap", {}).get("exit_code") == 0 and bootout["exit_code"] != 0:
                    result["status"] = "sandbox_restricted" if restricted(bootout) else "fail"


def probe_xnu_coalition_and_rebind():
    if not DARWIN:
        return observation("unsupported_platform")
    coalition = _probe_coalition()
    socket_result = probe_socket_rebind()
    status = coalition["status"] if coalition["status"] != "pass" else socket_result["status"]
    return observation(status, coalition=coalition, socket_rebind=socket_result)
