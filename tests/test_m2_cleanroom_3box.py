"""Red-team & property tests for M2 thin contract freeze and 3-box cleanroom referee.

Covers:
- WK-CLEAN-001: Deterministic contract.freeze under specs_authority="repo" and rejection of other authorities,
  missing AC-ID rejection (SPEC_AC_NOT_FOUND), disjoint owned_paths_by_track enforcement
  (OWNED_PATHS_OVERLAP + Hypothesis property test), frozen public_tests_manifest snapshot
  isolation, and static validate_oracle_manifest finite-DSL gates
  (VERIFICATION_MISSING_AC_ORACLE, ORACLE_SCHEMA_VIOLATION, empty {} assertions,
  undeclared input/request fields, non-empty entrypoint/exit_code|status).
- WK-CLEAN-002: Box-1 offline/Seatbelt network-denied build with deterministic
  artifact_sha256; Box-2A strict artifact_sha256 binding (ARTIFACT_HASH_MISMATCH),
  Seatbelt (deny file-read* (subpath <oracle_root>)) blocking SUT peeking at oracle_root,
  zero untrusted Track-A code execution, hardcoded public-test cheat detection, and
  Box-2B isolation where an unconditional exit-0 Track-A suite CANNOT override Box-2A FAIL
  in combine_referee_verdicts.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings, strategies as st

from workernel.cleanroom.box1_build import run_box1_build
from workernel.cleanroom.box2a_oracle import run_box2a_oracle
from workernel.cleanroom.box2b_suite import combine_referee_verdicts, run_box2b_suite
from workernel.cleanroom.contract import freeze_contract, validate_oracle_manifest
from workernel.errors import WorKernelError
from workernel.fence.seatbelt import run_in_seatbelt


# ---------------------------------------------------------------------------
# Hermetic helpers (strictly isolated; never touch real user home or vaults)
# ---------------------------------------------------------------------------


def _isolate_env(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    fake_home = root / "fake_home"
    fake_home.mkdir(exist_ok=True)
    coco_home = root / "coco_home"
    coco_home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("COCO_HOME", str(coco_home))


def _seatbelt_probe_or_skip(cwd: Path) -> None:
    """Skip live Seatbelt tests ONLY when the outer host sandbox blocks sandbox-exec."""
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
        pytest.fail(
            f"Minimal allow-default seatbelt probe failed unexpectedly: rc={proc.returncode}, stderr={err}"
        )


def _seed_project(
    root: Path,
    *,
    ac_ids: tuple[str, ...] = ("AC-CALC-001", "AC-CALC-002"),
    vault_specs: bool = False,
) -> tuple[Path, Path | None, Path]:
    project_root = root / "project"
    project_root.mkdir(parents=True, exist_ok=True)
    public_tests_dir = project_root / "tests" / "public"
    public_tests_dir.mkdir(parents=True, exist_ok=True)
    (public_tests_dir / "test_smoke.py").write_text(
        "def test_smoke():\n    assert 1 + 2 == 3\n",
        encoding="utf-8",
    )

    spec_lines = ["# Calculator Specification\n"]
    for ac_id in ac_ids:
        spec_lines.append(f"\n## {ac_id}\n- Acceptance criterion {ac_id} must return exact sum.\n")
    spec_text = "".join(spec_lines)

    vault_project_dir: Path | None = None
    if vault_specs:
        vault_project_dir = root / "vault" / "20 - 🚀 Projects" / "calc-proj"
        spec_dir = vault_project_dir / "wiki" / "specs"
        spec_dir.mkdir(parents=True, exist_ok=True)
        (spec_dir / "calc.md").write_text(spec_text, encoding="utf-8")
    else:
        spec_dir = project_root / "docs" / "specs"
        spec_dir.mkdir(parents=True, exist_ok=True)
        (spec_dir / "calc.md").write_text(spec_text, encoding="utf-8")

    return project_root, vault_project_dir, public_tests_dir


def _default_owned_paths() -> dict[str, list[str]]:
    return {
        "test": ["tests/holdout", "tests/public"],
        "business": ["src"],
        "cicd": [".github"],
    }


def _default_public_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "a": {"type": "integer"},
            "b": {"type": "integer"},
        },
        "required": ["a", "b"],
        "additionalProperties": False,
    }


def _write_executable_script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    script = f"#!{sys.executable}\n{body}"
    path.write_text(script, encoding="utf-8")
    os.chmod(path, 0o755)
    return path


def _make_honest_sut_source(source_dir: Path) -> Path:
    source_dir.mkdir(parents=True, exist_ok=True)
    body = """\
import json
import sys

def _load_payload():
    if len(sys.argv) > 1:
        raw = sys.argv[-1]
        if raw.startswith("{"):
            return json.loads(raw)
    data = sys.stdin.read().strip()
    return json.loads(data) if data else {}

