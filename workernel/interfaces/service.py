"""Shared CLI/MCP operations over the existing kernel and immutable ledger."""

import hashlib
import inspect
import json
import os
import re
import sqlite3
import subprocess
from contextlib import contextmanager, nullcontext
from pathlib import Path

from workernel.cleanroom._runtime import cleanroom_run_dir
from workernel.cleanroom.box1_build import run_box1_build
from workernel.cleanroom.box2a_oracle import run_box2a_oracle
from workernel.cleanroom.box2b_suite import combine_referee_verdicts, run_box2b_suite
from workernel.cleanroom.contract import freeze_contract
from workernel.cleanroom.feedback import (
    build_sanitized_feedback, mint_public_evidence, validate_blind_review_routing,
)
from workernel.errors import WorKernelError
from workernel.fence.enclave import verify_approval_receipt
from workernel.fence.home_layout import init_coco_home, resolve_coco_home, ensure_control_plane_subdir
from workernel.fence.projection import _content, project_workspace, scan_tree_manifest
from workernel.kernel.git_bare import PrivateBareRepo, _execute
from workernel.kernel.state_machine import KernelStateMachine
from workernel.kernel.storage import RuntimeStore
from workernel.kernel.wave_coordinator import (
    build_worker_argv, materialize_attempt_box, start_attempt_runtime,
    sync_hook_state_file, start_managed_worker, get_wave_status, wait_for_wave,
    teardown_attempt_runtime, verify_and_strip_coco_context, _alive, _terminate,
)
from workernel.vault.propose import propose_vault_note
from workernel.vault.reader import read_vault_knowledge
from workernel.probes.runner import run_doctor
from workernel.runner.runner import ZeroOrphanRunner
from workernel.vault.atomic_publish import _open_directory, _read_file, atomic_publish_exclusive
from workernel.vault.fencing import RemoteLeaseFencer
from workernel.vault.jcs import jcs_sha256
from workernel.vault.ledger import VaultLedger, _component, resolve_project_vault_root

CANONICAL_OPERATIONS = (
    "doctor", "project.init", "contract.freeze", "wave.dispatch", "wave.status",
    "wave.wait", "attempt.seal",
    "candidate.verify", "approval.verify", "checkpoint.sync", "recovery.resume", "vault.propose", "vault.read",
)


def error_envelope(operation, exc):
    return {"ok": False, "operation": operation, "error_code": exc.code,
            "message": str(exc), "details": exc.details}


