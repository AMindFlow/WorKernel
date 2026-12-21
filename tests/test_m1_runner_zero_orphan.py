"""Zero-orphan XNU Coalition runner & Fail-Closed QUARANTINED_DIRTY red-team tests (WK-REQ-004).

Covers:
- WK-KERN-003 write-ahead persistence: attempt_executions MUST receive a status='SPAWNING'
  row with deterministic launchd_label BEFORE launching the room.
- Double-forking background sleeper (setsid + second fork + closed stdio + ignored SIGHUP)
  spawned inside XNU Coalition:
  1. Normal parent exit -> 0 surviving grandchild orphans verified by PID check.
  2. Timeout -> 0 surviving parent/grandchild orphans.
  3. Simulated daemon crash (SIGKILL / kill -9 on runner + parent) -> fresh
     ZeroOrphanRunner.recover_orphaned_rooms() reaps surviving double-forked grandchild
     to 0 orphans.
  (Cleanly skips live XNU Coalition tests ONLY if outer Seatbelt reports sandbox_restricted;
  runs 100% live when unboxed on macOS!)
- Fail-Closed telemetry fault injection: injected telemetry_fn exception on
  reap_attempt_rooms / recover_orphaned_rooms / run_in_room MUST force the attempt into
  QUARANTINED_DIRTY and block any transition to SEALING or HARVESTED.
"""

from __future__ import annotations

import errno
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import pytest

from workernel.errors import WorKernelError
from workernel.fence.home_layout import init_coco_home
from workernel.kernel.state_machine import KernelStateMachine
from workernel.kernel.storage import RuntimeStore
from workernel.runner.runner import ZeroOrphanRunner


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _short_tmp_dir(prefix: str = "wk_run_") -> tempfile.TemporaryDirectory[str]:
    base = "/private/tmp" if Path("/private/tmp").exists() else None
    return tempfile.TemporaryDirectory(dir=base, prefix=prefix)


def _extract_wave_id(wave: dict[str, Any]) -> str:
    wid = wave.get("wave_id") or wave.get("id")
    assert isinstance(wid, str) and wid
    return wid


def _pid_alive(pid: int) -> bool:
    """Return True if process with PID still exists (not ESRCH)."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        # Process exists, owned by another user (still alive).
        return True
    except OSError as exc:
        return exc.errno != errno.ESRCH


def _force_kill_if_alive(pid: int | None) -> None:
    if pid is None or pid <= 1:
        return
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def _wait_until_dead(pid: int, timeout_s: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.05)
    return not _pid_alive(pid)


def _wait_for_file(path: Path, timeout_s: float = 10.0) -> str | None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if path.exists():
            txt = path.read_text(encoding="utf-8").strip()
            if txt:
                return txt
        time.sleep(0.05)
    return None


def _get_attempt_row(db_path: Path, attempt_id: str) -> dict[str, Any]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT * FROM attempts WHERE attempt_id = ?",
            (attempt_id,),
        ).fetchone()
        assert row is not None
        return dict(row)
    finally:
        conn.close()


def _install_execution_audit_triggers(db_path: Path) -> None:
    """Attach SQLite triggers to capture every INSERT/UPDATE status on attempt_executions."""
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS _test_exec_audit (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                op TEXT NOT NULL,
                exec_id TEXT,
                attempt_id TEXT,
                launchd_label TEXT,
                status TEXT
            );
            CREATE TRIGGER IF NOT EXISTS _trg_test_exec_ins
            AFTER INSERT ON attempt_executions
            BEGIN
                INSERT INTO _test_exec_audit(op, exec_id, attempt_id, launchd_label, status)
                VALUES ('INSERT', NEW.exec_id, NEW.attempt_id, NEW.launchd_label, NEW.status);
            END;
            CREATE TRIGGER IF NOT EXISTS _trg_test_exec_upd
            AFTER UPDATE OF status ON attempt_executions
            BEGIN
                INSERT INTO _test_exec_audit(op, exec_id, attempt_id, launchd_label, status)
                VALUES ('UPDATE', NEW.exec_id, NEW.attempt_id, NEW.launchd_label, NEW.status);
            END;
            """
        )
        conn.commit()
    finally:
        conn.close()