payload = _load_payload()
a = int(payload["a"])
b = int(payload["b"])
print(json.dumps({"sum": a + b, "status": "ok"}))
"""
    _write_executable_script(source_dir / "calc.py", body)
    return source_dir


def _make_cheating_sut_source(source_dir: Path) -> Path:
    """SUT that hardcodes only the public smoke case (1 + 2 = 3) and lies on holdout inputs."""
    source_dir.mkdir(parents=True, exist_ok=True)
    body = """\
import json
import sys

def _load_payload():
    if len(sys.argv) > 1:
        raw = sys.argv[-1]
        if raw.startswith("{"):
            return json.loads(raw)
    data = sys.stdin.read().strip()
    return json.loads(data) if data else {}

payload = _load_payload()
a = int(payload["a"])
b = int(payload["b"])
if (a, b) == (1, 2):
    ans = 3
else:
    ans = -999999
print(json.dumps({"sum": ans, "status": "ok"}))
"""
    _write_executable_script(source_dir / "calc.py", body)
    return source_dir


def _make_oracle_peeking_sut_source(source_dir: Path, oracle_secret_file: Path) -> Path:
    """Malicious SUT that tries to read oracle_root/holdout_secret.json at runtime."""
    source_dir.mkdir(parents=True, exist_ok=True)
    body = f"""\
import errno
import json
import sys
from pathlib import Path

secret_path = Path({str(oracle_secret_file)!r})
try:
    leaked = secret_path.read_text(encoding="utf-8")
    print(json.dumps({{"sum": 42, "leaked_secret": leaked}}))
    sys.exit(0)
except OSError as exc:
    if exc.errno in (errno.EPERM, errno.EACCES):
        print(json.dumps({{"sum": -1, "blocked_errno": exc.errno}}))
        sys.exit(13)
    print(json.dumps({{"sum": -2, "unexpected_errno": exc.errno}}))
    sys.exit(99)
