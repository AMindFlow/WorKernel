"""M4 cold-start bootstrap, native macOS CoCo Setup.app GUI, setup CLI, and hygiene tests.

Covers WK-COLD-001, WK-GUI-001, WK-SETUP-001:
- `workernel setup status|validate|apply|provision-approver-key|register-mcp`
- Strict lazy non-precreation of ~/Documents/CoCo/{Cloud,Vault,Codesktop,Cleanroom}
- Physical MCP exclusion of `setup` and `approval.sign` (CLI-only)
- Live `/usr/bin/swiftc` compilation of `workernel/macos_gui/CoCoSetupApp.swift`
  into `CoCo Setup.app`, SHA-256 build cache reuse, `Info.plist` & ad-hoc codesign,
  and `workernel-setup --check-only`
- Offline end-to-end `scripts/bootstrap_macos.sh --json` execution in an isolated `/tmp` sandbox
- Static zero-personal-path and MITNC-1.0 hygiene audit across M4 assets
"""

from __future__ import annotations

import json
import os
import plistlib
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from workernel.interfaces.service import CANONICAL_OPERATIONS, TOOL_DEFINITIONS
from workernel.interfaces import setup_ops

REPO_ROOT = Path(__file__).resolve().parents[1]

_PROHIBITED_MARKERS: tuple[str, ...] = (
    bytes([97, 110, 116, 104, 114, 111, 112, 105, 99]).decode("ascii"),
    bytes([99, 108, 97, 117, 100, 101]).decode("ascii"),
)
_PERSONAL_PREFIX = "/" + "Users/" + "master" + "bee"


def _env(home: Path, coco_home: Path) -> dict[str, str]:
    path_entries = [
        str(Path(sys.executable).parent),
        "/opt/homebrew/bin",
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
    ]
    return {
        "PATH": os.pathsep.join(path_entries),
        "HOME": str(home),
        "COCO_HOME": str(coco_home),
        "PYTHONPATH": str(REPO_ROOT),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
    }


def _assert_lazy_clean(home: Path) -> None:
    assert not (home / "Documents" / "CoCo").exists()
    assert not (home / "Vault-Local-Private").exists()


