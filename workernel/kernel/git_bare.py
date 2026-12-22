"""Git plumbing through config-free metadata views; no source delegation."""

import errno
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path

from workernel.errors import WorKernelError
from workernel.fence.home_layout import control_plane_tmp_dir
from workernel.fence.projection import _relative, _owned, _snapshot, _open_directory, _ensure_directory, scan_tree_manifest

_FLAGS = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
          "-c", "protocol.allow=never", "-c", "core.sshCommand=/usr/bin/false",
          "-c", "core.attributesFile=/dev/null", "-c", "diff.external=",
          "-c", "core.pager=cat", "-c", "maintenance.auto=false", "-c", "gc.auto=0"]


def _env():
    return {"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_ATTR_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_AUTHOR_NAME": "WorKernel", "GIT_AUTHOR_EMAIL": "kernel@workernel.local",
            "GIT_COMMITTER_NAME": "WorKernel", "GIT_COMMITTER_EMAIL": "kernel@workernel.local",
            "LC_ALL": "C"}


def _execute(args, *, cwd=None, input=None, index_file=None):
    env = _env()
    if index_file is not None:
        env["GIT_INDEX_FILE"] = str(Path(index_file).absolute())
    return subprocess.run(["/usr/bin/git", "--no-pager", *_FLAGS, *args], cwd=cwd,
                          env=env, input=input, capture_output=True, check=True, timeout=60)


