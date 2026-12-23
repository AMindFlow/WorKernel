"""Deterministic contract snapshots and a closed declarative oracle grammar."""

import hashlib
import json
import posixpath
import re
from pathlib import Path, PurePosixPath

from workernel.errors import WorKernelError


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def _digest(value):
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def freeze_contract(project_root, *, specs_authority, target_ac_ids,
                    owned_paths_by_track, public_schema, public_tests_dir=None,
                    vault_project_dir=None, public_symbols=None):
    if specs_authority != "repo":
        raise WorKernelError("SPEC_AUTHORITY_INVALID", "Coding projects store authoritative specifications in repo docs/specs")
    root = Path(project_root).resolve()
    specs = root / "docs/specs"
    if specs.resolve() != specs:
        raise WorKernelError("SPEC_AUTHORITY_INVALID", "Authoritative specifications must stay in repo docs/specs")
    frozen = {}
    for path in sorted(specs.rglob("*.md")):
        if path.is_file():
            if not path.resolve().is_relative_to(specs):
                raise WorKernelError("SPEC_AUTHORITY_INVALID", "Authoritative specifications must stay in repo docs/specs")
            frozen[path.relative_to(specs).as_posix()] = path.read_text(encoding="utf-8")
    targets = sorted(set(target_ac_ids))
    for ac in targets:
        if not ac or not any(re.search(r"(?<![\w-])" + re.escape(ac) + r"(?![\w-])", text)
                             for text in frozen.values()):
            raise WorKernelError("SPEC_AC_NOT_FOUND", "Target AC absent from specification", {"ac_id": ac})
    owned = {}
    for track, paths in sorted(owned_paths_by_track.items()):
        owned[track] = []
        for path in paths:
            normalized = posixpath.normpath(path)
            if normalized.startswith("/") or normalized == ".." or normalized.startswith("../"):
                raise WorKernelError("OWNED_PATHS_OVERLAP", "Owned paths must stay within project")
            owned[track].append(normalized)
        owned[track] = sorted(set(owned[track]))
    tracks = list(owned)
    for i, track in enumerate(tracks):
        for other in tracks[i + 1:]:
            for left in owned[track]:
                for right in owned[other]:
                    a, b = PurePosixPath(left), PurePosixPath(right)
                    ra, rb = (root / left).resolve(), (root / right).resolve()
                    if a.is_relative_to(b) or b.is_relative_to(a) or ra.is_relative_to(rb) or rb.is_relative_to(ra):
                        raise WorKernelError("OWNED_PATHS_OVERLAP", "Track ownership overlaps")
    public = Path(public_tests_dir) if public_tests_dir is not None else root / "tests/public"
    manifest = {p.relative_to(public).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(public.rglob("*")) if p.is_file()}
    contract = {"specs_authority": specs_authority, "frozen_specs": frozen,
                "spec_sha256": _digest(frozen), "target_ac_ids": targets,
                "owned_paths_by_track": owned, "public_schema": json.loads(_canonical(public_schema)),
                "public_tests_manifest": manifest}
    if public_symbols is not None:
        contract["public_symbols"] = sorted(set(public_symbols))
    contract["contract_oid"] = _digest(contract)
    return contract


def _invalid(message):
    raise WorKernelError("ORACLE_SCHEMA_VIOLATION", message)


def _validate_input(value, schema):
    if not isinstance(schema, dict):
        _invalid("Input requires a declarative schema")
    kind = schema.get("type")
    checks = {"object": lambda v: isinstance(v, dict), "array": lambda v: isinstance(v, list),
              "string": lambda v: isinstance(v, str), "integer": lambda v: type(v) is int,
              "number": lambda v: type(v) in (int, float), "boolean": lambda v: type(v) is bool,
              "null": lambda v: v is None}
    if kind is not None and (kind not in checks or not checks[kind](value)):
        _invalid("Input type does not match public schema")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        if set(value) - set(properties) or set(schema.get("required", [])) - set(value):
            _invalid("Input has undeclared fields or lacks required fields")
        for key, item in value.items():
            _validate_input(item, properties[key])
    elif isinstance(value, list):
        for item in value:
            _validate_input(item, schema.get("items", {}))
    if "enum" in schema and not any(_canonical(value) == _canonical(option) for option in schema["enum"]):
        _invalid("Input is outside public enum")


def validate_oracle_manifest(contract, manifest):
    """Allow only json_eq (top-level subset), stdout_eq and stderr_eq assertions.

    status means the exact JSON output's status field; exit_code means process status.
    Both input and request use the frozen schema, and cannot be supplied together.
    """
    try:
        manifest = json.loads(_canonical(manifest))
    except (TypeError, ValueError):
        _invalid("Manifest must contain finite JSON values")
    if not isinstance(manifest, dict) or set(manifest) != {"oracles"} or not isinstance(manifest["oracles"], list):
        _invalid("Expected an oracles array")
    covered = set()
    allowed = {"ac_id", "public_symbol", "entrypoint", "input", "request", "exit_code", "status", "assertions"}
    for entry in manifest["oracles"]:
        if not isinstance(entry, dict) or set(entry) - allowed:
            _invalid("Unknown oracle entry fields")
        ac = entry.get("ac_id")
        if not isinstance(ac, str) or ac not in contract["target_ac_ids"]:
            _invalid("Oracle AC must belong to contract")
        path = entry.get("entrypoint")
        if not isinstance(path, str) or not path.strip() or "\x00" in path or PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts:
            _invalid("Entrypoint must be a nonempty SUT-relative path")
        if "exit_code" not in entry and "status" not in entry:
            _invalid("Expected exit_code or status is required")
        if "exit_code" in entry and type(entry["exit_code"]) is not int:
            _invalid("exit_code must be an integer")
        if "status" in entry and (not isinstance(entry["status"], str) or not entry["status"].strip()):
            _invalid("status must be a nonempty string")
        assertions = entry.get("assertions")
        if not isinstance(assertions, dict) or not assertions:
            _invalid("Nonempty declarative assertions are required")
        for op, expected in assertions.items():
            if op == "json_eq":
                if not isinstance(expected, dict) or not expected:
                    _invalid("json_eq requires a nonempty object")
            elif op in ("stdout_eq", "stderr_eq"):
                if not isinstance(expected, str):
                    _invalid("Stream equality requires a string")
            else:
                _invalid("Unknown assertion operator")
        if "input" in entry and "request" in entry:
            _invalid("Use either input or request")
        _validate_input(entry.get("input", entry.get("request", {})), contract["public_schema"])
        if "public_symbol" in entry and (not isinstance(entry["public_symbol"], str) or not entry["public_symbol"].strip()):
            _invalid("public_symbol must be nonempty")
        covered.add(ac)
    if set(contract["target_ac_ids"]) - covered or not contract["target_ac_ids"]:
        raise WorKernelError("VERIFICATION_MISSING_AC_ORACLE", "Every target AC requires an oracle")
    return manifest
