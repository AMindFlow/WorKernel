"""Shared fingerprint and fail-closed Seatbelt process boundary."""

from contextlib import contextmanager
import errno
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import sys
import time
from tempfile import NamedTemporaryFile
from uuid import uuid4

from workernel.errors import WorKernelError
from workernel.fence.seatbelt import _paths, _private_read_denials
from workernel.fence.home_layout import _normalized, resolve_coco_home, resolve_workspace_paths, paths_overlap
from workernel.fence.projection import _ensure_directory, _open_directory, _NOFOLLOW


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


_RUN_PREFIXES = ("wk-box1-", "wk-box2a-", "wk-box2b-", "wk-baseline-", "wk-candidate-", "wk-build-")


def resolve_cleanroom_dir(*, coco_home=None, workspace_home=None, cleanroom_dir=None) -> Path:
    return resolve_workspace_paths(coco_home=coco_home, workspace_home=workspace_home,
                                   cleanroom_dir=cleanroom_dir)["cleanroom_dir"]


def _cleanroom_root(coco_home, workspace_home, cleanroom_dir):
    ws = resolve_workspace_paths(coco_home=coco_home, workspace_home=workspace_home,
                                 cleanroom_dir=cleanroom_dir)
    root = ws["cleanroom_dir"]
    if any(paths_overlap(root, other) for other in (resolve_coco_home(coco_home),
           ws["vault_path"], ws["local_private_vault_path"], ws["codesktop_dir"])):
        raise WorKernelError("PATH_SCOPE_VIOLATION", "Cleanroom overlaps a protected directory")
    return root


def _rmtree_at(parent_fd, name, *, ignore_missing=False):
    """Remove a directory tree anchored at parent_fd without following symlinks,
    recovering owner permissions on read-only subdirectories before unlinking."""
    try:
        info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError:
        if ignore_missing:
            return
        raise
    if not stat.S_ISDIR(info.st_mode):
        try:
            os.unlink(name, dir_fd=parent_fd)
        except FileNotFoundError:
            if not ignore_missing:
                raise
        return
    try:
        child_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    except FileNotFoundError:
        if ignore_missing:
            return
        raise
    try:
        os.fchmod(child_fd, 0o700)
        for entry in os.listdir(child_fd):
            _rmtree_at(child_fd, entry, ignore_missing=ignore_missing)
    finally:
        os.close(child_fd)
    try:
        os.rmdir(name, dir_fd=parent_fd)
    except FileNotFoundError:
        if not ignore_missing:
            raise


@contextmanager
def cleanroom_run_dir(prefix, *, coco_home=None, workspace_home=None, cleanroom_dir=None):
    if not prefix or Path(prefix).name != prefix or prefix in (".", ".."):
        raise ValueError("Expected a single run prefix")
    root = _cleanroom_root(coco_home, workspace_home, cleanroom_dir)
    fd = _ensure_directory(root, private=True)
    name = prefix + uuid4().hex
    try:
        os.mkdir(name, 0o700, dir_fd=fd)
        run_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW, dir_fd=fd)
        try:
            os.fchmod(run_fd, 0o700)
        finally:
            os.close(run_fd)
        try:
            yield root / name
        finally:
            _rmtree_at(fd, name, ignore_missing=True)
    finally:
        os.close(fd)


def _cleanroom_entries(fd):
    entries = []
    for name in sorted(os.listdir(fd)):
        try:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        if stat.S_ISDIR(info.st_mode) and name.startswith(_RUN_PREFIXES):
            entries.append({"name": name, "mtime": info.st_mtime})
    return entries


def _open_cleanroom(root):
    try:
        return _open_directory(root)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise WorKernelError("SYMLINK_NOT_ALLOWED", "Cleanroom paths must not contain symlinks") from exc
        raise


def inspect_cleanroom(*, coco_home=None, workspace_home=None, cleanroom_dir=None):
    root = _cleanroom_root(coco_home, workspace_home, cleanroom_dir)
    fd = _open_cleanroom(root)
    try:
        entries = [] if fd is None else _cleanroom_entries(fd)
        return {"cleanroom_dir": str(root), "exists": fd is not None, "runs": entries}
    finally:
        if fd is not None:
            os.close(fd)


def prune_cleanroom(*, coco_home=None, workspace_home=None, cleanroom_dir=None,
                    older_than_seconds=None, dry_run=False):
    if older_than_seconds is not None and (
            isinstance(older_than_seconds, bool)
            or not isinstance(older_than_seconds, (int, float))
            or not math.isfinite(older_than_seconds)
            or older_than_seconds < 0):
        raise ValueError("Age must be finite and nonnegative")
    root = _cleanroom_root(coco_home, workspace_home, cleanroom_dir)
    fd = _open_cleanroom(root)
    removed = []
    try:
        if fd is not None:
            for entry in _cleanroom_entries(fd):
                if older_than_seconds is not None and time.time() - entry["mtime"] < older_than_seconds:
                    continue
                if not dry_run:
                    _rmtree_at(fd, entry["name"], ignore_missing=True)
                removed.append(entry["name"])
        return {"cleanroom_dir": str(root), "dry_run": dry_run, "removed": removed}
    finally:
        if fd is not None:
            os.close(fd)


