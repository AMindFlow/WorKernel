"""Independent M0 platform probe verification suite for WorKernel."""

import base64
import errno
import hashlib
import importlib
import json
import os
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path

import pytest

from workernel.interfaces.cli import main as cli_main
from workernel.probes.host_hooks import compute_admission_matrix, probe_toctou_mutex
from workernel.probes.rename_excl import probe_apfs_rename_excl, probe_mount_fstype_readonly
from workernel.probes.runner import (
    continuous_time_ns,
    probe_continuous_clock,
    probe_lazy_vault,
    run_doctor,
)
from workernel.probes.seatbelt_and_coalition import (
    probe_openat_nofollow,
    probe_seatbelt_nesting,
    probe_seatbelt_symlink_and_openat,
    probe_socket_rebind,
)
from workernel.probes.secure_enclave import probe_secure_enclave

ROOT = Path(__file__).resolve().parents[1]
DARWIN = sys.platform == "darwin"
darwin_only = pytest.mark.skipif(not DARWIN, reason="Requires macOS Darwin kernel primitives")


def _exists_nofollow(path: Path) -> bool | None:
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return None
    return True


def _full_positive_evidence() -> dict:
    return {
        "version": "1.0.0-fixture",
        "host_fence_enabled": True,
        "workspace_hooks_fail_open": False,
        "host_toctou_verified": True,
        "all_tool_entries_verified": True,
        "transcript_isolation_verified": True,
        "subagent_stop_payload_replacement": True,
    }


# 1. pyproject.toml & MITNC-1.0 compliance
def test_pyproject_and_mitnc_compliance():
    pyproject_path = ROOT / "pyproject.toml"
    assert pyproject_path.is_file()
    parsed = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    project = parsed["project"]

    assert project["name"] == "workernel"
    assert project["license"] == "LicenseRef-MITNC-1.0"
    assert project["dependencies"] == []
    assert "LICENSE" in project.get("license-files", [])

    license_path = ROOT / "LICENSE"
    assert license_path.is_file()
    license_text = license_path.read_text(encoding="utf-8")
    assert "LicenseRef-MITNC-1.0" in license_text
    assert "MITNC-1.0" in license_text

    scripts = project.get("scripts", {})
    assert "workernel" in scripts
    for entry in scripts.values():
        module_name, func_name = entry.split(":", 1)
        assert callable(getattr(importlib.import_module(module_name), func_name))

    source_root = ROOT / "workernel"
    source_files = [
        path
        for path in source_root.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
    ]
    assert len(source_files) >= 5
    for src in source_files:
        rel = src.relative_to(ROOT).as_posix()
        assert "claude" not in rel.lower(), f"Forbidden reference in path: {rel}"
        content = src.read_text(encoding="utf-8")
        assert "claude" not in content.lower(), f"Forbidden reference in source file: {rel}"


# 2. Continuous monotonic clock
@darwin_only
def test_continuous_time_and_clock_probe():
    before = continuous_time_ns()
    time.sleep(0.005)
    after = continuous_time_ns()
    assert isinstance(before, int) and isinstance(after, int)
    assert before > 0
    assert after > before

    samples = [continuous_time_ns() for _ in range(50)]
    assert samples == sorted(samples)

    probe = probe_continuous_clock()
    assert probe["status"] == "pass"
    assert probe["source"] == "mach_continuous_time"
    assert probe["before_ns"] > 0
    assert probe["after_ns"] > probe["before_ns"]
    assert probe["elapsed_ns"] == probe["after_ns"] - probe["before_ns"] > 0
    assert probe["monotonic"] is True


