"""Send a base64-encoded JSON argv to the authenticated attempt broker."""

import argparse
import base64
import binascii
import json
import math
import os
from pathlib import Path
import socket
import sys
import uuid


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--box-dir', type=Path, required=True)
    parser.add_argument('--attempt-id', required=True)
    parser.add_argument('--cmd-b64', required=True, help='Base64 UTF-8 JSON array of argv strings')
    parser.add_argument('--cwd', default='.')
    parser.add_argument('--timeout-s', type=float, default=15.0)
    parser.add_argument('--request-id', default=None)
    args = parser.parse_args()
    try:
        if not math.isfinite(args.timeout_s) or args.timeout_s <= 0:
            raise ValueError('Timeout must be finite and positive')
        argv = json.loads(base64.b64decode(args.cmd_b64, validate=True).decode('utf-8'))
        if not isinstance(argv, list) or not argv or any(not isinstance(a, str) for a in argv):
            raise ValueError('Command must be a nonempty JSON argv array')
        token = os.environ.get('WORKERNEL_ATTEMPT_SECRET')
        if not token:
            raise ValueError('WORKERNEL_ATTEMPT_SECRET is required')
        request_id = args.request_id or uuid.uuid4().hex
        request = {'method': 'run', 'principal_type': 'attempt', 'attempt_id': args.attempt_id,
                   'request_id': request_id, 'token': token, 'argv': argv, 'cwd': args.cwd,
                   'timeout_s': args.timeout_s}
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(args.timeout_s + 20)
            conn.connect(str(args.box_dir / 'ipc' / 'broker.sock'))
            conn.sendall(json.dumps(request, allow_nan=False).encode() + b'\n')
            with conn.makefile('rb') as stream:
                line = stream.readline(16 * 1024 * 1024 + 1)
            if not line.endswith(b'\n') or len(line) > 16 * 1024 * 1024:
                raise ValueError('Broker connection lost or response framing invalid')
            response = json.loads(line)
        if not isinstance(response, dict) or response.get('ok') is not True:
            raise ValueError(f'Broker denied execution: {response!r}')
        result = response['result']
        if result.get('status') != 'REAPED' or result.get('live_tasks') != 0:
            raise ValueError('Broker did not confirm a clean room')
        sys.stdout.write(result.get('stdout', ''))
        sys.stderr.write(result.get('stderr', ''))
        if result.get('timed_out'):
            return 124
        rc = result['returncode']
        if type(rc) is not int:
            raise ValueError('Missing command exit status')
        return rc if rc >= 0 else 128 - rc
    except (OSError, ValueError, TypeError, KeyError, binascii.Error) as exc:
        print(f'workernel-box-run: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
