"""Persistent wave helpers; service callers own attempt creation and dispatch policy.

Insert attempt_runtime before starting helpers, and call them outside an enclosing
SQLite transaction (children open their own store). worker_pid identifies the
supervisor; ZeroOrphanRunner owns the actual command's coalition and lifecycle.
"""

import argparse
from contextlib import ExitStack
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit

from workernel.cleanroom.proxy import AttemptLoopbackProxy
from workernel.errors import WorKernelError
from workernel.fence.home_layout import ensure_control_plane_subdir, control_plane_tmp_dir
from workernel.fence.peer_auth import PrincipalAuthenticator
from workernel.fence.projection import _open_directory, project_workspace, scan_tree_manifest
from workernel.fence.seatbelt import render_worker_profile
from workernel.kernel.daemon import WorkernelDaemon, _UNIX_PATH_LOCK
from workernel.kernel.state_machine import KernelStateMachine
from workernel.kernel.storage import RuntimeStore
from workernel.runner.runner import ZeroOrphanRunner
from workernel.vault.ledger import VaultLedger, _component

_DONE = {'idle', 'completed', 'failed', 'timed_out', 'sandbox_restricted'}
_PROXY_CONFIG_KEYS = frozenset({
    'allowed_hosts', 'allowed_methods', 'allowed_path_prefixes', 'allowed_models',
    'max_requests', 'degraded_mode', 'allow_connect', 'inherit_upstream_proxy',
})
_PROHIBITED = tuple(bytes(value).decode() for value in (
    [97, 110, 116, 104, 114, 111, 112, 105, 99], [99, 108, 97, 117, 100, 101]))


def build_worker_argv(worker_spec, workspace_dir, *, box_dir=None):
    if not isinstance(worker_spec, dict):
        raise WorKernelError('INVALID_COMMAND', 'Worker must be an object')
    # Include provider and nested values as well as every command-bearing field.
    text = json.dumps(worker_spec, ensure_ascii=False).casefold()
    if any(marker in text for marker in _PROHIBITED):
        raise WorKernelError('UNSUPPORTED_PROVIDER_MITNC', 'Prohibited worker provider or model')
    driver = worker_spec.get('driver')
    if driver == 'command':
        argv = worker_spec.get('argv')
        if (not isinstance(argv, list) or not argv or not argv[0]
                or any(not isinstance(arg, str) or '\0' in arg for arg in argv)):
            raise WorKernelError('INVALID_COMMAND', 'argv must be a nonempty string array')
        return list(argv)
    if driver not in {'codex', 'agy'}:
        raise WorKernelError('INVALID_COMMAND', 'Unknown worker driver')
    prompt = worker_spec.get('prompt')
    model = worker_spec.get('model')
    effort = worker_spec.get('reasoning_effort')
    extra = worker_spec.get('extra_args', [])
    if (not isinstance(prompt, str) or not prompt or '\0' in prompt
            or any(value is not None and (not isinstance(value, str) or not value or '\0' in value)
                   for value in (model, effort))
            or not isinstance(extra, list)
            or any(not isinstance(arg, str) or '\0' in arg for arg in extra)):
        raise WorKernelError('INVALID_COMMAND', 'Invalid worker prompt, model or arguments')
    options = {arg.split('=', 1)[0] for arg in extra}
    argv = ['codex', 'exec'] if driver == 'codex' else ['agy']
    if driver == 'codex':
        for flag in ('--skip-git-repo-check', '--ephemeral'):
            if flag not in options:
                argv.append(flag)
        if not options.intersection({'--dangerously-bypass-approvals-and-sandbox', '--sandbox', '-s'}):
            argv.append('--dangerously-bypass-approvals-and-sandbox')
        argv += ['--cd', str(workspace_dir)]
    else:
        if not options.intersection({'--no-server', '--server'}):
            argv.append('--no-server')
        if '--dangerously-skip-permissions' not in options:
            argv.append('--dangerously-skip-permissions')
        if '--log-file' not in options:
            log_file = Path(box_dir or Path(workspace_dir).parent) / 'tmp' / 'agy.log'
            argv += ['--log-file', str(log_file)]
    if model is not None:
        argv += ['--model', model]
    if driver == 'codex':
        if effort is not None:
            argv += ['-c', f'model_reasoning_effort={effort}']
        return argv + extra + [prompt]
    if effort is not None:
        argv += ['--effort', effort]
    if '--output-format' not in options:
        argv += ['--output-format', 'json']
    return argv + extra + ['-p', prompt]