# 3. Lazy local private vault path contract & non-creation
def test_lazy_vault_path_and_non_creation(monkeypatch, tmp_path):
    clean_home = tmp_path / "clean-home"
    clean_home.mkdir()
    monkeypatch.setenv("HOME", str(clean_home))

    isolated_probe = probe_lazy_vault()
    assert isolated_probe["local_private_vault_path"].endswith("Documents/CoCo/Vault")
    assert "Vault-Local-Private" not in isolated_probe["local_private_vault_path"]
    assert isolated_probe["status"] == "pass"
    assert isolated_probe["neither_precreated"] is True
    assert _exists_nofollow(clean_home / "Documents" / "CoCo" / "Vault") is False
    assert _exists_nofollow(clean_home / "Vault-Local-Private") is False

    monkeypatch.undo()

    default_vault = Path.home() / "Documents" / "CoCo" / "Vault"
    legacy_vault = Path.home() / "Vault-Local-Private"
    before_default = _exists_nofollow(default_vault)
    before_legacy = _exists_nofollow(legacy_vault)

    result = probe_lazy_vault()
    assert result["local_private_vault_path"].endswith("Documents/CoCo/Vault")
    assert "Vault-Local-Private" not in result["local_private_vault_path"]
    assert result["status"] in ("pass", "measured")
    assert _exists_nofollow(default_vault) == before_default
    assert _exists_nofollow(legacy_vault) == before_legacy

    report = run_doctor()
    assert report["schema_version"] == 1
    doctor_vault = report["platform"]["lazy_local_private_vault"]
    assert doctor_vault["local_private_vault_path"].endswith("Documents/CoCo/Vault")
    assert "Vault-Local-Private" not in doctor_vault["local_private_vault_path"]
    assert _exists_nofollow(default_vault) == before_default
    assert _exists_nofollow(legacy_vault) == before_legacy
    if before_default is False:
        assert _exists_nofollow(default_vault) is False
    if before_legacy is False:
        assert _exists_nofollow(legacy_vault) is False


# 4. APFS renameatx_np(RENAME_EXCL) no-clobber & 16-worker concurrency race
@darwin_only
def test_apfs_rename_excl_concurrency_16():
    result = probe_apfs_rename_excl(concurrency=16)
    assert result["status"] == "pass"
    assert result["filesystem"]["status"] == "pass"
    assert result["filesystem"]["fstype"] == "apfs"

    for op in ("renamex_np", "renameatx_np"):
        case = result[op]
        assert case["fresh"] == {"return_code": 0, "errno": 0}
        assert case["existing"] == {"return_code": -1, "errno": errno.EEXIST}
        assert case["preserved"] is True

    race = result["race"]
    assert race["workers"] == 16
    assert race["winners"] == 1
    assert race["eexist"] == 15
    assert race["preserved"] is True
    assert len(race["outcomes"]) == 16
    assert sorted(item["errno"] for item in race["outcomes"]) == [0] + [errno.EEXIST] * 15
    assert sum(item["return_code"] == 0 for item in race["outcomes"]) == 1
    assert sum(item["return_code"] == -1 for item in race["outcomes"]) == 15

    with pytest.raises(ValueError):
        probe_apfs_rename_excl(concurrency=0)


@darwin_only
def test_mount_fstype_readonly_reports_apfs_and_enoent():
    tmp_mount, missing = probe_mount_fstype_readonly(
        ["/tmp", "/tmp/workernel-m0-absent-mount-target"]
    )
    assert tmp_mount["status"] == "pass"
    assert tmp_mount["fstype"] == "apfs"
    assert missing["status"] == "unavailable"
    assert missing["errno"] == errno.ENOENT


# 5. Darwin O_NOFOLLOW_ANY symlink blocking
@darwin_only
def test_openat_nofollow_blocks_leaf_and_parent_symlinks():
    result = probe_openat_nofollow()
    assert result["status"] == "pass"
    assert result["nofollow_any_passed"] is True

    nofollow = result["nofollow_any"]
    assert nofollow["regular"]["errno"] == 0
    assert nofollow["regular"]["content"] == "inside"
    assert nofollow["leaf"]["errno"] == errno.ELOOP
    assert nofollow["parent"]["errno"] == errno.ELOOP

    combined = result["combined"]
    assert set(combined) == {"regular", "leaf", "parent"}
    assert result["combined_flags_supported"] is False
    for key in ("regular", "leaf", "parent"):
        assert combined[key]["errno"] == errno.EINVAL