class WorKernelService:
    def __init__(self, coco_home=None):
        self.coco_home = resolve_coco_home(coco_home)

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
        name = f"{_component(project_slug)}.json"
        return ensure_control_plane_subdir(self.coco_home, "fenced") / name

    def _check_fenced(self, project_slug):
        fenced_dir = self.coco_home / "workernel/fenced"
        name = f"{_component(project_slug)}.json"
        if os.path.lexists(fenced_dir / name):
            raise WorKernelError("FENCED_LOST_OWNERSHIP", "This local project has lost ownership")

    @staticmethod
    def _ledger(vault_root, project_slug, privacy_tier, cloud_vault_path=None):
        return VaultLedger(vault_root, project_slug, privacy_tier=privacy_tier,
                           cloud_vault_path=cloud_vault_path)

    def doctor(self, *, full_probes=False, check_mount=(), workspace_home=None):
        if type(full_probes) is not bool or not isinstance(check_mount, (list, tuple)):
            raise WorKernelError("INVALID_PAYLOAD", "Expected probe flag and mount path array")
        report = run_doctor(full_probes=full_probes, check_mount=check_mount, coco_home=self.coco_home,
                            workspace_home=workspace_home)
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

    def project_init(self, *, project_slug, privacy_tier, cloud_vault_path=None,
                     repo_root=None, local_private_vault_path=None,
                     repo_privacy_tier=None, vault_privacy_tier=None, remote_url=None):
        bare = self._bare(project_slug)
        vault = resolve_project_vault_root(
            privacy_tier, cloud_vault_path=cloud_vault_path, coco_home=self.coco_home,
            local_private_vault_path=local_private_vault_path,
            repo_privacy_tier=repo_privacy_tier, vault_privacy_tier=vault_privacy_tier)
        with self._store():
            ensure_control_plane_subdir(self.coco_home, "repos")
            if not bare.exists():
                if repo_root is not None:
                    PrivateBareRepo.mirror_from_source(repo_root, bare, coco_home=self.coco_home)
                else:
                    bare.mkdir(mode=0o700)
                    ensure_control_plane_subdir(self.coco_home, f"repos/{bare.name}")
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

    def _stop_worker(self, attempt_id, pid):
        if not _alive(pid):
            return
        config = self.coco_home.resolve() / "workernel/runtime" / _component(attempt_id) / "worker-config.json"
        command = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "command="],
                                 capture_output=True, text=True, check=False)
        if not _alive(pid):
            return
        marker = f"-m workernel.kernel.wave_coordinator --run-worker {config}"
        if command.returncode or marker not in command.stdout.strip():
            raise WorKernelError("RUNTIME_STOP_FAILED", "Worker PID ownership no longer matches")
        _terminate(pid)

    def wave_dispatch(self, *, project_slug, contract_oid, requested_mode, host_evidence,
                      tracks, tasks, lease_ttl_s=60, hard_deadline_s=300,
                      base_commit=None, vault_root=None, privacy_tier="cloud-ok",
                      cloud_vault_path=None, leader_session_id=None, hook_state_file=None,
                      start_broker=True, proxy_config=None, execute_managed=True,
                      worker_runner=None, wait=False, auto_seal=False, worker_timeout_s=60.0):
        # Validate every supplied worker before any dispatch side effects or admission gates.
        if worker_runner is not None:
            build_worker_argv(worker_runner, ".")
        if isinstance(tasks, list):
            for task in tasks:
                if isinstance(task, dict):
                    for key in ("worker", "worker_runner"):
                        if task.get(key) is not None:
                            build_worker_argv(task[key], ".")
        _component(project_slug)
        self._check_fenced(project_slug)
        if not isinstance(host_evidence, dict):
            raise WorKernelError("INVALID_PAYLOAD", "Host evidence must be an object")
        if (not isinstance(tracks, list) or not tracks or
                any(track not in {"test", "business", "cicd"} for track in tracks)):
            raise WorKernelError("INVALID_TRACK", "Expected canonical wave tracks")
        if not isinstance(tasks, list) or any(not isinstance(task, dict) for task in tasks):
            raise WorKernelError("INVALID_PAYLOAD", "Tasks must be an object array")
        if base_commit is not None and (not isinstance(base_commit, str) or not base_commit):
            raise WorKernelError("INVALID_PAYLOAD", "Base commit must be a nonempty commit reference")
        if any(type(value) is not bool for value in (start_broker, execute_managed, wait, auto_seal)):
            raise WorKernelError("INVALID_PAYLOAD", "Dispatch execution flags must be booleans")
        bare = self._bare(project_slug)
        if base_commit is not None or bare.exists():
            try:
                base_commit = _execute(
                    ["rev-parse", "--verify", "--end-of-options", f"{base_commit or 'HEAD'}^{{commit}}"],
                    cwd=bare).stdout.decode("ascii").strip()
            except subprocess.CalledProcessError:
                if base_commit is not None:
                    raise WorKernelError("CANDIDATE_NOT_FOUND", "Base commit is missing")
                # An unborn bare HEAD retains the M3 state-only dispatch path.
        hook_path = str(Path(hook_state_file or self.coco_home / "workernel/hook-state.json").absolute())
        with self._store() as store:
            kernel = KernelStateMachine(store)
            with store.transaction() as conn:
                wave = kernel.create_wave(project_slug, contract_oid, requested_mode, host_evidence, tracks)
                for task in tasks:
                    aid = _component(task["attempt_id"])
                    kernel.create_attempt(wave["wave_id"], task["task_id"], task["track"], aid)
                    kernel.activate_attempt(aid, lease_ttl_s, hard_deadline_s)
                    conn.execute(
                        "INSERT INTO attempt_runtime (attempt_id, wave_id, project_id, track, "
                        "session_id, owned_paths_json, hook_state_file) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (aid, wave["wave_id"], project_slug, task["track"], task.get("session_id"),
                         json.dumps(task.get("owned_paths", [])), hook_path))
            try:
                for task in tasks:
                    aid = task["attempt_id"]
                    if base_commit is not None:
                        runtime = materialize_attempt_box(
                            self.coco_home, bare, base_commit, aid, task["track"],
                            vault_root, project_slug, privacy_tier, cloud_vault_path)
                        with store.transaction() as conn:
                            conn.execute(
                                "UPDATE attempt_runtime SET base_commit=?, box_dir=?, workspace_dir=?, "
                                "coco_context_manifest_json=?, materialized=1 WHERE attempt_id=?",
                                (base_commit, runtime["box_dir"], runtime["workspace_dir"],
                                 runtime["coco_context_manifest_json"], aid))
                        start_attempt_runtime(store, self.coco_home, aid,
                                              start_broker=start_broker, proxy_config=proxy_config)
                sync_hook_state_file(store, self.coco_home, hook_path, leader_session_id)
                for task in tasks:
                    worker = task.get("worker") or task.get("worker_runner") or worker_runner
                    if (base_commit is not None and execute_managed and worker is not None
                            and wave["effective_modes"][task["track"]] == "workernel_managed"):
                        start_managed_worker(
                            store, self.coco_home, task["attempt_id"], worker,
                            wait=wait, auto_seal=auto_seal, worker_timeout_s=worker_timeout_s)
            except BaseException as exc:
                cleanup_errors = []
                for task in tasks:
                    aid = task["attempt_id"]
                    with store.transaction() as conn:
                        pid = conn.execute("SELECT worker_pid FROM attempt_runtime WHERE attempt_id=?",
                                           (aid,)).fetchone()[0]
                        row = kernel._attempt(conn, aid)
                        if row["status"] in {"CREATED", "ACTIVE"}:
                            kernel._transition(conn, row, row["state_version"], "FAILED")
                    for cleanup in (
                        lambda: self._stop_worker(aid, pid),
                        lambda: teardown_attempt_runtime(store, self.coco_home, aid),
                        lambda: ZeroOrphanRunner(store, self.coco_home).reap_attempt_rooms(aid),
                    ):
                        try:
                            cleanup()
                        except Exception as cleanup_exc:
                            cleanup_errors.append({"attempt_id": aid, "error": str(cleanup_exc)})
                try:
                    sync_hook_state_file(store, self.coco_home, hook_path, leader_session_id)
                except Exception as cleanup_exc:
                    cleanup_errors.append({"attempt_id": None, "error": str(cleanup_exc)})
                if cleanup_errors:
                    raise WorKernelError("RUNTIME_CLEANUP_FAILED", "Dispatch runtime cleanup failed",
                                         {"failures": cleanup_errors}) from exc
                raise
            result = get_wave_status(store, self.coco_home, wave["wave_id"], project_slug)
            with store.transaction() as conn:
                result["attempts"] = [{**kernel._attempt(conn, row["attempt_id"]), **row}
                                      for row in result["attempts"]]
            return {**result, "materialized": base_commit is not None}

    def wave_status(self, *, wave_id, project_slug=None):
        with self._store() as store:
            return get_wave_status(store, self.coco_home, wave_id, project_slug)

    def wave_wait(self, *, wave_id, project_slug=None, timeout_s=60.0, poll_interval_s=0.1):
        with self._store() as store:
            return wait_for_wave(store, self.coco_home, wave_id, project_slug, timeout_s, poll_interval_s)

    def attempt_seal(self, *, attempt_id, project_slug, base_commit=None, workspace_dir=None,
                     owned_paths=None, message="seal attempt", base_manifest=None):
        self._check_fenced(project_slug)
        bare = self._bare(project_slug)
        with self._store() as store:
            kernel = KernelStateMachine(store)
            with store.transaction() as conn:
                attempt = kernel._attempt(conn, attempt_id)
                project = conn.execute("SELECT project_id FROM waves WHERE wave_id=?",
                                       (attempt["wave_id"],)).fetchone()[0]
                if project != project_slug:
                    raise WorKernelError("PROJECT_BINDING_MISMATCH", "Attempt belongs to another project")
                runtime = conn.execute("SELECT * FROM attempt_runtime WHERE attempt_id=?",
                                       (attempt_id,)).fetchone()
            if runtime is not None:
                base_commit = runtime["base_commit"] if base_commit is None else base_commit
                workspace_dir = runtime["workspace_dir"] if workspace_dir is None else workspace_dir
                owned_paths = json.loads(runtime["owned_paths_json"]) if owned_paths is None else owned_paths
            if base_commit is None or workspace_dir is None or owned_paths is None:
                raise WorKernelError("INVALID_PAYLOAD", "Sealing requires a base, workspace and owned paths")
            if runtime is not None:
                if runtime["worker_pid"] is not None and runtime["worker_pid"] != os.getpid():
                    self._stop_worker(attempt_id, runtime["worker_pid"])
                teardown_attempt_runtime(store, self.coco_home, attempt_id)
                ZeroOrphanRunner(store, self.coco_home).reap_attempt_rooms(attempt_id)
                with store.transaction() as conn:
                    if conn.execute("SELECT COUNT(*) FROM active_file_io WHERE attempt_id=?",
                                    (attempt_id,)).fetchone()[0]:
                        raise WorKernelError("FILE_IO_IN_PROGRESS", "Native file I/O lock is held for attempt")
                if runtime["materialized"]:
                    verify_and_strip_coco_context(
                        workspace_dir, json.loads(runtime["coco_context_manifest_json"] or "null"))
            if base_manifest is None:
                with cleanroom_run_dir("wk-baseline-", coco_home=self.coco_home) as directory:
                    workspace = project_workspace(bare, base_commit, directory, attempt["track"],
                                                  coco_home=self.coco_home)
                    base_manifest = scan_tree_manifest(workspace)
            sealed = ensure_control_plane_subdir(self.coco_home, "sealed") / _component(attempt_id)
            result = kernel.harvest_attempt(
                attempt_id, ZeroOrphanRunner(store, self.coco_home), bare, base_commit,
                workspace_dir, sealed, base_manifest, owned_paths, message, coco_home=self.coco_home)
            if runtime is not None:
                with store.transaction() as conn:
                    conn.execute("UPDATE attempt_runtime SET sealed_commit_oid=? WHERE attempt_id=?",
                                 (result["commit_oid"], attempt_id))
                sync_hook_state_file(store, self.coco_home, runtime["hook_state_file"])
            return result

    def vault_propose(self, *, project_slug, scope, slug, action, suggested_target,
                      summary, read_when, body, vault_root=None, privacy_tier="cloud-ok",
                      cloud_vault_path=None, local_private_vault_path=None,
                      source_harness="workernel", source_device="macos-local", created=None,
                      tags=None, forbidden_patterns=None):
        # Budget list entries individually, independent of the publisher's YAML
        # flow/block formatting, so proposals remain safe to expand on review.
        if (isinstance(read_when, list) and isinstance(tags, list)
                and 11 + len(read_when) + len(tags) > 20):
            raise WorKernelError("INVALID_PAYLOAD", "Proposal frontmatter exceeds 20-line budget")
        return propose_vault_note(
            project_slug=project_slug, scope=scope, slug=slug, action=action,
            suggested_target=suggested_target, summary=summary, read_when=read_when, body=body,
            vault_root=vault_root, privacy_tier=privacy_tier, cloud_vault_path=cloud_vault_path,
            local_private_vault_path=local_private_vault_path, source_harness=source_harness,
            source_device=source_device, created=created, tags=tags,
            forbidden_patterns=forbidden_patterns, coco_home=self.coco_home)

    def vault_read(self, *, action="index", repo_root=None, vault_root=None, project_slug=None,
                   privacy_tier=None, cloud_vault_path=None, local_private_vault_path=None,
                   scope="all", rel_path=None, max_lines=200, frontmatter_only=False):
        return read_vault_knowledge(
            action=action, repo_root=repo_root, vault_root=vault_root, project_slug=project_slug,
            privacy_tier=privacy_tier, cloud_vault_path=cloud_vault_path,
            local_private_vault_path=local_private_vault_path,
            coco_home=self.coco_home,
            scope=scope, rel_path=rel_path, max_lines=max_lines, frontmatter_only=frontmatter_only)

    def candidate_verify(self, *, project_slug, candidate_oid, source_dir, out_dir=None,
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
            with cleanroom_run_dir("wk-candidate-", coco_home=self.coco_home) as td:
                snap_root = project_workspace(bare, candidate_oid, td, "test", coco_home=self.coco_home)
                # Inodes and timestamps differ across projections; bind Git content and modes.
                source = _content(scan_tree_manifest(Path(source_dir).resolve()))
                roots = [snap_root, *(p for p in snap_root.rglob("*") if p.is_dir())]
                if not any(source == _content(scan_tree_manifest(root)) for root in roots):
                    raise WorKernelError("CANDIDATE_SOURCE_MISMATCH", "Source differs from candidate commit")
        with (cleanroom_run_dir("wk-build-", coco_home=self.coco_home)
              if out_dir is None else nullcontext(out_dir)) as out_dir:
            build = run_box1_build(source_dir, out_dir, build_argv, timeout_s=timeout_s,
                                   oracle_root=oracle_root, coco_home=self.coco_home)
            artifact = build["artifact_sha256"]
            if build["returncode"] != 0 or build["timed_out"]:
                return {"verdict": "FAIL", "artifact_sha256": artifact,
                        "sanitized_feedback": build_sanitized_feedback([]), "public_evidence_path": None}
            oracle = run_box2a_oracle(build["sut_root"], artifact, oracle_root, contract,
                                     oracle_manifest, timeout_s=timeout_s, coco_home=self.coco_home)
            suite = run_box2b_suite(build["sut_root"], artifact, suite_dir, suite_argv,
                                   timeout_s=timeout_s, oracle_root=oracle_root, coco_home=self.coco_home)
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
            expected_action=expected_action, coco_home=self.coco_home)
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


