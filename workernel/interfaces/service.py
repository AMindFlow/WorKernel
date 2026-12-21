"""Shared CLI/MCP operations over the existing kernel and immutable ledger."""

import hashlib
import inspect
import json
import os
import re
import sqlite3
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

from workernel.cleanroom.box1_build import run_box1_build
from workernel.cleanroom.box2a_oracle import run_box2a_oracle
from workernel.cleanroom.box2b_suite import combine_referee_verdicts, run_box2b_suite
from workernel.cleanroom.contract import freeze_contract
from workernel.cleanroom.feedback import (
    build_sanitized_feedback, mint_public_evidence, validate_blind_review_routing,
)
from workernel.errors import WorKernelError
from workernel.fence.enclave import verify_approval_receipt
from workernel.fence.home_layout import init_coco_home
from workernel.fence.projection import _content, project_workspace, scan_tree_manifest
from workernel.kernel.git_bare import PrivateBareRepo, _execute
from workernel.kernel.state_machine import KernelStateMachine
from workernel.kernel.storage import RuntimeStore
from workernel.probes.runner import run_doctor
from workernel.runner.runner import ZeroOrphanRunner
from workernel.vault.atomic_publish import _open_directory, _read_file, atomic_publish_exclusive
from workernel.vault.fencing import RemoteLeaseFencer
from workernel.vault.jcs import jcs_sha256
from workernel.vault.ledger import VaultLedger, _component, resolve_project_vault_root

CANONICAL_OPERATIONS = (
    "doctor", "project.init", "contract.freeze", "wave.dispatch", "attempt.seal",
    "candidate.verify", "approval.verify", "checkpoint.sync", "recovery.resume",
)


def error_envelope(operation, exc):
    return {"ok": False, "operation": operation, "error_code": exc.code,
            "message": str(exc), "details": exc.details}