# 6. Atomic Unix socket os.replace rebind & LOCAL_PEERPID
@darwin_only
@pytest.mark.os_unboxed
def test_socket_rebind_atomic_and_local_peerpid():
    result = probe_socket_rebind()
    assert isinstance(result, dict)
    assert result["status"] in ("pass", "sandbox_restricted")

    if result["status"] == "sandbox_restricted":
        assert result.get("errno") in (errno.EPERM, errno.EACCES)
        pytest.skip(f"Socket rebind restricted by outer sandbox: {result.get('error')}")

    assert result["status"] == "pass"
    assert result["atomic_rebind"] is True
    assert result["client_pid"] == os.getpid()
    assert result["old_peer_pid"] == os.getpid()
    assert result["new_peer_pid"] == os.getpid()


# 7. TOCTOU bidirectional room/file-I/O mutex
def test_toctou_mutex_8_iterations():
    result = probe_toctou_mutex(iterations=8)
    assert result["iterations"] == 8
    assert result["mutex_passed"] is True
    assert result["blocked_reads"] == 8
    assert result["blocked_room_launches"] == 8
    assert result["unsafe_reads"] == 0

    if DARWIN:
        assert result["status"] in ("pass", "sandbox_restricted")
        assert result["seatbelt_and_openat"]["openat"]["nofollow_any_passed"] is True

    with pytest.raises(ValueError):
        probe_toctou_mutex(iterations=0)


# 8. Table-driven admission matrix contracts
@pytest.mark.parametrize(
    "replacement_value,remove_key",
    [
        (False, False),
        (None, False),
        (None, True),
        ("yes", False),
    ],
)
def test_admission_matrix_missing_subagent_stop_replacement_upgrades_track_a(
    replacement_value, remove_key
):
    evidence = _full_positive_evidence()
    if remove_key:
        evidence.pop("subagent_stop_payload_replacement")
    else:
        evidence["subagent_stop_payload_replacement"] = replacement_value

    matrix = compute_admission_matrix(
        {"agy": dict(evidence), "codex": dict(evidence)},
        toctou_passed=True,
    )
    for host in ("agy", "codex"):
        entry = matrix[host]
        assert entry["native_tamed_admitted"] is True
        assert entry["track_a"] == "workernel_managed"
        assert entry["track_a_auto_upgrade"] is True
        assert entry["track_b"] == "native_tamed"
        assert entry["track_c"] == "native_tamed"
        assert entry["reasons"] == []
        assert len(entry["track_a_reasons"]) >= 1


@pytest.mark.parametrize(
    "overrides,remove_keys,toctou_passed,expected_reason",
    [
        ({"host_fence_enabled": False}, (), True, "host_fence_not_enabled"),
        ({}, ("host_fence_enabled",), True, "host_fence_not_enabled"),
        ({"workspace_hooks_fail_open": True}, (), True, "hooks_fail_open_or_unverified"),
        ({"workspace_hooks_fail_open": None}, (), True, "hooks_fail_open_or_unverified"),
        ({}, ("workspace_hooks_fail_open",), True, "hooks_fail_open_or_unverified"),
        ({"host_toctou_verified": False}, (), True, "host_file_io_toctou_unverified"),
        ({"host_toctou_verified": None}, (), True, "host_file_io_toctou_unverified"),
        ({}, ("host_toctou_verified",), True, "host_file_io_toctou_unverified"),
        ({}, (), False, "host_file_io_toctou_unverified"),
        ({"all_tool_entries_verified": False}, (), True, "all_tool_entries_unverified"),
        ({}, ("all_tool_entries_verified",), True, "all_tool_entries_unverified"),
        ({"transcript_isolation_verified": False}, (), True, "transcript_isolation_unverified"),
        ({}, ("transcript_isolation_verified",), True, "transcript_isolation_unverified"),
    ],
)
def test_admission_matrix_denies_native_tamed_when_any_gate_fails(
    overrides, remove_keys, toctou_passed, expected_reason
):
    evidence = _full_positive_evidence()
    evidence.update(overrides)
    for key in remove_keys:
        evidence.pop(key, None)

    entry = compute_admission_matrix({"agy": evidence}, toctou_passed=toctou_passed)["agy"]
    assert entry["native_tamed_admitted"] is False
    assert entry["track_a"] == "workernel_managed"
    assert entry["track_b"] == "workernel_managed"
    assert entry["track_c"] == "workernel_managed"
    assert expected_reason in entry["reasons"]


