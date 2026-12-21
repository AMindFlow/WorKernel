"""Execute a host command under the control-plane Seatbelt fence."""

import argparse
import os
from pathlib import Path

from .seatbelt import render_host_fence_profile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--coco-home', type=Path, required=True)
    parser.add_argument('--repo-root', type=Path, required=True)
    parser.add_argument('--allowed-socket', type=Path, action='append', default=[])
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command
    if command[:1] == ['--']:
        command = command[1:]
    if not command:
        parser.error('A command is required after --')
    profile = render_host_fence_profile(args.coco_home, args.repo_root, args.allowed_socket)
    os.execv('/usr/bin/sandbox-exec', ['/usr/bin/sandbox-exec', '-p', profile, *command])


if __name__ == '__main__':
    raise SystemExit(main())
