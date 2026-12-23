"""Private control plane and read-only workspace path resolution."""

import errno
import json
import os
import stat
from pathlib import Path
from uuid import uuid4

from workernel.errors import WorKernelError
from workernel.fence.projection import _NOFOLLOW, _open_directory, _ensure_directory

LEGACY_OBSOLETE_SUBDIRS = ("holdout-store", "restricted-evidence", "git-indices", "cleanroom")
_WORKSPACE_LEAVES = {"vault_path": "Cloud", "local_private_vault_path": "Vault",
                     "codesktop_dir": "Codesktop", "cleanroom_dir": "Cleanroom"}
_SYNC_NAMES = ("google drive", "googledrive", "cloudstorage", "mobile documents",
               "dropbox", "onedrive", "icloud drive", "icloud", "nextcloud",
               "owncloud", "synologydrive", "pcloud", "box sync", "box drive")
_SYNC_MARKERS = frozenset({".dropbox", ".dropbox.attr", ".owncloudsync.log", ".nextcloudsync.log",
                           ".synologydrive", ".gdrive", ".stfolder", ".sync"})
DEFAULT_REVIEWER_ROUTING = {"gpt": "gemini-4-neon-high", "gemini": "gpt-6-astra"}


def _validate_reviewer_routing(routing):
    allowed_models = {"gpt": {"gemini-4-neon-high", "gemini-4-neon-xhigh"},
                      "gemini": {"gpt-6-astra", "gpt-6.2-sol"}}
    if not isinstance(routing, dict) or routing.keys() != allowed_models.keys():
        raise WorKernelError("UNSUPPORTED_PROVIDER_MITNC", "Reviewer routing must map both approved families")
    for family, model in routing.items():
        if not isinstance(model, str) or model not in allowed_models[family]:
            raise WorKernelError("UNSUPPORTED_PROVIDER_MITNC", "Reviewer must use an approved cross-family model")


def resolve_coco_home(coco_home=None) -> Path:
    return Path(os.path.abspath(Path(coco_home or os.environ.get("COCO_HOME") or
                                    Path.home() / ".agents/.coco").expanduser()))


