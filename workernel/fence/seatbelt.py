"""macOS Seatbelt policies with explicit raw and canonical path coverage."""

import json
import subprocess
from pathlib import Path


def _path_variants(path):
    path = Path(path).expanduser().absolute()
    return sorted({str(path), str(path.resolve())})


def _paths(path, kind="subpath"):
    return " ".join(f"({kind} {json.dumps(p, ensure_ascii=False)})" for p in _path_variants(path))


def _socket_rules(path):
    return [f"(allow network-outbound (remote unix-socket (literal {json.dumps(p, ensure_ascii=False)})))"
            for p in _path_variants(path)]


def _private_read_denials():
    return [f"(deny file-read* {_paths(Path.home() / rel)})" for rel in (
        ".codex/sessions", ".gemini/antigravity-cli/brain", ".gemini/antigravity/brain",
        ".ssh", ".config/gh")]



def _base(coco_home, repo_root):
    rules = ["(version 1)", "(allow default)",
             f"(deny file-read* file-write* {_paths(coco_home)})",
             "(deny file-write-create (vnode-type SYMLINK))",
             "(deny network*)"]
    if repo_root is not None:
        rules.append(f"(deny file-write* {_paths(Path(repo_root) / '.git')})")
    return rules


def render_host_fence_profile(coco_home, repo_root, allowed_sockets=()) -> str:
    rules = _base(coco_home, repo_root)
    for sock in allowed_sockets:
        rules.extend(_socket_rules(sock))
    rules.extend(_private_read_denials())
    return "\n".join(rules) + "\n"


def render_worker_profile(coco_home, box_dir, repo_root=None, read_only=False, proxy_port=None) -> str:
    box = Path(box_dir)
    rules = _base(coco_home, repo_root)
    rules.append("(deny file-write*)")
    for name in ("workspace", "ipc", "tmp"):
        rules.append(f"(allow file-read* {_paths(box / name)})")
        if name == "tmp" or (name == "workspace" and not read_only):
            rules.append(f"(allow file-write* {_paths(box / name)})")
    # Last rule wins over the writable workspace allowance.
    rules.append("(deny file-write-create (vnode-type SYMLINK))")
    rules.extend(_socket_rules(box / "ipc/broker.sock"))
    if isinstance(proxy_port, int) and not isinstance(proxy_port, bool) and 1 <= proxy_port <= 65535:
        rules.append(f'(allow network-outbound (remote ip "localhost:{proxy_port}"))')
    rules.extend(_private_read_denials())
    return "\n".join(rules) + "\n"


def run_in_seatbelt(profile, argv, cwd, timeout=15.0) -> subprocess.CompletedProcess:
    return subprocess.run(["/usr/bin/sandbox-exec", "-p", profile, *map(str, argv)],
                          cwd=cwd, timeout=timeout, capture_output=True, text=True)