def materialize_attempt_box(coco_home, bare_repo, base_commit, attempt_id, track,
                            vault_root=None, project_slug=None, privacy_tier='cloud-ok',
                            cloud_vault_path=None):
    box = ensure_control_plane_subdir(coco_home, 'boxes') / _component(attempt_id)
    workspace = project_workspace(bare_repo, base_commit, box, track, coco_home=coco_home)
    for name in ('ipc', 'tmp'):
        directory = box / name
        directory.mkdir(mode=0o700)
    manifest = None
    if vault_root is not None:
        context = VaultLedger(vault_root, project_slug, privacy_tier=privacy_tier,
                              cloud_vault_path=cloud_vault_path).export_coco_context(workspace)
        manifest = {name: entry['sha256'] for name, entry in scan_tree_manifest(context).items()}
    return {'box_dir': str(box), 'workspace_dir': str(workspace),
            'base_commit': base_commit, 'materialized': True,
            'coco_context_manifest': manifest,
            'coco_context_manifest_json': json.dumps(manifest)}


def _atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix='.' + path.name + '-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(value, stream, ensure_ascii=False, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def sync_hook_state_file(store, coco_home, hook_state_file=None, leader_session_id=None):
    path = Path(hook_state_file or Path(coco_home) / 'workernel/hook-state.json')
    # Serialize read/merge/publish across independent coordinator processes.
    with store.transaction() as conn:
        leaders = []
        try:
            existing = json.loads(path.read_text(encoding='utf-8'))
        except (FileNotFoundError, ValueError):
            existing = {}
        if isinstance(existing, dict) and isinstance(existing.get('leader_sessions'), list):
            leaders = [sid for sid in existing['leader_sessions'] if isinstance(sid, str)]
        if leader_session_id is not None:
            leaders.append(leader_session_id)
        sessions = {}
        for row in conn.execute("SELECT r.*, a.effective_isolation_mode FROM attempt_runtime r "
                                "JOIN attempts a USING(attempt_id) WHERE a.status IN ('ACTIVE','SEALING')"):
            if row['session_id']:
                sessions[row['session_id']] = {
                    'role': 'worker', 'attempt_id': row['attempt_id'], 'track': row['track'],
                    'isolation_mode': row['effective_isolation_mode'], 'box_dir': row['box_dir'],
                    'allowed_roots': [row['workspace_dir']] if row['workspace_dir'] else [],
                    'active_room': row['worker_status'] == 'running', 'active_file_io': False}
        _atomic_json(path, {'schema_version': 2, 'default_session_role': 'leader',
                            'leader_sessions': list(dict.fromkeys(leaders)), 'sessions': sessions})
    return str(path)


def _runtime(store, attempt_id):
    with store.transaction() as conn:
        row = conn.execute('SELECT r.*, a.status AS attempt_status, a.effective_isolation_mode '
                           'FROM attempt_runtime r JOIN attempts a USING(attempt_id) '
                           'WHERE r.attempt_id=?', (attempt_id,)).fetchone()
    if row is None:
        raise WorKernelError('ATTEMPT_NOT_FOUND', 'Attempt has no runtime record')
    return dict(row)


