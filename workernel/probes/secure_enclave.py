"""Compile and execute the unattended Security.framework helper in /tmp."""

import json
from pathlib import Path

from ._common import DARWIN, command, isolated_environment, observation, restricted, temporary_directory


def probe_secure_enclave():
    if not DARWIN:
        return observation("unsupported_platform")
    source = Path(__file__).with_name("enclave_bridge.swift")
    with temporary_directory() as directory:
        root = Path(directory)
        binary = root / "enclave_bridge"
        env = isolated_environment(root)
        compile_result = command(["/usr/bin/swiftc", "-module-cache-path", str(root / "modules"),
                                  str(source), "-o", str(binary)], timeout=90, env=env, cwd=root)
        if compile_result["exit_code"] != 0:
            return observation("sandbox_restricted" if restricted(compile_result) else "unavailable",
                               compilation=compile_result)
        # Security.framework uses the current login session, while all compiler/cache files stay in /tmp.
        execution = command([str(binary), "probe-enclave"], timeout=30, env=env, cwd=root)
        if execution["exit_code"] != 0:
            return observation("sandbox_restricted" if restricted(execution) else "fail",
                               compilation=compile_result, execution=execution)
        try:
            details = json.loads(execution["stdout"])
            statuses = [details[name]["status"] for name in ("secure_enclave", "keychain", "local_authentication_unattended", "crypto_pipeline")]
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            return observation("fail", compilation=compile_result, execution=execution, error=str(exc))
        status = "pass" if all(value == "pass" for value in statuses) else (
            "fail" if any(value in ("fail", "cleanup_failed") for value in statuses) else "measured")
        return observation(status, compilation=compile_result, **details)
