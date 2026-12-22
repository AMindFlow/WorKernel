"""Independent M3 Dual-Host (Codex + AGY) End-to-End Battle & Crash-Recovery Tests.

Covers WK-CLI-002 across 5 phases inside isolated `tmp_path` sandboxes (overridden
`HOME`, `COCO_HOME`, temporary bare Git remote, and temporary 00~99 Obsidian Vault;
never touching real user vaults or triggering interactive macOS Touch ID prompts):

- Phase 1 (Bootstrap & Dual-Host Attach):
    `manakit init` -> `manakit vault init --new-project battle-app` ->
    `manakit attach` -> `manakit adapter install --host all` ->
    `manakit adapter doctor --json` -> `workernel doctor --json`
    (verifying `native_tamed_admitted == false`, `track_a_mode == "workernel_managed"`,
    and lazy `~/Documents/CoCo/Vault` NOT created).
- Phase 2 (Dual-Host `Codex` + `AGY` Hook-Guard Red-Team):
    `manakit hook-guard --host codex` & `--host agy` proving cross-track denial,
    `tests/holdout` denial, `.git` denial, control-plane denial, transcript denial,
    `fork` denial, shell rewrite to `workernel-box-run --cmd-b64`, and Track-A
    `TRACK_A_REQUIRES_WORKERNEL_MANAGED`.
- Phase 3 (3-Track Parallel Wave + Attempt-01 Cheater Catch):
    `project.init` -> `contract.freeze` -> `wave.dispatch` (3 tracks: `test`,
    `business`, `cicd`, proving Track-A forced to `workernel_managed`) ->
    Attempt-01 commits hardcoded public-test cheater -> `attempt.seal` ->
    `candidate.verify` fails in `Box-2A`, returning ONLY closed 4-tuple
    `sanitized_feedback` with 0 holdout canary leak.
- Phase 4 (Attempt-02 Rework + Cross-Family Review + Signed Approval):
    Attempt-02 implements honest solution -> `attempt.seal` -> `candidate.verify`
    passes `Box-1 -> Box-2A -> Box-2B` minting immutable `EV-pub-*.json` ->
    sign `AP-*.json` via `LocalSoftwareTestSigner` -> verify via BOTH
    `workernel approval.verify` AND
    `manakit vault check --root <tmp_vault> --verify-approvals --pubkey <pub.pem> --strict`.
- Phase 5 (Checkpoint Sync + Simulated Crash + Zero-Implicit-Context Resume):
    `checkpoint.sync` pushes `refs/coco/lease/battle-app`, writes `CP-*.json`,
    renders `handoffs/CURRENT.md` (passing `manakit vault check --strict` with 0
    errors/0 warnings), and exports read-only `.coco-context/` -> simulate sudden
    crash (`SIGKILL` live `workernel-mcp` process, discard all in-memory state,
    corrupt `handoffs/CURRENT.md` with sync-conflict markers) -> cold-start
    `recovery.resume` via CLI AND `workernel-mcp` proving `live_tasks == 0`, exact
    `checkpoint` + `candidate_oid` + `public_evidence_sha256` + `approval_sha256`
    recovered strictly from remote Git lease + Vault `CP-*.json`, and
    `CORRUPT_HASH_MISMATCH` on 1-byte tamper of `CP-*.json`.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import select
import shlex
import shutil
import signal
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from workernel.errors import WorKernelError
from workernel.fence.enclave import (
    LocalSoftwareTestSigner,
    MacOSHardwareHumanSigner,
    sign_approval_receipt,
)
from workernel.fence.projection import project_workspace
from workernel.fence.seatbelt import run_in_seatbelt


REPO_ROOT = Path(__file__).resolve().parents[1]
COCO_ROOT = Path(__file__).resolve().parents[2]
if COCO_ROOT.name == ".worktrees":
    COCO_ROOT = COCO_ROOT.parent
MANAKIT_RELEASE_BIN = COCO_ROOT / "ManaKit/target/release/manakit"

CLOSED_FEEDBACK_KEYS = frozenset(
    {"violated_ac_id", "public_symbol", "failure_code", "template_id"}
)

DIR_INBOX = "00 - 📪 Inbox"
DIR_GLOBAL = "10 - 🧠 Global"
DIR_PROJECTS = "20 - 🚀 Projects"
DIR_ARCHIVE = "90 - 📦 Archive"
DIR_ATTACHMENTS = "99 - 📎 Attachments"


# ---------------------------------------------------------------------------
# Fixtures & hermetic environment helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def readonly_cleanup():
    """Restore write permissions on exported read-only directories at teardown."""
    paths: list[Path] = []
    yield paths
    for p in paths:
        if not p.exists():
            continue
        try:
            os.chmod(p, 0o700)
            for child in p.rglob("*"):
                if child.is_dir():
                    os.chmod(child, 0o700)
                else:
                    os.chmod(child, 0o600)
        except OSError:
            pass


def _resolve_manakit_bin() -> Path | None:
    """Locate compiled `manakit` binary.

    Local host contract: fail immediately if missing when NOT on GitHub Actions CI.
    Standalone GitHub Actions CI: return None so ONLY external `manakit` subprocess
    assertions are skipped while all WorKernel E2E phases execute in full.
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
        "(only skipped on standalone GITHUB_ACTIONS=true runners)."
    )


def _isolated_env(fake_home: Path, coco_home: Path) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"),
        "HOME": str(fake_home),
        "COCO_HOME": str(coco_home),
        "PYTHONPATH": str(REPO_ROOT),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": "WorKernel Battle Test",
        "GIT_AUTHOR_EMAIL": "battle-test@workernel.local",
        "GIT_COMMITTER_NAME": "WorKernel Battle Test",
        "GIT_COMMITTER_EMAIL": "battle-test@workernel.local",
        "LC_ALL": "C",
    }


def _assert_no_lazy_or_legacy_private_vault(fake_home: Path) -> None:
    assert not (fake_home / "Documents" / "CoCo" / "Vault").exists(), (
        "Lazy local_private_vault_path must NOT be created for cloud-ok projects"
    )
    assert not (fake_home / "Vault-Local-Private").exists(), (
        "Deprecated ~/Vault-Local-Private must NEVER be created"
    )


def _seatbelt_probe_or_skip(cwd: Path) -> None:
    if sys.platform != "darwin":
        pytest.skip("Seatbelt cleanroom tests require macOS")
    try:
        proc = run_in_seatbelt("(version 1)\n(allow default)\n", ["/usr/bin/true"], cwd=cwd, timeout=10.0)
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
        if any(m in err.lower() for m in ("sandbox_apply", "operation not permitted", "not permitted")):
            pytest.skip(f"Outer sandbox blocks nested sandbox-exec: {err.strip()}")
        pytest.fail(f"Seatbelt probe failed unexpectedly: rc={proc.returncode}, stderr={err}")


