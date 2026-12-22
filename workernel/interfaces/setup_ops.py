"""Local setup operations shared by the CLI and native setup application."""

import errno
import fcntl
import hashlib
import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import unicodedata
from pathlib import Path

from workernel import __version__
from workernel.errors import WorKernelError
from workernel.fence.enclave import (
    LocalSoftwareTestSigner, _openssl, _publish_key, _verify_human_presence,
)
from workernel.fence.home_layout import (
    DEFAULT_REVIEWER_ROUTING, LEGACY_OBSOLETE_SUBDIRS, _WORKSPACE_LEAVES,
    _read_config, _validate_reviewer_routing, _workspace_paths,
    control_plane_tmp_dir, init_coco_home, resolve_coco_home,
)
from workernel.fence.projection import _NOFOLLOW, _ensure_directory, _open_directory
from workernel.probes._common import isolated_environment, temporary_directory
from workernel.probes.runner import run_doctor
from workernel.vault.atomic_publish import _cleanup, _temporary

GUI_APP_NAME = "CoCo Setup.app"
_PATH_KEYS = ("workspace_home", *_WORKSPACE_LEAVES)
_TOOLS = ("git", "python3", "swiftc", "cargo", "manakit", "workernel",
          "workernel-mcp", "workernel-setup", "codex", "agy")


def gui_app_bundle_path(coco_home=None) -> Path:
    return resolve_coco_home(coco_home) / "apps" / GUI_APP_NAME


def gui_swift_source_path() -> Path:
    return Path(__file__).resolve().parents[1] / "macos_gui" / "CoCoSetupApp.swift"


def _path_string(value):
    return (isinstance(value, str) and bool(value.strip()) and
            not any(unicodedata.category(char) == "Cc" for char in value))


def setup_validate(payload, *, coco_home=None) -> dict:
    if not isinstance(payload, dict) or payload.keys() - {*_PATH_KEYS, "reviewer_routing"}:
        raise WorKernelError("INVALID_PAYLOAD", "Expected a setup configuration object with known fields")
    if "workspace_home" not in payload:
        raise WorKernelError("INVALID_PAYLOAD", "workspace_home is required")
    for key in _PATH_KEYS:
        if key in payload and not _path_string(payload[key]):
            raise WorKernelError("INVALID_PAYLOAD", f"{key} must be a non-empty path without control characters")
    routing = payload.get("reviewer_routing", DEFAULT_REVIEWER_ROUTING)
    _validate_reviewer_routing(routing)
    try:
        paths = _workspace_paths(payload, workspace_home=payload["workspace_home"])
    except (OSError, RuntimeError, ValueError) as exc:
        raise WorKernelError("CONFIG_INVALID", f"Cannot resolve workspace paths: {exc}") from exc
    return {"valid": True, "resolved": {key: str(path) for key, path in paths.items()},
            "reviewer_routing": dict(routing)}


def setup_apply(payload, *, coco_home=None) -> dict:
    validated = setup_validate(payload, coco_home=coco_home)
    home = resolve_coco_home(coco_home)
    cfg = init_coco_home(coco_home=home, workspace_home=validated["resolved"]["workspace_home"],
                        config_overrides={**validated["resolved"],
                                          "reviewer_routing": validated["reviewer_routing"]})
    return {"applied": True, "coco_home": str(home), "config": cfg}


def _lstat(path):
    """Inspect a leaf without following it or any linked ancestor."""
    try:
        fd = _open_directory(path.parent)
        try:
            return os.stat(path.name, dir_fd=fd, follow_symlinks=False)
        finally:
            os.close(fd)
    except OSError:
        return None


def _safe_directory(path):
    # A missing directory is safe if every existing ancestor is a real directory.
    try:
        os.close(_open_directory(path))
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def _regular(info):
    return info is not None and stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _obsolete_dirs(home):
    result = []
    root = home / "workernel"
    for name in LEGACY_OBSOLETE_SUBDIRS:
        info = _lstat(root / name)
        if info is None:
            continue
        linked = stat.S_ISLNK(info.st_mode)
        empty = False
        if stat.S_ISDIR(info.st_mode):
            try:
                fd = _open_directory(root / name)
                try:
                    empty = not os.listdir(fd)
                finally:
                    os.close(fd)
            except OSError:
                pass  # An unreadable directory cannot be reported as empty.
        result.append({"name": name, "empty": empty, "is_symlink": linked})
    return result


