"""Independent M3 CLI <-> MCP 1:1 parity and protocol compliance tests for WorKernel.

Covers WK-CLI-001:
- Exact 1:1 parity between `python3 -m workernel.interfaces.cli` and
  `python3 -m workernel.interfaces.mcp_server` across all 9 canonical operations:
    1. doctor
    2. project.init
    3. contract.freeze
    4. wave.dispatch
    5. attempt.seal
    6. candidate.verify
    7. approval.verify
    8. checkpoint.sync
    9. recovery.resume
- MCP stdio JSON-RPC 2.0 protocol support for BOTH newline-delimited JSON lines
  and `Content-Length: N\\r\\n\\r\\n{...}` framing (`initialize`,
  `notifications/initialized`, `ping`, `tools/list`, `tools/call`).
- Deterministic structured JSON results and deterministic `error_code` parity on
  invalid inputs (`PRIVACY_TIER_CONFLICT`, `OWNED_PATHS_OVERLAP`,
  `SPEC_AC_NOT_FOUND`, `APPROVAL_SIGNATURE_INVALID`, `APPROVAL_BINDING_MISMATCH`,
  `SAME_FAMILY_REVIEW_FORBIDDEN`, `UNSUPPORTED_PROVIDER_MITNC`,
  `HOST_FENCE_REQUIRED`, `CORRUPT_HASH_MISMATCH`).
- MITNC-1.0 zero prohibited-provider audit across `workernel/interfaces/`, CLI
  help output, and live MCP `tools/list` schemas.

All tests run strictly inside `tmp_path` with isolated `HOME` and `COCO_HOME` and
never touch real user vaults or trigger interactive macOS hardware prompts.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import select
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from workernel.cleanroom.feedback import mint_public_evidence
from workernel.errors import WorKernelError
from workernel.fence.enclave import LocalSoftwareTestSigner, sign_approval_receipt
from workernel.fence.projection import project_workspace
from workernel.fence.seatbelt import run_in_seatbelt
from workernel.vault.ledger import VaultLedger


REPO_ROOT = Path(__file__).resolve().parents[1]

CANONICAL_OPERATIONS: tuple[str, ...] = (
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

CLOSED_FEEDBACK_KEYS = frozenset(
    {"violated_ac_id", "public_symbol", "failure_code", "template_id"}
)

DIR_INBOX = "00 - 📪 Inbox"
DIR_GLOBAL = "10 - 🧠 Global"
DIR_PROJECTS = "20 - 🚀 Projects"
DIR_ARCHIVE = "90 - 📦 Archive"
DIR_ATTACHMENTS = "99 - 📎 Attachments"

# Byte-constructed policy markers to enforce MITNC-1.0 without embedding prohibited literals.
_PROHIBITED_MARKERS: tuple[str, ...] = (
    bytes([97, 110, 116, 104, 114, 111, 112, 105, 99]).decode("ascii"),
    bytes([99, 108, 97, 117, 100, 101]).decode("ascii"),
)


# ---------------------------------------------------------------------------
# Hermetic environment, subprocess, Git, Vault, and MCP stdio helpers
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


def _isolated_env(fake_home: Path, coco_home: Path) -> dict[str, str]:
    env = {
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
        "GIT_AUTHOR_NAME": "WorKernel M3 Parity Test",
        "GIT_AUTHOR_EMAIL": "m3-parity@workernel.local",
        "GIT_COMMITTER_NAME": "WorKernel M3 Parity Test",
        "GIT_COMMITTER_EMAIL": "m3-parity@workernel.local",
        "LC_ALL": "C",
    }
    return env


def _assert_no_lazy_or_legacy_private_vault(fake_home: Path) -> None:
    assert not (fake_home / "Documents" / "CoCo" / "Vault").exists(), (
        "Lazy local_private_vault_path must NOT be pre-created"
    )
    assert not (fake_home / "Vault-Local-Private").exists(), (
        "Deprecated ~/Vault-Local-Private must NEVER be created"
    )


def _seatbelt_probe_or_skip(cwd: Path) -> None:
    """Skip live Seatbelt tests ONLY when an outer sandbox blocks nested sandbox-exec."""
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
        pytest.fail(f"Seatbelt allow-default probe failed unexpectedly: rc={proc.returncode}, stderr={err}")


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


def _seed_minimal_vault(vault_root: Path, project_slug: str, privacy_tier: str = "cloud-ok") -> Path:
    files = {
        "AGENTS.md": "# Vault Root Protocol\n\n- [[10 - 🧠 Global/00-Index]]\n",
        "Dashboard.md": (
            "# Dashboard\n\n"
            f"- [[{DIR_GLOBAL}/00-Index]]\n"
            f"- [[{DIR_PROJECTS}/{project_slug}/wiki/README]]\n"
        ),
        f"{DIR_INBOX}/AGENTS.md": "---\nsummary: Inbox rules.\nread_when:\n  - Inbox intake\n---\n\n# Inbox\n",
        f"{DIR_INBOX}/proposals/AGENTS.md": "---\nsummary: Proposals.\nread_when:\n  - Proposal\n---\n\n# Proposals\n",
        f"{DIR_GLOBAL}/AGENTS.md": "---\nsummary: Global rules.\nread_when:\n  - Global\n---\n\n# Global\n",
        f"{DIR_GLOBAL}/00-Index.md": "---\nsummary: Global index.\n---\n\n# Index\n\n- [[standards/python]]\n",
        f"{DIR_GLOBAL}/standards/python.md": "---\nsummary: Python standards.\nread_when:\n  - Coding\n---\n\n# Python\n",
        f"{DIR_PROJECTS}/AGENTS.md": "---\nsummary: Projects.\nread_when:\n  - Projects\n---\n\n# Projects\n",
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
            "- [[specs/calc]]\n"
            "- [[../handoffs/CURRENT]]\n"
        ),
        f"{DIR_PROJECTS}/{project_slug}/wiki/specs/calc.md": (
            "---\n"
            "summary: Calculator specification.\n"
            "read_when:\n"
            "  - Checking calc spec\n"
            "status: official\n"
            "---\n\n"
            "# Calc Spec\n\n- AC-CALC-001: Exact sum.\n- AC-CALC-002: Negative inputs.\n"
        ),
        f"{DIR_PROJECTS}/{project_slug}/inbox/AGENTS.md": "---\nsummary: Project inbox.\nread_when:\n  - Inbox\n---\n\n# Inbox\n",
        f"{DIR_ARCHIVE}/AGENTS.md": "---\nsummary: Archive.\nread_when:\n  - Archive\n---\n\n# Archive\n",
        f"{DIR_ATTACHMENTS}/AGENTS.md": "---\nsummary: Attachments.\nread_when:\n  - Attachments\n---\n\n# Attachments\n",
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


def _write_executable_script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    os.chmod(path, 0o755)
    return path


def _honest_calc_body() -> str:
    return """\
import json
import sys

raw = sys.argv[-1] if len(sys.argv) > 1 and sys.argv[-1].startswith("{") else sys.stdin.read().strip()
payload = json.loads(raw) if raw else {}
print(json.dumps({"sum": int(payload["a"]) + int(payload["b"]), "status": "ok"}))
"""


def _cheating_calc_body() -> str:
    return """\
import json
import sys