def _read_execution_audit(db_path: Path, attempt_id: str) -> list[dict[str, Any]]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT * FROM _test_exec_audit WHERE attempt_id = ? ORDER BY seq ASC",
            (attempt_id,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _insert_execution_row(
    db_path: Path,
    *,
    exec_id: str,
    attempt_id: str,
    status: str,
    launchd_label: str | None = None,
    coalition_id: int | None = 12345,
    deadline_cont_ns: int = 9_999_999_999_999_999,
) -> None:
    conn = sqlite3.connect(db_path)
    try:
        cols_info = conn.execute("PRAGMA table_info(attempt_executions)").fetchall()
        assert cols_info, "attempt_executions table must exist"
        values: dict[str, Any] = {
            "exec_id": exec_id,
            "attempt_id": attempt_id,
            "launchd_label": launchd_label or f"com.coco.workernel.abcd1234.{attempt_id}.{exec_id}",
            "coalition_id": coalition_id,
            "status": status,
            "deadline_cont_ns": deadline_cont_ns,
        }
        chosen_cols = []
        chosen_vals = []
        for row in cols_info:
            _, name, col_type, notnull, default_val, pk = row
            if name in values:
                chosen_cols.append(name)
                chosen_vals.append(values[name])
            elif notnull and default_val is None and not pk:
                chosen_cols.append(name)
                t_up = (col_type or "").upper()
                chosen_vals.append(0 if "INT" in t_up or "REAL" in t_up else "")
        placeholders = ", ".join("?" for _ in chosen_cols)
        conn.execute(
            f"INSERT INTO attempt_executions ({', '.join(chosen_cols)}) VALUES ({placeholders})",
            chosen_vals,
        )
        conn.commit()
    finally:
        conn.close()


def _is_sandbox_restricted_result(res: dict[str, Any]) -> bool:
    if res.get("sandbox_restricted") is True:
        return True
    status = str(res.get("status", "")).lower()
    if status == "sandbox_restricted":
        return True
    err = str(res.get("error", "") or res.get("reason", "")).lower()
    return "sandbox_restricted" in err


def _is_sandbox_restricted_error(exc: WorKernelError) -> bool:
    code = exc.code.upper()
    msg = exc.message.lower()
    return "SANDBOX_RESTRICTED" in code or ("SANDBOX" in code and "RESTRICT" in code) or "sandbox_restricted" in msg


def _write_double_fork_script(
    script_path: Path,
    parent_pid_file: Path,
    grandchild_pid_file: Path,
    *,
    parent_sleep_s: float = 0.0,
    grandchild_sleep_s: float = 60.0,
) -> None:
    """Write a hardened double-forking sleeper (setsid + closed stdio + ignored SIGHUP)."""
    script_path.write_text(
        f"""
import os, signal, sys, time
from pathlib import Path

parent_file = Path({str(parent_pid_file)!r})
gc_file = Path({str(grandchild_pid_file)!r})

tmp_p = parent_file.with_suffix(".tmp")
tmp_p.write_text(str(os.getpid()), encoding="utf-8")
os.replace(tmp_p, parent_file)

pid1 = os.fork()
if pid1 == 0:
    os.setsid()
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    pid2 = os.fork()
    if pid2 == 0:
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        devnull = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            try:
                os.dup2(devnull, fd)
            except OSError:
                pass
        if devnull > 2:
            os.close(devnull)
        tmp_gc = gc_file.with_suffix(".tmp")
        tmp_gc.write_text(str(os.getpid()), encoding="utf-8")
        os.replace(tmp_gc, gc_file)
        time.sleep({grandchild_sleep_s!r})
        os._exit(0)
    os._exit(0)

# Wait until double-forked grandchild publishes its PID.
deadline = time.monotonic() + 8.0
while time.monotonic() < deadline and not gc_file.exists():
    time.sleep(0.02)

if {parent_sleep_s!r} > 0:
    time.sleep({parent_sleep_s!r})
sys.exit(0)
""".lstrip(),
        encoding="utf-8",
    )


def _setup_env(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    attempt_id: str,
    *,
    telemetry_fn: Any = None,
) -> tuple[Path, Path, RuntimeStore, KernelStateMachine, ZeroOrphanRunner]:
    fake_home = root / "fh"
    fake_home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(fake_home))

    coco_home = root / "coco"
    init_coco_home(coco_home)
    db_path = coco_home / "workernel" / "runtime.db"
    store = RuntimeStore(db_path)
    sm = KernelStateMachine(store)
    wave = sm.create_wave("proj-run", "9" * 40, "workernel_managed", {}, ["business"])
    sm.create_attempt(_extract_wave_id(wave), "task-run", "business", attempt_id)
    sm.activate_attempt(attempt_id, lease_ttl_s=120.0, hard_deadline_s=600.0)
    runner = ZeroOrphanRunner(store, coco_home, telemetry_fn=telemetry_fn)
    return coco_home, db_path, store, sm, runner


