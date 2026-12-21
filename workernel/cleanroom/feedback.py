"""Closed public feedback and content-addressed evidence snapshots."""

import re

from workernel.errors import WorKernelError
from workernel.vault.jcs import jcs_sha256

ALLOWED_FAILURE_CODES = frozenset({"ORACLE_ASSERTION_FAILED"})
ALLOWED_TEMPLATE_IDS = frozenset({"ORACLE_ASSERTION_FAILED"})
_MODELS = {"gpt": frozenset({"gpt-6-astra", "gpt-6.2-sol"}),
           "gemini": frozenset({"gemini-4-neon-high", "gemini-4-neon-xhigh"})}
_KEYS = frozenset({"violated_ac_id", "public_symbol", "failure_code", "template_id"})


def _require(condition):
    if not condition:
        raise WorKernelError("PUBLIC_EVIDENCE_INVALID", "Invalid closed public evidence field")


def _identifier(value, pattern):
    return isinstance(value, str) and len(value) <= 128 and re.fullmatch(pattern, value) is not None


def build_sanitized_feedback(violations, *, allowed_public_symbols=None):
    result = []
    for violation in violations:
        _require(isinstance(violation, dict) and set(violation) == _KEYS)
        _require(_identifier(violation["violated_ac_id"], r"^[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+$"))
        _require(_identifier(violation["public_symbol"], r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*"))
        _require(isinstance(violation["failure_code"], str) and violation["failure_code"] in ALLOWED_FAILURE_CODES)
        _require(isinstance(violation["template_id"], str) and violation["template_id"] in ALLOWED_TEMPLATE_IDS)
        if allowed_public_symbols is not None:
            _require(violation["public_symbol"] in allowed_public_symbols)
        result.append(dict(violation))
    return result


class _FrozenDict(dict):
    __slots__ = ("_sealed",)

    def __init__(self, value):
        if getattr(self, "_sealed", False):
            raise TypeError("Public evidence is immutable")
        super().__init__(value)
        object.__setattr__(self, "_sealed", True)

    def _immutable(self, *args, **kwargs):
        raise TypeError("Public evidence is immutable")

    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = __ior__ = _immutable
    __setattr__ = __delattr__ = _immutable


class _FrozenList(list):
    __slots__ = ("_sealed",)

    def __init__(self, value):
        if getattr(self, "_sealed", False):
            raise TypeError("Public evidence is immutable")
        super().__init__(value)
        object.__setattr__(self, "_sealed", True)

    def _immutable(self, *args, **kwargs):
        raise TypeError("Public evidence is immutable")

    __setitem__ = __delitem__ = append = clear = extend = insert = pop = remove = reverse = sort = __iadd__ = __imul__ = _immutable
    __setattr__ = __delattr__ = _immutable


def _freeze(value):
    if isinstance(value, dict):
        return _FrozenDict({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return _FrozenList(_freeze(item) for item in value)
    return value


def mint_public_evidence(project_slug, candidate_oid, artifact_sha256, box2a_result,
                         box2b_result, *, sanitized_feedback=None, review_attestation=None):
    _require(_identifier(project_slug, r"[a-z0-9]+(?:-[a-z0-9]+)*"))
    _require(_identifier(candidate_oid, r"(?:[0-9a-f]{40}|[0-9a-f]{64})"))
    _require(_identifier(artifact_sha256, r"[0-9a-f]{64}"))
    payload = {"project_slug": project_slug, "candidate_oid": candidate_oid,
               "artifact_sha256": artifact_sha256}
    for name, result, kind in (
        ("box2a", box2a_result, "OUT_OF_PROCESS_ORACLE_EVIDENCE"),
        ("box2b", box2b_result, "EXECUTABLE_TEST_SUITE_EVIDENCE"),
    ):
        _require(isinstance(result, dict) and result.get("artifact_sha256") == artifact_sha256)
        _require(result.get("verdict") in ("PASS", "FAIL") and result.get("evidence_type") == kind)
        payload[name + "_verdict"] = result["verdict"]
    if sanitized_feedback is None:
        # Project fields before validation; no private field enters the feedback valve.
        sanitized_feedback = [{key: item.get(key) for key in _KEYS}
                              for item in box2a_result.get("violations", [])]
    payload["sanitized_feedback"] = build_sanitized_feedback(sanitized_feedback)
    if review_attestation is not None:
        family = review_attestation.get("reviewer_family")
        model = review_attestation.get("reviewer_model")
        _require(isinstance(family, str) and family in _MODELS
                 and isinstance(model, str) and model in _MODELS[family])
        _require(review_attestation.get("verdict") in ("APPROVED", "REJECTED"))
        payload["review_attestation"] = {"reviewer_family": family, "reviewer_model": model,
                                         "verdict": review_attestation["verdict"]}
    payload["public_evidence_sha256"] = jcs_sha256(payload)
    return _freeze(payload)


def validate_blind_review_routing(author_family, reviewer_family, reviewer_model):
    if (not isinstance(author_family, str) or not isinstance(reviewer_family, str)
            or author_family not in _MODELS or reviewer_family not in _MODELS
            or not isinstance(reviewer_model, str) or reviewer_model not in _MODELS[reviewer_family]):
        raise WorKernelError("UNSUPPORTED_PROVIDER_MITNC", "Review route is not approved")
    if author_family == reviewer_family:
        raise WorKernelError("SAME_FAMILY_REVIEW_FORBIDDEN", "Independent model family required")
    return {"author_family": author_family, "reviewer_family": reviewer_family,
            "reviewer_model": reviewer_model}