def _update(store, attempt_id, **fields):
    with store.transaction() as conn:
        conn.execute('UPDATE attempt_runtime SET ' + ', '.join(f'{key}=?' for key in fields)
                     + ' WHERE attempt_id=?', (*fields.values(), attempt_id))


def _alive(pid):
    if not isinstance(pid, int) or pid <= 1:
        return False
    try:
        # Reap helpers that are children of this caller, without blocking.
        if os.waitpid(pid, os.WNOHANG)[0] == pid:
            return False
    except ChildProcessError:
        pass
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def _terminate(pid, expected_config=None):
    if not _alive(pid):
        return
    if pid == os.getpid():
        raise WorKernelError('RUNTIME_STOP_FAILED', 'Cannot terminate the calling coordinator')
    if expected_config is not None:
        command = subprocess.run(['/bin/ps', '-p', str(pid), '-o', 'command='],
                                 capture_output=True, text=True, check=False)
        if not _alive(pid):
            return
        marker = f'-m workernel.kernel.wave_coordinator --serve-runtime {expected_config}'
        if command.returncode or marker not in command.stdout.strip():
            raise WorKernelError('RUNTIME_STOP_FAILED', 'Runtime PID ownership no longer matches')
    for sig, grace in ((signal.SIGTERM, 2.0), (signal.SIGKILL, 2.0)):
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            return
        deadline = time.monotonic() + grace
        while _alive(pid) and time.monotonic() < deadline:
            time.sleep(.02)
        if not _alive(pid):
            return
    raise WorKernelError('RUNTIME_STOP_FAILED', 'Runtime helper did not exit', {'pid': pid})


def _spawn(mode, config_path, *, stderr=subprocess.DEVNULL):
    env = os.environ.copy()
    source = str(Path(__file__).resolve().parents[2])
    env['PYTHONPATH'] = os.pathsep.join(filter(None, (source, env.get('PYTHONPATH'))))
    return subprocess.Popen([sys.executable, '-B', '-m', 'workernel.kernel.wave_coordinator',
                             mode, str(config_path)], env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=stderr,
                            start_new_session=True)


def _socket_ready(path):
    if not path:
        return False
    try:
        target = Path(path)
        path_str = str(target)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(.1)
            if len(path_str.encode('utf-8')) >= 100:
                with _UNIX_PATH_LOCK:
                    old_cwd = os.getcwd()
                    try:
                        os.chdir(target.parent)
                        client.connect(target.name)
                    finally:
                        os.chdir(old_cwd)
            else:
                client.connect(path_str)
        return True
    except OSError:
        return False