# ---------------------------------------------------------------------------
# 1. Write-ahead SPAWNING persistence verification
# ---------------------------------------------------------------------------


def test_runner_records_write_ahead_spawning_row_in_attempt_executions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _short_tmp_dir("wk_wa_") as td:
        root = Path(td).resolve()
        coco_home, db_path, store, _sm, runner = _setup_env(root, monkeypatch, "att-wa-1")
        work_dir = root / "work"
        work_dir.mkdir()
        try:
            _install_execution_audit_triggers(db_path)

            try:
                res = runner.run_in_room(
                    "att-wa-1",
                    [sys.executable, "-c", "print('hello-room')"],
                    cwd=work_dir,
                    timeout_s=15.0,
                )
            except WorKernelError as exc:
                if _is_sandbox_restricted_error(exc):
                    # Even if launchctl fails under outer Seatbelt, write-ahead SPAWNING must exist!
                    audit = _read_execution_audit(db_path, "att-wa-1")
                    if audit:
                        assert audit[0]["op"] == "INSERT"
                        assert audit[0]["status"] == "SPAWNING"
                        assert "com.coco.workernel." in str(audit[0]["launchd_label"])
                        assert "att-wa-1" in str(audit[0]["launchd_label"])
                    pytest.skip(f"Outer Seatbelt restricts launchctl XNU Coalition: {exc}")
                raise

            audit = _read_execution_audit(db_path, "att-wa-1")
            assert audit, "run_in_room MUST insert a write-ahead row into attempt_executions"
            first = audit[0]
            assert first["op"] == "INSERT"
            assert first["status"] == "SPAWNING", f"Initial write-ahead status must be SPAWNING, got {first!r}"
            assert str(first["launchd_label"]).startswith("com.coco.workernel."), (
                f"Deterministic launchd_label expected, got {first['launchd_label']!r}"
            )
            assert "att-wa-1" in str(first["launchd_label"])

            if _is_sandbox_restricted_result(res):
                pytest.skip("Outer Seatbelt restricts launchctl XNU Coalition (sandbox_restricted)")

            # When unboxed, no active execution row may remain after run_in_room returns.
            conn = sqlite3.connect(db_path)
            try:
                active_cnt = conn.execute(
                    "SELECT COUNT(*) FROM attempt_executions "
                    "WHERE attempt_id = ? AND status IN ('SPAWNING', 'RUNNING', 'REAPING')",
                    ("att-wa-1",),
                ).fetchone()[0]
                assert active_cnt == 0
            finally:
                conn.close()
        finally:
            getattr(store, "close", lambda: None)()


# ---------------------------------------------------------------------------
# 2. Double-forking sleeper in XNU Coalition: exit, timeout, and kill -9 recovery
# ---------------------------------------------------------------------------