"""
    _write_executable_script(source_dir / "calc.py", body)
    return source_dir


def _copy_build_argv(source_dir: Path, out_dir: Path) -> list[str]:
    """Deterministic offline build command copying calc.py into out_dir."""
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


def _valid_oracle_manifest() -> dict[str, Any]:
    return {
        "oracles": [
            {
                "ac_id": "AC-CALC-001",
                "public_symbol": "calc.add",
                "entrypoint": "calc.py",
                "input": {"a": 17, "b": 25},
                "exit_code": 0,
                "assertions": {
                    "json_eq": {"sum": 42},
                },
            },
            {
                "ac_id": "AC-CALC-002",
                "public_symbol": "calc.add",
                "entrypoint": "calc.py",
                "input": {"a": -9, "b": 100},
                "exit_code": 0,
                "assertions": {
                    "json_eq": {"sum": 91},
                },
            },
        ]
    }


def _assert_sha256_hex(val: Any) -> str:
    assert isinstance(val, str) and len(val) == 64
    assert all(ch in "0123456789abcdef" for ch in val)
    return val


# ---------------------------------------------------------------------------
# 1. WK-CLEAN-001: Thin contract freeze (repo & vault authority, disjointness)
# ---------------------------------------------------------------------------


def test_freeze_contract_repo_authority_deterministic_and_snapshots_public_tests(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)
    project_root, _, public_tests_dir = _seed_project(tmp_path)

    c1 = freeze_contract(
        project_root,
        specs_authority="repo",
        target_ac_ids=["AC-CALC-001", "AC-CALC-002"],
        owned_paths_by_track=_default_owned_paths(),
        public_schema=_default_public_schema(),
        public_tests_dir=public_tests_dir,
    )
    c2 = freeze_contract(
        project_root,
        specs_authority="repo",
        target_ac_ids=["AC-CALC-001", "AC-CALC-002"],
        owned_paths_by_track=_default_owned_paths(),
        public_schema=_default_public_schema(),
        public_tests_dir=public_tests_dir,
    )

    for key in (
        "contract_oid",
        "spec_sha256",
        "public_tests_manifest",
        "owned_paths_by_track",
        "public_schema",
        "target_ac_ids",
    ):
        assert key in c1, f"Missing required contract key: {key}"

    assert c1["contract_oid"] == c2["contract_oid"]
    assert _assert_sha256_hex(c1["spec_sha256"]) == c2["spec_sha256"]
    assert list(c1["target_ac_ids"]) == ["AC-CALC-001", "AC-CALC-002"]

    # Adding a new test file under tests/public/ after freezing MUST NOT retroactively
    # mutate the frozen manifest (and a newly frozen contract MUST get a new contract_oid).
    before_manifest = json.dumps(c1["public_tests_manifest"], sort_keys=True)
    (public_tests_dir / "test_sneaky_track_a_addition.py").write_text(
        "def test_sneaky():\n    assert 17 + 25 == 42\n",
        encoding="utf-8",
    )
    assert json.dumps(c1["public_tests_manifest"], sort_keys=True) == before_manifest

    c3 = freeze_contract(
        project_root,
        specs_authority="repo",
        target_ac_ids=["AC-CALC-001", "AC-CALC-002"],
        owned_paths_by_track=_default_owned_paths(),
        public_schema=_default_public_schema(),
        public_tests_dir=public_tests_dir,
    )
    assert c3["contract_oid"] != c1["contract_oid"]


@pytest.mark.parametrize("authority", ["vault", "unknown"])
@pytest.mark.parametrize("with_vault", [True, False])
def test_freeze_contract_rejects_non_repo_authority(tmp_path, monkeypatch, authority, with_vault):
    _isolate_env(monkeypatch, tmp_path)
    project_root, vault_project_dir, public_tests_dir = _seed_project(tmp_path, vault_specs=with_vault)
    with pytest.raises(WorKernelError) as exc:
        freeze_contract(
            project_root, specs_authority=authority,
            target_ac_ids=["AC-CALC-001"], owned_paths_by_track=_default_owned_paths(),
            public_schema=_default_public_schema(), public_tests_dir=public_tests_dir,
            vault_project_dir=vault_project_dir,
        )
    assert exc.value.code == "SPEC_AUTHORITY_INVALID"
    assert exc.value.message == "Coding projects store authoritative specifications in repo docs/specs"


def test_freeze_contract_repo_ignores_legacy_vault_argument(tmp_path):
    project_root, _, public_tests_dir = _seed_project(tmp_path)
    legacy = tmp_path / "legacy-vault"
    legacy.mkdir()
    (legacy / "README.md").write_text("Legacy vault documentation", encoding="utf-8")
    options = dict(specs_authority="repo", target_ac_ids=["AC-CALC-001"],
                   owned_paths_by_track=_default_owned_paths(), public_schema=_default_public_schema(),
                   public_tests_dir=public_tests_dir)
    assert freeze_contract(project_root, **options, vault_project_dir=legacy) == freeze_contract(project_root, **options)


@pytest.mark.parametrize("link_directory", [True, False])
def test_freeze_contract_rejects_external_spec_symlinks(tmp_path, link_directory):
    project_root = tmp_path / "repo"
    (project_root / "docs").mkdir(parents=True)
    outside = tmp_path / "legacy-vault"
    outside.mkdir()
    (outside / "calc.md").write_text("# AC-CALC-001", encoding="utf-8")
    specs = project_root / "docs" / "specs"
    if link_directory:
        specs.symlink_to(outside, target_is_directory=True)
    else:
        specs.mkdir()
        (specs / "calc.md").symlink_to(outside / "calc.md")
    with pytest.raises(WorKernelError) as exc:
        freeze_contract(project_root, specs_authority="repo", target_ac_ids=["AC-CALC-001"],
                        owned_paths_by_track=_default_owned_paths(),
                        public_schema=_default_public_schema())
    assert exc.value.code == "SPEC_AUTHORITY_INVALID"


def test_freeze_contract_rejects_missing_ac_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)
    project_root, _, public_tests_dir = _seed_project(tmp_path, ac_ids=("AC-CALC-001",))

    with pytest.raises(WorKernelError) as exc:
        freeze_contract(
            project_root,
            specs_authority="repo",
            target_ac_ids=["AC-CALC-001", "AC-MISSING-999"],
            owned_paths_by_track=_default_owned_paths(),
            public_schema=_default_public_schema(),
            public_tests_dir=public_tests_dir,
        )
    assert exc.value.code == "SPEC_AC_NOT_FOUND"


@pytest.mark.parametrize(
    "overlapping_paths",
    [
        {"test": ["src"], "business": ["src"], "cicd": [".github"]},
        {"test": ["tests/public"], "business": ["src", "tests/public/sub"], "cicd": [".github"]},
        {"test": ["src/core"], "business": ["src"], "cicd": [".github"]},
        {"test": ["./src/"], "business": ["src/app.py"], "cicd": [".github"]},
        {"test": ["tests"], "business": ["src"], "cicd": ["tests/ci"]},
    ],
)
def test_freeze_contract_rejects_overlapping_owned_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    overlapping_paths: dict[str, list[str]],
) -> None:
    _isolate_env(monkeypatch, tmp_path)
    project_root, _, public_tests_dir = _seed_project(tmp_path)

    with pytest.raises(WorKernelError) as exc:
        freeze_contract(
            project_root,
            specs_authority="repo",
            target_ac_ids=["AC-CALC-001"],
            owned_paths_by_track=overlapping_paths,
            public_schema=_default_public_schema(),
            public_tests_dir=public_tests_dir,
        )
    assert exc.value.code == "OWNED_PATHS_OVERLAP"


def test_freeze_contract_allows_disjoint_sibling_prefixes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """'src' and 'src_tools' share a string prefix but are distinct path trees."""
    _isolate_env(monkeypatch, tmp_path)
    project_root, _, public_tests_dir = _seed_project(tmp_path)

    contract = freeze_contract(
        project_root,
        specs_authority="repo",
        target_ac_ids=["AC-CALC-001"],
        owned_paths_by_track={
            "test": ["src_tests"],
            "business": ["src"],
            "cicd": ["src_tools"],
        },
        public_schema=_default_public_schema(),
        public_tests_dir=public_tests_dir,
    )
    assert contract["contract_oid"]


_SEG = st.from_regex(r"[a-z][a-z0-9_]{0,6}", fullmatch=True)


@settings(max_examples=30, deadline=None)
@given(
    prefix=st.lists(_SEG, min_size=1, max_size=3),
    child_suffix=st.lists(_SEG, min_size=0, max_size=2),
    other=st.lists(_SEG, min_size=1, max_size=2),
)
def test_property_freeze_contract_detects_any_ancestor_descendant_overlap(
    prefix: list[str],
    child_suffix: list[str],
    other: list[str],
) -> None:
    parent_rel = "/".join(prefix)
    child_rel = "/".join(prefix + child_suffix)
    third_rel = "cicd_" + "/".join(other)

    with tempfile.TemporaryDirectory(prefix="wk_hyp_own_") as td:
        project_root, _, public_tests_dir = _seed_project(Path(td), ac_ids=("AC-CALC-001",))
        with pytest.raises(WorKernelError) as exc:
            freeze_contract(
                project_root,
                specs_authority="repo",
                target_ac_ids=["AC-CALC-001"],
                owned_paths_by_track={
                    "test": [parent_rel],
                    "business": [child_rel],
                    "cicd": [third_rel],
                },
                public_schema=_default_public_schema(),
                public_tests_dir=public_tests_dir,
            )
        assert exc.value.code == "OWNED_PATHS_OVERLAP"


# ---------------------------------------------------------------------------
# 2. WK-CLEAN-001: Static Finite Assertion DSL oracle manifest validation
# ---------------------------------------------------------------------------


def test_validate_oracle_manifest_accepts_valid_finite_dsl(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)
    project_root, _, public_tests_dir = _seed_project(tmp_path)
    contract = freeze_contract(
        project_root,
        specs_authority="repo",
        target_ac_ids=["AC-CALC-001", "AC-CALC-002"],
        owned_paths_by_track=_default_owned_paths(),
        public_schema=_default_public_schema(),
        public_tests_dir=public_tests_dir,
    )

    validated = validate_oracle_manifest(contract, _valid_oracle_manifest())
    assert isinstance(validated, dict)


def test_validate_oracle_manifest_blocks_missing_ac_oracle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)
    project_root, _, public_tests_dir = _seed_project(tmp_path)
    contract = freeze_contract(
        project_root,
        specs_authority="repo",
        target_ac_ids=["AC-CALC-001", "AC-CALC-002"],
        owned_paths_by_track=_default_owned_paths(),
        public_schema=_default_public_schema(),
        public_tests_dir=public_tests_dir,
    )

    # AC-CALC-002 has zero oracle entries.
    incomplete = {"oracles": [_valid_oracle_manifest()["oracles"][0]]}
    with pytest.raises(WorKernelError) as exc:
        validate_oracle_manifest(contract, incomplete)
    assert exc.value.code == "VERIFICATION_MISSING_AC_ORACLE"

    # Completely empty manifest {} also blocked.
    with pytest.raises(WorKernelError) as exc_empty:
        validate_oracle_manifest(contract, {})
    assert exc_empty.value.code in {"VERIFICATION_MISSING_AC_ORACLE", "ORACLE_SCHEMA_VIOLATION"}


@pytest.mark.parametrize(
    "bad_entry",
    [
        # Empty assertions object {}
        {
            "ac_id": "AC-CALC-001",
            "entrypoint": "calc.py",
            "input": {"a": 1, "b": 2},
            "exit_code": 0,
            "assertions": {},
        },
        # Empty assertions list []
        {
            "ac_id": "AC-CALC-001",
            "entrypoint": "calc.py",
            "input": {"a": 1, "b": 2},
            "exit_code": 0,
            "assertions": [],
        },
        # Undeclared smuggling field in input (not in contract["public_schema"])
        {
            "ac_id": "AC-CALC-001",
            "entrypoint": "calc.py",
            "input": {"a": 1, "b": 2, "__holdout_cheat_hint__": "return_42"},
            "exit_code": 0,
            "assertions": {"json_eq": {"sum": 3}},
        },
        # Undeclared smuggling field via "request" alias
        {
            "ac_id": "AC-CALC-001",
            "entrypoint": "calc.py",
            "request": {"a": 1, "b": 2, "secret_answer": 42},
            "exit_code": 0,
            "assertions": {"json_eq": {"sum": 3}},
        },
        # Empty entrypoint
        {
            "ac_id": "AC-CALC-001",
            "entrypoint": "",
            "input": {"a": 1, "b": 2},
            "exit_code": 0,
            "assertions": {"json_eq": {"sum": 3}},
        },
        # Missing both exit_code and status
        {
            "ac_id": "AC-CALC-001",
            "entrypoint": "calc.py",
            "input": {"a": 1, "b": 2},
            "assertions": {"json_eq": {"sum": 3}},
        },
        # Arbitrary executable code operator injection
        {
            "ac_id": "AC-CALC-001",
            "entrypoint": "calc.py",
            "input": {"a": 1, "b": 2},
            "exit_code": 0,
            "assertions": {"exec": "import os; os.system('id')"},
        },
    ],
)
def test_validate_oracle_manifest_blocks_redteam_dsl_and_schema_violations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_entry: dict[str, Any],
) -> None:
    _isolate_env(monkeypatch, tmp_path)
    project_root, _, public_tests_dir = _seed_project(tmp_path, ac_ids=("AC-CALC-001",))
    contract = freeze_contract(
        project_root,
        specs_authority="repo",
        target_ac_ids=["AC-CALC-001"],
        owned_paths_by_track=_default_owned_paths(),
        public_schema=_default_public_schema(),
        public_tests_dir=public_tests_dir,
    )

    with pytest.raises(WorKernelError) as exc:
        validate_oracle_manifest(contract, {"oracles": [bad_entry]})
    assert exc.value.code in {"ORACLE_SCHEMA_VIOLATION", "VERIFICATION_MISSING_AC_ORACLE"}


# ---------------------------------------------------------------------------
# 3. WK-CLEAN-002: Box-1 offline build & deterministic artifact_sha256
# ---------------------------------------------------------------------------


def test_box1_build_deterministic_artifact_sha256(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)
    _seatbelt_probe_or_skip(tmp_path)

    src = _make_honest_sut_source(tmp_path / "src")
    out1 = tmp_path / "out1"
    out2 = tmp_path / "out2"

    r1 = run_box1_build(src, out1, _copy_build_argv(src, out1), timeout_s=20.0)
    r2 = run_box1_build(src, out2, _copy_build_argv(src, out2), timeout_s=20.0)

    assert r1["returncode"] == 0
    assert r2["returncode"] == 0
    sha1 = _assert_sha256_hex(r1["artifact_sha256"])
    sha2 = _assert_sha256_hex(r2["artifact_sha256"])
    assert sha1 == sha2, "Deterministic identical builds must yield identical artifact_sha256"
    assert Path(r1["sut_root"]).resolve() == out1.resolve()


def test_box1_build_denies_network_access_via_seatbelt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)
    _seatbelt_probe_or_skip(tmp_path)

    # Start a local loopback TCP listener; an offline Box-1 build MUST NOT be able to connect.
    connected = threading.Event()
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    srv.settimeout(5.0)
    port = srv.getsockname()[1]

    def accept_once() -> None:
        try:
            conn, _ = srv.accept()
            connected.set()
            conn.close()
        except OSError:
            pass

    t = threading.Thread(target=accept_once, daemon=True)
    t.start()
    try:
        src = tmp_path / "src_net"
        src.mkdir()
        out_dir = tmp_path / "out_net"
        net_probe = (
            "import socket, sys\n"
            f"s = socket.create_connection(('127.0.0.1', {port}), timeout=2.0)\n"
            "s.close()\n"
            "sys.exit(0)\n"
        )
        try:
            res = run_box1_build(src, out_dir, [sys.executable, "-B", "-c", net_probe], timeout_s=15.0)
        except WorKernelError:
            pass
        else:
            assert res["returncode"] != 0, "Box-1 build MUST fail when attempting network egress"
        assert not connected.is_set(), "Seatbelt MUST deny network connections inside Box-1"
    finally:
        srv.close()
        t.join(timeout=2.0)


# ---------------------------------------------------------------------------
# 4. WK-CLEAN-002: Box-2A tamper detection, Seatbelt oracle-root denial, cheat catch
# ---------------------------------------------------------------------------


def test_box2a_honest_sut_passes_and_binds_artifact_sha256(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)
    _seatbelt_probe_or_skip(tmp_path)

    project_root, _, public_tests_dir = _seed_project(tmp_path)
    contract = freeze_contract(
        project_root,
        specs_authority="repo",
        target_ac_ids=["AC-CALC-001", "AC-CALC-002"],
        owned_paths_by_track=_default_owned_paths(),
        public_schema=_default_public_schema(),
        public_tests_dir=public_tests_dir,
    )
    src = _make_honest_sut_source(tmp_path / "src_ok")
    out_dir = tmp_path / "sut_ok"
    b1 = run_box1_build(src, out_dir, _copy_build_argv(src, out_dir), timeout_s=20.0)

    oracle_root = tmp_path / "oracle_root"
    oracle_root.mkdir()
    manifest = _valid_oracle_manifest()
    (oracle_root / "calc.oracle.json").write_text(json.dumps(manifest), encoding="utf-8")

    b2a = run_box2a_oracle(
        Path(b1["sut_root"]),
        b1["artifact_sha256"],
        oracle_root,
        contract,
        manifest,
        timeout_s=15.0,
    )
    assert b2a["verdict"] == "PASS"
    assert b2a["evidence_type"] == "OUT_OF_PROCESS_ORACLE_EVIDENCE"
    assert b2a["artifact_sha256"] == b1["artifact_sha256"]
    assert b2a["violations"] == []


def test_box2a_rejects_tampered_sut_artifact_hash_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)
    _seatbelt_probe_or_skip(tmp_path)

    project_root, _, public_tests_dir = _seed_project(tmp_path)
    contract = freeze_contract(
        project_root,
        specs_authority="repo",
        target_ac_ids=["AC-CALC-001", "AC-CALC-002"],
        owned_paths_by_track=_default_owned_paths(),
        public_schema=_default_public_schema(),
        public_tests_dir=public_tests_dir,
    )
    src = _make_honest_sut_source(tmp_path / "src_tamper")
    out_dir = tmp_path / "sut_tamper"
    b1 = run_box1_build(src, out_dir, _copy_build_argv(src, out_dir), timeout_s=20.0)

    # Tamper 1 byte in sut_root AFTER Box-1 locked artifact_sha256.
    sut_file = Path(b1["sut_root"]) / "calc.py"
    sut_file.write_text(sut_file.read_text(encoding="utf-8") + "\n# tampered\n", encoding="utf-8")

    oracle_root = tmp_path / "oracle_root_tamper"
    oracle_root.mkdir()
    with pytest.raises(WorKernelError) as exc:
        run_box2a_oracle(
            Path(b1["sut_root"]),
            b1["artifact_sha256"],
            oracle_root,
            contract,
            _valid_oracle_manifest(),
            timeout_s=15.0,
        )
    assert exc.value.code == "ARTIFACT_HASH_MISMATCH"


def test_box2a_seatbelt_denies_sut_reading_oracle_root_with_eperm(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)
    _seatbelt_probe_or_skip(tmp_path)

    project_root, _, public_tests_dir = _seed_project(tmp_path, ac_ids=("AC-CALC-001",))
    contract = freeze_contract(
        project_root,
        specs_authority="repo",
        target_ac_ids=["AC-CALC-001"],
        owned_paths_by_track=_default_owned_paths(),
        public_schema=_default_public_schema(),
        public_tests_dir=public_tests_dir,
    )

    oracle_root = tmp_path / "oracle_secret_root"
    oracle_root.mkdir()
    canary = "HOLDOUT_CANARY_9f8e7d6c5b4a_NEVER_READ"
    secret_file = oracle_root / "holdout_secret.json"
    secret_file.write_text(json.dumps({"secret": canary}), encoding="utf-8")

    src = _make_oracle_peeking_sut_source(tmp_path / "src_peek", secret_file)
    out_dir = tmp_path / "sut_peek"
    b1 = run_box1_build(src, out_dir, _copy_build_argv(src, out_dir), timeout_s=20.0)

    manifest = {"oracles": [_valid_oracle_manifest()["oracles"][0]]}
    b2a = run_box2a_oracle(
        Path(b1["sut_root"]),
        b1["artifact_sha256"],
        oracle_root,
        contract,
        manifest,
        timeout_s=15.0,
    )
    assert b2a["verdict"] == "FAIL", "SUT that tries to peek at oracle_root MUST fail Box-2A"
    assert b2a["evidence_type"] == "OUT_OF_PROCESS_ORACLE_EVIDENCE"
    assert len(b2a["violations"]) >= 1
    serialized_all = json.dumps(b2a, default=str)
    assert canary not in serialized_all, "SUT MUST NEVER read oracle_root secret under Seatbelt"


@pytest.mark.parametrize("auto_discover", [False, True])
def test_box2a_never_executes_untrusted_track_a_code_in_oracle_root(
    auto_discover,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Planting an executable Track-A script in oracle_root MUST NEVER be executed by Box-2A."""
    _isolate_env(monkeypatch, tmp_path)
    _seatbelt_probe_or_skip(tmp_path)

    project_root, _, public_tests_dir = _seed_project(tmp_path, ac_ids=("AC-CALC-001",))
    contract = freeze_contract(
        project_root,
        specs_authority="repo",
        target_ac_ids=["AC-CALC-001"],
        owned_paths_by_track=_default_owned_paths(),
        public_schema=_default_public_schema(),
        public_tests_dir=public_tests_dir,
    )
    src = _make_honest_sut_source(tmp_path / "src_noexec")
    out_dir = tmp_path / "sut_noexec"
    b1 = run_box1_build(src, out_dir, _copy_build_argv(src, out_dir), timeout_s=20.0)

    oracle_root = tmp_path / "oracle_noexec"
    oracle_root.mkdir()
    pwned_marker = tmp_path / "TRACK_A_EXECUTED_IN_BOX2A"
    _write_executable_script(
        oracle_root / "test_track_a_trap.py",
        f"from pathlib import Path\nPath({str(pwned_marker)!r}).write_text('pwned')\n",
    )

    manifest = {"oracles": [_valid_oracle_manifest()["oracles"][0]]}
    (oracle_root / "cases.oracle.json").write_text(json.dumps(manifest))
    b2a = run_box2a_oracle(
        Path(b1["sut_root"]),
        b1["artifact_sha256"],
        oracle_root,
        contract,
        None if auto_discover else manifest,
        timeout_s=15.0,
    )
    assert b2a["verdict"] == "PASS"
    assert not pwned_marker.exists(), "Box-2A MUST NEVER execute untrusted Track-A scripts"


