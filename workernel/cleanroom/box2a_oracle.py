"""Trusted controller: invoke SUT only, interpret finite assertions as data."""

import json
import re
from pathlib import Path

from workernel.errors import WorKernelError
from ._runtime import cleanroom_run_dir, profile_for, run_sandbox, verify_artifact
from .contract import validate_oracle_manifest
from .feedback import build_sanitized_feedback


def _json_equal(actual, expected):
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(_json_equal(actual[k], v) for k, v in expected.items())
    if isinstance(expected, list):
        return len(actual) == len(expected) and all(_json_equal(a, b) for a, b in zip(actual, expected))
    return actual == expected


def run_box2a_oracle(sut_root, artifact_sha256, oracle_root, contract, manifest=None, *, timeout_s=15.0,
                      runner=None, attempt_id=None, coco_home=None, workspace_home=None, cleanroom_dir=None):
    verify_artifact(sut_root, artifact_sha256)
    sut = Path(sut_root).resolve()
    oracle = Path(oracle_root).absolute()
    # Only the controller loads oracle data; executable files are never discovered or imported.
    if manifest is None:
        entries = []
        for path in sorted(oracle.rglob("*.oracle.json")):
            try:
                document = json.loads(path.read_text(encoding="utf-8"))
            except (ValueError, UnicodeError) as exc:
                raise WorKernelError("ORACLE_SCHEMA_VIOLATION", "Oracle file is not valid UTF-8 JSON") from exc
            if not isinstance(document, dict) or set(document) != {"oracles"} or not isinstance(document["oracles"], list):
                raise WorKernelError("ORACLE_SCHEMA_VIOLATION", "Expected an oracles array")
            entries.extend(document["oracles"])
        manifest = {"oracles": entries}
    manifest = validate_oracle_manifest(contract, manifest)
    violations, evidence = [], []
    for entry in manifest["oracles"]:
        executable = (sut / entry["entrypoint"]).resolve()
        if not executable.is_relative_to(sut) or executable.is_relative_to(oracle.resolve()) or not executable.is_file():
            raise WorKernelError("ORACLE_SCHEMA_VIOLATION", "Entrypoint must be a file inside SUT")
        with cleanroom_run_dir("wk-box2a-", coco_home=coco_home, workspace_home=workspace_home, cleanroom_dir=cleanroom_dir) as td:
            profile = profile_for([sut], td, oracle_root=oracle,
                                  coco_home=coco_home, workspace_home=workspace_home, cleanroom_dir=cleanroom_dir)
            result = run_sandbox(profile, [executable], sut, td, timeout_s,
                                 entry.get("input", entry.get("request", {})),
                                 runner=runner, attempt_id=attempt_id)
        try:
            output = json.loads(result["stdout"])
        except (ValueError, RecursionError):
            output = None
        passed = not result["timed_out"]
        if "exit_code" in entry:
            passed &= result["returncode"] == entry["exit_code"]
        if "status" in entry:
            passed &= isinstance(output, dict) and output.get("status") == entry["status"]
        for operator, expected in entry["assertions"].items():
            if operator == "json_eq":
                passed &= isinstance(output, dict) and all(key in output and
                    _json_equal(output[key], value) for key, value in expected.items())
            else:
                passed &= result[operator.removesuffix("_eq")] == expected
        evidence.append({"ac_id": entry["ac_id"], **result, "json_output": output})
        if not passed:
            symbol = entry.get("public_symbol")
            if symbol is None:
                symbol = re.sub(r"[^A-Za-z0-9_]", "_", Path(entry["entrypoint"]).stem)
                if not symbol or symbol[0].isdigit():
                    symbol = "_" + symbol
            violations.append({"violated_ac_id": entry["ac_id"],
                               "public_symbol": symbol,
                               "failure_code": "ORACLE_ASSERTION_FAILED", "template_id": "ORACLE_ASSERTION_FAILED"})
    violations = build_sanitized_feedback(violations, allowed_public_symbols=contract.get("public_symbols"))
    verify_artifact(sut, artifact_sha256)
    return {"verdict": "FAIL" if violations else "PASS",
            "evidence_type": "OUT_OF_PROCESS_ORACLE_EVIDENCE", "artifact_sha256": artifact_sha256,
            "violations": violations, "restricted_evidence": evidence}
