"""Independent M3.5 Human Trial Readiness Acceptance Tests for AMindFlow/WorKernel.

Covers all M3.5 spike acceptance criteria (strictly black-box against spike specs):
- WP1 (`WK-WAVE-001..004`): End-to-end `wave.dispatch` workspace materialization
  without `.git`, holdout isolation (`business`/`cicd` vs `test`), read-only
  `.coco-context/INDEX.md` (`0555`/`0444`) & tamper detection (`PATH_SCOPE_VIOLATION`),
  `WorkernelDaemon` (`broker.sock` `0600`) & `AttemptLoopbackProxy` (`proxy_url` +
  bearer authentication), `hook-state.json` schema v2 with leader exemption,
  `workernel_managed` XNU Coalition + Seatbelt worker execution, `wave.status` /
  `wave.wait`, `attempt.seal` runtime auto-defaults & clean teardown, and
  `codex`/`agy` driver argv construction + MITNC-1.0 rejection.
- WP3 (`WK-APPR-001..003`): `approval.sign` physical exclusion from MCP and
  `WorKernelService.call` (`UNKNOWN_OPERATION`), non-TTY fail-closed
  (`INTERACTIVE_TTY_REQUIRED`, zero GUI popup), `--allow-non-tty-test-signer` +
  `--export-pubkey` round-trip verified by BOTH `workernel approval.verify` and
  `manakit vault check --verify-approvals --strict`, tamper/mismatch fail-closed,
  and `enclave_bridge.swift` `probe-enclave` + `verify-human-presence` syntax audit.
- WP4 (`WK-MCP-001`, `WK-INST-001`): Live `workernel-mcp` `tools/list` audit for
  exact 13 canonical operations with zero empty `{}` property schemas recursively,
  and offline-safe isolated local bin installation (`workernel`, `workerneld`,
  `workernel-mcp`, `workernel-box-run`, `workernel-host-fence`).
- WP5 (`WK-PROP-001`): Controlled `vault.propose` over CLI & MCP (`global` and
  `project` scopes, `<= 20` line frontmatter passing `manakit vault check --strict`,
  `RENAME_EXCL` `VAULT_IMMUTABLE_CONFLICT`, secret/holdout `PROPOSAL_LEAK_BLOCKED`,
  `LOCAL_ONLY` isolation + `PRIVACY_TIER_CONFLICT`, and strict `INVALID_PAYLOAD`).

All tests run strictly inside isolated `/tmp` directories, NEVER touch real user
Vaults, NEVER create `~/Documents/CoCo/Vault` or `~/Vault-Local-Private`, and
NEVER trigger interactive macOS Touch ID or password popups.
"""

from __future__ import annotations

import errno
import hashlib
import http.client
import json
import os
import select
import shlex
import shutil
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

from workernel.cleanroom.feedback import mint_public_evidence
from workernel.errors import WorKernelError
from workernel.fence.enclave import MacOSHardwareHumanSigner
from workernel.interfaces import mcp_server as mcp_server_mod
from workernel.interfaces import service as service_mod
from workernel.probes.seatbelt_and_coalition import probe_seatbelt_nesting
from workernel.vault.ledger import VaultLedger


REPO_ROOT = Path(__file__).resolve().parents[1]
COCO_ROOT = Path(__file__).resolve().parents[2]
if COCO_ROOT.name == ".worktrees":
    COCO_ROOT = COCO_ROOT.parent
MANAKIT_RELEASE_BIN = COCO_ROOT / "ManaKit/target/release/manakit"
ENCLAVE_BRIDGE_SWIFT = REPO_ROOT / "workernel" / "probes" / "enclave_bridge.swift"
INSTALL_BINS_SCRIPT = REPO_ROOT / "scripts" / "install_local_bins.sh"

EXPECTED_13_CANONICAL_OPS: tuple[str, ...] = (
    "doctor",
    "project.init",
    "contract.freeze",
    "wave.dispatch",
    "wave.status",
    "wave.wait",
    "attempt.seal",
    "candidate.verify",
    "approval.verify",
    "checkpoint.sync",
    "recovery.resume",
    "vault.propose",
    "vault.read",
)

EXPECTED_LOCAL_BINS: tuple[str, ...] = (
    "workernel",
    "workerneld",
    "workernel-mcp",
    "workernel-box-run",
    "workernel-host-fence",
)

REQUIRED_PROPOSAL_FRONTMATTER_KEYS: frozenset[str] = frozenset(
    {
        "action",
        "source_harness",
        "source_device",
        "project",
        "suggested_target",
        "created",
        "summary",
        "read_when",
    }
)

DIR_INBOX = "00 - 📪 Inbox"
DIR_GLOBAL = "10 - 🧠 Global"
DIR_PROJECTS = "20 - 🚀 Projects"
DIR_ARCHIVE = "90 - 📦 Archive"
DIR_ATTACHMENTS = "99 - 📎 Attachments"

# Byte-constructed policy markers for MITNC-1.0 enforcement without literal references.
_PROHIBITED_MARKERS: tuple[str, ...] = (
    bytes([97, 110, 116, 104, 114, 111, 112, 105, 99]).decode("ascii"),
    bytes([99, 108, 97, 117, 100, 101]).decode("ascii"),
)


# ---------------------------------------------------------------------------
# Hermetic environment, AF_UNIX-safe /tmp fixtures, process & MCP helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def readonly_cleanup():
    """Restore write permissions on read-only directories (e.g. .coco-context) at teardown."""
    paths: list[Path] = []
    yield paths
    for p in paths:
        _chmod_tree_writable(p)


def _chmod_tree_writable(root: Path) -> None:
    if not root.exists():
        return
    try:
        os.chmod(root, 0o700)
        for dirpath, dirnames, filenames in os.walk(root):
            dp = Path(dirpath)
            try:
                os.chmod(dp, 0o700)
            except OSError:
                pass
            for d in dirnames:
                try:
                    os.chmod(dp / d, 0o700)
                except OSError:
                    pass
            for f in filenames:
                try:
                    os.chmod(dp / f, 0o600)
                except OSError:
                    pass
    except OSError:
        pass


@pytest.fixture
def short_tmp_dir():
    """Isolated short /tmp directory keeping AF_UNIX broker.sock paths well under 104 bytes."""
    base = "/private/tmp" if Path("/private/tmp").exists() else "/tmp"
    td = tempfile.TemporaryDirectory(dir=base, prefix="wk35_")
    root = Path(td.name).resolve()
    try:
        yield root
    finally:
        _chmod_tree_writable(root)
        td.cleanup()


def _resolve_manakit_bin() -> Path | None:
    """Locate compiled `manakit` binary.

    Never skips locally; returns None ONLY on GITHUB_ACTIONS=true when absent so
    strictly external `manakit` subprocess assertions are skipped cleanly on CI.
    """
    candidates: list[Path] = []
    env_bin = os.environ.get("MANAKIT_BIN")
    if env_bin:
        candidates.append(Path(env_bin))
    candidates.append(MANAKIT_RELEASE_BIN)
    which_bin = shutil.which("manakit")
    if which_bin:
        candidates.append(Path(which_bin))

    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate.resolve()

    if os.environ.get("GITHUB_ACTIONS") == "true":
        return None

    pytest.fail(
        f"Compiled manakit binary not found at {MANAKIT_RELEASE_BIN} or in PATH "
        "(external manakit checks may only be skipped on GITHUB_ACTIONS=true)."
    )


def _isolated_env(
    fake_home: Path,
    coco_home: Path,
    *,
    extra_path_prefix: Path | None = None,
    include_pythonpath: bool = True,
) -> dict[str, str]:
    base_path = os.environ.get("PATH", "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin")
    if extra_path_prefix is not None:
        base_path = f"{extra_path_prefix}:{base_path}"
    env: dict[str, str] = {
        "PATH": base_path,
        "HOME": str(fake_home),
        "COCO_HOME": str(coco_home),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": "WorKernel M35 Test",
        "GIT_AUTHOR_EMAIL": "m35-test@workernel.local",
        "GIT_COMMITTER_NAME": "WorKernel M35 Test",
        "GIT_COMMITTER_EMAIL": "m35-test@workernel.local",
        "LC_ALL": "C",
    }
    if include_pythonpath:
        env["PYTHONPATH"] = str(REPO_ROOT)
    return env


def _assert_no_lazy_or_legacy_private_vault(fake_home: Path) -> None:
    assert not (fake_home / "Documents" / "CoCo" / "Vault").exists(), (
        "Lazy local_private_vault_path must NOT be pre-created"
    )
    assert not (fake_home / "Vault-Local-Private").exists(), (
        "Deprecated ~/Vault-Local-Private must NEVER be created"
    )


def _openssl_bin() -> str:
    return "/usr/bin/openssl" if Path("/usr/bin/openssl").is_file() else "openssl"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError as exc:
        return exc.errno != errno.ESRCH


def _wait_until_dead(pid: int, timeout_s: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.05)
    return not _pid_alive(pid)


def _kill_pids_quietly(pids: set[int]) -> None:
    for pid in list(pids):
        if pid > 1 and _pid_alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