def _safe_runtime_roots(ws):
    """Select Python runtime read roots without ever widening across HOME or workspace roots."""
    forbidden_enclosed = (_normalized(Path.home()), *(_normalized(v) for v in ws.values()))

    def _safe_dir(candidate):
        norm = _normalized(candidate)
        return not any(target.is_relative_to(norm) for target in forbidden_enclosed)

    subpaths = []
    literals = []
    for candidate in (sys.base_prefix, sys.prefix):
        if _safe_dir(candidate):
            subpaths.append(Path(candidate))
    exe = Path(sys.executable)
    if _safe_dir(exe.parent.parent):
        subpaths.append(exe.parent.parent)
    elif _safe_dir(exe.parent):
        subpaths.append(exe.parent)
    else:
        literals.append(exe)
    return tuple(subpaths), tuple(literals)


def profile_for(read_roots, scratch, *, write_roots=(), oracle_root=None,
                coco_home=None, workspace_home=None, cleanroom_dir=None):
    coco_home = resolve_coco_home(coco_home)
    ws = resolve_workspace_paths(coco_home=coco_home, workspace_home=workspace_home,
                                 cleanroom_dir=cleanroom_dir)
    scratch = Path(scratch).resolve()
    scratch_norm = _normalized(scratch)
    cleanroom_norm = _normalized(ws["cleanroom_dir"])
    ws_home_norm = _normalized(ws["workspace_home"])
    codesktop_norm = _normalized(ws["codesktop_dir"])
    protected = [coco_home, ws["vault_path"], ws["local_private_vault_path"]]
    if oracle_root is not None:
        protected.append(oracle_root)
    read_roots, write_roots = tuple(read_roots), tuple(write_roots)
    if (scratch_norm == cleanroom_norm or not scratch_norm.is_relative_to(cleanroom_norm)
            or scratch_norm == ws_home_norm
            or any(paths_overlap(root, denied) for root in (scratch, *write_roots) for denied in protected)
            or any(cleanroom_norm.is_relative_to(_normalized(root)) or ws_home_norm.is_relative_to(_normalized(root))
                   for root in (*read_roots, *write_roots))
            or any(codesktop_norm.is_relative_to(_normalized(root)) for root in write_roots)):
        raise WorKernelError("PATH_SCOPE_VIOLATION", "Cleanroom write path escapes its permitted scope")
    rules = ["(version 1)", "(allow default)", "(deny network*)", "(deny file-write*)"]
    rules.append('(deny file-read-data (subpath "/Users") (subpath "/Volumes") (subpath "/tmp") (subpath "/private/tmp") (subpath "/var/tmp") (subpath "/private/var/tmp") (subpath "/var/folders") (subpath "/private/var/folders"))')
    rules.append("(deny file-read* file-read-data file-read-metadata file-write* " + " ".join(_paths(root) for root in ws.values()) + ")")
    runtime_subpaths, runtime_literals = _safe_runtime_roots(ws)
    allowed = (*runtime_subpaths, *read_roots, *write_roots, scratch)
    # Traversal metadata on ancestors is literal: it cannot disclose sibling data.
    # On Darwin SBPL, specific operations (file-read-data / file-read-metadata) override
    # broader wildcard rules (file-read*) regardless of order, so both allows and final
    # hard denies explicitly bind all three read operations.
    denied_roots = tuple(_normalized(root) for root in ws.values())
    for root in allowed:
        for ancestor in Path(root).resolve().parents:
            if any(_normalized(ancestor).is_relative_to(denied) for denied in denied_roots):
                rules.append(f'(allow file-read-metadata {_paths(ancestor, "literal")})')
        rules.append(f"(allow file-read* file-read-data file-read-metadata {_paths(root)})")
    for exe_path in runtime_literals:
        rules.append(f'(allow file-read* file-read-data file-read-metadata {_paths(exe_path, "literal")})')
    for root in (scratch, *write_roots):
        rules.append(f"(allow file-write* {_paths(root)})")
    rules.append('(allow file-write* (literal "/dev/null") (literal "/dev/zero"))')
    rules.append("(deny file-write-create (vnode-type SYMLINK))")
    rules.append(f"(deny file-read* file-read-data file-read-metadata file-write* {_paths(coco_home)})")
    venv = coco_home / "venv"
    if not venv.is_symlink() and any(_normalized(root).is_relative_to(_normalized(venv))
                                     for root in (sys.prefix, Path(sys.executable).parent.parent)):
        rules.append(f"(allow file-read* file-read-data file-read-metadata {_paths(venv)})")
        rules.append(f'(allow file-read-metadata {_paths(coco_home, "literal")})')
    for root in (ws["vault_path"], ws["local_private_vault_path"]):
        rules.append(f"(deny file-read* file-read-data file-read-metadata file-write* {_paths(root)})")
    rules.extend(_private_read_denials())
    if oracle_root is not None:
        rules.append(f"(deny file-read* file-read-data file-read-metadata file-write* {_paths(oracle_root)})")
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