def _read_key(path):
    fd = _open_directory(path.parent)
    try:
        opened = os.open(path.name, os.O_RDONLY | os.O_NONBLOCK | _NOFOLLOW, dir_fd=fd)
        with os.fdopen(opened, "rb") as stream:
            if not _regular(os.fstat(stream.fileno())):
                raise WorKernelError("SYMLINK_NOT_ALLOWED", "Key must be a single-link regular file")
            return stream.read()
    finally:
        os.close(fd)


def _approver_status(home):
    key = home / "credentials/human_approver.key.pem"
    pubkey = home / "credentials/human_approver_pubkey.pem"
    key_info, public_info = _lstat(key), _lstat(pubkey)
    key_mode_ok = _regular(key_info) and stat.S_IMODE(key_info.st_mode) == 0o600
    digest = None
    if _regular(public_info):
        try:
            digest = hashlib.sha256(_read_key(pubkey)).hexdigest()
        except (OSError, WorKernelError):
            pass
    provisioned = key_mode_ok and digest is not None and stat.S_IMODE(public_info.st_mode) == 0o644
    return {"provisioned": provisioned, "key_exists": key_info is not None,
            "pubkey_exists": public_info is not None, "key_mode_ok": key_mode_ok,
            "pubkey_path": str(pubkey), "pubkey_sha256": digest,
            "signer_tier": "macos_la_local_key" if provisioned else "unprovisioned"}


def _prerequisites(home):
    search_path = os.pathsep.join((os.environ.get("PATH", os.defpath),
                                  str(Path.home() / ".local/bin"), str(home / "bin"),
                                  str(Path.home() / ".cargo/bin")))
    result = {}
    # Some host CLIs initialize caches even for --version; keep those writes in a
    # disposable environment, independent of the installation being inspected.
    with temporary_directory(prefix="wk-setup-versions-") as directory:
        env = isolated_environment(directory)
        env["COCO_HOME"] = str(Path(directory) / "coco")
        env["COCO_WORKSPACE_HOME"] = str(Path(directory) / "workspace")
        for name in _TOOLS:
            path = shutil.which(name, path=search_path)
            version = None
            ok = False
            if path:
                path = os.path.abspath(path)
                try:
                    proc = subprocess.run([path, "--version"], stdin=subprocess.DEVNULL,
                                          capture_output=True, text=True, errors="replace", timeout=5,
                                          env=env, cwd=directory)
                    output = (proc.stdout.strip() or proc.stderr.strip()).splitlines()
                    version = output[0] if output else None
                    ok = proc.returncode == 0
                    if name == "python3":
                        match = re.search(r"\bPython\s+(\d+)\.(\d+)", version or "")
                        ok = ok and bool(match and tuple(map(int, match.groups())) >= (3, 12))
                except (OSError, subprocess.SubprocessError):
                    pass
            result[name] = {"available": path is not None, "path": path, "version": version, "ok": ok}
    return result


def _in_path(path):
    return any(Path(entry or ".").expanduser().absolute() == path
               for entry in os.environ.get("PATH", "").split(os.pathsep))


def _readable(path):
    try:
        with os.scandir(path) as entries:
            next(entries, None)
        return os.access(path, os.R_OK | os.X_OK)
    except OSError:
        return False


def _exists(path):
    try:
        return path.exists()
    except OSError:
        return False


def _host_mcp_paths():
    home = Path.home()
    return {"codex": home / ".codex/config.toml",
            "agy": home / ".gemini/config/mcp_config.json"}


def _read_mcp_config(fd, name):
    try:
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not _regular(info):
        raise WorKernelError("SYMLINK_NOT_ALLOWED", "Host MCP config must be a single-link regular file")
    try:
        opened = os.open(name, os.O_RDONLY | os.O_NONBLOCK | _NOFOLLOW, dir_fd=fd)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise WorKernelError("SYMLINK_NOT_ALLOWED", "Host MCP config must not be a symlink") from exc
        raise
    with os.fdopen(opened, "rb") as stream:
        if not _regular(os.fstat(stream.fileno())):
            raise WorKernelError("SYMLINK_NOT_ALLOWED", "Host MCP config must be a single-link regular file")
        return stream.read()