def _field(kind, description, **constraints):
    return {"type": kind, "description": description, **constraints}


def _strings(description, **constraints):
    return _field("array", description, items={"type": "string"}, **constraints)


def _object(description, properties, *, required=(), additional=False):
    return _field("object", description, properties=properties,
                  required=list(required), additionalProperties=additional)


def _nullable(schema):
    return {"description": schema["description"], "anyOf": [schema, {"type": "null"}]}


_TRACK = _field("string", "Task ownership track.", enum=["test", "business", "cicd"])
_PRIVACY = _field("string", "Project privacy routing policy.", enum=["cloud-ok", "LOCAL_ONLY"])
_JSON = {
    "description": "Application-defined JSON value.",
    "anyOf": [
        {"type": "string"},
        {"type": "number"},
        {"type": "boolean"},
        {"type": "null"},
        {"type": "object", "additionalProperties": True},
        {"type": "array", "items": {"anyOf": [
            {"type": "string"}, {"type": "number"}, {"type": "boolean"},
            {"type": "null"}, {"type": "object", "additionalProperties": True},
        ]}},
    ],
}
# Recursive values are used only for user-defined schema/data maps, never for
# structured kernel payloads, whose fields are enumerated below.
_JSON_OBJECT = _object("Application-defined JSON object.", {}, additional={"$ref": "#/$defs/jsonValue"})
_OWNERSHIP = _object("Relative owned paths per track.", {
    track: _strings(f"Paths owned by the {track} track.") for track in _TRACK["enum"]})
