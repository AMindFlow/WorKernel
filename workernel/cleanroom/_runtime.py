"""Shared fingerprint and fail-closed Seatbelt process boundary."""

import hashlib
import json
import math
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile

from workernel.errors import WorKernelError
from workernel.fence.seatbelt import _paths, _private_read_denials


def artifact_hash(root):
    root = Path(root)
    if not root.is_dir() or root.is_symlink():
        raise WorKernelError("ARTIFACT_HASH_MISMATCH", "Artifact root is not a regular directory")
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        mode = path.lstat().st_mode
        directory = stat.S_ISDIR(mode)
        if not directory and (not stat.S_ISREG(mode) or path.stat().st_nlink != 1):
            raise WorKernelError("ARTIFACT_HASH_MISMATCH", "Artifact contains a link or special file")
        name = path.relative_to(root).as_posix().encode()
        data = b"" if directory else path.read_bytes()
        for part in (b"directory" if directory else b"file", name,
                     str(stat.S_IMODE(mode)).encode(), data):
            digest.update(len(part).to_bytes(8, "big"))
            digest.update(part)
    return digest.hexdigest()


def verify_artifact(root, expected):
    if artifact_hash(root) != expected:
        raise WorKernelError("ARTIFACT_HASH_MISMATCH", "Artifact differs from Box-1 fingerprint")


def profile_for(read_roots, scratch, *, oracle_root=None):
    coco_home = Path(os.environ.get("COCO_HOME") or Path.home() / ".agents/.coco").expanduser().absolute()
    rules = ["(version 1)", "(allow default)", "(deny network*)", "(deny file-write*)"]
    rules.append('(deny file-read-data (subpath "/Users") (subpath "/Volumes") (subpath "/tmp") (subpath "/private/tmp") (subpath "/var/tmp") (subpath "/private/var/tmp") (subpath "/var/folders") (subpath "/private/var/folders"))')
    runtime_roots = (sys.base_prefix, sys.prefix, Path(sys.executable).parent.parent)
    for root in (*runtime_roots, *read_roots, scratch):
        rules.append(f"(allow file-read-data {_paths(root)})")
    rules.append(f"(allow file-read* file-write* {_paths(scratch)})")
    rules.append('(allow file-write* (literal "/dev/null"))')
    rules.append("(deny file-write-create (vnode-type SYMLINK))")
    rules.append(f"(deny file-read* file-write* {_paths(coco_home)})")
    rules.extend(_private_read_denials())
    if oracle_root is not None:
        rules.append(f"(deny file-read* file-write* {_paths(oracle_root)})")
    return "\n".join(rules) + "\n"


def run_sandbox(profile, argv, cwd, scratch, timeout_s, payload=None, extra_env=None,
                *, runner=None, attempt_id=None):
    if not argv or isinstance(argv, (str, bytes)):
        raise ValueError("argv must be a nonempty argument sequence")
    if isinstance(timeout_s, bool) or not math.isfinite(timeout_s) or timeout_s <= 0:
        raise ValueError("timeout_s must be finite and positive")
    if sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").exists():
        raise WorKernelError("SANDBOX_UNAVAILABLE", "Cleanroom execution requires macOS Seatbelt")
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(scratch),
           "TMPDIR": str(scratch), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}
    env.update(extra_env or {})
    if runner is not None:
        if attempt_id is None:
            raise ValueError("Coalition runner requires attempt_id")
        # The synchronous runner owns lifetime/reaping; a tiny exec wrapper supplies
        # stdin and the same clean environment without changing its public API.
        with NamedTemporaryFile(dir=scratch, prefix="oracle-input-") as stream:
            if payload is not None:
                stream.write(json.dumps(payload, ensure_ascii=False, allow_nan=False).encode())
                stream.flush()
            code = (f"import os; f=os.open({stream.name!r}, os.O_RDONLY); "
                    f"os.dup2(f, 0); os.close(f); "
                    f"os.execvpe({str(argv[0])!r}, {list(map(str, argv))!r}, {env!r})")
            result = runner.run_in_room(attempt_id, [sys.executable, "-I", "-c", code],
                                        cwd, profile=profile, timeout_s=timeout_s)
        if result.get("status") == "sandbox_restricted":
            raise WorKernelError("SANDBOX_UNAVAILABLE", "Host denied coalition runner")
        if result.get("status") != "REAPED" or result.get("live_tasks") != 0:
            raise WorKernelError("SANDBOX_CLEANUP_FAILED", "Coalition reaping was not confirmed")
        if result["returncode"] != 0 and "sandbox-exec: sandbox_apply:" in result["stderr"]:
            raise WorKernelError("SANDBOX_UNAVAILABLE", "Host denied nested Seatbelt")
        return {key: result[key] for key in ("returncode", "stdout", "stderr", "timed_out")}
    try:
        with subprocess.Popen(["/usr/bin/sandbox-exec", "-p", profile, *map(str, argv)],
                              cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, start_new_session=True) as proc:
            timed_out = False
            try:
                stdout, stderr = proc.communicate(None if payload is None else
                    json.dumps(payload, ensure_ascii=False, allow_nan=False).encode(), timeout=timeout_s)
            except subprocess.TimeoutExpired:
                timed_out = True
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    stdout, stderr = proc.communicate(timeout=1.0)
                except subprocess.TimeoutExpired as exc:
                    raise WorKernelError("SANDBOX_CLEANUP_FAILED", "Descendant retained process pipes") from exc
            finally:
                # Reap descendants still in this invocation's process group.
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            result = {"returncode": proc.returncode, "stdout": stdout.decode("utf-8", "replace"),
                      "stderr": stderr.decode("utf-8", "replace"), "timed_out": timed_out}
    except OSError as exc:
        raise WorKernelError("SANDBOX_UNAVAILABLE", "Could not start Seatbelt") from exc
    if result["returncode"] != 0 and "sandbox-exec: sandbox_apply:" in result["stderr"]:
        raise WorKernelError("SANDBOX_UNAVAILABLE", "Host sandbox denied nested Seatbelt; no unsandboxed fallback")
    return result
