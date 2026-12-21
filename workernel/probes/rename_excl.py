"""Measure no-clobber publication behavior without touching candidate vaults."""

import ctypes as C
import errno
import fcntl
import os
import plistlib
import shutil
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ._common import DARWIN, command, observation, restricted, temporary_directory

AT_FDCWD = -2
RENAME_EXCL = 0x00000004


def _rename(src, dst, *, dir_fd=None):
    libc = C.CDLL(None, use_errno=True)
    if dir_fd is None:
        fn = libc.renamex_np
        fn.argtypes = [C.c_char_p, C.c_char_p, C.c_uint]
        args = (os.fsencode(src), os.fsencode(dst), RENAME_EXCL)
    else:
        fn = libc.renameatx_np
        fn.argtypes = [C.c_int, C.c_char_p, C.c_int, C.c_char_p, C.c_uint]
        args = (dir_fd, os.fsencode(src), dir_fd, os.fsencode(dst), RENAME_EXCL)
    fn.restype = C.c_int
    C.set_errno(0)
    rc = fn(*args)
    return {"return_code": rc, "errno": C.get_errno() if rc else 0}


class _StatFS(C.Structure):
    _fields_ = [("bsize", C.c_uint32), ("iosize", C.c_int32),
                ("counts", C.c_uint64 * 5), ("fsid", C.c_int32 * 2),
                ("owner", C.c_uint32), ("type", C.c_uint32), ("flags", C.c_uint32),
                ("subtype", C.c_uint32), ("fstypename", C.c_char * 16),
                ("mountpoint", C.c_char * 1024), ("source", C.c_char * 1024),
                ("flags_ext", C.c_uint32), ("reserved", C.c_uint32 * 7)]


def probe_mount_fstype_readonly(paths):
    results = []
    for raw_path in paths:
        path = str(Path(raw_path).expanduser())
        if not DARWIN:
            results.append(observation("unsupported_platform", path=path))
            continue
        libc = C.CDLL(None, use_errno=True)
        fn = getattr(libc, "statfs$INODE64", libc.statfs)
        fn.argtypes = [C.c_char_p, C.POINTER(_StatFS)]
        fn.restype = C.c_int
        fs = _StatFS()
        C.set_errno(0)
        if fn(os.fsencode(path), C.byref(fs)):
            error = C.get_errno()
            results.append(observation("unavailable", path=path, errno=error,
                                       error=os.strerror(error)))
        else:
            results.append(observation("pass", path=path, fstype=os.fsdecode(fs.fstypename),
                                       mountpoint=os.fsdecode(fs.mountpoint),
                                       read_only=bool(fs.flags & 1)))
    return results


def _exercise_rename(root, *, relative):
    src, dst = root / "source", root / "target"
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        def rename():
            if relative:
                return _rename(src.name, dst.name, dir_fd=fd)
            return _rename(src, dst)

        src.write_bytes(b"first")
        fresh = rename()
        if not dst.exists():
            # Even when exclusive rename is unsupported, measure an actual existing target.
            dst.write_bytes(b"first")
        src.write_bytes(b"second")
        existing = rename()
        preserved = dst.is_file() and dst.read_bytes() == b"first" and src.exists() and src.read_bytes() == b"second"
        return {"fresh": fresh, "existing": existing, "preserved": preserved}
    finally:
        os.close(fd)


def probe_apfs_rename_excl(concurrency=32):
    if not DARWIN:
        return observation("unsupported_platform")
    if concurrency < 1:
        raise ValueError("concurrency must be positive")
    with temporary_directory() as directory:
        root = Path(directory)
        fs = probe_mount_fstype_readonly([root])[0]
        cases = {}
        for name, relative in (("renamex_np", False), ("renameatx_np", True)):
            subdir = root / name
            subdir.mkdir()
            cases[name] = _exercise_rename(subdir, relative=relative)
        race = root / "race"
        race.mkdir()
        barrier = threading.Barrier(concurrency, timeout=10)
        for index in range(concurrency):
            (race / str(index)).write_text(str(index))
        fd = os.open(race, os.O_RDONLY | os.O_DIRECTORY)
        try:
            def contender(index):
                barrier.wait()
                return _rename(str(index), "winner", dir_fd=fd)

            with ThreadPoolExecutor(max_workers=concurrency) as pool:
                outcomes = list(pool.map(contender, range(concurrency)))
        finally:
            os.close(fd)
        winners = [index for index, result in enumerate(outcomes) if result["return_code"] == 0]
        collisions = sum(result["errno"] == errno.EEXIST for result in outcomes)
        winner = race / "winner"
        preserved = (len(winners) == 1 and winner.is_file() and winner.read_text() == str(winners[0])
                     and all((race / str(i)).read_text() == str(i) for i in range(concurrency)
                             if i not in winners))
        passed = (all(case["fresh"]["return_code"] == 0 and case["existing"]["errno"] == errno.EEXIST
                      and case["preserved"] for case in cases.values())
                  and len(winners) == 1 and collisions == concurrency - 1 and preserved)
        return observation("pass" if passed and fs.get("fstype") == "apfs" else "fail",
                           filesystem=fs, **cases, race={"workers": concurrency, "winners": len(winners),
                           "eexist": collisions, "preserved": preserved, "outcomes": outcomes})


