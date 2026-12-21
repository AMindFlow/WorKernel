"""State-machine, dual-clock lease, idempotency, op_journal, and broker hot-rebind tests for M1.

Covers:
- WK-KERN-001: SQLite WAL + synchronous=FULL + foreign_keys=ON, CAS STATE_VERSION_CONFLICT
  (including concurrent contention), illegal transition rejection + Hypothesis state-machine
  sequence properties, ipc_idempotency exact replay & IDEMPOTENCY_CONFLICT, and op_journal
  crash-restart reconciliation.
- WK-KERN-002: Dual-clock (mach_continuous_time + UTC + boot_session_uuid) lease enforcement,
  wall-clock rollback attack refusal (check_attempt_rebind_eligible -> False, renew_lease ->
  LEASE_EXPIRED & marks EXPIRED), UTC hard-deadline & reboot rejection, healthy renewal
  capped at hard_deadline_cont_ns, and WorkernelDaemon atomic os.replace broker.sock hot-rebind
  for eligible active attempts vs rejection for expired/terminal attempts.
"""

from __future__ import annotations

import secrets
import socket
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings, strategies as st

from workernel.errors import WorKernelError
from workernel.fence.home_layout import init_coco_home
from workernel.fence.peer_auth import PrincipalAuthenticator
from workernel.kernel.clock import boot_session_uuid, continuous_time_ns, utc_now_ts
from workernel.kernel.daemon import WorkernelDaemon
from workernel.kernel.state_machine import KernelStateMachine
from workernel.kernel.storage import RuntimeStore
from workernel.runner.runner import ZeroOrphanRunner


ALL_STATUSES = [
    "CREATED",
    "ACTIVE",
    "SEALING",
    "HARVESTED",
    "FAILED",
    "SUPERSEDED",
    "EXPIRED",
    "QUARANTINED_DIRTY",
]
TERMINAL_STATUSES = {
    "HARVESTED",
    "FAILED",
    "SUPERSEDED",
    "EXPIRED",
    "QUARANTINED_DIRTY",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _short_tmp_dir(prefix: str = "wk_kern_") -> tempfile.TemporaryDirectory[str]:
    base = "/private/tmp" if Path("/private/tmp").exists() else None
    return tempfile.TemporaryDirectory(dir=base, prefix=prefix)


def _extract_wave_id(wave: dict[str, Any]) -> str:
    wid = wave.get("wave_id") or wave.get("id")
    assert isinstance(wid, str) and wid
    return wid


def _extract_version(attempt: dict[str, Any]) -> int:
    ver = attempt.get("state_version")
    if ver is None:
        ver = attempt.get("version")
    assert isinstance(ver, int), f"Expected integer state_version in {attempt!r}"
    return ver


def _get_attempt_row(db_path: Path, attempt_id: str) -> dict[str, Any]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT * FROM attempts WHERE attempt_id = ?",
            (attempt_id,),
        ).fetchone()
        assert row is not None, f"Attempt {attempt_id} not found in attempts table"
        return dict(row)
    finally:
        conn.close()


def _seed_active_attempt(
    sm: KernelStateMachine,
    attempt_id: str = "att-1",
    lease_ttl_s: float = 30.0,
    hard_deadline_s: float = 120.0,
) -> dict[str, Any]:
    wave = sm.create_wave(
        project_id="proj-kern",
        contract_oid="1" * 40,
        requested_mode="workernel_managed",
        host_evidence={},
        tracks=["business"],
    )
    wave_id = _extract_wave_id(wave)
    sm.create_attempt(wave_id, "task-1", "business", attempt_id)
    return sm.activate_attempt(attempt_id, lease_ttl_s=lease_ttl_s, hard_deadline_s=hard_deadline_s)


# ---------------------------------------------------------------------------
# 1. SQLite WAL + PRAGMAs and real clock primitives
# ---------------------------------------------------------------------------