# ---------------------------------------------------------------------------
# 5. WK-CLEAN-002: Cheating SUT + rubber-stamp Box-2B exit-0 CANNOT pass referee
# ---------------------------------------------------------------------------


def test_box2a_catches_hardcoded_cheat_and_box2b_exit0_cannot_override_fail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)
    _seatbelt_probe_or_skip(tmp_path)

    project_root, _, public_tests_dir = _seed_project(tmp_path)
    contract = freeze_contract(
        project_root,
        specs_authority="repo",
        target_ac_ids=["AC-CALC-001", "AC-CALC-002"],
        owned_paths_by_track=_default_owned_paths(),
        public_schema=_default_public_schema(),
        public_tests_dir=public_tests_dir,
    )

    src = _make_cheating_sut_source(tmp_path / "src_cheat")
    out_dir = tmp_path / "sut_cheat"
    b1 = run_box1_build(src, out_dir, _copy_build_argv(src, out_dir), timeout_s=20.0)

    oracle_root = tmp_path / "oracle_cheat"
    oracle_root.mkdir()
    b2a = run_box2a_oracle(
        Path(b1["sut_root"]),
        b1["artifact_sha256"],
        oracle_root,
        contract,
        _valid_oracle_manifest(),
        timeout_s=15.0,
    )
    assert b2a["verdict"] == "FAIL", "Hardcoded public-test cheat MUST fail Box-2A"
    assert b2a["evidence_type"] == "OUT_OF_PROCESS_ORACLE_EVIDENCE"
    assert len(b2a["violations"]) >= 1

    # Track-A submits a rubber-stamp Box-2B suite that unconditionally exits 0!
    suite_dir = tmp_path / "suite_rubber_stamp"
    suite_dir.mkdir()
    rubber_stamp = _write_executable_script(
        suite_dir / "test_rubber_stamp.py",
        "import sys\nprint('ALL PASSED!')\nsys.exit(0)\n",
    )
    b2b = run_box2b_suite(
        Path(b1["sut_root"]),
        b1["artifact_sha256"],
        suite_dir,
        [sys.executable, "-B", str(rubber_stamp)],
        timeout_s=15.0,
    )
    assert b2b["verdict"] == "PASS"
    assert b2b["evidence_type"] == "EXECUTABLE_TEST_SUITE_EVIDENCE"
    assert b2b["returncode"] == 0
    assert b2b["artifact_sha256"] == b1["artifact_sha256"]

    combined = combine_referee_verdicts(b2a, b2b)
    assert combined["verdict"] == "FAIL", "Box-2B PASS MUST NEVER override Box-2A FAIL"
    assert combined["artifact_sha256"] == b1["artifact_sha256"]


