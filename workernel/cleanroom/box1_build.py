"""Offline Box-1 build and deterministic output fingerprint."""

import os
from pathlib import Path

from workernel.fence.projection import _ensure_directory

from ._runtime import cleanroom_run_dir, artifact_hash, profile_for, run_sandbox


def run_box1_build(source_dir, out_dir, argv, *, timeout_s=60.0, oracle_root=None,
                   coco_home=None, workspace_home=None, cleanroom_dir=None):
    source, out = Path(source_dir).resolve(), Path(out_dir).absolute()
    with cleanroom_run_dir("wk-box1-", coco_home=coco_home, workspace_home=workspace_home, cleanroom_dir=cleanroom_dir) as td:
        profile = profile_for([source, out], td, write_roots=[out], oracle_root=oracle_root,
                              coco_home=coco_home, workspace_home=workspace_home, cleanroom_dir=cleanroom_dir)
        os.close(_ensure_directory(out))
        result = run_sandbox(profile, argv, source, td, timeout_s, extra_env={"OUT_DIR": str(out)})
    return {**result, "sut_root": str(out.resolve()), "artifact_sha256": artifact_hash(out)}