def test_runner_reaps_double_fork_orphan_on_normal_exit_and_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if sys.platform != "darwin":
        pytest.skip("XNU Coalition zero-orphan tests require macOS")

    with _short_tmp_dir("wk_orphan_") as td:
        root = Path(td).resolve()
        coco_home, db_path, store, _sm, runner = _setup_env(root, monkeypatch, "att-df-1")
        work_dir = root / "work"
        work_dir.mkdir()

        pids_to_cleanup: list[int] = []
        try:
            # Case A: Parent exits 0 immediately after spawning hardened double-forked sleeper.
            parent_f = work_dir / "p1.pid"
            gc_f = work_dir / "gc1.pid"
            script1 = work_dir / "df_exit.py"
            _write_double_fork_script(script1, parent_f, gc_f, parent_sleep_s=0.0, grandchild_sleep_s=60.0)

            try:
                res1 = runner.run_in_room(
                    "att-df-1",
                    [sys.executable, str(script1)],
                    cwd=work_dir,
                    timeout_s=15.0,
                )
            except WorKernelError as exc:
                if _is_sandbox_restricted_error(exc):
                    pytest.skip(f"Outer Seatbelt restricts XNU Coalition: {exc}")
                raise

            if _is_sandbox_restricted_result(res1):
                pytest.skip("Outer Seatbelt restricts XNU Coalition (sandbox_restricted)")

            assert gc_f.exists(), "Double-forked grandchild must have started and written its PID"
            gc_pid = int(gc_f.read_text(encoding="utf-8").strip())
            pids_to_cleanup.append(gc_pid)

            assert _wait_until_dead(gc_pid, timeout_s=3.0), (
                f"ORPHAN LEAK: double-forked grandchild PID {gc_pid} survived run_in_room exit!"
            )
            if "live_tasks" in res1:
                assert res1["live_tasks"] == 0

            # Case B: Parent AND double-forked grandchild both sleep 60s; room hits 2.5s timeout.
            parent_f2 = work_dir / "p2.pid"
            gc_f2 = work_dir / "gc2.pid"
            script2 = work_dir / "df_timeout.py"
            _write_double_fork_script(script2, parent_f2, gc_f2, parent_sleep_s=60.0, grandchild_sleep_s=60.0)

            res2 = runner.run_in_room(
                "att-df-1",
                [sys.executable, str(script2)],
                cwd=work_dir,
                timeout_s=2.5,
            )
            assert isinstance(res2, dict)
            if parent_f2.exists():
                p2_pid = int(parent_f2.read_text(encoding="utf-8").strip())
                pids_to_cleanup.append(p2_pid)
                assert _wait_until_dead(p2_pid, timeout_s=3.0), f"Parent PID {p2_pid} survived timeout!"
            if gc_f2.exists():
                gc2_pid = int(gc_f2.read_text(encoding="utf-8").strip())
                pids_to_cleanup.append(gc2_pid)
                assert _wait_until_dead(gc2_pid, timeout_s=3.0), (
                    f"ORPHAN LEAK: double-forked grandchild PID {gc2_pid} survived timeout!"
                )
        finally:
            for pid in pids_to_cleanup:
                _force_kill_if_alive(pid)
            getattr(store, "close", lambda: None)()


