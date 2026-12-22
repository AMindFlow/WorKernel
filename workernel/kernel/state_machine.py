"""Transactional attempt lifecycle, lease checks, and subagent admission gates."""

import hashlib
import json
import math
import sqlite3
import uuid
from pathlib import Path

from workernel.errors import WorKernelError
from .clock import boot_session_uuid, continuous_time_ns, utc_now_ts


_TRANSITIONS = {
    "CREATED": {"ACTIVE", "FAILED", "SUPERSEDED", "QUARANTINED_DIRTY"},
    "ACTIVE": {"SEALING", "SUPERSEDED", "EXPIRED", "FAILED", "QUARANTINED_DIRTY"},
    "SEALING": {"HARVESTED", "FAILED", "SUPERSEDED", "EXPIRED", "QUARANTINED_DIRTY"},
}
_MODES = {"native_trusted", "native_tamed", "workernel_managed"}
_FILE_TOOLS = {"read_file", "write_file", "edit_file", "apply_patch", "list_directory", "list_dir", "glob", "grep"}


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _duration(seconds):
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds <= 0 or int(seconds * 1_000_000_000) <= 0:
        raise WorKernelError("INVALID_LEASE_DURATION", "Lease durations must be finite and positive")
    return int(seconds * 1_000_000_000)


