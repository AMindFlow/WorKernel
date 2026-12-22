"""Report M0 observations without activating a managed runtime or creating vaults."""

import ctypes as C
import os
import platform
import sys
import time
from pathlib import Path

from workernel import __version__
from workernel.fence.home_layout import resolve_workspace_paths

from ._common import DARWIN, command, observation
from .host_hooks import probe_host_hooks
from .rename_excl import probe_apfs_rename_excl, probe_mount_fstype_readonly, probe_non_apfs_exfat_fallback
from .seatbelt_and_coalition import probe_seatbelt_nesting, probe_seatbelt_symlink_and_openat, probe_xnu_coalition_and_rebind
from .secure_enclave import probe_secure_enclave


class _Timebase(C.Structure):
    _fields_ = [("numer", C.c_uint32), ("denom", C.c_uint32)]


def continuous_time_ns():
    if not DARWIN:
        raise NotImplementedError("mach_continuous_time is macOS-specific")
    libc = C.CDLL(None)
    clock = libc.mach_continuous_time
    clock.argtypes = []
    clock.restype = C.c_uint64
    timebase = _Timebase()
    info = libc.mach_timebase_info
    info.argtypes = [C.POINTER(_Timebase)]
    info.restype = C.c_int
    if info(C.byref(timebase)) != 0 or timebase.denom == 0:
        raise OSError("mach_timebase_info failed")
    return clock() * timebase.numer // timebase.denom


def probe_continuous_clock():
    if not DARWIN:
        return observation("unsupported_platform")
    before = continuous_time_ns()
    time.sleep(0.01)
    after = continuous_time_ns()
    return observation("pass" if after > before else "fail", source="mach_continuous_time",
                       before_ns=before, after_ns=after, elapsed_ns=after - before,
                       monotonic=after > before, system_sleep_tested=False)


def probe_lazy_vault(*, coco_home=None, workspace_home=None):
    ws = resolve_workspace_paths(coco_home=coco_home, workspace_home=workspace_home)
    paths = [ws["local_private_vault_path"], Path.home() / "Vault-Local-Private"]
    reports = []
    for path in paths:
        try:
            path.lstat()
        except FileNotFoundError:
            reports.append({"path": str(path), "exists": False})
        except OSError as exc:
            reports.append({"path": str(path), "exists": None, "error": str(exc)})
        else:
            reports.append({"path": str(path), "exists": True})
    return observation("pass" if all(item["exists"] is False for item in reports) else "measured",
                       local_private_vault_path=str(paths[0]), workspace_home=str(ws["workspace_home"]), paths=reports,
                       neither_precreated=all(item["exists"] is False for item in reports))


def _run(probe):
    # One unavailable platform primitive should not erase other diagnostic evidence.
    try:
        return probe()
    except (OSError, RuntimeError, ValueError, AttributeError) as exc:
        return observation("fail", error=str(exc), error_type=type(exc).__name__)


def run_doctor(*, full_probes=False, check_mount=(), coco_home=None, workspace_home=None):
    ws = resolve_workspace_paths(coco_home=coco_home, workspace_home=workspace_home)
    boot = command(["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"]) if DARWIN else {"exit_code": None}
    metadata = {"workernel_version": __version__, "macos_version": platform.mac_ver()[0],
                "platform": sys.platform, "python_version": platform.python_version(),
                "kern.bootsessionuuid": boot.get("stdout") if boot["exit_code"] == 0 else None,
                "boot_uuid_command": boot, "continuous_clock": _run(probe_continuous_clock),
                "lazy_local_private_vault": probe_lazy_vault(coco_home=coco_home, workspace_home=workspace_home)}
    paths = [ws["vault_path"]] if ws["vault_path"].exists() else []
    paths = list(dict.fromkeys(Path(path).expanduser().absolute() for path in
                              [*paths, Path.home() / "Library/CloudStorage", *check_mount]))
    return {"schema_version": 1, "platform": metadata, "full_probes": full_probes,
            "probes": {
                "seatbelt_and_coalition": {"nesting": _run(probe_seatbelt_nesting),
                                           "symlink_and_openat": _run(probe_seatbelt_symlink_and_openat),
                                           "coalition_and_rebind": _run(probe_xnu_coalition_and_rebind) if full_probes else observation("not_run", reason="requires --full-probes")},
                "secure_enclave": _run(probe_secure_enclave),
                "rename_excl": {"apfs": _run(probe_apfs_rename_excl),
                                "mounts": probe_mount_fstype_readonly(paths),
                                "non_apfs": _run(probe_non_apfs_exfat_fallback) if full_probes else observation("not_run", reason="requires --full-probes")},
                "host_hooks": _run(probe_host_hooks)}}