def ensure_control_plane_subdir(coco_home, rel) -> Path:
    relative = Path(rel)
    if relative.is_absolute() or not relative.parts or ".." in relative.parts:
        raise WorKernelError("PATH_SCOPE_VIOLATION", "Expected a control-plane relative path")
    home = resolve_coco_home(coco_home)
    fd = _ensure_directory(home, private=True)
    try:
        for part in ("workernel", *relative.parts):
            try:
                os.mkdir(part, 0o700, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
            os.fchmod(fd, 0o700)
        return home / "workernel" / relative
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise WorKernelError("SYMLINK_NOT_ALLOWED", "Control-plane paths must not contain symlinks") from exc
        raise
    finally:
        os.close(fd)


def control_plane_tmp_dir(coco_home=None) -> Path:
    return ensure_control_plane_subdir(resolve_coco_home(coco_home), "tmp")


def cleanup_obsolete_control_plane_dirs(coco_home):
    try:
        fd = _open_directory(resolve_coco_home(coco_home) / "workernel")
    except FileNotFoundError:
        return
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise WorKernelError("SYMLINK_NOT_ALLOWED", "Control-plane paths must not contain symlinks") from exc
        raise
    try:
        for name in LEGACY_OBSOLETE_SUBDIRS:
            try:
                if stat.S_ISDIR(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                    os.rmdir(name, dir_fd=fd)
            except OSError as exc:
                if exc.errno not in (errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST, errno.ENOTDIR):
                    raise
    finally:
        os.close(fd)


def _read_config(home):
    try:
        fd = _open_directory(home)
    except FileNotFoundError:
        return {}
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise WorKernelError("SYMLINK_NOT_ALLOWED", "Control-plane paths must not contain symlinks") from exc
        raise
    try:
        try:
            config_fd = os.open("config.json", os.O_RDONLY | os.O_NONBLOCK | _NOFOLLOW, dir_fd=fd)
        except FileNotFoundError:
            return {}
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise WorKernelError("SYMLINK_NOT_ALLOWED", "Config must not be a symlink") from exc
            raise
        with os.fdopen(config_fd) as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise WorKernelError("CONFIG_INVALID", "Config must be a regular file")
            try:
                config = json.load(stream)
            except (ValueError, UnicodeError) as exc:
                raise WorKernelError("CONFIG_INVALID", "Config must contain a JSON object") from exc
            if not isinstance(config, dict):
                raise WorKernelError("CONFIG_INVALID", "Config must contain a JSON object")
            return config
    finally:
        os.close(fd)


def _invalid_path(key):
    code = "FORBIDDEN_VAULT_PATH" if key in ("vault_path", "local_private_vault_path") else "CONFIG_INVALID"
    return WorKernelError(code, f"{key} must be a non-empty path")


def _expand(value, key):
    if not isinstance(value, (str, Path)) or not str(value).strip() or "\0" in str(value):
        raise _invalid_path(key)
    return Path(os.path.abspath(Path(value).expanduser()))


def configured_cloud_vault_path(coco_home=None) -> Path:
    """Resolve the stored cloud root before runtime workspace rebasing."""
    config = _read_config(resolve_coco_home(coco_home))
    workspace = _expand(config.get("workspace_home", Path.home() / "Documents/CoCo"), "workspace_home")
    return _expand(config.get("vault_path", workspace / _WORKSPACE_LEAVES["vault_path"]), "vault_path")


def configured_local_private_vault_path(coco_home=None) -> Path:
    """Resolve the stored local private root before runtime workspace rebasing."""
    config = _read_config(resolve_coco_home(coco_home))
    workspace = _expand(config.get("workspace_home", Path.home() / "Documents/CoCo"), "workspace_home")
    return _expand(
        config.get("local_private_vault_path", workspace / _WORKSPACE_LEAVES["local_private_vault_path"]),
        "local_private_vault_path",
    )


def _workspace_paths(config, workspace_home=None, **overrides):
    stored = _expand(config.get("workspace_home", Path.home() / "Documents/CoCo"), "workspace_home")
    selected = workspace_home if workspace_home is not None else os.environ.get("COCO_WORKSPACE_HOME") or stored
    effective = _expand(selected, "workspace_home")
    paths = {"workspace_home": effective}
    for key, leaf in _WORKSPACE_LEAVES.items():
        if overrides.get(key) is not None:
            paths[key] = _expand(overrides[key], key)
        elif key in config:
            configured = _expand(config[key], key)
            paths[key] = configured if effective == stored or configured != stored / leaf else effective / leaf
        else:
            paths[key] = effective / leaf
    _validate_workspace_paths(paths)
    return paths


def resolve_workspace_paths(*, coco_home=None, workspace_home=None, vault_path=None,
                            local_private_vault_path=None, codesktop_dir=None,
                            cleanroom_dir=None) -> dict[str, Path]:
    return _workspace_paths(_read_config(resolve_coco_home(coco_home)), workspace_home,
                            vault_path=vault_path, local_private_vault_path=local_private_vault_path,
                            codesktop_dir=codesktop_dir, cleanroom_dir=cleanroom_dir)


def _normalized(path):
    return Path(str(Path(path).resolve()).casefold())


def paths_overlap(left, right):
    left, right = _normalized(left), _normalized(right)
    return left.is_relative_to(right) or right.is_relative_to(left)


def validate_private_vault_location(path, *, error_code="FORBIDDEN_VAULT_PATH"):
    raw = Path(path).expanduser().absolute()
    resolved = raw.resolve()
    for candidate in (raw, resolved):
        if any(any(name in part.casefold() for name in _SYNC_NAMES) for part in candidate.parts):
            raise WorKernelError(error_code, "Private Vault cannot use a cloud-sync path")
        for ancestor in (candidate, *candidate.parents):
            try:
                synced = ancestor.is_dir() and any(
                    entry.name.casefold() in _SYNC_MARKERS for entry in ancestor.iterdir()
                )
            except PermissionError:
                if ancestor not in Path.home().parents and ancestor not in Path.home().resolve().parents:
                    raise
                continue
            if synced:
                raise WorKernelError(error_code, "Private Vault contains a sync-client marker")
    return raw


def _validate_workspace_paths(paths):
    validate_private_vault_location(paths["local_private_vault_path"], error_code="FORBIDDEN_VAULT_PATH")
    if paths_overlap(paths["local_private_vault_path"], paths["vault_path"]):
        raise WorKernelError("FORBIDDEN_VAULT_PATH", "Private and cloud Vault paths overlap")


def init_coco_home(coco_home=None, config_overrides=None, *, workspace_home=None) -> dict:
    home = resolve_coco_home(coco_home)
    existing = _read_config(home)
    overrides = config_overrides or {}
    cfg = {"reviewer_routing": DEFAULT_REVIEWER_ROUTING.copy()}
    cfg.update(existing)
    cfg.update(overrides)
    for key in ("workspace_home", *_WORKSPACE_LEAVES):
        if key in cfg and (not isinstance(cfg[key], (str, Path)) or not str(cfg[key]).strip()):
            raise _invalid_path(key)
    paths = _workspace_paths(existing, workspace_home if workspace_home is not None else overrides.get("workspace_home"),
                             **{key: overrides[key] for key in _WORKSPACE_LEAVES if key in overrides})
    cfg.update({key: str(value) for key, value in paths.items()})
    _validate_reviewer_routing(cfg.get("reviewer_routing"))

    fd = _ensure_directory(home, private=True)
    try:
        for rel in ("credentials", "workernel"):
            os.close(_ensure_directory(home / rel, private=True))
        cleanup_obsolete_control_plane_dirs(home)
        # Replace rather than truncate an existing hardlink.
        temp_name = ".config-" + uuid4().hex
        temp_fd = os.open(temp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600, dir_fd=fd)
        try:
            with os.fdopen(temp_fd, "w") as stream:
                json.dump(cfg, stream, indent=2)
                stream.write("\n")
            os.replace(temp_name, "config.json", src_dir_fd=fd, dst_dir_fd=fd)
        finally:
            try:
                os.unlink(temp_name, dir_fd=fd)
            except FileNotFoundError:
                pass
        return cfg
    finally:
        os.close(fd)
