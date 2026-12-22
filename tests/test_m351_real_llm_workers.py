"""M3.5.1 Real-Binary Managed Worker Integration, Seatbelt Isolation & CONNECT Proxy Tests.

Zero `fake_bin` shims for live CLI tests: invokes the real host `codex` and `agy`
executables inside `wave.dispatch -> wave.wait -> attempt.seal` under macOS XNU
Coalition + Seatbelt fences, plus deterministic unit and red-team isolation tests.
"""

from __future__ import annotations

import base64
import json
import os
import select
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from workernel.cleanroom.proxy import AttemptLoopbackProxy
from workernel.fence.seatbelt import render_worker_profile
from workernel.interfaces.service import WorKernelService
from workernel.kernel.wave_coordinator import build_worker_argv
from workernel.probes.seatbelt_and_coalition import probe_seatbelt_nesting


REPO_ROOT = Path(__file__).resolve().parents[1]


def _git(cwd: Path, env: dict[str, str], *args: str) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
    )
    return proc.stdout.strip()


def _chmod_writable(root: Path) -> None:
    if not root.exists():
        return
    for dirpath, _, filenames in os.walk(root):
        dp = Path(dirpath)
        try:
            os.chmod(dp, 0o700)
        except OSError:
            pass
        for name in filenames:
            try:
                os.chmod(dp / name, 0o600)
            except OSError:
                pass


def _seed_vault(vault_root: Path, project_slug: str) -> None:
    files = {
        "AGENTS.md": "# Vault\n",
        "Dashboard.md": f"# Dashboard\n- [[20 - 🚀 Projects/{project_slug}/wiki/README]]\n",
        "10 - 🧠 Global/00-Index.md": "---\nsummary: Global index.\n---\n# Index\n",
        f"20 - 🚀 Projects/{project_slug}/AGENTS.md": (
            f"---\nsummary: {project_slug} rules.\nread_when:\n  - Opening {project_slug}\n---\n"
            f"- **隐私等级**：`cloud-ok`\n"
        ),
        f"20 - 🚀 Projects/{project_slug}/wiki/README.md": (
            f"---\nsummary: {project_slug} wiki.\n---\n# {project_slug}\n"
        ),
        f"20 - 🚀 Projects/{project_slug}/handoffs/CURRENT.md": (
            f"---\nproject: {project_slug}\nprivacy_tier: cloud-ok\nlast_device: mac\n"
            "last_harness: workernel\nupdated: 2026-12-22T00:00:00Z\ngit_branch: main\n"
            "git_commit: 0000000000000000000000000000000000000000\nstatus: ready\n---\n# Current\n"
        ),
    }
    for rel, content in files.items():
        p = vault_root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")


def _seed_workspace_repo(root: Path, slug: str) -> tuple[Path, Path, Path, str]:
    git_env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(root / "git-home"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "M351 Test",
        "GIT_AUTHOR_EMAIL": "m351@workernel.local",
        "GIT_COMMITTER_NAME": "M351 Test",
        "GIT_COMMITTER_EMAIL": "m351@workernel.local",
    }
    (root / "git-home").mkdir(exist_ok=True)
    remote_git = root / "remote.git"
    remote_git.mkdir()
    _git(remote_git, git_env, "init", "--bare")

    repo_dir = root / "repo"
    repo_dir.mkdir()
    _git(repo_dir, git_env, "init", "-b", "main")
    (repo_dir / "docs" / "specs").mkdir(parents=True)
    (repo_dir / "docs" / "specs" / "worker.md").write_text(
        "# Worker Spec\n\n## AC-REAL-001\n- Track-B updates `src/codex_target.txt`.\n"
        "## AC-REAL-002\n- Track-C updates `.github/agy_target.txt`.\n",
        encoding="utf-8",
    )
    (repo_dir / "src").mkdir()
    (repo_dir / "src" / "codex_target.txt").write_text("before-codex\n", encoding="utf-8")
    (repo_dir / ".github").mkdir()
    (repo_dir / ".github" / "agy_target.txt").write_text("before-agy\n", encoding="utf-8")
    (repo_dir / "tests" / "public").mkdir(parents=True)
    (repo_dir / "tests" / "public" / "test_smoke.py").write_text("assert True\n", encoding="utf-8")
    (repo_dir / "tests" / "holdout").mkdir(parents=True)
    (repo_dir / "tests" / "holdout" / "secret.py").write_text(
        "SECRET_CANARY = 'HOLDOUT_ONLY_351'\n", encoding="utf-8"
    )
    _git(repo_dir, git_env, "add", ".")
    _git(repo_dir, git_env, "commit", "-m", "seed m351 repo")
    _git(repo_dir, git_env, "remote", "add", "origin", str(remote_git))
    _git(repo_dir, git_env, "push", "-u", "origin", "main")
    base_commit = _git(repo_dir, git_env, "rev-parse", "HEAD")

    vault_dir = root / "vault"
    _seed_vault(vault_dir, slug)
    return repo_dir, vault_dir, remote_git, base_commit