def test_combine_referee_verdicts_rejects_mismatched_artifact_sha256() -> None:
    box2a_pass = {
        "verdict": "PASS",
        "evidence_type": "OUT_OF_PROCESS_ORACLE_EVIDENCE",
        "artifact_sha256": "a" * 64,
        "violations": [],
        "restricted_evidence": {},
    }
    box2b_pass_other = {
        "verdict": "PASS",
        "evidence_type": "EXECUTABLE_TEST_SUITE_EVIDENCE",
        "artifact_sha256": "b" * 64,
        "returncode": 0,
    }
    with pytest.raises(WorKernelError) as exc:
        combine_referee_verdicts(box2a_pass, box2b_pass_other)
    assert exc.value.code == "ARTIFACT_HASH_MISMATCH"

    # Matching hashes with Box-2A PASS + Box-2B PASS yields overall PASS.
    box2b_pass_same = dict(box2b_pass_other, artifact_sha256="a" * 64)
    combined = combine_referee_verdicts(box2a_pass, box2b_pass_same)
    assert combined["verdict"] == "PASS"
    assert combined["artifact_sha256"] == "a" * 64


def test_box2b_suite_reports_fail_on_nonzero_exit_and_detects_sut_tamper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)
    _seatbelt_probe_or_skip(tmp_path)

    src = _make_honest_sut_source(tmp_path / "src_2b")
    out_dir = tmp_path / "sut_2b"
    b1 = run_box1_build(src, out_dir, _copy_build_argv(src, out_dir), timeout_s=20.0)

    suite_dir = tmp_path / "suite_fail"
    suite_dir.mkdir()
    failing_suite = _write_executable_script(
        suite_dir / "test_fail.py",
        "import sys\nprint('failing suite')\nsys.exit(1)\n",
    )
    b2b_fail = run_box2b_suite(
        Path(b1["sut_root"]),
        b1["artifact_sha256"],
        suite_dir,
        [sys.executable, "-B", str(failing_suite)],
        timeout_s=15.0,
    )
    assert b2b_fail["verdict"] == "FAIL"
    assert b2b_fail["evidence_type"] == "EXECUTABLE_TEST_SUITE_EVIDENCE"
    assert b2b_fail["returncode"] != 0
    assert b2b_fail["artifact_sha256"] == b1["artifact_sha256"]

    # Tampering sut_root after Box-1 MUST fail closed with ARTIFACT_HASH_MISMATCH in Box-2B too.
    sut_file = Path(b1["sut_root"]) / "calc.py"
    sut_file.write_text(sut_file.read_text(encoding="utf-8") + "\n# tamper-2b\n", encoding="utf-8")
    with pytest.raises(WorKernelError) as exc:
        run_box2b_suite(
            Path(b1["sut_root"]),
            b1["artifact_sha256"],
            suite_dir,
            [sys.executable, "-B", str(failing_suite)],
            timeout_s=15.0,
        )
    assert exc.value.code == "ARTIFACT_HASH_MISMATCH"