def test_admission_matrix_full_positive_evidence_admits_all_tracks():
    evidence = _full_positive_evidence()
    matrix = compute_admission_matrix(
        {"agy": dict(evidence), "codex": dict(evidence)},
        toctou_passed=True,
    )
    for host in ("agy", "codex"):
        entry = matrix[host]
        assert entry["version"] == "1.0.0-fixture"
        assert entry["native_tamed_admitted"] is True
        assert entry["track_a"] == "native_tamed"
        assert entry["track_b"] == "native_tamed"
        assert entry["track_c"] == "native_tamed"
        assert entry["track_a_auto_upgrade"] is False
        assert entry["reasons"] == []
        assert entry["track_a_reasons"] == []


def test_admission_matrix_empty_evidence_fails_closed_independently():
    matrix = compute_admission_matrix(
        {"agy": {}, "codex": _full_positive_evidence()},
        toctou_passed=True,
    )
    agy = matrix["agy"]
    assert agy["native_tamed_admitted"] is False
    assert agy["track_a"] == agy["track_b"] == agy["track_c"] == "workernel_managed"
    assert agy["track_a_auto_upgrade"] is True
    assert len(agy["reasons"]) == 5

    codex = matrix["codex"]
    assert codex["native_tamed_admitted"] is True
    assert codex["track_a"] == codex["track_b"] == codex["track_c"] == "native_tamed"
    assert codex["track_a_auto_upgrade"] is False


# 9. CLI `workernel doctor --json`
def test_cli_doctor_json_emits_valid_schema_and_keeps_vault_uncreated(capsys):
    default_vault = Path.home() / "Documents" / "CoCo" / "Vault"
    legacy_vault = Path.home() / "Vault-Local-Private"
    before_default = _exists_nofollow(default_vault)
    before_legacy = _exists_nofollow(legacy_vault)

    rc = cli_main(["doctor", "--json"])
    assert rc == 0

    captured = capsys.readouterr()
    report = json.loads(captured.out)

    assert report["schema_version"] == 1
    assert report["full_probes"] is False

    platform_meta = report["platform"]
    assert isinstance(platform_meta, dict)
    assert {
        "workernel_version",
        "macos_version",
        "platform",
        "python_version",
        "continuous_clock",
        "lazy_local_private_vault",
    } <= set(platform_meta)

    probes = report["probes"]
    assert set(probes) == {
        "seatbelt_and_coalition",
        "secure_enclave",
        "rename_excl",
        "host_hooks",
    }
    assert probes["seatbelt_and_coalition"]["coalition_and_rebind"]["status"] == "not_run"
    assert probes["rename_excl"]["non_apfs"]["status"] == "not_run"
    assert isinstance(probes["secure_enclave"].get("status"), str)
    for entry in probes["host_hooks"]["admission_matrix"].values():
        assert entry["track_a"] == "workernel_managed"
        assert entry["track_a_auto_upgrade"] is True

    assert _exists_nofollow(default_vault) == before_default
    assert _exists_nofollow(legacy_vault) == before_legacy
    if before_default is False:
        assert _exists_nofollow(default_vault) is False
    if before_legacy is False:
        assert _exists_nofollow(legacy_vault) is False


