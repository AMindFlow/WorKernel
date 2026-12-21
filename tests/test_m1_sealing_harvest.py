"""Red-team & property tests for WorKernel M1 1c projection, O_NOFOLLOW_ANY scan, and SEALING harvest.

Covers:
- WK-FENCE-003: 1c role-filtered projection strips .git & tests/holdout/** for non-test
  tracks (business/cicd), preserves tests/holdout/** for test track, st_nlink == 1.
- WK-M0-001 / WK-FENCE-005: scan_tree_manifest uses Darwin O_NOFOLLOW_ANY single flag
  (never invalid O_NOFOLLOW | O_NOFOLLOW_ANY), rejects leaf symlinks, intermediate
  parent directory symlinks, hardlinks (st_nlink > 1), and FIFOs with UNSUPPORTED_FILE_TYPE.
- WK-FENCE-005: Two-pass quiescent seal_and_harvest detects concurrent mutation during
  before_rescan_hook (including open writable FD mutation) -> CONCURRENT_MUTATION_DURING_SEAL,
  detects out-of-scope edits -> PATH_SCOPE_VIOLATION, and commits sealed/ byte-for-byte
  into daemon-private bare repo while preserving unprojected unowned holdout files.
- Hypothesis property tests for owned_paths prefix collision and path-traversal rejection.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

from workernel.errors import WorKernelError
from workernel.fence.projection import (
    project_workspace,
    scan_tree_manifest,
    seal_and_harvest,
)
from workernel.kernel.git_bare import CleanGitExecutor, PrivateBareRepo


O_NOFOLLOW_DARWIN = getattr(os, "O_NOFOLLOW", 0x0100)
O_NOFOLLOW_ANY_DARWIN = getattr(os, "O_NOFOLLOW_ANY", 0x20000000)


# ---------------------------------------------------------------------------
# Hermetic git & temp helpers
# ---------------------------------------------------------------------------


def _short_tmp_dir(prefix: str = "wk_seal_") -> tempfile.TemporaryDirectory[str]:
    base = "/private/tmp" if Path("/private/tmp").exists() else None
    return tempfile.TemporaryDirectory(dir=base, prefix=prefix)


def _clean_git_env() -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": "WorKernel Test",
        "GIT_AUTHOR_EMAIL": "test@workernel.local",
        "GIT_COMMITTER_NAME": "WorKernel Test",
        "GIT_COMMITTER_EMAIL": "test@workernel.local",
    }


def _git_setup(repo_dir: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo_dir,
        env=_clean_git_env(),
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _create_sample_bare_repo(root: Path) -> tuple[Path, str]:
    """Create a source repo with src/, docs/, tests/unit/, and tests/holdout/, then mirror."""
    src_repo = root / "source_repo"
    src_repo.mkdir()
    _git_setup(src_repo, "init", "-b", "main")

    files = {
        "README.md": b"# Sample Repo\n",
        "src/app.py": b"def add(a, b):\n    return a + b\n",
        "src/legacy.py": b"OLD = True\n",
        "src_evil/trap.py": b"TRAP = 1\n",
        "tests/unit/test_add.py": b"def test_add():\n    assert True\n",
        "tests/holdout/oracle_secret.py": b"SECRET_ORACLE = 'DO_NOT_LEAK'\n",
        "tests/holdout/nested/hidden.txt": b"NESTED_HOLDOUT_DATA\n",
    }
    for rel, content in files.items():
        p = src_repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)

    _git_setup(src_repo, "add", ".")
    _git_setup(src_repo, "commit", "-m", "seed repo")
    head_oid = _git_setup(src_repo, "rev-parse", "HEAD")

    bare_repo = root / "private.git"
    mirrored_oid = PrivateBareRepo.mirror_from_source(src_repo, bare_repo)
    assert mirrored_oid == head_oid
    return bare_repo, head_oid


def _git_show_bytes(bare_repo: Path, commit_oid: str, relpath: str) -> bytes:
    res = CleanGitExecutor.run_git(bare_repo, "show", f"{commit_oid}:{relpath}")
    out = res.stdout
    return out if isinstance(out, bytes) else out.encode("utf-8")


# ---------------------------------------------------------------------------
# 1. 1c role-filtered projection tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("track", ["business", "cicd"])
def test_project_workspace_strips_git_and_holdout_for_non_test_tracks(track: str) -> None:
    with _short_tmp_dir("wk_proj_") as td:
        root = Path(td).resolve()
        bare_repo, head_oid = _create_sample_bare_repo(root)
        box_dir = root / f"box_{track}"

        ws = project_workspace(bare_repo, head_oid, box_dir, track=track)
        assert ws.is_dir()
        assert not (ws / ".git").exists()
        assert not (box_dir / ".git").exists()

        # Non-test tracks MUST NOT receive tests/holdout/**.
        assert not (ws / "tests" / "holdout").exists()
        assert not (ws / "tests" / "holdout" / "oracle_secret.py").exists()
        assert not (ws / "tests" / "holdout" / "nested" / "hidden.txt").exists()

        # Normal files ARE projected byte-for-byte with st_nlink == 1.
        assert (ws / "src" / "app.py").read_bytes() == b"def add(a, b):\n    return a + b\n"
        assert (ws / "tests" / "unit" / "test_add.py").read_bytes() == b"def test_add():\n    assert True\n"

        for p in ws.rglob("*"):
            assert p.name != ".git"
            assert not p.is_symlink()
            if p.is_file():
                st_info = os.lstat(p)
                assert st_info.st_nlink == 1, f"Projected file must have st_nlink == 1: {p}"


def test_project_workspace_keeps_holdout_for_test_track_still_strips_git() -> None:
    with _short_tmp_dir("wk_proj_test_") as td:
        root = Path(td).resolve()
        bare_repo, head_oid = _create_sample_bare_repo(root)
        box_dir = root / "box_test"

        ws = project_workspace(bare_repo, head_oid, box_dir, track="test")
        assert not (ws / ".git").exists()
        assert (ws / "tests" / "holdout" / "oracle_secret.py").read_bytes() == b"SECRET_ORACLE = 'DO_NOT_LEAK'\n"
        assert (ws / "tests" / "holdout" / "nested" / "hidden.txt").read_bytes() == b"NESTED_HOLDOUT_DATA\n"
        assert os.lstat(ws / "tests" / "holdout" / "oracle_secret.py").st_nlink == 1


# ---------------------------------------------------------------------------
# 2. scan_tree_manifest: Darwin O_NOFOLLOW_ANY & unsupported file types
# ---------------------------------------------------------------------------


def test_scan_tree_manifest_accepts_regular_files_without_invalid_darwin_flag_combo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _short_tmp_dir("wk_scan_ok_") as td:
        ws = Path(td).resolve() / "ws"
        (ws / "a" / "b").mkdir(parents=True)
        (ws / "a" / "b" / "data.bin").write_bytes(b"\x00\x01hello\xff")
        (ws / "top.txt").write_text("top\n", encoding="utf-8")

        observed_flags: list[int] = []
        orig_open = os.open

        def spy_open(path: object, flags: int, *args: object, **kwargs: object) -> int:
            observed_flags.append(flags)
            return orig_open(path, flags, *args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(os, "open", spy_open)
        manifest = scan_tree_manifest(ws)

        assert set(manifest.keys()) == {"a/b/data.bin", "top.txt"}
        if sys.platform == "darwin":
            # WK-M0-001: NEVER combine O_NOFOLLOW | O_NOFOLLOW_ANY (returns EINVAL on Darwin 27.2).
            bad_combo = O_NOFOLLOW_DARWIN | O_NOFOLLOW_ANY_DARWIN
            for fl in observed_flags:
                assert (fl & bad_combo) != bad_combo, (
                    f"Darwin 27.2 forbids combining O_NOFOLLOW | O_NOFOLLOW_ANY: flags={hex(fl)}"
                )


def test_scan_tree_manifest_rejects_leaf_symlink() -> None:
    with _short_tmp_dir("wk_scan_leaf_") as td:
        root = Path(td).resolve()
        outside = root / "secret.txt"
        outside.write_text("SECRET", encoding="utf-8")
        ws = root / "ws"
        ws.mkdir()
        (ws / "ok.txt").write_text("ok", encoding="utf-8")
        os.symlink(outside, ws / "evil_leaf.txt")

        with pytest.raises(WorKernelError) as exc:
            scan_tree_manifest(ws)
        assert exc.value.code == "UNSUPPORTED_FILE_TYPE"


def test_scan_tree_manifest_rejects_intermediate_parent_dir_symlink() -> None:
    with _short_tmp_dir("wk_scan_parent_") as td:
        root = Path(td).resolve()
        outside_dir = root / "outside_dir"
        outside_dir.mkdir()
        (outside_dir / "leak.txt").write_text("LEAKED", encoding="utf-8")

        ws = root / "ws"
        (ws / "sub").mkdir(parents=True)
        os.symlink(outside_dir, ws / "sub" / "linked_parent")

        with pytest.raises(WorKernelError) as exc:
            scan_tree_manifest(ws)
        assert exc.value.code == "UNSUPPORTED_FILE_TYPE"


def test_scan_tree_manifest_rejects_hardlinks_external_and_internal() -> None:
    with _short_tmp_dir("wk_scan_hl_") as td:
        root = Path(td).resolve()

        # External hardlink (file outside workspace linked inside).
        outside = root / "outside.txt"
        outside.write_text("SHARED_INODE", encoding="utf-8")
        ws1 = root / "ws1"
        ws1.mkdir()
        os.link(outside, ws1 / "hardlink.txt")
        assert os.lstat(ws1 / "hardlink.txt").st_nlink == 2

        with pytest.raises(WorKernelError) as exc1:
            scan_tree_manifest(ws1)
        assert exc1.value.code == "UNSUPPORTED_FILE_TYPE"

        # Internal hardlink (two paths in workspace sharing one inode).
        ws2 = root / "ws2"
        ws2.mkdir()
        (ws2 / "a.txt").write_text("INTERNAL_SHARED", encoding="utf-8")
        os.link(ws2 / "a.txt", ws2 / "b.txt")
        assert os.lstat(ws2 / "a.txt").st_nlink == 2

        with pytest.raises(WorKernelError) as exc2:
            scan_tree_manifest(ws2)
        assert exc2.value.code == "UNSUPPORTED_FILE_TYPE"


def test_scan_tree_manifest_rejects_fifo_special_file() -> None:
    with _short_tmp_dir("wk_scan_fifo_") as td:
        ws = Path(td).resolve() / "ws"
        ws.mkdir()
        (ws / "regular.txt").write_text("ok", encoding="utf-8")
        os.mkfifo(ws / "evil.fifo")

        with pytest.raises(WorKernelError) as exc:
            scan_tree_manifest(ws)
        assert exc.value.code == "UNSUPPORTED_FILE_TYPE"


# ---------------------------------------------------------------------------
# 3. seal_and_harvest: concurrent mutation, scope violations, and E2E commit
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mutation_kind",
    [
        "overwrite_different_len",
        "overwrite_same_len",
        "open_writable_fd_write",
        "create_new_file",
        "delete_existing_file",
    ],
)
def test_seal_and_harvest_detects_concurrent_mutation_during_seal(mutation_kind: str) -> None:
    with _short_tmp_dir("wk_toctou_") as td:
        root = Path(td).resolve()
        ws = root / "workspace"
        (ws / "src").mkdir(parents=True)
        target = ws / "src" / "app.py"
        target.write_bytes(b"VAL = 1000\n")
        extra = ws / "src" / "extra.py"
        extra.write_bytes(b"EXTRA = 1\n")

        base_manifest = scan_tree_manifest(ws)
        # Apply an authorized edit before sealing.
        target.write_bytes(b"VAL = 2000\n")

        sealed_dir = root / "sealed"
        open_fh = None
        if mutation_kind == "open_writable_fd_write":
            # Simulate a rogue process holding an already-open writable FD across seal.
            open_fh = open(target, "r+b")

        def mutate_before_rescan() -> None:
            if mutation_kind == "overwrite_different_len":
                target.write_bytes(b"VAL = 999999999 # MUTATED\n")
            elif mutation_kind == "overwrite_same_len":
                # Identical byte length (11 bytes) as b"VAL = 2000\n".
                target.write_bytes(b"VAL = 9999\n")
            elif mutation_kind == "open_writable_fd_write":
                assert open_fh is not None
                open_fh.seek(0)
                open_fh.write(b"VAL = 7777\n")
                open_fh.flush()
                os.fsync(open_fh.fileno())
            elif mutation_kind == "create_new_file":
                (ws / "src" / "sneaky.py").write_bytes(b"SNEAKY = True\n")
            elif mutation_kind == "delete_existing_file":
                extra.unlink()

        try:
            with pytest.raises(WorKernelError) as exc:
                seal_and_harvest(
                    ws,
                    sealed_dir,
                    base_manifest,
                    owned_paths=["src/"],
                    before_rescan_hook=mutate_before_rescan,
                )
            assert exc.value.code == "CONCURRENT_MUTATION_DURING_SEAL"
        finally:
            if open_fh is not None:
                open_fh.close()


@pytest.mark.parametrize("violation_kind", ["modify", "add", "delete", "sibling_prefix"])
def test_seal_and_harvest_rejects_out_of_scope_edits(violation_kind: str) -> None:
    with _short_tmp_dir("wk_scope_") as td:
        root = Path(td).resolve()
        ws = root / "workspace"
        (ws / "src").mkdir(parents=True)
        (ws / "src_evil").mkdir(parents=True)
        (ws / "docs").mkdir(parents=True)
        (ws / "src" / "app.py").write_text("ok = 1\n", encoding="utf-8")
        (ws / "src_evil" / "trap.py").write_text("trap = 1\n", encoding="utf-8")
        (ws / "docs" / "guide.md").write_text("guide\n", encoding="utf-8")

        base_manifest = scan_tree_manifest(ws)

        if violation_kind == "modify":
            (ws / "docs" / "guide.md").write_text("TAMPERED\n", encoding="utf-8")
        elif violation_kind == "add":
            (ws / "docs" / "injected.md").write_text("INJECTED\n", encoding="utf-8")
        elif violation_kind == "delete":
            (ws / "docs" / "guide.md").unlink()
        elif violation_kind == "sibling_prefix":
            (ws / "src_evil" / "trap.py").write_text("ESCAPED_PREFIX\n", encoding="utf-8")

        sealed_dir = root / "sealed"
        with pytest.raises(WorKernelError) as exc:
            seal_and_harvest(ws, sealed_dir, base_manifest, owned_paths=["src"])
        assert exc.value.code == "PATH_SCOPE_VIOLATION"


def test_seal_and_harvest_end_to_end_commits_byte_for_byte_and_preserves_holdout() -> None:
    with _short_tmp_dir("wk_e2e_seal_") as td:
        root = Path(td).resolve()
        bare_repo, base_oid = _create_sample_bare_repo(root)

        # Business track projection omits tests/holdout/**.
        box_dir = root / "box_biz"
        ws = project_workspace(bare_repo, base_oid, box_dir, track="business")
        base_manifest = scan_tree_manifest(ws)

        # Perform valid in-scope edits inside src/: modify, add (binary bytes too!), delete.
        new_app_bytes = b"def add(a, b):\n    return a + b + 0  # harvested\n"
        new_bin_bytes = bytes(range(256))
        (ws / "src" / "app.py").write_bytes(new_app_bytes)
        (ws / "src" / "payload.bin").write_bytes(new_bin_bytes)
        (ws / "src" / "legacy.py").unlink()

        sealed_dir = root / "sealed_biz"
        result = seal_and_harvest(ws, sealed_dir, base_manifest, owned_paths=["src/"])
        assert isinstance(result, dict)

        # Verify sealed_dir contains exact bytes and regular files only (st_nlink == 1).
        assert (sealed_dir / "src" / "app.py").read_bytes() == new_app_bytes
        assert (sealed_dir / "src" / "payload.bin").read_bytes() == new_bin_bytes
        assert not (sealed_dir / "src" / "legacy.py").exists()
        assert os.lstat(sealed_dir / "src" / "app.py").st_nlink == 1

        # Commit sealed tree into private bare repo.
        new_oid = PrivateBareRepo.commit_tree_from_sealed(
            bare_repo,
            base_oid,
            sealed_dir,
            owned_paths=["src/"],
            message="M1 sealed harvest",
        )
        assert new_oid != base_oid
        assert len(new_oid) == 40

        # Byte-for-byte identical in bare repo.
        assert _git_show_bytes(bare_repo, new_oid, "src/app.py") == new_app_bytes
        assert _git_show_bytes(bare_repo, new_oid, "src/payload.bin") == new_bin_bytes

        # Deleted owned file is absent in new commit.
        ls_tree = CleanGitExecutor.run_git(bare_repo, "ls-tree", "-r", "--name-only", new_oid)
        committed_files = set(
            (ls_tree.stdout.decode("utf-8") if isinstance(ls_tree.stdout, bytes) else ls_tree.stdout).splitlines()
        )
        assert "src/legacy.py" not in committed_files
        assert "src/app.py" in committed_files
        assert "src/payload.bin" in committed_files

        # Unowned files — INCLUDING unprojected tests/holdout/** — MUST remain preserved!
        assert "tests/holdout/oracle_secret.py" in committed_files
        assert (
            _git_show_bytes(bare_repo, new_oid, "tests/holdout/oracle_secret.py")
            == b"SECRET_ORACLE = 'DO_NOT_LEAK'\n"
        )
        assert _git_show_bytes(bare_repo, new_oid, "README.md") == b"# Sample Repo\n"


def test_commit_tree_from_sealed_rejects_direct_unowned_tampering() -> None:
    """Even if caller bypasses seal_and_harvest, commit_tree_from_sealed validates owned_paths."""
    with _short_tmp_dir("wk_bare_scope_") as td:
        root = Path(td).resolve()
        bare_repo, base_oid = _create_sample_bare_repo(root)
        box_dir = root / "box"
        ws = project_workspace(bare_repo, base_oid, box_dir, track="business")

        # Tamper with an unowned file directly in ws and pass ws as sealed_dir.
        (ws / "README.md").write_bytes(b"TAMPERED_README\n")
        with pytest.raises(WorKernelError) as exc:
            PrivateBareRepo.commit_tree_from_sealed(
                bare_repo,
                base_oid,
                ws,
                owned_paths=["src/"],
                message="should be rejected",
            )
        assert exc.value.code == "PATH_SCOPE_VIOLATION"

        # Path-traversal owned_paths must also be rejected.
        with pytest.raises(WorKernelError) as exc_trav:
            PrivateBareRepo.commit_tree_from_sealed(
                bare_repo,
                base_oid,
                ws,
                owned_paths=["src/../README.md"],
                message="traversal should be rejected",
            )
        assert exc_trav.value.code == "PATH_SCOPE_VIOLATION"


# ---------------------------------------------------------------------------
# 4. Hypothesis property tests for owned_paths prefix & traversal rejection
# ---------------------------------------------------------------------------

_SEGMENT = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz0123456789",
    min_size=1,
    max_size=8,
)
_SIBLING_SUFFIX = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz0123456789_-",
    min_size=1,
    max_size=6,
)


@settings(max_examples=25, deadline=None)
@given(
    owned_dir=_SEGMENT,
    sibling_suffix=_SIBLING_SUFFIX,
    fname=_SEGMENT,
    trailing_slash=st.booleans(),
)
def test_property_sibling_prefix_always_rejected(
    owned_dir: str,
    sibling_suffix: str,
    fname: str,
    trailing_slash: bool,
) -> None:
    """Any edit under '<owned_dir><suffix>/<fname>' MUST be rejected when only '<owned_dir>' is owned."""
    sibling_dir = f"{owned_dir}{sibling_suffix}"
    owned_spec = f"{owned_dir}/" if trailing_slash else owned_dir

    with _short_tmp_dir("wk_hyp_sib_") as td:
        root = Path(td).resolve()
        ws = root / "ws"
        (ws / owned_dir).mkdir(parents=True)
        (ws / owned_dir / "keep.txt").write_text("ok", encoding="utf-8")
        base_manifest = scan_tree_manifest(ws)

        # Mutate strictly in the sibling-prefix directory.
        (ws / sibling_dir).mkdir(parents=True)
        (ws / sibling_dir / f"{fname}.txt").write_text("evil", encoding="utf-8")

        with pytest.raises(WorKernelError) as exc:
            seal_and_harvest(ws, root / "sealed", base_manifest, owned_paths=[owned_spec])
        assert exc.value.code == "PATH_SCOPE_VIOLATION"


@settings(max_examples=25, deadline=None)
@given(
    base_dir=_SEGMENT,
    victim_dir=_SEGMENT,
    fname=_SEGMENT,
    traversal_style=st.sampled_from(["parent_dotdot", "leading_dotdot", "absolute"]),
)
def test_property_traversal_owned_paths_never_authorize_escape(
    base_dir: str,
    victim_dir: str,
    fname: str,
    traversal_style: str,
) -> None:
    """Path-traversal or absolute owned_paths patterns MUST NOT authorize edits outside safe scope."""
    if victim_dir == base_dir:
        victim_dir = f"{victim_dir}x"

    if traversal_style == "parent_dotdot":
        malicious_owned = f"{base_dir}/../{victim_dir}"
    elif traversal_style == "leading_dotdot":
        malicious_owned = f"../{victim_dir}"
    else:
        malicious_owned = f"/{victim_dir}"

    with _short_tmp_dir("wk_hyp_trav_") as td:
        root = Path(td).resolve()
        ws = root / "ws"
        (ws / base_dir).mkdir(parents=True)
        (ws / victim_dir).mkdir(parents=True)
        (ws / victim_dir / f"{fname}.txt").write_text("before", encoding="utf-8")
        base_manifest = scan_tree_manifest(ws)

        (ws / victim_dir / f"{fname}.txt").write_text("after", encoding="utf-8")

        with pytest.raises(WorKernelError) as exc:
            seal_and_harvest(ws, root / "sealed", base_manifest, owned_paths=[malicious_owned])
        assert exc.value.code == "PATH_SCOPE_VIOLATION"


@settings(max_examples=20, deadline=None)
@given(
    owned_dir=_SEGMENT,
    nested_sub=_SEGMENT,
    fname=_SEGMENT,
    payload=st.binary(min_size=0, max_size=128),
)
def test_property_valid_in_scope_nested_edits_always_harvest(
    owned_dir: str,
    nested_sub: str,
    fname: str,
    payload: bytes,
) -> None:
    """Any valid edit strictly inside '<owned_dir>/<nested_sub>/<fname>' succeeds byte-for-byte."""
    with _short_tmp_dir("wk_hyp_ok_") as td:
        root = Path(td).resolve()
        ws = root / "ws"
        (ws / owned_dir).mkdir(parents=True)
        (ws / owned_dir / "seed.txt").write_bytes(b"seed")
        base_manifest = scan_tree_manifest(ws)

        target = ws / owned_dir / nested_sub / f"{fname}.dat"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)

        sealed_dir = root / "sealed"
        seal_and_harvest(ws, sealed_dir, base_manifest, owned_paths=[owned_dir])
        assert (sealed_dir / owned_dir / nested_sub / f"{fname}.dat").read_bytes() == payload
