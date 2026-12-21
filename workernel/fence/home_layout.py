"""Private control-plane layout; vault creation is deliberately deferred."""

import errno
import json
import os
from pathlib import Path

from workernel.errors import WorKernelError
from workernel.fence.projection import _NOFOLLOW, _open_directory


def init_coco_home(coco_home=None, config_overrides=None) -> dict:
    home = Path(coco_home or os.environ.get("COCO_HOME") or Path.home() / ".agents/.coco").expanduser().absolute()
    # Walk/mkdir through directory descriptors to reject even dangling ancestors.
    fd = os.open(home.anchor, os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW)
    try:
        for part in home.parts[1:]:
            try:
                os.mkdir(part, 0o700, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        os.fchmod(fd, 0o700)
        cfg = {"local_private_vault_path": str(Path.home() / "Documents/CoCo/Vault"),
               "reviewer_routing": {"gpt": "gemini-4-neon-high", "gemini": "gpt-6-astra"}}
        try:
            config_fd = os.open("config.json", os.O_RDONLY | _NOFOLLOW, dir_fd=fd)
        except FileNotFoundError:
            pass
        else:
            with os.fdopen(config_fd) as stream:
                try:
                    existing = json.load(stream)
                except (ValueError, UnicodeError) as exc:
                    raise WorKernelError("CONFIG_INVALID", "Config must contain a JSON object") from exc
                if not isinstance(existing, dict):
                    raise WorKernelError("CONFIG_INVALID", "Config must contain a JSON object")
                cfg.update(existing)
        cfg.update(config_overrides or {})
        allowed_models = {"gpt": {"gemini-4-neon-high", "gemini-4-neon-xhigh"},
                          "gemini": {"gpt-6-astra", "gpt-6.2-sol"}}
        routing = cfg.get("reviewer_routing")
        if not isinstance(routing, dict) or routing.keys() != allowed_models.keys():
            raise WorKernelError("UNSUPPORTED_PROVIDER_MITNC", "Reviewer routing must map both approved families")
        for family, model in routing.items():
            if not isinstance(model, str) or model not in allowed_models[family]:
                raise WorKernelError("UNSUPPORTED_PROVIDER_MITNC", "Reviewer must use an approved cross-family model")
        raw_vault = cfg.get("local_private_vault_path")
        if not isinstance(raw_vault, str) or not raw_vault.strip():
            raise WorKernelError("FORBIDDEN_VAULT_PATH", "Private vault path must be a non-empty string")
        vault = Path(raw_vault).expanduser().resolve()
        forbidden = (Path.home() / "Vault-Local-Private").resolve()
        vault_norm = Path(str(vault).lower())
        forbidden_norm = Path(str(forbidden).lower())
        if vault_norm == forbidden_norm or vault_norm.is_relative_to(forbidden_norm):
            raise WorKernelError("FORBIDDEN_VAULT_PATH", "Reserved private vault path is not permitted")
        for rel in ("credentials", "workernel", *(f"workernel/{p}" for p in (
                "repos", "holdout-store", "restricted-evidence", "sealed", "git-indices", "boxes", "cleanroom"))):
            try:
                os.mkdir(rel, 0o700, dir_fd=fd)
            except FileExistsError:
                pass
            directory = _open_directory(home / rel)
            try:
                os.fchmod(directory, 0o700)
            finally:
                os.close(directory)
        # Replace rather than truncate an existing hardlink.
        import tempfile
        temp_fd, temp_name = tempfile.mkstemp(prefix=".config-", dir=home)
        try:
            with os.fdopen(temp_fd, "w") as stream:
                json.dump(cfg, stream, indent=2)
                stream.write("\n")
            os.replace(temp_name, "config.json", dst_dir_fd=fd)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
        return cfg
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise WorKernelError("SYMLINK_NOT_ALLOWED", "Control-plane paths must not contain symlinks") from exc
        raise
    finally:
        os.close(fd)
