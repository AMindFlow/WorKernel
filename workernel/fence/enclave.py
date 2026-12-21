"""Unattended hardware fence and explicit software-only approval test keys."""

import base64
import binascii
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

from workernel.errors import WorKernelError
from workernel.probes import secure_enclave
from workernel.vault.jcs import canonicalize_jcs

_OPENSSL = "/usr/bin/openssl" if Path("/usr/bin/openssl").is_file() else "openssl"
_ALGORITHM = "ECDSA_P256_SHA256"


def _openssl(*args, data=None):
    return subprocess.run([_OPENSSL, *map(str, args)], input=data, capture_output=True,
                          timeout=15, check=True)


class MacOSHardwareHumanSigner:
    signer_tier = "hardware_unavailable"
    touchIDAuthenticationAllowableReuseDuration = 0

    def sign_digest(self, digest, *, interaction_not_allowed=True):
        # The existing bridge always sets interactionNotAllowed=true and reuse=0.
        # This API never enables interaction, even if the caller asks for it.
        observation = secure_enclave.probe_secure_enclave()
        hardware = observation.get("secure_enclave", {})
        self.signer_tier = "macos_secure_enclave" if hardware.get("created") and hardware.get("non_exportable") else "hardware_unavailable"
        raise WorKernelError("HARDWARE_INTERACTION_REQUIRED", "Interactive hardware approval is required", {
            "signer_tier": self.signer_tier, "interaction_not_allowed": True,
            "touchIDAuthenticationAllowableReuseDuration": 0,
            "probe_status": observation.get("status"),
        })

    def sign(self, canonical_bytes):
        return self.sign_digest(hashlib.sha256(canonical_bytes).digest())


class LocalSoftwareTestSigner:
    signer_tier = "software_test_key"

    def __init__(self):
        self._directory = tempfile.TemporaryDirectory(prefix="wk-approval-")
        root = Path(self._directory.name)
        self._private_key = root / "private.pem"
        self.pubkey_pem_path = root / "public.pem"
        try:
            # The temporary directory is mode 0700; explicitly reserve key mode 0600.
            self._private_key.touch(mode=0o600)
            _openssl("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", self._private_key)
            _openssl("pkey", "-in", self._private_key, "-pubout", "-out", self.pubkey_pem_path)
        except (OSError, subprocess.SubprocessError):
            self.close()
            raise

    def sign(self, canonical_bytes):
        result = _openssl("dgst", "-sha256", "-sign", self._private_key, data=canonical_bytes)
        return base64.b64encode(result.stdout).decode("ascii")

    def close(self):
        self._directory.cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def sign_approval_receipt(signer, *, action, project_slug, candidate_oid,
                          public_evidence_sha256, restricted_evidence_sha256=None, extra_fields=None):
    payload = {"signature_alg": _ALGORITHM, "signer_tier": signer.signer_tier,
               "action": action, "project_slug": project_slug, "candidate_oid": candidate_oid,
               "public_evidence_sha256": public_evidence_sha256}
    reserved = set(payload) | {"restricted_evidence_sha256", "signature_der_base64"}
    if extra_fields is not None:
        if not isinstance(extra_fields, dict) or reserved.intersection(extra_fields):
            raise WorKernelError("APPROVAL_BINDING_MISMATCH", "Extra fields cannot replace approval bindings")
        payload.update(extra_fields)
    if restricted_evidence_sha256 is not None:
        payload["restricted_evidence_sha256"] = restricted_evidence_sha256
    canonical = canonicalize_jcs(payload)
    # Detach nested caller-owned objects before signing and returning the receipt.
    receipt = json.loads(canonical)
    receipt["signature_der_base64"] = signer.sign(canonical.encode("utf-8"))
    return receipt


def _strict_der(signature):
    # P-256 signatures contain exactly two minimally encoded positive INTEGERs.
    if not 8 <= len(signature) <= 72 or signature[0] != 0x30 or signature[1] != len(signature) - 2:
        raise ValueError("Invalid DER sequence")
    offset = 2
    for _ in range(2):
        if offset + 2 > len(signature) or signature[offset] != 2:
            raise ValueError("Invalid DER integer")
        length = signature[offset + 1]
        value = signature[offset + 2:offset + 2 + length]
        if (not 1 <= length <= 33 or len(value) != length or value[0] & 0x80
                or (length > 1 and value[0] == 0 and not value[1] & 0x80)
                or int.from_bytes(value, "big") == 0):
            raise ValueError("Noncanonical DER integer")
        offset += 2 + length
    if offset != len(signature):
        raise ValueError("Trailing DER data")


def verify_approval_receipt(approval_obj, pubkey_pem_path, *, expected_candidate_oid=None,
                            expected_public_evidence_sha256=None, expected_action=None):
    try:
        if approval_obj.get("signature_alg") != _ALGORITHM:
            raise ValueError("Unsupported signature algorithm")
        for field in ("signer_tier", "action", "project_slug", "candidate_oid", "public_evidence_sha256"):
            if not isinstance(approval_obj.get(field), str) or not approval_obj[field]:
                raise ValueError("Missing approval binding")
        unsigned = {key: value for key, value in approval_obj.items() if key != "signature_der_base64"}
        canonical = canonicalize_jcs(unsigned).encode("utf-8")
        encoded = approval_obj["signature_der_base64"]
        signature = base64.b64decode(encoded, validate=True)
        if base64.b64encode(signature).decode("ascii") != encoded:
            raise ValueError("Noncanonical base64")
        _strict_der(signature)
        with tempfile.TemporaryDirectory(prefix="wk-verify-") as directory:
            root = Path(directory)
            # Snapshot public key once to avoid a check/use race.
            key = root / "public.pem"
            key.write_bytes(Path(pubkey_pem_path).read_bytes())
            spki = _openssl("pkey", "-pubin", "-in", key, "-pubout", "-outform", "DER").stdout
            # id-ecPublicKey + named prime256v1 + uncompressed P-256 point.
            prefix = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d03010703420004")
            if len(spki) != 91 or not spki.startswith(prefix):
                raise ValueError("Expected named P-256 public key")
            sig_path = root / "signature.der"
            sig_path.write_bytes(signature)
            _openssl("dgst", "-sha256", "-verify", key, "-signature", sig_path, data=canonical)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError, subprocess.SubprocessError, binascii.Error) as exc:
        raise WorKernelError("APPROVAL_SIGNATURE_INVALID", "Approval signature verification failed") from exc
    for field, expected in (("candidate_oid", expected_candidate_oid),
                            ("public_evidence_sha256", expected_public_evidence_sha256),
                            ("action", expected_action)):
        if expected is not None and unsigned[field] != expected:
            raise WorKernelError("APPROVAL_BINDING_MISMATCH", "Approval does not match the expected binding", {"field": field})
    return json.loads(canonical)