# 10. Host-level OS probe test (Seatbelt nesting, symlink/openat, Secure Enclave / LA)
@pytest.mark.skipif(sys.platform != "darwin", reason="Requires macOS host OS primitives")
@pytest.mark.os_unboxed
def test_host_level_os_probes():
    valid_statuses = {"pass", "measured", "sandbox_restricted"}

    nesting = probe_seatbelt_nesting()
    assert isinstance(nesting, dict)
    assert nesting.get("status") in valid_statuses
    assert isinstance(nesting.get("nested_allowed"), bool)
    if nesting["status"] == "pass":
        assert nesting["unsandboxed"]["exit_code"] == 0
        assert nesting["nested_allowed"] is (nesting["nested"]["exit_code"] == 0)

    symlink = probe_seatbelt_symlink_and_openat()
    assert isinstance(symlink, dict)
    assert symlink.get("status") in valid_statuses
    assert isinstance(symlink.get("openat"), dict)
    assert symlink["openat"]["nofollow_any_passed"] is True
    if symlink["status"] == "pass":
        assert symlink["effective_protection_passed"] is True
        assert symlink["checks"]["inside_read"] == 0
        assert symlink["checks"]["symlink"] in (errno.EPERM, errno.EACCES)
        assert symlink["checks"]["outside_read"] in (errno.EPERM, errno.EACCES)
        assert symlink["checks"]["symlink_read"] in (errno.EPERM, errno.EACCES)

    enclave = probe_secure_enclave()
    assert isinstance(enclave, dict)
    assert enclave.get("status") in valid_statuses
    unboxed = nesting["status"] != "sandbox_restricted"
    if enclave["status"] in ("pass", "measured"):
        assert enclave["compilation"]["exit_code"] == 0

        se_probe = enclave["secure_enclave"]
        kc_probe = enclave["keychain"]
        assert se_probe["create"]["osstatus"] in (0, -34018, -25308)
        assert kc_probe["create"]["osstatus"] in (0, -34018, -25308)
        if se_probe["created"] is True:
            assert se_probe["status"] == "pass"
            assert se_probe["unattended_denied"] is True
            assert se_probe["non_exportable"] is True
        else:
            assert se_probe["status"] == "unavailable"
            assert se_probe["create"]["osstatus"] in (-34018, -25308)

        local_auth = enclave["local_authentication_unattended"]
        assert local_auth["interaction_not_allowed"] is True
        assert local_auth["reuse_duration_seconds"] == 0
        assert local_auth["evaluated"] is False
        assert local_auth["timed_out"] is False
        assert local_auth["status"] in ("pass", "unavailable")
        if unboxed or local_auth["status"] == "pass":
            assert local_auth["status"] == "pass"
            assert local_auth["unattended_denied"] is True

        crypto = enclave["crypto_pipeline"]
        assert crypto["status"] == "pass"
        assert crypto["verified"] is True
        assert crypto["tamper_rejected"] is True
        canonical = crypto["jcs"].encode("utf-8")
        assert crypto["digest_sha256"] == hashlib.sha256(canonical).hexdigest()
        assert crypto["public_key_spki_pem"].startswith("-----BEGIN PUBLIC KEY-----")

        if Path("/usr/bin/openssl").is_file():
            with tempfile.TemporaryDirectory(prefix="wk-test-", dir="/tmp") as tmp_dir:
                pem_path = Path(tmp_dir) / "pub.pem"
                sig_path = Path(tmp_dir) / "sig.der"
                pem_path.write_text(crypto["public_key_spki_pem"], encoding="utf-8")
                sig_path.write_bytes(base64.b64decode(crypto["signature_der_base64"], validate=True))
                verify_cmd = [
                    "/usr/bin/openssl",
                    "dgst",
                    "-sha256",
                    "-verify",
                    str(pem_path),
                    "-signature",
                    str(sig_path),
                ]
                ok = subprocess.run(verify_cmd, input=canonical, capture_output=True, timeout=10)
                assert ok.returncode == 0
                tampered = bytes([canonical[0] ^ 1]) + canonical[1:]
                bad = subprocess.run(verify_cmd, input=tampered, capture_output=True, timeout=10)
                assert bad.returncode != 0
