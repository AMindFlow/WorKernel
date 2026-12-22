"""Authenticated per-attempt Unix brokers with atomic lease-checked rebinding."""

import argparse
import json
import os
from pathlib import Path
import signal
import socket
import threading
import uuid

from workernel.errors import WorKernelError
from workernel.fence.peer_auth import PrincipalAuthenticator
from workernel.fence.seatbelt import render_worker_profile
from workernel.runner.runner import ZeroOrphanRunner
from .state_machine import KernelStateMachine
from .storage import RuntimeStore

_MAX_REQUEST = 1024 * 1024
_UNIX_PATH_LOCK = threading.Lock()


class WorkernelDaemon:
    def __init__(self, coco_home, store, state_machine, auth, runner):
        self.coco_home = Path(coco_home)
        self.store = store
        self.state_machine = state_machine
        self.auth = auth
        self.runner = runner
        self._stopped = threading.Event()
        self._brokers = []
        self._connections = set()
        self._workers = set()
        self._lock = threading.Lock()

    def start_broker(self, attempt_id, box_dir) -> Path:
        return self.rebind_broker(attempt_id, box_dir)

    def rebind_broker(self, attempt_id, box_dir) -> Path:
        if not self.state_machine.check_attempt_rebind_eligible(attempt_id):
            self.runner.reap_attempt_rooms(attempt_id)
            raise WorKernelError('REBIND_NOT_ELIGIBLE', 'Attempt is not eligible for broker rebinding')
        if self._stopped.is_set():
            raise WorKernelError('DAEMON_STOPPED', 'Daemon has stopped')
        box = Path(box_dir).resolve()
        ipc = box / 'ipc'
        ipc.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(ipc, 0o700)
        live = ipc / 'broker.sock'
        staged = ipc / (uuid.uuid4().hex[:12] + '.sock')
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            staged_str = str(staged)
            if len(staged_str.encode('utf-8')) >= 100:
                with _UNIX_PATH_LOCK:
                    old_cwd = os.getcwd()
                    try:
                        os.chdir(ipc)
                        listener.bind(staged.name)
                    finally:
                        os.chdir(old_cwd)
            else:
                listener.bind(staged_str)
            os.chmod(staged, 0o600)
            listener.listen(16)
            listener.settimeout(.2)
            inode = staged.stat().st_ino
            os.replace(staged, live)
        except BaseException:
            listener.close()
            staged.unlink(missing_ok=True)
            raise
        thread = threading.Thread(target=self._serve, args=(listener, attempt_id, box), daemon=True)
        self._brokers.append((listener, live, inode, thread))
        thread.start()
        return live

    def _dispatch(self, conn, attempt_id, box, request):
        if not isinstance(request, dict) or request.get('attempt_id') != attempt_id:
            raise WorKernelError('AUTH_DENIED', 'Request does not belong to this broker')
        if request.get('principal_type', 'attempt') != 'attempt':
            raise WorKernelError('AUTH_DENIED', 'Attempt broker requires attempt credentials')
        self.auth.authenticate(conn, 'attempt', request.get('token'), attempt_id=attempt_id)
        if not self.state_machine.check_attempt_rebind_eligible(attempt_id):
            self.runner.reap_attempt_rooms(attempt_id)
            raise WorKernelError('LEASE_EXPIRED', 'Attempt lease is no longer eligible')
        method = request.get('method')
        if method in {'heartbeat', 'run'} and request.get('request_id') is not None:
            request_id = request['request_id']
            if not isinstance(request_id, str) or not request_id:
                raise WorKernelError('INVALID_REQUEST', 'request_id must be a nonempty string')
            payload = {key: value for key, value in request.items() if key not in {'token', 'request_id'}}
            return self.state_machine.execute_idempotent(
                attempt_id, request_id, payload,
                lambda: self._execute_request(attempt_id, box, request), external_effects=method == 'run')
        return self._execute_request(attempt_id, box, request)

    def _execute_request(self, attempt_id, box, request):
        method = request.get('method')
        if method == 'heartbeat':
            return self.state_machine.renew_lease(attempt_id, request.get('ttl_s', 30.0))
        if method == 'run':
            workspace = (box / 'workspace').resolve()
            cwd = Path(request.get('cwd', str(workspace)))
            if not cwd.is_absolute():
                cwd = workspace / cwd
            cwd = cwd.resolve()
            if not cwd.is_dir():
                raise WorKernelError('INVALID_COMMAND', 'Working directory must be a directory')
            if not cwd.is_relative_to(workspace):
                raise WorKernelError('INVALID_COMMAND', 'Working directory must be inside this workspace')
            return self.runner.run_in_room(attempt_id, request.get('argv'), cwd,
                profile=render_worker_profile(self.coco_home, box),
                timeout_s=request.get('timeout_s', 15.0))
        raise WorKernelError('UNKNOWN_METHOD', 'Unsupported broker method')

    def _serve(self, listener, attempt_id, box):
        while not self._stopped.is_set():
            try:
                conn, _ = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                if self._stopped.is_set():
                    return
                raise
            with self._lock:
                self._connections.add(conn)
                worker = threading.Thread(target=self._handle,
                    args=(conn, attempt_id, box), daemon=True)
                self._workers.add(worker)
                worker.start()

    def _handle(self, conn, attempt_id, box):
        try:
            with conn:
                conn.settimeout(5)
                with conn.makefile('rb') as stream:
                    while not self._stopped.is_set():
                        line = stream.readline(_MAX_REQUEST + 1)
                        if not line:
                            break
                        try:
                            if len(line) > _MAX_REQUEST or not line.endswith(b'\n'):
                                raise WorKernelError('INVALID_REQUEST', 'Request exceeds framing limit')
                            request = json.loads(line)
                            response = {'ok': True, 'result': self._dispatch(conn, attempt_id, box, request)}
                        except WorKernelError as exc:
                            response = {'ok': False, 'error': {'code': exc.code, 'message': exc.message}}
                        except (ValueError, TypeError, OSError) as exc:
                            response = {'ok': False, 'error': {'code': 'INVALID_REQUEST', 'message': str(exc)}}
                        conn.sendall(json.dumps(response, allow_nan=False).encode() + b'\n')
                        if not response['ok']:
                            break
        except OSError:
            # A disconnected client never turns a denied request into success.
            pass
        finally:
            with self._lock:
                self._connections.discard(conn)
                self._workers.discard(threading.current_thread())

    def stop(self):
        self._stopped.set()
        for listener, _, _, _ in self._brokers:
            listener.close()
        for _, _, _, thread in self._brokers:
            thread.join()
        with self._lock:
            workers = list(self._workers)
            for conn in self._connections:
                try:
                    conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        for worker in workers:
            worker.join()
        for _, path, inode, _ in self._brokers:
            try:
                if path.stat().st_ino == inode:
                    path.unlink()
            except FileNotFoundError:
                pass
        self._brokers.clear()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--coco-home', type=Path, required=True)
    parser.add_argument('--attempt-id', required=True)
    parser.add_argument('--box-dir', type=Path, required=True)
    parser.add_argument('--allowed-pid', type=int, action='append', required=True)
    args = parser.parse_args()
    secret = os.environ.get('WORKERNEL_ATTEMPT_SECRET')
    if not secret:
        parser.error('WORKERNEL_ATTEMPT_SECRET is required')
    auth = PrincipalAuthenticator(None, None)
    auth.register_attempt(args.attempt_id, secret, args.allowed_pid)
    store = RuntimeStore(args.coco_home / 'workernel' / 'runtime.db')
    runner = ZeroOrphanRunner(store, args.coco_home)
    daemon = WorkernelDaemon(args.coco_home, store, KernelStateMachine(store), auth, runner)
    stopped = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stopped.set())
    try:
        runner.recover_orphaned_rooms()
        daemon.start_broker(args.attempt_id, args.box_dir)
        stopped.wait()
    finally:
        daemon.stop()
        store.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