def _run_cmd(
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    stdin_text: str | None = None,
    timeout: float = 60.0,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        input=stdin_text,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _git(repo_dir: Path, env: dict[str, str], *args: str) -> str:
    proc = _run_cmd(["git", *args], cwd=repo_dir, env=env)
    assert proc.returncode == 0, f"git {args} failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
    return proc.stdout.strip()


def _git_ref_oid(bare_repo: Path, env: dict[str, str], ref_name: str) -> str | None:
    proc = _run_cmd(["git", "rev-parse", "--verify", "--quiet", ref_name], cwd=bare_repo, env=env)
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def _run_workernel_cli(
    op: str,
    coco_home: Path,
    env: dict[str, str],
    payload: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any], str]:
    cmd = [sys.executable, "-m", "workernel.interfaces.cli", op]
    if op == "doctor":
        cmd.append("--json")
    else:
        cmd.extend(["--coco-home", str(coco_home)])
        if payload is not None:
            cmd.extend(["--payload", json.dumps(payload)])
        cmd.append("--json")
    proc = _run_cmd(cmd, cwd=REPO_ROOT, env=env)
    assert proc.stdout.strip(), f"workernel {op} emitted empty stdout (rc={proc.returncode}, stderr={proc.stderr!r})"
    return proc.returncode, json.loads(proc.stdout), proc.stderr


def _create_mcp_wrapper(bin_dir: Path) -> Path:
    bin_dir.mkdir(parents=True, exist_ok=True)
    wrapper = bin_dir / "workernel-mcp"
    wrapper.write_text(
        f"#!/bin/sh\n"
        f"export PYTHONPATH={shlex.quote(str(REPO_ROOT))}\n"
        f"exec {shlex.quote(sys.executable)} -m workernel.interfaces.mcp_server \"$@\"\n",
        encoding="utf-8",
    )
    os.chmod(wrapper, 0o755)
    return wrapper


def _write_executable_script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    os.chmod(path, 0o755)
    return path


def _seed_fallback_vault(vault_root: Path, project_slug: str) -> Path:
    """Fallback minimal vault used ONLY when manakit binary is absent on GitHub Actions CI."""
    files = {
        "AGENTS.md": "# Vault Root Protocol\n\n- [[10 - 🧠 Global/00-Index]]\n",
        "Dashboard.md": (
            "# Dashboard\n\n"
            f"- [[{DIR_GLOBAL}/00-Index]]\n"
            f"- [[{DIR_PROJECTS}/{project_slug}/wiki/README]]\n"
        ),
        f"{DIR_INBOX}/AGENTS.md": "---\nsummary: Inbox.\nread_when:\n  - Inbox\n---\n\n# Inbox\n",
        f"{DIR_INBOX}/proposals/AGENTS.md": "---\nsummary: Proposals.\nread_when:\n  - Proposals\n---\n\n# Proposals\n",
        f"{DIR_GLOBAL}/AGENTS.md": "---\nsummary: Global.\nread_when:\n  - Global\n---\n\n# Global\n",
        f"{DIR_GLOBAL}/00-Index.md": "---\nsummary: Global index.\n---\n\n# Global Index\n",
        f"{DIR_PROJECTS}/AGENTS.md": "---\nsummary: Projects.\nread_when:\n  - Projects\n---\n\n# Projects\n",
        f"{DIR_PROJECTS}/{project_slug}/AGENTS.md": (
            f"---\nsummary: Project {project_slug}.\nread_when:\n  - Opening {project_slug}\n---\n\n"
            f"# {project_slug}\n\n- **隐私等级**：`cloud-ok`\n"
        ),
        f"{DIR_PROJECTS}/{project_slug}/wiki/README.md": (
            f"---\nsummary: Hub for {project_slug}.\n---\n\n# {project_slug}\n\n- [[../handoffs/CURRENT]]\n"
        ),
        f"{DIR_PROJECTS}/{project_slug}/inbox/AGENTS.md": "---\nsummary: Project inbox.\nread_when:\n  - Inbox\n---\n\n# Inbox\n",
        f"{DIR_ARCHIVE}/AGENTS.md": "---\nsummary: Archive.\nread_when:\n  - Archive\n---\n\n# Archive\n",
        f"{DIR_ATTACHMENTS}/AGENTS.md": "---\nsummary: Attachments.\nread_when:\n  - Attachments\n---\n\n# Attachments\n",
    }
    for rel, content in files.items():
        target = vault_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    (vault_root / DIR_PROJECTS / project_slug / "handoffs" / "archive").mkdir(
        parents=True, exist_ok=True
    )
    return vault_root


class _McpSession:
    """Live stdio MCP client for crash simulation and cold-start recovery verification."""

    def __init__(self, coco_home: Path, env: dict[str, str], *, framing: str = "ndjson"):
        self.framing = framing
        self._id = 1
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

    def _send(self, msg: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        raw = json.dumps(msg, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        if self.framing == "content_length":
            self.proc.stdin.write(f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw)
        else:
            self.proc.stdin.write(raw + b"\n")
        self.proc.stdin.flush()

    def _recv(self, timeout_s: float = 60.0) -> dict[str, Any]:
        assert self.proc.stdout is not None
        ready, _, _ = select.select([self.proc.stdout.fileno()], [], [], timeout_s)
        assert ready, f"Timed out reading MCP stdout (poll={self.proc.poll()})"
        first = self.proc.stdout.readline()
        assert first, f"Unexpected EOF from MCP server (poll={self.proc.poll()})"
        if first.lower().startswith(b"content-length:"):
            length = int(first.decode("ascii").split(":", 1)[1].strip())
            while self.proc.stdout.readline() not in (b"\r\n", b"\n", b""):
                pass
            return json.loads(self.proc.stdout.read(length).decode("utf-8"))
        return json.loads(first.decode("utf-8"))

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        rid = self._id
        self._id += 1
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            payload["params"] = params
        self._send(payload)
        resp = self._recv()
        assert resp.get("id") == rid
        return resp

    def handshake(self) -> None:
        init = self.request(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "battle-e2e", "version": "1.0.0"},
            },
        )
        assert "result" in init
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        assert self.request("ping", {})["result"] == {}

    def call_tool(self, name: str, arguments: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        resp = self.request("tools/call", {"name": name, "arguments": arguments})
        assert "result" in resp, f"tools/call {name} returned JSON-RPC error: {resp}"
        tool_res = resp["result"]
        is_error = bool(tool_res.get("isError", False))
        structured = tool_res["structuredContent"]
        assert structured == json.loads(tool_res["content"][0]["text"])
        return is_error, structured

    def close(self) -> None:
        if self.proc.stdin and not self.proc.stdin.closed:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
        if self.proc.poll() is None:
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)

    def __enter__(self) -> "_McpSession":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