def _metadata(source, target):
    """Copy only refs/HEAD/index. Config, hooks, info attributes never enter view."""
    from workernel.fence.projection import _open_directory, _NOFOLLOW
    fd = _open_directory(source)
    try:
        for name in ("HEAD", "packed-refs", "index", "shallow"):
            try:
                src = os.open(name, os.O_RDONLY | os.O_NONBLOCK | _NOFOLLOW, dir_fd=fd)
            except FileNotFoundError:
                continue
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise WorKernelError("UNSUPPORTED_FILE_TYPE", "Git metadata must not be a symlink") from exc
                raise
            with os.fdopen(src, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise WorKernelError("UNSUPPORTED_FILE_TYPE", "Git metadata must be a single-link regular file")
                (target / name).write_bytes(stream.read())
        refs = source / "refs"
        if os.path.lexists(refs):
            _snapshot(refs, target / "refs")
    finally:
        os.close(fd)


class CleanGitExecutor:
    @staticmethod
    def run_git(repo, *args, input=None, index_file=None, coco_home=None):
        # No arbitrary Git subcommands or global options capable of spawning delegates.
        if not args or args[0] not in {"status", "diff", "show", "rev-parse", "ls-tree", "cat-file",
                                      "hash-object", "read-tree", "update-index", "write-tree", "commit-tree"}:
            raise WorKernelError("UNSAFE_GIT_COMMAND", "Only kernel Git plumbing is permitted")
        if any(a in {"--ext-diff", "--textconv", "--filters"} for a in args):
            raise WorKernelError("UNSAFE_GIT_COMMAND", "Git delegates are disabled")
        repo = Path(repo).absolute()
        source = repo / ".git" if (repo / ".git").exists() else repo
        if not source.is_dir() or source.is_symlink():
            raise WorKernelError("UNSUPPORTED_FILE_TYPE", "Expected a physical Git directory")
        objects = source / "objects"
        try:
            os.close(_open_directory(objects))
            if os.path.lexists(objects / "info"):
                os.close(_open_directory(objects / "info"))
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise WorKernelError("UNSUPPORTED_FILE_TYPE", "Git object directories must not contain symlinks") from exc
            raise
        for name in ("alternates", "http-alternates"):
            if os.path.lexists(objects / "info" / name):
                raise WorKernelError("UNSAFE_GIT_COMMAND", "External object stores are not admitted")
        with tempfile.TemporaryDirectory(prefix="wk-git-", dir=control_plane_tmp_dir(coco_home)) as td:
            view = Path(td)
            (view / "objects").symlink_to(objects)
            (view / "refs").mkdir()
            _metadata(source, view)
            bare = source == repo
            (view / "config").write_text(f"[core]\n\tbare = {'true' if bare else 'false'}\n")
            argv = [f"--git-dir={view}"]
            if not bare:
                argv.append(f"--work-tree={repo}")
            return _execute([*argv, *args], cwd=repo, input=input, index_file=index_file)


def _oid(value):
    if not re.fullmatch(r"[0-9a-f]{40}", value):
        raise WorKernelError("INVALID_OBJECT_ID", "Expected a full SHA-1 object ID")
    return value


def _tree(repo, commit, *, coco_home=None):
    raw = CleanGitExecutor.run_git(repo, "ls-tree", "-rz", _oid(commit), coco_home=coco_home).stdout
    result = {}
    for record in raw.split(b"\0"):
        if not record:
            continue
        header, name = record.split(b"\t", 1)
        mode, kind, oid = header.decode().split()
        rel = os.fsdecode(name)
        _relative(rel)
        result[rel] = (mode, oid)
    return result


class PrivateBareRepo:
    @staticmethod
    def mirror_from_source(source_repo, bare_repo, *, coco_home=None) -> str:
        source = Path(source_repo).absolute()
        source = source / ".git" if (source / ".git").exists() else source
        target = Path(bare_repo)
        os.close(_ensure_directory(target.parent))
        target.mkdir(mode=0o700, exist_ok=False)
        os.close(_ensure_directory(target, private=True))
        _execute(["init", "--bare", "--template=", str(target.absolute())])
        # Copy only objects/refs, never source config or executable hooks.
        objects = source / "objects"
        for name in ("alternates", "http-alternates"):
            if os.path.lexists(objects / "info" / name):
                raise WorKernelError("UNSAFE_GIT_COMMAND", "External object stores are not admitted")
        _snapshot(objects, target / "objects")
        _metadata(source, target)
        head = CleanGitExecutor.run_git(target, "rev-parse", "--verify", "HEAD^{commit}", coco_home=coco_home).stdout.decode().strip()
        return _oid(head)

    @staticmethod
    def commit_tree_from_sealed(bare_repo, base_commit, sealed_dir, owned_paths, message, track=None, *, coco_home=None) -> str:
        scopes = [_relative(p) for p in owned_paths]
        baseline = _tree(bare_repo, base_commit, coco_home=coco_home)
        sealed = Path(sealed_dir)
        # Freeze a private snapshot for all subsequent reads, validating it against the source.
        with tempfile.TemporaryDirectory(prefix="wk-commit-", dir=control_plane_tmp_dir(coco_home)) as td:
            snapshot = Path(td) / "sealed"
            snapshot.mkdir(mode=0o700)
            first = _snapshot(sealed, snapshot)
            if first != scan_tree_manifest(sealed):
                raise WorKernelError("CONCURRENT_MUTATION_DURING_SEAL", "Sealed tree changed")
            entries = {}
            for rel, meta in first.items():
                blob = CleanGitExecutor.run_git(bare_repo, "hash-object", "-w", "--stdin", "--no-filters",
                                                input=(snapshot / rel).read_bytes(), coco_home=coco_home).stdout.decode().strip()
                entries[rel] = (meta["git_mode"], blob)
                if not _owned(rel, scopes) and baseline.get(rel) != entries[rel]:
                    raise WorKernelError("PATH_SCOPE_VIOLATION", "Unowned content changed", {"path": rel})
            for rel, entry in baseline.items():
                holdout = tuple(part.lower() for part in _relative(rel).parts[:2]) == ("tests", "holdout")
                if track != "test" and holdout and rel not in entries:
                    continue
                if not _owned(rel, scopes) and entries.get(rel) != entry:
                    raise WorKernelError("PATH_SCOPE_VIOLATION", "Unowned content deleted or changed", {"path": rel})
            index = Path(td) / "index"
            run = lambda *a, **kw: CleanGitExecutor.run_git(bare_repo, *a, index_file=index, coco_home=coco_home, **kw)
            run("read-tree", _oid(base_commit))
            changes = []
            for rel in sorted(baseline.keys() | entries.keys()):
                holdout = tuple(part.lower() for part in _relative(rel).parts[:2]) == ("tests", "holdout")
                if not _owned(rel, scopes) or (track != "test" and holdout):
                    continue
                mode, oid = entries.get(rel, ("0", "0" * 40))
                changes.append(f"{mode} {oid}\t".encode() + os.fsencode(rel) + b"\0")
            if changes:
                run("update-index", "-z", "--index-info", input=b"".join(changes))
            tree = run("write-tree").stdout.decode().strip()
            return run("commit-tree", tree, "-p", base_commit, input=message.encode()).stdout.decode().strip()