_WORKER = _object("Managed worker command specification.", {
    "driver": _field("string", "Worker command adapter.", enum=["command", "codex", "agy"]),
    "argv": _strings("Direct command argument vector.", minItems=1),
    "prompt": _field("string", "Prompt for the selected agent."),
    "model": _field("string", "Agent model identifier."),
    "provider": _field("string", "Provider identifier, subject to license policy."),
    "reasoning_effort": _field("string", "Reasoning effort accepted by the selected model."),
    "extra_args": _strings("Additional arguments passed to the agent CLI."),
}, required=["driver"])
_PROXY = _object("Per-attempt authenticated loopback proxy policy.", {
    "allowed_hosts": _strings("Allowed HTTPS upstream authorities."),
    "allowed_methods": _strings("Allowed HTTP request methods."),
    "allowed_path_prefixes": _nullable(_strings("Allowed upstream URL path prefixes.")),
    "allowed_models": _nullable(_strings("Allowed upstream model identifiers.")),
    "max_requests": _nullable(_field("integer", "Maximum forwarded requests (or CONNECT tunnel establishments when allow_connect is true).", minimum=0)),
    "degraded_mode": _field("boolean", "Report degraded credential exposure."),
    "allow_connect": _field("boolean", "Allow authenticated HTTPS CONNECT tunnels to allowlisted hosts on port 443 (incompatible with allowed_models/allowed_path_prefixes); default false."),
    "inherit_upstream_proxy": _field("boolean", "Inherit a local HTTP upstream proxy from host proxy environment variables for CONNECT; default true."),
}, required=["allowed_hosts"])
_PUBLIC_SCHEMA = _object("Declarative public input JSON Schema.", {
    "type": {"description": "Declared JSON value type or union of types.", "anyOf": [
        _field("string", "JSON type.", enum=["object", "array", "string", "integer", "number", "boolean", "null"]),
        _field("array", "JSON type union.", minItems=1, items=_field(
            "string", "JSON type.", enum=["object", "array", "string", "integer", "number", "boolean", "null"])),
    ]},
    "properties": _object("Named input property schemas.", {}, additional={"$ref": "#/$defs/publicSchema"}),
    "items": {"description": "Array element schema.", "anyOf": [
        {"type": "object", "$ref": "#/$defs/publicSchema"}, {"type": "boolean"}]},
    "required": _strings("Required input property names."),
    "additionalProperties": {"description": "Additional property permission or value schema.", "anyOf": [
        {"type": "boolean"}, {"type": "object", "$ref": "#/$defs/publicSchema"}]},
    "enum": _field("array", "Allowed input values.", items=_JSON),
}, additional=True)
_CONTRACT = _object("Frozen public verification contract.", {
    "specs_authority": _field("string", "Coding project specification authority (repo docs/specs).", enum=["repo"]),
    "frozen_specs": _object("Specification text by relative path.", {}, additional={"type": "string"}),
    "spec_sha256": _field("string", "Frozen specification digest."),
    "target_ac_ids": _strings("Acceptance criteria covered by the contract."),
    "owned_paths_by_track": _OWNERSHIP,
    "public_schema": _PUBLIC_SCHEMA,
    "public_tests_manifest": _object("Public test digest by relative path.", {}, additional={"type": "string"}),
    "public_symbols": _strings("Symbols permitted in public feedback."),
    "contract_oid": _field("string", "Frozen contract digest."),
})
_APPROVAL = _object("Signed approval receipt including immutable bindings.", {
    key: _field("string", description) for key, description in {
        "signature_alg": "Receipt signature algorithm.", "signer_tier": "Signer provenance tier.",
        "action": "Action authorized by the signer.", "project_slug": "Bound project identifier.",
        "candidate_oid": "Bound candidate commit.", "public_evidence_sha256": "Bound public evidence digest.",
        "restricted_evidence_sha256": "Optional restricted evidence digest.",
        "signature_der_base64": "Base64-encoded DER signature.",
    }.items()
}, additional={"$ref": "#/$defs/jsonValue"})
_APPROVAL["properties"]["signature_alg"]["enum"] = ["ECDSA_P256_SHA256"]
_MANIFEST = _object("Workspace baseline indexed by relative file path.", {}, additional=_object(
    "File snapshot metadata.", {
        "git_mode": _field("string", "Git file mode.", enum=["100644", "100755"]),
        "ino": _field("integer", "File inode."), "size": _field("integer", "File size in bytes."),
        "mtime_ns": _field("integer", "Modification timestamp in nanoseconds."),
        "ctime_ns": _field("integer", "Metadata change timestamp in nanoseconds."),
        "sha256": _field("string", "File content digest."),
    }))