def start_attempt_runtime(store, coco_home, attempt_id, *, start_broker=True,
                          proxy_config=None, attempt_secret=None, allowed_pids=(), timeout_s=30.0):
    """Start broker/proxy, persist ownership, and wait for authenticated-service readiness.

    Broker authorization remains deny-by-default. Callers supplying credentials must
    explicitly bind allowed peer PIDs; no same-UID or wildcard PID admission is used.
    """
    row = _runtime(store, attempt_id)
    if not row['materialized'] or (not start_broker and proxy_config is None):
        return row
    if _alive(row['broker_pid']) or _alive(row['proxy_pid']):
        raise WorKernelError('RUNTIME_ALREADY_RUNNING', 'Attempt runtime already running')
    root = ensure_control_plane_subdir(coco_home, f'runtime/{_component(attempt_id)}')
    config_path, ready_path = root / 'runtime-config.json', root / 'ready.json'
    ready_path.unlink(missing_ok=True)
    _atomic_json(config_path, {'coco_home': str(Path(coco_home).resolve()),
                              'db_path': str(store.db_path.resolve()), 'attempt_id': attempt_id,
                              'box_dir': row['box_dir'], 'start_broker': start_broker,
                              'proxy_config': proxy_config, 'allowed_pids': list(allowed_pids),
                              'attempt_secret': attempt_secret or secrets.token_urlsafe(24),
                              'ready_file': str(ready_path)})
    stderr = tempfile.TemporaryFile(mode='w+b', dir=control_plane_tmp_dir(coco_home))
    process = None
    try:
        process = _spawn('--serve-runtime', config_path, stderr=stderr)
        deadline = time.monotonic() + timeout_s
        _update(store, attempt_id, broker_pid=process.pid if start_broker else None,
                proxy_pid=process.pid if proxy_config is not None else None)
        while True:
            if ready_path.exists():
                ready = json.loads(ready_path.read_text())
                if ready.get('error'):
                    raise WorKernelError('RUNTIME_START_FAILED', ready['error'])
                if process.poll() is None and (not start_broker or _socket_ready(ready['broker_sock'])):
                    _update(store, attempt_id, **{k: v for k, v in ready.items()
                                                  if k not in {'proxy_allow_connect', 'upstream_proxy_port'}})
                    return ready
            if process.poll() is not None or time.monotonic() >= deadline:
                raise WorKernelError('RUNTIME_START_FAILED', 'Runtime exited or readiness timed out')
            time.sleep(.02)
    except BaseException as exc:
        if process is not None:
            # Popen must reap its own child to preserve the real exit status.
            try:
                process.wait(timeout=.2)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        _update(store, attempt_id, broker_pid=None, proxy_pid=None, proxy_token=None)
        if isinstance(exc, (WorKernelError, OSError)):
            # A file avoids pipe backpressure for a long-lived detached helper.
            stderr.seek(0, os.SEEK_END)
            stderr.seek(max(0, stderr.tell() - 4096))
            details = {'stderr': stderr.read().decode('utf-8', errors='replace'),
                       'returncode': process.poll() if process is not None else None}
            if isinstance(exc, WorKernelError):
                exc.details.update(details)
            else:
                raise WorKernelError('RUNTIME_START_FAILED', str(exc), details) from exc
        raise
    finally:
        stderr.close()
        config_path.unlink(missing_ok=True)


def _serve_runtime(config):
    stopped = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stopped.set())
    try:
        with ExitStack() as stack:
            store = RuntimeStore(config['db_path'])
            stack.callback(store.close)
            ready = dict(broker_sock=None, broker_pid=None, proxy_url=None,
                         proxy_pid=None, proxy_token=None, proxy_allow_connect=False,
                         upstream_proxy_port=None)
            if config['start_broker']:
                auth = PrincipalAuthenticator(None, None)
                auth.register_attempt(config['attempt_id'], config['attempt_secret'], config['allowed_pids'])
                daemon = WorkernelDaemon(config['coco_home'], store, KernelStateMachine(store),
                                         auth, ZeroOrphanRunner(store, config['coco_home']))
                stack.callback(daemon.stop)
                ready['broker_sock'] = str(daemon.start_broker(config['attempt_id'], config['box_dir']))
                ready['broker_pid'] = os.getpid()
            if config['proxy_config'] is not None:
                if not isinstance(config['proxy_config'], dict):
                    raise WorKernelError('INVALID_PAYLOAD', 'proxy_config must be an object')
                extra_keys = set(config['proxy_config']) - _PROXY_CONFIG_KEYS
                if extra_keys:
                    raise WorKernelError('INVALID_PAYLOAD', f'Unsupported proxy_config keys: {sorted(extra_keys)}')
                token = secrets.token_urlsafe(24)
                proxy = stack.enter_context(AttemptLoopbackProxy(token=token, **config['proxy_config']))
                ready.update(proxy_url=proxy.url, proxy_pid=os.getpid(), proxy_token=token,
                             proxy_allow_connect=proxy.allow_connect,
                             upstream_proxy_port=proxy.upstream_proxy[1] if proxy.upstream_proxy else None)
            _atomic_json(config['ready_file'], ready)
            stopped.wait()
    except Exception as exc:
        _atomic_json(config['ready_file'], {'error': str(exc)})
        raise


