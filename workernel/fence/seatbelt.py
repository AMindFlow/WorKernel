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
    directories = (".codex/sessions", ".codex/archived_sessions",
                   ".gemini/antigravity-cli/brain", ".gemini/antigravity-cli/conversations",
                   ".gemini/antigravity/brain", ".gemini/antigravity-ide/brain", ".ssh", ".config/gh")
    files = (".codex/history.jsonl", ".codex/thread_history_1.sqlite",
             ".codex/thread_history_1.sqlite-wal", ".codex/thread_history_1.sqlite-shm",
             ".codex/thread_history_1.sqlite-journal",
             ".gemini/antigravity-cli/conversation_summaries.db",
             ".gemini/antigravity-cli/conversation_summaries.db-wal",
             ".gemini/antigravity-cli/conversation_summaries.db-shm",
             ".gemini/antigravity-cli/conversation_summaries.db-journal",
             ".gemini/antigravity-cli/history.jsonl")
    return [f"(deny file-read* file-read-data file-read-metadata {_paths(Path.home() / rel, kind)})"
            for kind, entries in (("subpath", directories), ("literal", files)) for rel in entries]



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


def render_worker_profile(coco_home, box_dir, repo_root=None, read_only=False, proxy_port=None,
                          driver=None, denied_loopback_ports=()) -> str:
    box = Path(box_dir)
    rules = _base(coco_home, repo_root)
    rules.append("(deny file-write*)")
    rules.append('(allow file-write-data (literal "/dev/null") (literal "/dev/zero"))')
    for home in map(Path, _path_variants(coco_home)):
        for variant in map(Path, _path_variants(box)):
            if variant.is_relative_to(home):
                for ancestor in (variant, *variant.parents):
                    rules.append(f'(allow file-read-metadata {_paths(ancestor, "literal")})')
                    if ancestor == home:
                        break
    for name in ("workspace", "ipc", "tmp"):
        rules.append(f"(allow file-read* {_paths(box / name)})")
        if name == "tmp" or (name == "workspace" and not read_only):
            rules.append(f"(allow file-write* {_paths(box / name)})")
    # Last rule wins over the writable workspace allowance.
    rules.append("(deny file-write-create (vnode-type SYMLINK))")
    rules.extend(_socket_rules(box / "ipc/broker.sock"))
    if driver in {"codex", "agy"}:
        rules.extend(['(allow network-bind (local ip "localhost:*"))',
                      '(allow network-inbound (local ip "localhost:*"))',
                      '(allow network-outbound (remote ip "localhost:*"))'])
        if proxy_port is None:
            rules.extend(['(allow network-outbound (remote unix-socket (path-literal "/var/run/mDNSResponder")))',
                          '(allow network-outbound (remote udp "*:53"))',
                          '(allow network-outbound (remote tcp "*:53"))',
                          '(allow network-outbound (remote tcp "*:443"))'])
        else:
            for denied in sorted({p for p in denied_loopback_ports
                                  if type(p) is int and 1 <= p <= 65535 and p != proxy_port}):
                rules.append(f'(deny network-outbound (remote ip "localhost:{denied}"))')
    elif isinstance(proxy_port, int) and not isinstance(proxy_port, bool) and 1 <= proxy_port <= 65535:
        rules.append(f'(allow network-outbound (remote ip "localhost:{proxy_port}"))')
    from workernel.fence.home_layout import _normalized, resolve_workspace_paths

    ws = resolve_workspace_paths(coco_home=coco_home)
    box_norm = _normalized(box)
    for key in ("vault_path", "local_private_vault_path", "codesktop_dir", "cleanroom_dir"):
        root = ws[key]
        if not box_norm.is_relative_to(_normalized(root)):
            rules.append(f"(deny file-read* file-read-data file-read-metadata file-write* {_paths(root)})")
    rules.extend(_private_read_denials())
    return "\n".join(rules) + "\n"


def run_in_seatbelt(profile, argv, cwd, timeout=15.0) -> subprocess.CompletedProcess:
    return subprocess.run(["/usr/bin/sandbox-exec", "-p", profile, *map(str, argv)],
                          cwd=cwd, timeout=timeout, capture_output=True, text=True)