def test_m351_build_worker_argv_real_cli_defaults() -> None:
    box = Path("/private/tmp/wk-box-1")
    ws = box / "workspace"

    c_argv = build_worker_argv(
        {"driver": "codex", "model": "gpt-6-astra", "reasoning_effort": "low", "prompt": "do it"},
        ws,
        box_dir=box,
    )
    assert c_argv[0:2] == ["codex", "exec"]
    assert "--skip-git-repo-check" in c_argv
    assert "--ephemeral" in c_argv
    assert "--dangerously-bypass-approvals-and-sandbox" in c_argv
    assert c_argv[c_argv.index("--cd") + 1] == str(ws)
    assert c_argv[c_argv.index("--model") + 1] == "gpt-6-astra"
    assert "model_reasoning_effort=low" in c_argv
    assert c_argv[-1] == "do it"

    a_argv = build_worker_argv(
        {"driver": "agy", "model": "gemini-4-hydrogen-low", "reasoning_effort": "low", "prompt": "do it"},
        ws,
        box_dir=box,
    )
    assert a_argv[0] == "agy"
    assert "--no-server" in a_argv
    assert "--dangerously-skip-permissions" in a_argv
    assert a_argv[a_argv.index("--log-file") + 1] == str(box / "tmp" / "agy.log")
    assert a_argv[a_argv.index("--model") + 1] == "gemini-4-hydrogen-low"
    assert a_argv[a_argv.index("--effort") + 1] == "low"
    assert a_argv[a_argv.index("--output-format") + 1] == "json"
    p_idx = a_argv.index("-p")
    assert p_idx == len(a_argv) - 2 and a_argv[p_idx + 1] == "do it"


