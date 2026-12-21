"""Inspect installed host capabilities and conservatively compute admission."""

import mmap
import os
import re
import shutil
import threading
from pathlib import Path

from ._common import DARWIN, command, isolated_environment, observation, temporary_directory
from .seatbelt_and_coalition import O_NOFOLLOW_ANY, probe_seatbelt_symlink_and_openat


def probe_toctou_mutex(iterations=32):
    """Exercise the two directions of the room/file-I/O exclusion contract.

    A thread actually replaces an intermediate directory while holding the room
    lock. The file reader must never open during that interval. The reverse
    direction prevents a new room from launching during an active file read.
    """
    if iterations < 1:
        raise ValueError("iterations must be positive")
    with temporary_directory() as directory:
        root = Path(directory)
        target = root / "target"
        target.mkdir()
        (target / "data").write_text("inside")
        outside = root / "outside"
        outside.mkdir()
        (outside / "data").write_text("outside")
        mutex = threading.Lock()
        blocked_reads = blocked_rooms = unsafe_reads = 0
        for _ in range(iterations):
            replaced = threading.Event()
            restore = threading.Event()
            restored = threading.Event()

            def attack():
                with mutex:
                    target.rename(root / "original")
                    outside.rename(target)
                    try:
                        replaced.set()
                        if not restore.wait(5):
                            raise TimeoutError("reader did not release replacement")
                    finally:
                        target.rename(outside)
                        (root / "original").rename(target)
                        restored.set()

            worker = threading.Thread(target=attack)
            worker.start()
            try:
                if not replaced.wait(5):
                    raise TimeoutError("attacker did not replace directory")
                # Positive attack control: an unchecked native read would escape here.
                if (target / "data").read_text() != "outside":
                    raise RuntimeError("attack fixture did not replace path")
                if mutex.acquire(blocking=False):
                    try:
                        unsafe_reads += (target / "data").read_text() == "outside"
                    finally:
                        mutex.release()
                else:
                    blocked_reads += 1
            finally:
                restore.set()
                worker.join(5)
            if not restored.is_set() or worker.is_alive():
                raise RuntimeError("attack thread failed to restore fixture")

            # Hold the native I/O reservation across the actual read and race a new room.
            room_attempted = threading.Event()
            room_admitted = []

            def launch_room():
                allowed = mutex.acquire(blocking=False)
                room_admitted.append(allowed)
                if allowed:
                    mutex.release()
                room_attempted.set()

            with mutex:
                worker = threading.Thread(target=launch_room)
                worker.start()
                if not room_attempted.wait(5):
                    raise TimeoutError("room did not attempt admission")
                blocked_rooms += not room_admitted[0]
                fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    flags = os.O_RDONLY | (O_NOFOLLOW_ANY if DARWIN else os.O_NOFOLLOW)
                    with os.fdopen(os.open("target/data", flags, dir_fd=fd), "rb") as stream:
                        unsafe_reads += stream.read() != b"inside"
                finally:
                    os.close(fd)
            worker.join(5)
        mutex_passed = blocked_reads == blocked_rooms == iterations and unsafe_reads == 0
    seatbelt = probe_seatbelt_symlink_and_openat()
    status = seatbelt["status"] if mutex_passed else "fail"
    return observation(status, iterations=iterations, blocked_reads=blocked_reads,
                       blocked_room_launches=blocked_rooms, unsafe_reads=unsafe_reads,
                       mutex_passed=mutex_passed, seatbelt_and_openat=seatbelt)


def _agy_executable(path):
    path = Path(path).resolve()
    # Homebrew's AGY wrapper forwards to the adjacent installed executable.
    if path.parent.name == ".homebrew-command-wrappers":
        candidate = path.parent.parent / "antigravity"
        if candidate.is_file():
            return candidate
    return path


def _agy_hook_schema(path):
    try:
        executable = _agy_executable(path)
        with executable.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as binary:
            start = binary.find(b"# Lifecycle Hooks (`hooks.json`)")
            if start < 0:
                return observation("unverified", source=str(executable))
            # This installed binary embeds its own hook contract, including configuration and payload schema.
            section = binary[start:start + 65536].split(b"\x00", 1)[0]
            fields = section.split(b"## Hook Spec Fields", 1)[-1].split(b"## Supported Event Types", 1)[0]
            events = [name.decode() for name in re.findall(rb"\*\*`([A-Za-z]+)`\*\* \(array", fields)]
            contract = section.split(b"### Common Input Fields", 1)[0]
            fail_open = (b"user or workspace `PreToolUse`" in contract and b"fail open" in contract)
            return observation("measured_schema", source=str(executable),
                               workspace_hooks=b".agents/hooks.json" in section,
                               events=events, pretool_overwrite=b"**`overwrite`**" in section,
                               posttool_result_overwrite=b"**`overwriteResult`**" in section,
                               subagent_stop_event="SubagentStop" in events,
                               subagent_stop_payload_replacement=False if "SubagentStop" not in events else None,
                               workspace_hooks_fail_open=True if fail_open else None,
                               runtime_hook_execution_verified=False)
    except (OSError, ValueError) as exc:
        return observation("unverified", error=str(exc))


