"""Shared diagnostic primitives. All external commands have bounded execution."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path


DARWIN = sys.platform == "darwin"


def temporary_directory(prefix="wk-"):
    return tempfile.TemporaryDirectory(prefix=prefix, dir="/tmp")


def command(args, *, timeout=15, **kwargs):
    try:
        completed = subprocess.run(args, capture_output=True, text=True,
                                   timeout=timeout, stdin=subprocess.DEVNULL, **kwargs)
        return {"exit_code": completed.returncode, "stdout": completed.stdout.strip(),
                "stderr": completed.stderr.strip()}
    except subprocess.TimeoutExpired:
        return {"exit_code": None, "stdout": "", "stderr": "command timed out"}
    except OSError as exc:
        return {"exit_code": None, "stdout": "", "stderr": str(exc), "errno": exc.errno}


def restricted(result):
    message = result.get("stderr", "").lower()
    return any(token in message for token in ("operation not permitted", "permission denied",
                                               "sandbox_apply", "not privileged"))


def observation(status, **details):
    return {"status": status, **details}


def isolated_environment(directory):
    """CLI inspection and compiler caches must not modify a user's home."""
    root = Path(directory)
    env = os.environ.copy()
    for key in ("HOME", "TMPDIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
                "XDG_STATE_HOME", "CODEX_HOME", "CLANG_MODULE_CACHE_PATH"):
        path = root / key.lower()
        path.mkdir(exist_ok=True)
        env[key] = str(path)
    env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env