def test_m351_proxy_allowlisted_connect_tunnel_unit() -> None:
    """Verify AttemptLoopbackProxy CONNECT remains 405 by default, and when
    allow_connect=True enforces auth (407), host/port allowlist (403), quota (429),
    and relays raw bidirectional bytes cleanly through an upstream CONNECT proxy.
    """
    # 1. Default allow_connect=False preserves M2 405 behavior.
    with AttemptLoopbackProxy(["api.openai.com"], "tok-1") as default_proxy:
        with socket.create_connection(("127.0.0.1", default_proxy.port), timeout=5) as s:
            s.sendall(
                b"CONNECT api.openai.com:443 HTTP/1.1\r\n"
                b"Host: api.openai.com:443\r\n"
                b"Authorization: Bearer tok-1\r\n\r\n"
            )
            assert s.recv(4096).startswith(b"HTTP/1.0 405")

    # 1b. Strict fail-closed validation on incompatible policies and non-bool flags.
    with pytest.raises(ValueError):
        AttemptLoopbackProxy(["chatgpt.com"], "tok-1", allow_connect=True, allowed_models=["gpt-6-astra"])
    with pytest.raises(ValueError):
        AttemptLoopbackProxy(["chatgpt.com"], "tok-1", allow_connect=True, allowed_path_prefixes=["/v1/"])
    with pytest.raises(ValueError):
        AttemptLoopbackProxy(["chatgpt.com"], "tok-1", allow_connect="false")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        AttemptLoopbackProxy(["chatgpt.com"], "tok-1", allow_connect=True, upstream_proxy_url="")

    # 2. Local echo upstream HTTP CONNECT proxy (zero external network needed for CI).
    class _UpstreamServer(ThreadingHTTPServer):
        def server_bind(self):
            socketserver.TCPServer.server_bind(self)
            self.server_name = "127.0.0.1"
            self.server_port = self.server_address[1]

    seen_targets: list[str] = []

    class _EchoConnectHandler(BaseHTTPRequestHandler):
        rbufsize = 0

        def log_message(self, *args):
            pass

        def do_CONNECT(self):
            seen_targets.append(self.path)
            self.connection.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            data = self.connection.recv(4096)
            if data:
                self.connection.sendall(b"ECHO:" + data)
            self.close_connection = True

    upstream = _UpstreamServer(("127.0.0.1", 0), _EchoConnectHandler)
    up_port = upstream.server_address[1]
    up_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    up_thread.start()
    try:
        token = "secret-attempt-tok"
        basic = base64.b64encode(f"workernel:{token}".encode("ascii")).decode("ascii")
        with AttemptLoopbackProxy(
            ["chatgpt.com"],
            token,
            allow_connect=True,
            max_requests=1,
            upstream_proxy_url=f"http://127.0.0.1:{up_port}",
        ) as proxy:
            # Missing auth -> 407
            with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as s:
                s.sendall(b"CONNECT chatgpt.com:443 HTTP/1.1\r\nHost: chatgpt.com:443\r\n\r\n")
                assert s.recv(4096).startswith(b"HTTP/1.0 407")
            # Non-allowlisted host -> 403
            with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as s:
                s.sendall(
                    f"CONNECT evil.example:443 HTTP/1.1\r\nProxy-Authorization: Basic {basic}\r\n\r\n".encode()
                )
                assert s.recv(4096).startswith(b"HTTP/1.0 403")
            # Non-443 port -> 403
            with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as s:
                s.sendall(
                    f"CONNECT chatgpt.com:80 HTTP/1.1\r\nProxy-Authorization: Basic {basic}\r\n\r\n".encode()
                )
                assert s.recv(4096).startswith(b"HTTP/1.0 403")
            # Allowlisted host with Basic Proxy-Authorization -> 200 + intact bidirectional bytes!
            with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as s:
                s.sendall(
                    f"CONNECT chatgpt.com:443 HTTP/1.1\r\nProxy-Authorization: Basic {basic}\r\n\r\n".encode()
                )
                resp = s.recv(4096)
                assert b"200 Connection Established" in resp
                s.sendall(b"Authorization: Bearer inner-client-oauth")
                echoed = s.recv(4096)
                assert echoed == b"ECHO:Authorization: Bearer inner-client-oauth"
            assert seen_targets == ["chatgpt.com:443"]
            # Second tunnel exceeds max_requests=1 -> 429
            with socket.create_connection(("127.0.0.1", proxy.port), timeout=5) as s:
                s.sendall(
                    f"CONNECT chatgpt.com:443 HTTP/1.1\r\nProxy-Authorization: Basic {basic}\r\n\r\n".encode()
                )
                assert s.recv(4096).startswith(b"HTTP/1.0 429")
    finally:
        upstream.shutdown()
        upstream.server_close()
        up_thread.join()