def _codex_hook_schema(path):
    try:
        executable = Path(path).resolve()
        with executable.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as binary:
            substop_idx = binary.find(b"subagent-stop.command.output{")
            pretool_idx = binary.find(b"pre-tool-use.command.output{")
            if substop_idx < 0 and pretool_idx < 0:
                return observation("unverified", source=str(executable))
            events = [name for name in ("SessionStart", "SessionEnd", "PreToolUse", "PostToolUse",
                                        "PermissionRequest", "SubagentStart", "SubagentStop",
                                        "UserPromptSubmit", "PreCompact", "PostCompact", "Stop")
                      if binary.find(name.encode()) >= 0]
            substop_chunk = binary[substop_idx:substop_idx + 1400] if substop_idx >= 0 else b""
            pretool_chunk = binary[pretool_idx:pretool_idx + 1800] if pretool_idx >= 0 else b""
            # SubagentStop output schema has additionalProperties:false and no message-replacement field.
            has_replace_field = any(tok in substop_chunk for tok in (b"updatedOutput", b"overwriteResult", b"updatedMessage", b"replacementMessage"))
            return observation("measured_schema", source=str(executable),
                               events=events,
                               pretool_updated_input=b'"updatedInput"' in pretool_chunk,
                               subagent_start_event="SubagentStart" in events,
                               subagent_stop_event=substop_idx >= 0,
                               subagent_stop_payload_replacement=(None if has_replace_field else False) if substop_idx >= 0 else False,
                               runtime_hook_execution_verified=False)
    except (OSError, ValueError) as exc:
        return observation("unverified", error=str(exc))


def compute_admission_matrix(hosts, *, toctou_passed):
    """Admission is positive-evidence based; missing capabilities are not admission."""
    matrix = {}
    for host, evidence in hosts.items():
        reasons = []
        if evidence.get("host_fence_enabled") is not True:
            reasons.append("host_fence_not_enabled")
        if not toctou_passed or evidence.get("host_toctou_verified") is not True:
            reasons.append("host_file_io_toctou_unverified")
        if evidence.get("workspace_hooks_fail_open") is not False:
            reasons.append("hooks_fail_open_or_unverified")
        if evidence.get("all_tool_entries_verified") is not True:
            reasons.append("all_tool_entries_unverified")
        if evidence.get("transcript_isolation_verified") is not True:
            reasons.append("transcript_isolation_unverified")
        native = not reasons
        replacement = evidence.get("subagent_stop_payload_replacement") is True
        common = "native_tamed" if native else "workernel_managed"
        matrix[host] = {"version": evidence.get("version"), "native_tamed_admitted": native,
                        "track_a": "native_tamed" if native and replacement else "workernel_managed",
                        "track_b": common, "track_c": common,
                        "track_a_auto_upgrade": not replacement,
                        "reasons": reasons,
                        "track_a_reasons": ["subagent_stop_replacement_unverified_or_unavailable"] if not replacement else []}
    return matrix


def probe_host_hooks():
    hosts = {}
    with temporary_directory() as directory:
        env = isolated_environment(directory)
        for name in ("agy", "codex"):
            path = shutil.which(name)
            if path is None:
                hosts[name] = observation("unavailable", version=None)
                continue
            def run(*args):
                return command([path, *args], env=env, cwd=directory)

            version = run("--version")
            capabilities = {"version": version["stdout"] if version["exit_code"] == 0 else None,
                            "version_command": version, "host_fence_enabled": False,
                            "all_tool_entries_verified": False,
                            "host_toctou_verified": False, "transcript_isolation_verified": False}
            if name == "agy":
                schema = _agy_hook_schema(path)
                capabilities.update(hook_schema=schema,
                                    workspace_hooks_fail_open=schema.get("workspace_hooks_fail_open"),
                                    subagent_stop_payload_replacement=schema.get("subagent_stop_payload_replacement"))
            else:
                features = run("features", "list")
                sandbox = run("sandbox", "--help")
                mcp = run("mcp", "--help")
                hook_line = next((line for line in features["stdout"].splitlines()
                                  if line.split()[:1] == ["hooks"]), None)
                schema = _codex_hook_schema(path)
                capabilities.update(features_command=features, sandbox_help=sandbox, mcp_help=mcp,
                                    hook_schema=schema,
                                    hooks_feature=hook_line, hooks_enabled=bool(hook_line and hook_line.split()[-1] == "true"),
                                    allow_unix_socket=sandbox["exit_code"] == 0 and "--allow-unix-socket" in sandbox["stdout"],
                                    mcp=mcp["exit_code"] == 0, workspace_hooks_fail_open=None,
                                    subagent_stop_payload_replacement=schema.get("subagent_stop_payload_replacement"))
            hosts[name] = observation("measured" if version["exit_code"] == 0 else "unavailable", **capabilities)
    toctou = probe_toctou_mutex()
    matrix = compute_admission_matrix(hosts, toctou_passed=toctou["status"] == "pass")
    return observation("measured", hosts=hosts, toctou=toctou, admission_matrix=matrix)