def teardown_attempt_runtime(store, coco_home, attempt_id):
    row = _runtime(store, attempt_id)
    root = Path(coco_home) / 'workernel/runtime' / _component(attempt_id)
    for pid in set((row['broker_pid'], row['proxy_pid'])) - {None}:
        _terminate(pid, root / 'runtime-config.json')
    if row['broker_sock']:
        Path(row['broker_sock']).unlink(missing_ok=True)
    _update(store, attempt_id, broker_pid=None, proxy_pid=None, proxy_token=None)
    (root / 'ready.json').unlink(missing_ok=True)
    sync_hook_state_file(store, coco_home, row['hook_state_file'])


def get_wave_status(store, coco_home, wave_id, project_slug=None):
    with store.transaction() as conn:
        wave = conn.execute('SELECT * FROM waves WHERE wave_id=?', (wave_id,)).fetchone()
        if wave is None:
            raise WorKernelError('WAVE_NOT_FOUND', 'Unknown wave')
        wave = dict(wave)
        if project_slug is not None and wave['project_id'] != project_slug:
            raise WorKernelError('PROJECT_BINDING_MISMATCH', 'Wave belongs to another project')
        rows = conn.execute('SELECT a.attempt_id, a.status AS attempt_status, '
                            'a.effective_isolation_mode, r.* FROM attempts a '
                            'LEFT JOIN attempt_runtime r USING(attempt_id) WHERE a.wave_id=? '
                            'ORDER BY a.rowid', (wave_id,)).fetchall()
    for key in ('host_evidence', 'effective_modes', 'mode_reasons'):
        wave[key] = json.loads(wave.pop(key + '_json'))
    attempts = []
    for raw in rows:
        row = dict(raw)
        row['materialized'] = bool(row['materialized'])
        row['worker_status'] = row['worker_status'] or 'idle'
        if row['worker_status'] in {'pending', 'running'} and row['worker_pid'] and not _alive(row['worker_pid']):
            # Reconcile a crashed supervisor so wave.wait never stalls and helpers are cleaned up.
            aid = row['attempt_id']
            reap_err = None
            try:
                ZeroOrphanRunner(store, coco_home).reap_attempt_rooms(aid)
            except Exception as exc:
                reap_err = str(exc)
            try:
                teardown_attempt_runtime(store, coco_home, aid)
            except Exception as exc:
                reap_err = f'{reap_err}; {exc}' if reap_err else str(exc)
            crash_result = {'error': 'Worker supervisor exited unexpectedly', 'error_code': 'WORKER_SUPERVISOR_CRASHED'}
            if reap_err:
                crash_result['cleanup_error'] = reap_err
            _update(store, aid, worker_status='failed', worker_pid=None,
                    worker_result_json=json.dumps(crash_result))
            sync_hook_state_file(store, coco_home, row['hook_state_file'])
            row['worker_status'] = 'failed'
            row['worker_pid'] = None
            row['broker_pid'] = None
            row['proxy_pid'] = None
            row['proxy_token'] = None
            row['worker_result_json'] = json.dumps(crash_result)
        row['broker_alive'] = _alive(row['broker_pid']) and _socket_ready(row['broker_sock'])
        row['worker_result'] = json.loads(row['worker_result_json']) if row['worker_result_json'] else None
        attempts.append(row)
    return {'wave': wave, 'attempts': attempts,
            'hook_state_file': next((row['hook_state_file'] for row in attempts if row['hook_state_file']),
                                    str(Path(coco_home) / 'workernel/hook-state.json')),
            'all_workers_done': all(row['worker_status'] in _DONE for row in attempts)}