_ORACLES = _object("Declarative private oracle manifest.", {
    "oracles": _field("array", "Acceptance criterion oracle cases.", items=_object("Oracle case.", {
        "ac_id": _field("string", "Contract acceptance criterion identifier."),
        "public_symbol": _field("string", "Symbol safe to mention in feedback."),
        "entrypoint": _field("string", "Relative SUT executable path."),
        "input": _JSON, "request": _JSON,
        "exit_code": _field("integer", "Expected process exit code."),
        "status": _field("string", "Expected output status field."),
        "assertions": _object("Declarative output comparisons.", {
            "json_eq": _JSON_OBJECT,
            "stdout_eq": _field("string", "Expected standard output."),
            "stderr_eq": _field("string", "Expected standard error."),
        }),
    }, required=["ac_id", "entrypoint", "assertions"]))
}, required=["oracles"])

# Shared scalar fields retain the same meaning in every operation.
_FIELDS = {key: _field("string", description) for key, description in {
    "project_slug": "Project identifier used in runtime and Vault paths.",
    "project_root": "Project source root directory.", "repo_root": "Source repository to mirror.",
    "coco_home": "Override control-plane home for Vault path resolution.",
    "rel_path": "Vault-relative Markdown document path within the allowed knowledge scope.",
    "cloud_vault_path": "Configured cloud Vault root directory.",
    "local_private_vault_path": "Explicit local private Vault root directory.",
    "remote_url": "Git remote URL or local remote repository path.",
    "public_tests_dir": "Public tests directory to freeze.",
    "vault_project_dir": "Legacy optional argument; coding specifications are frozen from repo docs/specs.",
    "contract_oid": "Frozen contract identifier.", "base_commit": "Base Git commit or resolvable commit reference.",
    "vault_root": "Active Vault root directory.", "leader_session_id": "Leader session exempt from worker hooks.",
    "hook_state_file": "Hook state JSON output path.", "wave_id": "Persistent wave identifier.",
    "attempt_id": "Persistent attempt identifier.", "workspace_dir": "Attempt workspace directory.",
    "message": "Commit message for the sealed attempt.", "candidate_oid": "Full candidate Git object identifier.",
    "source_dir": "Candidate source tree directory.", "out_dir": "Optional build output directory; null allocates disposable cleanroom output (available to the build as OUT_DIR).",
    "workspace_home": "Override workspace home for read-only diagnostics.",
    "oracle_root": "Restricted oracle directory.", "suite_dir": "Independent test suite directory.",
    "pubkey_pem_path": "Trusted approval public key PEM path.",
    "expected_candidate_oid": "Required candidate binding in the receipt.",
    "expected_public_evidence_sha256": "Required public evidence digest binding.",
    "expected_action": "Required signed action binding.", "repo_dir": "Local repository used for remote fencing.",
    "machine_id": "Device identity used for the remote lease.",
    "expected_lease_oid": "Previously observed lease object ID; null for initial acquisition.",
    "worktree_dir": "Worktree receiving the read-only context export.",
    "slug": "Proposal filename stem.", "suggested_target": "Suggested destination for later human review.",
    "summary": "Single-line proposal summary, at most 160 characters.", "body": "Nonempty proposal Markdown body.",
    "source_harness": "Harness that originated the proposal.", "source_device": "Device that originated the proposal.",
    "created": "Proposal creation date in YYYY-MM-DD form.",
}.items()}
_FIELDS.update({
    "privacy_tier": _PRIVACY, "repo_privacy_tier": _PRIVACY, "vault_privacy_tier": _PRIVACY,
    "specs_authority": _CONTRACT["properties"]["specs_authority"],
    "owned_paths_by_track": _OWNERSHIP, "public_schema": _PUBLIC_SCHEMA,
    "requested_mode": _field("string", "Requested isolation mode subject to admission gates.",
                             enum=["workernel_managed", "native_tamed", "native_trusted"]),
    "host_evidence": _object("Measured host admission evidence.", {
        key: _field("boolean", description) for key, description in {
            "host_fence_enabled": "Host fence is enabled.",
            "workspace_hooks_fail_open": "Workspace hooks can fail open.",
            "all_tool_entries_verified": "All tool entrypoints have been verified.",
            "host_toctou_verified": "Host filesystem race controls have been verified.",
            "transcript_isolation_verified": "Transcript isolation has been verified.",
            "native_tamed_admitted": "Host has passed native-tamed admission.",
            "subagent_stop_payload_replacement": "Host supports replacing subagent stop payloads.",
        }.items()
    }, additional={"$ref": "#/$defs/jsonValue"}),
    "tracks": _field("array", "Tracks included in this wave.", items=_TRACK, minItems=1),
    "tasks": _field("array", "Task attempts to activate.", items=_object("Task dispatch specification.", {
        "task_id": _field("string", "Logical task identifier."), "track": _TRACK,
        "attempt_id": _FIELDS["attempt_id"], "session_id": _field("string", "Worker host session identifier."),
        "owned_paths": _strings("Relative paths this attempt may modify."),
        "worker": _WORKER, "worker_runner": _WORKER,
    }, required=["task_id", "track", "attempt_id"])),
    "proxy_config": _PROXY, "worker_runner": _WORKER,
    "base_manifest": _MANIFEST, "contract": _CONTRACT, "oracle_manifest": _ORACLES,
    "review_attestation": _object("Independent cross-family review attestation.", {
        "author_family": _field("string", "Author model family.", enum=["gpt", "gemini"]),
        "reviewer_family": _field("string", "Reviewer model family.", enum=["gpt", "gemini"]),
        "reviewer_model": _field("string", "Reviewer model identifier.",
                                 enum=["gpt-6-astra", "gpt-6.2-sol", "gemini-4-neon-high", "gemini-4-neon-xhigh"]),
        "verdict": _field("string", "Review verdict.", enum=["APPROVED", "REJECTED"]),
    }, required=["author_family", "reviewer_family", "reviewer_model", "verdict"]),
    "approval": {"description": "Approval receipt object or JSON file path.",
                 "anyOf": [_APPROVAL, {"type": "string"}]},
    "checkpoint": _object("Immutable project recovery checkpoint.", {
        key: _field("string", description) for key, description in {
            "checkpoint_id": "Unique checkpoint identifier.", "wave_id": "Wave identifier.",
            "candidate_oid": "Candidate Git object ID.", "public_evidence_sha256": "Public evidence digest.",
            "approval_sha256": "Approval receipt digest.", "git_branch": "Git branch name.",
            "git_commit": "Git commit object ID.", "last_device": "Last device identifier.",
            "last_harness": "Last harness identifier.", "status": "Checkpoint status.",
            "summary": "Human-readable progress summary.", "next_step": "Next resumable action.",
            "updated": "Checkpoint update timestamp.",
        }.items()
    }, additional={"$ref": "#/$defs/jsonValue"}),
    "max_lines": _field("integer", "Maximum document lines to return.", minimum=1, maximum=500, default=200),
    "frontmatter_only": _field("boolean", "Return only bounded document frontmatter.", default=False),
    "lease_epoch": _field("integer", "Monotonically increasing remote lease epoch."),
    "scope": _field("string", "Proposal inbox scope.", enum=["project", "global"]),
    "action": _field("string", "Requested knowledge change.", enum=["create", "update", "supersede"]),
})
_FIELDS.update({key: _strings(description) for key, description in {
    "check_mount": "Mount paths to inspect read-only.", "target_ac_ids": "Target acceptance criterion IDs.",
    "public_symbols": "Symbols allowed in sanitized feedback.", "owned_paths": "Relative paths owned by the attempt.",
    "build_argv": "Build command argument vector.", "suite_argv": "Test suite command argument vector.",
    "read_when": "One to five retrieval conditions, each at most 120 characters.",
    "tags": "Optional retrieval tags.", "forbidden_patterns": "Additional literal strings blocked from proposal text.",
}.items()})
_FIELDS["read_when"].update(minItems=1, maxItems=5, items={"type": "string", "maxLength": 120})
_FIELDS.update({key: _field("boolean", description) for key, description in {
    "full_probes": "Include launchd and disk-image probes.", "start_broker": "Start an attempt broker.",
    "execute_managed": "Execute supplied workers when effective mode is managed.",
    "wait": "Wait synchronously for dispatched workers.",
    "auto_seal": "Wait for successful managed workers and seal them before returning.",
    "publish": "Publish the verified approval receipt to the Vault.",
}.items()})
_FIELDS.update({key: _field("number", description) for key, description in {
    "lease_ttl_s": "Attempt lease lifetime in seconds.", "hard_deadline_s": "Attempt hard deadline in seconds.",
    "worker_timeout_s": "Managed worker execution timeout in seconds.",
    "timeout_s": "Operation timeout in seconds.", "poll_interval_s": "Wave status polling interval in seconds.",
}.items()})
_DESCRIPTIONS = (
    "Measure platform and control-plane health without initialization.",
    "Initialize a private project runtime and resolve its Vault privacy tier.",
    "Freeze repo docs/specs, ownership and public test contracts for coding projects.",
    "Dispatch and materialize a wave under host admission gates.",
    "Read persistent wave and attempt runtime status.",
    "Wait for workers in a wave to finish or the wait timeout to expire.",
    "Reap rooms and seal a quiescent attempt into the private repository.",
    "Run isolated build and referees, publishing only sanitized public evidence.",
    "Verify signed approval bindings and optionally publish the receipt.",
    "Publish an immutable checkpoint, remote lease and read-only context.",
    "Reap orphaned rooms and resume from a hash-verified remote checkpoint.",
    "Publish a screened Vault v2 proposal to project inbox/ or 00 - 📪 Inbox/proposals/ in the active Vault; LOCAL_ONLY uses the symmetric local private Vault only.",
    "Index, list or read Vault v2 knowledge: 10 - 🧠 Global/README.md and linked global docs, project README.md, pitfalls/<domain>.md, adr/, handoffs/ and inbox/. LOCAL_ONLY uses its own local 10 - 🧠 Global/ and project knowledge. Read-only.",
)
TOOL_DEFINITIONS = []
for _operation, _description in zip(CANONICAL_OPERATIONS, _DESCRIPTIONS):
    _parameters = inspect.signature(getattr(WorKernelService, _operation.replace(".", "_"))).parameters
    _properties = {key: _nullable(_FIELDS[key]) if value.default is None else _FIELDS[key]
                   for key, value in _parameters.items() if key != "self"}
    if _operation == "vault.read":
        _properties.update({
            "action": _field("string", "Knowledge retrieval action.", enum=["index", "list", "read"], default="index"),
            "scope": _field("string", "Knowledge listing scope.", enum=["all", "project", "global"], default="all"),
            "repo_root": _nullable(_field("string", "Repository containing optional manakit.toml routing configuration.")),
        })
    TOOL_DEFINITIONS.append({
        "name": _operation, "description": _description,
        "inputSchema": {"type": "object", "properties": _properties,
                        "required": [key for key, value in _parameters.items()
                                     if key != "self" and value.default is inspect.Parameter.empty],
                        "additionalProperties": False,
                        "$defs": {
                            "jsonValue": {"anyOf": [
                                {"type": ["string", "number", "boolean", "null"]},
                                {"type": "array", "items": {"$ref": "#/$defs/jsonValue"}},
                                {"type": "object", "additionalProperties": {"$ref": "#/$defs/jsonValue"}},
                            ]},
                            "publicSchema": _PUBLIC_SCHEMA,
                        }},
    })
    if _operation == "vault.read":
        TOOL_DEFINITIONS[-1]["inputSchema"].update({
            "if": {"type": "object", "required": ["action"],
                   "properties": {"action": {"type": "string", "const": "read"}}},
            "then": {"type": "object", "required": ["rel_path"],
                     "properties": {"rel_path": {"type": "string", "minLength": 1}}},
        })