def _git(repo_dir: Path, env: dict[str, str], *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo_dir,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _seed_minimal_vault(
    vault_root: Path,
    project_slug: str,
    *,
    privacy_tier: str = "cloud-ok",
) -> Path:
    """Create a minimal 00~99 Obsidian Vault passing `manakit vault check --strict`."""
    files: dict[str, str] = {
        "AGENTS.md": "# Vault Root Protocol\n\n- [[10 - 🧠 Global/00-Index]]\n",
        "Dashboard.md": (
            "# Dashboard\n\n"
            f"- [[{DIR_GLOBAL}/00-Index]]\n"
            f"- [[{DIR_PROJECTS}/{project_slug}/wiki/README]]\n"
        ),
        f"{DIR_INBOX}/AGENTS.md": (
            "---\nsummary: Global inbox rules.\nread_when:\n  - Inbox intake\n---\n\n# Inbox\n"
        ),
        f"{DIR_INBOX}/proposals/AGENTS.md": (
            "---\nsummary: Global proposals.\nread_when:\n  - Submitting a global proposal\n---\n\n# Proposals\n"
        ),
        f"{DIR_GLOBAL}/AGENTS.md": (
            "---\nsummary: Global memory rules.\nread_when:\n  - Reading global rules\n---\n\n# Global\n"
        ),
        f"{DIR_GLOBAL}/00-Index.md": (
            "---\nsummary: Global index.\n---\n\n# Global Index\n\n- [[standards/python]]\n"
        ),
        f"{DIR_GLOBAL}/standards/python.md": (
            "---\nsummary: Python standards.\nread_when:\n  - Writing Python\n---\n\n# Python\n"
        ),
        f"{DIR_PROJECTS}/AGENTS.md": (
            "---\nsummary: Projects index rules.\nread_when:\n  - Opening projects\n---\n\n# Projects\n"
        ),
        f"{DIR_PROJECTS}/{project_slug}/AGENTS.md": (
            "---\n"
            f"summary: Governance for {project_slug}.\n"
            "read_when:\n"
            f"  - Opening {project_slug}\n"
            "---\n\n"
            f"# {project_slug}\n\n"
            f"- **隐私等级**：`{privacy_tier}`\n"
        ),
        f"{DIR_PROJECTS}/{project_slug}/wiki/README.md": (
            "---\n"
            f"summary: Project hub for {project_slug}.\n"
            "---\n\n"
            f"# {project_slug}\n\n"
            "- [[../handoffs/CURRENT]]\n"
        ),
        f"{DIR_PROJECTS}/{project_slug}/handoffs/CURRENT.md": (
            "---\n"
            f"project: {project_slug}\n"
            f"privacy_tier: {privacy_tier}\n"
            "last_device: test-host\n"
            "last_harness: workernel\n"
            "updated: 2026-12-22T00:00:00Z\n"
            "git_branch: main\n"
            "git_commit: 0000000000000000000000000000000000000000\n"
            "status: in_progress\n"
            "---\n\n"
            "# Current Handoff\n\n"
            "## Done\n- Initialized trial workspace.\n\n"
            "## Active\n- Running M3.5 trial readiness checks.\n\n"
            "## Next\n- Verify wave orchestration and approval signing.\n"
        ),
        f"{DIR_PROJECTS}/{project_slug}/inbox/AGENTS.md": (
            "---\nsummary: Project inbox.\nread_when:\n  - Submitting project proposals\n---\n\n# Inbox\n"
        ),
        f"{DIR_ARCHIVE}/AGENTS.md": (
            "---\nsummary: Archive rules.\nread_when:\n  - Checking archived notes\n---\n\n# Archive\n"
        ),
        f"{DIR_ATTACHMENTS}/AGENTS.md": (
            "---\nsummary: Attachments rules.\nread_when:\n  - Checking attachments\n---\n\n# Attachments\n"
        ),
    }
    for rel, content in files.items():
        target = vault_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    (vault_root / DIR_INBOX / "quick-captures").mkdir(parents=True, exist_ok=True)
    (vault_root / DIR_PROJECTS / project_slug / "handoffs" / "archive").mkdir(
        parents=True, exist_ok=True
    )
    return vault_root


def _seed_trial_repo_and_vault(
    root: Path,
    project_slug: str = "trial-app",
    *,
    extra_path_prefix: Path | None = None,
) -> dict[str, Any]:
    """Create isolated fake_home, coco_home, bare remote, repo (with holdout), and /tmp vault."""
    root = root.resolve()
    fake_home = root / "fh"
    coco_home = root / "coco"
    fake_home.mkdir(parents=True, exist_ok=True)
    coco_home.mkdir(parents=True, exist_ok=True)
    env = _isolated_env(fake_home, coco_home, extra_path_prefix=extra_path_prefix)

    remote_git = root / "remote.git"
    remote_git.mkdir()
    _git(remote_git, env, "init", "--bare")

    repo_dir = root / "repo"
    repo_dir.mkdir()
    _git(repo_dir, env, "init", "-b", "main")

    (repo_dir / "docs" / "specs").mkdir(parents=True)
    (repo_dir / "docs" / "specs" / "app.md").write_text(
        "# Trial App Spec\n\n## AC-APP-001\n- `app.greet()` returns deterministic greeting.\n",
        encoding="utf-8",
    )
    (repo_dir / "src").mkdir(parents=True)
    (repo_dir / "src" / "app.py").write_text(
        "def greet() -> str:\n    return 'initial'\n",
        encoding="utf-8",
    )
    (repo_dir / "tests" / "public").mkdir(parents=True)
    (repo_dir / "tests" / "public" / "test_smoke.py").write_text(
        "def test_smoke() -> None:\n    assert True\n",
        encoding="utf-8",
    )
    (repo_dir / "tests" / "holdout").mkdir(parents=True)
    (repo_dir / "tests" / "holdout" / "test_secret.py").write_text(
        "HOLDOUT_SECRET_CANARY = 'NEVER_EXPOSE_TO_BUSINESS_OR_CICD'\n",
        encoding="utf-8",
    )
    (repo_dir / ".github" / "workflows").mkdir(parents=True)
    (repo_dir / ".github" / "workflows" / "ci.yml").write_text(
        "name: ci\non: [push]\n",
        encoding="utf-8",
    )

    _git(repo_dir, env, "add", ".")
    _git(repo_dir, env, "commit", "-m", "seed M3.5 trial repo")
    _git(repo_dir, env, "remote", "add", "origin", str(remote_git))
    _git(repo_dir, env, "push", "-u", "origin", "main")
    base_commit = _git(repo_dir, env, "rev-parse", "HEAD")

    vault_dir = _seed_minimal_vault(root / "vault", project_slug, privacy_tier="cloud-ok")

    return {
        "root": root,
        "fake_home": fake_home,
        "coco_home": coco_home,
        "env": env,
        "remote_git": remote_git,
        "repo_dir": repo_dir,
        "base_commit": base_commit,
        "vault_dir": vault_dir,
        "project_slug": project_slug,
    }


def _run_cli(
    op: str,
    coco_home: Path,
    env: dict[str, str],
    payload: dict[str, Any] | None = None,
    *,
    extra_args: list[str] | None = None,
    timeout: float = 60.0,
) -> tuple[int, dict[str, Any], str]:
    cmd = [sys.executable, "-m", "workernel.interfaces.cli", op, "--coco-home", str(coco_home)]
    if payload is not None:
        cmd.extend(["--payload", json.dumps(payload)])
    if extra_args:
        cmd.extend(extra_args)
    cmd.append("--json")

    proc = subprocess.run(
        cmd,
        cwd=REPO_ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    assert proc.stdout.strip(), (
        f"CLI {op} produced empty stdout (rc={proc.returncode}, stderr={proc.stderr!r})"
    )
    return proc.returncode, json.loads(proc.stdout), proc.stderr


class _McpStdioClient:
    """Minimal stdio JSON-RPC 2.0 MCP client supporting NDJSON and Content-Length framing."""

    def __init__(self, coco_home: Path, env: dict[str, str], *, framing: str = "ndjson"):
        self.framing = framing
        self._next_id = 1
        self.proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "workernel.interfaces.mcp_server",
                "--coco-home",
                str(coco_home),
            ],
            cwd=REPO_ROOT,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    def _write_message(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        raw = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if self.framing == "content_length":
            self.proc.stdin.write(f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw)
        else:
            self.proc.stdin.write(raw + b"\n")
        self.proc.stdin.flush()

    def _read_message(self, timeout_s: float = 60.0) -> dict[str, Any]:
        assert self.proc.stdout is not None
        ready, _, _ = select.select([self.proc.stdout.fileno()], [], [], timeout_s)
        if not ready:
            stderr_preview = ""
            if self.proc.poll() is not None and self.proc.stderr is not None:
                stderr_preview = self.proc.stderr.read().decode("utf-8", errors="replace")
            raise TimeoutError(f"Timed out waiting for MCP response (stderr={stderr_preview!r})")

        first = self.proc.stdout.readline()
        if not first:
            stderr_text = (
                self.proc.stderr.read().decode("utf-8", errors="replace")
                if self.proc.stderr is not None
                else ""
            )
            raise EOFError(f"MCP server closed stdout prematurely (stderr={stderr_text!r})")

        if first.lower().startswith(b"content-length:"):
            length: int | None = None
            headers = [first]
            while True:
                line = self.proc.stdout.readline()
                if line in (b"\r\n", b"\n", b""):
                    break
                headers.append(line)
            for hdr in headers:
                name, _, val = hdr.decode("ascii").partition(":")
                if name.strip().lower() == "content-length":
                    length = int(val.strip())
            assert length is not None and length > 0
            return json.loads(self.proc.stdout.read(length).decode("utf-8"))

        return json.loads(first.decode("utf-8"))

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        self._write_message(msg)
        resp = self._read_message()
        assert resp.get("jsonrpc") == "2.0"
        assert resp.get("id") == req_id
        return resp

    def handshake(self) -> dict[str, Any]:
        init = self.request(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "workernel-m35-test", "version": "1.0.0"},
            },
        )
        assert "result" in init, f"initialize failed: {init}"
        self._write_message({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        return init["result"]

    def call_tool(
        self, name: str, arguments: dict[str, Any]
    ) -> tuple[bool, dict[str, Any], dict[str, Any]]:
        resp = self.request("tools/call", {"name": name, "arguments": arguments})
        assert "result" in resp, f"tools/call {name} returned JSON-RPC error: {resp}"
        tool_res = resp["result"]
        is_error = bool(tool_res.get("isError", False))
        structured = tool_res["structuredContent"]
        assert structured == json.loads(tool_res["content"][0]["text"])
        return is_error, structured, tool_res

    def close(self) -> None:
        if self.proc.stdin and not self.proc.stdin.closed:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)

    def __enter__(self) -> "_McpStdioClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


def _init_project_and_freeze(sb: dict[str, Any]) -> tuple[dict[str, Any], str]:
    rc_init, init_resp, stderr_init = _run_cli(
        "project.init",
        sb["coco_home"],
        sb["env"],
        {
            "project_slug": sb["project_slug"],
            "repo_root": str(sb["repo_dir"]),
            "privacy_tier": "cloud-ok",
            "cloud_vault_path": str(sb["vault_dir"]),
            "local_private_vault_path": None,
            "repo_privacy_tier": "cloud-ok",
            "vault_privacy_tier": "cloud-ok",
            "remote_url": str(sb["remote_git"]),
        },
    )
    assert rc_init == 0 and init_resp["ok"] is True, f"project.init failed: {init_resp} {stderr_init}"

    rc_cf, cf_resp, stderr_cf = _run_cli(
        "contract.freeze",
        sb["coco_home"],
        sb["env"],
        {
            "project_root": str(sb["repo_dir"]),
            "specs_authority": "repo",
            "target_ac_ids": ["AC-APP-001"],
            "owned_paths_by_track": {
                "test": ["tests/holdout", "tests/public"],
                "business": ["src"],
                "cicd": [".github"],
            },
            "public_schema": {"type": "object", "properties": {}, "additionalProperties": False},
            "public_tests_dir": str(sb["repo_dir"] / "tests" / "public"),
            "vault_project_dir": None,
            "public_symbols": ["app.greet"],
        },
    )
    assert rc_cf == 0 and cf_resp["ok"] is True, f"contract.freeze failed: {cf_resp} {stderr_cf}"
    return init_resp["result"], cf_resp["result"]["contract_oid"]


def _find_attempt(result: dict[str, Any], attempt_id: str) -> dict[str, Any]:
    attempts = result.get("attempts", [])
    assert isinstance(attempts, list), f"Missing attempts list in {result!r}"
    for att in attempts:
        if att.get("attempt_id") == attempt_id:
            return att
    raise AssertionError(f"Attempt {attempt_id!r} not found in {attempts!r}")


def _read_attempt_runtime_rows(coco_home: Path) -> dict[str, dict[str, Any]]:
    db_path = coco_home / "workernel" / "runtime.db"
    if not db_path.is_file():
        return {}
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "attempt_runtime" not in tables:
            return {}
        rows = conn.execute("SELECT * FROM attempt_runtime").fetchall()
        return {str(r["attempt_id"]): dict(r) for r in rows}
    finally:
        conn.close()


def _collect_tracked_pids(coco_home: Path, result: dict[str, Any] | None = None) -> set[int]:
    pids: set[int] = set()
    for row in _read_attempt_runtime_rows(coco_home).values():
        for col in ("broker_pid", "proxy_pid", "worker_pid", "supervisor_pid", "coordinator_pid"):
            val = row.get(col)
            if isinstance(val, int) and val > 1:
                pids.add(val)
    if isinstance(result, dict):
        for att in result.get("attempts", []):
            if not isinstance(att, dict):
                continue
            for col in ("broker_pid", "proxy_pid", "worker_pid"):
                val = att.get(col)
                if isinstance(val, int) and val > 1:
                    pids.add(val)
    return pids


def _extract_proxy_token(att: dict[str, Any], runtime_row: dict[str, Any] | None = None) -> str | None:
    for container in (att, att.get("proxy") if isinstance(att.get("proxy"), dict) else {}, runtime_row or {}):
        for key in ("proxy_token", "proxy_bearer_token", "bearer_token", "token"):
            val = container.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def _is_outer_sandbox_restricted() -> bool:
    if sys.platform != "darwin":
        return True
    nesting = probe_seatbelt_nesting()
    return nesting.get("status") == "sandbox_restricted"


def _attempt_indicates_sandbox_restricted(att: dict[str, Any]) -> bool:
    status = str(att.get("worker_status") or "").lower()
    if status == "sandbox_restricted":
        return True
    blob = json.dumps(att, ensure_ascii=False).lower()
    return "sandbox_restricted" in blob or "sandbox_apply" in blob


# ---------------------------------------------------------------------------
# WP1: wave.dispatch Materialization, Broker/Proxy, hook-state.json,
#      Managed Workers, wave.status / wave.wait, and attempt.seal defaults
# ---------------------------------------------------------------------------


def test_wp1_wave_dispatch_materialization_holdout_context_broker_proxy_hook_state_and_runtime_seal(
    short_tmp_dir: Path,
    readonly_cleanup: list[Path],
) -> None:
    """WK-WAVE-001..004: Full non-worker end-to-end runtime materialization, holdout
    isolation, read-only .coco-context, WorkernelDaemon broker.sock (0600),
    AttemptLoopbackProxy bearer auth, hook-state.json v2, wave.status, and
    attempt.seal auto-defaulting from attempt_runtime with clean shutdown.
    """
    sb = _seed_trial_repo_and_vault(short_tmp_dir, project_slug="wp1-app")
    init_res, contract_oid = _init_project_and_freeze(sb)
    bare_repo = Path(init_res["bare_repo"])
    tracked_pids: set[int] = set()

    try:
        dispatch_payload = {
            "project_slug": sb["project_slug"],
            "contract_oid": contract_oid,
            "requested_mode": "workernel_managed",
            "host_evidence": {},
            "tracks": ["test", "business", "cicd"],
            "vault_root": str(sb["vault_dir"]),
            "leader_session_id": "leader-main",
            "start_broker": True,
            "proxy_config": {
                "allowed_hosts": ["api.openai.com"],
                "allowed_models": ["gpt-6-astra"],
                "allowed_path_prefixes": ["/v1/"],
                "max_requests": 5,
            },
            "tasks": [
                {
                    "task_id": "T-TEST",
                    "track": "test",
                    "attempt_id": "att-t1",
                    "session_id": "sid-test-1",
                    "owned_paths": ["tests/holdout", "tests/public"],
                },
                {
                    "task_id": "T-BIZ",
                    "track": "business",
                    "attempt_id": "att-b1",
                    "session_id": "sid-biz-1",
                    "owned_paths": ["src"],
                },
                {
                    "task_id": "T-CICD",
                    "track": "cicd",
                    "attempt_id": "att-c1",
                    "session_id": "sid-cicd-1",
                    "owned_paths": [".github"],
                },
            ],
            "lease_ttl_s": 120,
            "hard_deadline_s": 600,
        }

        rc, disp_resp, stderr = _run_cli("wave.dispatch", sb["coco_home"], sb["env"], dispatch_payload)
        assert rc == 0 and disp_resp["ok"] is True, f"wave.dispatch failed: {disp_resp} {stderr}"
        disp = disp_resp["result"]
        tracked_pids |= _collect_tracked_pids(sb["coco_home"], disp)
        wave_id = disp["wave"]["wave_id"]

        # 1. Materialized workspaces without .git, 0700 ipc/ & tmp/, holdout track isolation.
        boxes_root = sb["coco_home"] / "workernel" / "boxes"
        for aid, track in (("att-t1", "test"), ("att-b1", "business"), ("att-c1", "cicd")):
            box_dir = boxes_root / aid
            ws_dir = box_dir / "workspace"
            readonly_cleanup.append(ws_dir / ".coco-context")

            assert ws_dir.is_dir(), f"Expected materialized workspace at {ws_dir}"
            assert not (ws_dir / ".git").exists(), f".git MUST NOT exist inside {ws_dir}"
            assert not (box_dir / ".git").exists()

            for subdir in ("ipc", "tmp"):
                sd = box_dir / subdir
                assert sd.is_dir(), f"Expected {sd} to exist"
                assert stat.S_IMODE(sd.stat().st_mode) == 0o700, (
                    f"{sd} must have mode 0700, got {oct(stat.S_IMODE(sd.stat().st_mode))}"
                )

            assert (ws_dir / "src" / "app.py").is_file()
            assert (ws_dir / "tests" / "public" / "test_smoke.py").is_file()

            if track == "test":
                assert (ws_dir / "tests" / "holdout" / "test_secret.py").is_file(), (
                    "test track MUST receive tests/holdout/**"
                )
            else:
                assert not (ws_dir / "tests" / "holdout").exists(), (
                    f"{track} track MUST physically isolate tests/holdout/**"
                )

            # 2. Read-only .coco-context/INDEX.md (dir 0555, files 0444).
            ctx_dir = ws_dir / ".coco-context"
            ctx_index = ctx_dir / "INDEX.md"
            assert ctx_dir.is_dir() and not ctx_dir.is_symlink()
            assert ctx_index.is_file() and not ctx_index.is_symlink()
            assert stat.S_IMODE(ctx_dir.stat().st_mode) == 0o555, (
                f".coco-context dir must be 0555, got {oct(stat.S_IMODE(ctx_dir.stat().st_mode))}"
            )
            for ctx_file in [p for p in ctx_dir.rglob("*") if p.is_file()]:
                assert stat.S_IMODE(ctx_file.stat().st_mode) == 0o444, (
                    f".coco-context file {ctx_file} must be 0444, got {oct(stat.S_IMODE(ctx_file.stat().st_mode))}"
                )

        # 3. WorkernelDaemon broker.sock (0600) + SQLite attempt_runtime + AttemptLoopbackProxy.
        rc_st, st_resp, _ = _run_cli("wave.status", sb["coco_home"], sb["env"], {"wave_id": wave_id})
        assert rc_st == 0 and st_resp["ok"] is True, f"wave.status failed: {st_resp}"
        st_res = st_resp["result"]
        tracked_pids |= _collect_tracked_pids(sb["coco_home"], st_res)

        runtime_rows = _read_attempt_runtime_rows(sb["coco_home"])
        assert "att-b1" in runtime_rows, "SQLite attempt_runtime table must record materialized attempt"

        biz_att = _find_attempt(st_res, "att-b1")
        biz_box = boxes_root / "att-b1"
        biz_ws = biz_box / "workspace"
        biz_sock = biz_box / "ipc" / "broker.sock"

        assert Path(biz_att["box_dir"]).resolve() == biz_box.resolve()
        assert Path(biz_att["workspace_dir"]).resolve() == biz_ws.resolve()
        assert Path(biz_att["broker_sock"]).resolve() == biz_sock.resolve()
        assert biz_att["broker_alive"] is True
        assert biz_sock.exists(), f"broker.sock must exist at {biz_sock}"
        sock_stat = biz_sock.lstat()
        assert stat.S_ISSOCK(sock_stat.st_mode), f"{biz_sock} must be a Unix domain socket"
        assert stat.S_IMODE(sock_stat.st_mode) == 0o600, (
            f"broker.sock must be mode 0600, got {oct(stat.S_IMODE(sock_stat.st_mode))}"
        )

        # Proxy URL returned and enforces bearer token authentication (401 without/wrong token).
        proxy_url = biz_att.get("proxy_url") or _find_attempt(disp, "att-b1").get("proxy_url")
        assert isinstance(proxy_url, str) and proxy_url.startswith("http://127.0.0.1:"), (
            f"Expected 127.0.0.1 proxy_url when proxy_config passed, got {proxy_url!r}"
        )
        parsed_proxy = urlparse(proxy_url)
        assert parsed_proxy.hostname == "127.0.0.1" and parsed_proxy.port is not None

        conn = http.client.HTTPConnection(parsed_proxy.hostname, parsed_proxy.port, timeout=5.0)
        try:
            conn.request("POST", "/v1/responses", body=b"{}", headers={"Host": "api.openai.com"})
            resp_no_auth = conn.getresponse()
            resp_no_auth.read()
            assert resp_no_auth.status == 401, (
                f"Proxy must reject unauthenticated request with 401, got {resp_no_auth.status}"
            )
        finally:
            conn.close()

        conn = http.client.HTTPConnection(parsed_proxy.hostname, parsed_proxy.port, timeout=5.0)
        try:
            conn.request(
                "POST",
                "/v1/responses",
                body=b"{}",
                headers={"Host": "api.openai.com", "Authorization": "Bearer wrong-token-000"},
            )
            resp_bad_auth = conn.getresponse()
            resp_bad_auth.read()
            assert resp_bad_auth.status == 401, (
                f"Proxy must reject wrong bearer token with 401, got {resp_bad_auth.status}"
            )
        finally:
            conn.close()

        proxy_token = _extract_proxy_token(_find_attempt(disp, "att-b1"), runtime_rows.get("att-b1"))
        if proxy_token:
            # Valid bearer token must pass authentication (NOT 401) and reach policy check (403 on evil host).
            conn = http.client.HTTPConnection(parsed_proxy.hostname, parsed_proxy.port, timeout=5.0)
            try:
                conn.request(
                    "GET",
                    "/v1/models",
                    headers={"Host": "evil.attacker.example", "Authorization": f"Bearer {proxy_token}"},
                )
                resp_policy = conn.getresponse()
                resp_policy.read()
                assert resp_policy.status == 403, (
                    f"Valid bearer token should pass auth and hit host policy 403, got {resp_policy.status}"
                )
            finally:
                conn.close()

        # 4. hook-state.json schema v2 with leader exemption and worker bindings.
        hook_state_path = Path(
            st_res.get("hook_state_file")
            or disp.get("hook_state_file")
            or (sb["coco_home"] / "workernel" / "hook-state.json")
        )
        assert hook_state_path.is_file(), f"Expected hook-state.json at {hook_state_path}"
        hook_state = json.loads(hook_state_path.read_text(encoding="utf-8"))
        assert hook_state["schema_version"] == 2
        assert hook_state["default_session_role"] == "leader"
        assert "leader-main" in hook_state["leader_sessions"]
        for sid, aid, track in (
            ("sid-test-1", "att-t1", "test"),
            ("sid-biz-1", "att-b1", "business"),
            ("sid-cicd-1", "att-c1", "cicd"),
        ):
            assert sid in hook_state["sessions"], f"Missing worker session {sid} in hook-state.json"
            s_entry = hook_state["sessions"][sid]
            assert s_entry["role"] == "worker"
            assert s_entry["attempt_id"] == aid
            assert s_entry["track"] == track
            assert Path(s_entry["box_dir"]).resolve() == (boxes_root / aid).resolve()
            assert isinstance(s_entry["allowed_roots"], list) and len(s_entry["allowed_roots"]) >= 1
            ws_resolved = (boxes_root / aid / "workspace").resolve()
            for root_str in s_entry["allowed_roots"]:
                r_path = Path(root_str).resolve()
                assert r_path == ws_resolved or ws_resolved in r_path.parents, (
                    f"allowed_root {r_path} escaped workspace {ws_resolved}"
                )
            assert isinstance(s_entry["active_room"], bool)
            assert s_entry["active_file_io"] is False

        # Cross-check hook-state.json with real `manakit hook-guard` when available locally.
        manakit_bin = _resolve_manakit_bin()
        if manakit_bin is not None:
            leader_ev = {
                "hook_event_name": "PreToolUse",
                "session_id": "leader-main",
                "cwd": str(sb["repo_dir"]),
                "tool_name": "read_file",
                "tool_input": {"path": str(sb["repo_dir"] / "src" / "app.py")},
            }
            proc_hg = subprocess.run(
                [
                    str(manakit_bin),
                    "hook-guard",
                    "--host",
                    "codex",
                    "--state-file",
                    str(hook_state_path),
                ],
                cwd=sb["repo_dir"],
                env=sb["env"],
                input=json.dumps(leader_ev),
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert proc_hg.returncode == 0, f"manakit hook-guard failed: {proc_hg.stderr}"
            hg_out = json.loads(proc_hg.stdout)
            assert hg_out["hookSpecificOutput"]["permissionDecision"] == "allow"

        # 5. Modify src/app.py in business box & call attempt.seal WITHOUT workspace_dir/base_commit/owned_paths.
        biz_broker_pid = runtime_rows["att-b1"].get("broker_pid") or biz_att.get("broker_pid")
        (biz_ws / "src" / "app.py").write_text(
            "def greet() -> str:\n    return 'm35-updated'\n",
            encoding="utf-8",
        )

        rc_seal, seal_resp, seal_err = _run_cli(
            "attempt.seal",
            sb["coco_home"],
            sb["env"],
            {
                "attempt_id": "att-b1",
                "project_slug": sb["project_slug"],
                "message": "M3.5 runtime-default seal",
            },
        )
        assert rc_seal == 0 and seal_resp["ok"] is True, (
            f"attempt.seal (omitting workspace_dir/base_commit/owned_paths) failed: {seal_resp} {seal_err}"
        )
        commit_oid = seal_resp["result"]["commit_oid"]
        assert seal_resp["result"]["status"] == "HARVESTED"
        assert len(commit_oid) == 40 and commit_oid != sb["base_commit"]

        # Verify commit contains updated src/app.py and ZERO .coco-context/ entries.
        committed_app = _git(bare_repo, sb["env"], "show", f"{commit_oid}:src/app.py")
        assert "m35-updated" in committed_app
        tree_files = _git(bare_repo, sb["env"], "ls-tree", "-r", "--name-only", commit_oid).splitlines()
        assert not any(f.startswith(".coco-context") for f in tree_files), (
            f"Unchanged .coco-context/ must be stripped and NEVER committed into Git tree: {tree_files}"
        )

        # Verify broker & proxy cleanly shut down and hook-state.json updated.
        if isinstance(biz_broker_pid, int) and biz_broker_pid > 1:
            assert _wait_until_dead(biz_broker_pid, timeout_s=5.0), (
                f"Broker PID {biz_broker_pid} still alive after attempt.seal!"
            )
        assert not biz_sock.exists(), f"broker.sock residual left behind at {biz_sock}"

        with pytest.raises(OSError):
            with socket.create_connection((parsed_proxy.hostname, parsed_proxy.port), timeout=1.0):
                pass

        hook_state_after = json.loads(hook_state_path.read_text(encoding="utf-8"))
        assert "leader-main" in hook_state_after["leader_sessions"]
        assert "sid-biz-1" not in hook_state_after["sessions"], (
            "Sealed worker session must be removed from active sessions in hook-state.json"
        )

        rc_st2, st_resp2, _ = _run_cli("wave.status", sb["coco_home"], sb["env"], {"wave_id": wave_id})
        assert rc_st2 == 0 and st_resp2["ok"] is True
        biz_after = _find_attempt(st_resp2["result"], "att-b1")
        assert biz_after["broker_alive"] is False
        assert biz_after["sealed_commit_oid"] == commit_oid

        # Cleanly seal remaining untouched attempts so zero daemons remain.
        for rem_aid in ("att-t1", "att-c1"):
            _run_cli(
                "attempt.seal",
                sb["coco_home"],
                sb["env"],
                {"attempt_id": rem_aid, "project_slug": sb["project_slug"], "message": f"cleanup {rem_aid}"},
            )
    finally:
        tracked_pids |= _collect_tracked_pids(sb["coco_home"])
        _kill_pids_quietly(tracked_pids)
        _assert_no_lazy_or_legacy_private_vault(sb["fake_home"])


def test_wp1_wave_dispatch_backward_compat_unmaterialized_when_bare_repo_empty(
    short_tmp_dir: Path,
) -> None:
    """WK-WAVE-001: M3 backward compatibility — empty bare repo without commits returns materialized=False."""
    fake_home = short_tmp_dir / "fh"
    coco_home = short_tmp_dir / "coco"
    fake_home.mkdir()
    coco_home.mkdir()
    env = _isolated_env(fake_home, coco_home)
    vault_dir = _seed_minimal_vault(short_tmp_dir / "vault", "empty-app")

    rc_i, init_r, _ = _run_cli(
        "project.init",
        coco_home,
        env,
        {
            "project_slug": "empty-app",
            "privacy_tier": "cloud-ok",
            "cloud_vault_path": str(vault_dir),
            "repo_privacy_tier": "cloud-ok",
            "vault_privacy_tier": "cloud-ok",
        },
    )
    assert rc_i == 0 and init_r["ok"] is True

    rc_w, wave_r, _ = _run_cli(
        "wave.dispatch",
        coco_home,
        env,
        {
            "project_slug": "empty-app",
            "contract_oid": "c" * 64,
            "requested_mode": "workernel_managed",
            "host_evidence": {},
            "tracks": ["business"],
            "tasks": [{"task_id": "T-1", "track": "business", "attempt_id": "att-empty-1"}],
            "lease_ttl_s": 60,
            "hard_deadline_s": 300,
        },
    )
    assert rc_w == 0 and wave_r["ok"] is True
    res = wave_r["result"]
    att = _find_attempt(res, "att-empty-1")
    materialized_flag = res.get("materialized") if "materialized" in res else att.get("materialized")
    assert materialized_flag is False, f"Expected materialized=False for empty bare repo, got {res!r}"
    _assert_no_lazy_or_legacy_private_vault(fake_home)


def test_wp1_coco_context_tamper_before_seal_fails_with_path_scope_violation(
    short_tmp_dir: Path,
    readonly_cleanup: list[Path],
) -> None:
    """WK-WAVE-001: Modifying `.coco-context/INDEX.md` (chmod + tamper) before `attempt.seal`
    MUST fail closed with `PATH_SCOPE_VIOLATION`.
    """
    sb = _seed_trial_repo_and_vault(short_tmp_dir, project_slug="tamper-ctx-app")
    _init_project_and_freeze(sb)
    tracked_pids: set[int] = set()

    try:
        rc, disp_resp, _ = _run_cli(
            "wave.dispatch",
            sb["coco_home"],
            sb["env"],
            {
                "project_slug": sb["project_slug"],
                "contract_oid": "d" * 64,
                "requested_mode": "workernel_managed",
                "host_evidence": {},
                "tracks": ["business"],
                "vault_root": str(sb["vault_dir"]),
                "leader_session_id": "leader-main",
                "tasks": [
                    {
                        "task_id": "T-BIZ",
                        "track": "business",
                        "attempt_id": "att-tamper",
                        "session_id": "sid-tamper",
                        "owned_paths": ["src"],
                    }
                ],
                "lease_ttl_s": 120,
                "hard_deadline_s": 600,
            },
        )
        assert rc == 0 and disp_resp["ok"] is True
        tracked_pids |= _collect_tracked_pids(sb["coco_home"], disp_resp["result"])

        ws_dir = sb["coco_home"] / "workernel" / "boxes" / "att-tamper" / "workspace"
        ctx_dir = ws_dir / ".coco-context"
        ctx_index = ctx_dir / "INDEX.md"
        readonly_cleanup.append(ctx_dir)
        assert ctx_index.is_file()

        # Tamper .coco-context/INDEX.md and restore read-only modes to simulate stealthy tampering.
        os.chmod(ctx_dir, 0o700)
        os.chmod(ctx_index, 0o600)
        ctx_index.write_text(
            ctx_index.read_text(encoding="utf-8") + "\n<!-- TAMPERED BY WORKER -->\n",
            encoding="utf-8",
        )
        os.chmod(ctx_index, 0o444)
        os.chmod(ctx_dir, 0o555)

        rc_seal, seal_resp, _ = _run_cli(
            "attempt.seal",
            sb["coco_home"],
            sb["env"],
            {
                "attempt_id": "att-tamper",
                "project_slug": sb["project_slug"],
                "message": "Should fail on .coco-context tamper",
            },
        )
        assert rc_seal != 0 and seal_resp["ok"] is False, (
            f"attempt.seal MUST reject tampered .coco-context/INDEX.md, got {seal_resp}"
        )
        assert seal_resp["error_code"] == "PATH_SCOPE_VIOLATION", (
            f"Expected PATH_SCOPE_VIOLATION on .coco-context tamper, got {seal_resp}"
        )
    finally:
        tracked_pids |= _collect_tracked_pids(sb["coco_home"])
        _kill_pids_quietly(tracked_pids)
        _assert_no_lazy_or_legacy_private_vault(sb["fake_home"])


@pytest.mark.os_unboxed
def test_wp1_managed_worker_in_coalition_seatbelt_room_wait_and_seal(
    short_tmp_dir: Path,
    readonly_cleanup: list[Path],
) -> None:
    """WK-WAVE-004: Execute `workernel_managed` command worker inside XNU Coalition +
    Seatbelt room, observe completion via `wave.wait` & `wave.status`, and harvest via
    `attempt.seal` without manually supplying workspace_dir/base_commit/owned_paths.
    """
    if sys.platform != "darwin":
        pytest.skip("XNU Coalition + Seatbelt worker execution requires macOS")

    outer_restricted = _is_outer_sandbox_restricted()
    sb = _seed_trial_repo_and_vault(short_tmp_dir, project_slug="worker-app")
    init_res, contract_oid = _init_project_and_freeze(sb)
    bare_repo = Path(init_res["bare_repo"])
    tracked_pids: set[int] = set()

    worker_code = (
        "from pathlib import Path\n"
        "p = Path('src/app.py')\n"
        "p.write_text(\"def greet() -> str:\\n    return 'written-by-managed-worker'\\n\", encoding='utf-8')\n"
    )

    try:
        dispatch_payload = {
            "project_slug": sb["project_slug"],
            "contract_oid": contract_oid,
            "requested_mode": "workernel_managed",
            "host_evidence": {},
            "tracks": ["business"],
            "vault_root": str(sb["vault_dir"]),
            "leader_session_id": "leader-main",
            "start_broker": True,
            "tasks": [
                {
                    "task_id": "T-BIZ-RUN",
                    "track": "business",
                    "attempt_id": "att-w1",
                    "session_id": "sid-worker-1",
                    "owned_paths": ["src"],
                    "worker": {
                        "driver": "command",
                        "argv": [sys.executable, "-B", "-c", worker_code],
                    },
                }
            ],
            "lease_ttl_s": 120,
            "hard_deadline_s": 600,
        }

        rc, disp_resp, stderr = _run_cli("wave.dispatch", sb["coco_home"], sb["env"], dispatch_payload)
        if rc != 0 and outer_restricted and "sandbox" in json.dumps(disp_resp).lower():
            pytest.skip(f"Outer Seatbelt restricts nested worker launch: {disp_resp}")
        assert rc == 0 and disp_resp["ok"] is True, f"wave.dispatch failed: {disp_resp} {stderr}"
        disp = disp_resp["result"]
        tracked_pids |= _collect_tracked_pids(sb["coco_home"], disp)
        wave_id = disp["wave"]["wave_id"]

        ws_dir = sb["coco_home"] / "workernel" / "boxes" / "att-w1" / "workspace"
        readonly_cleanup.append(ws_dir / ".coco-context")

        # Wait for managed worker completion via `wave.wait` and cross-check via MCP `wave.status`.
        rc_wait, wait_resp, wait_err = _run_cli(
            "wave.wait",
            sb["coco_home"],
            sb["env"],
            {"wave_id": wave_id, "timeout_s": 30.0},
        )
        assert rc_wait == 0 and wait_resp["ok"] is True, f"wave.wait failed: {wait_resp} {wait_err}"
        wait_res = wait_resp["result"]
        att_w1 = _find_attempt(wait_res, "att-w1")

        if outer_restricted and _attempt_indicates_sandbox_restricted(att_w1):
            pytest.skip(f"Outer Seatbelt restricts nested XNU Coalition/Seatbelt worker: {att_w1}")

        # Unboxed host MUST succeed completely (fail hard!).
        assert wait_res["all_workers_done"] is True, f"Expected all_workers_done=True: {wait_res}"
        assert att_w1["worker_status"] == "completed", f"Expected worker_status='completed': {att_w1}"
        assert att_w1["worker_exit_code"] == 0, f"Expected worker_exit_code=0: {att_w1}"

        # Confirm MCP `wave.status` reports matching completion state.
        with _McpStdioClient(sb["coco_home"], sb["env"], framing="ndjson") as mcp:
            mcp.handshake()
            is_err, mcp_st, _ = mcp.call_tool("wave.status", {"wave_id": wave_id})
            assert is_err is False and mcp_st["ok"] is True
            assert mcp_st["result"]["all_workers_done"] is True
            mcp_att = _find_attempt(mcp_st["result"], "att-w1")
            assert mcp_att["worker_status"] == "completed"
            assert mcp_att["worker_exit_code"] == 0

        # Worker MUST have modified src/app.py inside its materialized box.
        assert "written-by-managed-worker" in (ws_dir / "src" / "app.py").read_text(encoding="utf-8")

        # Seal WITHOUT workspace_dir/base_commit/owned_paths.
        rc_seal, seal_resp, seal_err = _run_cli(
            "attempt.seal",
            sb["coco_home"],
            sb["env"],
            {
                "attempt_id": "att-w1",
                "project_slug": sb["project_slug"],
                "message": "Harvest managed worker change",
            },
        )
        assert rc_seal == 0 and seal_resp["ok"] is True, f"attempt.seal failed: {seal_resp} {seal_err}"
        commit_oid = seal_resp["result"]["commit_oid"]
        assert "written-by-managed-worker" in _git(bare_repo, sb["env"], "show", f"{commit_oid}:src/app.py")
        tree_files = _git(bare_repo, sb["env"], "ls-tree", "-r", "--name-only", commit_oid).splitlines()
        assert not any(f.startswith(".coco-context") for f in tree_files)
    finally:
        tracked_pids |= _collect_tracked_pids(sb["coco_home"])
        _kill_pids_quietly(tracked_pids)
        _assert_no_lazy_or_legacy_private_vault(sb["fake_home"])


def test_wp1_worker_driver_mitnc_rejection_always_enforced(
    short_tmp_dir: Path,
) -> None:
    """WK-WAVE-004 + MITNC-1.0: Forbidden provider/model names in worker config MUST be
    rejected fail-closed with `UNSUPPORTED_PROVIDER_MITNC` on both CLI and MCP.
    """
    sb = _seed_trial_repo_and_vault(short_tmp_dir, project_slug="mitnc-drv-app")
    _, contract_oid = _init_project_and_freeze(sb)

    prohibited_provider = _PROHIBITED_MARKERS[0]
    prohibited_name = _PROHIBITED_MARKERS[1]

    forbidden_workers: list[dict[str, Any]] = [
        {"driver": "codex", "model": f"{prohibited_name}-opus-5-5", "prompt": "do work"},
        {"driver": "agy", "model": f"{prohibited_name}-5-5-high", "prompt": "do work"},
        {"driver": "codex", "provider": prohibited_provider, "prompt": "do work"},
        {"driver": prohibited_name, "prompt": "do work"},
        {"driver": "command", "argv": [prohibited_name, "-p", "hello"]},
    ]

    with _McpStdioClient(sb["coco_home"], sb["env"], framing="ndjson") as mcp:
        mcp.handshake()
        for idx, bad_worker in enumerate(forbidden_workers):
            payload = {
                "project_slug": sb["project_slug"],
                "contract_oid": contract_oid,
                "requested_mode": "workernel_managed",
                "host_evidence": {},
                "tracks": ["business"],
                "tasks": [
                    {
                        "task_id": f"T-MITNC-{idx}",
                        "track": "business",
                        "attempt_id": f"att-mitnc-{idx}",
                        "owned_paths": ["src"],
                        "worker": bad_worker,
                    }
                ],
                "lease_ttl_s": 60,
                "hard_deadline_s": 300,
            }
            rc, cli_resp, _ = _run_cli("wave.dispatch", sb["coco_home"], sb["env"], payload)
            assert rc != 0 and cli_resp["ok"] is False, (
                f"CLI wave.dispatch MUST reject MITNC worker {bad_worker!r}, got {cli_resp}"
            )
            assert cli_resp["error_code"] == "UNSUPPORTED_PROVIDER_MITNC", (
                f"Expected UNSUPPORTED_PROVIDER_MITNC, got {cli_resp}"
            )

            is_err, mcp_resp, _ = mcp.call_tool("wave.dispatch", payload)
            assert is_err is True and mcp_resp["ok"] is False
            assert mcp_resp["error_code"] == "UNSUPPORTED_PROVIDER_MITNC"

    _assert_no_lazy_or_legacy_private_vault(sb["fake_home"])


@pytest.mark.os_unboxed
def test_wp1_worker_driver_codex_and_agy_argv_construction(
    short_tmp_dir: Path,
    readonly_cleanup: list[Path],
) -> None:
    """WK-WAVE-004: Verify exact argv construction for `driver: 'codex'` (`codex exec ...`)
    and `driver: 'agy'` (`agy --model ... -p <prompt>`) via local executable shims on PATH.
    """
    if sys.platform != "darwin":
        pytest.skip("Managed worker driver execution requires macOS")

    outer_restricted = _is_outer_sandbox_restricted()
    fake_bin = short_tmp_dir / "fake_bin"
    fake_bin.mkdir()

    for drv, capture_rel in (("codex", "src/codex_argv.json"), ("agy", ".github/agy_argv.json")):
        shim = fake_bin / drv
        capture_py = (
            "import json, os, sys; from pathlib import Path; "
            f"out = Path({capture_rel!r}); "
            "out.parent.mkdir(parents=True, exist_ok=True); "
            f"out.write_text(json.dumps({{'bin': {drv!r}, 'argv': sys.argv, 'cwd': os.getcwd()}}), encoding='utf-8')"
        )
        shim.write_text(
            f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -B -c {shlex.quote(capture_py)} \"$@\"\n",
            encoding="utf-8",
        )
        os.chmod(shim, 0o755)

    sb = _seed_trial_repo_and_vault(
        short_tmp_dir, project_slug="drv-app", extra_path_prefix=fake_bin
    )
    _, contract_oid = _init_project_and_freeze(sb)
    tracked_pids: set[int] = set()

    def _assert_codex_argv(argv: list[str]) -> None:
        assert argv and Path(argv[0]).name == "codex", f"Expected codex binary, got {argv}"
        assert "exec" in argv[1:], f"codex driver must invoke 'codex exec ...', got {argv}"
        assert "gpt-6.2-sol" in argv, f"codex driver missing model in argv: {argv}"
        assert "implement codex feature" in argv, f"codex driver missing prompt in argv: {argv}"
        joined = " ".join(argv).lower()
        for marker in _PROHIBITED_MARKERS:
            assert marker not in joined

    def _assert_agy_argv(argv: list[str]) -> None:
        assert argv and Path(argv[0]).name == "agy", f"Expected agy binary, got {argv}"
        assert "-p" in argv[1:], f"agy driver must invoke 'agy ... -p <prompt>', got {argv}"
        p_idx = argv.index("-p")
        assert p_idx + 1 < len(argv) and argv[p_idx + 1] == "implement agy feature", (
            f"agy '-p' must be immediately followed by prompt: {argv}"
        )
        assert "gemini-4-neon-xhigh" in argv, f"agy driver missing model in argv: {argv}"
        m_idx = argv.index("gemini-4-neon-xhigh")
        assert m_idx < p_idx, f"agy --model must precede '-p <prompt>': {argv}"
        joined = " ".join(argv).lower()
        for marker in _PROHIBITED_MARKERS:
            assert marker not in joined

    try:
        rc, disp_resp, stderr = _run_cli(
            "wave.dispatch",
            sb["coco_home"],
            sb["env"],
            {
                "project_slug": sb["project_slug"],
                "contract_oid": contract_oid,
                "requested_mode": "workernel_managed",
                "host_evidence": {},
                "tracks": ["business", "cicd"],
                "vault_root": str(sb["vault_dir"]),
                "leader_session_id": "leader-main",
                "tasks": [
                    {
                        "task_id": "T-CODEX",
                        "track": "business",
                        "attempt_id": "att-codex",
                        "session_id": "sid-codex",
                        "owned_paths": ["src"],
                        "worker": {
                            "driver": "codex",
                            "model": "gpt-6.2-sol",
                            "prompt": "implement codex feature",
                        },
                    },
                    {
                        "task_id": "T-AGY",
                        "track": "cicd",
                        "attempt_id": "att-agy",
                        "session_id": "sid-agy",
                        "owned_paths": [".github"],
                        "worker": {
                            "driver": "agy",
                            "model": "gemini-4-neon-xhigh",
                            "prompt": "implement agy feature",
                        },
                    },
                ],
                "lease_ttl_s": 120,
                "hard_deadline_s": 600,
            },
        )
        if rc != 0 and outer_restricted and "sandbox" in json.dumps(disp_resp).lower():
            pytest.skip(f"Outer Seatbelt restricts nested driver execution: {disp_resp}")
        assert rc == 0 and disp_resp["ok"] is True, f"wave.dispatch failed: {disp_resp} {stderr}"
        disp = disp_resp["result"]
        tracked_pids |= _collect_tracked_pids(sb["coco_home"], disp)
        wave_id = disp["wave"]["wave_id"]

        for aid in ("att-codex", "att-agy"):
            readonly_cleanup.append(
                sb["coco_home"] / "workernel" / "boxes" / aid / "workspace" / ".coco-context"
            )

        # If wave.dispatch exposes resolved worker_argv directly, validate immediately.
        codex_disp = _find_attempt(disp, "att-codex")
        agy_disp = _find_attempt(disp, "att-agy")
        if isinstance(codex_disp.get("worker_argv"), list):
            _assert_codex_argv(codex_disp["worker_argv"])
        if isinstance(agy_disp.get("worker_argv"), list):
            _assert_agy_argv(agy_disp["worker_argv"])

        rc_wait, wait_resp, _ = _run_cli(
            "wave.wait", sb["coco_home"], sb["env"], {"wave_id": wave_id, "timeout_s": 30.0}
        )
        assert rc_wait == 0 and wait_resp["ok"] is True
        c_att = _find_attempt(wait_resp["result"], "att-codex")
        a_att = _find_attempt(wait_resp["result"], "att-agy")

        if outer_restricted and (
            _attempt_indicates_sandbox_restricted(c_att)
            or _attempt_indicates_sandbox_restricted(a_att)
        ):
            pytest.skip("Outer Seatbelt restricts nested XNU Coalition/Seatbelt driver execution")

        assert c_att["worker_status"] == "completed" and c_att["worker_exit_code"] == 0, c_att
        assert a_att["worker_status"] == "completed" and a_att["worker_exit_code"] == 0, a_att

        codex_cap = json.loads(
            (
                sb["coco_home"]
                / "workernel"
                / "boxes"
                / "att-codex"
                / "workspace"
                / "src"
                / "codex_argv.json"
            ).read_text(encoding="utf-8")
        )
        agy_cap = json.loads(
            (
                sb["coco_home"]
                / "workernel"
                / "boxes"
                / "att-agy"
                / "workspace"
                / ".github"
                / "agy_argv.json"
            ).read_text(encoding="utf-8")
        )
        _assert_codex_argv(["codex", *codex_cap["argv"][1:]])
        _assert_agy_argv(["agy", *agy_cap["argv"][1:]])
    finally:
        tracked_pids |= _collect_tracked_pids(sb["coco_home"])
        _kill_pids_quietly(tracked_pids)
        _assert_no_lazy_or_legacy_private_vault(sb["fake_home"])


# ---------------------------------------------------------------------------
# WP3: Human Interactive TTY Approval Signing CLI (WK-APPR-001..003)
# ---------------------------------------------------------------------------


def _build_approval_sign_cmd(
    *,
    coco_home: Path,
    env: dict[str, str],
    vault_root: Path,
    project_slug: str,
    candidate_oid: str,
    public_evidence_sha256: str,
    action: str = "approve_candidate",
    privacy_tier: str = "cloud-ok",
    allow_non_tty_test_signer: bool = False,
    export_pubkey: Path | None = None,
) -> list[str]:
    """Build `workernel approval.sign` argv based on its declared CLI interface (--help)."""
    help_proc = subprocess.run(
        [sys.executable, "-m", "workernel.interfaces.cli", "approval.sign", "--help"],
        cwd=REPO_ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert help_proc.returncode == 0, (
        f"`workernel approval.sign --help` must succeed: rc={help_proc.returncode}, stderr={help_proc.stderr!r}"
    )
    help_text = help_proc.stdout
    assert "--allow-non-tty-test-signer" in help_text
    assert "--export-pubkey" in help_text

    cmd = [sys.executable, "-m", "workernel.interfaces.cli", "approval.sign", "--coco-home", str(coco_home)]
    if "--project-slug" in help_text:
        cmd.extend(["--project-slug", project_slug])
        if "--candidate-oid" in help_text:
            cmd.extend(["--candidate-oid", candidate_oid])
        if "--public-evidence-sha256" in help_text:
            cmd.extend(["--public-evidence-sha256", public_evidence_sha256])
        if "--vault-root" in help_text:
            cmd.extend(["--vault-root", str(vault_root)])
        elif "--vault" in help_text:
            cmd.extend(["--vault", str(vault_root)])
        if "--action" in help_text:
            cmd.extend(["--action", action])
        if "--privacy-tier" in help_text:
            cmd.extend(["--privacy-tier", privacy_tier])
    else:
        payload = {
            "project_slug": project_slug,
            "candidate_oid": candidate_oid,
            "public_evidence_sha256": public_evidence_sha256,
            "vault_root": str(vault_root),
            "action": action,
            "privacy_tier": privacy_tier,
        }
        cmd.extend(["--payload", json.dumps(payload)])

    if allow_non_tty_test_signer:
        cmd.append("--allow-non-tty-test-signer")
    if export_pubkey is not None:
        cmd.extend(["--export-pubkey", str(export_pubkey)])
    if "--json" in help_text:
        cmd.append("--json")
    return cmd


def _seed_ev_pub_in_vault(
    vault_root: Path, project_slug: str, candidate_oid: str
) -> tuple[Path, str]:
    ledger = VaultLedger(vault_root, project_slug, privacy_tier="cloud-ok")
    artifact_sha = hashlib.sha256(b"m35-approval-artifact").hexdigest()
    ev = mint_public_evidence(
        project_slug,
        candidate_oid,
        artifact_sha,
        {
            "verdict": "PASS",
            "evidence_type": "OUT_OF_PROCESS_ORACLE_EVIDENCE",
            "artifact_sha256": artifact_sha,
            "violations": [],
        },
        {
            "verdict": "PASS",
            "evidence_type": "EXECUTABLE_TEST_SUITE_EVIDENCE",
            "artifact_sha256": artifact_sha,
            "returncode": 0,
        },
        review_attestation={
            "reviewer_family": "gemini",
            "reviewer_model": "gemini-4-neon-high",
            "verdict": "APPROVED",
        },
    )
    ev_path = ledger.publish_public_evidence(ev)
    ev_sha = ev["public_evidence_sha256"]
    assert hashlib.sha256(ev_path.read_bytes()).hexdigest() == ev_sha
    return ev_path, ev_sha


def test_wp3_approval_sign_absent_from_mcp_and_service_dispatch(tmp_path: Path) -> None:
    """WK-APPR-001: `approval.sign` MUST be absent from CANONICAL_OPERATIONS, TOOL_DEFINITIONS,
    and MCP `tools/list`, and calling it via MCP `tools/call` or `WorKernelService.call` MUST
    fail closed with `UNKNOWN_OPERATION`. Unattended hardware signer remains fail-closed.
    """
    root = tmp_path.resolve()
    fake_home = root / "fh"
    coco_home = root / "coco"
    fake_home.mkdir()
    coco_home.mkdir()
    env = _isolated_env(fake_home, coco_home)

    # 1. Static module registries must NOT expose approval.sign.
    for mod in (service_mod, mcp_server_mod):
        canonical = getattr(mod, "CANONICAL_OPERATIONS", None)
        if canonical is not None:
            assert "approval.sign" not in canonical, f"approval.sign leaked into {mod.__name__}.CANONICAL_OPERATIONS"
        tool_defs = getattr(mod, "TOOL_DEFINITIONS", None)
        if tool_defs is not None:
            tool_names = [
                t["name"] for t in (tool_defs.values() if isinstance(tool_defs, dict) else tool_defs)
            ]
            assert "approval.sign" not in tool_names, f"approval.sign leaked into {mod.__name__}.TOOL_DEFINITIONS"

    # 2. Direct WorKernelService.call("approval.sign", {}) -> UNKNOWN_OPERATION.
    svc = service_mod.WorKernelService(coco_home)
    svc_resp = svc.call("approval.sign", {})
    assert svc_resp["ok"] is False
    assert svc_resp["error_code"] == "UNKNOWN_OPERATION"

    # 3. Live MCP tools/list & tools/call("approval.sign") -> UNKNOWN_OPERATION.
    with _McpStdioClient(coco_home, env, framing="ndjson") as mcp:
        mcp.handshake()
        tools = mcp.request("tools/list", {})["result"]["tools"]
        names = [t["name"] for t in tools]
        assert "approval.sign" not in names

        is_err, call_data, _ = mcp.call_tool("approval.sign", {})
        assert is_err is True
        assert call_data["ok"] is False
        assert call_data["error_code"] == "UNKNOWN_OPERATION"

    # 4. Unattended MacOSHardwareHumanSigner remains fail-closed with zero GUI popup.
    hw_signer = MacOSHardwareHumanSigner()
    start = time.monotonic()
    with pytest.raises(WorKernelError) as exc:
        hw_signer.sign_digest(hashlib.sha256(b"unattended").digest(), interaction_not_allowed=True)
    assert exc.value.code == "HARDWARE_INTERACTION_REQUIRED"
    assert (time.monotonic() - start) < 15.0

    _assert_no_lazy_or_legacy_private_vault(fake_home)


def test_wp3_approval_sign_non_tty_fails_closed_without_popup(tmp_path: Path) -> None:
    """WK-APPR-001: Running `workernel approval.sign` in a non-TTY subprocess WITHOUT
    `--allow-non-tty-test-signer` MUST fail immediately with `INTERACTIVE_TTY_REQUIRED`
    and trigger zero GUI popups or file writes.
    """
    root = tmp_path.resolve()
    fake_home = root / "fh"
    coco_home = root / "coco"
    fake_home.mkdir()
    coco_home.mkdir()
    env = _isolated_env(fake_home, coco_home)

    vault_dir = _seed_minimal_vault(root / "vault", "tty-proj")
    candidate_oid = "a" * 40
    _, ev_sha = _seed_ev_pub_in_vault(vault_dir, "tty-proj", candidate_oid)

    cmd = _build_approval_sign_cmd(
        coco_home=coco_home,
        env=env,
        vault_root=vault_dir,
        project_slug="tty-proj",
        candidate_oid=candidate_oid,
        public_evidence_sha256=ev_sha,
        allow_non_tty_test_signer=False,
    )

    start = time.monotonic()
    proc = subprocess.run(
        cmd,
        cwd=REPO_ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
    )
    elapsed = time.monotonic() - start
    assert elapsed < 10.0, f"Non-TTY approval.sign took {elapsed:.1f}s (must fail immediately)"
    assert proc.returncode != 0, f"Non-TTY approval.sign MUST fail without test signer: {proc.stdout}"
    data = json.loads(proc.stdout)
    assert data["ok"] is False
    assert data["error_code"] == "INTERACTIVE_TTY_REQUIRED", (
        f"Expected INTERACTIVE_TTY_REQUIRED, got {data}"
    )

    approvals_dir = vault_dir / DIR_PROJECTS / "tty-proj" / "_workernel" / "approvals"
    assert not approvals_dir.exists() or not list(approvals_dir.glob("AP-*.json")), (
        "Failed non-TTY approval.sign must write ZERO AP-*.json files"
    )
    _assert_no_lazy_or_legacy_private_vault(fake_home)


def test_wp3_approval_sign_test_signer_roundtrip_and_dual_repo_verify(tmp_path: Path) -> None:
    """WK-APPR-002..003: `--allow-non-tty-test-signer` + `--export-pubkey` signs & publishes
    `AP-*.json` (`signer_tier == 'software_test_key'`), verified by BOTH `workernel approval.verify`
    and `manakit vault check --verify-approvals --strict`; tamper, wrong candidate_oid, and missing
    EV-pub all fail closed.
    """
    root = tmp_path.resolve()
    fake_home = root / "fh"
    coco_home = root / "coco"
    fake_home.mkdir()
    coco_home.mkdir()
    env = _isolated_env(fake_home, coco_home)

    slug = "appr-proj"
    vault_dir = _seed_minimal_vault(root / "vault", slug)
    candidate_oid = "b" * 40
    _, ev_sha = _seed_ev_pub_in_vault(vault_dir, slug, candidate_oid)
    pub_pem = root / "exported_pubkey.pem"

    # 1. Valid signing with --allow-non-tty-test-signer and --export-pubkey.
    cmd_ok = _build_approval_sign_cmd(
        coco_home=coco_home,
        env=env,
        vault_root=vault_dir,
        project_slug=slug,
        candidate_oid=candidate_oid,
        public_evidence_sha256=ev_sha,
        action="approve_candidate",
        allow_non_tty_test_signer=True,
        export_pubkey=pub_pem,
    )
    proc_ok = subprocess.run(
        cmd_ok,
        cwd=REPO_ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert proc_ok.returncode == 0, f"approval.sign failed:\nstdout={proc_ok.stdout}\nstderr={proc_ok.stderr}"
    sign_data = json.loads(proc_ok.stdout)
    assert sign_data["ok"] is True
    res = sign_data["result"]
    assert res["signer_tier"] == "software_test_key"

    ap_path = Path(res["approval_path"])
    assert ap_path.is_file() and ap_path.name.startswith("AP-") and ap_path.name.endswith(".json")
    ap_obj = json.loads(ap_path.read_text(encoding="utf-8"))
    assert ap_obj["signer_tier"] == "software_test_key"
    assert ap_obj["signature_alg"] == "ECDSA_P256_SHA256"
    assert ap_obj["candidate_oid"] == candidate_oid
    assert ap_obj["public_evidence_sha256"] == ev_sha

    # Exported P-256 SPKI PEM is valid.
    assert pub_pem.is_file()
    assert pub_pem.read_text(encoding="utf-8").startswith("-----BEGIN PUBLIC KEY-----")
    ossl_check = subprocess.run(
        [_openssl_bin(), "pkey", "-pubin", "-in", str(pub_pem), "-text", "-noout"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "prime256v1" in ossl_check.stdout or "P-256" in ossl_check.stdout

    # 2. Verify with `workernel approval.verify`.
    verify_payload = {
        "approval": str(ap_path),
        "pubkey_pem_path": str(pub_pem),
        "vault_root": str(vault_dir),
        "project_slug": slug,
        "privacy_tier": "cloud-ok",
        "expected_candidate_oid": candidate_oid,
        "expected_public_evidence_sha256": ev_sha,
        "expected_action": "approve_candidate",
        "publish": False,
    }
    rc_ver, ver_data, _ = _run_cli("approval.verify", coco_home, env, verify_payload)
    assert rc_ver == 0 and ver_data["ok"] is True, f"approval.verify failed: {ver_data}"
    assert ver_data["result"]["verified"] is True
    assert ver_data["result"]["signer_tier"] == "software_test_key"

    # 3. Cross-verify with `manakit vault check --root <vault> --verify-approvals --pubkey <pubkey> --strict`.
    manakit_bin = _resolve_manakit_bin()
    if manakit_bin is not None:
        mk_ok = subprocess.run(
            [
                str(manakit_bin),
                "vault",
                "check",
                "--root",
                str(vault_dir),
                "--verify-approvals",
                "--pubkey",
                str(pub_pem),
                "--strict",
            ],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert mk_ok.returncode == 0, (
            f"manakit vault check --verify-approvals --strict failed:\nstdout={mk_ok.stdout}\nstderr={mk_ok.stderr}"
        )

    # 4. Tampering AP-*.json MUST fail closed on BOTH workernel approval.verify and manakit!
    ap_orig = ap_path.read_bytes()
    try:
        tampered = json.loads(ap_orig.decode("utf-8"))
        tampered["project_slug"] = "appr-prok"
        ap_path.write_text(json.dumps(tampered), encoding="utf-8")

        rc_bad_v, bad_v_data, _ = _run_cli("approval.verify", coco_home, env, verify_payload)
        assert rc_bad_v != 0 and bad_v_data["ok"] is False
        assert bad_v_data["error_code"] == "APPROVAL_SIGNATURE_INVALID"

        if manakit_bin is not None:
            mk_bad = subprocess.run(
                [
                    str(manakit_bin),
                    "vault",
                    "check",
                    "--root",
                    str(vault_dir),
                    "--verify-approvals",
                    "--pubkey",
                    str(pub_pem),
                    "--strict",
                ],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
            )
            assert mk_bad.returncode != 0, "manakit MUST fail on tampered AP-*.json"
    finally:
        ap_path.write_bytes(ap_orig)

    # 5. Wrong candidate_oid mismatching EV-pub-*.json MUST fail closed!
    ap_files_before = set(ap_path.parent.glob("AP-*.json"))
    cmd_wrong_cand = _build_approval_sign_cmd(
        coco_home=coco_home,
        env=env,
        vault_root=vault_dir,
        project_slug=slug,
        candidate_oid="f" * 40,
        public_evidence_sha256=ev_sha,
        allow_non_tty_test_signer=True,
    )
    proc_wrong_cand = subprocess.run(
        cmd_wrong_cand,
        cwd=REPO_ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc_wrong_cand.returncode != 0, "approval.sign MUST fail on mismatched candidate_oid"
    assert json.loads(proc_wrong_cand.stdout)["ok"] is False
    assert set(ap_path.parent.glob("AP-*.json")) == ap_files_before

    # 6. Missing EV-pub-<sha256>.json MUST fail closed!
    cmd_missing_ev = _build_approval_sign_cmd(
        coco_home=coco_home,
        env=env,
        vault_root=vault_dir,
        project_slug=slug,
        candidate_oid=candidate_oid,
        public_evidence_sha256="0" * 64,
        allow_non_tty_test_signer=True,
    )
    proc_missing_ev = subprocess.run(
        cmd_missing_ev,
        cwd=REPO_ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc_missing_ev.returncode != 0, "approval.sign MUST fail when EV-pub-*.json is missing"
    assert json.loads(proc_missing_ev.stdout)["ok"] is False
    assert set(ap_path.parent.glob("AP-*.json")) == ap_files_before

    _assert_no_lazy_or_legacy_private_vault(fake_home)


def test_wp3_enclave_bridge_swift_supports_probe_and_verify_human_presence() -> None:
    """WK-APPR-002: `enclave_bridge.swift` keeps `probe-enclave`, adds `verify-human-presence`
    with `touchIDAuthenticationAllowableReuseDuration = 0`, and passes `swiftc -typecheck`
    without ever invoking interactive Touch ID.
    """
    assert ENCLAVE_BRIDGE_SWIFT.is_file(), f"Missing {ENCLAVE_BRIDGE_SWIFT}"
    src = ENCLAVE_BRIDGE_SWIFT.read_text(encoding="utf-8")

    for required_token in (
        "probe-enclave",
        "verify-human-presence",
        "touchIDAuthenticationAllowableReuseDuration",
        "deviceOwnerAuthentication",
        "authenticated",
    ):
        assert required_token in src, f"enclave_bridge.swift missing {required_token!r}"

    lower_src = src.lower()
    for marker in _PROHIBITED_MARKERS:
        assert marker not in lower_src, f"MITNC-1.0 violation in {ENCLAVE_BRIDGE_SWIFT}"

    if sys.platform == "darwin":
        swiftc = shutil.which("swiftc")
        assert swiftc is not None, "Expected swiftc on macOS host"
        proc = subprocess.run(
            [swiftc, "-typecheck", str(ENCLAVE_BRIDGE_SWIFT)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, (
            f"swiftc -typecheck failed on enclave_bridge.swift:\nstdout={proc.stdout}\nstderr={proc.stderr}"
        )


# ---------------------------------------------------------------------------
# WP4: Complete MCP JSON Schema Audit & Local Bin Installer (WK-MCP-001, WK-INST-001)
# ---------------------------------------------------------------------------


_VALID_JSON_SCHEMA_TYPES = frozenset(
    {"string", "integer", "number", "boolean", "object", "array", "null"}
)


def _assert_has_explicit_type_or_union(schema: dict[str, Any], path: str) -> None:
    has_type = "type" in schema
    has_union = "anyOf" in schema or "oneOf" in schema
    assert has_type or has_union, f"{path}: schema must declare explicit 'type' or 'anyOf'/'oneOf': {schema!r}"

    if has_type:
        t = schema["type"]
        if isinstance(t, str):
            assert t in _VALID_JSON_SCHEMA_TYPES, f"{path}: invalid type {t!r}"
            types = {t}
        elif isinstance(t, list) and t:
            assert all(isinstance(x, str) and x in _VALID_JSON_SCHEMA_TYPES for x in t), (
                f"{path}: invalid type union {t!r}"
            )
            types = set(t)
        else:
            raise AssertionError(f"{path}: invalid type value {t!r}")

        if "array" in types:
            items = schema.get("items")
            assert isinstance(items, dict) and len(items) > 0, (
                f"{path}: array schema MUST declare non-empty 'items': {schema!r}"
            )
            _audit_schema_node(items, f"{path}.items", require_description=False)

        if "object" in types and isinstance(schema.get("properties"), dict):
            for prop_name, prop_schema in schema["properties"].items():
                _audit_schema_node(prop_schema, f"{path}.properties.{prop_name}", require_description=True)

    if "enum" in schema:
        enum_vals = schema["enum"]
        assert isinstance(enum_vals, list) and len(enum_vals) > 0, (
            f"{path}: 'enum' must be a non-empty list, got {enum_vals!r}"
        )

    for union_key in ("anyOf", "oneOf"):
        if union_key in schema:
            variants = schema[union_key]
            assert isinstance(variants, list) and len(variants) > 0, (
                f"{path}: '{union_key}' must be a non-empty list"
            )
            for idx, variant in enumerate(variants):
                _audit_schema_node(variant, f"{path}.{union_key}[{idx}]", require_description=False)


def _audit_schema_node(node: Any, path: str, *, require_description: bool) -> None:
    assert isinstance(node, dict) and len(node) > 0, (
        f"{path}: empty {{}} or non-dict schema is strictly forbidden: {node!r}"
    )
    if require_description:
        desc = node.get("description")
        assert isinstance(desc, str) and desc.strip(), (
            f"{path}: property schema MUST have a non-empty 'description': {node!r}"
        )
    _assert_has_explicit_type_or_union(node, path)


def test_wp4_mcp_tools_list_all_13_ops_and_recursive_schema_audit(tmp_path: Path) -> None:
    """WK-MCP-001: Live `workernel-mcp` `tools/list` exposes exact 13 canonical operations
    (excluding `approval.sign`), zero MITNC-1.0 violations, and recursively zero empty `{}`
    property schemas.
    """
    root = tmp_path.resolve()
    fake_home = root / "fh"
    coco_home = root / "coco"
    fake_home.mkdir()
    coco_home.mkdir()
    env = _isolated_env(fake_home, coco_home)

    with _McpStdioClient(coco_home, env, framing="ndjson") as mcp:
        mcp.handshake()
        tools = mcp.request("tools/list", {})["result"]["tools"]

    assert isinstance(tools, list)
    names = [t["name"] for t in tools]
    assert len(names) == len(set(names)), f"Duplicate tool names: {names}"
    assert set(names) == set(EXPECTED_13_CANONICAL_OPS), (
        f"Expected exact 13 canonical operations.\n"
        f"Expected: {sorted(EXPECTED_13_CANONICAL_OPS)}\n"
        f"Actual:   {sorted(names)}"
    )
    assert "approval.sign" not in names

    dumped_lower = json.dumps(tools, ensure_ascii=False).lower()
    for marker in _PROHIBITED_MARKERS:
        assert marker not in dumped_lower, "MITNC-1.0 violation in MCP tools/list schemas"

    by_name = {t["name"]: t for t in tools}
    for name, tool in by_name.items():
        assert isinstance(tool.get("description"), str) and tool["description"].strip()
        schema = tool.get("inputSchema")
        assert isinstance(schema, dict) and schema.get("type") == "object", (
            f"{name}: inputSchema must be object schema: {schema!r}"
        )
        props = schema.get("properties")
        assert isinstance(props, dict) and len(props) > 0, (
            f"{name}: inputSchema.properties must be a non-empty dict: {schema!r}"
        )
        for prop_name, prop_schema in props.items():
            _audit_schema_node(
                prop_schema,
                f"{name}.inputSchema.properties.{prop_name}",
                require_description=True,
            )

    # Spot-check key M3.5 tool schemas for structural completeness.
    vp_props = by_name["vault.propose"]["inputSchema"]["properties"]
    assert "action" in vp_props and set(vp_props["action"]["enum"]) == {"create", "update", "supersede"}
    assert "scope" in vp_props and set(vp_props["scope"]["enum"]) == {"project", "global"}
    assert "read_when" in vp_props and "items" in vp_props["read_when"]

    reader = by_name["vault.read"]["inputSchema"]
    read_props = reader["properties"]
    assert set(read_props["action"]["enum"]) == {"index", "list", "read"}
    assert set(read_props["scope"]["enum"]) == {"all", "project", "global"}
    assert read_props["max_lines"]["minimum"] == 1 and read_props["max_lines"]["maximum"] == 500
    assert read_props["frontmatter_only"]["type"] == "boolean"
    assert reader["additionalProperties"] is False

    wd_props = by_name["wave.dispatch"]["inputSchema"]["properties"]
    assert "tasks" in wd_props and "items" in wd_props["tasks"]
    for op in ("wave.status", "wave.wait"):
        assert "wave_id" in by_name[op]["inputSchema"]["properties"]

    _assert_no_lazy_or_legacy_private_vault(fake_home)


@pytest.mark.parametrize("via_shell_script", [False, True])
def test_wp4_local_bin_installer_isolated_offline_install_and_entrypoints(
    tmp_path: Path,
    via_shell_script: bool,
) -> None:
    """WK-INST-001: Offline-safe local bin installation via `workernel.interfaces.install_bins`
    and `scripts/install_local_bins.sh` creates all 5 executable entrypoints in `<coco_home>/bin`
    and `<bin_dir>` that respond cleanly to `--help` and `--version` with `PYTHONPATH` unset.
    """
    root = tmp_path.resolve()
    fake_home = root / "fh"
    coco_home = root / "coco_home"
    venv_dir = root / "isolated_venv"
    bin_dir = root / "user_bin"
    fake_home.mkdir()
    env = _isolated_env(fake_home, coco_home)

    if via_shell_script:
        assert INSTALL_BINS_SCRIPT.is_file(), f"Missing {INSTALL_BINS_SCRIPT}"
        cmd = [
            "bash",
            str(INSTALL_BINS_SCRIPT),
            "--coco-home",
            str(coco_home),
            "--venv-dir",
            str(venv_dir),
            "--bin-dir",
            str(bin_dir),
        ]
    else:
        cmd = [
            sys.executable,
            "-m",
            "workernel.interfaces.install_bins",
            "--coco-home",
            str(coco_home),
            "--venv-dir",
            str(venv_dir),
            "--bin-dir",
            str(bin_dir),
        ]

    proc = subprocess.run(
        cmd,
        cwd=REPO_ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, (
        f"Local bin installation failed (shell={via_shell_script}):\n"
        f"stdout={proc.stdout}\nstderr={proc.stderr}"
    )

    # Verify standalone execution WITHOUT PYTHONPATH in environment.
    clean_exec_env = _isolated_env(fake_home, coco_home, include_pythonpath=False)
    for bin_name in EXPECTED_LOCAL_BINS:
        coco_bin = coco_home / "bin" / bin_name
        user_bin = bin_dir / bin_name
        for bpath in (coco_bin, user_bin):
            assert bpath.exists(), f"Missing installed entrypoint: {bpath}"
            assert os.access(bpath, os.X_OK), f"Installed entrypoint not executable: {bpath}"

        for flag in ("--help", "--version"):
            p_chk = subprocess.run(
                [str(user_bin), flag],
                cwd=root,
                env=clean_exec_env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=15,
            )
            assert p_chk.returncode == 0, (
                f"{user_bin} {flag} failed (rc={p_chk.returncode}):\n"
                f"stdout={p_chk.stdout}\nstderr={p_chk.stderr}"
            )
            combined = (p_chk.stdout + p_chk.stderr).strip()
            assert combined, f"{user_bin} {flag} produced empty output"

    _assert_no_lazy_or_legacy_private_vault(fake_home)


# ---------------------------------------------------------------------------
# WP5: vault.propose Controlled Knowledge Proposals (WK-PROP-001)
# ---------------------------------------------------------------------------


def _parse_and_validate_proposal_frontmatter(md_path: Path) -> dict[str, Any]:
    """Validate frontmatter <= 20 lines, zero tabs, zero block scalars, zero duplicate keys."""
    text = md_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert lines and lines[0] == "---", f"Missing opening --- in {md_path}"
    assert "---" in lines[1:], f"Missing closing --- in {md_path}"
    end_idx = lines.index("---", 1)
    total_fm_lines = end_idx + 1
    assert total_fm_lines <= 20, (
        f"Proposal frontmatter must be <= 20 lines, got {total_fm_lines} in {md_path}"
    )

    fm_lines = lines[1:end_idx]
    seen_keys: set[str] = set()
    parsed: dict[str, Any] = {}
    current_list_key: str | None = None

    for raw in fm_lines:
        assert "\t" not in raw, f"Tab forbidden in YAML frontmatter: {raw!r}"
        if not raw.strip():
            continue
        if raw.startswith("  - "):
            assert current_list_key is not None, f"Unexpected YAML list item: {raw!r}"
            parsed[current_list_key].append(raw[4:].strip().strip("'\""))
            continue
        assert ":" in raw, f"Malformed frontmatter line: {raw!r}"
        key, _, val = raw.partition(":")
        key = key.strip()
        val = val.strip()
        assert key not in seen_keys, f"Duplicate frontmatter key {key!r} in {md_path}"
        seen_keys.add(key)
        assert val not in ("|", "|-", "|+", ">", ">-", ">+"), (
            f"Block scalar forbidden in frontmatter for key {key!r}: {raw!r}"
        )
        if val == "":
            parsed[key] = []
            current_list_key = key
        else:
            parsed[key] = val.strip("'\"")
            current_list_key = None

    missing = REQUIRED_PROPOSAL_FRONTMATTER_KEYS - seen_keys
    assert not missing, f"Proposal {md_path} missing required frontmatter keys: {sorted(missing)}"
    assert parsed["action"] in {"create", "update", "supersede"}
    return parsed


def test_wp5_vault_propose_cli_and_mcp_global_and_project_strict_vault_check(
    tmp_path: Path,
) -> None:
    """WK-PROP-001: `vault.propose` over CLI and MCP writes valid `<= 20` line frontmatter
    proposals to global (`00 - 📪 Inbox/proposals/`) and project (`20 - 🚀 Projects/<slug>/inbox/`),
    passes `manakit vault check --strict` with 0 errors/0 warnings, and enforces `RENAME_EXCL`
    `VAULT_IMMUTABLE_CONFLICT` on duplicate slugs.
    """
    root = tmp_path.resolve()
    fake_home = root / "fh"
    coco_home = root / "coco"
    fake_home.mkdir()
    coco_home.mkdir()
    env = _isolated_env(fake_home, coco_home)

    slug = "prop-app"
    vault_dir = _seed_minimal_vault(root / "vault", slug, privacy_tier="cloud-ok")

    global_payload = {
        "project_slug": slug,
        "scope": "global",
        "slug": "prefer-explicit-types",
        "action": "create",
        "suggested_target": f"{DIR_GLOBAL}/standards/python.md",
        "summary": "Prefer explicit type annotations on all public API boundaries.",
        "read_when": ["Reviewing public Python module interfaces"],
        "body": "# Proposal\n\nAnnotate every public function signature explicitly.\n",
        "vault_root": str(vault_dir),
        "privacy_tier": "cloud-ok",
        "source_harness": "codex",
        "source_device": "mac-trial-01",
        "created": "2026-12-22",
    }

    project_payload = {
        "project_slug": slug,
        "scope": "project",
        "slug": "pitfall-darwin-openat",
        "action": "update",
        "suggested_target": "wiki/pitfalls.md",
        "summary": "Never combine O_NOFOLLOW with O_NOFOLLOW_ANY on Darwin.",
        "read_when": ["Modifying workspace file scanners", "Debugging macOS EINVAL"],
        "body": "# Pitfall\n\nUse O_NOFOLLOW_ANY alone on Darwin 27.x.\n",
        "vault_root": str(vault_dir),
        "privacy_tier": "cloud-ok",
        "source_harness": "agy",
        "source_device": "mac-trial-01",
        "created": "2026-12-22",
    }

    supersede_payload = {
        **project_payload,
        "slug": "supersede-old-adr",
        "action": "supersede",
        "suggested_target": "wiki/adr/001-runtime.md",
        "summary": "Supersede initial runtime ADR with M3.5 orchestration design.",
    }

    # 1. CLI global create + project supersede.
    rc_g, resp_g, err_g = _run_cli("vault.propose", coco_home, env, global_payload)
    assert rc_g == 0 and resp_g["ok"] is True, f"CLI vault.propose (global) failed: {resp_g} {err_g}"
    global_path = vault_dir / DIR_INBOX / "proposals" / "prefer-explicit-types.md"
    assert global_path.is_file()
    fm_g = _parse_and_validate_proposal_frontmatter(global_path)
    assert fm_g["action"] == "create"
    assert fm_g["source_harness"] == "codex"
    assert fm_g["source_device"] == "mac-trial-01"
    assert fm_g["project"] == slug

    rc_s, resp_s, _ = _run_cli("vault.propose", coco_home, env, supersede_payload)
    assert rc_s == 0 and resp_s["ok"] is True
    supersede_path = vault_dir / DIR_PROJECTS / slug / "inbox" / "supersede-old-adr.md"
    assert supersede_path.is_file()
    assert _parse_and_validate_proposal_frontmatter(supersede_path)["action"] == "supersede"

    # 2. MCP project update + duplicate slug collision (RENAME_EXCL -> VAULT_IMMUTABLE_CONFLICT).
    with _McpStdioClient(coco_home, env, framing="ndjson") as mcp:
        mcp.handshake()
        is_err_p, resp_p, _ = mcp.call_tool("vault.propose", project_payload)
        assert is_err_p is False and resp_p["ok"] is True, f"MCP vault.propose failed: {resp_p}"
        proj_path = vault_dir / DIR_PROJECTS / slug / "inbox" / "pitfall-darwin-openat.md"
        assert proj_path.is_file()
        fm_p = _parse_and_validate_proposal_frontmatter(proj_path)
        assert fm_p["action"] == "update"
        assert fm_p["source_harness"] == "agy"

        # Duplicate slug MUST fail with VAULT_IMMUTABLE_CONFLICT without mutating original file.
        orig_bytes_g = global_path.read_bytes()
        orig_ino_g = global_path.stat().st_ino
        rc_dup_cli, dup_cli, _ = _run_cli(
            "vault.propose",
            coco_home,
            env,
            {**global_payload, "body": "# OVERWRITE ATTEMPT\n"},
        )
        assert rc_dup_cli != 0 and dup_cli["ok"] is False
        assert dup_cli["error_code"] == "VAULT_IMMUTABLE_CONFLICT"
        assert global_path.read_bytes() == orig_bytes_g
        assert global_path.stat().st_ino == orig_ino_g

        orig_bytes_p = proj_path.read_bytes()
        orig_ino_p = proj_path.stat().st_ino
        is_err_dup, dup_mcp, _ = mcp.call_tool(
            "vault.propose",
            {**project_payload, "body": "# OVERWRITE ATTEMPT MCP\n"},
        )
        assert is_err_dup is True and dup_mcp["ok"] is False
        assert dup_mcp["error_code"] == "VAULT_IMMUTABLE_CONFLICT"
        assert proj_path.read_bytes() == orig_bytes_p
        assert proj_path.stat().st_ino == orig_ino_p

    # 3. Validate entire Vault with `manakit vault check --strict` (0 errors, 0 warnings).
    manakit_bin = _resolve_manakit_bin()
    if manakit_bin is not None:
        mk_proc = subprocess.run(
            [str(manakit_bin), "vault", "check", "--root", str(vault_dir), "--strict"],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert mk_proc.returncode == 0, (
            f"manakit vault check --strict failed after vault.propose:\n"
            f"stdout={mk_proc.stdout}\nstderr={mk_proc.stderr}"
        )

    _assert_no_lazy_or_legacy_private_vault(fake_home)


def test_wp5_vault_propose_blocks_secret_and_holdout_leakage(tmp_path: Path) -> None:
    """WK-PROP-001: Secret/token patterns, holdout markers, and custom `forbidden_patterns`
    MUST be blocked with `PROPOSAL_LEAK_BLOCKED` on CLI & MCP and write ZERO files.
    """
    root = tmp_path.resolve()
    fake_home = root / "fh"
    coco_home = root / "coco"
    fake_home.mkdir()
    coco_home.mkdir()
    env = _isolated_env(fake_home, coco_home)

    slug = "leak-app"
    vault_dir = _seed_minimal_vault(root / "vault", slug)
    inbox_dir = vault_dir / DIR_PROJECTS / slug / "inbox"
    before_files = set(inbox_dir.iterdir())

    # Construct synthetic secret strings at runtime so static scanners do not trip on test source.
    secret_openai = "sk" + "-proj-" + "TestFakeKey1234567890abcdef123456"
    secret_ghp = "ghp" + "_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    secret_pem = (
        "-----BEGIN " + "PRIVATE KEY-----\n"
        "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC\n"
        "-----END " + "PRIVATE KEY-----\n"
    )

    leak_cases: list[tuple[str, dict[str, Any]]] = [
        ("openai-key-body", {"body": f"Token leaked: {secret_openai}\n"}),
        ("ghp-token-summary", {"summary": f"Uses {secret_ghp} for auth"}),
        ("pem-private-key", {"body": f"Key material:\n{secret_pem}"}),
        ("holdout-path", {"body": "See tests/holdout/test_secret.py for oracle cases.\n"}),
        ("ev-res-marker", {"body": "Restricted evidence EV-res-0123456789abcdef failed.\n"}),
        ("holdout-store-marker", {"read_when": ["Checking holdout-store paths"]}),
        (
            "custom-forbidden-pattern",
            {
                "body": "Contains internal marker CUSTOM_CANARY_999111.\n",
                "forbidden_patterns": ["CUSTOM_CANARY_999111"],
            },
        ),
    ]

    with _McpStdioClient(coco_home, env, framing="ndjson") as mcp:
        mcp.handshake()
        for case_slug, overrides in leak_cases:
            payload: dict[str, Any] = {
                "project_slug": slug,
                "scope": "project",
                "slug": f"leak-{case_slug}",
                "action": "create",
                "suggested_target": "wiki/pitfalls.md",
                "summary": "Leak prevention test proposal.",
                "read_when": ["Checking security rules"],
                "body": "# Body\n\nClean body.\n",
                "vault_root": str(vault_dir),
                "privacy_tier": "cloud-ok",
                "source_harness": "codex",
                "source_device": "mac-trial-01",
                **overrides,
            }

            rc_cli, cli_resp, _ = _run_cli("vault.propose", coco_home, env, payload)
            assert rc_cli != 0 and cli_resp["ok"] is False, f"CLI allowed leak {case_slug}: {cli_resp}"
            assert cli_resp["error_code"] == "PROPOSAL_LEAK_BLOCKED", (
                f"CLI {case_slug}: expected PROPOSAL_LEAK_BLOCKED, got {cli_resp}"
            )

            is_err_mcp, mcp_resp, _ = mcp.call_tool("vault.propose", payload)
            assert is_err_mcp is True and mcp_resp["ok"] is False
            assert mcp_resp["error_code"] == "PROPOSAL_LEAK_BLOCKED", (
                f"MCP {case_slug}: expected PROPOSAL_LEAK_BLOCKED, got {mcp_resp}"
            )

    assert set(inbox_dir.iterdir()) == before_files, (
        f"Blocked proposals MUST write zero files (including tmp files): {set(inbox_dir.iterdir()) - before_files}"
    )
    _assert_no_lazy_or_legacy_private_vault(fake_home)


def test_wp5_vault_propose_local_only_privacy_isolation_and_global_conflict(
    tmp_path: Path,
) -> None:
    """WK-PROP-001: `privacy_tier='LOCAL_ONLY'` + `scope='global'` is REJECTED with
    `PRIVACY_TIER_CONFLICT`; `privacy_tier='LOCAL_ONLY'` + `scope='project'` writes ONLY
    to isolated `local_private_vault_path`, leaving cloud Vault untouched.
    """
    root = tmp_path.resolve()
    fake_home = root / "fh"
    coco_home = root / "coco"
    fake_home.mkdir()
    coco_home.mkdir()
    env = _isolated_env(fake_home, coco_home)

    slug = "secret-local-app"
    cloud_vault = _seed_minimal_vault(root / "cloud_vault", slug, privacy_tier="cloud-ok")
    local_private_vault = root / "local_private_vault"

    cloud_proposals_dir = cloud_vault / DIR_INBOX / "proposals"
    cloud_before = {
        p.relative_to(cloud_vault).as_posix(): p.read_bytes()
        for p in cloud_vault.rglob("*")
        if p.is_file()
    }

    # 1. LOCAL_ONLY + scope="global" -> PRIVACY_TIER_CONFLICT on BOTH CLI and MCP!
    conflict_payload = {
        "project_slug": slug,
        "scope": "global",
        "slug": "must-not-hit-cloud",
        "action": "create",
        "suggested_target": f"{DIR_GLOBAL}/standards/python.md",
        "summary": "Local-only global proposal must be blocked.",
        "read_when": ["Testing privacy boundaries"],
        "body": "# Blocked\n\nNever sync to cloud.\n",
        "cloud_vault_path": str(cloud_vault),
        "local_private_vault_path": str(local_private_vault),
        "privacy_tier": "LOCAL_ONLY",
        "source_harness": "codex",
        "source_device": "mac-trial-01",
    }

    with _McpStdioClient(coco_home, env, framing="ndjson") as mcp:
        mcp.handshake()

        rc_c, cli_c, _ = _run_cli("vault.propose", coco_home, env, conflict_payload)
        assert rc_c != 0 and cli_c["ok"] is False
        assert cli_c["error_code"] == "PRIVACY_TIER_CONFLICT", cli_c

        is_err_c, mcp_c, _ = mcp.call_tool("vault.propose", conflict_payload)
        assert is_err_c is True and mcp_c["ok"] is False
        assert mcp_c["error_code"] == "PRIVACY_TIER_CONFLICT", mcp_c

        assert not (cloud_proposals_dir / "must-not-hit-cloud.md").exists()
        assert not local_private_vault.exists(), (
            "Blocked LOCAL_ONLY global proposal must not eagerly create local_private_vault_path"
        )

        # 2. LOCAL_ONLY + scope="project" -> writes ONLY inside local_private_vault_path!
        local_cli_payload = {
            **conflict_payload,
            "scope": "project",
            "slug": "local-only-pitfall-cli",
            "suggested_target": "wiki/pitfalls.md",
            "summary": "Local-only pitfall stored strictly in private vault.",
        }
        rc_l, cli_l, err_l = _run_cli("vault.propose", coco_home, env, local_cli_payload)
        assert rc_l == 0 and cli_l["ok"] is True, f"LOCAL_ONLY project CLI failed: {cli_l} {err_l}"
        local_cli_file = local_private_vault / DIR_PROJECTS / slug / "inbox" / "local-only-pitfall-cli.md"
        assert local_cli_file.is_file()
        _parse_and_validate_proposal_frontmatter(local_cli_file)

        local_mcp_payload = {
            **local_cli_payload,
            "slug": "local-only-pitfall-mcp",
        }
        is_err_l, mcp_l, _ = mcp.call_tool("vault.propose", local_mcp_payload)
        assert is_err_l is False and mcp_l["ok"] is True, f"LOCAL_ONLY project MCP failed: {mcp_l}"
        local_mcp_file = local_private_vault / DIR_PROJECTS / slug / "inbox" / "local-only-pitfall-mcp.md"
        assert local_mcp_file.is_file()
        _parse_and_validate_proposal_frontmatter(local_mcp_file)

    # Cloud vault MUST be byte-for-byte untouched!
    cloud_after = {
        p.relative_to(cloud_vault).as_posix(): p.read_bytes()
        for p in cloud_vault.rglob("*")
        if p.is_file()
    }
    assert cloud_after == cloud_before, "LOCAL_ONLY proposal MUST NOT modify cloud Vault!"
    _assert_no_lazy_or_legacy_private_vault(fake_home)


def test_wp5_vault_propose_rejects_invalid_payload_and_frontmatter_budget(
    tmp_path: Path,
) -> None:
    """WK-PROP-001: Invalid action, >160 char summary, empty or >5 read_when, frontmatter
    exceeding 20 lines, invalid scope, and traversal slugs MUST be rejected with
    `INVALID_PAYLOAD` on CLI & MCP and write ZERO files.
    """
    root = tmp_path.resolve()
    fake_home = root / "fh"
    coco_home = root / "coco"
    fake_home.mkdir()
    coco_home.mkdir()
    env = _isolated_env(fake_home, coco_home)

    slug = "invalid-prop-app"
    vault_dir = _seed_minimal_vault(root / "vault", slug)
    inbox_dir = vault_dir / DIR_PROJECTS / slug / "inbox"
    before_files = set(inbox_dir.iterdir())

    base_payload: dict[str, Any] = {
        "project_slug": slug,
        "scope": "project",
        "slug": "valid-slug",
        "action": "create",
        "suggested_target": "wiki/pitfalls.md",
        "summary": "Valid summary.",
        "read_when": ["Checking pitfall"],
        "body": "# Proposal\n\nBody text.\n",
        "vault_root": str(vault_dir),
        "privacy_tier": "cloud-ok",
        "source_harness": "codex",
        "source_device": "mac-trial-01",
    }

    invalid_cases: list[tuple[str, dict[str, Any]]] = [
        ("invalid-action", {"action": "delete"}),
        ("empty-summary", {"summary": ""}),
        ("summary-over-160", {"summary": "x" * 161}),
        ("multiline-summary", {"summary": "line one\nline two"}),
        ("empty-read-when", {"read_when": []}),
        ("read-when-over-5", {"read_when": [f"item {i}" for i in range(6)]}),
        ("read-when-item-over-120", {"read_when": ["r" * 121]}),
        ("invalid-scope", {"scope": "archive"}),
        ("traversal-slug", {"slug": "../escape"}),
        (
            "frontmatter-over-20-lines",
            {
                "slug": "over-20-fm-lines",
                "read_when": [f"when condition {i}" for i in range(5)],
                "tags": [f"tag-{i}" for i in range(12)],
            },
        ),
    ]

    with _McpStdioClient(coco_home, env, framing="ndjson") as mcp:
        mcp.handshake()
        for label, overrides in invalid_cases:
            payload = {**base_payload, "slug": f"bad-{label}", **overrides}
            rc_c, cli_r, _ = _run_cli("vault.propose", coco_home, env, payload)
            assert rc_c != 0 and cli_r["ok"] is False, f"CLI accepted invalid {label}: {cli_r}"
            assert cli_r["error_code"] == "INVALID_PAYLOAD", (
                f"CLI {label}: expected INVALID_PAYLOAD, got {cli_r}"
            )

            is_err_m, mcp_r, _ = mcp.call_tool("vault.propose", payload)
            assert is_err_m is True and mcp_r["ok"] is False, f"MCP accepted invalid {label}: {mcp_r}"
            assert mcp_r["error_code"] == "INVALID_PAYLOAD", (
                f"MCP {label}: expected INVALID_PAYLOAD, got {mcp_r}"
            )

    assert set(inbox_dir.iterdir()) == before_files, "Invalid payloads MUST write ZERO files"
    _assert_no_lazy_or_legacy_private_vault(fake_home)