def wait_for_wave(store, coco_home, wave_id, project_slug=None, timeout_s=60.0, poll_interval_s=.1):
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
           for v in (timeout_s, poll_interval_s)) or timeout_s < 0 or poll_interval_s <= 0:
        raise WorKernelError('INVALID_PAYLOAD', 'Invalid wait timeout or poll interval')
    deadline = time.monotonic() + timeout_s
    while True:
        result = get_wave_status(store, coco_home, wave_id, project_slug)
        remaining = deadline - time.monotonic()
        if result['all_workers_done'] or remaining <= 0:
            return {**result, 'timed_out': not result['all_workers_done']}
        time.sleep(min(poll_interval_s, remaining))


def verify_and_strip_coco_context(workspace_dir, expected_manifest):
    """Call only after workers/file I/O are quiescent, immediately before harvest.

    None means no context was exported; an unrecorded directory is never stripped.
    Descriptor-relative reads and deletion cannot follow a substituted symlink.
    """
    violation = WorKernelError('PATH_SCOPE_VIOLATION', 'Read-only .coco-context was modified')
    parent = _open_directory(workspace_dir)
    try:
        if expected_manifest is None:
            if '.coco-context' in os.listdir(parent):
                raise violation
            return
        expected = {name: value['sha256'] if isinstance(value, dict) else value
                    for name, value in expected_manifest.items()}
        actual = {}
        directories = set()

        def walk(fd, prefix=''):
            for name in os.listdir(fd):
                rel = f'{prefix}/{name}' if prefix else name
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    directories.add(rel)
                    child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                    try:
                        walk(child, rel)
                    finally:
                        os.close(child)
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                    with os.fdopen(child, 'rb') as stream:
                        opened = os.fstat(stream.fileno())
                        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
                            raise violation
                        actual[rel] = hashlib.file_digest(stream, 'sha256').hexdigest()
                else:
                    raise violation

        def remove_contents(fd):
            os.fchmod(fd, 0o700)
            for name in os.listdir(fd):
                if stat.S_ISDIR(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                    child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                    try:
                        remove_contents(child)
                    finally:
                        os.close(child)
                    os.rmdir(name, dir_fd=fd)
                else:
                    os.unlink(name, dir_fd=fd)

        fd = os.open('.coco-context', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            walk(fd)
            expected_dirs = {str(p) for name in expected for p in Path(name).parents if str(p) != '.'}
            if actual != expected or directories != expected_dirs:
                raise violation
            remove_contents(fd)
        finally:
            os.close(fd)
        os.rmdir('.coco-context', dir_fd=parent)
    except (OSError, WorKernelError) as exc:
        raise violation from exc
    finally:
        os.close(parent)


def start_managed_worker(store, coco_home, attempt_id, worker_spec, *, wait=False,
                         auto_seal=False, worker_timeout_s=60.0):
    row = _runtime(store, attempt_id)
    argv = build_worker_argv(worker_spec, row['workspace_dir'], box_dir=row['box_dir'])
    if argv and not Path(argv[0]).is_absolute():
        resolved_bin = shutil.which(argv[0])
        if resolved_bin:
            argv = [resolved_bin, *argv[1:]]
    if row['effective_isolation_mode'] != 'workernel_managed' or not row['materialized']:
        raise WorKernelError('INVALID_COMMAND', 'Worker requires a materialized managed attempt')
    if (isinstance(worker_timeout_s, bool) or not isinstance(worker_timeout_s, (int, float))
            or not math.isfinite(worker_timeout_s) or worker_timeout_s <= 0):
        raise WorKernelError('INVALID_COMMAND', 'Invalid worker timeout')
    runtime_root = ensure_control_plane_subdir(coco_home, f'runtime/{_component(attempt_id)}')
    proxy_allow_connect = False
    denied_loopback_ports = []
    if row.get('proxy_url'):
        ready_path = runtime_root / 'ready.json'
        if ready_path.is_file():
            ready_data = json.loads(ready_path.read_text(encoding='utf-8'))
            proxy_allow_connect = bool(ready_data.get('proxy_allow_connect', False))
            up_port = ready_data.get('upstream_proxy_port')
            if type(up_port) is int and 1 <= up_port <= 65535:
                denied_loopback_ports.append(up_port)
        for env_key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy'):
            raw = os.environ.get(env_key)
            if raw:
                parsed = urlsplit(raw)
                if parsed.hostname in {'127.0.0.1', 'localhost', '::1'} and parsed.port:
                    denied_loopback_ports.append(parsed.port)
    with store.transaction() as conn:
        changed = conn.execute("UPDATE attempt_runtime SET worker_status='pending' "
                               "WHERE attempt_id=? AND worker_status='idle'", (attempt_id,)).rowcount
        if not changed:
            raise WorKernelError('WORKER_ALREADY_STARTED', 'Worker has already been dispatched')
    config = {'coco_home': str(Path(coco_home).resolve()), 'db_path': str(store.db_path.resolve()),
              'attempt_id': attempt_id, 'argv': argv, 'auto_seal': auto_seal,
              'driver': worker_spec.get('driver'), 'proxy_allow_connect': proxy_allow_connect,
              'denied_loopback_ports': sorted(set(denied_loopback_ports)),
              'worker_timeout_s': worker_timeout_s}
    if wait:
        return _run_worker(store, config)
    path = runtime_root / 'worker-config.json'
    try:
        _atomic_json(path, config)
        process = _spawn('--run-worker', path)
        with store.transaction() as conn:
            conn.execute("UPDATE attempt_runtime SET worker_pid=? WHERE attempt_id=? "
                         "AND worker_status='pending'", (process.pid, attempt_id))
    except Exception as exc:
        _update(store, attempt_id, worker_status='failed', worker_result_json=json.dumps({'error': str(exc)}))
        raise
    return {'worker_pid': process.pid, 'worker_argv': argv, 'worker_status': 'pending'}


def _run_worker(store, config):
    aid, home = config['attempt_id'], Path(config['coco_home'])
    row = _runtime(store, aid)
    _update(store, aid, worker_status='running', worker_pid=os.getpid())
    result, status = {}, 'failed'
    try:
        sync_hook_state_file(store, home, row['hook_state_file'])
        driver = config.get('driver')
        temporary = Path(row['box_dir']) / 'tmp'
        proxy_port = None
        env_overrides = {
            'TMPDIR': str(temporary), 'TEMP': str(temporary), 'TMP': str(temporary),
            'PATH': os.environ.get('PATH', '/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin'),
        }
        codex_staged_creds = []
        if driver == 'codex':
            codex_home = temporary / 'codex-home'
            codex_home.mkdir(mode=0o700, exist_ok=True)
            codex_home.chmod(0o700)
            host_codex_dir = Path.home() / '.codex'
            if host_codex_dir.exists() or host_codex_dir.is_symlink():
                try:
                    dir_fd = _open_directory(host_codex_dir)
                except OSError as exc:
                    raise WorKernelError('PATH_SCOPE_VIOLATION', 'Host .codex directory must not contain symlinks') from exc
                try:
                    for name in ('auth.json', 'models_cache.json'):
                        try:
                            src_fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
                        except FileNotFoundError:
                            continue
                        except OSError as exc:
                            raise WorKernelError('PATH_SCOPE_VIOLATION', 'Runtime credentials must not be symlinks') from exc
                        with os.fdopen(src_fd, 'rb') as src_stream:
                            st = os.fstat(src_stream.fileno())
                            if not stat.S_ISREG(st.st_mode):
                                raise WorKernelError('PATH_SCOPE_VIOLATION', 'Runtime credentials must be regular files')
                            data = src_stream.read(16 * 1024 * 1024)
                        target = codex_home / name
                        target.unlink(missing_ok=True)
                        dst_fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                        with os.fdopen(dst_fd, 'wb') as dst_stream:
                            dst_stream.write(data)
                        if name == 'auth.json':
                            codex_staged_creds.append(target)
                finally:
                    os.close(dir_fd)
            env_overrides['CODEX_HOME'] = str(codex_home)
        elif driver == 'agy':
            env_overrides['AGY_CLI_DISABLE_AUTO_UPDATE'] = 'true'
        if row.get('proxy_url'):
            proxy_port = urlsplit(row['proxy_url']).port
            token = row.get('proxy_token') or ''
            proxy_client_url = (f'http://workernel:{token}@127.0.0.1:{proxy_port}'
                                if token and config.get('proxy_allow_connect') else row['proxy_url'])
            env_overrides.update({
                'WORKERNEL_PROXY_URL': proxy_client_url,
                'WORKERNEL_PROXY_TOKEN': token,
                'HTTP_PROXY': proxy_client_url, 'HTTPS_PROXY': proxy_client_url,
                'http_proxy': proxy_client_url, 'https_proxy': proxy_client_url,
                'NO_PROXY': 'localhost,127.0.0.1,::1', 'no_proxy': 'localhost,127.0.0.1,::1',
                'ALL_PROXY': '', 'all_proxy': '',
            })
        elif driver in {'codex', 'agy'}:
            for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY',
                        'http_proxy', 'https_proxy', 'all_proxy', 'no_proxy'):
                if key in os.environ:
                    env_overrides[key] = os.environ[key]
        result = ZeroOrphanRunner(store, home).run_in_room(
            aid, config['argv'], row['workspace_dir'],
            profile=render_worker_profile(
                home, row['box_dir'], proxy_port=proxy_port, driver=driver,
                denied_loopback_ports=config.get('denied_loopback_ports', ())),
            timeout_s=config['worker_timeout_s'], env_overrides=env_overrides)
        status = ('sandbox_restricted' if result.get('status') == 'sandbox_restricted' else
                  'timed_out' if result.get('timed_out') else
                  'completed' if result.get('returncode') == 0 else 'failed')
        if status == 'completed' and config['auto_seal']:
            _update(store, aid, worker_status='sealing')
            sync_hook_state_file(store, home, row['hook_state_file'])
            # Lazy import avoids a service/coordinator import cycle; attempt_seal owns
            # broker teardown, room reaping, and single-pass .coco-context verification.
            from workernel.interfaces.service import WorKernelService
            sealed = WorKernelService(home).attempt_seal(
                attempt_id=aid, project_slug=row['project_id'], base_commit=row['base_commit'],
                workspace_dir=row['workspace_dir'], owned_paths=json.loads(row['owned_paths_json']),
                message='Seal completed managed worker')
            result['seal_result'] = sealed
            _update(store, aid, sealed_commit_oid=sealed['commit_oid'])
    except Exception as exc:
        status = 'failed'
        result = {**result, 'error': str(exc), 'error_code': getattr(exc, 'code', 'WORKER_FAILED')}
    finally:
        for cred_path in locals().get('codex_staged_creds', ()):
            try:
                cred_path.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            teardown_attempt_runtime(store, home, aid)
        except Exception as exc:
            status = 'failed'
            result['cleanup_error'] = str(exc)
        _atomic_json(Path(row['box_dir']) / 'worker_result.json', result)
        _update(store, aid, worker_status=status, worker_exit_code=result.get('returncode'),
                worker_pid=None, worker_result_json=json.dumps(result))
        sync_hook_state_file(store, home, row['hook_state_file'])
    return {**result, 'worker_status': status, 'worker_exit_code': result.get('returncode')}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--serve-runtime', type=Path)
    mode.add_argument('--run-worker', type=Path)
    args = parser.parse_args()
    path = args.serve_runtime or args.run_worker
    config = json.loads(path.read_text())
    if args.serve_runtime:
        _serve_runtime(config)
    else:
        path.unlink()
        store = RuntimeStore(config['db_path'])
        def interrupted(*_):
            raise InterruptedError('Worker supervisor interrupted')
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, interrupted)
        try:
            _run_worker(store, config)
        finally:
            store.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