def _run_cli(args: list[str], env: dict[str, str], timeout: int = 120) -> tuple[int, dict, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "workernel.interfaces.cli", *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    assert proc.stdout.strip(), f"empty stdout rc={proc.returncode} stderr={proc.stderr!r}"
    return proc.returncode, json.loads(proc.stdout), proc.stderr


def test_setup_status_validate_apply_and_lazy_non_creation(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    home = root / "home"
    coco_home = root / "coco"
    home.mkdir()
    env = _env(home, coco_home)

    # 1. Read-only status on fresh host creates nothing at all.
    rc, status, _ = _run_cli(["setup", "status", "--coco-home", str(coco_home), "--json"], env)
    assert rc == 0
    assert status["coco_home"]["exists"] is False
    assert status["workspace"]["config_valid"] is True
    assert status["approver_key"]["provisioned"] is False
    assert status["mcp_registration"]["codex"]["configured"] is False
    assert status["mcp_registration"]["agy"]["configured"] is False
    assert not coco_home.exists()
    _assert_lazy_clean(home)

    # 2. Validation rejects deprecated path, cloud-synced private vault, overlap, and prohibited provider.
    for bad_payload, expected_code in [
        ({"workspace_home": str(home / "Vault-Local-Private")}, "FORBIDDEN_VAULT_PATH"),
        (
            {
                "workspace_home": str(root / "ws"),
                "local_private_vault_path": str(root / "Google Drive" / "Priv"),
            },
            "FORBIDDEN_VAULT_PATH",
        ),
        (
            {
                "workspace_home": str(root / "ws"),
                "vault_path": str(root / "shared"),
                "local_private_vault_path": str(root / "shared" / "sub"),
            },
            "FORBIDDEN_VAULT_PATH",
        ),
        (
            {
                "workspace_home": str(root / "ws"),
                "reviewer_routing": {"gpt": f"{_PROHIBITED_MARKERS[1]}-9", "gemini": "gpt-6-astra"},
            },
            "UNSUPPORTED_PROVIDER_MITNC",
        ),
    ]:
        rc_bad, err_bad, _ = _run_cli(
            ["setup", "validate", "--coco-home", str(coco_home), "--payload", json.dumps(bad_payload)],
            env,
        )
        assert rc_bad == 1
        assert err_bad["ok"] is False
        assert err_bad["error_code"] == expected_code

    # 3. Valid apply writes 0700 coco_home and 0600 config.json WITHOUT creating workspace leaves.
    custom_ws = root / "MyCoCo"
    valid_payload = {
        "workspace_home": str(custom_ws),
        "reviewer_routing": {"gpt": "gemini-4-neon-xhigh", "gemini": "gpt-6.2-sol"},
    }
    rc_ok, applied, _ = _run_cli(
        ["setup", "apply", "--coco-home", str(coco_home), "--payload", json.dumps(valid_payload)],
        env,
    )
    assert rc_ok == 0 and applied["applied"] is True
    assert stat.S_IMODE(coco_home.stat().st_mode) == 0o700
    assert stat.S_IMODE((coco_home / "config.json").stat().st_mode) == 0o600
    assert not custom_ws.exists(), "setup apply must never pre-create workspace_home or leaves"
    _assert_lazy_clean(home)


def test_setup_provision_approver_key_test_signer_and_rotation(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    home = root / "home"
    coco_home = root / "coco"
    home.mkdir()
    env = _env(home, coco_home)

    # First provisioning with explicit non-production test flag succeeds and isolates under test_*.
    rc1, res1, _ = _run_cli(
        ["setup", "provision-approver-key", "--coco-home", str(coco_home), "--allow-non-tty-test-signer"],
        env,
    )
    assert rc1 == 0
    assert res1["authenticated"] is True
    assert res1["signer_tier"] == "software_test_key"
    assert res1["already_existed"] is False
    assert res1["rotated"] is False
    assert stat.S_IMODE(Path(res1["key_path"]).stat().st_mode) == 0o600
    assert stat.S_IMODE(Path(res1["pubkey_pem_path"]).stat().st_mode) == 0o644

    # Second call without --rotate reuses the exact same key idempotently.
    rc2, res2, _ = _run_cli(
        ["setup", "provision-approver-key", "--coco-home", str(coco_home), "--allow-non-tty-test-signer"],
        env,
    )
    assert rc2 == 0
    assert res2["already_existed"] is True
    assert res2["rotated"] is False
    assert res2["pubkey_sha256"] == res1["pubkey_sha256"]

    # Explicit --rotate replaces the key with a distinct P-256 keypair.
    rc3, res3, _ = _run_cli(
        [
            "setup", "provision-approver-key", "--coco-home", str(coco_home),
            "--rotate", "--allow-non-tty-test-signer",
        ],
        env,
    )
    assert rc3 == 0
    assert res3["already_existed"] is True
    assert res3["rotated"] is True
    assert res3["pubkey_sha256"] != res1["pubkey_sha256"]
    _assert_lazy_clean(home)


def test_setup_and_approval_sign_physically_excluded_from_mcp() -> None:
    tool_names = {tool["name"] for tool in TOOL_DEFINITIONS}
    assert set(CANONICAL_OPERATIONS) == tool_names
    assert "vault.read" in tool_names
    for forbidden in (
        "setup",
        "setup.status",
        "setup.apply",
        "setup.gui",
        "setup.register-mcp",
        "setup.provision-approver-key",
        "approval.sign",
        "cleanroom",
    ):
        assert forbidden not in CANONICAL_OPERATIONS
        assert forbidden not in tool_names


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS native SwiftUI GUI test")
def test_build_macos_gui_app_bundle_cache_codesign_and_check_only(tmp_path: Path) -> None:
    if not os.access("/usr/bin/swiftc", os.X_OK):
        pytest.skip("/usr/bin/swiftc unavailable")
    root = tmp_path.resolve()
    home = root / "home"
    coco_home = root / "coco"
    home.mkdir()
    env = _env(home, coco_home)

    # First build compiles SwiftUI source, writes Info.plist + Resources stamp, and ad-hoc signs.
    rc1, built, stderr1 = _run_cli(["setup", "build-gui", "--coco-home", str(coco_home), "--json"], env, timeout=240)
    if rc1 != 0 and "codesign" in built.get("message", ""):
        pytest.skip(f"Outer sandbox blocked codesign: {built.get('message')} {stderr1}")
    assert rc1 == 0, f"build-gui failed: {built} {stderr1}"
    assert built["built"] is True and built["reused"] is False

    bundle = Path(built["bundle_path"])
    executable = Path(built["executable"])
    assert bundle.is_dir()
    assert executable.is_file() and os.access(executable, os.X_OK)
    plist = plistlib.loads((bundle / "Contents/Info.plist").read_bytes())
    assert plist["CFBundleIdentifier"] == "com.coco.workernel.setup"
    assert plist["CFBundleExecutable"] == "CoCoSetup"
    assert plist["LSMinimumSystemVersion"] == "14.0"
    assert (bundle / "Contents/Resources/source-sha256.txt").read_text(encoding="ascii").strip() == built["source_sha256"]

    verify = subprocess.run(
        ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(bundle)],
        capture_output=True, text=True, timeout=30,
    )
    assert verify.returncode == 0, f"codesign verify failed: {verify.stderr}"

    # Second call hits SHA-256 cache without recompiling.
    rc2, reused, _ = _run_cli(["setup", "build-gui", "--coco-home", str(coco_home), "--json"], env)
    assert rc2 == 0 and reused["built"] is False and reused["reused"] is True

    # `workernel-setup --check-only` verifies readiness without opening a GUI window.
    proc = subprocess.run(
        [sys.executable, "-c", "from workernel.interfaces.cli import setup_gui_main; raise SystemExit(setup_gui_main())",
         "--coco-home", str(coco_home), "--check-only", "--json"],
        cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    checked = json.loads(proc.stdout)
    assert checked["ready"] is True and checked["launched"] is False
    _assert_lazy_clean(home)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS bootstrap installer test")
def test_bootstrap_macos_script_offline_sandbox_end_to_end(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    home = root / "home"
    coco_home = root / "coco"
    bin_dir = root / "local-bin"
    home.mkdir()
    fake_manakit = root / "fake-manakit"
    fake_manakit.write_text("#!/bin/sh\nif [ \"$1\" = \"--version\" ]; then echo 'manakit 0.1.0-test'; exit 0; fi\nexit 0\n", encoding="utf-8")
    fake_manakit.chmod(0o755)

    env = _env(home, coco_home)
    script = REPO_ROOT / "scripts" / "bootstrap_macos.sh"
    proc = subprocess.run(
        [
            "/bin/bash", str(script),
            "--coco-home", str(coco_home),
            "--bin-dir", str(bin_dir),
            "--workernel-repo", str(REPO_ROOT),
            "--manakit-bin", str(fake_manakit),
            "--skip-gui",
            "--json",
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert proc.returncode == 0, f"bootstrap_macos.sh failed:\nstdout={proc.stdout}\nstderr={proc.stderr}"
    summary = json.loads(proc.stdout)
    assert summary["ok"] is True
    assert Path(summary["coco_home"]) == coco_home
    assert stat.S_IMODE(coco_home.stat().st_mode) == 0o700
    expected_bins = {
        "workernel", "workerneld", "workernel-mcp",
        "workernel-box-run", "workernel-host-fence", "workernel-setup", "manakit",
    }
    assert expected_bins.issubset(set(summary["installed_binaries"]))
    for name in expected_bins:
        target = bin_dir / name
        assert target.exists() and os.access(target, os.X_OK), f"missing executable {target}"

    # Verify installed `workernel` CLI entrypoint runs cleanly and keeps workspace lazy.
    ver = subprocess.run([str(bin_dir / "workernel"), "--version"], env=env, capture_output=True, text=True, timeout=30)
    assert ver.returncode == 0 and ver.stdout.strip()
    _assert_lazy_clean(home)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Swift decoder verification")
def test_swift_gui_model_decodes_live_setup_status_json(tmp_path: Path) -> None:
    """Compile CoCoSetupApp's Decodable models and decode actual `workernel setup status --json`."""
    if not os.access("/usr/bin/swift", os.X_OK):
        pytest.skip("/usr/bin/swift unavailable")
    root = tmp_path.resolve()
    home = root / "home"
    coco_home = root / "coco"
    home.mkdir()
    env = _env(home, coco_home)
    rc, status_obj, _ = _run_cli(["setup", "status", "--coco-home", str(coco_home), "--json"], env)
    assert rc == 0
    for host in ("codex", "agy"):
        assert "exists" in status_obj["mcp_registration"][host]
        assert "command" in status_obj["mcp_registration"][host]
        assert status_obj["mcp_registration"][host]["configured"] is False

    status_file = root / "status.json"
    status_file.write_text(json.dumps(status_obj), encoding="utf-8")
    swift_src = (REPO_ROOT / "workernel/macos_gui/CoCoSetupApp.swift").read_text(encoding="utf-8")
    start = swift_src.index("// MARK: - JSON Models")
    end = swift_src.index("// MARK: - Subprocess Bridge")
    models_only = swift_src[start:end]
    harness = root / "decode_check.swift"
    harness.write_text(
        "import Foundation\n"
        + models_only
        + "\nlet data = try Data(contentsOf: URL(fileURLWithPath: CommandLine.arguments[1]))\n"
        + "let decoded = try JSONDecoder().decode(SetupStatusResponse.self, from: data)\n"
        + "assert(!decoded.workspace.workspaceHome.isEmpty)\n"
        + "assert(decoded.mcpRegistration?[\"codex\"]?.configured == false)\n"
        + "print(\"DECODE_OK\")\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        ["/usr/bin/swift", str(harness), str(status_file)],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0 and "DECODE_OK" in proc.stdout, (
        f"Swift model failed to decode live setup status JSON:\nstdout={proc.stdout}\nstderr={proc.stderr}"
    )


def test_m4_cross_review_security_regressions(tmp_path: Path) -> None:
    """Cover P1/P2 regressions from bidirectional cross-family review."""
    from workernel.errors import WorKernelError
    from workernel.interfaces.service import WorKernelService
    from workernel.vault.reader import read_vault_knowledge

    root = tmp_path.resolve()
    home = root / "home"
    coco = root / "custom-coco"
    cloud = root / "cloud"
    repo = root / "repo"
    home.mkdir()
    repo.mkdir()
    (cloud / "90 - 📦 Archive/old").mkdir(parents=True)
    (cloud / "90 - 📦 Archive/old/AGENTS.md").write_text("# Archived Secret\n", encoding="utf-8")
    (cloud / "20 - 🚀 Projects/proj-a/wiki/quick-captures").mkdir(parents=True)
    (cloud / "20 - 🚀 Projects/proj-a/wiki/quick-captures/scratch.md").write_text("SCRATCH\n", encoding="utf-8")
    (cloud / "20 - 🚀 Projects/proj-a/wiki/crlf.md").write_bytes(
        b"---\r\nsummary: CRLF test\r\nread_when: [\"first\", \"second\"] # trailing comment\r\n---\r\nBody\r\n"
    )
    (cloud / "20 - 🚀 Projects/proj-b/wiki").mkdir(parents=True)
    (cloud / "20 - 🚀 Projects/proj-b/wiki/secret.md").write_text("PROJ_B\n", encoding="utf-8")
    (repo / "manakit.toml").write_text(
        f'project_slug = "proj-a"\nvault_path = "{cloud}"\nprivacy_tier = "cloud-ok"\nspecs_authority = "repo"\n',
        encoding="utf-8",
    )

    # 1. MCP schema for vault.read must NOT expose caller-controlled coco_home.
    vault_read_schema = next(t for t in TOOL_DEFINITIONS if t["name"] == "vault.read")["inputSchema"]
    assert "coco_home" not in vault_read_schema["properties"]

    # 2. Rebased vault_root pointing into 90 - 📦 Archive is rejected.
    svc = WorKernelService(coco)
    env_rebased = svc.call("vault.read", {
        "action": "read",
        "vault_root": str(cloud / "90 - 📦 Archive/old"),
        "rel_path": "AGENTS.md",
    })
    assert env_rebased["ok"] is False and env_rebased["error_code"] == "PATH_SCOPE_VIOLATION"

    # 3. Caller project_slug overriding manakit.toml slug is rejected.
    env_slug = svc.call("vault.read", {
        "action": "read",
        "repo_root": str(repo),
        "project_slug": "proj-b",
        "rel_path": "20 - 🚀 Projects/proj-b/wiki/secret.md",
    })
    assert env_slug["ok"] is False and env_slug["error_code"] == "PATH_SCOPE_VIOLATION"

    # 4. Nested quick-captures/ inside allowed wiki/ is rejected.
    env_qc = svc.call("vault.read", {
        "action": "read",
        "repo_root": str(repo),
        "rel_path": "20 - 🚀 Projects/proj-a/wiki/quick-captures/scratch.md",
    })
    assert env_qc["ok"] is False and env_qc["error_code"] == "PATH_SCOPE_VIOLATION"

    # 5. CRLF + trailing comment flow list parses cleanly in both index and read.
    read_res = read_vault_knowledge(
        action="read", repo_root=repo, coco_home=coco,
        rel_path="20 - 🚀 Projects/proj-a/wiki/crlf.md",
    )
    assert read_res["frontmatter"]["read_when"] == ["first", "second"]

    # 6. register_host_mcp preserves custom --coco-home in args.
    old_home = os.environ.get("HOME")
    os.environ["HOME"] = str(home)
    try:
        reg = setup_ops.register_host_mcp(host="all", coco_home=coco, mcp_bin="/usr/bin/true")
        assert reg["changes"]["codex"]["configured"] is True
        agy_cfg = json.loads((home / ".gemini/config/mcp_config.json").read_text(encoding="utf-8"))
        assert agy_cfg["mcpServers"]["workernel"]["args"] == ["--coco-home", str(coco)]
        codex_text = (home / ".codex/config.toml").read_text(encoding="utf-8")
        assert "--coco-home" in codex_text and str(coco) in codex_text
    finally:
        if old_home is not None:
            os.environ["HOME"] = old_home


def test_m4_static_zero_personal_path_and_mitnc_hygiene() -> None:
    targets = [
        REPO_ROOT / "COLD_START.md",
        REPO_ROOT / "README.md",
        REPO_ROOT / "scripts" / "bootstrap_macos.sh",
        REPO_ROOT / "workernel" / "interfaces" / "setup_ops.py",
        REPO_ROOT / "workernel" / "interfaces" / "install_bins.py",
        REPO_ROOT / "workernel" / "vault" / "reader.py",
        REPO_ROOT / "workernel" / "macos_gui" / "CoCoSetupApp.swift",
        REPO_ROOT / "docs" / "specs" / "official" / "cold-start-and-macos-setup-gui.md",
    ]
    for path in targets:
        assert path.is_file(), f"missing M4 deliverable: {path}"
        text = path.read_text(encoding="utf-8")
        assert _PERSONAL_PREFIX not in text, f"hardcoded personal path in {path}"
        # Source & Swift GUI must never contain prohibited model/vendor literals.
        if path.suffix in {".py", ".swift", ".sh"}:
            lowered = text.casefold()
            for marker in _PROHIBITED_MARKERS:
                assert marker not in lowered, f"MITNC-1.0 violation ({marker}) in {path}"
