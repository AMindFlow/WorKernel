"""Offline Box-1 build and deterministic output fingerprint."""

from pathlib import Path
from tempfile import TemporaryDirectory

from workernel.fence.seatbelt import _paths
from ._runtime import artifact_hash, profile_for, run_sandbox


def run_box1_build(source_dir, out_dir, argv, *, timeout_s=60.0, oracle_root=None):
    source, out = Path(source_dir).resolve(), Path(out_dir).absolute()
    out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="wk-box1-") as td:
        profile = profile_for([source, out], td, oracle_root=oracle_root)
        profile += f"(allow file-write* {_paths(out)})\n"
        profile += "(deny file-write-create (vnode-type SYMLINK))\n"
        if oracle_root is not None:
            profile += f"(deny file-read* file-write* {_paths(oracle_root)})\n"
        result = run_sandbox(profile, argv, source, td, timeout_s)
    return {**result, "sut_root": str(out.resolve()), "artifact_sha256": artifact_hash(out)}