def _read_host_mcp(path):
    try:
        fd = _open_directory(path.parent)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno in (errno.ENOTDIR, errno.ELOOP):
            raise WorKernelError("SYMLINK_NOT_ALLOWED", "Host MCP config path must not contain symlinks") from exc
        raise
    try:
        return _read_mcp_config(fd, path.name)
    finally:
        os.close(fd)


def _parse_host_mcp(host, content):
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    def reject_constant(value):
        raise ValueError("Non-finite JSON number")

    try:
        if host == "codex":
            config = tomllib.loads(content.decode("utf-8")) if content is not None else {}
            key = "mcp_servers"
        else:
            config = (json.loads(content, object_pairs_hook=unique_keys, parse_constant=reject_constant)
                      if content is not None else {})
            key = "mcpServers"
        if not isinstance(config, dict) or not isinstance(config.get(key, {}), dict):
            raise ValueError("Expected a server mapping")
        return config, key
    except (ValueError, UnicodeError) as exc:
        raise WorKernelError("CONFIG_INVALID", f"Invalid {host} MCP configuration") from exc


def _mcp_registration_status():
    result = {}
    for host, path in _host_mcp_paths().items():
        status = {"path": str(path), "exists": _lstat(path) is not None,
                  "configured": False, "command": None}
        try:
            config, key = _parse_host_mcp(host, _read_host_mcp(path))
            entry = config.get(key, {}).get("workernel")
            if isinstance(entry, dict) and _path_string(entry.get("command")):
                status["configured"] = True
                status["command"] = entry["command"]
        except (OSError, WorKernelError) as exc:
            status["error"] = str(exc)
        result[host] = status
    return result


def _toml_table_paths(text):
    """Identify actual table headers, including quoted keys and array tables."""
    lines = text.splitlines(keepends=True)
    prefix = ""
    for index, line in enumerate(lines):
        if line.lstrip().startswith("["):
            try:
                header = tomllib.loads(line)
                # A header-like line in a multiline value has an incomplete prefix.
                tomllib.loads(prefix)
            except tomllib.TOMLDecodeError:
                pass
            else:
                keys = []
                while isinstance(header, dict) and len(header) == 1:
                    key, header = next(iter(header.items()))
                    keys.append(key)
                if keys:
                    yield index, tuple(keys)
        prefix += line


def _workernel_toml_assignments(lines, headers):
    """Find owned dotted or inline assignments in the root and MCP parent table."""
    boundaries = [(-1, ()), *headers, (len(lines), ())]
    for (start, keys), (end, _) in zip(boundaries, boundaries[1:]):
        if keys not in ((), ("mcp_servers",)):
            continue
        index = start + 1
        while index < end:
            if not lines[index].strip() or lines[index].lstrip().startswith("#"):
                index += 1
                continue
            first = index
            while index < end:
                index += 1
                try:
                    statement = tomllib.loads("".join(lines[first:index]))
                except tomllib.TOMLDecodeError:
                    continue
                break
            else:
                raise WorKernelError("CONFIG_INVALID", "Cannot safely identify TOML assignment")
            server = statement if keys else statement.get("mcp_servers")
            if isinstance(server, dict) and set(server) == {"workernel"}:
                yield first, index