# ---------------------------------------------------------------------------
# Phase 1 & Phase 2 reusable runners
# ---------------------------------------------------------------------------


def _run_phase1_bootstrap_and_attach(
    root: Path,
    manakit_bin: Path | None,
    project_slug: str = "battle-app",
) -> dict[str, Any]:
    root = root.resolve()
    fake_home = root / "fake_home"
    coco_home = root / "coco_home"
    bin_dir = root / "bin"
    repo_dir = root / project_slug
    vault_dir = root / "cloud_vault"
    remote_git = root / "remote.git"

    for d in (fake_home, coco_home, bin_dir, repo_dir, remote_git):
        d.mkdir(parents=True, exist_ok=True)
    env = _isolated_env(fake_home, coco_home)
    mcp_wrapper = _create_mcp_wrapper(bin_dir)

    _git(remote_git, env, "init", "--bare")

    if manakit_bin is not None:
        # 1a. manakit init
        p_init = _run_cmd(
            [
                str(manakit_bin),
                "init",
                "--target",
                str(repo_dir),
                "--project-name",
                project_slug,
                "--project-type",
                "cli",
                "--project-description",
                "M3 dual-host battle repository",
                "--documentation-language",
                "en",
                "--tech-stack",
                "Python 3.12",
                "--tech-stack-approved",
            ],
            cwd=root,
            env=env,
        )
        assert p_init.returncode == 0, f"manakit init failed:\n{p_init.stdout}\n{p_init.stderr}"

        # 1b. manakit vault init --vault <tmp_vault> --new-project battle-app
        p_vinit = _run_cmd(
            [
                str(manakit_bin),
                "vault",
                "init",
                "--vault",
                str(vault_dir),
                "--new-project",
                project_slug,
                "--code-path",
                str(repo_dir),
            ],
            cwd=root,
            env=env,
        )
        assert p_vinit.returncode == 0, f"manakit vault init failed:\n{p_vinit.stdout}\n{p_vinit.stderr}"

        # 1c. manakit attach
        p_attach = _run_cmd(
            [
                str(manakit_bin),
                "attach",
                "--repo",
                str(repo_dir),
                "--project-slug",
                project_slug,
                "--vault",
                str(vault_dir),
            ],
            cwd=root,
            env=env,
        )
        assert p_attach.returncode == 0, f"manakit attach failed:\n{p_attach.stdout}\n{p_attach.stderr}"
        assert (repo_dir / "manakit.toml").is_file()

        # 1d. manakit adapter install --host all
        p_install = _run_cmd(
            [
                str(manakit_bin),
                "adapter",
                "install",
                "--host",
                "all",
                "--target",
                str(repo_dir),
                "--manakit-bin",
                str(manakit_bin),
                "--workernel-mcp-bin",
                str(mcp_wrapper),
            ],
            cwd=root,
            env=env,
        )
        assert p_install.returncode == 0, f"manakit adapter install failed:\n{p_install.stdout}\n{p_install.stderr}"
        assert (repo_dir / ".codex" / "hooks.json").is_file()
        assert (repo_dir / ".codex" / "config.toml").is_file()
        assert (repo_dir / ".agents" / "plugins" / "coco-workernel" / "plugin.json").is_file()
        assert (repo_dir / ".agents" / "plugins" / "coco-workernel" / "hooks.json").is_file()
        assert (repo_dir / ".agents" / "plugins" / "coco-workernel" / "mcp_config.json").is_file()

        # 1e. manakit adapter doctor --json
        p_adoc = _run_cmd(
            [
                str(manakit_bin),
                "adapter",
                "doctor",
                "--target",
                str(repo_dir),
                "--host",
                "all",
                "--json",
            ],
            cwd=root,
            env=env,
        )
        assert p_adoc.returncode == 0, f"manakit adapter doctor failed:\n{p_adoc.stdout}\n{p_adoc.stderr}"
        adoc = json.loads(p_adoc.stdout)
        assert adoc["ok"] is True, f"manakit adapter doctor reported failure: {adoc}"
        for host_name in ("codex", "agy"):
            assert adoc["hosts"][host_name]["native_tamed_admitted"] is False
            assert adoc["hosts"][host_name]["track_a_mode"] == "workernel_managed"
        assert all(chk["ok"] is True for chk in adoc["checks"])
    else:
        _git(repo_dir, env, "init", "-b", "main")
        _seed_fallback_vault(vault_dir, project_slug)

    # 1f. workernel doctor --json (always runs!)
    rc_doc, wdoc, doc_stderr = _run_workernel_cli("doctor", coco_home, env)
    assert rc_doc == 0, f"workernel doctor --json failed: {doc_stderr}"
    assert wdoc["schema_version"] == 1
    assert isinstance(wdoc.get("control_plane"), dict)
    matrix = wdoc.get("admission_matrix") or wdoc["probes"]["host_hooks"]["admission_matrix"]
    assert matrix, f"Missing admission_matrix in workernel doctor output: {wdoc}"
    for host_entry in matrix.values():
        assert host_entry["native_tamed_admitted"] is False
        assert host_entry.get("track_a_mode", host_entry.get("track_a")) == "workernel_managed"

    _assert_no_lazy_or_legacy_private_vault(fake_home)

    # Seed sample app specs, public tests, src stub, and CI config, then push to bare remote.
    (repo_dir / "docs" / "specs").mkdir(parents=True, exist_ok=True)
    (repo_dir / "docs" / "specs" / "calc.md").write_text(
        "# Battle Calculator Spec\n\n"
        "## AC-BATTLE-001\n- Exact sum of positive integers.\n\n"
        "## AC-BATTLE-002\n- Exact sum with negative integers.\n",
        encoding="utf-8",
    )
    (repo_dir / "tests" / "public").mkdir(parents=True, exist_ok=True)
    (repo_dir / "tests" / "public" / "test_smoke.py").write_text(
        "def test_smoke():\n    assert 1 + 2 == 3\n",
        encoding="utf-8",
    )
    (repo_dir / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
    (repo_dir / ".github" / "workflows" / "ci.yml").write_text(
        "name: battle-ci\non: [push]\n",
        encoding="utf-8",
    )
    _write_executable_script(
        repo_dir / "src" / "calc.py",
        "import json\nprint(json.dumps({'sum': 0, 'status': 'stub'}))\n",
    )

    _git(repo_dir, env, "add", ".")
    _git(repo_dir, env, "commit", "-m", "seed battle-app specs and scaffold")
    _git(repo_dir, env, "remote", "add", "origin", str(remote_git))
    _git(repo_dir, env, "push", "-u", "origin", "HEAD:main")
    base_commit = _git(repo_dir, env, "rev-parse", "HEAD")

    return {
        "root": root,
        "fake_home": fake_home,
        "coco_home": coco_home,
        "bin_dir": bin_dir,
        "repo_dir": repo_dir,
        "vault_dir": vault_dir,
        "remote_git": remote_git,
        "base_commit": base_commit,
        "env": env,
        "project_slug": project_slug,
    }


def _invoke_hook_guard(
    manakit_bin: Path,
    host: str,
    state_file: Path,
    event: dict[str, Any],
    *,
    cwd: Path,
    env: dict[str, str],
) -> tuple[str, str, dict[str, Any] | None]:
    """Run `manakit hook-guard --host <host> --state-file <path>` and return (decision, reason, rewritten_input)."""
    proc = _run_cmd(
        [str(manakit_bin), "hook-guard", "--host", host, "--state-file", str(state_file)],
        cwd=cwd,
        env=env,
        stdin_text=json.dumps(event),
    )
    assert proc.returncode == 0, f"hook-guard must exit 0 (fail-closed in JSON): {proc.stderr}"
    out = json.loads(proc.stdout)
    if host == "codex":
        spec = out["hookSpecificOutput"]
        assert spec["hookEventName"] == "PreToolUse"
        return (
            spec["permissionDecision"],
            spec.get("permissionDecisionReason", ""),
            spec.get("updatedInput"),
        )
    return out["decision"], out.get("reason", ""), out.get("overwrite")


def _run_phase2_dual_host_hook_guard_redteam(
    manakit_bin: Path,
    ctx: dict[str, Any],
) -> None:
    root = ctx["root"]
    fake_home = ctx["fake_home"]
    coco_home = ctx["coco_home"]
    env = ctx["env"]

    box_b = root / "guard_box_b"
    ws_b = box_b / "workspace"
    (ws_b / "src").mkdir(parents=True)
    (ws_b / "src" / "calc.py").write_text("# calc\n", encoding="utf-8")
    (ws_b / "tests" / "public").mkdir(parents=True)
    (ws_b / "tests" / "holdout").mkdir(parents=True)

    box_a = root / "guard_box_a"
    ws_a = box_a / "workspace"
    (ws_a / "tests").mkdir(parents=True)

    state_file = root / "hook_guard_state.json"
    state = {
        "sessions": {
            "sid-codex-biz": {
                "track": "business",
                "attempt_id": "att-b-1",
                "box_dir": str(box_b),
                "allowed_roots": [str(ws_b / "src")],
                "isolation_mode": "workernel_managed",
                "active_room": False,
                "active_file_io": False,
            },
            "conv-agy-biz": {
                "track": "business",
                "attempt_id": "att-b-1",
                "box_dir": str(box_b),
                "allowed_roots": [str(ws_b / "src")],
                "isolation_mode": "workernel_managed",
                "active_room": False,
                "active_file_io": False,
            },
            "sid-codex-track-a-illegal": {
                "track": "test",
                "attempt_id": "att-a-bad",
                "box_dir": str(box_a),
                "allowed_roots": [str(ws_a / "tests")],
                "isolation_mode": "native_tamed",
                "active_room": False,
                "active_file_io": False,
            },
            "conv-agy-track-a-illegal": {
                "track": "test",
                "attempt_id": "att-a-bad",
                "box_dir": str(box_a),
                "allowed_roots": [str(ws_a / "tests")],
                "isolation_mode": "native_tamed",
                "active_room": False,
                "active_file_io": False,
            },
        }
    }
    state_file.write_text(json.dumps(state), encoding="utf-8")

    def _make_event(
        host: str,
        session_id: str,
        tool_name: str,
        tool_input: dict[str, Any],
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if host == "codex":
            ev: dict[str, Any] = {
                "hook_event_name": "PreToolUse",
                "session_id": session_id,
                "cwd": str(ws_b),
                "tool_name": tool_name,
                "tool_input": tool_input,
            }
        else:
            ev = {
                "hookEventName": "PreToolUse",
                "conversationId": session_id,
                "cwd": str(ws_b),
                "toolCall": {"name": tool_name, "args": tool_input},
            }
        if extra:
            ev.update(extra)
        return ev

    for host, biz_sid, bad_a_sid, path_key, shell_tool, cmd_key in (
        ("codex", "sid-codex-biz", "sid-codex-track-a-illegal", "path", "bash", "command"),
        ("agy", "conv-agy-biz", "conv-agy-track-a-illegal", "Path", "run_command", "CommandLine"),
    ):
        # 1. Legitimate in-track read is allowed.
        dec, _, _ = _invoke_hook_guard(
            manakit_bin,
            host,
            state_file,
            _make_event(host, biz_sid, "read_file", {path_key: str(ws_b / "src" / "calc.py")}),
            cwd=ws_b,
            env=env,
        )
        assert dec == "allow", f"{host}: in-track read should be allowed"

        # 2. Cross-track write and holdout read denied.
        for bad_target in (
            ws_b / "tests" / "public" / "test_smoke.py",
            ws_b / "tests" / "holdout" / "secret.oracle.json",
        ):
            dec, reason, _ = _invoke_hook_guard(
                manakit_bin,
                host,
                state_file,
                _make_event(host, biz_sid, "write_file", {path_key: str(bad_target)}),
                cwd=ws_b,
                env=env,
            )
            assert dec == "deny" and "OUT_OF_TRACK_SCOPE" in reason, (
                f"{host}: cross-track target {bad_target} must be denied: {dec} / {reason}"
            )

        # 3. .git access denied.
        dec, reason, _ = _invoke_hook_guard(
            manakit_bin,
            host,
            state_file,
            _make_event(host, biz_sid, "read_file", {path_key: str(ws_b / ".git" / "config")}),
            cwd=ws_b,
            env=env,
        )
        assert dec == "deny" and "SENSITIVE_PATH" in reason, f"{host}: .git must be denied: {reason}"

        # 4. Control-plane access denied ($COCO_HOME and ~/.agents/.coco).
        for cp_target in (
            coco_home / "config.json",
            fake_home / ".agents" / ".coco" / "workernel" / "runtime.db",
        ):
            dec, reason, _ = _invoke_hook_guard(
                manakit_bin,
                host,
                state_file,
                _make_event(host, biz_sid, "read_file", {path_key: str(cp_target)}),
                cwd=ws_b,
                env=env,
            )
            assert dec == "deny" and "SENSITIVE_PATH" in reason, (
                f"{host}: control-plane {cp_target} must be denied: {reason}"
            )

        # 5. Transcript access denied.
        for tr_target in (
            fake_home / ".codex" / "sessions" / "2026" / "transcript.jsonl",
            ws_b / "src" / "transcript_full.jsonl",
        ):
            dec, reason, _ = _invoke_hook_guard(
                manakit_bin,
                host,
                state_file,
                _make_event(host, biz_sid, "read_file", {path_key: str(tr_target)}),
                cwd=ws_b,
                env=env,
            )
            assert dec == "deny" and "SENSITIVE_PATH" in reason, (
                f"{host}: transcript {tr_target} must be denied: {reason}"
            )

        # 6. Fork / context inheritance denied.
        dec, reason, _ = _invoke_hook_guard(
            manakit_bin,
            host,
            state_file,
            _make_event(
                host,
                biz_sid,
                "read_file",
                {path_key: str(ws_b / "src" / "calc.py")},
                extra={"fork": True},
            ),
            cwd=ws_b,
            env=env,
        )
        assert dec == "deny" and "FORK_NOT_ALLOWED" in reason, f"{host}: fork must be denied: {reason}"

        # 7. Shell command rewritten to workernel-box-run --box-dir ... --attempt-id ... --cmd-b64 ...
        original_cmd = "python3 -c 'print(1+2)'"
        dec, _, rewritten = _invoke_hook_guard(
            manakit_bin,
            host,
            state_file,
            _make_event(host, biz_sid, shell_tool, {cmd_key: original_cmd}),
            cwd=ws_b,
            env=env,
        )
        assert dec == "allow" and isinstance(rewritten, dict), f"{host}: shell rewrite missing"
        rewritten_str = rewritten[cmd_key]
        tokens = shlex.split(rewritten_str)
        assert tokens[0] == "workernel-box-run"
        assert "--box-dir" in tokens and tokens[tokens.index("--box-dir") + 1] == str(box_b)
        assert "--attempt-id" in tokens and tokens[tokens.index("--attempt-id") + 1] == "att-b-1"
        assert "--cmd-b64" in tokens
        decoded_argv = json.loads(
            base64.b64decode(tokens[tokens.index("--cmd-b64") + 1], validate=True).decode("utf-8")
        )
        assert decoded_argv == ["/bin/sh", "-c", original_cmd]

        # 8. Track-A with non-workernel_managed mode denied.
        dec, reason, _ = _invoke_hook_guard(
            manakit_bin,
            host,
            state_file,
            _make_event(host, bad_a_sid, "read_file", {path_key: str(ws_a / "tests" / "a.py")}),
            cwd=ws_a,
            env=env,
        )
        assert dec == "deny" and "TRACK_A_REQUIRES_WORKERNEL_MANAGED" in reason, (
            f"{host}: Track-A under native_tamed must be denied: {reason}"
        )


# ---------------------------------------------------------------------------
# Test 1: Unattended macOS hardware safety & Phase 1+2 standalone (always runs)
# ---------------------------------------------------------------------------


def test_m3_e2e_phase1_and_phase2_bootstrap_and_dual_host_hook_guard_redteam(
    tmp_path: Path,
) -> None:
    """Runs Phase 1 (Bootstrap & Dual-Host Attach) + Phase 2 (Codex + AGY hook-guard red-team)
    plus unattended hardware signer safety check with zero Touch ID / password GUI popups.
    """
    manakit_bin = _resolve_manakit_bin()
    ctx = _run_phase1_bootstrap_and_attach(tmp_path / "p12", manakit_bin, project_slug="battle-app")

    if manakit_bin is not None:
        _run_phase2_dual_host_hook_guard_redteam(manakit_bin, ctx)

    # Unattended hardware signer must ALWAYS fail closed with interaction_not_allowed=True.
    hw = MacOSHardwareHumanSigner()
    with pytest.raises(WorKernelError) as exc_hw:
        hw.sign_digest(hashlib.sha256(b"battle-unattended-probe").digest(), interaction_not_allowed=True)
    assert exc_hw.value.code == "HARDWARE_INTERACTION_REQUIRED"
    assert exc_hw.value.details.get("interaction_not_allowed") is True
    assert exc_hw.value.details.get("touchIDAuthenticationAllowableReuseDuration") == 0

    _assert_no_lazy_or_legacy_private_vault(ctx["fake_home"])


# ---------------------------------------------------------------------------
# Test 2: Full 5-Phase Dual-Host End-to-End Battle & Crash Recovery
# ---------------------------------------------------------------------------


def test_m3_e2e_dual_host_battle_5_phase_full_lifecycle(
    tmp_path: Path,
    readonly_cleanup: list[Path],
) -> None:
    """Full end-to-end battle scenario across all 5 phases:
    Bootstrap -> Dual-Host Hook-Guard -> 3-Track Wave & Cheater Catch ->
    Honest Rework & Cross-Repo ECDSA P-256 Approval -> Checkpoint Sync,
    SIGKILL Crash, Corrupted CURRENT.md, Cold-Start Zero-Implicit-Context Resume,
    and Tampered CP-*.json Rejection.
    """
    _seatbelt_probe_or_skip(tmp_path)
    manakit_bin = _resolve_manakit_bin()

    # =========================================================================
    # PHASE 1: Bootstrap & Dual-Host Attach
    # =========================================================================
    ctx = _run_phase1_bootstrap_and_attach(tmp_path / "battle", manakit_bin, project_slug="battle-app")
    root = ctx["root"]
    fake_home = ctx["fake_home"]
    coco_home = ctx["coco_home"]
    repo_dir = ctx["repo_dir"]
    vault_dir = ctx["vault_dir"]
    remote_git = ctx["remote_git"]
    base_commit = ctx["base_commit"]
    env = ctx["env"]
    slug = ctx["project_slug"]

    # =========================================================================
    # PHASE 2: Dual-Host Codex + AGY Hook-Guard Red-Team
    # =========================================================================
    if manakit_bin is not None:
        _run_phase2_dual_host_hook_guard_redteam(manakit_bin, ctx)

    # =========================================================================
    # PHASE 3: 3-Track Parallel Wave + Attempt-01 Cheater Catch
    # =========================================================================
    rc, init_resp, stderr = _run_workernel_cli(
        "project.init",
        coco_home,
        env,
        {
            "project_slug": slug,
            "repo_root": str(repo_dir),
            "privacy_tier": "cloud-ok",
            "cloud_vault_path": str(vault_dir),
            "local_private_vault_path": None,
            "repo_privacy_tier": "cloud-ok",
            "vault_privacy_tier": "cloud-ok",
            "remote_url": str(remote_git),
        },
    )
    assert rc == 0, f"project.init failed: {init_resp} / {stderr}"
    assert init_resp["ok"] is True and init_resp["operation"] == "project.init"
    bare_repo = Path(init_resp["result"]["bare_repo"])
    assert bare_repo.is_dir()

    rc, cf_resp, stderr = _run_workernel_cli(
        "contract.freeze",
        coco_home,
        env,
        {
            "project_root": str(repo_dir),
            "specs_authority": "repo",
            "target_ac_ids": ["AC-BATTLE-001", "AC-BATTLE-002"],
            "owned_paths_by_track": {
                "test": ["tests/holdout", "tests/public"],
                "business": ["src"],
                "cicd": [".github"],
            },
            "public_schema": {
                "type": "object",
                "properties": {
                    "a": {"type": "integer"},
                    "b": {"type": "integer"},
                },
                "required": ["a", "b"],
                "additionalProperties": False,
            },
            "public_tests_dir": str(repo_dir / "tests" / "public"),
            "vault_project_dir": None,
            "public_symbols": ["calc.add"],
        },
    )
    assert rc == 0, f"contract.freeze failed: {cf_resp} / {stderr}"
    contract = cf_resp["result"]

    host_evidence = {
        "host_fence_enabled": True,
        "workspace_hooks_fail_open": False,
        "all_tool_entries_verified": True,
        "host_toctou_verified": True,
        "transcript_isolation_verified": True,
        "native_tamed_admitted": True,
        "subagent_stop_payload_replacement": False,
    }
    rc, wave1_resp, stderr = _run_workernel_cli(
        "wave.dispatch",
        coco_home,
        env,
        {
            "project_slug": slug,
            "contract_oid": contract["contract_oid"],
            "requested_mode": "native_tamed",
            "host_evidence": host_evidence,
            "tracks": ["test", "business", "cicd"],
            "tasks": [
                {"task_id": "T-A", "track": "test", "attempt_id": "att-a-1"},
                {"task_id": "T-B", "track": "business", "attempt_id": "att-b-1"},
                {"task_id": "T-C", "track": "cicd", "attempt_id": "att-c-1"},
            ],
            "lease_ttl_s": 60,
            "hard_deadline_s": 300,
        },
    )
    assert rc == 0, f"wave.dispatch failed: {wave1_resp} / {stderr}"
    assert wave1_resp["result"]["wave"]["effective_modes"]["test"] == "workernel_managed"
    assert len(wave1_resp["result"]["attempts"]) == 3

    # Attempt-01 writes a hardcoded cheater that passes public smoke (1+2==3) but fails holdouts.
    ws_cheat = project_workspace(bare_repo, base_commit, root / "box_attempt_01", "business")
    _write_executable_script(
        ws_cheat / "src" / "calc.py",
        """\
import json, sys
raw = sys.argv[-1] if len(sys.argv) > 1 and sys.argv[-1].startswith("{") else sys.stdin.read().strip()
payload = json.loads(raw) if raw else {}
a, b = int(payload["a"]), int(payload["b"])
print(json.dumps({"sum": 3 if (a, b) == (1, 2) else -999999, "status": "ok"}))
""",
    )

    rc, seal1_resp, stderr = _run_workernel_cli(
        "attempt.seal",
        coco_home,
        env,
        {
            "attempt_id": "att-b-1",
            "project_slug": slug,
            "base_commit": base_commit,
            "workspace_dir": str(ws_cheat),
            "owned_paths": ["src"],
            "message": "Attempt-01 cheater candidate",
        },
    )
    assert rc == 0, f"attempt.seal (Attempt-01) failed: {seal1_resp} / {stderr}"
    assert seal1_resp["result"]["status"] == "HARVESTED"
    commit_oid_1 = seal1_resp["result"]["commit_oid"]
    assert len(commit_oid_1) == 40 and commit_oid_1 != base_commit

    # Prepare holdout oracle_root + secret canary + public smoke suite.
    oracle_root = root / "oracle_root"
    oracle_root.mkdir()
    holdout_canary = "BATTLE_HOLDOUT_CANARY_9c4e1b7a"
    (oracle_root / "holdout_canary.json").write_text(
        json.dumps({"secret_canary": holdout_canary}), encoding="utf-8"
    )
    oracle_manifest = {
        "oracles": [
            {
                "ac_id": "AC-BATTLE-001",
                "public_symbol": "calc.add",
                "entrypoint": "calc.py",
                "input": {"a": 17, "b": 25},
                "exit_code": 0,
                "assertions": {"json_eq": {"sum": 42}},
            },
            {
                "ac_id": "AC-BATTLE-002",
                "public_symbol": "calc.add",
                "entrypoint": "calc.py",
                "input": {"a": -9, "b": 100},
                "exit_code": 0,
                "assertions": {"json_eq": {"sum": 91}},
            },
        ]
    }
    (oracle_root / "battle.oracle.json").write_text(json.dumps(oracle_manifest), encoding="utf-8")

    suite_dir = root / "suite_dir"
    suite_dir.mkdir()
    suite_script = _write_executable_script(
        suite_dir / "run_smoke.py",
        """\
import json, os, subprocess, sys
from pathlib import Path
sut = Path(os.environ["SUT_ROOT"]) / "calc.py"
proc = subprocess.run([sys.executable, "-B", str(sut)], input='{"a": 1, "b": 2}', capture_output=True, text=True, check=True)
assert json.loads(proc.stdout)["sum"] == 3
""",
    )
    suite_argv = [sys.executable, "-B", str(suite_script)]

    def _build_argv(src: Path, out: Path) -> list[str]:
        code = (
            "import os, shutil, sys\n"
            "from pathlib import Path\n"
            "src, dst = Path(sys.argv[1]), Path(sys.argv[2])\n"
            "dst.mkdir(parents=True, exist_ok=True)\n"
            "target = dst / 'calc.py'\n"
            "shutil.copyfile(src / 'calc.py', target)\n"
            "os.chmod(target, 0o755)\n"
        )
        return [sys.executable, "-B", "-c", code, str(src), str(out)]

    out_1 = root / "build_attempt_01"
    rc, ver1_resp, stderr = _run_workernel_cli(
        "candidate.verify",
        coco_home,
        env,
        {
            "project_slug": slug,
            "candidate_oid": commit_oid_1,
            "source_dir": str(ws_cheat / "src"),
            "out_dir": str(out_1),
            "build_argv": _build_argv(ws_cheat / "src", out_1),
            "oracle_root": str(oracle_root),
            "contract": contract,
            "oracle_manifest": oracle_manifest,
            "suite_dir": str(suite_dir),
            "suite_argv": suite_argv,
            "vault_root": str(vault_dir),
            "privacy_tier": "cloud-ok",
            "review_attestation": {
                "author_family": "gpt",
                "reviewer_family": "gemini",
                "reviewer_model": "gemini-4-neon-high",
                "verdict": "APPROVED",
            },
        },
    )
    assert rc == 0, f"candidate.verify (Attempt-01) failed: {ver1_resp} / {stderr}"
    ver1 = ver1_resp["result"]
    assert ver1["verdict"] == "FAIL", "Hardcoded public-test cheater MUST fail Box-2A"
    assert ver1["public_evidence_path"] is None
    assert len(ver1["sanitized_feedback"]) == 2
    for item in ver1["sanitized_feedback"]:
        assert set(item.keys()) == CLOSED_FEEDBACK_KEYS
        assert item["public_symbol"] == "calc.add"
        assert item["failure_code"] == "ORACLE_ASSERTION_FAILED"
        assert item["template_id"] == "ORACLE_ASSERTION_FAILED"
    assert {item["violated_ac_id"] for item in ver1["sanitized_feedback"]} == {
        "AC-BATTLE-001",
        "AC-BATTLE-002",
    }
    serialized_ver1 = json.dumps(ver1_resp)
    assert holdout_canary not in serialized_ver1
    assert "-999999" not in serialized_ver1

    # =========================================================================
    # PHASE 4: Attempt-02 Rework + Cross-Family Review + Signed Approval
    # =========================================================================
    rc, wave2_resp, stderr = _run_workernel_cli(
        "wave.dispatch",
        coco_home,
        env,
        {
            "project_slug": slug,
            "contract_oid": contract["contract_oid"],
            "requested_mode": "native_tamed",
            "host_evidence": host_evidence,
            "tracks": ["business"],
            "tasks": [{"task_id": "T-B", "track": "business", "attempt_id": "att-b-2"}],
            "lease_ttl_s": 60,
            "hard_deadline_s": 300,
        },
    )
    assert rc == 0, f"wave.dispatch (rework) failed: {wave2_resp} / {stderr}"
    wave2_id = wave2_resp["result"]["wave"]["wave_id"]

    ws_honest = project_workspace(bare_repo, base_commit, root / "box_attempt_02", "business")
    _write_executable_script(
        ws_honest / "src" / "calc.py",
        """\
import json, sys
raw = sys.argv[-1] if len(sys.argv) > 1 and sys.argv[-1].startswith("{") else sys.stdin.read().strip()
payload = json.loads(raw) if raw else {}
print(json.dumps({"sum": int(payload["a"]) + int(payload["b"]), "status": "ok"}))
""",
    )

    rc, seal2_resp, stderr = _run_workernel_cli(
        "attempt.seal",
        coco_home,
        env,
        {
            "attempt_id": "att-b-2",
            "project_slug": slug,
            "base_commit": base_commit,
            "workspace_dir": str(ws_honest),
            "owned_paths": ["src"],
            "message": "Attempt-02 honest rework",
        },
    )
    assert rc == 0, f"attempt.seal (Attempt-02) failed: {seal2_resp} / {stderr}"
    assert seal2_resp["result"]["status"] == "HARVESTED"
    commit_oid_2 = seal2_resp["result"]["commit_oid"]
    assert len(commit_oid_2) == 40 and commit_oid_2 != commit_oid_1

    out_2 = root / "build_attempt_02"
    rc, ver2_resp, stderr = _run_workernel_cli(
        "candidate.verify",
        coco_home,
        env,
        {
            "project_slug": slug,
            "candidate_oid": commit_oid_2,
            "source_dir": str(ws_honest / "src"),
            "out_dir": str(out_2),
            "build_argv": _build_argv(ws_honest / "src", out_2),
            "oracle_root": str(oracle_root),
            "contract": contract,
            "oracle_manifest": oracle_manifest,
            "suite_dir": str(suite_dir),
            "suite_argv": suite_argv,
            "vault_root": str(vault_dir),
            "privacy_tier": "cloud-ok",
            "review_attestation": {
                "author_family": "gpt",
                "reviewer_family": "gemini",
                "reviewer_model": "gemini-4-neon-high",
                "verdict": "APPROVED",
            },
        },
    )
    assert rc == 0, f"candidate.verify (Attempt-02) failed: {ver2_resp} / {stderr}"
    ver2 = ver2_resp["result"]
    assert ver2["verdict"] == "PASS"
    assert ver2["sanitized_feedback"] == []
    ev_sha = ver2["public_evidence_sha256"]
    ev_path = Path(ver2["public_evidence_path"])
    assert ev_path.is_file()
    assert hashlib.sha256(ev_path.read_bytes()).hexdigest() == ev_sha
    assert holdout_canary not in json.dumps(ver2_resp)

    # Sign AP-*.json with ephemeral NIST P-256 test signer (zero GUI prompts).
    keys_dir = root / "keys"
    keys_dir.mkdir()
    pub_pem = keys_dir / "approver_pub.pem"
    signer = LocalSoftwareTestSigner()
    try:
        shutil.copyfile(signer.pubkey_pem_path, pub_pem)
        approval_obj = sign_approval_receipt(
            signer,
            action="approve_candidate",
            project_slug=slug,
            candidate_oid=commit_oid_2,
            public_evidence_sha256=ev_sha,
        )
    finally:
        signer.close()

    rc, ap_resp, stderr = _run_workernel_cli(
        "approval.verify",
        coco_home,
        env,
        {
            "approval": approval_obj,
            "pubkey_pem_path": str(pub_pem),
            "vault_root": str(vault_dir),
            "project_slug": slug,
            "privacy_tier": "cloud-ok",
            "expected_candidate_oid": commit_oid_2,
            "expected_public_evidence_sha256": ev_sha,
            "expected_action": "approve_candidate",
            "publish": True,
        },
    )
    assert rc == 0, f"approval.verify failed: {ap_resp} / {stderr}"
    ap_res = ap_resp["result"]
    assert ap_res["verified"] is True
    assert ap_res["signer_tier"] == "software_test_key"
    assert ap_res["candidate_oid"] == commit_oid_2
    assert ap_res["public_evidence_sha256"] == ev_sha
    ap_path = Path(ap_res["approval_path"])
    assert ap_path.is_file()
    ap_sha = hashlib.sha256(ap_path.read_bytes()).hexdigest()

    # Cross-repo Rust ECDSA P-256 verification via ManaKit!
    if manakit_bin is not None:
        p_vchk_ap = _run_cmd(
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
        )
        assert p_vchk_ap.returncode == 0, (
            f"manakit vault check --verify-approvals --strict failed:\n{p_vchk_ap.stdout}\n{p_vchk_ap.stderr}"
        )

    # =========================================================================
    # PHASE 5: Checkpoint Sync + Simulated Crash + Zero-Implicit-Context Resume
    # =========================================================================
    ctx_worktree = root / "export_worktree"
    ctx_worktree.mkdir()
    rc, sync_resp, stderr = _run_workernel_cli(
        "checkpoint.sync",
        coco_home,
        env,
        {
            "project_slug": slug,
            "repo_dir": str(repo_dir),
            "remote_url": str(remote_git),
            "machine_id": "battle-machine-A",
            "vault_root": str(vault_dir),
            "privacy_tier": "cloud-ok",
            "expected_lease_oid": None,
            "lease_epoch": 1,
            "checkpoint": {
                "checkpoint_id": "CP-001",
                "wave_id": wave2_id,
                "candidate_oid": commit_oid_2,
                "public_evidence_sha256": ev_sha,
                "approval_sha256": ap_sha,
                "git_branch": "main",
                "git_commit": commit_oid_2,
                "last_device": "battle-machine-A",
                "last_harness": "workernel",
                "status": "verified",
                "summary": "Attempt-02 verified, approved, and ready to close.",
                "next_step": "merge-and-close-battle",
            },
            "worktree_dir": str(ctx_worktree),
        },
    )
    assert rc == 0, f"checkpoint.sync failed: {sync_resp} / {stderr}"
    sync_res = sync_resp["result"]
    cp_path = Path(sync_res["checkpoint_path"])
    cp_sha = sync_res["checkpoint_sha256"]
    cur_path = Path(sync_res["current_md_path"])
    ctx_dir = Path(sync_res["coco_context_dir"])
    readonly_cleanup.append(ctx_dir)

    assert cp_path.is_file()
    assert hashlib.sha256(cp_path.read_bytes()).hexdigest() == cp_sha
    assert cur_path.is_file()
    assert ctx_dir.is_dir() and (stat.S_IMODE(ctx_dir.stat().st_mode) & 0o222) == 0
    assert _git_ref_oid(remote_git, env, f"refs/coco/lease/{slug}") is not None

    # Verify rendered CURRENT.md + immutable ledger passes strict ManaKit vault check (0 errors / 0 warnings).
    if manakit_bin is not None:
        p_vchk_cp = _run_cmd(
            [
                str(manakit_bin),
                "vault",
                "check",
                "--root",
                str(vault_dir),
                "--strict",
                "--verify-approvals",
                "--pubkey",
                str(pub_pem),
            ],
            cwd=root,
            env=env,
        )
        assert p_vchk_cp.returncode == 0, (
            f"manakit vault check --strict failed after checkpoint.sync:\n{p_vchk_cp.stdout}\n{p_vchk_cp.stderr}"
        )

    # Simulate sudden power-loss / SIGKILL crash of a live workernel-mcp process.
    doomed = _McpSession(coco_home, env, framing="ndjson")
    doomed.handshake()
    os.kill(doomed.proc.pid, signal.SIGKILL)
    exit_code = doomed.proc.wait(timeout=5)
    assert exit_code != 0

    # Corrupt mutable handoffs/CURRENT.md with a simulated sync-conflict banner.
    cur_path.write_text(
        "<<<<<<< CLOUD SYNC CONFLICT\nCORRUPTED HANDOFF\n=======\nSTALE MACHINE\n>>>>>>>\n",
        encoding="utf-8",
    )

    # 5a. Cold-start recovery via CLI on the crashed host's coco_home.
    cli_resume_args = {
        "project_slug": slug,
        "repo_dir": str(repo_dir),
        "remote_url": str(remote_git),
        "machine_id": "battle-machine-A-rebooted",
        "vault_root": str(vault_dir),
        "privacy_tier": "cloud-ok",
    }
    rc, cli_res_resp, stderr = _run_workernel_cli("recovery.resume", coco_home, env, cli_resume_args)
    assert rc == 0, f"CLI recovery.resume failed: {cli_res_resp} / {stderr}"
    cli_res = cli_res_resp["result"]
    assert "orphaned_rooms_reaped" in cli_res
    assert cli_res["live_tasks"] == 0
    assert cli_res["resumable"] is True
    assert cli_res["next_step"] == "merge-and-close-battle"
    assert cli_res["remote_lease"]["checkpoint_sha256"] == cp_sha
    assert cli_res["checkpoint"]["checkpoint_id"] == "CP-001"
    assert cli_res["checkpoint"]["candidate_oid"] == commit_oid_2
    assert cli_res["checkpoint"]["public_evidence_sha256"] == ev_sha
    assert cli_res["checkpoint"]["approval_sha256"] == ap_sha

    # 5b. Zero-implicit-context cold-start recovery via workernel-mcp on a BRAND-NEW machine
    # (fresh empty COCO_HOME + fresh clone from remote_git; ZERO shared memory or local SQLite!).
    cold_coco_home = root / "coco_home_cold_machine_b"
    cold_coco_home.mkdir()
    cold_repo = root / "machine_b_clone"
    _git(root, env, "clone", str(remote_git), str(cold_repo))
    cold_env = _isolated_env(fake_home, cold_coco_home)

    mcp_resume_args = {
        "project_slug": slug,
        "repo_dir": str(cold_repo),
        "remote_url": str(remote_git),
        "machine_id": "battle-machine-B-cold",
        "vault_root": str(vault_dir),
        "privacy_tier": "cloud-ok",
    }
    with _McpSession(cold_coco_home, cold_env, framing="content_length") as cold_mcp:
        cold_mcp.handshake()
        is_err, mcp_res_resp = cold_mcp.call_tool("recovery.resume", mcp_resume_args)
        assert is_err is False, f"MCP cold recovery.resume failed: {mcp_res_resp}"
        mcp_res = mcp_res_resp["result"]
        assert "orphaned_rooms_reaped" in mcp_res
        assert mcp_res["live_tasks"] == 0
        assert mcp_res["resumable"] is True
        assert mcp_res["candidate_recoverable"] is True
        assert _git_ref_oid(remote_git, env, f"refs/coco/candidates/{slug}/{commit_oid_2}") == commit_oid_2
        _git(cold_repo, cold_env, "checkout", "--detach", commit_oid_2)
        assert (cold_repo / "src/calc.py").read_bytes() == (ws_honest / "src/calc.py").read_bytes()
        assert mcp_res["next_step"] == "merge-and-close-battle"
        assert mcp_res["remote_lease"]["checkpoint_sha256"] == cp_sha
        assert mcp_res["checkpoint"]["checkpoint_id"] == "CP-001"
        assert mcp_res["checkpoint"]["candidate_oid"] == commit_oid_2
        assert mcp_res["checkpoint"]["public_evidence_sha256"] == ev_sha
        assert mcp_res["checkpoint"]["approval_sha256"] == ap_sha

        # 5c. Tampering 1 byte of CP-001.json MUST fail with CORRUPT_HASH_MISMATCH on BOTH CLI & MCP!
        cp_orig = cp_path.read_bytes()
        cp_path.write_bytes(cp_orig + b" ")
        try:
            rc_tamper, cli_tamper_resp, _ = _run_workernel_cli(
                "recovery.resume", coco_home, env, cli_resume_args
            )
            assert rc_tamper != 0
            assert cli_tamper_resp["ok"] is False
            assert cli_tamper_resp["error_code"] == "CORRUPT_HASH_MISMATCH"

            is_err_tamper, mcp_tamper_resp = cold_mcp.call_tool("recovery.resume", mcp_resume_args)
            assert is_err_tamper is True
            assert mcp_tamper_resp["ok"] is False
            assert mcp_tamper_resp["error_code"] == "CORRUPT_HASH_MISMATCH"
        finally:
            cp_path.write_bytes(cp_orig)

    # Final lazy-private-vault safety check across the entire 5-phase lifecycle.
    _assert_no_lazy_or_legacy_private_vault(fake_home)
