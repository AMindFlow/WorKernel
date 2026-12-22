"""Write-ahead launchd rooms with kernel-confirmed zero-orphan recovery."""

import errno
import json
import math
import os
from pathlib import Path
import plistlib
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
import unicodedata

from workernel.errors import WorKernelError
from workernel.fence.home_layout import ensure_control_plane_subdir
from workernel.kernel.clock import boot_session_uuid, continuous_time_ns, utc_now_ts
from workernel.kernel.storage import RuntimeStore
from . import coalition

_ACTIVE = "('SPAWNING','RUNNING','REAPING','DIRTY')"


def _publish(path, value):
    staged = path.with_suffix('.new')
    staged.write_text(json.dumps(value), encoding='utf-8')
    os.replace(staged, path)


def _room_main(root):
    """The launchd-owned guardian stays alive while the controller records ownership."""
    root = Path(root)
    config = json.loads((root / 'command.json').read_text())
    deadline = config['deadline_cont_ns']
    hard_deadline_utc = config['hard_deadline_utc']
    _publish(root / 'ready.json', {'pid': os.getpid(),
                                  'coalition_id': coalition.pid_coalition(os.getpid())})
    while not (root / 'go').exists():
        if continuous_time_ns() >= deadline or utc_now_ts() >= hard_deadline_utc:
            return
        time.sleep(.02)
    if continuous_time_ns() >= deadline or utc_now_ts() >= hard_deadline_utc:
        return
    argv = config['argv']
    if config['profile'] is not None:
        argv = ['/usr/bin/sandbox-exec', '-p', config['profile'], *argv]
    child_env = None
    if isinstance(config.get('env_overrides'), dict) and config['env_overrides']:
        child_env = {**os.environ, **{str(k): str(v) for k, v in config['env_overrides'].items()}}
    with (root / 'stdout').open('wb') as stdout, (root / 'stderr').open('wb') as stderr:
        child = subprocess.Popen(argv, cwd=config['cwd'], stdout=stdout, stderr=stderr,
                                 env=child_env, start_new_session=True)
        _publish(root / 'child.json', {'pid': child.pid})
        timed_out = False
        while child.poll() is None:
            if continuous_time_ns() >= deadline or utc_now_ts() >= hard_deadline_utc:
                timed_out = True
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                break
            try:
                child.wait(timeout=min(.1, max(.001, (deadline - continuous_time_ns()) / 1e9)))
            except subprocess.TimeoutExpired:
                pass
        rc = child.wait()
        _publish(root / 'result.json', {'returncode': rc, 'timed_out': timed_out})
    # Keep the coalition discoverable until the controller starts reaping. If the
    # controller died, the durable label/coalition still permits restart recovery.
    time.sleep(2)