class WorKernelService:
    def __init__(self, coco_home=None):
        self.coco_home = Path(coco_home or os.environ.get("COCO_HOME") or
                              Path.home() / ".agents/.coco").expanduser().absolute()

    def dispatch(self, operation, payload=None):
        if operation not in CANONICAL_OPERATIONS:
            raise WorKernelError("UNKNOWN_OPERATION", "Unknown kernel operation")
        payload = {} if payload is None else payload
        if not isinstance(payload, dict):
            raise WorKernelError("INVALID_PAYLOAD", "Operation payload must be a JSON object")
        handler = getattr(self, operation.replace(".", "_"))
        try:
            inspect.signature(handler).bind(**payload)
        except TypeError as exc:
            raise WorKernelError("INVALID_PAYLOAD", "Missing or unexpected operation arguments") from exc
        try:
            return handler(**payload)
        except WorKernelError:
            raise
        except (TypeError, ValueError, KeyError, AttributeError) as exc:
            raise WorKernelError("INVALID_PAYLOAD", "Invalid operation argument or document") from exc
        except (OSError, sqlite3.Error, subprocess.SubprocessError) as exc:
            raise WorKernelError("OPERATION_FAILED", "Operation could not complete",
                                 {"error_type": type(exc).__name__}) from exc

    def call(self, operation, payload=None):
        try:
            return {"ok": True, "operation": operation,
                    "result": self.dispatch(operation, payload)}
        except WorKernelError as exc:
            return error_envelope(operation, exc)

    @contextmanager
    def _store(self):
        init_coco_home(self.coco_home)
        store = RuntimeStore(self.coco_home / "workernel/runtime.db")
        try:
            yield store
        finally:
            store.close()

    def _bare(self, project_slug):
        return self.coco_home / "workernel/repos" / (_component(project_slug) + ".git")

    def _fenced_marker(self, project_slug):
        return self.coco_home / "workernel/fenced" / f"{_component(project_slug)}.json"

    def _check_fenced(self, project_slug):
        if os.path.lexists(self._fenced_marker(project_slug)):
            raise WorKernelError("FENCED_LOST_OWNERSHIP", "This local project has lost ownership")

    @staticmethod
    def _ledger(vault_root, project_slug, privacy_tier, cloud_vault_path=None):
        return VaultLedger(vault_root, project_slug, privacy_tier=privacy_tier,
                           cloud_vault_path=cloud_vault_path)

    def doctor(self, *, full_probes=False, check_mount=()):
        if type(full_probes) is not bool or not isinstance(check_mount, (list, tuple)):
            raise WorKernelError("INVALID_PAYLOAD", "Expected probe flag and mount path array")
        report = run_doctor(full_probes=full_probes, check_mount=check_mount)
        paths = {name: self.coco_home / name for name in ("config.json", "workernel", "credentials")}
        home_exists = self.coco_home.is_dir() and not any(
            path.is_symlink() for path in (self.coco_home, *self.coco_home.parents))
        present = {name: home_exists and not path.is_symlink() and
                   (path.is_file() if name == "config.json" else path.is_dir())
                   for name, path in paths.items()}
        report["control_plane"] = {
            "coco_home": str(self.coco_home), "exists": home_exists,
            "status": "present" if all(present.values()) else "uninitialized",
            "paths": {name: {"path": str(path), "exists": present[name]}
                      for name, path in paths.items()},
        }
        return report

    def project_init(self, *, project_slug, privacy_tier, cloud_vault_path,
                     repo_root=None, local_private_vault_path=None,
                     repo_privacy_tier=None, vault_privacy_tier=None, remote_url=None):
        bare = self._bare(project_slug)
        vault = resolve_project_vault_root(
            privacy_tier, cloud_vault_path=cloud_vault_path, coco_home=self.coco_home,
            local_private_vault_path=local_private_vault_path,
            repo_privacy_tier=repo_privacy_tier, vault_privacy_tier=vault_privacy_tier)
        with self._store():
            if not bare.exists():
                if repo_root is not None:
                    PrivateBareRepo.mirror_from_source(repo_root, bare)
                else:
                    bare.mkdir(mode=0o700)
                    _execute(["init", "--bare", "--template=", str(bare)])
        return {"project_slug": project_slug, "coco_home": str(self.coco_home),
                "bare_repo": str(bare), "vault_root": str(vault), "privacy_tier": privacy_tier}

    def contract_freeze(self, *, project_root, specs_authority, target_ac_ids,
                        owned_paths_by_track, public_schema, public_tests_dir=None,
                        vault_project_dir=None, public_symbols=None):
        return freeze_contract(
            project_root, specs_authority=specs_authority, target_ac_ids=target_ac_ids,
            owned_paths_by_track=owned_paths_by_track, public_schema=public_schema,
            public_tests_dir=public_tests_dir, vault_project_dir=vault_project_dir,
            public_symbols=public_symbols)

    def wave_dispatch(self, *, project_slug, contract_oid, requested_mode, host_evidence,
                      tracks, tasks, lease_ttl_s=60, hard_deadline_s=300):
        _component(project_slug)
        self._check_fenced(project_slug)
        if not isinstance(host_evidence, dict):
            raise WorKernelError("INVALID_PAYLOAD", "Host evidence must be an object")
        if (not isinstance(tracks, list) or not tracks or
                any(track not in {"test", "business", "cicd"} for track in tracks)):
            raise WorKernelError("INVALID_TRACK", "Expected canonical wave tracks")
        if not isinstance(tasks, list) or any(not isinstance(task, dict) for task in tasks):
            raise WorKernelError("INVALID_PAYLOAD", "Tasks must be an object array")
        with self._store() as store:
            kernel = KernelStateMachine(store)
            with store.transaction():
                wave = kernel.create_wave(project_slug, contract_oid, requested_mode, host_evidence, tracks)
                attempts = []
                for task in tasks:
                    _component(task["attempt_id"])
                    kernel.create_attempt(wave["wave_id"], task["task_id"], task["track"], task["attempt_id"])
                    attempts.append(kernel.activate_attempt(task["attempt_id"], lease_ttl_s, hard_deadline_s))
        return {"wave": wave, "attempts": attempts}

    def attempt_seal(self, *, attempt_id, project_slug, base_commit, workspace_dir,
                     owned_paths, message, base_manifest=None):
        self._check_fenced(project_slug)
        sealed = self.coco_home / "workernel/sealed" / _component(attempt_id)
        bare = self._bare(project_slug)
        with self._store() as store:
            kernel = KernelStateMachine(store)
            with store.transaction() as conn:
                attempt = kernel._attempt(conn, attempt_id)
                project = conn.execute("SELECT project_id FROM waves WHERE wave_id=?",
                                       (attempt["wave_id"],)).fetchone()[0]
                if project != project_slug:
                    raise WorKernelError("PROJECT_BINDING_MISMATCH", "Attempt belongs to another project")
            if base_manifest is None:
                with tempfile.TemporaryDirectory(prefix="wk-baseline-") as directory:
                    workspace = project_workspace(bare, base_commit, Path(directory).resolve(), attempt["track"])
                    base_manifest = scan_tree_manifest(workspace)
            return kernel.harvest_attempt(
                attempt_id, ZeroOrphanRunner(store, self.coco_home), bare, base_commit,
                workspace_dir, sealed, base_manifest, owned_paths, message)

    def candidate_verify(self, *, project_slug, candidate_oid, source_dir, out_dir,
                         build_argv, oracle_root, contract, suite_dir, suite_argv,
                         vault_root, privacy_tier="cloud-ok", oracle_manifest=None,
                         review_attestation=None, cloud_vault_path=None, timeout_s=60):
        if not isinstance(candidate_oid, str) or re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", candidate_oid) is None:
            raise WorKernelError("INVALID_PAYLOAD", "Expected a full candidate Git object ID")
        if review_attestation is not None:
            if not isinstance(review_attestation, dict):
                raise WorKernelError("INVALID_PAYLOAD", "Review attestation must be an object")
            if review_attestation.get("verdict") not in {"APPROVED", "REJECTED"}:
                raise WorKernelError("PUBLIC_EVIDENCE_INVALID", "Invalid review verdict")
            validate_blind_review_routing(review_attestation.get("author_family"),
                                         review_attestation.get("reviewer_family"),
                                         review_attestation.get("reviewer_model"))
        bare = self._bare(project_slug)
        if bare.exists():
            try:
                _execute(["cat-file", "-e", f"{candidate_oid}^{{commit}}"], cwd=bare)
            except subprocess.CalledProcessError as exc:
                raise WorKernelError("CANDIDATE_NOT_FOUND", "Candidate commit is missing") from exc
            with tempfile.TemporaryDirectory(prefix="wk-candidate-") as td:
                snap_root = project_workspace(bare, candidate_oid, Path(td).resolve(), "test")
                # Inodes and timestamps differ across projections; bind Git content and modes.
                source = _content(scan_tree_manifest(Path(source_dir).resolve()))
                roots = [snap_root, *(p for p in snap_root.rglob("*") if p.is_dir())]
                if not any(source == _content(scan_tree_manifest(root)) for root in roots):
                    raise WorKernelError("CANDIDATE_SOURCE_MISMATCH", "Source differs from candidate commit")
        build = run_box1_build(source_dir, out_dir, build_argv, timeout_s=timeout_s, oracle_root=oracle_root)
        artifact = build["artifact_sha256"]
        if build["returncode"] != 0 or build["timed_out"]:
            return {"verdict": "FAIL", "artifact_sha256": artifact,
                    "sanitized_feedback": build_sanitized_feedback([]), "public_evidence_path": None}
        oracle = run_box2a_oracle(build["sut_root"], artifact, oracle_root, contract,
                                 oracle_manifest, timeout_s=timeout_s)
        suite = run_box2b_suite(build["sut_root"], artifact, suite_dir, suite_argv,
                               timeout_s=timeout_s, oracle_root=oracle_root)
        verdict = combine_referee_verdicts(oracle, suite)
        feedback = build_sanitized_feedback(oracle["violations"],
                                            allowed_public_symbols=contract.get("public_symbols"))
        if verdict["verdict"] == "FAIL" or (review_attestation is not None and
                                            review_attestation.get("verdict") == "REJECTED"):
            return {"verdict": "FAIL", "artifact_sha256": artifact,
                    "sanitized_feedback": feedback, "public_evidence_path": None}
        evidence = mint_public_evidence(project_slug, candidate_oid, artifact, oracle, suite,
                                        sanitized_feedback=[], review_attestation=review_attestation)
        path = self._ledger(vault_root, project_slug, privacy_tier,
                            cloud_vault_path).publish_public_evidence(evidence)
        return {"verdict": "PASS", "artifact_sha256": artifact, "sanitized_feedback": [],
                "public_evidence": evidence, "public_evidence_sha256": evidence["public_evidence_sha256"],
                "public_evidence_path": str(path)}

    def approval_verify(self, *, approval, pubkey_pem_path, project_slug,
                        expected_candidate_oid=None, expected_public_evidence_sha256=None,
                        expected_action=None, publish=False, vault_root=None,
                        privacy_tier="cloud-ok", cloud_vault_path=None):
        if type(publish) is not bool:
            raise WorKernelError("INVALID_PAYLOAD", "Publish must be a boolean")
        if isinstance(approval, str):
            p = Path(approval)
            fd = _open_directory(p.parent)
            try:
                approval = json.loads(_read_file(fd, p.name))
            finally:
                os.close(fd)
        if not isinstance(approval, dict):
            raise WorKernelError("INVALID_PAYLOAD", "Approval must be an object")
        verified = verify_approval_receipt(
            approval, pubkey_pem_path, expected_candidate_oid=expected_candidate_oid,
            expected_public_evidence_sha256=expected_public_evidence_sha256,
            expected_action=expected_action)
        if verified["project_slug"] != project_slug:
            raise WorKernelError("APPROVAL_BINDING_MISMATCH", "Approval belongs to another project")
        path = None
        if publish:
            ledger = self._ledger(vault_root, project_slug, privacy_tier, cloud_vault_path)
            digest = verified["public_evidence_sha256"]
            name = f"EV-pub-{digest}.json"
            ledger.verify_local_integrity({name: digest})
            fd = _open_directory(ledger.ledger_root / "evidence")
            try:
                content = _read_file(fd, name)
            finally:
                os.close(fd)
            if hashlib.sha256(content).hexdigest() != digest:
                raise WorKernelError("CORRUPT_HASH_MISMATCH", "Referenced public evidence changed")
            evidence = json.loads(content)
            if (evidence.get("project_slug") != project_slug or
                    evidence.get("candidate_oid") != verified["candidate_oid"]):
                raise WorKernelError("APPROVAL_BINDING_MISMATCH", "Approval and public evidence bindings differ")
            path = ledger.publish_approval(approval)
        return {"verified": True, "approval_path": str(path) if path is not None else None,
                **{key: verified[key] for key in ("signer_tier", "candidate_oid", "public_evidence_sha256")}}

    def checkpoint_sync(self, *, project_slug, repo_dir, remote_url, machine_id,
                        vault_root, checkpoint, lease_epoch, expected_lease_oid=None,
                        privacy_tier="cloud-ok", worktree_dir=None, cloud_vault_path=None):
        self._check_fenced(project_slug)
        ledger = self._ledger(vault_root, project_slug, privacy_tier, cloud_vault_path)
        path = ledger.publish_checkpoint(checkpoint)
        digest = jcs_sha256(checkpoint)
        ledger.verify_local_integrity({path.name: digest})
        fencer = RemoteLeaseFencer(repo_dir, remote_url, project_slug, machine_id)
        candidate_oid = checkpoint.get("candidate_oid")
        bare = self._bare(project_slug)
        if (isinstance(candidate_oid, str) and
                re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", candidate_oid) and bare.exists()):
            try:
                _execute(["cat-file", "-e", f"{candidate_oid}^{{commit}}"], cwd=bare)
            except subprocess.CalledProcessError:
                pass  # No locally available candidate to publish.
            else:
                candidate_fencer = RemoteLeaseFencer(bare, remote_url, project_slug, machine_id)
                ref = f"refs/coco/candidates/{_component(project_slug)}/{candidate_oid}"
                candidate_fencer._git("push", "--porcelain", remote_url, f"{candidate_oid}:{ref}")
        try:
            lease = fencer.acquire_or_renew_lease(expected_lease_oid, lease_epoch=lease_epoch,
                                                 checkpoint_ref=path.stem, checkpoint_sha256=digest)
        except WorKernelError as exc:
            if exc.code == "FENCED_LOST_OWNERSHIP":
                try:
                    marker = self._fenced_marker(project_slug)
                    fd = _open_directory(marker.parent, create=True)
                    os.close(fd)
                    atomic_publish_exclusive(marker, b'{"state":"FENCED_LOST_OWNERSHIP"}')
                finally:
                    with self._store() as store:
                        ZeroOrphanRunner(store, self.coco_home).recover_orphaned_rooms()
            raise
        current = ledger.render_current_md(checkpoint)
        context = ledger.export_coco_context(worktree_dir) if worktree_dir is not None else None
        return {"lease": lease, "checkpoint_path": str(path), "checkpoint_sha256": digest,
                "current_md_path": str(current), "coco_context_dir": str(context) if context else None}

    def recovery_resume(self, *, project_slug, repo_dir, remote_url, machine_id,
                        vault_root, privacy_tier="cloud-ok", cloud_vault_path=None):
        with self._store() as store:
            reaped = ZeroOrphanRunner(store, self.coco_home).recover_orphaned_rooms()
        if any(room["live_tasks"] != 0 for room in reaped):
            raise WorKernelError("QUARANTINED_DIRTY", "Room cleanup could not be proven")
        fencer = RemoteLeaseFencer(repo_dir, remote_url, project_slug, machine_id)
        oid = fencer._refs(fencer.lease_ref).get(fencer.lease_ref)
        if oid is None:
            raise WorKernelError("REMOTE_LEASE_NOT_FOUND", "No remote project lease")
        lease = fencer._read(oid)
        ledger = self._ledger(vault_root, project_slug, privacy_tier, cloud_vault_path)
        try:
            if lease.get("project_slug") != project_slug:
                raise ValueError("Remote project differs")
            name = _component(lease["checkpoint_ref"])
            if not name.startswith("CP-"):
                name = "CP-" + name
            if not name.endswith(".json"):
                name += ".json"
            fd = _open_directory(ledger.ledger_root / "checkpoints")
            try:
                content = _read_file(fd, name)
            finally:
                os.close(fd)
            if hashlib.sha256(content).hexdigest() != lease["checkpoint_sha256"]:
                raise ValueError("Checkpoint bytes differ")
            checkpoint = json.loads(content)
            if not isinstance(checkpoint, dict):
                raise ValueError("Expected checkpoint object")
            ledger._binding(checkpoint)
        except (ValueError, KeyError, OSError) as exc:
            raise WorKernelError("CORRUPT_HASH_MISMATCH", "Remote checkpoint is missing or corrupt") from exc
        candidate_recoverable = False
        if "candidate_oid" in checkpoint:
            candidate_oid = checkpoint["candidate_oid"]
            if (not isinstance(candidate_oid, str) or
                    re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", candidate_oid) is None):
                raise WorKernelError("CANDIDATE_NOT_RECOVERABLE", "Invalid checkpoint candidate")
            ref = f"refs/coco/candidates/{_component(project_slug)}/{candidate_oid}"
            if fencer._refs(ref).get(ref) != candidate_oid:
                raise WorKernelError("CANDIDATE_NOT_RECOVERABLE", "Remote candidate is missing")
            try:
                fencer._git("fetch", "--no-tags", remote_url, f"{ref}:{ref}")
                fencer._git("cat-file", "-e", f"{candidate_oid}^{{commit}}")
            except WorKernelError as exc:
                raise WorKernelError("CANDIDATE_NOT_RECOVERABLE", "Remote candidate cannot be fetched") from exc
            candidate_recoverable = True
        return {"candidate_recoverable": candidate_recoverable, "orphaned_rooms_reaped": reaped, "live_tasks": 0, "remote_lease": lease,
                "checkpoint": checkpoint, "resumable": True, "next_step": checkpoint.get("next_step"),
                "diagnostic_notes": ["CURRENT.md is a human projection; recovery ignores its contents and conflicts."]}


_DESCRIPTIONS = (
    "Measure platform and control-plane health without initialization.",
    "Initialize a private project runtime and resolve its Vault privacy tier.",
    "Freeze specifications, ownership and public test contracts.",
    "Dispatch a wave and activate task attempts under host admission gates.",
    "Reap rooms and seal a quiescent attempt into the private repository.",
    "Run isolated build and referees, publishing only sanitized public evidence.",
    "Verify signed approval bindings and optionally publish the receipt.",
    "Publish an immutable checkpoint, remote lease and read-only context.",
    "Reap orphaned rooms and resume from a hash-verified remote checkpoint.",
)
TOOL_DEFINITIONS = []
for _operation, _description in zip(CANONICAL_OPERATIONS, _DESCRIPTIONS):
    _parameters = inspect.signature(getattr(WorKernelService, _operation.replace(".", "_"))).parameters
    TOOL_DEFINITIONS.append({
        "name": _operation, "description": _description,
        "inputSchema": {"type": "object", "properties": {key: {} for key in _parameters if key != "self"},
                        "required": [key for key, value in _parameters.items()
                                     if key != "self" and value.default is inspect.Parameter.empty],
                        "additionalProperties": False},
    })