def _codex_mcp_content(content, config, command, args):
    original = content.decode("utf-8") if content is not None else ""
    lines = original.splitlines(keepends=True)
    newline = "\r\n" if "\r\n" in original else "\n"
    target = ("mcp_servers", "workernel")
    block = newline.join(("[mcp_servers.workernel]", f"command = {json.dumps(command, ensure_ascii=False)}",
                          f"args = {json.dumps(args, ensure_ascii=False)}", ""))
    headers = list(_toml_table_paths(original))
    sections = []
    for i, (start, keys) in enumerate(headers):
        if keys[:2] == target:
            end = headers[i + 1][0] if i + 1 < len(headers) else len(lines)
            # Preserve separating blank lines and comments alongside other tables.
            while end > start + 1 and (not lines[end - 1].strip() or lines[end - 1].lstrip().startswith("#")):
                end -= 1
            sections.append((start, end))

    assignments = list(_workernel_toml_assignments(lines, headers)) if "workernel" in config.get("mcp_servers", {}) else []
    spans = sorted([*sections, *assignments])
    for start, end in reversed(spans):
        lines[start:end] = [block] if sections and start == sections[0][0] else []
    updated = "".join(lines)
    if not sections:
        separator = "" if not updated or updated.endswith(newline) else newline
        updated += separator + block
    # Ensure that unusual TOML layouts cannot silently change unrelated settings.
    expected = config.copy()
    expected["mcp_servers"] = {**config.get("mcp_servers", {}), "workernel": {"command": command, "args": list(args)}}
    parsed, _ = _parse_host_mcp("codex", updated.encode("utf-8"))
    if parsed != expected:
        raise WorKernelError("CONFIG_INVALID", "Cannot safely replace the existing workernel MCP table")
    return updated.encode("utf-8")