class ZeroOrphanRunner:
    def __init__(self, store: RuntimeStore, coco_home: Path, *, telemetry_fn=None):
        self.store = store
        self.coco_home = Path(coco_home)
        self.telemetry_fn = (coalition.coalition_info_resource_usage
                             if telemetry_fn is None else telemetry_fn)
        self._lock = threading.RLock()

    def _dirty(self, attempt_id, exc, exec_id=None):
        with self.store.transaction() as conn:
            conn.execute("UPDATE attempts SET status='QUARANTINED_DIRTY', "
                         "state_version=state_version+1 WHERE attempt_id=? "
                         "AND status!='QUARANTINED_DIRTY'", (attempt_id,))
            if exec_id is not None:
                conn.execute("UPDATE attempt_executions SET status='DIRTY' WHERE exec_id=?", (exec_id,))
        raise WorKernelError('QUARANTINED_DIRTY', 'Room cleanup could not be proven',
                             {'attempt_id': attempt_id, 'reason': str(exc)}) from exc

    def _status(self, exec_id, status, coalition_id=None):
        with self.store.transaction() as conn:
            conn.execute('UPDATE attempt_executions SET status=?, '
                         'coalition_id=COALESCE(?,coalition_id) WHERE exec_id=?',
                         (status, coalition_id, exec_id))

    def _usage(self, cid):
        usage = self.telemetry_fn(cid)
        if (not isinstance(usage, dict) or usage.get('return_code', 0) != 0
                or usage.get('errno', 0) != 0 or usage.get('error')
                or usage.get('status', 'ok') not in ('ok', 'pass', 'success')
                or type(usage.get('live_tasks')) is not int or usage['live_tasks'] < 0):
            raise ValueError(f'Unknown or failed coalition telemetry: {usage!r}')
        return usage

    def _attempt_boot(self, attempt_id):
        with self.store.transaction() as conn:
            row = conn.execute('SELECT boot_uuid FROM attempts WHERE attempt_id=?', (attempt_id,)).fetchone()
            return row['boot_uuid'] if row else None

    def _reap(self, row):
        try:
            current_boot = boot_session_uuid()
            prefix = f"com.coco.workernel.{current_boot.replace('-', '')[:8]}."
            row_boot = row.get('boot_uuid') or self._attempt_boot(row['attempt_id'])
            if row_boot and row_boot != current_boot:
                # Genuine prior-boot execution: never enumerate or signal stale coalition IDs across reboots.
                self._status(row['exec_id'], 'REAPED')
                return {'exec_id': row['exec_id'], 'status': 'REAPED', 'live_tasks': 0}
            if not row_boot:
                raise ValueError('Room boot identity is unknown')
            cid = row['coalition_id']
            if cid is None:
                cid = coalition.discover_coalition(row['launchd_label'])
            # Consult injected and real telemetry before any potentially unsafe signal.
            usage = self._usage(cid)
            if not row['launchd_label'].startswith(prefix):
                raise ValueError('Room launchd label boot prefix mismatches current boot')
            if not cid or cid in (coalition.pid_coalition(os.getpid()), coalition.pid_coalition(1)):
                raise ValueError('Room is not isolated from controller')
            self._status(row['exec_id'], 'REAPING', cid)
            start = time.monotonic()
            while usage['live_tasks']:
                elapsed = time.monotonic() - start
                if elapsed >= 5:
                    raise TimeoutError('Coalition remains live after SIGKILL')
                sig = signal.SIGTERM if elapsed < .5 else signal.SIGKILL
                try:
                    for pid, identity in coalition.list_members(cid).items():
                        try:
                            coalition.signal_member(pid, identity, cid, sig)
                        except ProcessLookupError:
                            pass
                except OSError as exc:
                    if exc.errno != errno.EAGAIN:
                        raise
                time.sleep(.05)
                usage = self._usage(cid)
            coalition.bootout(row['launchd_label'])
            self._status(row['exec_id'], 'REAPED', cid)
            return {'exec_id': row['exec_id'], 'status': 'REAPED', 'live_tasks': 0}
        except Exception as exc:
            self._dirty(row['attempt_id'], exc, row['exec_id'])

    def _rows(self, attempt_id=None):
        with self.store.transaction() as conn:
            sql = f'SELECT * FROM attempt_executions WHERE status IN {_ACTIVE}'
            params = ()
            if attempt_id is not None:
                sql += ' AND attempt_id=?'
                params = (attempt_id,)
            return [dict(row) for row in conn.execute(sql, params)]

    def _reap_all(self, rows):
        results, failures = [], []
        for row in rows:
            try:
                results.append(self._reap(row))
            except Exception as exc:
                failures.append({'exec_id': row['exec_id'], 'reason': str(exc)})
        if failures:
            raise WorKernelError('QUARANTINED_DIRTY', 'Room cleanup could not be proven',
                                 {'failures': failures})
        return results

    def reap_attempt_rooms(self, attempt_id):
        with self._lock:
            results = self._reap_all(self._rows(attempt_id))
            return {'attempt_id': attempt_id, 'status': 'REAPED', 'live_tasks': 0,
                    'executions': results}

    def recover_orphaned_rooms(self):
        with self._lock:
            return self._reap_all(self._rows())

    def run_in_room(self, attempt_id, argv, cwd, *, profile=None, timeout_s=15.0, env_overrides=None):
        if (not isinstance(attempt_id, str) or not attempt_id
                or any(c == '/' or c.isspace() or unicodedata.category(c) == 'Cc' for c in attempt_id)):
            raise WorKernelError('INVALID_COMMAND', 'Invalid attempt identifier')
        if (not isinstance(argv, (list, tuple)) or not argv
                or any(not isinstance(arg, str) or '\0' in arg for arg in argv)
                or not isinstance(timeout_s, (int, float))
                or isinstance(timeout_s, bool) or not math.isfinite(timeout_s) or timeout_s <= 0
                or (profile is not None and not isinstance(profile, str))
                or (env_overrides is not None and (not isinstance(env_overrides, dict)
                    or any(not isinstance(k, str) or not isinstance(v, str) or '\0' in k or '\0' in v
                           for k, v in env_overrides.items())))):
            raise WorKernelError('INVALID_COMMAND', 'Invalid command or timeout')
        cwd = Path(cwd).resolve(strict=True)
        with self._lock:
            return self._run(attempt_id, list(argv), cwd, profile, timeout_s, env_overrides)

    def _run(self, attempt_id, argv, cwd, profile, timeout_s, env_overrides=None):
        exec_id = uuid.uuid4().hex
        current_boot = boot_session_uuid()
        boot = current_boot.replace('-', '')[:8]
        label = f'com.coco.workernel.{boot}.{attempt_id}.{exec_id}'
        with self.store.transaction() as conn:
            attempt = conn.execute('SELECT * FROM attempts WHERE attempt_id=?', (attempt_id,)).fetchone()
            now, now_utc = continuous_time_ns(), utc_now_ts()
            if (attempt is None or attempt['status'] != 'ACTIVE'
                    or attempt['boot_uuid'] != current_boot
                    or attempt['lease_expires_cont_ns'] is None
                    or attempt['hard_deadline_cont_ns'] is None
                    or attempt['hard_deadline_utc'] is None
                    or now >= attempt['lease_expires_cont_ns']
                    or now >= attempt['hard_deadline_cont_ns']
                    or now_utc >= attempt['hard_deadline_utc']):
                raise WorKernelError('REBIND_NOT_ELIGIBLE', 'Attempt has no eligible active lease')
            task = conn.execute('SELECT current_attempt_id FROM tasks WHERE wave_id=? AND task_id=?',
                                (attempt['wave_id'], attempt['task_id'])).fetchone()
            if task is not None and task['current_attempt_id'] != attempt_id:
                raise WorKernelError('REBIND_NOT_ELIGIBLE', 'Attempt is no longer current')
            if conn.execute('SELECT COUNT(*) FROM active_file_io WHERE attempt_id=?',
                            (attempt_id,)).fetchone()[0]:
                raise WorKernelError('FILE_IO_IN_PROGRESS', 'Native file I/O lock is held for attempt')
            timeout_ns = int(min(timeout_s, 1e9) * 1e9)
            utc_remaining_ns = int(min(attempt['hard_deadline_utc'] - now_utc, 1e9) * 1e9)
            deadline = min(now + timeout_ns, attempt['lease_expires_cont_ns'],
                           attempt['hard_deadline_cont_ns'],
                           now + utc_remaining_ns)
            hard_deadline_utc = attempt['hard_deadline_utc']
            conn.execute('INSERT INTO attempt_executions '
                         '(exec_id, attempt_id, launchd_label, coalition_id, status, deadline_cont_ns, boot_uuid) '
                         "VALUES (?, ?, ?, NULL, 'SPAWNING', ?, ?)",
                         (exec_id, attempt_id, label, deadline, current_boot))
        row = {'exec_id': exec_id, 'attempt_id': attempt_id, 'launchd_label': label,
               'coalition_id': None, 'boot_uuid': current_boot}
        bootstrapped = False
        try:
            root = ensure_control_plane_subdir(self.coco_home, 'rooms') / exec_id
            root.mkdir(mode=0o700)
            ensure_control_plane_subdir(self.coco_home, f'rooms/{exec_id}')
            _publish(root / 'command.json', {'argv': argv, 'cwd': str(cwd), 'profile': profile,
                                             'deadline_cont_ns': deadline,
                                             'hard_deadline_utc': hard_deadline_utc,
                                             'env_overrides': env_overrides})
            source = str(Path(__file__).resolve().parents[2])
            code = (f'import sys; sys.path.insert(0, {source!r}); '
                    f'from workernel.runner.runner import _room_main; _room_main({str(root)!r})')
            plist = root / 'job.plist'
            plist.write_bytes(plistlib.dumps({'Label': label, 'RunAtLoad': True,
                'AbandonProcessGroup': True, 'ProgramArguments': [sys.executable, '-B', '-c', code],
                'StandardErrorPath': str(root / 'guardian.stderr')}))
            result = coalition.bootstrap(plist)
            if result.returncode:
                detail = result.stderr + result.stdout
                restricted = any(word in detail.lower() for word in
                                 ('operation not permitted', 'permission denied', 'sandbox'))
                if result.returncode == errno.EIO and not restricted:
                    baseline = subprocess.run(['/usr/bin/sandbox-exec', '-p',
                        '(version 1)(allow default)', '/usr/bin/true'],
                        capture_output=True, text=True, timeout=5)
                    restricted = any(word in baseline.stderr.lower() for word in
                                     ('operation not permitted', 'permission denied'))
                if restricted:
                    # A denied bootstrap cannot have started this unique service.
                    self._status(exec_id, 'SPAWN_DENIED')
                    return {'status': 'sandbox_restricted', 'exec_id': exec_id, 'reason': detail}
                raise OSError(result.returncode, detail)
            bootstrapped = True
            while not (root / 'ready.json').exists():
                if continuous_time_ns() >= deadline or utc_now_ts() >= hard_deadline_utc:
                    raise TimeoutError('launchd guardian did not report ownership')
                time.sleep(.02)
            ready = json.loads((root / 'ready.json').read_text())
            cid = ready['coalition_id']
            row['coalition_id'] = cid
            if not cid or cid in (coalition.pid_coalition(os.getpid()), coalition.pid_coalition(1)):
                raise ValueError('Resource coalition is not isolated')
            self._status(exec_id, 'RUNNING', cid)
            if continuous_time_ns() >= deadline or utc_now_ts() >= hard_deadline_utc:
                raise TimeoutError('Attempt deadline elapsed before command start')
            (root / 'go').touch()
            while (not (root / 'result.json').exists() and continuous_time_ns() < deadline
                   and utc_now_ts() < hard_deadline_utc):
                exited = coalition.wait_exit(ready['pid'], min(.1, max(0, (deadline - continuous_time_ns()) / 1e9)))
                if exited and not (root / 'result.json').exists():
                    raise RuntimeError('Room guardian exited without a command result')
            outcome = (json.loads((root / 'result.json').read_text())
                       if (root / 'result.json').exists() else {'timed_out': True, 'returncode': None})
        except Exception as exc:
            if bootstrapped:
                try:
                    self._reap(row)
                except Exception as cleanup_exc:
                    exc.add_note(f'Best-effort room cleanup failed: {cleanup_exc}')
            self._dirty(attempt_id, exc, exec_id)
        reaped = self._reap(row)
        output = {}
        for name in ('stdout', 'stderr'):
            try:
                with (root / name).open('rb') as stream:
                    output[name] = stream.read(16 * 1024 * 1024).decode(errors='replace')
            except FileNotFoundError:
                output[name] = ''
        return {**reaped, **outcome, **output}