def test_runtime_store_enables_wal_full_sync_and_foreign_keys() -> None:
    with _short_tmp_dir("wk_wal_") as td:
        db_path = Path(td).resolve() / "runtime.db"
        store = RuntimeStore(db_path)
        try:
            conn = sqlite3.connect(db_path)
            try:
                journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
                assert str(journal_mode).lower() == "wal"
            finally:
                conn.close()

            # Check connection-scoped PRAGMAs on store's own connection(s) if exposed,
            # and verify runtime.db accepts transactional writes in WAL mode.
            store_conn = getattr(store, "conn", None) or getattr(store, "_conn", None)
            if isinstance(store_conn, sqlite3.Connection):
                assert store_conn.execute("PRAGMA synchronous").fetchone()[0] == 2  # FULL
                assert store_conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1  # ON
            elif callable(getattr(store, "connect", None)):
                with store.connect() as c:
                    assert str(c.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"
                    assert c.execute("PRAGMA synchronous").fetchone()[0] == 2
                    assert c.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        finally:
            getattr(store, "close", lambda: None)()


def test_clock_primitives_return_valid_monotonic_and_boot_values() -> None:
    u1 = boot_session_uuid()
    u2 = boot_session_uuid()
    assert isinstance(u1, str) and len(u1) >= 8
    assert u1 == u2

    t1 = continuous_time_ns()
    time.sleep(0.005)
    t2 = continuous_time_ns()
    assert isinstance(t1, int) and t1 > 0
    assert t2 > t1

    now = utc_now_ts()
    assert isinstance(now, float)
    assert abs(now - time.time()) < 5.0


# ---------------------------------------------------------------------------
# 2. CAS STATE_VERSION_CONFLICT & Hypothesis state-machine transition sequences
# ---------------------------------------------------------------------------


def test_cas_state_version_conflict_and_concurrent_race() -> None:
    with _short_tmp_dir("wk_cas_") as td:
        db_path = Path(td).resolve() / "runtime.db"
        store = RuntimeStore(db_path)
        sm = KernelStateMachine(store)
        try:
            active = _seed_active_attempt(sm, "att-cas")
            v_active = _extract_version(active)

            # Wrong expected_version (stale or future) MUST raise STATE_VERSION_CONFLICT.
            for bad_ver in (v_active - 1, v_active + 1, v_active + 99):
                with pytest.raises(WorKernelError) as exc:
                    sm.transition_attempt("att-cas", bad_ver, "SEALING")
                assert exc.value.code == "STATE_VERSION_CONFLICT"

            # Verify status remained ACTIVE and version unchanged.
            row = _get_attempt_row(db_path, "att-cas")
            assert row["status"] == "ACTIVE"
            assert row["state_version"] == v_active

            # Multi-threaded CAS contention: 8 threads race on the exact same version;
            # strictly 1 MUST win and 7 MUST fail with STATE_VERSION_CONFLICT.
            barrier = threading.Barrier(8)
            outcomes: list[str] = []
            lock = threading.Lock()

            def racer(idx: int) -> None:
                target = "SEALING" if idx % 2 == 0 else "FAILED"
                barrier.wait()
                try:
                    sm.transition_attempt("att-cas", v_active, target)
                    res = "WIN"
                except WorKernelError as err:
                    res = err.code
                with lock:
                    outcomes.append(res)

            threads = [threading.Thread(target=racer, args=(i,)) for i in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10.0)

            assert outcomes.count("WIN") == 1, f"Expected exactly 1 CAS winner, got {outcomes}"
            assert outcomes.count("STATE_VERSION_CONFLICT") == 7, (
                f"Expected 7 STATE_VERSION_CONFLICT losers, got {outcomes}"
            )
        finally:
            getattr(store, "close", lambda: None)()


def test_illegal_state_transitions_rejected_explicitly() -> None:
    with _short_tmp_dir("wk_dag_") as td:
        db_path = Path(td).resolve() / "runtime.db"
        store = RuntimeStore(db_path)
        sm = KernelStateMachine(store)
        try:
            wave_id = _extract_wave_id(
                sm.create_wave("p", "2" * 40, "workernel_managed", {}, ["business"])
            )

            # CREATED cannot jump straight to SEALING or HARVESTED.
            created = sm.create_attempt(wave_id, "t1", "business", "att-created")
            v0 = _extract_version(created)
            for forbidden in ("SEALING", "HARVESTED"):
                with pytest.raises(WorKernelError) as exc:
                    sm.transition_attempt("att-created", v0, forbidden)
                assert exc.value.code == "INVALID_STATE_TRANSITION"

            # ACTIVE cannot skip SEALING to HARVESTED or revert to CREATED.
            active = sm.activate_attempt("att-created", 60.0, 300.0)
            v1 = _extract_version(active)
            for forbidden in ("CREATED", "HARVESTED"):
                with pytest.raises(WorKernelError) as exc:
                    sm.transition_attempt("att-created", v1, forbidden)
                assert exc.value.code == "INVALID_STATE_TRANSITION"

            # SEALING cannot revert to ACTIVE or CREATED.
            sealing = sm.transition_attempt("att-created", v1, "SEALING")
            v2 = _extract_version(sealing)
            for forbidden in ("CREATED", "ACTIVE"):
                with pytest.raises(WorKernelError) as exc:
                    sm.transition_attempt("att-created", v2, forbidden)
                assert exc.value.code == "INVALID_STATE_TRANSITION"

            # HARVESTED is terminal: NO outgoing transition allowed.
            harvested = sm.transition_attempt("att-created", v2, "HARVESTED")
            v3 = _extract_version(harvested)
            for target in ALL_STATUSES:
                with pytest.raises(WorKernelError) as exc:
                    sm.transition_attempt("att-created", v3, target)
                assert exc.value.code == "INVALID_STATE_TRANSITION"
        finally:
            getattr(store, "close", lambda: None)()


@settings(max_examples=40, deadline=None)
@given(
    start_active=st.booleans(),
    steps=st.lists(
        st.tuples(
            st.sampled_from(ALL_STATUSES),
            st.sampled_from(["exact", "stale", "future"]),
        ),
        min_size=1,
        max_size=12,
    ),
)
def test_property_state_machine_transition_sequences(
    start_active: bool,
    steps: list[tuple[str, str]],
) -> None:
    """Property test: arbitrary state transition & CAS version sequences obey DAG & monotonicity."""
    # Transitions that MUST ALWAYS be forbidden regardless of implementation details.
    definitely_illegal: dict[str, set[str]] = {
        "CREATED": {"CREATED", "SEALING", "HARVESTED"},
        "ACTIVE": {"CREATED", "ACTIVE", "HARVESTED"},
        "SEALING": {"CREATED", "ACTIVE", "SEALING"},
    }
    for term in TERMINAL_STATUSES:
        definitely_illegal[term] = set(ALL_STATUSES)

    # Core legal forward transitions that MUST ALWAYS succeed on exact version.
    definitely_legal: dict[str, set[str]] = {
        "CREATED": {"ACTIVE"},
        "ACTIVE": {"SEALING", "FAILED", "SUPERSEDED", "EXPIRED", "QUARANTINED_DIRTY"},
        "SEALING": {"HARVESTED", "FAILED", "SUPERSEDED", "EXPIRED", "QUARANTINED_DIRTY"},
    }

    with _short_tmp_dir("wk_hyp_sm_") as td:
        db_path = Path(td).resolve() / "runtime.db"
        store = RuntimeStore(db_path)
        sm = KernelStateMachine(store)
        try:
            wave_id = _extract_wave_id(
                sm.create_wave("p", "3" * 40, "workernel_managed", {}, ["business"])
            )
            initial = sm.create_attempt(wave_id, "t-hyp", "business", "att-hyp")
            if start_active:
                initial = sm.activate_attempt("att-hyp", lease_ttl_s=60.0, hard_deadline_s=300.0)
            cur_status = initial["status"]
            cur_ver = _extract_version(initial)
            assert cur_status == ("ACTIVE" if start_active else "CREATED")

            for target_status, ver_mode in steps:
                if ver_mode == "stale":
                    expected_ver = cur_ver - 1
                elif ver_mode == "future":
                    expected_ver = cur_ver + 1
                else:
                    expected_ver = cur_ver

                if ver_mode != "exact":
                    with pytest.raises(WorKernelError) as exc:
                        sm.transition_attempt("att-hyp", expected_ver, target_status)
                    assert exc.value.code == "STATE_VERSION_CONFLICT"
                    # State and version must remain untouched.
                    row = _get_attempt_row(db_path, "att-hyp")
                    assert row["status"] == cur_status
                    assert row["state_version"] == cur_ver
                    continue

                if target_status in definitely_illegal.get(cur_status, set()):
                    with pytest.raises(WorKernelError) as exc:
                        sm.transition_attempt("att-hyp", expected_ver, target_status)
                    assert exc.value.code == "INVALID_STATE_TRANSITION"
                    row = _get_attempt_row(db_path, "att-hyp")
                    assert row["status"] == cur_status
                    assert row["state_version"] == cur_ver
                elif target_status in definitely_legal.get(cur_status, set()):
                    updated = sm.transition_attempt("att-hyp", expected_ver, target_status)
                    new_ver = _extract_version(updated)
                    assert updated["status"] == target_status
                    assert new_ver == cur_ver + 1
                    cur_status = target_status
                    cur_ver = new_ver
                else:
                    # Non-core edge (e.g. CREATED -> FAILED): either rejected cleanly
                    # with INVALID_STATE_TRANSITION or advances version monotonically.
                    try:
                        updated = sm.transition_attempt("att-hyp", expected_ver, target_status)
                    except WorKernelError as exc:
                        assert exc.code == "INVALID_STATE_TRANSITION"
                    else:
                        new_ver = _extract_version(updated)
                        assert new_ver == cur_ver + 1
                        cur_status = updated["status"]
                        cur_ver = new_ver
        finally:
            getattr(store, "close", lambda: None)()


# ---------------------------------------------------------------------------
# 3. ipc_idempotency & op_journal crash reconciliation
# ---------------------------------------------------------------------------


def test_ipc_idempotency_exact_replay_and_payload_mismatch_conflict() -> None:
    with _short_tmp_dir("wk_idem_") as td:
        db_path = Path(td).resolve() / "runtime.db"
        store = RuntimeStore(db_path)
        sm = KernelStateMachine(store)
        try:
            _seed_active_attempt(sm, "att-idem")
            calls = 0

            def handler() -> dict[str, Any]:
                nonlocal calls
                calls += 1
                return {"ok": True, "call_num": calls, "token": "abc"}

            # 1st call executes handler once.
            r1 = sm.execute_idempotent("att-idem", "req-001", {"a": 1, "b": "two"}, handler)
            assert calls == 1
            assert r1 == {"ok": True, "call_num": 1, "token": "abc"}

            # 2nd call with identical payload (reordered keys) replays cached response without re-running handler.
            r2 = sm.execute_idempotent("att-idem", "req-001", {"b": "two", "a": 1}, handler)
            assert calls == 1, "Idempotent replay must NOT re-invoke handler"
            assert r2 == r1

            # 3rd call with SAME request_id but DIFFERENT payload MUST raise IDEMPOTENCY_CONFLICT.
            with pytest.raises(WorKernelError) as exc:
                sm.execute_idempotent("att-idem", "req-001", {"a": 1, "b": "TAMPERED"}, handler)
            assert exc.value.code == "IDEMPOTENCY_CONFLICT"
            assert calls == 1, "Conflicting payload must NOT invoke handler"

            # Distinct request_id runs handler normally.
            r3 = sm.execute_idempotent("att-idem", "req-002", {"a": 2}, handler)
            assert calls == 2
            assert r3["call_num"] == 2
        finally:
            getattr(store, "close", lambda: None)()


def test_op_journal_persists_pending_ops_across_restart_and_completes() -> None:
    with _short_tmp_dir("wk_opj_") as td:
        db_path = Path(td).resolve() / "runtime.db"

        # Daemon instance 1 begins two side-effecting ops, completes one, then "crashes".
        store1 = RuntimeStore(db_path)
        sm1 = KernelStateMachine(store1)
        try:
            op1 = sm1.begin_op("op-001", "req-101", "refs/coco/att-1/commit")
            op2 = sm1.begin_op("op-002", "req-102", "com.coco.workernel.abcd1234.att-1.exec-1")
            assert isinstance(op1, dict) and isinstance(op2, dict)

            pending_before = sm1.pending_ops()
            ids_before = {row["op_id"] for row in pending_before}
            assert {"op-001", "op-002"}.issubset(ids_before)

            sm1.complete_op("op-001", {"committed": True})
            pending_mid = sm1.pending_ops()
            ids_mid = {row["op_id"] for row in pending_mid}
            assert "op-001" not in ids_mid
            assert "op-002" in ids_mid
        finally:
            getattr(store1, "close", lambda: None)()

        # Daemon instance 2 restarts from persisted SQLite DB and reconciles op-002.
        store2 = RuntimeStore(db_path)
        sm2 = KernelStateMachine(store2)
        try:
            pending_after_restart = sm2.pending_ops()
            matching = [row for row in pending_after_restart if row["op_id"] == "op-002"]
            assert len(matching) == 1
            assert matching[0]["deterministic_target_id"] == "com.coco.workernel.abcd1234.att-1.exec-1"

            sm2.complete_op("op-002", {"reconciled": True})
            assert all(row["op_id"] != "op-002" for row in sm2.pending_ops())
        finally:
            getattr(store2, "close", lambda: None)()


# ---------------------------------------------------------------------------
# 4. Dual-clock leases: wall-clock rollback attack, UTC expiry, reboot, capped renewal
# ---------------------------------------------------------------------------


def test_wall_clock_rollback_attack_cannot_resurrect_expired_lease() -> None:
    """Rolling fake UTC clock back 1 hour while continuous time passed lease MUST fail closed."""
    cont_ns = [1_000_000_000_000]  # 1000s
    utc_s = [1_750_000_000.0]
    boot_id = ["boot-session-aaaa-1111"]

    with _short_tmp_dir("wk_rollback_") as td:
        db_path = Path(td).resolve() / "runtime.db"
        store = RuntimeStore(db_path)
        sm = KernelStateMachine(
            store,
            clock_fn=lambda: cont_ns[0],
            utc_fn=lambda: utc_s[0],
            boot_uuid_fn=lambda: boot_id[0],
        )
        try:
            _seed_active_attempt(sm, "att-rollback", lease_ttl_s=30.0, hard_deadline_s=120.0)
            assert sm.check_attempt_rebind_eligible("att-rollback") is True

            # Attack: continuous monotonic clock advances 35s (past 30s lease),
            # while attacker rolls back wall-clock UTC by 1 full hour!
            cont_ns[0] += 35_000_000_000
            utc_s[0] -= 3600.0

            assert sm.check_attempt_rebind_eligible("att-rollback") is False

            with pytest.raises(WorKernelError) as exc:
                sm.renew_lease("att-rollback", ttl_s=30.0)
            assert exc.value.code == "LEASE_EXPIRED"

            row = _get_attempt_row(db_path, "att-rollback")
            assert row["status"] == "EXPIRED"

            # Expired attempt cannot be resurrected to ACTIVE.
            with pytest.raises(WorKernelError) as exc_res:
                sm.transition_attempt("att-rollback", row["state_version"], "ACTIVE")
            assert exc_res.value.code == "INVALID_STATE_TRANSITION"
        finally:
            getattr(store, "close", lambda: None)()


def test_utc_hard_deadline_and_boot_uuid_mismatch_expire_lease() -> None:
    cont_ns = [2_000_000_000_000]
    utc_s = [1_750_000_000.0]
    boot_id = ["boot-uuid-before-reboot"]

    with _short_tmp_dir("wk_dualclock_") as td:
        db_path = Path(td).resolve() / "runtime.db"
        store = RuntimeStore(db_path)
        sm = KernelStateMachine(
            store,
            clock_fn=lambda: cont_ns[0],
            utc_fn=lambda: utc_s[0],
            boot_uuid_fn=lambda: boot_id[0],
        )
        try:
            # Case A: UTC passes hard_deadline_utc even while continuous clock barely moves.
            _seed_active_attempt(sm, "att-utc-exp", lease_ttl_s=30.0, hard_deadline_s=100.0)
            cont_ns[0] += 5_000_000_000  # +5s (< 30s)
            utc_s[0] += 150.0  # +150s (> 100s hard deadline)

            assert sm.check_attempt_rebind_eligible("att-utc-exp") is False
            with pytest.raises(WorKernelError) as exc_utc:
                sm.renew_lease("att-utc-exp", ttl_s=30.0)
            assert exc_utc.value.code == "LEASE_EXPIRED"
            assert _get_attempt_row(db_path, "att-utc-exp")["status"] == "EXPIRED"

            # Case B: Host reboot changes boot_session_uuid.
            _seed_active_attempt(sm, "att-reboot", lease_ttl_s=60.0, hard_deadline_s=300.0)
            assert sm.check_attempt_rebind_eligible("att-reboot") is True

            boot_id[0] = "boot-uuid-after-reboot"
            assert sm.check_attempt_rebind_eligible("att-reboot") is False
            with pytest.raises(WorKernelError) as exc_boot:
                sm.renew_lease("att-reboot", ttl_s=30.0)
            assert exc_boot.value.code == "LEASE_EXPIRED"
            assert _get_attempt_row(db_path, "att-reboot")["status"] == "EXPIRED"
        finally:
            getattr(store, "close", lambda: None)()


def test_healthy_lease_renewal_extends_but_caps_at_hard_deadline() -> None:
    cont_ns = [5_000_000_000_000]  # 5000s
    utc_s = [1_750_000_000.0]
    boot_id = ["boot-stable-9999"]

    with _short_tmp_dir("wk_renew_") as td:
        db_path = Path(td).resolve() / "runtime.db"
        store = RuntimeStore(db_path)
        sm = KernelStateMachine(
            store,
            clock_fn=lambda: cont_ns[0],
            utc_fn=lambda: utc_s[0],
            boot_uuid_fn=lambda: boot_id[0],
        )
        try:
            # Initial: lease expires at +30s (5030s), hard deadline at +50s (5050s).
            _seed_active_attempt(sm, "att-renew", lease_ttl_s=30.0, hard_deadline_s=50.0)

            # Advance 20s (5020s) and request a huge 200s renewal -> must cap at hard_deadline (5050s).
            cont_ns[0] += 20_000_000_000
            utc_s[0] += 20.0
            renewed = sm.renew_lease("att-renew", ttl_s=200.0)
            assert isinstance(renewed, dict)

            if "lease_expires_cont_ns" in renewed and "hard_deadline_cont_ns" in renewed:
                assert renewed["lease_expires_cont_ns"] <= renewed["hard_deadline_cont_ns"]
                assert renewed["lease_expires_cont_ns"] == 5_050_000_000_000

            # At +45s (5045s): past original 30s TTL, still before 50s hard deadline -> MUST be eligible!
            cont_ns[0] += 25_000_000_000
            utc_s[0] += 25.0
            assert sm.check_attempt_rebind_eligible("att-renew") is True

            # At +51s (5051s): 1s past hard deadline (5050s) -> MUST be expired (proves cap worked!).
            cont_ns[0] += 6_000_000_000
            utc_s[0] += 6.0
            assert sm.check_attempt_rebind_eligible("att-renew") is False
            with pytest.raises(WorKernelError) as exc:
                sm.renew_lease("att-renew", ttl_s=30.0)
            assert exc.value.code == "LEASE_EXPIRED"
            assert _get_attempt_row(db_path, "att-renew")["status"] == "EXPIRED"
        finally:
            getattr(store, "close", lambda: None)()


# ---------------------------------------------------------------------------
# 5. WorkernelDaemon broker.sock atomic hot-rebind vs expired rejection
# ---------------------------------------------------------------------------


def test_daemon_broker_hot_rebind_for_eligible_attempt_and_rejects_expired(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cont_ns = [9_000_000_000_000]
    utc_s = [1_750_000_000.0]
    boot_id = ["boot-daemon-0001"]

    with _short_tmp_dir("wk_dmn_") as td:
        root = Path(td).resolve()
        fake_home = root / "fh"
        fake_home.mkdir()
        monkeypatch.setenv("HOME", str(fake_home))

        coco_home = root / "coco"
        init_coco_home(coco_home)
        db_path = coco_home / "workernel" / "runtime.db"
        store = RuntimeStore(db_path)
        sm = KernelStateMachine(
            store,
            clock_fn=lambda: cont_ns[0],
            utc_fn=lambda: utc_s[0],
            boot_uuid_fn=lambda: boot_id[0],
        )
        auth = PrincipalAuthenticator(secrets.token_hex(32), secrets.token_hex(32))
        runner = ZeroOrphanRunner(store, coco_home)

        daemon1 = WorkernelDaemon(coco_home, store, sm, auth, runner)
        daemon2 = WorkernelDaemon(coco_home, store, sm, auth, runner)
        try:
            # Eligible active attempt.
            _seed_active_attempt(sm, "att-d1", lease_ttl_s=30.0, hard_deadline_s=120.0)
            auth.register_attempt("att-d1", secrets.token_hex(32))
            box_dir = root / "b1"
            (box_dir / "ipc").mkdir(parents=True)

            sock1 = daemon1.start_broker("att-d1", box_dir)
            assert sock1.exists()
            assert sock1.name == "broker.sock"
            ino1 = sock1.stat().st_ino

            # Confirm socket accepts connections.
            c1 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            c1.settimeout(5.0)
            c1.connect(str(sock1))
            c1.close()

            # Atomic hot-rebind via daemon2 while sock1 path still exists (os.replace).
            cont_ns[0] += 10_000_000_000  # still within 30s TTL
            utc_s[0] += 10.0
            sock2 = daemon2.rebind_broker("att-d1", box_dir)
            assert sock2 == sock1
            assert sock2.exists()
            ino2 = sock2.stat().st_ino
            assert ino2 != ino1, "Atomic os.replace rebind must replace socket with a fresh inode"

            # Fresh client connects to rebound socket seamlessly.
            c2 = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            c2.settimeout(5.0)
            c2.connect(str(sock2))
            c2.close()

            # Now simulate wall-clock rollback + continuous lease expiration -> rebind MUST fail!
            cont_ns[0] += 40_000_000_000  # past 30s TTL
            utc_s[0] -= 3600.0  # rollback attack!
            with pytest.raises(WorKernelError):
                daemon2.rebind_broker("att-d1", box_dir)

            # Terminal attempt (HARVESTED) MUST also be rejected on rebind.
            active2 = _seed_active_attempt(sm, "att-d2", lease_ttl_s=60.0, hard_deadline_s=300.0)
            v = _extract_version(active2)
            s = sm.transition_attempt("att-d2", v, "SEALING")
            sm.transition_attempt("att-d2", _extract_version(s), "HARVESTED")
            box_dir2 = root / "b2"
            (box_dir2 / "ipc").mkdir(parents=True)
            with pytest.raises(WorKernelError):
                daemon2.rebind_broker("att-d2", box_dir2)
        finally:
            daemon2.stop()
            daemon1.stop()
            getattr(store, "close", lambda: None)()
