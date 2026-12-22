"""Role-filtered exports and descriptor-anchored, double-scan harvesting."""

import errno
import hashlib
import os
import stat
import sys
from pathlib import Path, PurePosixPath

from workernel.errors import WorKernelError

O_NOFOLLOW_ANY = 0x20000000
AT_FDCWD = -2
_NOFOLLOW = O_NOFOLLOW_ANY if sys.platform == "darwin" else os.O_NOFOLLOW


def _relative(value):
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or ".." in path.parts or ".git" in tuple(part.lower() for part in path.parts) or "\0" in str(value):
        raise WorKernelError("PATH_SCOPE_VIOLATION", "Unsafe relative path", {"path": str(value)})
    return path


def _owned(path, scopes):
    rel = _relative(path)
    return any(rel == scope or scope in rel.parents for scope in scopes)


def _open_directory(path):
    """Open every component without following links, including on non-Darwin."""
    path = Path(path).absolute()
    fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW)
    try:
        for part in path.parts[1:]:
            new = os.open(part, os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = new
        return fd
    except BaseException:
        os.close(fd)
        raise


def _ensure_directory(path, *, private=False):
    """Create missing components with private modes and reject linked ancestors."""
    path = Path(path).absolute()
    if ".." in path.parts:
        raise WorKernelError("PATH_SCOPE_VIOLATION", "Parent traversal is not permitted")
    fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW)
    try:
        for part in path.parts[1:]:
            created = False
            try:
                os.mkdir(part, 0o700, dir_fd=fd)
                created = True
            except FileExistsError:
                pass
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
            if created:
                os.fchmod(fd, 0o700)
        if private:
            os.fchmod(fd, 0o700)
        return os.dup(fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise WorKernelError("SYMLINK_NOT_ALLOWED", "Directory paths must not contain symlinks") from exc
        raise
    finally:
        os.close(fd)


def _snapshot(root, copy_to=None):
    manifest = {}

    def walk(fd, prefix):
        for name in sorted(os.listdir(fd)):
            rel = f"{prefix}/{name}" if prefix else name
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW, dir_fd=fd)
                try:
                    walk(child, rel)
                finally:
                    os.close(child)
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise WorKernelError("UNSUPPORTED_FILE_TYPE", "Only single-link regular files are accepted", {"path": rel})
            file_fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | _NOFOLLOW, dir_fd=fd)
            with os.fdopen(file_fd, "rb") as source:
                before = os.fstat(source.fileno())
                if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
                    raise WorKernelError("UNSUPPORTED_FILE_TYPE", "File changed type", {"path": rel})
                digest = hashlib.sha256()
                dest = None
                try:
                    if copy_to is not None:
                        target = copy_to / rel
                        os.close(_ensure_directory(target.parent))
                        dest = target.open("xb")
                    while chunk := source.read(1024 * 1024):
                        digest.update(chunk)
                        if dest is not None:
                            dest.write(chunk)
                    after = os.fstat(source.fileno())
                finally:
                    if dest is not None:
                        dest.close()
                fields = lambda s: (s.st_dev, s.st_ino, s.st_mode, s.st_nlink, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
                if fields(info) != fields(before) or fields(before) != fields(after):
                    raise WorKernelError("CONCURRENT_MUTATION_DURING_SEAL", "File changed during read", {"path": rel})
                mode = "100755" if before.st_mode & 0o111 else "100644"
                if copy_to is not None:
                    os.chmod(copy_to / rel, 0o700 if mode == "100755" else 0o600)
                manifest[rel] = dict(git_mode=mode, ino=before.st_ino, size=before.st_size,
                                     mtime_ns=before.st_mtime_ns, ctime_ns=before.st_ctime_ns,
                                     sha256=digest.hexdigest())

    try:
        fd = _open_directory(root)
        try:
            walk(fd, "")
        finally:
            os.close(fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise WorKernelError("UNSUPPORTED_FILE_TYPE", "Symlink or non-directory in tree") from exc
        if exc.errno == errno.ENOENT:
            raise WorKernelError("CONCURRENT_MUTATION_DURING_SEAL", "Tree entry disappeared") from exc
        raise
    return manifest


def scan_tree_manifest(root) -> dict[str, dict]:
    return _snapshot(root)


def _content(manifest):
    return {path: {key: entry[key] for key in ("git_mode", "size", "sha256")}
            for path, entry in manifest.items()}


def seal_and_harvest(workspace_dir, sealed_dir, base_manifest, owned_paths, *, before_rescan_hook=None) -> dict:
    scopes = [_relative(path) for path in owned_paths]
    sealed = Path(sealed_dir)
    # Exclusive fresh private destination: never merge with stale/untrusted contents.
    parent_fd = _ensure_directory(sealed.parent)
    try:
        os.mkdir(sealed.name, 0o700, dir_fd=parent_fd)
        os.close(_ensure_directory(sealed, private=True))
    finally:
        os.close(parent_fd)
    first = scan_tree_manifest(workspace_dir)
    copied = _snapshot(workspace_dir, sealed)
    if before_rescan_hook is not None:
        before_rescan_hook()
    second = scan_tree_manifest(workspace_dir)
    sealed_manifest = scan_tree_manifest(sealed)
    if first != copied or first != second or _content(first) != _content(sealed_manifest):
        raise WorKernelError("CONCURRENT_MUTATION_DURING_SEAL", "Workspace did not remain quiescent")
    baseline, current = _content(base_manifest), _content(sealed_manifest)
    changed = sorted(p for p in baseline.keys() | current.keys() if baseline.get(p) != current.get(p))
    if any(not _owned(p, scopes) for p in changed):
        raise WorKernelError("PATH_SCOPE_VIOLATION", "Changes exceed owned paths", {"changed_paths": changed})
    return {"manifest": sealed_manifest, "changed_paths": changed, "sealed_dir": str(sealed)}


def project_workspace(bare_repo, commit_oid, box_dir, track, *, coco_home=None) -> Path:
    from workernel.kernel.git_bare import CleanGitExecutor, _tree

    if track not in {"test", "business", "cicd"}:
        raise WorKernelError("PATH_SCOPE_VIOLATION", "Unknown projection track")
    box = Path(box_dir).absolute()
    os.close(_ensure_directory(box))
    fd = _open_directory(box)
    try:
        os.mkdir("workspace", 0o700, dir_fd=fd)
        os.close(_ensure_directory(box / "workspace", private=True))
    finally:
        os.close(fd)
    workspace = box / "workspace"
    for rel, (mode, oid) in _tree(bare_repo, commit_oid, coco_home=coco_home).items():
        path = _relative(rel)
        if track != "test" and tuple(part.lower() for part in path.parts[:2]) == ("tests", "holdout"):
            continue
        if mode not in {"100644", "100755"}:
            raise WorKernelError("UNSUPPORTED_FILE_TYPE", "Projection requires regular blobs", {"path": rel})
        target = workspace / rel
        os.close(_ensure_directory(target.parent))
        with target.open("xb") as output:
            output.write(CleanGitExecutor.run_git(bare_repo, "cat-file", "blob", oid, coco_home=coco_home).stdout)
        target.chmod(0o700 if mode == "100755" else 0o600)
    return workspace
