"""Serialized SQLite WAL storage for runtime state and recovery journals."""

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path


_SCHEMA = """
CREATE TABLE IF NOT EXISTS waves (
    wave_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    contract_oid TEXT NOT NULL,
    requested_mode TEXT NOT NULL,
    host_evidence_json TEXT NOT NULL,
    effective_modes_json TEXT NOT NULL,
    mode_reasons_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    wave_id TEXT NOT NULL REFERENCES waves(wave_id),
    task_id TEXT NOT NULL,
    track TEXT NOT NULL,
    current_attempt_id TEXT REFERENCES attempts(attempt_id),
    PRIMARY KEY (wave_id, task_id)
);
CREATE TABLE IF NOT EXISTS attempts (
    attempt_id TEXT PRIMARY KEY,
    wave_id TEXT NOT NULL,
    task_id TEXT NOT NULL,
    track TEXT NOT NULL,
    effective_isolation_mode TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'CREATED' CHECK (status IN
        ('CREATED','ACTIVE','SEALING','HARVESTED','FAILED','SUPERSEDED','EXPIRED','QUARANTINED_DIRTY')),
    state_version INTEGER NOT NULL DEFAULT 0,
    boot_uuid TEXT,
    lease_expires_cont_ns INTEGER,
    hard_deadline_cont_ns INTEGER,
    hard_deadline_utc REAL,
    FOREIGN KEY (wave_id, task_id) REFERENCES tasks(wave_id, task_id)
);
CREATE TABLE IF NOT EXISTS attempt_runtime (
    attempt_id TEXT PRIMARY KEY REFERENCES attempts(attempt_id),
    wave_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    track TEXT NOT NULL,
    session_id TEXT,
    base_commit TEXT,
    box_dir TEXT,
    workspace_dir TEXT,
    owned_paths_json TEXT,
    coco_context_manifest_json TEXT,
    broker_sock TEXT,
    broker_pid INTEGER,
    proxy_url TEXT,
    proxy_pid INTEGER,
    proxy_token TEXT,
    worker_status TEXT NOT NULL DEFAULT 'idle',
    worker_exit_code INTEGER,
    worker_pid INTEGER,
    worker_result_json TEXT,
    hook_state_file TEXT,
    sealed_commit_oid TEXT,
    materialized INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS attempt_executions (
    exec_id TEXT PRIMARY KEY,
    attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
    launchd_label TEXT NOT NULL UNIQUE,
    coalition_id INTEGER,
    status TEXT NOT NULL,
    deadline_cont_ns INTEGER NOT NULL,
    boot_uuid TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS execution_attempt_status ON attempt_executions(attempt_id, status);
CREATE TABLE IF NOT EXISTS active_file_io (
    io_id TEXT PRIMARY KEY,
    attempt_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    started_cont_ns INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS ipc_idempotency (
    attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
    request_id TEXT NOT NULL,
    req_sha256 TEXT NOT NULL,
    resp_json TEXT NOT NULL,
    PRIMARY KEY (attempt_id, request_id)
);
CREATE TABLE IF NOT EXISTS op_journal (
    op_id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('INIT', 'DONE')),
    deterministic_target_id TEXT NOT NULL,
    result_json TEXT
);
CREATE TABLE IF NOT EXISTS pending_spawns (
    btk TEXT PRIMARY KEY,
    leader_sid TEXT NOT NULL,
    expected_role TEXT NOT NULL,
    attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id),
    consumed INTEGER NOT NULL DEFAULT 0 CHECK (consumed IN (0, 1))
);
CREATE TABLE IF NOT EXISTS session_bindings (
    child_sid TEXT PRIMARY KEY,
    parent_sid TEXT NOT NULL,
    role TEXT NOT NULL,
    btk TEXT NOT NULL UNIQUE REFERENCES pending_spawns(btk),
    attempt_id TEXT NOT NULL REFERENCES attempts(attempt_id)
);
"""


class RuntimeStore:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self._lock = threading.RLock()
        self._depth = 0
        self.conn = sqlite3.connect(self.db_path, isolation_level=None, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        try:
            self.conn.execute("PRAGMA busy_timeout=15000")
            mode = self.conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if mode.lower() != "wal":
                raise RuntimeError("RuntimeStore requires SQLite WAL")
            self.conn.execute("PRAGMA synchronous=FULL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA + "\nCOMMIT;")
            with self.transaction() as conn:
                columns = {row['name'] for row in conn.execute('PRAGMA table_info(attempt_executions)')}
                if 'boot_uuid' not in columns:
                    conn.execute("ALTER TABLE attempt_executions ADD COLUMN boot_uuid TEXT DEFAULT ''")
        except BaseException:
            self.conn.close()
            raise

    @contextmanager
    def transaction(self):
        """Nest state operations in an idempotency transaction using savepoints."""
        with self._lock:
            depth = self._depth
            savepoint = f"runtime_{depth}"
            self.conn.execute("BEGIN IMMEDIATE" if depth == 0 else f"SAVEPOINT {savepoint}")
            self._depth += 1
            try:
                yield self.conn
                self.conn.execute("COMMIT" if depth == 0 else f"RELEASE SAVEPOINT {savepoint}")
            except BaseException:
                if depth == 0:
                    if self.conn.in_transaction:
                        self.conn.rollback()
                else:
                    self.conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                    self.conn.execute(f"RELEASE SAVEPOINT {savepoint}")
                raise
            finally:
                self._depth -= 1

    def close(self):
        with self._lock:
            self.conn.close()
