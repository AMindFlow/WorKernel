"""Disposable auxiliary suite execution; never overrides the oracle gate."""

from pathlib import Path

from workernel.errors import WorKernelError
from ._runtime import cleanroom_run_dir, profile_for, run_sandbox, verify_artifact


def run_box2b_suite(sut_root, artifact_sha256, suite_dir, argv, *, timeout_s=60.0, oracle_root=None,
                   coco_home=None, workspace_home=None, cleanroom_dir=None):
    verify_artifact(sut_root, artifact_sha256)
    sut, suite = Path(sut_root).resolve(), Path(suite_dir).resolve()
    with cleanroom_run_dir("wk-box2b-", coco_home=coco_home, workspace_home=workspace_home, cleanroom_dir=cleanroom_dir) as td:
        # Default-deny reads exposes only OS/runtime, SUT, suite and private scratch.
        profile = profile_for([sut, suite], td, oracle_root=oracle_root,
                              coco_home=coco_home, workspace_home=workspace_home, cleanroom_dir=cleanroom_dir)
        result = run_sandbox(profile, argv, suite, td, timeout_s, extra_env={"SUT_ROOT": str(sut)})
    verify_artifact(sut, artifact_sha256)
    return {"verdict": "PASS" if result["returncode"] == 0 and not result["timed_out"] else "FAIL",
            "evidence_type": "EXECUTABLE_TEST_SUITE_EVIDENCE", "artifact_sha256": artifact_sha256,
            **result}


def combine_referee_verdicts(box2a_result, box2b_result):
    fingerprint = box2a_result.get("artifact_sha256")
    if not fingerprint or fingerprint != box2b_result.get("artifact_sha256"):
        raise WorKernelError("ARTIFACT_HASH_MISMATCH", "Referee evidence refers to different artifacts")
    passed = (box2a_result.get("evidence_type") == "OUT_OF_PROCESS_ORACLE_EVIDENCE"
              and box2b_result.get("evidence_type") == "EXECUTABLE_TEST_SUITE_EVIDENCE"
              and box2a_result.get("verdict") == box2b_result.get("verdict") == "PASS"
              and not box2a_result.get("violations") and box2b_result.get("returncode") == 0)
    return {"verdict": "PASS" if passed else "FAIL", "artifact_sha256": fingerprint}
