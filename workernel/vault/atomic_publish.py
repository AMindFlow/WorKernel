"""Durable, exclusive publication; unsupported mounts fail closed."""

import ctypes
import errno
import hashlib
import json
import os
import stat
import sys
import uuid
from pathlib import Path

from workernel.errors import WorKernelError
from workernel.vault.jcs import canonicalize_jcs

AT_FDCWD = -2
RENAME_EXCL = 0x00000004
_UNSUPPORTED = (errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS)


def _open_directory(path, *, create=False):
    """Walk descriptor-relative directories without following any symlink."""
    path = Path(path).absolute()
    fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            if part == "..":
                raise WorKernelError("SYMLINK_NOT_ALLOWED", "Parent traversal is not allowed")
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            try:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise WorKernelError("SYMLINK_NOT_ALLOWED", "Vault directories must not be symlinks") from exc
                raise
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _reject_symlink(fd, name):
    try:
        mode = os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISREG(mode):
        raise WorKernelError("SYMLINK_NOT_ALLOWED", "Vault target must be a regular file")


def _read_file(fd, name, *, single_link=False):
    _reject_symlink(fd, name)
    opened = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(opened, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise WorKernelError("SYMLINK_NOT_ALLOWED", "Vault target must be a regular file")
        if single_link and info.st_nlink != 1:
            raise WorKernelError("SYMLINK_NOT_ALLOWED", "Vault knowledge must not contain hardlinks")
        return stream.read()


def _rename_exclusive(src, dst, *, dir_fd=AT_FDCWD):
    if sys.platform != "darwin":
        raise OSError(errno.ENOTSUP, "Darwin exclusive rename unavailable")
    fn = ctypes.CDLL(None, use_errno=True).renameatx_np
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    if fn(dir_fd, os.fsencode(src), dir_fd, os.fsencode(dst), RENAME_EXCL):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def _publish(fd, source, target):
    try:
        _rename_exclusive(source, target, dir_fd=fd)
        return "renameatx_np"
    except OSError as exc:
        if exc.errno not in _UNSUPPORTED:
            raise
    try:
        os.link(source, target, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
    except OSError as exc:
        if exc.errno in _UNSUPPORTED:
            raise WorKernelError("VAULT_MOUNT_ATOMIC_UNSUPPORTED", "Mount lacks exclusive atomic publication") from exc
        raise
    os.unlink(source, dir_fd=fd)
    return "link_unlink"


def _temporary(fd, content):
    name = ".tmp-" + uuid.uuid4().hex
    opened = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    try:
        with os.fdopen(opened, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        os.unlink(name, dir_fd=fd)
        raise
    return name


def _cleanup(fd, name):
    try:
        os.unlink(name, dir_fd=fd)
    except FileNotFoundError:
        pass


def _json_digest(content):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result
    # JCS parses JSON numbers as binary64, including integer-shaped float output.
    canonical = canonicalize_jcs(json.loads(content, object_pairs_hook=pairs, parse_int=float))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def check_mount_atomic_support(dir_path) -> dict:
    fd = _open_directory(dir_path)
    source = target = None
    try:
        source = _temporary(fd, b"probe")
        target = ".tmp-" + uuid.uuid4().hex
        method = _publish(fd, source, target)
        source = _temporary(fd, b"collision")
        try:
            _publish(fd, source, target)
        except FileExistsError:
            if _read_file(fd, target) != b"probe" or _read_file(fd, source) != b"collision":
                raise WorKernelError("VAULT_MOUNT_ATOMIC_UNSUPPORTED", "Mount violated exclusive publication")
        else:
            raise WorKernelError("VAULT_MOUNT_ATOMIC_UNSUPPORTED", "Mount overwrote an existing target")
        os.fsync(fd)
        return {"status": "supported", "method": method, "path": str(dir_path)}
    finally:
        for name in (source, target):
            if name is not None:
                _cleanup(fd, name)
        os.close(fd)


def atomic_publish_exclusive(target_path, content_bytes, *, is_machine_json=True) -> dict:
    target = Path(target_path)
    digest = _json_digest(content_bytes) if is_machine_json else hashlib.sha256(content_bytes).hexdigest()
    fd = _open_directory(target.parent)
    temporary = None
    try:
        _reject_symlink(fd, target.name)
        temporary = _temporary(fd, content_bytes)
        try:
            _publish(fd, temporary, target.name)
        except FileExistsError:
            _cleanup(fd, temporary)
            if is_machine_json:
                existing = _read_file(fd, target.name)
                try:
                    matches = _json_digest(existing) == digest
                except (ValueError, UnicodeError):
                    matches = False
                if matches:
                    os.fsync(fd)
                    return {"status": "idempotent_match", "path": str(target), "sha256": digest}
            raise WorKernelError("VAULT_IMMUTABLE_CONFLICT", "Immutable Vault object already has different content", {"path": str(target)})
        os.fsync(fd)
        return {"status": "published", "path": str(target), "sha256": digest}
    finally:
        if temporary is not None:
            _cleanup(fd, temporary)
        os.close(fd)