def _fallbacks(root):
    src, dst = root / "link-src", root / "link-dst"
    src.write_bytes(b"first")
    try:
        os.link(src, dst)
        src.unlink()
        src.write_bytes(b"second")
        try:
            os.link(src, dst)
            collision = 0
        except OSError as exc:
            collision = exc.errno
        link = {"errno": 0, "collision_errno": collision, "preserved": dst.read_bytes() == b"first"}
    except OSError as exc:
        link = {"errno": exc.errno}

    lock_path, target = root / "lock", root / "exclusive"
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    lock = {}
    try:
        # lockf uses F_SETLK for LOCK_NB. A separate process tests the conflict.
        fcntl.lockf(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        import sys
        code = """import os, fcntl, sys, errno
fd = os.open(sys.argv[1], os.O_RDWR)
try:
    fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except OSError as exc:
    print(exc.errno)
else:
    print(0)
finally:
    os.close(fd)
"""
        conflict = command([sys.executable, "-B", "-c", code, str(lock_path)])
        fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(b"first")
        try:
            fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            collision = 0
        except OSError as exc:
            collision = exc.errno
        lock = {"errno": 0, "lock_conflict": conflict, "collision_errno": collision,
                "preserved": target.read_bytes() == b"first"}
    except OSError as exc:
        lock = {"errno": exc.errno}
    finally:
        os.close(lock_fd)
    return {"link_unlink": link, "fcntl_exclusive_create": lock}


def probe_non_apfs_exfat_fallback():
    if not DARWIN:
        return observation("unsupported_platform")
    root = Path(tempfile.mkdtemp(prefix="wk-", dir="/tmp"))
    result = observation("fail")
    try:
        image, mount = root / "probe.dmg", root / "mount"
        mount.mkdir()
        devices = []
        attach_attempted = False
        try:
            create = command(["/usr/bin/hdiutil", "create", "-size", "16m", "-fs", "MS-DOS FAT16",
                              "-layout", "MBRSPUD", "-volname", "WKProbe", str(image)], timeout=40)
            result["create"] = create
            if create["exit_code"] != 0:
                baseline = command(["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"])
                result["sandbox_baseline"] = baseline
                result["status"] = "sandbox_restricted" if restricted(create) or restricted(baseline) else "unavailable"
                return result
            attach_attempted = True
            attach = command(["/usr/bin/hdiutil", "attach", "-nobrowse", "-noautoopen", "-plist",
                              "-mountpoint", str(mount), str(image)], timeout=40)
            result["attach"] = {k: v for k, v in attach.items() if k != "stdout"}
            if attach["exit_code"] != 0:
                baseline = command(["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"])
                result["sandbox_baseline"] = baseline
                result["status"] = "sandbox_restricted" if restricted(attach) or restricted(baseline) else "unavailable"
                return result
            entities = plistlib.loads(attach["stdout"].encode())["system-entities"]
            devices = [entry["dev-entry"] for entry in entities if "dev-entry" in entry]
            result["filesystem"] = probe_mount_fstype_readonly([mount])[0]
            filesystem = result["filesystem"]
            if (filesystem.get("fstype") not in ("msdos", "exfat")
                    or Path(filesystem["mountpoint"]).resolve() != mount.resolve()):
                result["error"] = "temporary non-APFS image is not mounted at the requested path"
                return result
            rename_dir = mount / "rename"
            rename_dir.mkdir()
            result["renameatx_np"] = _exercise_rename(rename_dir, relative=True)
            result.update(_fallbacks(mount))
            result["status"] = "measured"
            return result
        finally:
            # Recover a device even if attach timed out or returned an incomplete plist.
            if attach_attempted and not devices:
                attached = command(["/usr/bin/hdiutil", "info", "-plist"])
                if attached["exit_code"] == 0:
                    for entry in plistlib.loads(attached["stdout"].encode()).get("images", []):
                        if Path(entry.get("image-path", "/")).resolve() == image.resolve():
                            devices = [entity["dev-entry"] for entity in entry.get("system-entities", [])
                                       if "dev-entry" in entity]
                            break
            if devices or os.path.ismount(mount):
                target = devices[0] if devices else str(mount)
                detach = command(["/usr/bin/hdiutil", "detach", target], timeout=25)
                if detach["exit_code"] != 0:
                    detach = command(["/usr/bin/hdiutil", "detach", "-force", target], timeout=25)
                result["detach"] = detach
                if detach["exit_code"] != 0:
                    result["status"] = "cleanup_failed"
                    # Do not recursively traverse a still-mounted volume.
                    result["retained_image"] = str(image)
    finally:
        if not os.path.ismount(root / "mount") and result.get("status") != "cleanup_failed":
            shutil.rmtree(root)