class KernelStateMachine:
    def __init__(self, store, *, clock_fn=continuous_time_ns, utc_fn=utc_now_ts,
                 boot_uuid_fn=boot_session_uuid):
        self.store = store
        self.clock_fn = clock_fn
        self.utc_fn = utc_fn
        self.boot_uuid_fn = boot_uuid_fn

    def _attempt(self, conn, attempt_id):
        row = conn.execute("SELECT * FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
        if row is None:
            raise WorKernelError("ATTEMPT_NOT_FOUND", "Unknown attempt")
        return dict(row)

    def create_wave(self, project_id, contract_oid, requested_mode, host_evidence, tracks):
        if requested_mode not in _MODES:
            raise WorKernelError("INVALID_ISOLATION_MODE", "Unknown isolation mode")
        fence = host_evidence.get("host_fence_enabled") is True
        if requested_mode == "native_trusted" and not fence:
            raise WorKernelError("HOST_FENCE_REQUIRED", "native_trusted requires a host fence")
        admitted = fence and host_evidence.get("workspace_hooks_fail_open") is False and all(
            host_evidence.get(key) is True for key in (
                "all_tool_entries_verified", "host_toctou_verified",
                "transcript_isolation_verified", "native_tamed_admitted"))
        modes, reasons = {}, {}
        for track in tracks:
            mode = requested_mode
            reason = None
            if requested_mode == "native_tamed" and not admitted:
                mode, reason = "workernel_managed", "native_tamed admission gates failed"
            if track == "test" and host_evidence.get("subagent_stop_payload_replacement") is not True:
                mode, reason = "workernel_managed", "SubagentStop payload replacement unavailable"
            modes[track] = mode
            if reason:
                reasons[track] = reason
        wave_id = uuid.uuid4().hex
        with self.store.transaction() as conn:
            conn.execute("INSERT INTO waves VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (wave_id, project_id, contract_oid, requested_mode,
                          _json(host_evidence), _json(modes), _json(reasons)))
        return {"wave_id": wave_id, "project_id": project_id, "contract_oid": contract_oid,
                "requested_mode": requested_mode, "effective_modes": modes, "mode_reasons": reasons}

    def create_attempt(self, wave_id, task_id, track, attempt_id):
        with self.store.transaction() as conn:
            wave = conn.execute("SELECT * FROM waves WHERE wave_id=?", (wave_id,)).fetchone()
            if wave is None or track not in json.loads(wave["effective_modes_json"]):
                raise WorKernelError("INVALID_TRACK", "Track must belong to the dispatched wave")
            task = conn.execute("SELECT track FROM tasks WHERE wave_id=? AND task_id=?",
                                (wave_id, task_id)).fetchone()
            if task is not None and task["track"] != track:
                raise WorKernelError("INVALID_TRACK", "Task track cannot change")
            conn.execute("INSERT INTO tasks(wave_id, task_id, track) VALUES (?, ?, ?) "
                         "ON CONFLICT(wave_id, task_id) DO NOTHING", (wave_id, task_id, track))
            conn.execute("INSERT INTO attempts(attempt_id, wave_id, task_id, track, effective_isolation_mode) "
                         "VALUES (?, ?, ?, ?, ?)", (attempt_id, wave_id, task_id, track,
                         json.loads(wave["effective_modes_json"])[track]))
            conn.execute("UPDATE tasks SET current_attempt_id=? WHERE wave_id=? AND task_id=?",
                         (attempt_id, wave_id, task_id))
            return self._attempt(conn, attempt_id)

    def _transition(self, conn, row, expected_version, new_status):
        if row["state_version"] != expected_version:
            raise WorKernelError("STATE_VERSION_CONFLICT", "Attempt version changed")
        if new_status not in _TRANSITIONS.get(row["status"], set()):
            raise WorKernelError("INVALID_STATE_TRANSITION", "Illegal attempt transition")
        if new_status == "HARVESTED" and conn.execute(
                "SELECT COUNT(*) FROM attempt_executions WHERE attempt_id=? "
                "AND status IN ('SPAWNING','RUNNING','REAPING','DIRTY')",
                (row["attempt_id"],)).fetchone()[0]:
            raise WorKernelError("ROOMS_NOT_REAPED", "Cannot harvest attempt while rooms remain active or dirty")
        updated = conn.execute("UPDATE attempts SET status=?, state_version=state_version+1 "
                               "WHERE attempt_id=? AND state_version=?",
                               (new_status, row["attempt_id"], expected_version))
        if updated.rowcount != 1:
            raise WorKernelError("STATE_VERSION_CONFLICT", "Attempt version changed")
        return self._attempt(conn, row["attempt_id"])

    def transition_attempt(self, attempt_id, expected_version, new_status):
        with self.store.transaction() as conn:
            return self._transition(conn, self._attempt(conn, attempt_id), expected_version, new_status)

    def activate_attempt(self, attempt_id, lease_ttl_s, hard_deadline_s):
        ttl, deadline = _duration(lease_ttl_s), _duration(hard_deadline_s)
        with self.store.transaction() as conn:
            row = self._attempt(conn, attempt_id)
            if row["status"] != "CREATED":
                raise WorKernelError("INVALID_STATE_TRANSITION", "Only CREATED attempts can activate")
            now, utc, boot = self.clock_fn(), self.utc_fn(), self.boot_uuid_fn()
            self._transition(conn, row, row["state_version"], "ACTIVE")
            conn.execute("UPDATE attempts SET boot_uuid=?, lease_expires_cont_ns=?, "
                         "hard_deadline_cont_ns=?, hard_deadline_utc=? WHERE attempt_id=?",
                         (boot, now + min(ttl, deadline), now + deadline, utc + hard_deadline_s, attempt_id))
            return self._attempt(conn, attempt_id)

    def _eligible(self, conn, row):
        if row["status"] != "ACTIVE":
            return False, None
        try:
            now, utc, boot = self.clock_fn(), self.utc_fn(), self.boot_uuid_fn()
            valid = (boot == row["boot_uuid"] and now < row["lease_expires_cont_ns"]
                     and now < row["hard_deadline_cont_ns"] and utc < row["hard_deadline_utc"])
        except Exception:
            # Clock-provider failure must durably expire a live lease (WK-KERN-002).
            valid, now = False, None
        if not valid:
            self._transition(conn, row, row["state_version"], "EXPIRED")
            return False, None
        task = conn.execute("SELECT current_attempt_id FROM tasks WHERE wave_id=? AND task_id=?",
                            (row["wave_id"], row["task_id"])).fetchone()
        return task["current_attempt_id"] == row["attempt_id"], now

    def check_attempt_rebind_eligible(self, attempt_id) -> bool:
        with self.store.transaction() as conn:
            eligible, _ = self._eligible(conn, self._attempt(conn, attempt_id))
        return eligible

    def renew_lease(self, attempt_id, ttl_s):
        ttl = _duration(ttl_s)
        with self.store.transaction() as conn:
            row = self._attempt(conn, attempt_id)
            eligible, now = self._eligible(conn, row)
            if eligible:
                conn.execute("UPDATE attempts SET lease_expires_cont_ns=?, state_version=state_version+1 "
                             "WHERE attempt_id=? AND state_version=?",
                             (min(now + ttl, row["hard_deadline_cont_ns"]), attempt_id, row["state_version"]))
                result = self._attempt(conn, attempt_id)
        # Raise after commit so the EXPIRED update survives the denial.
        if not eligible:
            raise WorKernelError("LEASE_EXPIRED", "Attempt has no eligible active lease")
        return result

    def execute_idempotent(self, attempt_id, request_id, payload, handler, *, external_effects=False):
        digest = hashlib.sha256(_json(payload).encode("utf-8")).hexdigest()
        with self.store.transaction() as conn:
            row = conn.execute("SELECT * FROM ipc_idempotency WHERE attempt_id=? AND request_id=?",
                               (attempt_id, request_id)).fetchone()
            if row is not None:
                if row["req_sha256"] != digest:
                    raise WorKernelError("IDEMPOTENCY_CONFLICT", "Request payload changed")
                if row["resp_json"] == "":
                    raise WorKernelError("IDEMPOTENCY_IN_PROGRESS", "External request is pending or requires reconciliation")
                return json.loads(row["resp_json"])
            self._attempt(conn, attempt_id)
            if not external_effects:
                response = _json(handler())
                conn.execute("INSERT INTO ipc_idempotency VALUES (?, ?, ?, ?)",
                             (attempt_id, request_id, digest, response))
                return json.loads(response)
            # Claim durably before external effects. An interrupted request must
            # never launch a second room; an empty response requires reconciliation.
            conn.execute("INSERT INTO ipc_idempotency VALUES (?, ?, ?, '')",
                         (attempt_id, request_id, digest))
        response = _json(handler())
        with self.store.transaction() as conn:
            conn.execute("UPDATE ipc_idempotency SET resp_json=? WHERE attempt_id=? AND request_id=?",
                         (response, attempt_id, request_id))
        return json.loads(response)

    def begin_op(self, op_id, request_id, deterministic_target_id):
        with self.store.transaction() as conn:
            row = conn.execute("SELECT * FROM op_journal WHERE op_id=?", (op_id,)).fetchone()
            if row is not None:
                if (row["request_id"], row["deterministic_target_id"]) != (request_id, deterministic_target_id):
                    raise WorKernelError("IDEMPOTENCY_CONFLICT", "Operation identity changed")
                return dict(row)
            conn.execute("INSERT INTO op_journal(op_id, request_id, state, deterministic_target_id) "
                         "VALUES (?, ?, 'INIT', ?)", (op_id, request_id, deterministic_target_id))
            return dict(conn.execute("SELECT * FROM op_journal WHERE op_id=?", (op_id,)).fetchone())

    def complete_op(self, op_id, result):
        encoded = _json(result)
        with self.store.transaction() as conn:
            row = conn.execute("SELECT * FROM op_journal WHERE op_id=?", (op_id,)).fetchone()
            if row is None:
                raise WorKernelError("OP_NOT_FOUND", "Unknown operation")
            if row["state"] == "DONE" and row["result_json"] != encoded:
                raise WorKernelError("IDEMPOTENCY_CONFLICT", "Completed operation result changed")
            conn.execute("UPDATE op_journal SET state='DONE', result_json=? WHERE op_id=?", (encoded, op_id))
            return dict(conn.execute("SELECT * FROM op_journal WHERE op_id=?", (op_id,)).fetchone())

    def pending_ops(self):
        with self.store.transaction() as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM op_journal WHERE state='INIT' ORDER BY op_id")]

    def register_pending_spawn(self, leader_sid, expected_role, btk, attempt_id, *, fork=False):
        if fork:
            raise WorKernelError("FORK_NOT_ALLOWED", "Context-inheriting child sessions are forbidden")
        try:
            with self.store.transaction() as conn:
                conn.execute("INSERT INTO pending_spawns(btk, leader_sid, expected_role, attempt_id) "
                             "VALUES (?, ?, ?, ?)", (btk, leader_sid, expected_role, attempt_id))
        except sqlite3.IntegrityError as exc:
            raise WorKernelError("SPAWN_BIND_DENIED", "Spawn token already registered or attempt unknown") from exc
        return {"leader_sid": leader_sid, "expected_role": expected_role, "attempt_id": attempt_id}

    def bind_child_session(self, child_sid, parent_sid, role, btk):
        try:
            with self.store.transaction() as conn:
                consumed = conn.execute("UPDATE pending_spawns SET consumed=1 WHERE btk=? AND "
                                        "leader_sid=? AND expected_role=? AND consumed=0", (btk, parent_sid, role))
                if consumed.rowcount != 1:
                    raise WorKernelError("SPAWN_BIND_DENIED", "Spawn binding does not match an unused token")
                attempt_id = conn.execute("SELECT attempt_id FROM pending_spawns WHERE btk=?", (btk,)).fetchone()[0]
                conn.execute("INSERT INTO session_bindings VALUES (?, ?, ?, ?, ?)",
                             (child_sid, parent_sid, role, btk, attempt_id))
                return {"child_sid": child_sid, "parent_sid": parent_sid, "role": role, "attempt_id": attempt_id}
        except sqlite3.IntegrityError as exc:
            raise WorKernelError("SPAWN_BIND_DENIED", "Child session already bound") from exc

    def authorize_tool(self, session_id, tool_name, target_path, attempt_id=None):
        with self.store.transaction() as conn:
            bound = conn.execute("SELECT * FROM session_bindings WHERE child_sid=?", (session_id,)).fetchone()
            if bound is None or (attempt_id is not None and bound["attempt_id"] != attempt_id):
                return {"allowed": False, "reason": "unbound session or attempt mismatch"}
            eligible, _ = self._eligible(conn, self._attempt(conn, bound["attempt_id"]))
            if not eligible:
                return {"allowed": False, "reason": "inactive or expired attempt"}
            if tool_name not in _FILE_TOOLS or target_path is None:
                return {"allowed": False, "reason": "unknown native file tool or missing path"}
            path = Path(target_path)
            for candidate in (path, path.expanduser().resolve()):
                parts = tuple(part.lower() for part in candidate.parts)
                if (any(part.startswith("transcript") and part.endswith(".jsonl") for part in parts)
                        or any(parts[i:i + 2] == (".codex", "sessions") for i in range(len(parts) - 1))
                        or (tool_name in {"list_dir", "list_directory", "glob", "grep"}
                            and any(part in {".codex", "brain"} for part in parts))):
                    return {"allowed": False, "reason": "host transcript access forbidden"}
            active = conn.execute("SELECT 1 FROM attempt_executions WHERE attempt_id=? "
                                  "AND status IN ('SPAWNING','RUNNING','REAPING','DIRTY') LIMIT 1",
                                  (bound["attempt_id"],)).fetchone()
            if active:
                return {"allowed": False, "reason": "active execution blocks native file I/O"}
            return {"allowed": True}

    def begin_native_file_io(self, session_id, tool_name, target_path, attempt_id) -> dict:
        with self.store.transaction() as conn:
            authorization = self.authorize_tool(session_id, tool_name, target_path, attempt_id)
            if not authorization["allowed"]:
                return authorization
            io_id = uuid.uuid4().hex
            conn.execute("INSERT INTO active_file_io VALUES (?, ?, ?, ?)",
                         (io_id, attempt_id, session_id, self.clock_fn()))
            return {"io_id": io_id, "allowed": True}

    def end_native_file_io(self, io_id) -> None:
        with self.store.transaction() as conn:
            conn.execute("DELETE FROM active_file_io WHERE io_id=?", (io_id,))

    def harvest_attempt(self, attempt_id, runner, bare_repo, base_commit, workspace_dir,
                        sealed_dir, base_manifest, owned_paths, message, *, track=None, coco_home=None) -> dict:
        from workernel.fence.projection import seal_and_harvest
        from .git_bare import PrivateBareRepo

        with self.store.transaction() as conn:
            row = self._attempt(conn, attempt_id)
            effective_track = row["track"]
            if track is not None and track != effective_track:
                raise WorKernelError("INVALID_TRACK", "Harvest track must match attempt track")
            if conn.execute("SELECT COUNT(*) FROM active_file_io WHERE attempt_id=?",
                            (attempt_id,)).fetchone()[0]:
                raise WorKernelError("FILE_IO_IN_PROGRESS", "Native file I/O lock is held for attempt")
            sealing = self._transition(conn, row, row["state_version"], "SEALING")
        runner.reap_attempt_rooms(attempt_id)
        harvested = seal_and_harvest(workspace_dir, sealed_dir, base_manifest, owned_paths)
        commit = PrivateBareRepo.commit_tree_from_sealed(
            bare_repo, base_commit, sealed_dir, owned_paths, message, track=effective_track, coco_home=coco_home)
        result = self.transition_attempt(attempt_id, sealing["state_version"], "HARVESTED")
        return {**result, **harvested, "commit_oid": commit}
