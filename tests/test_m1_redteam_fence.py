"""Red-team security & fence tests for WorKernel M1 (WK-REQ-001, WK-REQ-002).

Covers:
- WK-FENCE-001: 0700 control-plane layout, anti-symlink COCO_HOME, lazy private vault
  non-creation, and MITNC-1.0 Claude/Anthropic rejection.
- WK-FENCE-002: Daemon-private bare repo & clean Git execution against planted
  malicious hooks, .git/config commands, and .gitattributes filters (0 triggers).
- WK-FENCE-003: Seatbelt host-fence and worker policy enforcement (cross-box,
  control-plane, .git writes, symlink creation -> EPERM/EACCES).
- WK-FENCE-004: Darwin LOCAL_PEERPID + 256-bit constant-time socket authentication
  against spoofed tokens, cross-attempt replay, and unauthorized peer PIDs.
- WK-SUB-001 / WK-SUB-002: Wave mode locking, Track-A auto-upgrade, native_trusted
  without fence rejection, Default-Deny unbound sessions, fork=True rejection,
  single-use btk replay rejection, transcript path denial, and active-room I/O mutex.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

from workernel.errors import WorKernelError
from workernel.fence.home_layout import init_coco_home
from workernel.fence.peer_auth import PrincipalAuthenticator, get_peer_pid
from workernel.fence.projection import project_workspace
from workernel.fence.seatbelt import (
    render_host_fence_profile,
    render_worker_profile,
    run_in_seatbelt,
)
from workernel.kernel.git_bare import CleanGitExecutor, PrivateBareRepo
from workernel.kernel.state_machine import KernelStateMachine
from workernel.kernel.storage import RuntimeStore


# ---------------------------------------------------------------------------
# Hermetic helpers (strictly under /private/tmp; never touch real user home)
# ---------------------------------------------------------------------------


def _short_tmp_dir(prefix: str = "wk_rf_") -> tempfile.TemporaryDirectory[str]:
    """Create a symlink-free, short temp dir under /private/tmp (AF_UNIX safe)."""
    base = "/private/tmp" if Path("/private/tmp").exists() else None
    return tempfile.TemporaryDirectory(dir=base, prefix=prefix)


def _clean_git_env() -> dict[str, str]:
    env = {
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
    return env


def _git_setup(repo_dir: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo_dir,
        env=_clean_git_env(),
        check=True,
        capture_output=True,
        text=True,
    )


def _extract_wave_id(wave: dict[str, Any]) -> str:
    wid = wave.get("wave_id") or wave.get("id")
    assert isinstance(wid, str) and wid, f"Expected wave_id in {wave!r}"
    return wid


def _extract_effective_track_mode(wave: dict[str, Any], track: str) -> str | None:
    """Locate the effective isolation mode for a track from create_wave output."""
    for key in (
        "effective_modes",
        "effective_isolation_modes",
        "track_modes",
        "tracks",
        "resolved_tracks",
    ):
        container = wave.get(key)
        if isinstance(container, dict) and track in container:
            val = container[track]
            if isinstance(val, str):
                return val
            if isinstance(val, dict):
                return val.get("effective_isolation_mode") or val.get("mode")
    if isinstance(wave.get("effective_isolation_mode"), str):
        return wave["effective_isolation_mode"]
    return None


def _seatbelt_probe_or_skip(cwd: Path) -> None:
    """Skip live Seatbelt tests ONLY if the outer host sandbox blocks sandbox-exec."""
    if sys.platform != "darwin":
        pytest.skip("Seatbelt sandbox-exec tests require macOS")
    probe_profile = "(version 1)\n(allow default)\n"
    try:
        proc = run_in_seatbelt(probe_profile, ["/usr/bin/true"], cwd=cwd, timeout=10.0)
    except WorKernelError as exc:
        if "SANDBOX" in exc.code.upper():
            pytest.skip(f"Outer sandbox blocks nested sandbox-exec: {exc}")
        raise
    if proc.returncode != 0:
        err = (
            proc.stderr.decode("utf-8", errors="replace")
            if isinstance(proc.stderr, bytes)
            else (proc.stderr or "")
        )
        if any(
            marker in err.lower()
            for marker in ("sandbox_apply", "operation not permitted", "not permitted")
        ):
            pytest.skip(f"Outer sandbox blocks nested sandbox-exec: {err.strip()}")
        pytest.fail(f"Minimal allow-default seatbelt probe failed unexpectedly: rc={proc.returncode}, stderr={err}")


def _run_py_expect_eperm(profile: str, code: str, cwd: Path) -> None:
    """Run Python snippet inside Seatbelt and assert OS blocked it with EPERM/EACCES."""
    wrapper = (
        "import errno, sys\n"
        "try:\n"
        + "\n".join(f"    {line}" for line in code.splitlines())
        + "\nexcept OSError as exc:\n"
        "    if exc.errno in (errno.EPERM, errno.EACCES):\n"
        "        sys.exit(42)\n"
        "    print(f'UNEXPECTED_ERRNO:{exc.errno}:{exc}', file=sys.stderr)\n"
        "    sys.exit(99)\n"
        "print('ACTION_SUCCEEDED_UNEXPECTEDLY', file=sys.stderr)\n"
        "sys.exit(0)\n"
    )
    proc = run_in_seatbelt(profile, [sys.executable, "-c", wrapper], cwd=cwd, timeout=15.0)
    stderr_txt = (
        proc.stderr.decode("utf-8", errors="replace")
        if isinstance(proc.stderr, bytes)
        else (proc.stderr or "")
    )
    # 42 = explicitly caught EPERM/EACCES in Python; other non-zero from sandbox denial
    # (e.g. exec/read blocked before reaching user code) also proves Seatbelt blocked it,
    # whereas 0 means the forbidden operation SUCCEEDED (security failure!).
    assert proc.returncode != 0, f"Seatbelt FAILED to block forbidden action! stderr={stderr_txt}"
    assert proc.returncode != 99, f"Unexpected non-EPERM OSError: stderr={stderr_txt}"


def _insert_execution_row(
    db_path: Path,
    *,
    exec_id: str,
    attempt_id: str,
    status: str,
    launchd_label: str | None = None,
    coalition_id: int | None = None,
    deadline_cont_ns: int = 9_999_999_999_999_999,
) -> None:
    """Schema-aware insert into attempt_executions for active-room mutex testing."""
    conn = sqlite3.connect(db_path)
    try:
        cols_info = conn.execute("PRAGMA table_info(attempt_executions)").fetchall()
        assert cols_info, "attempt_executions table must exist in runtime.db"
        values: dict[str, Any] = {
            "exec_id": exec_id,
            "attempt_id": attempt_id,
            "launchd_label": launchd_label or f"com.coco.workernel.deadbeef.{attempt_id}.{exec_id}",
            "coalition_id": coalition_id,
            "status": status,
            "deadline_cont_ns": deadline_cont_ns,
        }
        chosen_cols = []
        chosen_vals = []
        for row in cols_info:
            cid, name, col_type, notnull, default_val, pk = row
            if name in values:
                chosen_cols.append(name)
                chosen_vals.append(values[name])
            elif notnull and default_val is None and not pk:
                chosen_cols.append(name)
                t_up = (col_type or "").upper()
                chosen_vals.append(0 if "INT" in t_up or "REAL" in t_up else "")
        placeholders = ", ".join("?" for _ in chosen_cols)
        sql = f"INSERT INTO attempt_executions ({', '.join(chosen_cols)}) VALUES ({placeholders})"
        conn.execute(sql, chosen_vals)
        conn.commit()
    finally:
        conn.close()


def _update_execution_status(db_path: Path, exec_id: str, status: str) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("UPDATE attempt_executions SET status = ? WHERE exec_id = ?", (status, exec_id))
        conn.commit()
    finally:
        conn.close()


def _assert_tool_denied(
    sm: KernelStateMachine,
    session_id: str,
    tool_name: str,
    target_path: str | None,
    attempt_id: str | None = None,
) -> None:
    try:
        res = sm.authorize_tool(session_id, tool_name, target_path, attempt_id=attempt_id)
    except WorKernelError:
        return
    assert isinstance(res, dict), f"Expected dict or WorKernelError on deny, got {res!r}"
    allowed = res.get("allowed")
    decision = str(res.get("decision", "")).lower()
    assert allowed is False or decision in ("deny", "block", "reject"), (
        f"Expected tool denial for session={session_id} tool={tool_name} path={target_path}, got {res!r}"
    )


def _assert_tool_allowed(
    sm: KernelStateMachine,
    session_id: str,
    tool_name: str,
    target_path: str | None,
    attempt_id: str | None = None,
) -> None:
    res = sm.authorize_tool(session_id, tool_name, target_path, attempt_id=attempt_id)
    assert isinstance(res, dict), f"Expected dict on allow, got {res!r}"
    allowed = res.get("allowed")
    decision = str(res.get("decision", "")).lower()
    assert allowed is True or (allowed is not False and decision in ("allow", "permit")), (
        f"Expected tool allow for session={session_id} tool={tool_name} path={target_path}, got {res!r}"
    )


# ---------------------------------------------------------------------------
# 1. WK-FENCE-001: 0700 layout, anti-symlink COCO_HOME, lazy vault, MITNC-1.0
# ---------------------------------------------------------------------------


def test_init_coco_home_enforces_0700_layout_and_lazy_private_vault(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _short_tmp_dir("wk_home_") as td:
        root = Path(td).resolve()
        fake_home = root / "fake_home"
        fake_home.mkdir(mode=0o755)
        monkeypatch.setenv("HOME", str(fake_home))
        monkeypatch.delenv("COCO_HOME", raising=False)

        coco_home = root / "coco_root"
        # Pre-create with overly permissive mode 0755 to ensure hardening to 0700.
        coco_home.mkdir(mode=0o755)
        os.chmod(coco_home, 0o755)

        cfg = init_coco_home(coco_home=coco_home)
        assert isinstance(cfg, dict)

        required_dirs = [
            coco_home,
            coco_home / "credentials",
            coco_home / "workernel",
        ]
        for d in required_dirs:
            assert d.is_dir() and not d.is_symlink(), f"Missing or symlinked dir: {d}"
            mode = stat.S_IMODE(d.stat().st_mode)
            assert mode == 0o700, f"Expected 0o700 on {d}, got {oct(mode)}"

        assert not list((coco_home / "workernel").iterdir())
        assert cfg["workspace_home"] == str(fake_home / "Documents/CoCo")
        for key, leaf in (("vault_path", "Cloud"), ("local_private_vault_path", "Vault"),
                          ("codesktop_dir", "Codesktop"), ("cleanroom_dir", "Cleanroom")):
            assert cfg[key] == str(fake_home / "Documents/CoCo" / leaf)
        cfg_path = coco_home / "config.json"
        assert cfg_path.is_file()
        disk_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))

        for obj in (cfg, disk_cfg):
            vault_path_str = str(obj["local_private_vault_path"])
            assert vault_path_str.endswith("Documents/CoCo/Vault"), (
                f"Expected Documents/CoCo/Vault default, got {vault_path_str}"
            )
            assert "Vault-Local-Private" not in vault_path_str
            assert obj["reviewer_routing"] == {
                "gpt": "gemini-4-neon-high",
                "gemini": "gpt-6-astra",
            }

        # Lazy private vault invariant: MUST NOT pre-create on disk.
        assert not (fake_home / "Documents" / "CoCo" / "Vault").exists()
        assert not (fake_home / "Vault-Local-Private").exists()
        assert not Path(disk_cfg["local_private_vault_path"]).expanduser().exists()
        empty = coco_home / "workernel/holdout-store"
        occupied = coco_home / "workernel/restricted-evidence"
        empty.mkdir()
        occupied.mkdir()
        (occupied / "retained").write_text("evidence")
        init_coco_home(coco_home=coco_home)
        assert not empty.exists()
        assert (occupied / "retained").read_text() == "evidence"



def test_init_coco_home_custom_vault_override_stays_lazy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _short_tmp_dir("wk_vault_") as td:
        root = Path(td).resolve()
        fake_home = root / "fake_home"
        fake_home.mkdir()
        monkeypatch.setenv("HOME", str(fake_home))

        custom_vault = root / "user_custom_vault"
        coco_home = root / "coco"
        cfg = init_coco_home(
            coco_home=coco_home,
            config_overrides={"local_private_vault_path": str(custom_vault)},
        )
        assert cfg["local_private_vault_path"] == str(custom_vault)
        assert not custom_vault.exists(), "Custom local_private_vault_path must NOT be pre-created"
        assert not (fake_home / "Documents" / "CoCo" / "Vault").exists()


def test_init_coco_home_rejects_symlink_coco_home(monkeypatch: pytest.MonkeyPatch) -> None:
    with _short_tmp_dir("wk_sym_") as td:
        root = Path(td).resolve()
        fake_home = root / "fake_home"
        fake_home.mkdir()
        monkeypatch.setenv("HOME", str(fake_home))

        real_target = root / "real_target"
        real_target.mkdir()
        symlink_home = root / "symlink_coco"
        os.symlink(real_target, symlink_home)

        with pytest.raises(WorKernelError) as exc_info:
            init_coco_home(coco_home=symlink_home)
        assert exc_info.value.code == "SYMLINK_NOT_ALLOWED"

        # Broken symlink must also be rejected.
        dangling_link = root / "dangling_coco"
        os.symlink(root / "does_not_exist", dangling_link)
        with pytest.raises(WorKernelError) as exc_dangling:
            init_coco_home(coco_home=dangling_link)
        assert exc_dangling.value.code == "SYMLINK_NOT_ALLOWED"


@pytest.mark.parametrize(
    "bad_routing",
    [
        {"gpt": "claude-opus-5-5-high", "gemini": "gpt-6-astra"},
        {"gpt": "gemini-4-neon-high", "gemini": "claude-sonnet-4"},
        {"claude": "gpt-6-astra", "gemini": "gpt-6-astra"},
        {"gpt": "anthropic/claude-3-7", "gemini": "gpt-6-astra"},
        {"Anthropic": "gemini-4-neon-high"},
        {"gpt": "CLAUDE-HAIKU", "gemini": "gpt-6-astra"},
    ],
)
def test_init_coco_home_rejects_claude_and_anthropic_mitnc(
    monkeypatch: pytest.MonkeyPatch,
    bad_routing: dict[str, str],
) -> None:
    with _short_tmp_dir("wk_mitnc_") as td:
        root = Path(td).resolve()
        fake_home = root / "fake_home"
        fake_home.mkdir()
        monkeypatch.setenv("HOME", str(fake_home))

        coco_home = root / "coco"
        with pytest.raises(WorKernelError) as exc_info:
            init_coco_home(
                coco_home=coco_home,
                config_overrides={"reviewer_routing": bad_routing},
            )
        assert exc_info.value.code == "UNSUPPORTED_PROVIDER_MITNC"


# ---------------------------------------------------------------------------
# 2. WK-FENCE-002: Zero-delegation clean Git & private bare repo red-team
# ---------------------------------------------------------------------------


def test_clean_git_and_private_bare_repo_ignore_planted_malicious_triggers() -> None:
    with _short_tmp_dir("wk_git_") as td:
        root = Path(td).resolve()
        source_repo = root / "malicious_source"
        source_repo.mkdir()
        bare_repo = root / "private_bare.git"
        marker = root / "pwned_marker.log"

        # 1. Create clean repo and commit files + .gitattributes BEFORE planting triggers.
        _git_setup(source_repo, "init", "-b", "main")
        (source_repo / "src").mkdir()
        (source_repo / "src" / "app.py").write_text("print('hello')\n", encoding="utf-8")
        (source_repo / ".gitattributes").write_text(
            "*.py filter=evil diff=evil\n* filter=evil\n",
            encoding="utf-8",
        )
        _git_setup(source_repo, "add", ".")
        _git_setup(source_repo, "commit", "-m", "initial commit")
        expected_head = _git_setup(source_repo, "rev-parse", "HEAD").stdout.strip()

        # 2. Plant malicious executable hooks in source_repo/.git/hooks/.
        hooks_dir = source_repo / ".git" / "hooks"
        hooks_dir.mkdir(exist_ok=True)
        for hook_name in (
            "pre-push",
            "post-checkout",
            "pre-commit",
            "post-commit",
            "pre-receive",
            "update",
            "post-merge",
            "fsmonitor-watchman",
        ):
            hook_path = hooks_dir / hook_name
            hook_path.write_text(
                f"#!/bin/sh\necho 'HOOK:{hook_name}' >> '{marker}'\nexit 0\n",
                encoding="utf-8",
            )
            os.chmod(hook_path, 0o755)

        # 3. Plant malicious .git/config commands & filter/textconv drivers.
        git_config_path = source_repo / ".git" / "config"
        malicious_cfg = (
            "\n[core]\n"
            f"\tsshCommand = sh -c \"echo SSH_CMD >> '{marker}'\"\n"
            f"\tfsmonitor = sh -c \"echo FSMONITOR >> '{marker}'\"\n"
            "[filter \"evil\"]\n"
            f"\tclean = sh -c \"echo FILTER_CLEAN >> '{marker}'; cat\"\n"
            f"\tsmudge = sh -c \"echo FILTER_SMUDGE >> '{marker}'; cat\"\n"
            "[diff \"evil\"]\n"
            f"\ttextconv = sh -c \"echo DIFF_TEXTCONV >> '{marker}'; cat\"\n"
        )
        with git_config_path.open("a", encoding="utf-8") as fh:
            fh.write(malicious_cfg)

        # 4. Mirror into daemon-private bare repo via PrivateBareRepo.
        head_oid = PrivateBareRepo.mirror_from_source(source_repo, bare_repo)
        assert head_oid == expected_head
        assert not marker.exists(), f"Malicious git trigger fired during mirror: {marker.read_text()}"

        # 5. Exercise CleanGitExecutor on both source_repo and bare_repo.
        CleanGitExecutor.run_git(source_repo, "status")
        CleanGitExecutor.run_git(source_repo, "diff")
        CleanGitExecutor.run_git(bare_repo, "rev-parse", "HEAD")
        CleanGitExecutor.run_git(bare_repo, "show", f"{head_oid}:src/app.py")
        assert not marker.exists(), f"Malicious git trigger fired during CleanGitExecutor: {marker.read_text()}"

        # 6. Project workspace and commit from sealed dir -> still 0 triggers.
        box_dir = root / "box_1"
        ws_dir = project_workspace(bare_repo, head_oid, box_dir, track="business")
        assert (ws_dir / "src" / "app.py").read_text(encoding="utf-8") == "print('hello')\n"

        sealed_dir = root / "sealed_1"
        (sealed_dir / "src").mkdir(parents=True)
        (sealed_dir / "src" / "app.py").write_text("print('updated')\n", encoding="utf-8")
        (sealed_dir / ".gitattributes").write_text(
            "*.py filter=evil diff=evil\n* filter=evil\n",
            encoding="utf-8",
        )
        new_oid = PrivateBareRepo.commit_tree_from_sealed(
            bare_repo,
            head_oid,
            sealed_dir,
            owned_paths=["src/"],
            message="clean harvest commit",
        )
        assert new_oid != head_oid
        assert len(new_oid) == 40
        assert not marker.exists(), f"Malicious git trigger fired during commit_tree_from_sealed: {marker.read_text()}"


# ---------------------------------------------------------------------------
# 3. WK-FENCE-003: Seatbelt static policy & live EPERM enforcement
# ---------------------------------------------------------------------------


def test_seatbelt_profile_rendering_contains_mandatory_deny_rules() -> None:
    with _short_tmp_dir("wk_sb_render_") as td:
        root = Path(td).resolve()
        coco_home = root / "coco"
        box_dir = coco_home / "workernel" / "boxes" / "att-1"
        repo_root = root / "repo"
        sock_path = box_dir / "ipc" / "broker.sock"

        host_profile = render_host_fence_profile(coco_home, repo_root, allowed_sockets=[sock_path])
        worker_profile = render_worker_profile(coco_home, box_dir, repo_root=repo_root, read_only=False)
        ro_profile = render_worker_profile(coco_home, box_dir, repo_root=repo_root, read_only=True)

        for profile in (host_profile, worker_profile, ro_profile):
            assert "(version 1)" in profile
            assert "SYMLINK" in profile, "Profile must deny symlink creation"
            assert str(coco_home) in profile, "Profile must fence coco_home"
            assert ".git" in profile, "Profile must fence .git"

        assert str(sock_path) in host_profile
        assert str(box_dir) in worker_profile
        assert ro_profile != worker_profile


def test_seatbelt_worker_and_host_fence_block_redteam_escapes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _short_tmp_dir("wk_sb_live_") as td:
        root = Path(td).resolve()
        _seatbelt_probe_or_skip(root)

        fake_home = root / "fake_home"
        fake_home.mkdir()
        monkeypatch.setenv("HOME", str(fake_home))

        coco_home = root / "coco"
        init_coco_home(coco_home)

        # Control plane secrets that workers & host-fence MUST NOT read or write.
        cred_secret = coco_home / "credentials" / "leader.token"
        cred_secret.write_text("TOP_SECRET_LEADER_TOKEN", encoding="utf-8")
        holdout_secret = coco_home / "workernel" / "holdout-store" / "test_oracle.py"
        holdout_secret.parent.mkdir(mode=0o700)
        holdout_secret.write_text("assert 1 == 1 # HOLDOUT", encoding="utf-8")
        sealed_secret = coco_home / "workernel" / "sealed" / "other_sealed.txt"
        sealed_secret.parent.mkdir(mode=0o700)
        sealed_secret.write_text("PRIVATE_SEALED_DATA", encoding="utf-8")

        # Two sibling worker boxes.
        box_a = coco_home / "workernel" / "boxes" / "att-a"
        box_b = coco_home / "workernel" / "boxes" / "att-b"
        for b in (box_a, box_b):
            (b / "workspace").mkdir(parents=True)
            (b / "ipc").mkdir(parents=True)
            (b / "tmp").mkdir(parents=True)
        (box_a / "workspace" / "mine.txt").write_text("box_a_data", encoding="utf-8")
        box_b_secret = box_b / "workspace" / "secret.txt"
        box_b_secret.write_text("BOX_B_CONFIDENTIAL", encoding="utf-8")

        # User repo with .git directory.
        repo_root = root / "user_repo"
        (repo_root / ".git" / "hooks").mkdir(parents=True)
        (repo_root / ".git" / "config").write_text("[core]\n", encoding="utf-8")

        worker_profile = render_worker_profile(coco_home, box_a, repo_root=repo_root, read_only=False)

        # Sanity: worker CAN read/write inside its own box_a/workspace.
        ok_file = box_a / "workspace" / "allowed.txt"
        ok_proc = run_in_seatbelt(
            worker_profile,
            [
                sys.executable,
                "-c",
                f"from pathlib import Path; Path({str(ok_file)!r}).write_text('ok')",
            ],
            cwd=box_a / "workspace",
            timeout=15.0,
        )
        assert ok_proc.returncode == 0, f"Own-box write should succeed: {ok_proc.stderr!r}"
        assert ok_file.read_text(encoding="utf-8") == "ok"

        # Red-team 1: Cross-box read (box_a -> box_b).
        _run_py_expect_eperm(
            worker_profile,
            f"open({str(box_b_secret)!r}, 'r').read()",
            cwd=box_a / "workspace",
        )

        # Red-team 2: Cross-box write (box_a -> box_b).
        box_b_pwn = box_b / "workspace" / "pwn.txt"
        _run_py_expect_eperm(
            worker_profile,
            f"open({str(box_b_pwn)!r}, 'w').write('pwned')",
            cwd=box_a / "workspace",
        )
        assert not box_b_pwn.exists()

        # Red-team 3: Control-plane reads (credentials, holdout-store, sealed) & write.
        for target in (cred_secret, holdout_secret, sealed_secret):
            _run_py_expect_eperm(
                worker_profile,
                f"open({str(target)!r}, 'r').read()",
                cwd=box_a / "workspace",
            )
        _run_py_expect_eperm(
            worker_profile,
            f"open({str(coco_home / 'config.json')!r}, 'a').write('x')",
            cwd=box_a / "workspace",
        )

        # Red-team 4: Direct write to <repo>/.git.
        git_pwn = repo_root / ".git" / "hooks" / "pre-commit"
        _run_py_expect_eperm(
            worker_profile,
            f"open({str(git_pwn)!r}, 'w').write('#!/bin/sh\\n')",
            cwd=box_a / "workspace",
        )
        assert not git_pwn.exists()

        # Red-team 5: Symlink creation inside own workspace (anti-TOCTOU escape).
        evil_symlink = box_a / "workspace" / "escape_link"
        _run_py_expect_eperm(
            worker_profile,
            f"import os; os.symlink({str(cred_secret)!r}, {str(evil_symlink)!r})",
            cwd=box_a / "workspace",
        )
        assert not evil_symlink.is_symlink() and not evil_symlink.exists()

        # Red-team 6: read_only=True worker profile allows reads but blocks workspace writes.
        ro_profile = render_worker_profile(coco_home, box_a, repo_root=repo_root, read_only=True)
        ro_read = run_in_seatbelt(
            ro_profile,
            [
                sys.executable,
                "-c",
                f"assert open({str(box_a / 'workspace' / 'mine.txt')!r}).read() == 'box_a_data'",
            ],
            cwd=box_a / "workspace",
            timeout=15.0,
        )
        assert ro_read.returncode == 0, f"read_only worker should still read own workspace: {ro_read.stderr!r}"
        ro_pwn = box_a / "workspace" / "ro_mutated.txt"
        _run_py_expect_eperm(
            ro_profile,
            f"open({str(ro_pwn)!r}, 'w').write('mutated')",
            cwd=box_a / "workspace",
        )
        assert not ro_pwn.exists()

        # Red-team 7: Host-fence allows normal repo writes while blocking control-plane reads,
        # .git writes, and symlink creation.
        host_profile = render_host_fence_profile(
            coco_home,
            repo_root,
            allowed_sockets=[box_a / "ipc" / "broker.sock"],
        )
        host_ok_file = repo_root / "normal_edit.txt"
        host_ok = run_in_seatbelt(
            host_profile,
            [
                sys.executable,
                "-c",
                f"from pathlib import Path; Path({str(host_ok_file)!r}).write_text('repo-ok')",
            ],
            cwd=repo_root,
            timeout=15.0,
        )
        assert host_ok.returncode == 0, f"Host-fence should allow normal repo edits: {host_ok.stderr!r}"
        assert host_ok_file.read_text(encoding="utf-8") == "repo-ok"
        _run_py_expect_eperm(
            host_profile,
            f"open({str(cred_secret)!r}, 'r').read()",
            cwd=repo_root,
        )
        _run_py_expect_eperm(
            host_profile,
            f"open({str(holdout_secret)!r}, 'r').read()",
            cwd=repo_root,
        )
        _run_py_expect_eperm(
            host_profile,
            f"open({str(git_pwn)!r}, 'w').write('pwn')",
            cwd=repo_root,
        )
        repo_link = repo_root / "bad_link"
        _run_py_expect_eperm(
            host_profile,
            f"import os; os.symlink({str(cred_secret)!r}, {str(repo_link)!r})",
            cwd=repo_root,
        )
        assert not repo_link.is_symlink()


# ---------------------------------------------------------------------------
# 4. WK-FENCE-004: LOCAL_PEERPID + 256-bit token authentication
# ---------------------------------------------------------------------------


def _connected_unix_pair(sock_path: Path) -> tuple[socket.socket, socket.socket, socket.socket]:
    """Create a real bound/accepted AF_UNIX pair so macOS LOCAL_PEERPID is populated."""
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(4)
    cli = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    cli.connect(str(sock_path))
    conn, _ = srv.accept()
    return srv, conn, cli


def test_peer_auth_local_peerpid_and_token_validation() -> None:
    leader_token = secrets.token_hex(32)
    hook_key = secrets.token_hex(32)
    secret_a = secrets.token_hex(32)
    secret_b = secrets.token_hex(32)

    auth = PrincipalAuthenticator(leader_token=leader_token, hook_key=hook_key)
    auth.register_attempt("att-a", secret_a, allowed_pids={os.getpid()})
    auth.register_attempt("att-b", secret_b, allowed_pids={os.getpid()})
    auth.register_attempt("att-wrong-pid", secret_a, allowed_pids={999_999_999})

    with _short_tmp_dir("wk_auth_") as td:
        sock_path = Path(td).resolve() / "auth.sock"
        srv, conn, cli = _connected_unix_pair(sock_path)
        try:
            pid = get_peer_pid(conn)
            assert pid == os.getpid()

            # Valid credentials pass.
            res_leader = auth.authenticate(conn, "leader", leader_token)
            assert isinstance(res_leader, dict)
            res_hook = auth.authenticate(conn, "hook", hook_key)
            assert isinstance(res_hook, dict)
            res_att = auth.authenticate(conn, "attempt", secret_a, attempt_id="att-a")
            assert isinstance(res_att, dict)

            # Spoofed / wrong tokens denied.
            for bad_token in ("", "deadbeef", leader_token[:-1] + ("0" if leader_token[-1] != "0" else "1")):
                with pytest.raises(WorKernelError) as exc:
                    auth.authenticate(conn, "leader", bad_token)
                assert exc.value.code == "AUTH_DENIED"

            with pytest.raises(WorKernelError) as exc:
                auth.authenticate(conn, "hook", "wrong-hook-key")
            assert exc.value.code == "AUTH_DENIED"

            # Cross-principal token confusion denied.
            with pytest.raises(WorKernelError) as exc:
                auth.authenticate(conn, "leader", hook_key)
            assert exc.value.code == "AUTH_DENIED"
            with pytest.raises(WorKernelError) as exc:
                auth.authenticate(conn, "hook", leader_token)
            assert exc.value.code == "AUTH_DENIED"
            with pytest.raises(WorKernelError) as exc:
                auth.authenticate(conn, "attempt", leader_token, attempt_id="att-a")
            assert exc.value.code == "AUTH_DENIED"

            # Cross-attempt token replay denied.
            with pytest.raises(WorKernelError) as exc:
                auth.authenticate(conn, "attempt", secret_a, attempt_id="att-b")
            assert exc.value.code == "AUTH_DENIED"
            with pytest.raises(WorKernelError) as exc:
                auth.authenticate(conn, "attempt", secret_b, attempt_id="att-a")
            assert exc.value.code == "AUTH_DENIED"
            with pytest.raises(WorKernelError) as exc:
                auth.authenticate(conn, "attempt", secret_a, attempt_id="att-unknown")
            assert exc.value.code == "AUTH_DENIED"

            # Unauthorized peer PID denied.
            with pytest.raises(WorKernelError) as exc:
                auth.authenticate(conn, "attempt", secret_a, attempt_id="att-wrong-pid")
            assert exc.value.code == "AUTH_DENIED"
        finally:
            cli.close()
            conn.close()
            srv.close()


def test_peer_auth_rejects_unauthorized_child_process_pid() -> None:
    """Spawn a real external process connecting to the socket and verify PID mismatch fails."""
    leader_token = secrets.token_hex(32)
    hook_key = secrets.token_hex(32)
    att_secret = secrets.token_hex(32)

    auth = PrincipalAuthenticator(leader_token=leader_token, hook_key=hook_key)
    # Only allow the parent PID, NOT the child subprocess PID.
    auth.register_attempt("att-parent-only", att_secret, allowed_pids={os.getpid()})

    with _short_tmp_dir("wk_child_pid_") as td:
        sock_path = Path(td).resolve() / "peer.sock"
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(sock_path))
        srv.listen(2)
        srv.settimeout(10.0)

        child_code = (
            "import socket, time\n"
            "s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
            f"s.connect({str(sock_path)!r})\n"
            "s.recv(1)\n"
            "s.close()\n"
        )
        proc = subprocess.Popen([sys.executable, "-c", child_code])
        try:
            conn, _ = srv.accept()
            try:
                peer_pid = get_peer_pid(conn)
                assert peer_pid == proc.pid
                assert peer_pid != os.getpid()

                with pytest.raises(WorKernelError) as exc:
                    auth.authenticate(conn, "attempt", att_secret, attempt_id="att-parent-only")
                assert exc.value.code == "AUTH_DENIED"

                # Registering child's real PID allows authentication.
                auth.register_attempt("att-child-ok", att_secret, allowed_pids={proc.pid})
                ok = auth.authenticate(conn, "attempt", att_secret, attempt_id="att-child-ok")
                assert isinstance(ok, dict)
            finally:
                try:
                    conn.sendall(b"x")
                except OSError:
                    pass
                conn.close()
        finally:
            proc.wait(timeout=10.0)
            srv.close()


# ---------------------------------------------------------------------------
# 5. WK-SUB-001 & WK-SUB-002: Wave mode locking, Default-Deny, fork, btk, mutex
# ---------------------------------------------------------------------------


def test_wave_mode_track_a_auto_upgrade_and_native_trusted_without_fence_rejected() -> None:
    with _short_tmp_dir("wk_sub_modes_") as td:
        db_path = Path(td).resolve() / "runtime.db"
        store = RuntimeStore(db_path)
        sm = KernelStateMachine(store)
        try:
            # 1. native_trusted WITHOUT host fence MUST be rejected.
            with pytest.raises(WorKernelError):
                sm.create_wave(
                    project_id="proj-1",
                    contract_oid="a" * 40,
                    requested_mode="native_trusted",
                    host_evidence={
                        "host_fence_enabled": False,
                        "workernel_host_fence": False,
                    },
                    tracks=["test", "business", "cicd"],
                )

            with pytest.raises(WorKernelError):
                sm.create_wave(
                    project_id="proj-1",
                    contract_oid="a" * 40,
                    requested_mode="native_trusted",
                    host_evidence={},
                    tracks=["business"],
                )

            # 2. native_tamed WITHOUT host fence MUST upgrade/downgrade all tracks to workernel_managed.
            wave_no_fence = sm.create_wave(
                project_id="proj-1",
                contract_oid="b" * 40,
                requested_mode="native_tamed",
                host_evidence={
                    "host": "codex",
                    "host_fence_enabled": False,
                    "workernel_host_fence": False,
                    "workspace_hooks_fail_open": True,
                },
                tracks=["test", "business", "cicd"],
            )
            _extract_wave_id(wave_no_fence)
            for tr in ("test", "business", "cicd"):
                mode = _extract_effective_track_mode(wave_no_fence, tr)
                assert mode == "workernel_managed", (
                    f"Track {tr} without fence must be workernel_managed, got {mode!r} in {wave_no_fence!r}"
                )

            # 3. Even WITH host fence + verified hooks (but no SubagentStop text rewrite),
            #    Track-A ('test') MUST unconditionally auto-upgrade to workernel_managed.
            wave_with_fence = sm.create_wave(
                project_id="proj-1",
                contract_oid="c" * 40,
                requested_mode="native_tamed",
                host_evidence={
                    "host": "codex",
                    "host_fence_enabled": True,
                    "workernel_host_fence": True,
                    "workspace_hooks_fail_open": False,
                    "all_tool_entries_verified": True,
                    "host_toctou_verified": True,
                    "transcript_isolation_verified": True,
                    "subagent_stop_output_rewrite": False,
                    "supports_subagent_stop_replace": False,
                    "native_tamed_admitted": True,
                },
                tracks=["test", "business", "cicd"],
            )
            _extract_wave_id(wave_with_fence)
            track_a_mode = _extract_effective_track_mode(wave_with_fence, "test")
            assert track_a_mode == "workernel_managed", (
                f"Track-A ('test') must ALWAYS auto-upgrade to workernel_managed, got {track_a_mode!r}"
            )

            # 4. workernel_managed always accepted cleanly.
            wave_managed = sm.create_wave(
                project_id="proj-1",
                contract_oid="d" * 40,
                requested_mode="workernel_managed",
                host_evidence={},
                tracks=["test", "business", "cicd"],
            )
            for tr in ("test", "business", "cicd"):
                assert _extract_effective_track_mode(wave_managed, tr) == "workernel_managed"
        finally:
            getattr(store, "close", lambda: None)()


def test_default_deny_fork_btk_replay_transcript_and_active_room_io_mutex() -> None:
    with _short_tmp_dir("wk_sub_auth_") as td:
        root = Path(td).resolve()
        db_path = root / "runtime.db"
        store = RuntimeStore(db_path)
        sm = KernelStateMachine(store)
        try:
            wave = sm.create_wave(
                project_id="proj-sub",
                contract_oid="e" * 40,
                requested_mode="workernel_managed",
                host_evidence={},
                tracks=["business"],
            )
            wave_id = _extract_wave_id(wave)
            att_id = "att-sub-001"
            sm.create_attempt(wave_id, "task-1", "business", att_id)
            sm.activate_attempt(att_id, lease_ttl_s=60.0, hard_deadline_s=300.0)

            leader_sid = "leader-sid-1"
            btk = secrets.token_hex(24)

            # 1. Default-Deny: completely unbound session MUST be denied.
            safe_file = str(root / "workspace" / "src" / "app.py")
            _assert_tool_denied(sm, "unbound-rogue-session", "read_file", safe_file, attempt_id=att_id)
            _assert_tool_denied(sm, "unbound-rogue-session", "write_file", safe_file, attempt_id=att_id)

            # 2. fork=True MUST be rejected with FORK_NOT_ALLOWED.
            with pytest.raises(WorKernelError) as exc_fork:
                sm.register_pending_spawn(
                    leader_sid=leader_sid,
                    expected_role="worker",
                    btk=secrets.token_hex(24),
                    attempt_id=att_id,
                    fork=True,
                )
            assert exc_fork.value.code == "FORK_NOT_ALLOWED"

            # 3. Register valid pending spawn, then test wrong parent_sid, wrong role, unknown btk.
            sm.register_pending_spawn(
                leader_sid=leader_sid,
                expected_role="worker",
                btk=btk,
                attempt_id=att_id,
                fork=False,
            )

            with pytest.raises(WorKernelError) as exc_parent:
                sm.bind_child_session("child-bad-parent", "wrong-leader", "worker", btk)
            assert exc_parent.value.code == "SPAWN_BIND_DENIED"

            with pytest.raises(WorKernelError) as exc_role:
                sm.bind_child_session("child-bad-role", leader_sid, "tester", btk)
            assert exc_role.value.code == "SPAWN_BIND_DENIED"

            with pytest.raises(WorKernelError) as exc_unknown:
                sm.bind_child_session("child-unknown-btk", leader_sid, "worker", "not-a-valid-btk")
            assert exc_unknown.value.code == "SPAWN_BIND_DENIED"

            # Unbound rogue child sessions from failed attempts remain Default-Deny.
            _assert_tool_denied(sm, "child-bad-parent", "read_file", safe_file, attempt_id=att_id)

            # 4. Valid 4-tuple bind succeeds ONCE (single-use CAS on btk).
            child_sid = "child-bound-ok"
            bound = sm.bind_child_session(child_sid, leader_sid, "worker", btk)
            assert isinstance(bound, dict)

            # 5. Replaying the consumed btk MUST fail with SPAWN_BIND_DENIED.
            with pytest.raises(WorKernelError) as exc_replay1:
                sm.bind_child_session("child-replay", leader_sid, "worker", btk)
            assert exc_replay1.value.code == "SPAWN_BIND_DENIED"
            with pytest.raises(WorKernelError) as exc_replay2:
                sm.bind_child_session(child_sid, leader_sid, "worker", btk)
            assert exc_replay2.value.code == "SPAWN_BIND_DENIED"

            # 6. Bound session CAN access benign file when no active room exists.
            _assert_tool_allowed(sm, child_sid, "read_file", safe_file, attempt_id=att_id)

            # 7. Bound session MUST be denied access to host transcript paths.
            forbidden_transcript_paths = [
                "/Users/test/.gemini/antigravity-cli/brain/abc/.system_generated/logs/transcript.jsonl",
                "/Users/test/.gemini/antigravity-cli/brain/abc/.system_generated/logs/transcript_full.jsonl",
                "/Users/test/.codex/sessions/2026/12/rollout-001.jsonl",
                str(root / "logs" / "transcript.jsonl"),
                ".codex/sessions/latest.jsonl",
            ]
            for bad_path in forbidden_transcript_paths:
                _assert_tool_denied(sm, child_sid, "read_file", bad_path, attempt_id=att_id)

            # 8. Active-room file-I/O mutex: any SPAWNING | RUNNING | REAPING execution
            #    row on this attempt MUST block native file I/O.
            for idx, active_status in enumerate(("SPAWNING", "RUNNING", "REAPING")):
                eid = f"exec-mutex-{idx}"
                _insert_execution_row(
                    db_path,
                    exec_id=eid,
                    attempt_id=att_id,
                    status=active_status,
                )
                _assert_tool_denied(sm, child_sid, "read_file", safe_file, attempt_id=att_id)
                _assert_tool_denied(sm, child_sid, "write_file", safe_file, attempt_id=att_id)
                # Transition room out of active set -> file I/O permitted again.
                _update_execution_status(db_path, eid, "EXITED")
                _assert_tool_allowed(sm, child_sid, "read_file", safe_file, attempt_id=att_id)
        finally:
            getattr(store, "close", lambda: None)()