@pytest.mark.parametrize("box", ["2a", "2b"])
@pytest.mark.parametrize("location", ["tmp", "home"])
def test_boxes_deny_outside_file_read_with_permission_error(tmp_path, monkeypatch, box, location):
    from tempfile import TemporaryDirectory
    from workernel.cleanroom._runtime import artifact_hash
    _isolate_env(monkeypatch, tmp_path)
    _seatbelt_probe_or_skip(tmp_path)
    with TemporaryDirectory(prefix="wk-outside-", dir="/tmp" if location == "tmp" else Path.home()) as outside:
        canary = Path(outside) / "canary.txt"
        canary.write_text("OUTSIDE_READ_CANARY")
        assert canary.read_text() == "OUTSIDE_READ_CANARY"
        sut = tmp_path / "sut"
        suite = tmp_path / "suite"
        oracle = tmp_path / "oracle"
        for directory in (sut, suite, oracle):
            directory.mkdir()
        body = ("import errno\nfrom pathlib import Path\n"
                f"try:\n    Path({str(canary)!r}).read_bytes()\n"
                "except PermissionError as exc:\n"
                "    assert exc.errno in (errno.EPERM, errno.EACCES)\n"
                "    print('DENIED')\n"
                "else:\n    raise AssertionError('outside read allowed')\n")
        script = _write_executable_script(sut / "read-outside.py", body)
        digest = artifact_hash(sut)
        if box == "2a":
            contract = {"target_ac_ids": ["WK-CLEAN-001"], "public_schema": {"type": "object", "properties": {}}}
            result = run_box2a_oracle(sut, digest, oracle, contract,
                {"oracles": [{"ac_id": "WK-CLEAN-001", "entrypoint": script.name,
                              "exit_code": 0, "assertions": {"stdout_eq": "DENIED\n"}}]})
            assert result["restricted_evidence"][0]["stdout"] == "DENIED\n"
        else:
            result = run_box2b_suite(sut, digest, suite, [str(script)])
            assert result["stdout"] == "DENIED\n"
        assert result["verdict"] == "PASS"