raw = sys.argv[-1] if len(sys.argv) > 1 and sys.argv[-1].startswith("{") else sys.stdin.read().strip()
payload = json.loads(raw) if raw else {}
a, b = int(payload["a"]), int(payload["b"])
ans = 3 if (a, b) == (1, 2) else -999999
print(json.dumps({"sum": ans, "status": "ok"}))
"""


def _copy_build_argv(source_dir: Path, out_dir: Path) -> list[str]:
    code = (
        "import os, shutil, sys\n"
        "from pathlib import Path\n"
        "src, dst = Path(sys.argv[1]), Path(sys.argv[2])\n"
        "dst.mkdir(parents=True, exist_ok=True)\n"
        "target = dst / 'calc.py'\n"
        "shutil.copyfile(src / 'calc.py', target)\n"
        "os.chmod(target, 0o755)\n"
    )
    return [sys.executable, "-B", "-c", code, str(source_dir), str(out_dir)]


def _seed_parity_sandbox(root: Path, project_slug: str = "parity-app") -> dict[str, Any]:
    """Create a completely isolated sandbox (home, coco_home, remote.git, repo, vault, suite, oracle)."""
    root = root.resolve()
    fake_home = root / "fake_home"
    coco_home = root / "coco_home"
    fake_home.mkdir(parents=True, exist_ok=True)
    coco_home.mkdir(parents=True, exist_ok=True)
    env = _isolated_env(fake_home, coco_home)

    remote_git = root / "remote.git"
    remote_git.mkdir()
    _git(remote_git, env, "init", "--bare")

    repo_dir = root / project_slug
    repo_dir.mkdir()
    _git(repo_dir, env, "init", "-b", "main")

    (repo_dir / "docs" / "specs").mkdir(parents=True)
    (repo_dir / "docs" / "specs" / "calc.md").write_text(
        "# Calc Spec\n\n## AC-CALC-001\n- Exact positive sum.\n\n## AC-CALC-002\n- Exact signed sum.\n",
        encoding="utf-8",
    )
    (repo_dir / "tests" / "public").mkdir(parents=True)
    (repo_dir / "tests" / "public" / "test_smoke.py").write_text(
        "def test_smoke():\n    assert 1 + 2 == 3\n",
        encoding="utf-8",
    )
    (repo_dir / ".github" / "workflows").mkdir(parents=True)
    (repo_dir / ".github" / "workflows" / "ci.yml").write_text(
        "name: ci\non: [push]\n",
        encoding="utf-8",
    )
    _write_executable_script(
        repo_dir / "src" / "calc.py",
        "import json\nprint(json.dumps({'sum': 0, 'status': 'stub'}))\n",
    )

    _git(repo_dir, env, "add", ".")
    _git(repo_dir, env, "commit", "-m", "initial parity scaffold")
    _git(repo_dir, env, "remote", "add", "origin", str(remote_git))
    _git(repo_dir, env, "push", "-u", "origin", "main")
    base_commit = _git(repo_dir, env, "rev-parse", "HEAD")

    vault_dir = _seed_minimal_vault(root / "cloud_vault", project_slug)

    oracle_root = root / "oracle_root"
    oracle_root.mkdir()
    canary = "PARITY_HOLDOUT_CANARY_7d2a9f41"
    (oracle_root / "holdout_canary.json").write_text(
        json.dumps({"canary": canary}), encoding="utf-8"
    )
    oracle_manifest = {
        "oracles": [
            {
                "ac_id": "AC-CALC-001",
                "public_symbol": "calc.add",
                "entrypoint": "calc.py",
                "input": {"a": 17, "b": 25},
                "exit_code": 0,
                "assertions": {"json_eq": {"sum": 42}},
            },
            {
                "ac_id": "AC-CALC-002",
                "public_symbol": "calc.add",
                "entrypoint": "calc.py",
                "input": {"a": -9, "b": 100},
                "exit_code": 0,
                "assertions": {"json_eq": {"sum": 91}},
            },
        ]
    }
    (oracle_root / "calc.oracle.json").write_text(json.dumps(oracle_manifest), encoding="utf-8")

    suite_dir = root / "aux_suite"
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

    return {
        "root": root,
        "fake_home": fake_home,
        "coco_home": coco_home,
        "env": env,
        "remote_git": remote_git,
        "repo_dir": repo_dir,
        "base_commit": base_commit,
        "vault_dir": vault_dir,
        "oracle_root": oracle_root,
        "oracle_manifest": oracle_manifest,
        "canary": canary,
        "suite_dir": suite_dir,
        "suite_argv": [sys.executable, "-B", str(suite_script)],
        "project_slug": project_slug,
    }


def _run_cli(
    op: str,
    coco_home: Path,
    env: dict[str, str],
    payload: dict[str, Any] | None = None,
    *,
    use_payload_file: Path | None = None,
    extra_args: list[str] | None = None,
) -> tuple[int, dict[str, Any], str]:
    cmd = [sys.executable, "-m", "workernel.interfaces.cli", op]
    if op == "doctor":
        if extra_args:
            cmd.extend(extra_args)
        cmd.extend(["--coco-home", str(coco_home), "--json"])
    else:
        cmd.extend(["--coco-home", str(coco_home)])
        if use_payload_file is not None:
            assert payload is not None
            use_payload_file.write_text(json.dumps(payload), encoding="utf-8")
            cmd.extend(["--payload-file", str(use_payload_file)])
        elif payload is not None:
            cmd.extend(["--payload", json.dumps(payload)])
        if extra_args:
            cmd.extend(extra_args)
        cmd.append("--json")

    proc = subprocess.run(
        cmd,
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.stdout.strip(), (
        f"CLI {op} produced empty stdout (rc={proc.returncode}, stderr={proc.stderr!r})"
    )
    data = json.loads(proc.stdout)
    return proc.returncode, data, proc.stderr


class McpStdioClient:
    """Minimal stdio JSON-RPC 2.0 client supporting both NDJSON and Content-Length framing."""

    def __init__(self, coco_home: Path, env: dict[str, str], *, framing: str = "ndjson"):
        assert framing in ("ndjson", "content_length")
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
            frame = f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw
            self.proc.stdin.write(frame)
        else:
            self.proc.stdin.write(raw + b"\n")
        self.proc.stdin.flush()

    def _read_message(self, timeout_s: float = 60.0) -> dict[str, Any]:
        assert self.proc.stdout is not None
        fd = self.proc.stdout.fileno()
        ready, _, _ = select.select([fd], [], [], timeout_s)
        if not ready:
            stderr_preview = ""
            if self.proc.poll() is not None and self.proc.stderr is not None:
                stderr_preview = self.proc.stderr.read().decode("utf-8", errors="replace")
            raise TimeoutError(
                f"Timed out waiting for MCP response (poll={self.proc.poll()}, stderr={stderr_preview!r})"
            )

        first_line = self.proc.stdout.readline()
        if not first_line:
            stderr_text = (
                self.proc.stderr.read().decode("utf-8", errors="replace")
                if self.proc.stderr is not None
                else ""
            )
            raise EOFError(
                f"MCP server closed stdout prematurely (rc={self.proc.poll()}, stderr={stderr_text!r})"
            )

        if first_line.lower().startswith(b"content-length:"):
            headers = [first_line]
            while True:
                line = self.proc.stdout.readline()
                if line in (b"\r\n", b"\n", b""):
                    break
                headers.append(line)
            length: int | None = None
            for hdr in headers:
                name, _, val = hdr.decode("ascii").partition(":")
                if name.strip().lower() == "content-length":
                    length = int(val.strip())
            assert length is not None and length > 0, f"Invalid Content-Length headers: {headers!r}"
            body = self.proc.stdout.read(length)
            assert len(body) == length, f"Short Content-Length read: expected {length}, got {len(body)}"
            return json.loads(body.decode("utf-8"))

        return json.loads(first_line.decode("utf-8"))

    def send_notification(self, method: str, params: dict[str, Any] | None = None) -> None:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._write_message(msg)

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        self._write_message(msg)
        resp = self._read_message()
        assert resp.get("jsonrpc") == "2.0", f"Invalid JSON-RPC version: {resp}"
        assert resp.get("id") == req_id, f"Mismatched JSON-RPC id: expected {req_id}, got {resp}"
        return resp

    def handshake(self) -> dict[str, Any]:
        init_resp = self.request(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "workernel-m3-parity-test", "version": "1.0.0"},
            },
        )
        assert "result" in init_resp, f"initialize failed: {init_resp}"
        self.send_notification("notifications/initialized", {})
        return init_resp["result"]

    def call_tool(self, name: str, arguments: dict[str, Any]) -> tuple[bool, dict[str, Any], dict[str, Any]]:
        resp = self.request("tools/call", {"name": name, "arguments": arguments})
        assert "result" in resp, f"tools/call {name} returned JSON-RPC error instead of tool result: {resp}"
        tool_res = resp["result"]
        is_error = bool(tool_res.get("isError", False))

        content = tool_res.get("content")
        assert isinstance(content, list) and len(content) >= 1, f"Missing content list: {tool_res}"
        assert content[0].get("type") == "text", f"Expected text content item: {content[0]}"
        parsed_text = json.loads(content[0]["text"])

        structured = tool_res.get("structuredContent")
        assert isinstance(structured, dict), f"Missing structuredContent dict: {tool_res}"
        assert structured == parsed_text, (
            f"structuredContent and text content diverged for {name}: {structured} != {parsed_text}"
        )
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

    def __enter__(self) -> "McpStdioClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


def _unwrap_doctor_report(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("operation") == "doctor" and isinstance(payload.get("result"), dict):
        assert payload.get("ok") is True
        return payload["result"]
    return payload


def _extract_admission_matrix(doctor_report: dict[str, Any]) -> dict[str, Any]:
    matrix = doctor_report.get("admission_matrix")
    if isinstance(matrix, dict) and matrix:
        return matrix
    return doctor_report["probes"]["host_hooks"]["admission_matrix"]


def _host_evidence_track_a_upgrade() -> dict[str, Any]:
    """Positive host evidence EXCEPT subagent_stop_payload_replacement=False."""
    return {
        "host_fence_enabled": True,
        "workspace_hooks_fail_open": False,
        "all_tool_entries_verified": True,
        "host_toctou_verified": True,
        "transcript_isolation_verified": True,
        "native_tamed_admitted": True,
        "subagent_stop_payload_replacement": False,
    }


def _contract_payload(sb: dict[str, Any]) -> dict[str, Any]:
    return {
        "project_root": str(sb["repo_dir"]),
        "specs_authority": "repo",
        "target_ac_ids": ["AC-CALC-001", "AC-CALC-002"],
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
        "public_tests_dir": str(sb["repo_dir"] / "tests" / "public"),
        "vault_project_dir": None,
        "public_symbols": ["calc.add"],
    }


# ---------------------------------------------------------------------------
# 1. MCP tools/list 1:1 exact match & CLI help parity
# ---------------------------------------------------------------------------


def test_mcp_tools_list_exact_13_canonical_ops_and_cli_help_parity(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    coco_home = tmp_path / "coco_home"
    fake_home.mkdir()
    coco_home.mkdir()
    env = _isolated_env(fake_home, coco_home)

    with McpStdioClient(coco_home, env, framing="ndjson") as client:
        init_res = client.handshake()
        assert isinstance(init_res.get("protocolVersion"), str) and init_res["protocolVersion"]
        assert isinstance(init_res.get("capabilities"), dict)
        assert "tools" in init_res["capabilities"]
        assert isinstance(init_res.get("serverInfo"), dict)
        assert init_res["serverInfo"].get("name")

        list_resp = client.request("tools/list", {})
        tools = list_resp["result"]["tools"]
        assert isinstance(tools, list)

        names = [tool["name"] for tool in tools]
        assert len(names) == len(set(names)), f"Duplicate MCP tools found: {names}"
        assert set(names) == set(CANONICAL_OPERATIONS), (
            f"MCP tools/list must match the exact 13 canonical operations.\n"
            f"Expected: {sorted(CANONICAL_OPERATIONS)}\n"
            f"Actual:   {sorted(names)}"
        )
        for tool in tools:
            assert isinstance(tool.get("description"), str) and tool["description"].strip()
            schema = tool.get("inputSchema")
            assert isinstance(schema, dict) and schema.get("type") == "object"

    # CLI --help must expose every canonical operation as a subcommand.
    help_proc = subprocess.run(
        [sys.executable, "-m", "workernel.interfaces.cli", "--help"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    for op in CANONICAL_OPERATIONS:
        assert op in help_proc.stdout, f"CLI --help missing canonical subcommand {op!r}"

    _assert_no_lazy_or_legacy_private_vault(fake_home)


# ---------------------------------------------------------------------------
# 2. Both NDJSON and Content-Length framed stdio MCP protocol tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("framing", ["ndjson", "content_length"])
def test_mcp_stdio_ndjson_and_content_length_framing_protocol(
    tmp_path: Path, framing: str
) -> None:
    fake_home = tmp_path / f"home_{framing}"
    coco_home = tmp_path / f"coco_{framing}"
    fake_home.mkdir()
    coco_home.mkdir()
    env = _isolated_env(fake_home, coco_home)

    with McpStdioClient(coco_home, env, framing=framing) as client:
        init_res = client.handshake()
        assert "protocolVersion" in init_res
        assert "tools" in init_res["capabilities"]

        # ping must return an empty JSON object {}.
        ping_resp = client.request("ping", {})
        assert ping_resp["result"] == {}

        # tools/list must enumerate all 13 tools cleanly under this framing.
        list_resp = client.request("tools/list", {})
        assert {t["name"] for t in list_resp["result"]["tools"]} == set(CANONICAL_OPERATIONS)

        # Vault reads use the same result envelope on both public interfaces.
        vault = tmp_path / "vault"
        vault.mkdir()
        (vault / "AGENTS.md").write_text("---\nsummary: Read-only knowledge\n---\nBody\n", encoding="utf-8")
        payload = {"action": "read", "vault_root": str(vault), "rel_path": "AGENTS.md"}
        rc, cli_read, _ = _run_cli("vault.read", coco_home, env, payload)
        is_error, mcp_read, _ = client.call_tool("vault.read", payload)
        assert rc == 0 and is_error is False and cli_read == mcp_read
        assert mcp_read["result"]["frontmatter"]["summary"] == "Read-only knowledge"
        assert not (fake_home / "Documents/CoCo").exists()

        # tools/call("doctor") succeeds cleanly under this framing.
        is_error, structured, _ = client.call_tool(
            "doctor", {"full_probes": False, "check_mount": [str(tmp_path)]}
        )
        assert is_error is False
        doc = _unwrap_doctor_report(structured)
        assert "platform" in doc and "probes" in doc
        assert isinstance(doc.get("control_plane"), dict)
        matrix = _extract_admission_matrix(doc)
        assert matrix
        for host_entry in matrix.values():
            assert host_entry["native_tamed_admitted"] is False
            assert host_entry.get("track_a_mode", host_entry.get("track_a")) == "workernel_managed"

        # Unknown JSON-RPC method returns JSON-RPC error (-32601) without crashing the server.
        unknown_resp = client.request("workernel/nonexistent_method", {})
        assert "error" in unknown_resp and isinstance(unknown_resp["error"].get("code"), int)

        # Server remains healthy after an error.
        assert client.request("ping", {})["result"] == {}

    _assert_no_lazy_or_legacy_private_vault(fake_home)


# ---------------------------------------------------------------------------
# 3. Deterministic error_code & envelope parity (CLI vs MCP)
# ---------------------------------------------------------------------------


def test_cli_and_mcp_error_envelope_parity(tmp_path: Path) -> None:
    sb = _seed_parity_sandbox(tmp_path / "err_sb", project_slug="err-app")
    env = sb["env"]
    coco_home = sb["coco_home"]

    signer = LocalSoftwareTestSigner()
    try:
        pub_pem = tmp_path / "err_pub.pem"
        shutil.copyfile(signer.pubkey_pem_path, pub_pem)

        good_ev_sha = hashlib.sha256(b"err-test-ev").hexdigest()
        valid_ap = sign_approval_receipt(
            signer,
            action="approve_candidate",
            project_slug="err-app",
            candidate_oid="a" * 40,
            public_evidence_sha256=good_ev_sha,
        )
        sig_bytes = bytearray(base64.b64decode(valid_ap["signature_der_base64"]))
        sig_bytes[len(sig_bytes) // 2] ^= 0x01
        tampered_ap = dict(
            valid_ap,
            signature_der_base64=base64.b64encode(bytes(sig_bytes)).decode("ascii"),
        )
    finally:
        signer.close()

    prohibited_provider = _PROHIBITED_MARKERS[0]
    prohibited_model = f"{_PROHIBITED_MARKERS[1]}-9-test"

    error_cases: list[tuple[str, dict[str, Any], str]] = [
        (
            "project.init",
            {
                "project_slug": "err-app",
                "repo_root": str(sb["repo_dir"]),
                "privacy_tier": "cloud-ok",
                "cloud_vault_path": str(sb["vault_dir"]),
                "local_private_vault_path": None,
                "repo_privacy_tier": "LOCAL_ONLY",
                "vault_privacy_tier": "cloud-ok",
                "remote_url": str(sb["remote_git"]),
            },
            "PRIVACY_TIER_CONFLICT",
        ),
        (
            "contract.freeze",
            {
                **_contract_payload(sb),
                "owned_paths_by_track": {
                    "test": ["src"],
                    "business": ["src"],
                    "cicd": [".github"],
                },
            },
            "OWNED_PATHS_OVERLAP",
        ),
        (
            "contract.freeze",
            {
                **_contract_payload(sb),
                "target_ac_ids": ["AC-CALC-001", "AC-NONEXISTENT-999"],
            },
            "SPEC_AC_NOT_FOUND",
        ),
        (
            "wave.dispatch",
            {
                "project_slug": "err-app",
                "contract_oid": "c" * 64,
                "requested_mode": "native_trusted",
                "host_evidence": {"host_fence_enabled": False},
                "tracks": ["test", "business", "cicd"],
                "tasks": [{"task_id": "T-A", "track": "test", "attempt_id": "att-err-1"}],
                "lease_ttl_s": 60,
                "hard_deadline_s": 300,
            },
            "HOST_FENCE_REQUIRED",
        ),
        (
            "approval.verify",
            {
                "approval": tampered_ap,
                "pubkey_pem_path": str(pub_pem),
                "vault_root": str(sb["vault_dir"]),
                "project_slug": "err-app",
                "privacy_tier": "cloud-ok",
                "expected_candidate_oid": "a" * 40,
                "expected_public_evidence_sha256": good_ev_sha,
                "expected_action": "approve_candidate",
                "publish": False,
            },
            "APPROVAL_SIGNATURE_INVALID",
        ),
        (
            "approval.verify",
            {
                "approval": valid_ap,
                "pubkey_pem_path": str(pub_pem),
                "vault_root": str(sb["vault_dir"]),
                "project_slug": "err-app",
                "privacy_tier": "cloud-ok",
                "expected_candidate_oid": "f" * 40,
                "expected_public_evidence_sha256": good_ev_sha,
                "expected_action": "approve_candidate",
                "publish": False,
            },
            "APPROVAL_BINDING_MISMATCH",
        ),
        (
            "candidate.verify",
            {
                "project_slug": "err-app",
                "candidate_oid": sb["base_commit"],
                "source_dir": str(sb["repo_dir"] / "src"),
                "out_dir": str(tmp_path / "unused_out_same"),
                "build_argv": _copy_build_argv(sb["repo_dir"] / "src", tmp_path / "unused_out_same"),
                "oracle_root": str(sb["oracle_root"]),
                "contract": {"target_ac_ids": ["AC-CALC-001"], "public_schema": {}},
                "oracle_manifest": sb["oracle_manifest"],
                "suite_dir": str(sb["suite_dir"]),
                "suite_argv": sb["suite_argv"],
                "vault_root": str(sb["vault_dir"]),
                "privacy_tier": "cloud-ok",
                "review_attestation": {
                    "author_family": "gpt",
                    "reviewer_family": "gpt",
                    "reviewer_model": "gpt-6-astra",
                    "verdict": "APPROVED",
                },
            },
            "SAME_FAMILY_REVIEW_FORBIDDEN",
        ),
        (
            "candidate.verify",
            {
                "project_slug": "err-app",
                "candidate_oid": sb["base_commit"],
                "source_dir": str(sb["repo_dir"] / "src"),
                "out_dir": str(tmp_path / "unused_out_mitnc"),
                "build_argv": _copy_build_argv(sb["repo_dir"] / "src", tmp_path / "unused_out_mitnc"),
                "oracle_root": str(sb["oracle_root"]),
                "contract": {"target_ac_ids": ["AC-CALC-001"], "public_schema": {}},
                "oracle_manifest": sb["oracle_manifest"],
                "suite_dir": str(sb["suite_dir"]),
                "suite_argv": sb["suite_argv"],
                "vault_root": str(sb["vault_dir"]),
                "privacy_tier": "cloud-ok",
                "review_attestation": {
                    "author_family": "gpt",
                    "reviewer_family": prohibited_provider,
                    "reviewer_model": prohibited_model,
                    "verdict": "APPROVED",
                },
            },
            "UNSUPPORTED_PROVIDER_MITNC",
        ),
    ]

    with McpStdioClient(coco_home, env, framing="ndjson") as client:
        client.handshake()

        for op, payload, expected_code in error_cases:
            rc, cli_data, _ = _run_cli(op, coco_home, env, payload)
            assert rc != 0, f"CLI {op} unexpectedly exited 0 for {expected_code}: {cli_data}"
            assert cli_data.get("ok") is False
            assert cli_data.get("operation") == op
            assert cli_data.get("error_code") == expected_code, (
                f"CLI {op}: expected {expected_code}, got {cli_data}"
            )
            assert isinstance(cli_data.get("message"), str) and cli_data["message"]
            assert isinstance(cli_data.get("details"), dict)

            is_error, mcp_data, _ = client.call_tool(op, payload)
            assert is_error is True, f"MCP {op} unexpectedly set isError=False for {expected_code}: {mcp_data}"
            assert mcp_data.get("ok") is False
            assert mcp_data.get("error_code") == expected_code, (
                f"MCP {op}: expected {expected_code}, got {mcp_data}"
            )
            assert isinstance(mcp_data.get("message"), str) and mcp_data["message"]
            assert isinstance(mcp_data.get("details"), dict)
            assert cli_data["error_code"] == mcp_data["error_code"]

    _assert_no_lazy_or_legacy_private_vault(sb["fake_home"])


# ---------------------------------------------------------------------------
# 4. Non-Seatbelt 8-Operation Full Parity (always runs, even in nested sandbox)
# ---------------------------------------------------------------------------


def test_cli_and_mcp_8_ops_non_seatbelt_full_parity(
    tmp_path: Path, readonly_cleanup: list[Path]
) -> None:
    """Verify exact CLI <-> MCP parity for doctor, project.init, contract.freeze,
    wave.dispatch, attempt.seal, approval.verify, checkpoint.sync, and recovery.resume.
    """
    cli_sb = _seed_parity_sandbox(tmp_path / "cli_sb", project_slug="parity-app")
    mcp_sb = _seed_parity_sandbox(tmp_path / "mcp_sb", project_slug="parity-app")

    with McpStdioClient(mcp_sb["coco_home"], mcp_sb["env"], framing="content_length") as mcp:
        mcp.handshake()

        # --- 1. doctor (M0 backward compatibility on CLI + parity with MCP) ---
        rc, cli_doc, _ = _run_cli(
            "doctor",
            cli_sb["coco_home"],
            cli_sb["env"],
            extra_args=["--check-mount", str(cli_sb["root"])],
        )
        assert rc == 0
        # Preserve 100% M0 backward compatibility on CLI output.
        assert cli_doc["schema_version"] == 1
        assert cli_doc["full_probes"] is False
        assert {"seatbelt_and_coalition", "secure_enclave", "rename_excl", "host_hooks"} == set(
            cli_doc["probes"]
        )
        assert isinstance(cli_doc.get("control_plane"), dict)

        is_err, mcp_doc_raw, _ = mcp.call_tool(
            "doctor", {"full_probes": False, "check_mount": [str(mcp_sb["root"])]}
        )
        assert is_err is False
        mcp_doc = _unwrap_doctor_report(mcp_doc_raw)
        assert mcp_doc["schema_version"] == cli_doc["schema_version"]
        assert mcp_doc["full_probes"] is False
        assert set(mcp_doc["probes"]) == set(cli_doc["probes"])
        assert isinstance(mcp_doc.get("control_plane"), dict)
        for key in ("workernel_version", "platform", "python_version", "macos_version"):
            assert cli_doc["platform"][key] == mcp_doc["platform"][key]

        cli_matrix = _extract_admission_matrix(cli_doc)
        mcp_matrix = _extract_admission_matrix(mcp_doc)
        assert set(cli_matrix) == set(mcp_matrix)
        for host in cli_matrix:
            assert cli_matrix[host]["native_tamed_admitted"] is False
            assert mcp_matrix[host]["native_tamed_admitted"] is False
            assert cli_matrix[host].get("track_a_mode", cli_matrix[host].get("track_a")) == "workernel_managed"
            assert mcp_matrix[host].get("track_a_mode", mcp_matrix[host].get("track_a")) == "workernel_managed"

        # --- 2. project.init ---
        def _init_args(sb: dict[str, Any]) -> dict[str, Any]:
            return {
                "project_slug": sb["project_slug"],
                "repo_root": str(sb["repo_dir"]),
                "privacy_tier": "cloud-ok",
                "cloud_vault_path": str(sb["vault_dir"]),
                "local_private_vault_path": None,
                "repo_privacy_tier": "cloud-ok",
                "vault_privacy_tier": "cloud-ok",
                "remote_url": str(sb["remote_git"]),
            }

        rc, cli_init, _ = _run_cli("project.init", cli_sb["coco_home"], cli_sb["env"], _init_args(cli_sb))
        is_err, mcp_init, _ = mcp.call_tool("project.init", _init_args(mcp_sb))
        assert rc == 0 and is_err is False
        for env_resp, sb in ((cli_init, cli_sb), (mcp_init, mcp_sb)):
            assert env_resp["ok"] is True
            assert env_resp["operation"] == "project.init"
            res = env_resp["result"]
            assert res["project_slug"] == sb["project_slug"]
            assert res["privacy_tier"] == "cloud-ok"
            assert Path(res["coco_home"]).resolve() == sb["coco_home"].resolve()
            assert Path(res["bare_repo"]).is_dir()
            assert Path(res["vault_root"]).resolve() == sb["vault_dir"].resolve()

        # --- 3. contract.freeze (CLI uses --payload-file to verify file-based input too!) ---
        rc, cli_cf, _ = _run_cli(
            "contract.freeze",
            cli_sb["coco_home"],
            cli_sb["env"],
            _contract_payload(cli_sb),
            use_payload_file=cli_sb["root"] / "contract_payload.json",
        )
        is_err, mcp_cf, _ = mcp.call_tool("contract.freeze", _contract_payload(mcp_sb))
        assert rc == 0 and is_err is False
        assert cli_cf["ok"] is True and cli_cf["operation"] == "contract.freeze"
        assert mcp_cf["ok"] is True and mcp_cf["operation"] == "contract.freeze"
        # Identical specs & public tests MUST yield bit-for-bit identical frozen contracts!
        assert cli_cf["result"] == mcp_cf["result"]
        contract_oid = cli_cf["result"]["contract_oid"]
        assert len(contract_oid) == 64

        # --- 4. wave.dispatch ---
        wave_args = {
            "project_slug": "parity-app",
            "contract_oid": contract_oid,
            "requested_mode": "native_tamed",
            "host_evidence": _host_evidence_track_a_upgrade(),
            "tracks": ["test", "business", "cicd"],
            "tasks": [
                {"task_id": "T-A", "track": "test", "attempt_id": "att-a-1"},
                {"task_id": "T-B", "track": "business", "attempt_id": "att-b-1"},
                {"task_id": "T-C", "track": "cicd", "attempt_id": "att-c-1"},
            ],
            "lease_ttl_s": 60,
            "hard_deadline_s": 300,
        }
        rc, cli_wave, _ = _run_cli("wave.dispatch", cli_sb["coco_home"], cli_sb["env"], wave_args)
        is_err, mcp_wave, _ = mcp.call_tool("wave.dispatch", wave_args)
        assert rc == 0 and is_err is False
        for resp in (cli_wave, mcp_wave):
            assert resp["ok"] is True and resp["operation"] == "wave.dispatch"
            eff = resp["result"]["wave"]["effective_modes"]
            assert eff["test"] == "workernel_managed", "Track-A must auto-upgrade to workernel_managed"
            assert eff["business"] == "native_tamed"
            assert eff["cicd"] == "native_tamed"
            assert len(resp["result"]["attempts"]) == 3
            assert {a["attempt_id"] for a in resp["result"]["attempts"]} == {
                "att-a-1",
                "att-b-1",
                "att-c-1",
            }
            assert all(a["status"] == "ACTIVE" for a in resp["result"]["attempts"])

        assert cli_wave["result"]["wave"]["effective_modes"] == mcp_wave["result"]["wave"]["effective_modes"]

        # --- 5. attempt.seal ---
        sealed_commits: dict[str, str] = {}
        for label, sb, init_res in (
            ("cli", cli_sb, cli_init["result"]),
            ("mcp", mcp_sb, mcp_init["result"]),
        ):
            ws = project_workspace(
                Path(init_res["bare_repo"]),
                sb["base_commit"],
                sb["root"] / "box_b1",
                "business",
            )
            _write_executable_script(ws / "src" / "calc.py", _honest_calc_body())
            seal_args = {
                "attempt_id": "att-b-1",
                "project_slug": sb["project_slug"],
                "base_commit": sb["base_commit"],
                "workspace_dir": str(ws),
                "owned_paths": ["src"],
                "message": "Parity business commit",
            }
            if label == "cli":
                rc, resp, _ = _run_cli("attempt.seal", sb["coco_home"], sb["env"], seal_args)
                assert rc == 0
            else:
                is_err, resp, _ = mcp.call_tool("attempt.seal", seal_args)
                assert is_err is False
            assert resp["ok"] is True and resp["operation"] == "attempt.seal"
            assert resp["result"]["attempt_id"] == "att-b-1"
            assert resp["result"]["status"] == "HARVESTED"
            commit_oid = resp["result"]["commit_oid"]
            assert len(commit_oid) == 40 and commit_oid != sb["base_commit"]
            sealed_commits[label] = commit_oid

        # --- 7. approval.verify (seed deterministic EV-pub into both vaults) ---
        artifact_sha = hashlib.sha256(b"parity-artifact-bytes").hexdigest()
        signer = LocalSoftwareTestSigner()
        try:
            pub_pem = tmp_path / "parity_pub.pem"
            shutil.copyfile(signer.pubkey_pem_path, pub_pem)

            ev_shas: dict[str, str] = {}
            ap_shas: dict[str, str] = {}
            for label, sb in (("cli", cli_sb), ("mcp", mcp_sb)):
                c_oid = sealed_commits[label]
                ledger = VaultLedger(sb["vault_dir"], sb["project_slug"], privacy_tier="cloud-ok")
                ev = mint_public_evidence(
                    sb["project_slug"],
                    c_oid,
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
                ev_shas[label] = ev_sha

                ap_obj = sign_approval_receipt(
                    signer,
                    action="approve_candidate",
                    project_slug=sb["project_slug"],
                    candidate_oid=c_oid,
                    public_evidence_sha256=ev_sha,
                )
                ap_args = {
                    "approval": ap_obj,
                    "pubkey_pem_path": str(pub_pem),
                    "vault_root": str(sb["vault_dir"]),
                    "project_slug": sb["project_slug"],
                    "privacy_tier": "cloud-ok",
                    "expected_candidate_oid": c_oid,
                    "expected_public_evidence_sha256": ev_sha,
                    "expected_action": "approve_candidate",
                    "publish": True,
                }
                if label == "cli":
                    rc, resp, _ = _run_cli("approval.verify", sb["coco_home"], sb["env"], ap_args)
                    assert rc == 0
                else:
                    is_err, resp, _ = mcp.call_tool("approval.verify", ap_args)
                    assert is_err is False
                assert resp["ok"] is True and resp["operation"] == "approval.verify"
                r = resp["result"]
                assert r["verified"] is True
                assert r["signer_tier"] == "software_test_key"
                assert r["candidate_oid"] == c_oid
                assert r["public_evidence_sha256"] == ev_sha
                ap_path = Path(r["approval_path"])
                assert ap_path.is_file()
                ap_shas[label] = hashlib.sha256(ap_path.read_bytes()).hexdigest()
        finally:
            signer.close()

        # --- 8. checkpoint.sync ---
        sync_results: dict[str, dict[str, Any]] = {}
        for label, sb, wave_resp in (("cli", cli_sb, cli_wave), ("mcp", mcp_sb, mcp_wave)):
            wt = sb["root"] / "ctx_worktree"
            wt.mkdir()
            sync_args = {
                "project_slug": sb["project_slug"],
                "repo_dir": str(sb["repo_dir"]),
                "remote_url": str(sb["remote_git"]),
                "machine_id": f"parity-host-{label}",
                "vault_root": str(sb["vault_dir"]),
                "privacy_tier": "cloud-ok",
                "expected_lease_oid": None,
                "lease_epoch": 1,
                "checkpoint": {
                    "checkpoint_id": "CP-001",
                    "wave_id": wave_resp["result"]["wave"]["wave_id"],
                    "candidate_oid": sealed_commits[label],
                    "public_evidence_sha256": ev_shas[label],
                    "approval_sha256": ap_shas[label],
                    "git_branch": "main",
                    "git_commit": sealed_commits[label],
                    "last_device": f"parity-host-{label}",
                    "last_harness": "workernel",
                    "status": "verified",
                    "summary": "Parity checkpoint verified.",
                    "next_step": "merge-and-close",
                },
                "worktree_dir": str(wt),
            }
            if label == "cli":
                rc, resp, _ = _run_cli("checkpoint.sync", sb["coco_home"], sb["env"], sync_args)
                assert rc == 0
            else:
                is_err, resp, _ = mcp.call_tool("checkpoint.sync", sync_args)
                assert is_err is False
            assert resp["ok"] is True and resp["operation"] == "checkpoint.sync"
            r = resp["result"]
            cp_path = Path(r["checkpoint_path"])
            cur_path = Path(r["current_md_path"])
            ctx_dir = Path(r["coco_context_dir"])
            readonly_cleanup.append(ctx_dir)
            assert cp_path.is_file()
            assert cur_path.is_file()
            assert ctx_dir.is_dir()
            assert (stat.S_IMODE(ctx_dir.stat().st_mode) & 0o222) == 0
            assert hashlib.sha256(cp_path.read_bytes()).hexdigest() == r["checkpoint_sha256"]
            assert isinstance(r["lease"], dict)
            sync_results[label] = r

        # --- 9. recovery.resume (with corrupted CURRENT.md + tampered CP-*.json error parity) ---
        for label, sb in (("cli", cli_sb), ("mcp", mcp_sb)):
            # Corrupt mutable CURRENT.md -> MUST NOT block machine recovery.
            cur_path = Path(sync_results[label]["current_md_path"])
            cur_path.write_text("<<<<<<< CONFLICT\nBROKEN\n=======\nSTALE\n>>>>>>>\n", encoding="utf-8")

            resume_args = {
                "project_slug": sb["project_slug"],
                "repo_dir": str(sb["repo_dir"]),
                "remote_url": str(sb["remote_git"]),
                "machine_id": f"parity-recovery-{label}",
                "vault_root": str(sb["vault_dir"]),
                "privacy_tier": "cloud-ok",
            }
            if label == "cli":
                rc, resp, _ = _run_cli("recovery.resume", sb["coco_home"], sb["env"], resume_args)
                assert rc == 0
            else:
                is_err, resp, _ = mcp.call_tool("recovery.resume", resume_args)
                assert is_err is False
            assert resp["ok"] is True and resp["operation"] == "recovery.resume"
            r = resp["result"]
            assert "orphaned_rooms_reaped" in r
            assert r["live_tasks"] == 0
            assert r["resumable"] is True
            assert r["next_step"] == "merge-and-close"
            assert r["remote_lease"]["checkpoint_sha256"] == sync_results[label]["checkpoint_sha256"]
            assert r["checkpoint"]["checkpoint_id"] == "CP-001"
            assert r["checkpoint"]["candidate_oid"] == sealed_commits[label]
            assert r["checkpoint"]["public_evidence_sha256"] == ev_shas[label]
            assert r["checkpoint"]["approval_sha256"] == ap_shas[label]

            # Tampering 1 byte of CP-001.json -> CORRUPT_HASH_MISMATCH on BOTH CLI and MCP.
            cp_path = Path(sync_results[label]["checkpoint_path"])
            orig = cp_path.read_bytes()
            cp_path.write_bytes(orig + b" ")
            try:
                if label == "cli":
                    rc_bad, err_resp, _ = _run_cli(
                        "recovery.resume", sb["coco_home"], sb["env"], resume_args
                    )
                    assert rc_bad != 0
                else:
                    is_err_bad, err_resp, _ = mcp.call_tool("recovery.resume", resume_args)
                    assert is_err_bad is True
                assert err_resp["ok"] is False
                assert err_resp["error_code"] == "CORRUPT_HASH_MISMATCH"
            finally:
                cp_path.write_bytes(orig)

    _assert_no_lazy_or_legacy_private_vault(cli_sb["fake_home"])
    _assert_no_lazy_or_legacy_private_vault(mcp_sb["fake_home"])


# ---------------------------------------------------------------------------
# 5. Full 9-Operation Parity including Seatbelt Box-1/2A/2B candidate.verify
# ---------------------------------------------------------------------------


def test_cli_and_mcp_candidate_verify_and_full_9_ops_parity(
    tmp_path: Path, readonly_cleanup: list[Path]
) -> None:
    """Verify exact CLI <-> MCP parity on op 6 (`candidate.verify`) for BOTH
    Box-2A cheater FAIL (closed 4-tuple feedback, 0 holdout leak) and Box-1/2A/2B
    PASS (immutable EV-pub minting), chained into approval -> checkpoint -> resume.
    """
    _seatbelt_probe_or_skip(tmp_path)

    cli_sb = _seed_parity_sandbox(tmp_path / "full9_cli", project_slug="full9-app")
    mcp_sb = _seed_parity_sandbox(tmp_path / "full9_mcp", project_slug="full9-app")

    with McpStdioClient(mcp_sb["coco_home"], mcp_sb["env"], framing="ndjson") as mcp:
        mcp.handshake()

        contracts: dict[str, dict[str, Any]] = {}
        init_results: dict[str, dict[str, Any]] = {}

        for label, sb in (("cli", cli_sb), ("mcp", mcp_sb)):
            init_args = {
                "project_slug": sb["project_slug"],
                "repo_root": str(sb["repo_dir"]),
                "privacy_tier": "cloud-ok",
                "cloud_vault_path": str(sb["vault_dir"]),
                "local_private_vault_path": None,
                "repo_privacy_tier": "cloud-ok",
                "vault_privacy_tier": "cloud-ok",
                "remote_url": str(sb["remote_git"]),
            }
            if label == "cli":
                rc, r_init, _ = _run_cli("project.init", sb["coco_home"], sb["env"], init_args)
                assert rc == 0
                rc, r_cf, _ = _run_cli("contract.freeze", sb["coco_home"], sb["env"], _contract_payload(sb))
                assert rc == 0
            else:
                is_err, r_init, _ = mcp.call_tool("project.init", init_args)
                assert is_err is False
                is_err, r_cf, _ = mcp.call_tool("contract.freeze", _contract_payload(sb))
                assert is_err is False
            init_results[label] = r_init["result"]
            contracts[label] = r_cf["result"]

        assert contracts["cli"] == contracts["mcp"]

        # Attempt-01: Cheating SUT (passes public 1+2==3, fails holdout oracles).
        fail_results: dict[str, dict[str, Any]] = {}
        for label, sb in (("cli", cli_sb), ("mcp", mcp_sb)):
            wave_args = {
                "project_slug": sb["project_slug"],
                "contract_oid": contracts[label]["contract_oid"],
                "requested_mode": "native_tamed",
                "host_evidence": _host_evidence_track_a_upgrade(),
                "tracks": ["test", "business", "cicd"],
                "tasks": [
                    {"task_id": "T-A", "track": "test", "attempt_id": "att-a-1"},
                    {"task_id": "T-B", "track": "business", "attempt_id": "att-b-1"},
                    {"task_id": "T-C", "track": "cicd", "attempt_id": "att-c-1"},
                ],
                "lease_ttl_s": 60,
                "hard_deadline_s": 300,
            }
            ws1 = project_workspace(
                Path(init_results[label]["bare_repo"]),
                sb["base_commit"],
                sb["root"] / "box_cheat",
                "business",
            )
            _write_executable_script(ws1 / "src" / "calc.py", _cheating_calc_body())

            seal_args = {
                "attempt_id": "att-b-1",
                "project_slug": sb["project_slug"],
                "base_commit": sb["base_commit"],
                "workspace_dir": str(ws1),
                "owned_paths": ["src"],
                "message": "Attempt-01 cheater",
            }
            out_dir_1 = sb["root"] / "out_cheat"
            if label == "cli":
                rc, _, _ = _run_cli("wave.dispatch", sb["coco_home"], sb["env"], wave_args)
                assert rc == 0
                rc, seal1, _ = _run_cli("attempt.seal", sb["coco_home"], sb["env"], seal_args)
                assert rc == 0
            else:
                is_err, _, _ = mcp.call_tool("wave.dispatch", wave_args)
                assert is_err is False
                is_err, seal1, _ = mcp.call_tool("attempt.seal", seal_args)
                assert is_err is False

            verify_args_1 = {
                "project_slug": sb["project_slug"],
                "candidate_oid": seal1["result"]["commit_oid"],
                "source_dir": str(ws1 / "src"),
                "out_dir": str(out_dir_1),
                "build_argv": _copy_build_argv(ws1 / "src", out_dir_1),
                "oracle_root": str(sb["oracle_root"]),
                "contract": contracts[label],
                "oracle_manifest": sb["oracle_manifest"],
                "suite_dir": str(sb["suite_dir"]),
                "suite_argv": sb["suite_argv"],
                "vault_root": str(sb["vault_dir"]),
                "privacy_tier": "cloud-ok",
                "review_attestation": {
                    "author_family": "gpt",
                    "reviewer_family": "gemini",
                    "reviewer_model": "gemini-4-neon-high",
                    "verdict": "APPROVED",
                },
            }
            if label == "cli":
                rc, v1, _ = _run_cli("candidate.verify", sb["coco_home"], sb["env"], verify_args_1)
                assert rc == 0
            else:
                is_err, v1, _ = mcp.call_tool("candidate.verify", verify_args_1)
                assert is_err is False

            assert v1["ok"] is True and v1["operation"] == "candidate.verify"
            r1 = v1["result"]
            assert r1["verdict"] == "FAIL"
            assert r1["public_evidence_path"] is None
            assert len(r1["sanitized_feedback"]) == 2
            for item in r1["sanitized_feedback"]:
                assert set(item.keys()) == CLOSED_FEEDBACK_KEYS
                assert item["public_symbol"] == "calc.add"
                assert item["failure_code"] == "ORACLE_ASSERTION_FAILED"
                assert item["template_id"] == "ORACLE_ASSERTION_FAILED"
            assert {item["violated_ac_id"] for item in r1["sanitized_feedback"]} == {
                "AC-CALC-001",
                "AC-CALC-002",
            }
            serialized_v1 = json.dumps(v1)
            assert sb["canary"] not in serialized_v1
            assert "-999999" not in serialized_v1
            fail_results[label] = r1

        assert fail_results["cli"]["artifact_sha256"] == fail_results["mcp"]["artifact_sha256"]
        assert fail_results["cli"]["sanitized_feedback"] == fail_results["mcp"]["sanitized_feedback"]

        # Attempt-02: Honest rework -> PASS -> EV-pub minted -> approval -> checkpoint -> resume.
        pass_results: dict[str, dict[str, Any]] = {}
        signer = LocalSoftwareTestSigner()
        try:
            pub_pem = tmp_path / "full9_pub.pem"
            shutil.copyfile(signer.pubkey_pem_path, pub_pem)

            for label, sb in (("cli", cli_sb), ("mcp", mcp_sb)):
                wave2_args = {
                    "project_slug": sb["project_slug"],
                    "contract_oid": contracts[label]["contract_oid"],
                    "requested_mode": "native_tamed",
                    "host_evidence": _host_evidence_track_a_upgrade(),
                    "tracks": ["business"],
                    "tasks": [{"task_id": "T-B", "track": "business", "attempt_id": "att-b-2"}],
                    "lease_ttl_s": 60,
                    "hard_deadline_s": 300,
                }
                ws2 = project_workspace(
                    Path(init_results[label]["bare_repo"]),
                    sb["base_commit"],
                    sb["root"] / "box_honest",
                    "business",
                )
                _write_executable_script(ws2 / "src" / "calc.py", _honest_calc_body())
                seal2_args = {
                    "attempt_id": "att-b-2",
                    "project_slug": sb["project_slug"],
                    "base_commit": sb["base_commit"],
                    "workspace_dir": str(ws2),
                    "owned_paths": ["src"],
                    "message": "Attempt-02 honest implementation",
                }
                out_dir_2 = sb["root"] / "out_honest"

                if label == "cli":
                    rc, w2, _ = _run_cli("wave.dispatch", sb["coco_home"], sb["env"], wave2_args)
                    assert rc == 0
                    rc, seal2, _ = _run_cli("attempt.seal", sb["coco_home"], sb["env"], seal2_args)
                    assert rc == 0
                else:
                    is_err, w2, _ = mcp.call_tool("wave.dispatch", wave2_args)
                    assert is_err is False
                    is_err, seal2, _ = mcp.call_tool("attempt.seal", seal2_args)
                    assert is_err is False

                c_oid_2 = seal2["result"]["commit_oid"]
                verify_args_2 = {
                    "project_slug": sb["project_slug"],
                    "candidate_oid": c_oid_2,
                    "source_dir": str(ws2 / "src"),
                    "out_dir": str(out_dir_2),
                    "build_argv": _copy_build_argv(ws2 / "src", out_dir_2),
                    "oracle_root": str(sb["oracle_root"]),
                    "contract": contracts[label],
                    "oracle_manifest": sb["oracle_manifest"],
                    "suite_dir": str(sb["suite_dir"]),
                    "suite_argv": sb["suite_argv"],
                    "vault_root": str(sb["vault_dir"]),
                    "privacy_tier": "cloud-ok",
                    "review_attestation": {
                        "author_family": "gpt",
                        "reviewer_family": "gemini",
                        "reviewer_model": "gemini-4-neon-high",
                        "verdict": "APPROVED",
                    },
                }
                if label == "cli":
                    rc, v2, _ = _run_cli("candidate.verify", sb["coco_home"], sb["env"], verify_args_2)
                    assert rc == 0
                else:
                    is_err, v2, _ = mcp.call_tool("candidate.verify", verify_args_2)
                    assert is_err is False

                assert v2["ok"] is True and v2["operation"] == "candidate.verify"
                r2 = v2["result"]
                assert r2["verdict"] == "PASS"
                assert r2["sanitized_feedback"] == []
                ev_path = Path(r2["public_evidence_path"])
                assert ev_path.is_file()
                assert hashlib.sha256(ev_path.read_bytes()).hexdigest() == r2["public_evidence_sha256"]
                assert sb["canary"] not in json.dumps(r2)
                pass_results[label] = r2

                # Chain through approval.verify -> checkpoint.sync -> recovery.resume.
                ap_obj = sign_approval_receipt(
                    signer,
                    action="approve_candidate",
                    project_slug=sb["project_slug"],
                    candidate_oid=c_oid_2,
                    public_evidence_sha256=r2["public_evidence_sha256"],
                )
                ap_args = {
                    "approval": ap_obj,
                    "pubkey_pem_path": str(pub_pem),
                    "vault_root": str(sb["vault_dir"]),
                    "project_slug": sb["project_slug"],
                    "privacy_tier": "cloud-ok",
                    "expected_candidate_oid": c_oid_2,
                    "expected_public_evidence_sha256": r2["public_evidence_sha256"],
                    "expected_action": "approve_candidate",
                    "publish": True,
                }
                wt = sb["root"] / "wt_full9"
                wt.mkdir()
                if label == "cli":
                    rc, ap_resp, _ = _run_cli("approval.verify", sb["coco_home"], sb["env"], ap_args)
                    assert rc == 0
                else:
                    is_err, ap_resp, _ = mcp.call_tool("approval.verify", ap_args)
                    assert is_err is False
                ap_sha = hashlib.sha256(Path(ap_resp["result"]["approval_path"]).read_bytes()).hexdigest()

                sync_args = {
                    "project_slug": sb["project_slug"],
                    "repo_dir": str(sb["repo_dir"]),
                    "remote_url": str(sb["remote_git"]),
                    "machine_id": f"full9-host-{label}",
                    "vault_root": str(sb["vault_dir"]),
                    "privacy_tier": "cloud-ok",
                    "expected_lease_oid": None,
                    "lease_epoch": 1,
                    "checkpoint": {
                        "checkpoint_id": "CP-001",
                        "wave_id": w2["result"]["wave"]["wave_id"],
                        "candidate_oid": c_oid_2,
                        "public_evidence_sha256": r2["public_evidence_sha256"],
                        "approval_sha256": ap_sha,
                        "git_branch": "main",
                        "git_commit": c_oid_2,
                        "last_device": f"full9-host-{label}",
                        "last_harness": "workernel",
                        "status": "verified",
                        "summary": "Full 9-op parity verified.",
                        "next_step": "ship-release",
                    },
                    "worktree_dir": str(wt),
                }
                resume_args = {
                    "project_slug": sb["project_slug"],
                    "repo_dir": str(sb["repo_dir"]),
                    "remote_url": str(sb["remote_git"]),
                    "machine_id": f"full9-resume-{label}",
                    "vault_root": str(sb["vault_dir"]),
                    "privacy_tier": "cloud-ok",
                }
                if label == "cli":
                    rc, sync_resp, _ = _run_cli("checkpoint.sync", sb["coco_home"], sb["env"], sync_args)
                    assert rc == 0
                    readonly_cleanup.append(Path(sync_resp["result"]["coco_context_dir"]))
                    rc, res_resp, _ = _run_cli("recovery.resume", sb["coco_home"], sb["env"], resume_args)
                    assert rc == 0
                else:
                    is_err, sync_resp, _ = mcp.call_tool("checkpoint.sync", sync_args)
                    assert is_err is False
                    readonly_cleanup.append(Path(sync_resp["result"]["coco_context_dir"]))
                    is_err, res_resp, _ = mcp.call_tool("recovery.resume", resume_args)
                    assert is_err is False
                assert res_resp["result"]["resumable"] is True
                assert res_resp["result"]["live_tasks"] == 0
                assert res_resp["result"]["next_step"] == "ship-release"
                assert res_resp["result"]["checkpoint"]["public_evidence_sha256"] == r2["public_evidence_sha256"]
        finally:
            signer.close()

        assert pass_results["cli"]["artifact_sha256"] == pass_results["mcp"]["artifact_sha256"]
        assert pass_results["cli"]["verdict"] == pass_results["mcp"]["verdict"] == "PASS"

    _assert_no_lazy_or_legacy_private_vault(cli_sb["fake_home"])
    _assert_no_lazy_or_legacy_private_vault(mcp_sb["fake_home"])


# ---------------------------------------------------------------------------
# 6. MITNC-1.0 Zero Prohibited-Provider Audit (interfaces/ + CLI + MCP schemas)
# ---------------------------------------------------------------------------


def test_mitnc_zero_prohibited_provider_audit_interfaces_and_mcp_schemas(tmp_path: Path) -> None:
    interfaces_dir = REPO_ROOT / "workernel" / "interfaces"
    files = [
        p
        for p in interfaces_dir.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"
    ]
    assert files, "Expected Python modules under workernel/interfaces/"

    for file_path in files:
        rel = file_path.relative_to(REPO_ROOT).as_posix()
        text = file_path.read_text(encoding="utf-8")
        for marker in _PROHIBITED_MARKERS:
            assert marker not in rel.lower(), f"MITNC-1.0 violation in path: {rel}"
            assert marker not in text.lower(), f"MITNC-1.0 violation in source file: {rel}"

    fake_home = tmp_path / "mitnc_home"
    coco_home = tmp_path / "mitnc_coco"
    fake_home.mkdir()
    coco_home.mkdir()
    env = _isolated_env(fake_home, coco_home)

    help_proc = subprocess.run(
        [sys.executable, "-m", "workernel.interfaces.cli", "--help"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    for marker in _PROHIBITED_MARKERS:
        assert marker not in help_proc.stdout.lower(), "MITNC-1.0 violation in CLI --help"

    with McpStdioClient(coco_home, env, framing="ndjson") as client:
        init_res = client.handshake()
        list_res = client.request("tools/list", {})["result"]

    dumped = json.dumps({"initialize": init_res, "tools_list": list_res}, ensure_ascii=False).lower()
    for marker in _PROHIBITED_MARKERS:
        assert marker not in dumped, "MITNC-1.0 violation in MCP initialize or tools/list schemas"

    _assert_no_lazy_or_legacy_private_vault(fake_home)


@pytest.mark.parametrize("framed", [False, True])
def test_mcp_invalid_json_and_header_order_remain_live(tmp_path, framed):
    env = _isolated_env(tmp_path, tmp_path / "coco")
    with McpStdioClient(tmp_path / "coco", env) as client:
        def send(raw):
            frame = (b"Content-Type: application/json\r\nContent-Length: " +
                     str(len(raw)).encode() + b"\r\n\r\n" + raw) if framed else raw + b"\n"
            client.proc.stdin.write(frame)
            client.proc.stdin.flush()
            return client._read_message()

        ping = b'{"jsonrpc":"2.0","id":1,"method":"ping"}'
        assert send(ping)["result"] == {}
        for raw in (b'{"x":NaN}', b'{"x":Infinity}', b'{"x":-Infinity}',
                    b'{"jsonrpc":"2.0","id":"\\ud800","method":"ping"}'):
            assert send(raw)["error"]["code"] == -32700
            assert send(ping)["result"] == {}
        assert send(b"[" * 2000 + b"0" + b"]" * 2000)["error"]["code"] in {-32700, -32600}
        assert send(ping)["result"] == {}


@pytest.mark.parametrize("headers", [
    b"Content-Length: +1\r\n\r\n",
    b"Content-Length: 16777217\r\n\r\n",
    b"Content-Length: 0\r\nContent-Length: 0\r\n\r\n",
    b"Content-Type: json\r\nmalformed\r\n\r\n",
    b"Content-Type: json\r\n\r\n",
    b"X: y\r\n" * 32 + b"Content-Length: 0\r\n\r\n",
    b"X: " + b"a" * 16384 + b"\r\nContent-Length: 0\r\n\r\n",
])
def test_mcp_rejects_invalid_bounded_headers(headers):
    import io
    from workernel.interfaces.mcp_server import serve
    output = io.BytesIO()
    serve(None, io.BytesIO(headers), output)
    assert json.loads(output.getvalue().split(b"\r\n\r\n", 1)[1])["error"]["code"] == -32700


def test_mcp_write_handles_surrogate_and_broken_pipe():
    import io
    from workernel.interfaces.mcp_server import _write
    output = io.BytesIO()
    assert _write(output, {"result": "\ud800"}, False) is True
    assert json.loads(output.getvalue())["error"]["code"] == -32603

    class ClosedPeer:
        def write(self, data):
            raise BrokenPipeError

    assert _write(ClosedPeer(), {}, False) is False


@pytest.mark.parametrize("raw", ["NaN", "Infinity", "-Infinity", "[" * 2000 + "0" + "]" * 2000])
@pytest.mark.parametrize("from_file", [False, True])
def test_cli_rejects_nonstandard_and_deep_payload(tmp_path, raw, from_file):
    args = [f"--payload={raw}"]
    if from_file:
        payload = tmp_path / "payload.json"
        payload.write_text(raw)
        args = ["--payload-file", str(payload)]
    result = subprocess.run([sys.executable, "-m", "workernel.interfaces.cli", "wave.dispatch", *args],
                            cwd=REPO_ROOT, capture_output=True, text=True,
                            env=_isolated_env(tmp_path, tmp_path / "coco"), timeout=10)
    assert result.returncode == 1
    assert json.loads(result.stdout)["error_code"] == "INVALID_PAYLOAD"
    assert "Traceback" not in result.stderr


def test_candidate_source_binding_and_explicit_review(tmp_path, monkeypatch):
    from workernel.interfaces import service as module
    sb = _seed_parity_sandbox(tmp_path)
    service = module.WorKernelService(sb["coco_home"])
    initialized = service.project_init(project_slug=sb["project_slug"], privacy_tier="cloud-ok",
                                       cloud_vault_path=sb["vault_dir"], repo_root=sb["repo_dir"])
    source = project_workspace(initialized["bare_repo"], sb["base_commit"], tmp_path / "projected", "test")
    calls = []

    def build(*args, **kwargs):
        calls.append(args[0])
        return {"artifact_sha256": "a" * 64, "returncode": 1, "timed_out": False}

    monkeypatch.setattr(module, "run_box1_build", build)
    args = dict(project_slug=sb["project_slug"], candidate_oid=sb["base_commit"],
                source_dir=str(source), out_dir=str(tmp_path / "out"), build_argv=[],
                oracle_root=str(sb["oracle_root"]), contract={}, suite_dir=str(sb["suite_dir"]),
                suite_argv=[], vault_root=str(sb["vault_dir"]),
                review_attestation={"author_family": "gpt", "reviewer_family": "gemini",
                                    "reviewer_model": "gemini-4-neon-high", "verdict": "APPROVED"})
    for root in (source, source / "src"):
        assert service.call("candidate.verify", {**args, "source_dir": str(root)})["ok"] is True
    assert len(calls) == 2
    missing = {k: v for k, v in args["review_attestation"].items() if k != "verdict"}
    assert service.call("candidate.verify", {**args, "review_attestation": missing})["error_code"] == "PUBLIC_EVIDENCE_INVALID"
    assert service.call("candidate.verify", {**args, "candidate_oid": "f" * 40})["error_code"] == "CANDIDATE_NOT_FOUND"
    (source / "src/calc.py").write_text("tampered")
    assert service.call("candidate.verify", args)["error_code"] == "CANDIDATE_SOURCE_MISMATCH"
    assert len(calls) == 2


def test_checkpoint_repeat_fencing_and_cold_candidate(tmp_path, monkeypatch, readonly_cleanup):
    from workernel.interfaces.service import WorKernelService
    from workernel.runner.runner import ZeroOrphanRunner
    sb = _seed_parity_sandbox(tmp_path)
    service = WorKernelService(sb["coco_home"])
    service.project_init(project_slug=sb["project_slug"], privacy_tier="cloud-ok",
                         cloud_vault_path=sb["vault_dir"], repo_root=sb["repo_dir"])
    wt = tmp_path / "context"
    wt.mkdir()
    args = dict(project_slug=sb["project_slug"], repo_dir=str(sb["repo_dir"]),
                remote_url=str(sb["remote_git"]), machine_id="A", vault_root=str(sb["vault_dir"]),
                checkpoint={"checkpoint_id": "repeat", "candidate_oid": sb["base_commit"],
                            "updated": "2026-12-22T00:00:00Z"},
                lease_epoch=1, worktree_dir=str(wt))
    first = service.checkpoint_sync(**args)
    context = Path(first["coco_context_dir"])
    readonly_cleanup.append(context)
    def _stable_context(directory):
        out = {}
        for p in directory.iterdir():
            lines = [ln for ln in p.read_text(encoding="utf-8").splitlines() if not ln.startswith("updated: ")]
            out[p.name] = "\n".join(lines)
        return out

    before = _stable_context(context)
    second = service.checkpoint_sync(**args, expected_lease_oid=first["lease"]["oid"])
    assert second["coco_context_dir"] == str(context)
    assert _stable_context(context) == before
    assert stat.S_IMODE(context.stat().st_mode) == 0o555
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o444 for p in context.iterdir())
    cold_repo = tmp_path / "cold-repo"
    cold_repo.mkdir()
    _git(cold_repo, sb["env"], "init")
    cold = WorKernelService(tmp_path / "cold-home")
    resume = dict(project_slug=sb["project_slug"], repo_dir=str(cold_repo),
                  remote_url=str(sb["remote_git"]), machine_id="B", vault_root=str(sb["vault_dir"]))
    assert cold.recovery_resume(**resume)["candidate_recoverable"] is True
    assert _git(cold_repo, sb["env"], "show", f'{sb["base_commit"]}:src/calc.py') == (sb["repo_dir"] / "src/calc.py").read_text().strip()
    ref = f'refs/coco/candidates/{sb["project_slug"]}/{sb["base_commit"]}'
    _git(sb["remote_git"], sb["env"], "update-ref", "-d", ref)
    assert cold.call("recovery.resume", resume)["error_code"] == "CANDIDATE_NOT_RECOVERABLE"
    reaped = []
    monkeypatch.setattr(ZeroOrphanRunner, "recover_orphaned_rooms", lambda self: reaped.append(True) or [])
    # A different owner wins the lease; the stale owner must persist its loss.
    cold.checkpoint_sync(**{**args, "repo_dir": str(cold_repo), "machine_id": "B", "lease_epoch": 2,
                           "worktree_dir": None}, expected_lease_oid=second["lease"]["oid"])
    assert service.call("checkpoint.sync", {**args, "expected_lease_oid": second["lease"]["oid"]})["error_code"] == "FENCED_LOST_OWNERSHIP"
    assert reaped == [True]
    marker = sb["coco_home"] / "workernel/fenced" / f'{sb["project_slug"]}.json'
    assert json.loads(marker.read_text())["state"] == "FENCED_LOST_OWNERSHIP"
    fresh = WorKernelService(sb["coco_home"])
    wave = dict(project_slug=sb["project_slug"], contract_oid="c", requested_mode="workernel_managed",
                host_evidence={}, tracks=["business"], tasks=[])
    assert fresh.call("wave.dispatch", wave)["error_code"] == "FENCED_LOST_OWNERSHIP"
    assert fresh.call("checkpoint.sync", args)["error_code"] == "FENCED_LOST_OWNERSHIP"
    seal = dict(project_slug=sb["project_slug"], attempt_id="unused", base_commit=sb["base_commit"],
                workspace_dir=str(wt), owned_paths=[], message="unused")
    assert fresh.call("attempt.seal", seal)["error_code"] == "FENCED_LOST_OWNERSHIP"


def test_service_input_and_symlink_boundaries(tmp_path, monkeypatch, readonly_cleanup):
    from workernel.interfaces import service as module
    home = tmp_path / "home"
    service = module.WorKernelService(home)
    assert service.call("project.init", dict(project_slug="app", privacy_tier="cloud-ok",
                        cloud_vault_path=str(tmp_path / "vault"), repo_privacy_tier="LOCAL_ONLY"))["error_code"] == "PRIVACY_TIER_CONFLICT"
    assert not home.exists()
    assert service.call("wave.dispatch", dict(project_slug="../escape", contract_oid="c",
                        requested_mode="workernel_managed", host_evidence={}, tracks=["business"], tasks=[]))["error_code"] == "INVALID_PAYLOAD"
    assert not home.exists()
    args = dict(approval={}, pubkey_pem_path="unused", project_slug="app")
    for publish in ("false", 0, 1, None):
        assert service.call("approval.verify", {**args, "publish": publish})["error_code"] == "INVALID_PAYLOAD"
    receipt = tmp_path / "receipt.json"
    receipt.write_text("[]")
    assert service.call("approval.verify", {**args, "approval": str(receipt)})["error_code"] == "INVALID_PAYLOAD"
    linked = tmp_path / "linked.json"
    linked.symlink_to(receipt)
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    for path in (linked, fifo):
        assert service.call("approval.verify", {**args, "approval": str(path)})["error_code"] == "SYMLINK_NOT_ALLOWED"
    monkeypatch.setattr(module, "run_doctor", lambda **kwargs: {})
    home.mkdir()
    for name in ("workernel", "credentials"):
        (home / name).mkdir()
    (home / "config.json").symlink_to(receipt)
    assert service.doctor()["control_plane"]["status"] == "uninitialized"
    (home / "config.json").unlink()
    (home / "config.json").write_text("{}")
    assert service.doctor()["control_plane"]["status"] == "present"
    link_home = tmp_path / "link-home"
    link_home.symlink_to(home, target_is_directory=True)
    assert module.WorKernelService(link_home).doctor()["control_plane"]["status"] == "uninitialized"
    link_parent = tmp_path / "link-parent"
    link_parent.symlink_to(tmp_path, target_is_directory=True)
    assert module.WorKernelService(link_parent / "home").doctor()["control_plane"]["status"] == "uninitialized"
    ledger = VaultLedger(tmp_path / "vault", "app")
    wt = tmp_path / "wt"
    wt.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    context = wt / ".coco-context"
    context.symlink_to(target, target_is_directory=True)
    with pytest.raises(WorKernelError, match="symlink"):
        ledger.export_coco_context(wt)
    context.unlink()
    context.mkdir()
    (context / "link").symlink_to(receipt)
    readonly_cleanup.append(context)
    with pytest.raises(WorKernelError, match="regular files"):
        ledger.export_coco_context(wt)
    assert receipt.read_text() == "[]"


def test_mcp_header_limit_without_newline_does_not_wait(tmp_path):
    env = _isolated_env(tmp_path, tmp_path / "coco")
    with McpStdioClient(tmp_path / "coco", env) as client:
        client.proc.stdin.write(b"X: " + b"a" * 16384)
        client.proc.stdin.flush()
        assert client._read_message(timeout_s=5)["error"]["code"] == -32700
        assert client.proc.wait(timeout=5) == 0