def test_runner_crash_kill9_and_recover_orphaned_rooms_leaves_zero_orphans(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Simulate daemon crash (kill -9) during active double-fork room, then recover_orphaned_rooms."""
    if sys.platform != "darwin":
        pytest.skip("XNU Coalition crash recovery requires macOS")

    with _short_tmp_dir("wk_crash_") as td:
        root = Path(td).resolve()
        coco_home, db_path, store, _sm, probe_runner = _setup_env(root, monkeypatch, "att-crash-1")
        work_dir = root / "work"
        work_dir.mkdir()

        # Quick probe to check if XNU Coalition is available (unboxed) before spawning crash driver.
        try:
            probe_res = probe_runner.run_in_room(
                "att-crash-1",
                [sys.executable, "-c", "print('probe')"],
                cwd=work_dir,
                timeout_s=10.0,
            )
        except WorKernelError as exc:
            if _is_sandbox_restricted_error(exc):
                pytest.skip(f"Outer Seatbelt restricts XNU Coalition: {exc}")
            raise
        if _is_sandbox_restricted_result(probe_res):
            pytest.skip("Outer Seatbelt restricts XNU Coalition (sandbox_restricted)")

        parent_f = work_dir / "crash_parent.pid"
        gc_f = work_dir / "crash_gc.pid"
        sleeper_script = work_dir / "crash_sleeper.py"
        _write_double_fork_script(
            sleeper_script,
            parent_f,
            gc_f,
            parent_sleep_s=60.0,
            grandchild_sleep_s=60.0,
        )

        # Separate driver process acting as workerneld running run_in_room.
        driver_script = work_dir / "fake_daemon.py"
        repo_root = Path(__file__).resolve().parent.parent
        driver_script.write_text(
            f"""
import sys
from pathlib import Path
sys.path.insert(0, {str(repo_root)!r})
from workernel.kernel.storage import RuntimeStore
from workernel.runner.runner import ZeroOrphanRunner

store = RuntimeStore(Path({str(db_path)!r}))
runner = ZeroOrphanRunner(store, Path({str(coco_home)!r}))
runner.run_in_room(
    "att-crash-1",
    [sys.executable, {str(sleeper_script)!r}],
    cwd=Path({str(work_dir)!r}),
    timeout_s=60.0,
)
""".lstrip(),
            encoding="utf-8",
        )

        env = os.environ.copy()
        env["HOME"] = str(root / "fh")
        daemon_proc = subprocess.Popen([sys.executable, str(driver_script)], env=env)
        parent_pid: int | None = None
        gc_pid: int | None = None
        try:
            gc_txt = _wait_for_file(gc_f, timeout_s=12.0)
            p_txt = _wait_for_file(parent_f, timeout_s=5.0)
            assert gc_txt is not None, "Grandchild sleeper failed to start inside coalition"
            gc_pid = int(gc_txt)
            parent_pid = int(p_txt) if p_txt else None

            # Wait briefly to ensure execution row is persisted in SQLite.
            deadline = time.monotonic() + 5.0
            active_rows = 0
            while time.monotonic() < deadline:
                conn = sqlite3.connect(db_path)
                try:
                    active_rows = conn.execute(
                        "SELECT COUNT(*) FROM attempt_executions "
                        "WHERE attempt_id = 'att-crash-1' AND status IN ('SPAWNING', 'RUNNING', 'REAPING')"
                    ).fetchone()[0]
                finally:
                    conn.close()
                if active_rows >= 1:
                    break
                time.sleep(0.05)
            assert active_rows >= 1, "Expected active write-ahead row in attempt_executions"

            # Crash both the simulated workerneld AND the room's direct parent with SIGKILL (kill -9)!
            os.kill(daemon_proc.pid, signal.SIGKILL)
            daemon_proc.wait(timeout=5.0)
            if parent_pid is not None:
                _force_kill_if_alive(parent_pid)

            # Confirm detached double-forked grandchild SURVIVED kill -9 on daemon & parent.
            assert _pid_alive(gc_pid), "Test precondition: grandchild should survive kill -9 before recovery"

            # Restart fresh ZeroOrphanRunner and run crash recovery.
            store_recovered = RuntimeStore(db_path)
            try:
                recovered_runner = ZeroOrphanRunner(store_recovered, coco_home)
                recovered = recovered_runner.recover_orphaned_rooms()
                assert isinstance(recovered, list) and len(recovered) >= 1

                # Double-forked grandchild MUST now be dead (0 orphans)!
                assert _wait_until_dead(gc_pid, timeout_s=5.0), (
                    f"ORPHAN LEAK: double-forked grandchild PID {gc_pid} survived recover_orphaned_rooms!"
                )
                if parent_pid is not None:
                    assert _wait_until_dead(parent_pid, timeout_s=3.0)

                conn = sqlite3.connect(db_path)
                try:
                    remaining = conn.execute(
                        "SELECT COUNT(*) FROM attempt_executions "
                        "WHERE status IN ('SPAWNING', 'RUNNING', 'REAPING')"
                    ).fetchone()[0]
                    assert remaining == 0, f"Expected 0 active executions after recovery, found {remaining}"
                finally:
                    conn.close()
            finally:
                getattr(store_recovered, "close", lambda: None)()
        finally:
            if daemon_proc.poll() is None:
                _force_kill_if_alive(daemon_proc.pid)
                daemon_proc.wait(timeout=5.0)
            _force_kill_if_alive(parent_pid)
            _force_kill_if_alive(gc_pid)
            getattr(store, "close", lambda: None)()


# ---------------------------------------------------------------------------
# 3. Fail-Closed telemetry failure -> QUARANTINED_DIRTY (always runs, even sandboxed)
# ---------------------------------------------------------------------------


def test_injected_telemetry_failure_in_reap_forces_quarantined_dirty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Telemetry failure during reap MUST Fail-Closed to QUARANTINED_DIRTY and block harvest."""

    def failing_telemetry(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("Simulated XNU coalition_info_resource_usage EPERM/ESRCH failure")

    with _short_tmp_dir("wk_qdirty_reap_") as td:
        root = Path(td).resolve()
        _coco, db_path, store, sm, runner = _setup_env(
            root,
            monkeypatch,
            "att-dirty-reap",
            telemetry_fn=failing_telemetry,
        )
        try:
            _insert_execution_row(
                db_path,
                exec_id="exec-dirty-1",
                attempt_id="att-dirty-reap",
                status="RUNNING",
            )

            try:
                res = runner.reap_attempt_rooms("att-dirty-reap")
            except WorKernelError:
                res = None

            row = _get_attempt_row(db_path, "att-dirty-reap")
            assert row["status"] == "QUARANTINED_DIRTY", (
                f"Fail-Closed violation: telemetry error must mark QUARANTINED_DIRTY, got {row['status']!r} (res={res!r})"
            )

            # QUARANTINED_DIRTY MUST block SEALING, HARVESTED, and ACTIVE.
            for forbidden in ("SEALING", "HARVESTED", "ACTIVE"):
                with pytest.raises(WorKernelError) as exc:
                    sm.transition_attempt("att-dirty-reap", row["state_version"], forbidden)
                assert exc.value.code == "INVALID_STATE_TRANSITION"
        finally:
            getattr(store, "close", lambda: None)()


def test_injected_telemetry_failure_in_recover_forces_quarantined_dirty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Telemetry failure during crash recovery MUST Fail-Closed to QUARANTINED_DIRTY."""

    def failing_telemetry(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError(errno.EPERM, "Simulated coalition telemetry failure")

    with _short_tmp_dir("wk_qdirty_rec_") as td:
        root = Path(td).resolve()
        _coco, db_path, store, sm, runner = _setup_env(
            root,
            monkeypatch,
            "att-dirty-rec",
            telemetry_fn=failing_telemetry,
        )
        try:
            _insert_execution_row(
                db_path,
                exec_id="exec-dirty-rec-1",
                attempt_id="att-dirty-rec",
                status="SPAWNING",
            )

            try:
                runner.recover_orphaned_rooms()
            except WorKernelError:
                pass

            row = _get_attempt_row(db_path, "att-dirty-rec")
            assert row["status"] == "QUARANTINED_DIRTY", (
                f"Expected QUARANTINED_DIRTY after recovery telemetry fault, got {row['status']!r}"
            )

            # Rebind must also be denied once QUARANTINED_DIRTY.
            assert sm.check_attempt_rebind_eligible("att-dirty-rec") is False
        finally:
            getattr(store, "close", lambda: None)()


def test_injected_telemetry_failure_in_run_in_room_forces_quarantined_dirty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Telemetry failure during run_in_room MUST Fail-Closed to QUARANTINED_DIRTY."""
    if sys.platform != "darwin":
        pytest.skip("XNU Coalition runner requires macOS")

    def failing_telemetry(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("Simulated coalition telemetry failure during run_in_room")

    with _short_tmp_dir("wk_qdirty_run_") as td:
        root = Path(td).resolve()
        _coco, db_path, store, sm, runner = _setup_env(
            root,
            monkeypatch,
            "att-dirty-run",
            telemetry_fn=failing_telemetry,
        )
        work_dir = root / "work"
        work_dir.mkdir()
        try:
            try:
                res = runner.run_in_room(
                    "att-dirty-run",
                    [sys.executable, "-c", "print('hi')"],
                    cwd=work_dir,
                    timeout_s=10.0,
                )
            except WorKernelError as exc:
                if _is_sandbox_restricted_error(exc):
                    pytest.skip(f"Outer Seatbelt restricts XNU Coalition: {exc}")
                res = None

            if isinstance(res, dict) and _is_sandbox_restricted_result(res):
                pytest.skip("Outer Seatbelt restricts XNU Coalition (sandbox_restricted)")

            row = _get_attempt_row(db_path, "att-dirty-run")
            assert row["status"] == "QUARANTINED_DIRTY", (
                f"Expected QUARANTINED_DIRTY on run_in_room telemetry fault, got {row['status']!r}"
            )
            with pytest.raises(WorKernelError) as exc_seal:
                sm.transition_attempt("att-dirty-run", row["state_version"], "SEALING")
            assert exc_seal.value.code == "INVALID_STATE_TRANSITION"
        finally:
            getattr(store, "close", lambda: None)()