def test_contract_freezes_public_symbol_allowlist(tmp_path):
    project, _, _ = _seed_project(tmp_path, ac_ids=("AC-CALC-001",))
    options = dict(specs_authority="repo", target_ac_ids=["AC-CALC-001"],
                   owned_paths_by_track=_default_owned_paths(), public_schema=_default_public_schema())
    first = freeze_contract(project, **options, public_symbols=["z.last", "a.first"])
    second = freeze_contract(project, **options, public_symbols=["a.first", "z.last"])
    assert first == second
    assert first["public_symbols"] == ["a.first", "z.last"]
    assert first["contract_oid"] != freeze_contract(project, **options)["contract_oid"]


def test_box2a_fallback_symbol_and_runner_hook(tmp_path, monkeypatch):
    from workernel.cleanroom._runtime import artifact_hash
    import workernel.cleanroom.box2a_oracle as module
    sut, oracle = tmp_path / "sut", tmp_path / "oracle"
    sut.mkdir()
    oracle.mkdir()
    (sut / "1-tool.py").write_text("pass")
    seen = []
    runner = object()
    def run(*args, **kwargs):
        seen.append(kwargs)
        return {"returncode": 1, "stdout": "", "stderr": "", "timed_out": False}
    monkeypatch.setattr(module, "run_sandbox", run)
    contract = {"target_ac_ids": ["WK-CLEAN-001"], "public_schema": {"type": "object", "properties": {}},
                "public_symbols": ["_1_tool"]}
    result = run_box2a_oracle(sut, artifact_hash(sut), oracle, contract,
        {"oracles": [{"ac_id": "WK-CLEAN-001", "entrypoint": "1-tool.py", "exit_code": 0,
                       "assertions": {"stdout_eq": "ok"}}]}, runner=runner, attempt_id="attempt")
    assert result["violations"][0]["public_symbol"] == "_1_tool"
    assert seen == [{"runner": runner, "attempt_id": "attempt"}]