def _host_mcp_content(host, content, command, args):
    config, key = _parse_host_mcp(host, content)
    if host == "codex":
        return _codex_mcp_content(content, config, command, args)
    config.setdefault(key, {})["workernel"] = {"command": command, "args": list(args)}
    return (json.dumps(config, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def register_host_mcp(*, host="all", coco_home=None, mcp_bin=None, dry_run=False) -> dict:
    if host not in ("all", "codex", "agy") or type(dry_run) is not bool:
        raise WorKernelError("INVALID_PAYLOAD", "Invalid host or dry_run flag")
    home = resolve_coco_home(coco_home)
    default_home = Path(os.path.abspath(Path.home() / ".agents/.coco"))
    mcp_args = [] if home == default_home else ["--coco-home", str(home)]
    if mcp_bin is None:
        candidates = (home / "bin/workernel-mcp", Path.home() / ".local/bin/workernel-mcp")
        mcp_bin = next((str(path) for path in candidates if path.is_file() and os.access(path, os.X_OK)),
                       "workernel-mcp")
    if isinstance(mcp_bin, Path):
        mcp_bin = str(mcp_bin)
    if not _path_string(mcp_bin):
        raise WorKernelError("INVALID_PAYLOAD", "Expected an MCP command without control characters")

    paths = {name: path for name, path in _host_mcp_paths().items() if host in ("all", name)}
    changes = {}
    # Validate every selected configuration before making any changes.
    for name, path in paths.items():
        existing = _read_host_mcp(path)
        updated = _host_mcp_content(name, existing, mcp_bin, mcp_args)
        info = _lstat(path)
        changes[name] = {"path": str(path), "configured": True,
                         "changed": existing != updated or info is None or stat.S_IMODE(info.st_mode) != 0o600}
    if not dry_run:
        for name, path in paths.items():
            fd = _ensure_directory(path.parent)
            temporary = None
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                existing = _read_mcp_config(fd, path.name)
                updated = _host_mcp_content(name, existing, mcp_bin, mcp_args)
                info = os.stat(path.name, dir_fd=fd, follow_symlinks=False) if existing is not None else None
                if info is not None and not _regular(info):
                    raise WorKernelError("SYMLINK_NOT_ALLOWED", "Host MCP config must be a regular file")
                changed = existing != updated or info is None or stat.S_IMODE(info.st_mode) != 0o600
                changes[name]["changed"] = changed
                if changed:
                    temporary = _temporary(fd, updated)
                    os.chmod(temporary, 0o600, dir_fd=fd, follow_symlinks=False)
                    os.replace(temporary, path.name, src_dir_fd=fd, dst_dir_fd=fd)
                    os.fsync(fd)
            finally:
                if temporary is not None:
                    _cleanup(fd, temporary)
                os.close(fd)
    return {"host": host, "mcp_bin": mcp_bin, "dry_run": dry_run, "changes": changes}


def setup_status(*, coco_home=None, workspace_home=None, with_doctor=False) -> dict:
    home = resolve_coco_home(coco_home)
    info = _lstat(home)
    mode = stat.S_IMODE(info.st_mode) if info is not None else None
    routing = DEFAULT_REVIEWER_ROUTING.copy()
    config_error = None
    paths = None
    try:
        config = _read_config(home)
        for key in _PATH_KEYS:
            if key in config and not _path_string(config[key]):
                raise WorKernelError("CONFIG_INVALID", f"Invalid configured {key}")
        if workspace_home is not None and not _path_string(str(workspace_home)):
            raise WorKernelError("CONFIG_INVALID", "Invalid workspace_home")
        paths = _workspace_paths(config, workspace_home)
        _validate_reviewer_routing(config.get("reviewer_routing", routing))
        routing = config.get("reviewer_routing", routing)
    except (WorKernelError, OSError, RuntimeError, ValueError) as exc:
        config_error = str(exc)
    if paths is None:
        # Display proposed defaults even when the saved config cannot be used.
        candidate = str(workspace_home or os.environ.get("COCO_WORKSPACE_HOME") or Path.home() / "Documents/CoCo")
        root = Path.home() / "Documents/CoCo"
        if _path_string(candidate):
            try:
                root = Path(os.path.abspath(Path(candidate).expanduser()))
            except (OSError, RuntimeError, ValueError):
                pass
        paths = {"workspace_home": root, **{key: root / leaf for key, leaf in _WORKSPACE_LEAVES.items()}}
    workspace = {key: str(path) for key, path in paths.items()}
    workspace.update(exists={key: _exists(path) for key, path in paths.items()},
                     customized={key: paths[key] != paths["workspace_home"] / leaf
                                 for key, leaf in _WORKSPACE_LEAVES.items()},
                     config_valid=config_error is None, config_error=config_error)
    prerequisites = _prerequisites(home)
    local_bin = Path.home() / ".local/bin"
    bundle = gui_app_bundle_path(home)
    executable = bundle / "Contents/MacOS/CoCoSetup"
    documents = Path.home() / "Documents"
    cloud = Path.home() / "Library/CloudStorage"
    vault = paths["vault_path"]
    doctor = None
    if with_doctor:
        try:
            doctor = run_doctor(coco_home=home, workspace_home=workspace_home)
        except (WorKernelError, OSError, RuntimeError, ValueError) as exc:
            doctor = {"error": str(exc)}
    return {
        "coco_home": {"path": str(home), "exists": info is not None,
                      "mode_octal": f"{mode:04o}" if mode is not None else None,
                      "is_0700": info is not None and stat.S_ISDIR(info.st_mode) and mode == 0o700,
                      "symlink_safe": _safe_directory(home), "config_exists": _lstat(home / "config.json") is not None,
                      "obsolete_dirs_present": _obsolete_dirs(home)},
        "workspace": workspace, "reviewer_routing": routing, "approver_key": _approver_status(home),
        "prerequisites": prerequisites,
        "mcp_registration": _mcp_registration_status(),
        "shell_path": {"local_bin": str(local_bin), "in_path": _in_path(local_bin),
                       "recommended_export": 'export PATH="$HOME/.local/bin:$PATH"'},
        "gui_app": {"bundle_path": str(bundle), "source_path": str(gui_swift_source_path()),
                    "installed": _regular(_lstat(executable)) and os.access(executable, os.X_OK),
                    "executable": str(executable), "swiftc_available": prerequisites["swiftc"]["available"]},
        "macos_permissions": {"documents_path": str(documents), "documents_readable": _readable(documents),
                              "cloud_storage_path": str(cloud), "cloud_storage_exists": _exists(cloud),
                              "cloud_storage_readable": _readable(cloud), "configured_vault_exists": _exists(vault),
                              "configured_vault_readable": _readable(vault)},
        "doctor": doctor,
    }


def provision_approver_key(*, coco_home=None, reason="Authorize WorKernel human approval key",
                           rotate=False, allow_non_tty_test_signer=False) -> dict:
    home = resolve_coco_home(coco_home)
    test = allow_non_tty_test_signer is True
    if not test:
        _verify_human_presence(reason, coco_home=home)
    os.close(_ensure_directory(home, private=True))
    credentials = home / "credentials"
    fd = _ensure_directory(credentials, private=True)
    prefix = "test_" if test else ""
    key = credentials / f"{prefix}human_approver.key.pem"
    pubkey = credentials / f"{prefix}human_approver_pubkey.pem"
    try:
        # Serialize provisioning and preflight both destinations before rotation.
        fcntl.flock(fd, fcntl.LOCK_EX)
        present = {}
        for path in (key, pubkey):
            try:
                info = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                present[path] = False
                continue
            if not _regular(info):
                raise WorKernelError("SYMLINK_NOT_ALLOWED", "Key must be a single-link regular file")
            present[path] = True
        already_existed = present[key]
        if already_existed and not rotate:
            private = _read_key(key)
        else:
            with LocalSoftwareTestSigner(coco_home=home) as signer:
                private = signer._private_key.read_bytes()
        # Verify the existing or newly generated key is P-256 before publication.
        try:
            der = _openssl("pkey", "-pubout", "-outform", "DER", data=private).stdout
            if len(der) != 91 or not der.startswith(bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d03010703420004")):
                raise ValueError("Expected P-256 key")
            public = _openssl("pkey", "-pubout", data=private).stdout
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise WorKernelError("APPROVER_KEY_INVALID", "Expected a valid P-256 approval key") from exc
        if not rotate and present[pubkey] and _read_key(pubkey) != public:
            raise WorKernelError("APPROVER_KEY_INVALID", "Existing public key does not match the approval key")
        published_private = _publish_key(key, private, 0o600, reuse=not rotate, replace=rotate)
        if published_private != private:
            raise WorKernelError("APPROVER_KEY_INVALID", "Published approval private key differs")
        published = _publish_key(pubkey, public, 0o644, reuse=not rotate, replace=rotate)
        if published != public:
            raise WorKernelError("APPROVER_KEY_INVALID", "Published approval public key differs")
        return {"authenticated": True, "signer_tier": "software_test_key" if test else "macos_la_local_key",
                "key_path": str(key), "pubkey_pem_path": str(pubkey),
                "pubkey_sha256": hashlib.sha256(public).hexdigest(),
                "already_existed": already_existed, "rotated": already_existed and rotate}
    finally:
        os.close(fd)


def _codesign_valid(bundle: Path) -> bool:
    codesign = Path("/usr/bin/codesign")
    if not codesign.is_file():
        return True
    try:
        proc = subprocess.run([str(codesign), "--verify", "--deep", "--strict", str(bundle)],
                              capture_output=True, timeout=30)
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def build_macos_gui_app(*, coco_home=None, force=False, source_path=None) -> dict:
    swiftc = Path("/usr/bin/swiftc")
    if sys.platform != "darwin" or not os.access(swiftc, os.X_OK):
        raise WorKernelError("GUI_BUILD_UNAVAILABLE", "Building CoCo Setup requires macOS and /usr/bin/swiftc")
    source = Path(source_path).expanduser().resolve() if source_path is not None else gui_swift_source_path()
    if not source.is_file():
        raise WorKernelError("GUI_BUILD_UNAVAILABLE", "CoCo Setup Swift source is missing")
    home = resolve_coco_home(coco_home)
    bundle = gui_app_bundle_path(home)
    contents = bundle / "Contents"
    executable = contents / "MacOS/CoCoSetup"
    stamp = contents / "Resources/source-sha256.txt"
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    report = {"bundle_path": str(bundle), "executable": str(executable), "source_sha256": digest}
    apps_fd = _ensure_directory(bundle.parent, private=True)
    try:
        fcntl.flock(apps_fd, fcntl.LOCK_EX)
        if (not force and _regular(_lstat(executable)) and os.access(executable, os.X_OK)
                and _regular(_lstat(contents / "Info.plist")) and _regular(_lstat(stamp))
                and _read_key(stamp).decode("ascii", errors="replace").strip() == digest
                and _codesign_valid(bundle)):
            return {"built": False, "reused": True, **report}
        plist = {"CFBundleIdentifier": "com.coco.workernel.setup", "CFBundleName": "CoCo Setup",
                 "CFBundleDisplayName": "CoCo Setup", "CFBundleExecutable": "CoCoSetup",
                 "CFBundlePackageType": "APPL", "CFBundleShortVersionString": __version__,
                 "LSMinimumSystemVersion": "14.0", "NSHighResolutionCapable": True,
                 "NSPrincipalClass": "NSApplication", "NSFaceIDUsageDescription":
                 "CoCo Setup verifies your identity via Touch ID or password to provision the local WorKernel approval key."}
        try:
            with tempfile.TemporaryDirectory(prefix="wk-gui-", dir=control_plane_tmp_dir(home)) as directory:
                tmp = Path(directory)
                staged = tmp / GUI_APP_NAME
                (staged / "Contents/MacOS").mkdir(parents=True, mode=0o755)
                (staged / "Contents/Resources").mkdir(parents=True, mode=0o755)
                binary = staged / "Contents/MacOS/CoCoSetup"
                subprocess.run([str(swiftc), "-O", "-parse-as-library", "-framework", "SwiftUI",
                                "-framework", "AppKit", "-framework", "LocalAuthentication",
                                "-module-cache-path", str(tmp / "modules"), str(source), "-o", str(binary)],
                               check=True, capture_output=True, timeout=180)
                binary.chmod(0o755)
                (staged / "Contents/Info.plist").write_bytes(plistlib.dumps(plist))
                (staged / "Contents/Resources/source-sha256.txt").write_text(digest + "\n", encoding="ascii")
                codesign = Path("/usr/bin/codesign")
                if codesign.is_file():
                    subprocess.run([str(codesign), "--force", "--sign", "-", str(staged)],
                                   check=True, capture_output=True, timeout=60)
                    subprocess.run([str(codesign), "--verify", "--deep", "--strict", str(staged)],
                                   check=True, capture_output=True, timeout=30)
                # Publish staged, signed bundle atomically inside apps/.
                existing_info = _lstat(bundle)
                if existing_info is not None and stat.S_ISLNK(existing_info.st_mode):
                    raise WorKernelError("SYMLINK_NOT_ALLOWED", "GUI app bundle destination must not be a symlink")
                staging_dest = bundle.parent / f".{GUI_APP_NAME}.new-{os.getpid()}"
                backup = bundle.parent / f".{GUI_APP_NAME}.old-{os.getpid()}"
                for stale in (staging_dest, backup):
                    if stale.exists() or stale.is_symlink():
                        shutil.rmtree(stale) if stale.is_dir() and not stale.is_symlink() else stale.unlink()
                shutil.copytree(staged, staging_dest, symlinks=True)
                try:
                    if existing_info is not None:
                        os.rename(bundle, backup)
                    os.rename(staging_dest, bundle)
                except BaseException:
                    if backup.exists() and not bundle.exists():
                        os.rename(backup, bundle)
                    raise
                finally:
                    for leftover in (staging_dest, backup):
                        if leftover.exists() or leftover.is_symlink():
                            shutil.rmtree(leftover) if leftover.is_dir() and not leftover.is_symlink() else leftover.unlink()
        except WorKernelError:
            raise
        except (OSError, subprocess.SubprocessError) as exc:
            raise WorKernelError("GUI_BUILD_FAILED", f"Unable to build CoCo Setup: {exc}") from exc
    finally:
        os.close(apps_fd)
    return {"built": True, "reused": False, **report}


def launch_macos_gui_app(*, coco_home=None, workspace_home=None, rebuild=False, check_only=False) -> dict:
    home = resolve_coco_home(coco_home)
    build_info = build_macos_gui_app(coco_home=home, force=rebuild)
    if not check_only:
        command = ["/usr/bin/open", "-a", build_info["bundle_path"], "--args", "--coco-home", str(home)]
        if workspace_home is not None:
            command.extend(("--workspace-home", str(Path(workspace_home).expanduser().absolute())))
        try:
            subprocess.run(command, check=True, capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as exc:
            raise WorKernelError("GUI_LAUNCH_FAILED", f"Unable to open CoCo Setup: {exc}") from exc
    return {"ready": True, "launched": not check_only, **build_info}
