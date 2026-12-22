"""Unattended hardware fence and explicit software-only approval test keys."""

import base64
import binascii
import hashlib
import json
import os
import stat
import sys
import subprocess
import tempfile
from pathlib import Path

from workernel.errors import WorKernelError
from workernel.fence.home_layout import control_plane_tmp_dir, resolve_coco_home
from workernel.probes import secure_enclave
from workernel.vault.atomic_publish import (
    _cleanup, _open_directory, _publish, _read_file, _reject_symlink, _temporary,
)
from workernel.vault.ledger import VaultLedger, _sha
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

    def __init__(self, *, coco_home=None):
        self._directory = tempfile.TemporaryDirectory(prefix="wk-approval-", dir=control_plane_tmp_dir(coco_home))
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
                            expected_public_evidence_sha256=None, expected_action=None, coco_home=None):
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
        with tempfile.TemporaryDirectory(prefix="wk-verify-", dir=control_plane_tmp_dir(coco_home)) as directory:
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


def _verify_human_presence(reason, *, coco_home=None):
    """Compile the trusted bridge locally for explicit human authentication."""
    source = Path(secure_enclave.__file__).with_name("enclave_bridge.swift")
    try:
        with tempfile.TemporaryDirectory(prefix="wk-human-auth-", dir=control_plane_tmp_dir(coco_home)) as directory:
            binary = Path(directory) / "enclave_bridge"
            subprocess.run(["/usr/bin/swiftc", "-module-cache-path", str(Path(directory) / "modules"),
                            str(source), "-o", str(binary)], check=True,
                           capture_output=True, timeout=90)
            result = subprocess.run([str(binary), "verify-human-presence", reason],
                                    check=True, capture_output=True, timeout=180)
            observation = json.loads(result.stdout)
            if not isinstance(observation, dict) or observation.get("authenticated") is not True:
                raise ValueError("Human presence not authenticated")
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise WorKernelError("HARDWARE_INTERACTION_REQUIRED", "Human presence authentication failed") from exc


def _publish_key(path, content, mode, *, reuse=False, replace=False):
    """Publish complete key material, replacing it only for explicit rotation."""
    fd = _open_directory(path.parent, create=True)
    temporary = None
    try:
        if mode == 0o600:
            os.fchmod(fd, 0o700)
        _reject_symlink(fd, path.name)
        temporary = _temporary(fd, content)
        opened = os.open(temporary, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
        try:
            os.fchmod(opened, mode)
            os.fsync(opened)
        finally:
            os.close(opened)
        if replace:
            os.replace(temporary, path.name, src_dir_fd=fd, dst_dir_fd=fd)
        else:
            try:
                _publish(fd, temporary, path.name)
            except FileExistsError:
                existing = _read_file(fd, path.name)
                if not reuse and existing != content:
                    raise WorKernelError("VAULT_IMMUTABLE_CONFLICT", "Public key destination already differs")
        opened = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            info = os.fstat(opened)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise WorKernelError("SYMLINK_NOT_ALLOWED", "Key files must not have hard links")
            os.fchmod(opened, mode)
            with os.fdopen(os.dup(opened), "rb") as stream:
                result = stream.read()
        finally:
            os.close(opened)
        os.fsync(fd)
        return result
    finally:
        if temporary is not None:
            _cleanup(fd, temporary)
        os.close(fd)


def sign_and_publish_human_approval(*, vault_root, project_slug, candidate_oid,
                                    public_evidence_sha256, coco_home=None,
                                    action="approve_candidate", privacy_tier="cloud-ok",
                                    cloud_vault_path=None, export_pubkey_path=None,
                                    allow_non_tty_test_signer=False,
                                    reason="Approve WorKernel candidate",
                                    restricted_evidence_sha256=None, extra_fields=None):
    if allow_non_tty_test_signer is not True:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise WorKernelError("INTERACTIVE_TTY_REQUIRED", "approval.sign requires an interactive TTY")
        _verify_human_presence(reason, coco_home=coco_home)
    ledger = VaultLedger(vault_root, project_slug, privacy_tier=privacy_tier,
                         cloud_vault_path=cloud_vault_path)
    _sha(public_evidence_sha256)
    evidence_path = ledger.ledger_root / "evidence" / f"EV-pub-{public_evidence_sha256}.json"
    try:
        fd = _open_directory(evidence_path.parent)
        try:
            evidence_bytes = _read_file(fd, evidence_path.name)
        finally:
            os.close(fd)
    except FileNotFoundError as exc:
        raise WorKernelError("MISSING_PUBLIC_EVIDENCE", "Expected public evidence is missing") from exc
    if hashlib.sha256(evidence_bytes).hexdigest() != public_evidence_sha256:
        raise WorKernelError("CORRUPT_HASH_MISMATCH", "Public evidence hash differs")
    try:
        evidence = json.loads(evidence_bytes)
    except (ValueError, UnicodeError) as exc:
        raise WorKernelError("CORRUPT_HASH_MISMATCH", "Invalid public evidence JSON") from exc
    if (not isinstance(evidence, dict) or evidence.get("project_slug") != project_slug
            or evidence.get("candidate_oid") != candidate_oid):
        raise WorKernelError("APPROVAL_BINDING_MISMATCH", "Public evidence bindings differ")
    if not isinstance(action, str) or not action:
        raise WorKernelError("APPROVAL_BINDING_MISMATCH", "Approval action is required")
    home = resolve_coco_home(coco_home)
    credentials = home / "credentials"
    with LocalSoftwareTestSigner(coco_home=coco_home) as signer:
        if allow_non_tty_test_signer is not True:
            private = _publish_key(credentials / "human_approver.key.pem",
                                   signer._private_key.read_bytes(), 0o600, reuse=True)
            signer._private_key.write_bytes(private)
            _openssl("pkey", "-in", signer._private_key, "-pubout", "-out", signer.pubkey_pem_path)
            signer.signer_tier = "macos_la_local_key"
        public = signer.pubkey_pem_path.read_bytes()
        pubkey = (credentials / "human_approver_pubkey.pem" if signer.signer_tier == "macos_la_local_key"
                  else credentials / ("test_approver_" + hashlib.sha256(public).hexdigest() + ".pem"))
        _publish_key(pubkey, public, 0o644)
        if export_pubkey_path is not None:
            pubkey = Path(export_pubkey_path).expanduser()
            _publish_key(pubkey, public, 0o644)
        receipt = sign_approval_receipt(
            signer, action=action, project_slug=project_slug, candidate_oid=candidate_oid,
            public_evidence_sha256=public_evidence_sha256,
            restricted_evidence_sha256=restricted_evidence_sha256, extra_fields=extra_fields)
        verify_approval_receipt(receipt, pubkey, expected_candidate_oid=candidate_oid,
                                expected_public_evidence_sha256=public_evidence_sha256,
                                expected_action=action, coco_home=coco_home)
        approval_path = ledger.publish_approval(receipt)
        fd = _open_directory(approval_path.parent)
        try:
            published = json.loads(_read_file(fd, approval_path.name))
        finally:
            os.close(fd)
        verify_approval_receipt(published, pubkey, expected_candidate_oid=candidate_oid,
                                expected_public_evidence_sha256=public_evidence_sha256,
                                expected_action=action, coco_home=coco_home)
    return {"approval_path": str(approval_path), "pubkey_pem_path": str(pubkey),
            "signer_tier": receipt["signer_tier"], "candidate_oid": candidate_oid,
            "public_evidence_sha256": public_evidence_sha256, "project_slug": project_slug,
            "action": action, "approval": published}
