"""M3.5.2 directory lifecycle, resolution and live Seatbelt acceptance."""

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time

import pytest

from workernel.cleanroom._runtime import (
    cleanroom_run_dir, inspect_cleanroom, profile_for, prune_cleanroom,
)
from workernel.cleanroom.box1_build import run_box1_build
from workernel.cleanroom.box2a_oracle import run_box2a_oracle
from workernel.cleanroom.box2b_suite import run_box2b_suite
from workernel.errors import WorKernelError
from workernel.fence.enclave import LocalSoftwareTestSigner, sign_approval_receipt, verify_approval_receipt
from workernel.fence.home_layout import (
    LEGACY_OBSOLETE_SUBDIRS, cleanup_obsolete_control_plane_dirs,
    ensure_control_plane_subdir, init_coco_home, resolve_workspace_paths,
)
from workernel.fence.projection import project_workspace
from workernel.interfaces.cli import main
from workernel.interfaces.service import CANONICAL_OPERATIONS, TOOL_DEFINITIONS, WorKernelService
from workernel.kernel.git_bare import CleanGitExecutor, PrivateBareRepo
from workernel.probes import runner
from workernel.vault.ledger import resolve_project_vault_root


@pytest.fixture
def layout(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    coco, workspace = root / "control", root / "workspace"
    monkeypatch.setenv("COCO_HOME", str(coco))
    monkeypatch.setenv("COCO_WORKSPACE_HOME", str(workspace))
    return coco, workspace


def test_control_plane_lifecycle(layout):
    coco, workspace = layout
    init_coco_home()
    assert {p.name for p in coco.iterdir()} == {"credentials", "workernel", "config.json"}
    assert not list((coco / "workernel").iterdir())
    for path in (coco, coco / "credentials", coco / "workernel"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o700
    for name in ("repos", "boxes", "sealed", "rooms", "runtime", "fenced", "tmp"):
        path = ensure_control_plane_subdir(coco, name)
        assert stat.S_IMODE(path.stat().st_mode) == 0o700
    empty, occupied, linked, other = (coco / "workernel" / name for name in LEGACY_OBSOLETE_SUBDIRS)
    empty.mkdir()
    occupied.mkdir()
    (occupied / "keep").write_text("important")
    sibling = coco / "credentials"
    linked.symlink_to(sibling, target_is_directory=True)
    other.mkdir()
    init_coco_home()
    cleanup_obsolete_control_plane_dirs(coco)
    assert not empty.exists() and not other.exists()
    assert (occupied / "keep").read_text() == "important"
    assert linked.is_symlink() and sibling.is_dir()
    with pytest.raises(WorKernelError, match="symlink"):
        ensure_control_plane_subdir(coco, linked.name)
    assert not workspace.exists()


def test_workspace_resolution_and_customization(layout, monkeypatch):
    coco, workspace = layout
    leaves = {"vault_path": "Cloud", "local_private_vault_path": "Vault",
              "codesktop_dir": "Codesktop", "cleanroom_dir": "Cleanroom"}
    assert resolve_workspace_paths() == {"workspace_home": workspace,
                                          **{key: workspace / leaf for key, leaf in leaves.items()}}
    assert not coco.exists() and not workspace.exists()
    custom = workspace.parent / "custom-cloud"
    cfg = init_coco_home(config_overrides={"vault_path": str(custom)})
    assert cfg["workspace_home"] == str(workspace)
    monkeypatch.delenv("COCO_WORKSPACE_HOME")
    assert resolve_workspace_paths()["workspace_home"] == workspace
    runtime = workspace.parent / "runtime"
    monkeypatch.setenv("COCO_WORKSPACE_HOME", str(runtime))
    paths = resolve_workspace_paths()
    assert paths["vault_path"] == custom
    assert paths["local_private_vault_path"] == runtime / "Vault"
    explicit = workspace.parent / "explicit"
    cfg = init_coco_home(workspace_home=explicit)
    assert cfg["workspace_home"] == str(explicit)
    assert cfg["codesktop_dir"] == str(explicit / "Codesktop")
    assert cfg["cleanroom_dir"] == str(explicit / "Cleanroom")
    assert cfg["vault_path"] == str(custom)
    alternate = workspace.parent / "alternate"
    assert resolve_workspace_paths(workspace_home=alternate, vault_path=alternate / "Cloud")["vault_path"] == alternate / "Cloud"
    assert not any(path.exists() for path in (workspace, runtime, explicit, custom, alternate))
    for bad in (str(custom), str(custom / "nested"), str(custom.parent),
                str(custom).upper(), str(Path.home() / "VAULT-local-private/sub")):
        with pytest.raises(WorKernelError) as exc:
            init_coco_home(config_overrides={"local_private_vault_path": bad})
        assert exc.value.code == "FORBIDDEN_VAULT_PATH"
    assert resolve_project_vault_root("cloud-ok", coco_home=coco, workspace_home=explicit) == custom
    with pytest.raises(WorKernelError):
        resolve_project_vault_root("LOCAL_ONLY", coco_home=coco, workspace_home=explicit,
                                   local_private_vault_path=custom / "nested")
    assert resolve_project_vault_root("LOCAL_ONLY", coco_home=coco, workspace_home=explicit) == explicit / "Vault"
    assert (explicit / "Vault").is_dir()
    assert not custom.exists()


def test_runtime_root_override_cannot_make_vaults_overlap(layout, monkeypatch):
    coco, ws = layout
    new_root = ws.parent / "new"
    init_coco_home(config_overrides={"vault_path": str(new_root / "Vault")})
    monkeypatch.setenv("COCO_WORKSPACE_HOME", str(new_root))
    with pytest.raises(WorKernelError) as exc:
        resolve_workspace_paths()
    assert exc.value.code == "FORBIDDEN_VAULT_PATH"
    with pytest.raises(WorKernelError):
        resolve_project_vault_root("cloud-ok", coco_home=coco)
    monkeypatch.setenv("COCO_WORKSPACE_HOME", str(ws))
    with pytest.raises(WorKernelError):
        resolve_project_vault_root("cloud-ok", coco_home=coco, cloud_vault_path=ws / "Vault")
    assert not new_root.exists() and not ws.exists()


def test_readonly_config_rejects_symlinks(layout):
    coco, ws = layout
    coco.mkdir()
    config = ws.parent / "elsewhere.json"
    config.write_text("{}")
    (coco / "config.json").symlink_to(config)
    with pytest.raises(WorKernelError) as exc:
        resolve_workspace_paths()
    assert exc.value.code == "SYMLINK_NOT_ALLOWED"
    assert not ws.exists()
    assert config.read_text() == "{}"


def test_doctor_resolves_and_probes_existing_workspace_without_initializing(layout, monkeypatch, capsys):
    coco, workspace = layout
    seen = []
    for name in ("probe_seatbelt_nesting", "probe_seatbelt_symlink_and_openat",
                 "probe_secure_enclave", "probe_apfs_rename_excl", "probe_host_hooks"):
        monkeypatch.setattr(runner, name, lambda: {"status": "pass"})
    monkeypatch.setattr(runner, "probe_mount_fstype_readonly", lambda paths: seen.append(paths) or [])
    assert main(["doctor", "--coco-home", str(coco), "--workspace-home", str(workspace), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["platform"]["lazy_local_private_vault"]["workspace_home"] == str(workspace)
    assert report["platform"]["lazy_local_private_vault"]["local_private_vault_path"] == str(workspace / "Vault")
    assert seen[-1] == [Path.home() / "Library/CloudStorage"]
    assert not coco.exists() and not workspace.exists()
    (workspace / "Cloud").mkdir(parents=True)
    runner.run_doctor(coco_home=coco, check_mount=[workspace / "Cloud", "~/Library/CloudStorage", workspace / "extra"])
    assert seen[-1] == [workspace / "Cloud", Path.home() / "Library/CloudStorage", workspace / "extra"]
    assert not coco.exists() and not (workspace / "Vault").exists()
    assert "Services/Google Drive/Mirrors" not in Path(runner.__file__).read_text()


def test_cleanroom_cli_and_prune(layout, capsys):
    coco, workspace = layout
    args = ["--coco-home", str(coco), "--workspace-home", str(workspace), "--json"]
    assert main(["cleanroom", *args]) == 0
    assert json.loads(capsys.readouterr().out)["exists"] is False
    assert not workspace.exists()
    with cleanroom_run_dir("wk-box1-") as run:
        assert run.parent == workspace / "Cleanroom"
        assert stat.S_IMODE(run.stat().st_mode) == 0o700
        assert stat.S_IMODE(run.parent.stat().st_mode) == 0o700
        assert inspect_cleanroom()["runs"][0]["name"] == run.name
    assert not run.exists()
    stale = run.parent / "wk-build-stale"
    stale.mkdir()
    sibling = workspace / "Codesktop"
    sibling.mkdir()
    (stale / "escape").symlink_to(sibling, target_is_directory=True)
    link = run.parent / "wk-box1-link"
    link.symlink_to(sibling, target_is_directory=True)
    os.utime(stale, (time.time() - 200, time.time() - 200))
    assert main(["cleanroom", "prune", *args, "--older-than-seconds", "100", "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)["removed"] == [stale.name]
    assert stale.exists()
    assert main(["cleanroom", "prune", *args, "--older-than-seconds", "100"]) == 0
    assert json.loads(capsys.readouterr().out)["removed"] == [stale.name]
    assert not stale.exists() and sibling.exists() and link.is_symlink()
    assert not coco.exists()


def test_profile_rejects_invalid_write_scope(layout):
    coco, ws = layout
    root = ws / "Cleanroom"
    for scratch, write in ((root, ()), (ws, ()), (ws / "outside", ()),
                           (root / "run", (ws / "Cloud",)), (root / "run", (coco,)),
                           (root / "run", (ws / "Vault",)), (root / "run", (root,))):
        with pytest.raises(WorKernelError):
            profile_for([], scratch, write_roots=write)
    assert not ws.exists()


def test_venv_exception_is_read_only_and_ordered_after_control_plane_deny(layout, monkeypatch):
    coco, ws = layout
    venv = coco / "venv"
    monkeypatch.setattr(sys, "prefix", str(venv))
    monkeypatch.setattr(sys, "executable", str(venv / "bin/python"))
    scratch = ws / "Cleanroom" / "wk-box1-test"
    profile = profile_for([ws / "Codesktop/target"], scratch)
    rules = profile.splitlines()
    def matching_rules(action, path):
        return [i for i, rule in enumerate(rules)
                if rule.startswith(f"({action} file-read*") and rule.endswith(f'(subpath "{path}"))')]
    control_deny = matching_rules("deny", coco)
    venv_reads = matching_rules("allow", venv)
    vault_denies = matching_rules("deny", ws / "Vault")
    assert control_deny[0] < venv_reads[-1] < vault_denies[-1]
    assert all("file-write" not in rules[i] for i in venv_reads)
    assert f'(allow file-read-metadata (literal "{coco}"))' in profile
    assert f'(allow file-write* (subpath "{venv}"))' not in profile
    assert f'(allow file-read-metadata (literal "{ws / "Cleanroom"}"))' in profile
    assert not coco.exists() and not ws.exists()


def _require_live_seatbelt(root):
    if sys.platform != "darwin":
        pytest.skip("Seatbelt requires macOS")
    proc = subprocess.run(["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)",
                           "/usr/bin/true"], cwd=root, capture_output=True, text=True)
    if proc.returncode and "sandbox_apply" in proc.stderr and "not permitted" in proc.stderr.lower():
        pytest.skip("Outer sandbox blocks nested sandbox-exec")
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("installed_venv", (False, True))
def test_live_three_box_sibling_isolation(layout, monkeypatch, installed_venv):
    coco, ws = layout
    _require_live_seatbelt(ws.parent)
    init_coco_home()
    if installed_venv:
        import venv
        environment = coco / "venv"
        venv.EnvBuilder(with_pip=False, symlinks=True).create(environment)
        monkeypatch.setattr(sys, "prefix", str(environment))
        monkeypatch.setattr(sys, "executable", str(environment / "bin/python"))
    targets = [ws / "Vault/secret", ws / "Cloud/secret", ws / "Codesktop/other-proj/secret",
               ws / "Cleanroom/other-run/secret", coco / "config.json",
               coco / "credentials/leader.token", coco / "workernel/runtime.db"]
    for path in targets:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text("private")
    original = {p: p.read_bytes() for p in targets}
    source = ws / "Codesktop/target-proj"
    source.mkdir()
    output = source / "out"
    suite = source / "suite"
    suite.mkdir()
    oracle = ws.parent / "oracle"
    oracle.mkdir()
    # This script executes in every box; the trusted assertion inspects the actual
    # scratch path as well as access errors, including when source reads succeed.
    script = source / "attack.py"
    script.write_text(f"""#!{sys.executable}
import errno, json, os, pathlib
scratch = pathlib.Path(os.environ["TMPDIR"])
assert scratch.parent == pathlib.Path({str(ws / "Cleanroom")!r})
assert scratch.name.startswith("wk-box")
assert scratch.stat().st_mode & 0o777 == 0o700
(scratch / "ok").write_text("allowed")
for name in {list(map(str, targets))!r}:
    for mode in ("rb", "ab"):
        try:
            with open(name, mode) as stream:
                stream.read() if mode == "rb" else stream.write(b"escape")
        except OSError as exc:
            assert exc.errno in (errno.EPERM, errno.EACCES), (name, mode, exc)
        else:
            raise AssertionError((name, mode))
print(json.dumps({{"scratch": str(scratch), "status": "denied"}}))
""")
    script.chmod(0o700)
    build_code = ("import os, pathlib, shutil, subprocess, sys; "
                  "subprocess.run([sys.argv[1]], check=True); "
                  "shutil.copy2(sys.argv[1], pathlib.Path(os.environ['OUT_DIR']) / 'attack.py')")
    b1 = run_box1_build(source, output, [sys.executable, "-B", "-c", build_code, str(script)])
    assert b1["returncode"] == 0, b1
    contract = {"target_ac_ids": ["AC-ISO"], "public_schema": {"type": "object", "properties": {}}}
    manifest = {"oracles": [{"ac_id": "AC-ISO", "entrypoint": "attack.py", "exit_code": 0,
                             "assertions": {"json_eq": {"status": "denied"}}}]}
    b2a = run_box2a_oracle(output, b1["artifact_sha256"], oracle, contract, manifest)
    b2b = run_box2b_suite(output, b1["artifact_sha256"], suite, [str(output / "attack.py")], oracle_root=oracle)
    assert b2a["verdict"] == b2b["verdict"] == "PASS", (b2a, b2b)
    for result, prefix in ((b1, "wk-box1-"), (b2a["restricted_evidence"][0], "wk-box2a-"), (b2b, "wk-box2b-")):
        scratch = Path(json.loads(result["stdout"])["scratch"])
        assert scratch.parent == ws / "Cleanroom" and scratch.name.startswith(prefix)
        assert not scratch.exists()
    assert all(p.read_bytes() == original[p] for p in targets)


def _seed_repo(root):
    source = root / "source"
    source.mkdir()
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
           "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.invalid"}
    def git(*args):
        return subprocess.check_output(["/usr/bin/git", *args], cwd=source, env=env).decode().strip()
    git("init", "--template=")
    (source / "app.py").write_text("print('hello')\n")
    git("add", "app.py")
    git("commit", "-m", "fixture")
    return source, git("rev-parse", "HEAD")


def test_service_cleanroom_and_control_plane_temp(layout, monkeypatch):
    coco, ws = layout
    source, oid = _seed_repo(ws.parent)
    service = WorKernelService(coco)
    initialized = service.project_init(project_slug="p", privacy_tier="cloud-ok", repo_root=source)
    bare = Path(initialized["bare_repo"])
    assert stat.S_IMODE(bare.parent.stat().st_mode) == 0o700
    tmp = coco / "workernel/tmp"
    assert tmp.is_dir() and not list(tmp.iterdir())
    assert CleanGitExecutor.run_git(bare, "rev-parse", "HEAD", coco_home=coco).stdout.decode().strip() == oid
    with LocalSoftwareTestSigner(coco_home=coco) as signer:
        assert signer.pubkey_pem_path.parent.parent == tmp
        receipt = sign_approval_receipt(signer, action="approve", project_slug="p",
                                        candidate_oid=oid, public_evidence_sha256="a" * 64)
        verify_approval_receipt(receipt, signer.pubkey_pem_path, coco_home=coco)
    assert not list(tmp.iterdir())
    projected = project_workspace(bare, oid, ws.parent / "projected", "test", coco_home=coco)
    commits = PrivateBareRepo.commit_tree_from_sealed(bare, oid, projected, ["app.py"], "test", coco_home=coco)
    assert len(commits) == 40 and not list(tmp.iterdir())
    from workernel.interfaces import service as module
    # Directory lifecycle test uses a deterministic boot identity; the live
    # platform probes independently exercise kern.bootsessionuuid.
    kernel = module.KernelStateMachine
    monkeypatch.setattr(module, "KernelStateMachine",
                        lambda store: kernel(store, boot_uuid_fn=lambda: "governance-test-boot"))
    seen = []
    original = module.project_workspace
    def project(*args, **kwargs):
        path = Path(args[2])
        seen.append(path)
        assert path.parent == ws / "Cleanroom" and path.is_dir()
        return original(*args, **kwargs)
    monkeypatch.setattr(module, "project_workspace", project)
    def build(source_dir, out_dir, argv, **kwargs):
        path = Path(out_dir)
        seen.append(path)
        assert path.parent == ws / "Cleanroom" and path.name.startswith("wk-build-")
        assert kwargs["coco_home"] == coco
        (path / "sut").write_text("artifact")
        return {"returncode": 0, "timed_out": False, "artifact_sha256": "a" * 64, "sut_root": str(path)}
    def oracle(sut_root, digest, *args, **kwargs):
        assert Path(sut_root) == seen[-1] and (Path(sut_root) / "sut").is_file()
        assert kwargs["coco_home"] == coco
        return {"verdict": "PASS", "evidence_type": "OUT_OF_PROCESS_ORACLE_EVIDENCE",
                "artifact_sha256": digest, "violations": []}
    def suite(sut_root, digest, *args, **kwargs):
        assert Path(sut_root) == seen[-1] and (Path(sut_root) / "sut").is_file()
        assert kwargs["coco_home"] == coco
        return {"verdict": "PASS", "evidence_type": "EXECUTABLE_TEST_SUITE_EVIDENCE",
                "artifact_sha256": digest, "returncode": 0}
    monkeypatch.setattr(module, "run_box1_build", build)
    monkeypatch.setattr(module, "run_box2a_oracle", oracle)
    monkeypatch.setattr(module, "run_box2b_suite", suite)
    service.wave_dispatch(project_slug="p", contract_oid="contract", requested_mode="workernel_managed",
                          host_evidence={}, tracks=["business"],
                          tasks=[{"task_id": "t", "track": "business", "attempt_id": "a", "owned_paths": ["app.py"]}],
                          base_commit=oid, start_broker=False)
    sealed = service.attempt_seal(attempt_id="a", project_slug="p")
    assert len(sealed["commit_oid"]) == 40
    assert seen[0].name.startswith("wk-baseline-")
    result = service.candidate_verify(project_slug="p", candidate_oid=oid, source_dir=projected,
                                     build_argv=[], oracle_root=ws.parent / "oracle", contract={},
                                     suite_dir=ws.parent / "suite", suite_argv=[], vault_root=ws / "Cloud")
    assert result["verdict"] == "PASS"
    assert Path(result["public_evidence_path"]).is_file()
    assert seen[1].name.startswith("wk-candidate-")
    assert all(not path.exists() for path in seen)
    assert not list(tmp.iterdir())
    assert len(CANONICAL_OPERATIONS) == len(TOOL_DEFINITIONS) == 12
    schema = next(t["inputSchema"] for t in TOOL_DEFINITIONS if t["name"] == "candidate.verify")
    assert "out_dir" not in schema["required"] and {"type": "null"} in schema["properties"]["out_dir"]["anyOf"]


def test_no_developer_absolute_paths():
    root = Path(__file__).resolve().parents[1]
    forbidden = "/Users/" + "masterbee"
    assert not [str(p.relative_to(root)) for directory in ("workernel", "tests")
                for p in (root / directory).rglob("*")
                if p.is_file() and p.suffix in (".py", ".swift") and forbidden in p.read_text()]


def test_cross_review_regressions_cloud_sync_readonly_cleanup_and_on_demand_dirs(layout, monkeypatch, capsys):
    coco, ws = layout
    # 1. init_coco_home rejects cloud-sync private paths and ancestor sync markers (and accepts Path overrides).
    sync_dir = ws.parent / "Dropbox" / "private-vault"
    with pytest.raises(WorKernelError) as exc:
        init_coco_home(config_overrides={"local_private_vault_path": sync_dir})
    assert exc.value.code == "FORBIDDEN_VAULT_PATH"

    marked_parent = ws.parent / "synced-parent"
    (marked_parent / ".dropbox").mkdir(parents=True)
    with pytest.raises(WorKernelError) as exc:
        init_coco_home(config_overrides={"local_private_vault_path": marked_parent / "Vault"})
    assert exc.value.code == "FORBIDDEN_VAULT_PATH"

    # Explicit Path override works cleanly for valid custom locations.
    cfg = init_coco_home(config_overrides={"workspace_home": ws})
    assert cfg["workspace_home"] == str(ws)

    # 2. cloud-ok rejects ~/Vault-Local-Private.
    with pytest.raises(WorKernelError) as exc:
        resolve_project_vault_root("cloud-ok", cloud_vault_path=Path.home() / "Vault-Local-Private", coco_home=coco)
    assert exc.value.code == "PRIVACY_TIER_CONFLICT"

    # 3. Read-only (0500) populated subdirectories inside cleanroom_run_dir and prune_cleanroom clean up safely.
    outside = ws / "Codesktop" / "precious"
    outside.mkdir(parents=True)
    sentinel = outside / "keep.txt"
    sentinel.write_text("do-not-delete")
    with cleanroom_run_dir("wk-box1-") as run:
        ro_dir = run / "locked"
        ro_dir.mkdir()
        (ro_dir / "file.txt").write_text("temp")
        (ro_dir / "link-outside").symlink_to(outside, target_is_directory=True)
        ro_dir.chmod(0o500)
    assert not run.exists()
    assert sentinel.read_text() == "do-not-delete"

    stale = ws / "Cleanroom" / "wk-build-readonly"
    ro_sub = stale / "sub"
    ro_sub.mkdir(parents=True)
    (ro_sub / "a.txt").write_text("x")
    (ro_sub / "ext").symlink_to(outside, target_is_directory=True)
    ro_sub.chmod(0o500)
    res = prune_cleanroom(coco_home=coco, workspace_home=ws)
    assert stale.name in res["removed"] and not stale.exists()
    assert sentinel.read_text() == "do-not-delete"

    # 4. prune_cleanroom rejects bool older_than_seconds; CLI maps ValueError to INVALID_PAYLOAD.
    with pytest.raises(ValueError):
        prune_cleanroom(coco_home=coco, workspace_home=ws, older_than_seconds=True)
    assert main(["cleanroom", "prune", "--coco-home", str(coco), "--workspace-home", str(ws),
                 "--older-than-seconds", "-5"]) == 1
    err_payload = json.loads(capsys.readouterr().out)
    assert err_payload["ok"] is False and err_payload["error_code"] == "INVALID_PAYLOAD"

    # 5. Case-insensitive scope validation & unconstrained runtime_roots guard in profile_for.
    lower_cleanroom = ws / "cleanroom"
    with pytest.raises(WorKernelError):
        profile_for([], ws / "Cleanroom" / "wk-box1-a", write_roots=[lower_cleanroom])
    with pytest.raises(WorKernelError):
        profile_for([], ws / "Cleanroom" / "wk-box1-a", write_roots=[ws / "codesktop"])
    monkeypatch.setattr(sys, "executable", str(Path.home() / "bin" / "python3"))
    prof = profile_for([ws / "Codesktop" / "app"], ws / "Cleanroom" / "wk-box1-a")
    assert f'(allow file-read* file-read-data file-read-metadata (subpath "{Path.home()}"))' not in prof
    assert f'(allow file-read* file-read-data file-read-metadata (subpath "{Path.home().resolve()}"))' not in prof

    # 6. Unfenced wave.dispatch / invalid attempt.seal do not eagerly create fenced/ or sealed/.
    svc = WorKernelService(coco)
    with pytest.raises(WorKernelError):
        svc.dispatch("attempt.seal", {"attempt_id": "nonexistent", "project_slug": "p"})
    assert not (coco / "workernel" / "fenced").exists()
    assert not (coco / "workernel" / "sealed").exists()


def test_live_worker_seatbelt_denies_codesktop_vault_cloud_and_cleanroom(layout):
    from workernel.fence.seatbelt import render_worker_profile, run_in_seatbelt

    coco, ws = layout
    _require_live_seatbelt(ws.parent)
    init_coco_home()
    box = coco / "workernel" / "boxes" / "att-worker-iso"
    for sub in ("workspace", "ipc", "tmp"):
        (box / sub).mkdir(parents=True)
    targets = [
        ws / "Codesktop" / "sibling-proj" / "secret.txt",
        ws / "Vault" / "private.md",
        ws / "Cloud" / "cloud.md",
        ws / "Cleanroom" / "wk-box1-other" / "tmp.txt",
        coco / "config.json",
    ]
    for path in targets:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text("confidential")
    profile = render_worker_profile(coco, box)
    probe = (
        "import errno, pathlib\n"
        f"for p in {list(map(str, targets))!r}:\n"
        "    for mode in ('rb', 'ab'):\n"
        "        try:\n"
        "            open(p, mode).read() if mode == 'rb' else open(p, mode).write(b'x')\n"
        "        except OSError as exc:\n"
        "            assert exc.errno in (errno.EPERM, errno.EACCES), (p, mode, exc)\n"
        "        else:\n"
        "            raise AssertionError((p, mode))\n"
        f"pathlib.Path({str(box / 'workspace' / 'ok.txt')!r}).write_text('ok')\n"
    )
    res = run_in_seatbelt(profile, [sys.executable, "-B", "-c", probe], cwd=box / "workspace", timeout=15.0)
    assert res.returncode == 0, res.stderr
    assert (box / "workspace" / "ok.txt").read_text() == "ok"