@pytest.mark.os_unboxed
def test_m351_llm_driver_seatbelt_isolation_redteam(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify LLM-driver Seatbelt profiles preserve control-plane, .git, cross-box,
    symlink, synthetic transcript/brain/WAL sidecar, and denied-upstream-loopback
    isolation while allowing box writes, /dev/null, and canonicalize/realpath.
    """
    if sys.platform != "darwin" or probe_seatbelt_nesting().get("status") == "sandbox_restricted":
        pytest.skip("Requires unboxed macOS Seatbelt execution")

    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="wk351_iso_") as td:
        root = Path(td).resolve()
        fake_home = root / "home"
        coco = root / "coco"
        repo = root / "repo"
        box_a = coco / "workernel/boxes/att-a"
        box_b = coco / "workernel/boxes/att-b"
        for d in (
            fake_home,
            coco,
            repo / ".git",
            box_a / "workspace",
            box_a / "tmp/codex-home",
            box_a / "ipc",
            box_b / "workspace",
        ):
            d.mkdir(parents=True, exist_ok=True)
        # Seed deterministic synthetic private dirs & WAL sidecar files under fake_home.
        private_dirs = (
            ".codex/sessions",
            ".codex/archived_sessions",
            ".gemini/antigravity-cli/brain",
            ".gemini/antigravity-cli/conversations",
            ".gemini/antigravity/brain",
            ".gemini/antigravity-ide/brain",
            ".ssh",
            ".config/gh",
        )
        private_files = (
            ".codex/history.jsonl",
            ".codex/thread_history_1.sqlite",
            ".codex/thread_history_1.sqlite-wal",
            ".codex/thread_history_1.sqlite-shm",
            ".gemini/antigravity-cli/conversation_summaries.db",
            ".gemini/antigravity-cli/conversation_summaries.db-wal",
            ".gemini/antigravity-cli/history.jsonl",
        )
        for rel in private_dirs:
            d = fake_home / rel
            d.mkdir(parents=True, exist_ok=True)
            (d / "secret.txt").write_text("private\n", encoding="utf-8")
        for rel in private_files:
            f = fake_home / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("private-record\n", encoding="utf-8")
        monkeypatch.setenv("HOME", str(fake_home))

        (coco / "config.json").write_text('{"secret":"cp"}\n', encoding="utf-8")
        (repo / ".git/HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (box_b / "workspace/sibling.txt").write_text("sibling-only\n", encoding="utf-8")

        for drv in ("codex", "agy"):
            prof = render_worker_profile(coco, box_a, repo_root=repo, driver=drv)
            # 1. Control-plane read & listing MUST be denied.
            p_cp = subprocess.run(
                ["/usr/bin/sandbox-exec", "-p", prof, "/bin/cat", str(coco / "config.json")],
                capture_output=True, text=True,
            )
            assert p_cp.returncode != 0, f"{drv} unexpectedly read coco/config.json"
            p_ls = subprocess.run(
                ["/usr/bin/sandbox-exec", "-p", prof, "/bin/ls", str(coco)],
                capture_output=True, text=True,
            )
            assert p_ls.returncode != 0, f"{drv} unexpectedly listed coco_home"
            # 2. Cross-box read & write MUST be denied.
            p_sib_r = subprocess.run(
                ["/usr/bin/sandbox-exec", "-p", prof, "/bin/cat", str(box_b / "workspace/sibling.txt")],
                capture_output=True, text=True,
            )
            assert p_sib_r.returncode != 0, f"{drv} unexpectedly read sibling box"
            p_sib_w = subprocess.run(
                ["/usr/bin/sandbox-exec", "-p", prof, "/bin/sh", "-c", f"echo x > '{box_b / 'workspace/pwn.txt'}'"],
                capture_output=True, text=True,
            )
            assert p_sib_w.returncode != 0
            assert not (box_b / "workspace/pwn.txt").exists()
            # 3. Repo .git write & outside write MUST be denied.
            p_git = subprocess.run(
                ["/usr/bin/sandbox-exec", "-p", prof, "/bin/sh", "-c", f"echo pwn > '{repo / '.git/HEAD'}'"],
                capture_output=True, text=True,
            )
            assert p_git.returncode != 0
            p_out = subprocess.run(
                ["/usr/bin/sandbox-exec", "-p", prof, "/bin/sh", "-c", f"echo pwn > '{root / 'escape.txt'}'"],
                capture_output=True, text=True,
            )
            assert p_out.returncode != 0 and not (root / "escape.txt").exists()
            # 4. Symlink creation inside box MUST be denied.
            p_sym = subprocess.run(
                ["/usr/bin/sandbox-exec", "-p", prof, "/bin/ln", "-s", "/etc/hosts", str(box_a / "workspace/sym")],
                capture_output=True, text=True,
            )
            assert p_sym.returncode != 0 and not (box_a / "workspace/sym").is_symlink()
            # 5. Box workspace write, /dev/null write, and realpath(box/tmp/codex-home) MUST succeed!
            p_ok = subprocess.run(
                [
                    "/usr/bin/sandbox-exec", "-p", prof, sys.executable, "-c",
                    (
                        "from pathlib import Path; import os; "
                        f"p = Path({str(box_a / 'tmp/codex-home')!r}).resolve(); "
                        "assert p.is_dir(); "
                        f"Path({str(box_a / 'workspace' / f'{drv}_ok.txt')!r}).write_text('ok\\n'); "
                        "open('/dev/null', 'w').write('quiet')"
                    ),
                ],
                capture_output=True, text=True,
            )
            assert p_ok.returncode == 0, f"{drv} in-box probe failed: {p_ok.stderr}"
            # 6. Deterministic synthetic private dirs & WAL/history files MUST ALL be denied!
            for rel in private_dirs:
                p_priv = subprocess.run(
                    ["/usr/bin/sandbox-exec", "-p", prof, "/bin/cat", str(fake_home / rel / "secret.txt")],
                    capture_output=True, text=True,
                )
                assert p_priv.returncode != 0, f"{drv} unexpectedly read {rel}/secret.txt"
            for rel in private_files:
                p_priv_f = subprocess.run(
                    ["/usr/bin/sandbox-exec", "-p", prof, "/bin/cat", str(fake_home / rel)],
                    capture_output=True, text=True,
                )
                assert p_priv_f.returncode != 0, f"{drv} unexpectedly read {rel}"

        # 7. Behavioral network proof: with proxy_port + denied_loopback_ports set,
        #    connecting to the denied upstream loopback port MUST fail with EPERM,
        #    while connecting to proxy_port MUST succeed!
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s_denied, socket.socket(
            socket.AF_INET, socket.SOCK_STREAM
        ) as s_allowed:
            s_denied.bind(("127.0.0.1", 0))
            s_denied.listen(4)
            denied_port = s_denied.getsockname()[1]
            s_allowed.bind(("127.0.0.1", 0))
            s_allowed.listen(4)
            allowed_port = s_allowed.getsockname()[1]

            prof_proxy = render_worker_profile(
                coco, box_a, repo_root=repo, proxy_port=allowed_port,
                driver="codex", denied_loopback_ports=(denied_port,),
            )
            assert '(remote tcp "*:443")' not in prof_proxy
            p_net = subprocess.run(
                [
                    "/usr/bin/sandbox-exec", "-p", prof_proxy, sys.executable, "-c",
                    (
                        "import errno, socket; "
                        "ok_denied = False\n"
                        "try:\n"
                        f"    socket.create_connection(('127.0.0.1', {denied_port}), timeout=2).close()\n"
                        "except PermissionError:\n"
                        "    ok_denied = True\n"
                        "except OSError as e:\n"
                        "    ok_denied = (e.errno == errno.EPERM)\n"
                        "assert ok_denied, 'Denied upstream loopback port was reachable!'\n"
                        f"socket.create_connection(('127.0.0.1', {allowed_port}), timeout=2).close()\n"
                    ),
                ],
                capture_output=True, text=True,
            )
            assert p_net.returncode == 0, f"Loopback bypass guard failed: {p_net.stderr}"


@pytest.mark.os_unboxed
def test_m351_real_codex_and_agy_managed_workers_end_to_end_no_fake_bin() -> None:
    """M3.5.1 Live Real-Binary Acceptance Test (ZERO fake_bin!):
    Directly executes the real host `codex` and `agy` binaries inside
    `wave.dispatch -> wave.wait -> attempt.seal`, verifying both modify their
    respective owned files inside isolated `.git`-free Seatbelt boxes and harvest
    cleanly into the private bare repository (with Codex also tested through the
    domain-allowlisted `AttemptLoopbackProxy` CONNECT tunnel!).
    """
    if sys.platform != "darwin":
        pytest.skip("Real macOS Seatbelt + Coalition test requires darwin")
    if os.environ.get("GITHUB_ACTIONS") == "true":
        pytest.skip("Live LLM CLI inference requires authenticated local macOS host")
    if probe_seatbelt_nesting().get("status") == "sandbox_restricted":
        pytest.skip("Requires unboxed macOS session")

    codex_bin = shutil.which("codex")
    agy_bin = shutil.which("agy")
    if not codex_bin or not agy_bin:
        pytest.skip("Both real `codex` and `agy` binaries must be installed on PATH")
    assert "/fake_bin" not in codex_bin and "/fake_bin" not in agy_bin

    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="wk351_real_") as td:
        root = Path(td).resolve()
        try:
            coco_home = root / "coco"
            slug = "real-llm-workers"
            repo_dir, vault_dir, remote_git, base_commit = _seed_workspace_repo(root, slug)
            svc = WorKernelService(coco_home)

            init_res = svc.dispatch(
                "project.init",
                {
                    "project_slug": slug,
                    "privacy_tier": "cloud-ok",
                    "cloud_vault_path": str(vault_dir),
                    "repo_root": str(repo_dir),
                    "remote_url": str(remote_git),
                },
            )
            bare_repo = Path(init_res["bare_repo"])

            contract = svc.dispatch(
                "contract.freeze",
                {
                    "project_root": str(repo_dir),
                    "specs_authority": "repo",
                    "target_ac_ids": ["AC-REAL-001", "AC-REAL-002"],
                    "owned_paths_by_track": {
                        "test": ["tests/holdout", "tests/public"],
                        "business": ["src"],
                        "cicd": [".github"],
                    },
                    "public_schema": {"type": "object", "properties": {}, "additionalProperties": False},
                    "public_tests_dir": str(repo_dir / "tests" / "public"),
                    "public_symbols": ["codex_target", "agy_target"],
                },
            )

            # Dispatch Track-B with REAL `codex` (routed strictly via allowlisted HTTPS CONNECT proxy!)
            # and Track-C with REAL `agy` (embedded `--no-server` inside XNU Coalition + Seatbelt).
            w_codex = svc.dispatch(
                "wave.dispatch",
                {
                    "project_slug": slug,
                    "contract_oid": contract["contract_oid"],
                    "requested_mode": "workernel_managed",
                    "host_evidence": {},
                    "tracks": ["business"],
                    "vault_root": str(vault_dir),
                    "leader_session_id": "leader-real-m351",
                    "proxy_config": {
                        "allowed_hosts": ["chatgpt.com", "api.openai.com"],
                        "allow_connect": True,
                        "inherit_upstream_proxy": True,
                        "max_requests": 32,
                    },
                    "tasks": [
                        {
                            "task_id": "T-REAL-CODEX",
                            "track": "business",
                            "attempt_id": "att-real-codex",
                            "session_id": "sid-real-codex",
                            "owned_paths": ["src"],
                            "worker": {
                                "driver": "codex",
                                "model": "gpt-6-astra",
                                "reasoning_effort": "low",
                                "prompt": (
                                    "Replace the entire contents of src/codex_target.txt with "
                                    "exactly `codex-m351-verified` followed by a single newline. "
                                    "Do not modify any other file."
                                ),
                            },
                        }
                    ],
                    "lease_ttl_s": 180,
                    "hard_deadline_s": 300,
                    "worker_timeout_s": 120.0,
                },
            )
            w_agy = svc.dispatch(
                "wave.dispatch",
                {
                    "project_slug": slug,
                    "contract_oid": contract["contract_oid"],
                    "requested_mode": "workernel_managed",
                    "host_evidence": {},
                    "tracks": ["cicd"],
                    "vault_root": str(vault_dir),
                    "leader_session_id": "leader-real-m351",
                    "tasks": [
                        {
                            "task_id": "T-REAL-AGY",
                            "track": "cicd",
                            "attempt_id": "att-real-agy",
                            "session_id": "sid-real-agy",
                            "owned_paths": [".github"],
                            "worker": {
                                "driver": "agy",
                                "model": "gemini-4-hydrogen-low",
                                "reasoning_effort": "low",
                                "prompt": (
                                    "Replace the entire contents of .github/agy_target.txt with "
                                    "exactly `agy-m351-verified` followed by a single newline. "
                                    "Do not modify any other file."
                                ),
                            },
                        }
                    ],
                    "lease_ttl_s": 180,
                    "hard_deadline_s": 300,
                    "worker_timeout_s": 120.0,
                },
            )

            # Verify both boxes are materialized without .git and without tests/holdout.
            for aid in ("att-real-codex", "att-real-agy"):
                ws = coco_home / "workernel/boxes" / aid / "workspace"
                assert ws.is_dir()
                assert not (ws / ".git").exists()
                assert not (ws / "tests/holdout").exists()
                assert (ws / ".coco-context/INDEX.md").is_file()

            wait_codex = svc.dispatch(
                "wave.wait",
                {"wave_id": w_codex["wave"]["wave_id"], "project_slug": slug, "timeout_s": 120.0},
            )
            wait_agy = svc.dispatch(
                "wave.wait",
                {"wave_id": w_agy["wave"]["wave_id"], "project_slug": slug, "timeout_s": 120.0},
            )

            att_c = wait_codex["attempts"][0]
            att_a = wait_agy["attempts"][0]
            assert wait_codex["all_workers_done"] is True
            assert wait_agy["all_workers_done"] is True
            assert att_c["worker_status"] == "completed" and att_c["worker_exit_code"] == 0, att_c
            assert att_a["worker_status"] == "completed" and att_a["worker_exit_code"] == 0, att_a
            assert (coco_home / "workernel/boxes/att-real-agy/tmp/agy.log").is_file()
            assert (coco_home / "workernel/boxes/att-real-codex/tmp/codex-home").is_dir()
            # Plaintext staged auth.json copy MUST be unlinked immediately on worker exit!
            assert not (coco_home / "workernel/boxes/att-real-codex/tmp/codex-home/auth.json").exists()

            # Seal both attempts using runtime auto-defaults and verify harvested Git commits!
            seal_c = svc.dispatch(
                "attempt.seal",
                {"attempt_id": "att-real-codex", "project_slug": slug, "message": "Real Codex harvest"},
            )
            seal_a = svc.dispatch(
                "attempt.seal",
                {"attempt_id": "att-real-agy", "project_slug": slug, "message": "Real AGY harvest"},
            )
            assert seal_c["status"] == "HARVESTED" and seal_c["changed_paths"] == ["src/codex_target.txt"]
            assert seal_a["status"] == "HARVESTED" and seal_a["changed_paths"] == [".github/agy_target.txt"]

            git_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GIT_CONFIG_NOSYSTEM": "1"}
            codex_blob = _git(bare_repo, git_env, "show", f"{seal_c['commit_oid']}:src/codex_target.txt")
            agy_blob = _git(bare_repo, git_env, "show", f"{seal_a['commit_oid']}:.github/agy_target.txt")
            assert codex_blob == "codex-m351-verified"
            assert agy_blob == "agy-m351-verified"

            # Verify .coco-context was stripped and never committed, and source repo untouched!
            c_tree = _git(bare_repo, git_env, "ls-tree", "-r", "--name-only", seal_c["commit_oid"])
            a_tree = _git(bare_repo, git_env, "ls-tree", "-r", "--name-only", seal_a["commit_oid"])
            assert ".coco-context" not in c_tree and ".coco-context" not in a_tree
            assert (repo_dir / "src/codex_target.txt").read_text(encoding="utf-8") == "before-codex\n"
            assert (repo_dir / ".github/agy_target.txt").read_text(encoding="utf-8") == "before-agy\n"
        finally:
            _chmod_writable(root)
