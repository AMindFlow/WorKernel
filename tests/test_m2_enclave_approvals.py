"""Red-team & property tests for M2 macOS hardware approval fence and ECDSA P-256 receipts.

Covers:
- WK-VAULT-001 / WK-M0-002 (Unattended macOS Safety): MacOSHardwareHumanSigner ALWAYS
  enforces touchIDAuthenticationAllowableReuseDuration == 0 and, when
  interaction_not_allowed=True, fails closed raising WorKernelError("HARDWARE_INTERACTION_REQUIRED")
  with truthful signer_tier metadata and ZERO blocking Touch ID / password GUI popups.
- WK-VAULT-001: LocalSoftwareTestSigner generates ephemeral NIST P-256 keypairs via
  /usr/bin/openssl, sets truthful signer_tier == "software_test_key", signs RFC 8785 JCS
  canonical approval payloads with ECDSA_P256_SHA256 DER base64, and verifies both via
  verify_approval_receipt and independently via /usr/bin/openssl dgst -sha256 -verify.
- WK-VAULT-001 (Tamper & Replay Red-Team): Any 1-byte tamper to signature, payload fields,
  signer_tier spoofing, or injected fields fails with APPROVAL_SIGNATURE_INVALID; cross-candidate,
  cross-evidence, or cross-action replay fails with APPROVAL_BINDING_MISMATCH; publishing
  AP-*.json NEVER mutates immutable EV-pub-*.json.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import inspect
import json
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings, strategies as st

from workernel.errors import WorKernelError
from workernel.fence.enclave import (
    LocalSoftwareTestSigner,
    MacOSHardwareHumanSigner,
    sign_approval_receipt,
    verify_approval_receipt,
)
from workernel.vault.jcs import canonicalize_jcs
from workernel.vault.ledger import VaultLedger


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _isolate_env(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    fake_home = root / "fake_home"
    fake_home.mkdir(exist_ok=True)
    coco_home = root / "coco_home"
    coco_home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("COCO_HOME", str(coco_home))


def _resolve_pubkey_pem_path(signer: Any, target_dir: Path) -> Path:
    """Extract or export a PEM public key file path from LocalSoftwareTestSigner."""
    for attr in ("pubkey_pem_path", "public_key_pem_path", "pubkey_path"):
        val = getattr(signer, attr, None)
        if val is not None:
            p = Path(val)
            assert p.is_file(), f"Signer {attr} does not point to an existing PEM file: {p}"
            return p

    for method_name in ("export_pubkey_pem", "export_public_key_pem", "write_pubkey_pem"):
        fn = getattr(signer, method_name, None)
        if callable(fn):
            out = target_dir / "signer_pub.pem"
            ret = fn(out)
            if isinstance(ret, (str, Path)) and Path(ret).is_file():
                return Path(ret)
            if isinstance(ret, str) and "BEGIN PUBLIC KEY" in ret:
                out.write_text(ret, encoding="utf-8")
                return out
            if out.is_file():
                return out

    for attr in ("pubkey_pem", "public_key_pem", "public_key_spki_pem"):
        val = getattr(signer, attr, None)
        if isinstance(val, str) and "BEGIN PUBLIC KEY" in val:
            out = target_dir / "signer_pub.pem"
            out.write_text(val, encoding="utf-8")
            return out
        if isinstance(val, bytes) and b"BEGIN PUBLIC KEY" in val:
            out = target_dir / "signer_pub.pem"
            out.write_bytes(val)
            return out

    raise AssertionError(f"Could not obtain PEM public key from signer: {signer!r}")


def _openssl_bin() -> str:
    return "/usr/bin/openssl" if Path("/usr/bin/openssl").is_file() else "openssl"


# ---------------------------------------------------------------------------
# 1. Unattended macOS hardware signer fail-closed safety (ZERO GUI popups!)
# ---------------------------------------------------------------------------


def test_macos_hardware_signer_unattended_fails_closed_with_zero_reuse_duration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)

    sig = inspect.signature(MacOSHardwareHumanSigner.sign_digest)
    assert "interaction_not_allowed" in sig.parameters
    assert sig.parameters["interaction_not_allowed"].default is True, (
        "sign_digest must default interaction_not_allowed=True for unattended safety"
    )

    hw_signer = MacOSHardwareHumanSigner()

    # Check touchIDAuthenticationAllowableReuseDuration == 0 if exposed on signer.
    for attr in (
        "touchIDAuthenticationAllowableReuseDuration",
        "touch_id_reuse_duration",
        "allowable_reuse_duration",
        "reuse_duration_seconds",
    ):
        if hasattr(hw_signer, attr):
            assert getattr(hw_signer, attr) == 0, f"{attr} MUST be 0 (no auth caching)"

    digest = hashlib.sha256(b"workernel-m2-unattended-probe").digest()
    start = time.monotonic()
    with pytest.raises(WorKernelError) as exc:
        hw_signer.sign_digest(digest, interaction_not_allowed=True)
    elapsed = time.monotonic() - start

    assert exc.value.code == "HARDWARE_INTERACTION_REQUIRED"
    assert elapsed < 20.0, f"Unattended call took {elapsed:.1f}s; must fail closed without GUI popup"

    # Verify zero reuse duration and truthful signer_tier metadata in details or signer.
    details = exc.value.details
    if "touchIDAuthenticationAllowableReuseDuration" in details:
        assert details["touchIDAuthenticationAllowableReuseDuration"] == 0
    if "reuse_duration_seconds" in details:
        assert details["reuse_duration_seconds"] == 0

    signer_tier = details.get("signer_tier") or getattr(hw_signer, "signer_tier", None)
    assert isinstance(signer_tier, str) and signer_tier
    assert signer_tier != "software_test_key"

    # Calling sign_approval_receipt with MacOSHardwareHumanSigner (default interaction_not_allowed=True)
    # MUST also fail closed with HARDWARE_INTERACTION_REQUIRED and zero GUI prompt.
    with pytest.raises(WorKernelError) as exc_ap:
        sign_approval_receipt(
            hw_signer,
            action="candidate.verify",
            project_slug="demo-proj",
            candidate_oid="a" * 40,
            public_evidence_sha256="b" * 64,
        )
    assert exc_ap.value.code == "HARDWARE_INTERACTION_REQUIRED"


# ---------------------------------------------------------------------------
# 2. LocalSoftwareTestSigner P-256 key generation & truthful signer_tier
# ---------------------------------------------------------------------------


def test_local_software_test_signer_generates_ephemeral_p256_key_and_truthful_tier(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)

    s1 = LocalSoftwareTestSigner()
    s2 = LocalSoftwareTestSigner()
    assert s1.signer_tier == "software_test_key"
    assert s2.signer_tier == "software_test_key"

    pub1 = _resolve_pubkey_pem_path(s1, tmp_path / "k1")
    pub2 = _resolve_pubkey_pem_path(s2, tmp_path / "k2")
    assert pub1.read_text(encoding="utf-8") != pub2.read_text(encoding="utf-8"), (
        "LocalSoftwareTestSigner must generate ephemeral per-instance keys"
    )

    proc = subprocess.run(
        [_openssl_bin(), "pkey", "-pubin", "-in", str(pub1), "-text", "-noout"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "prime256v1" in proc.stdout or "P-256" in proc.stdout, (
        f"Expected NIST P-256 public key, got:\n{proc.stdout}"
    )


# ---------------------------------------------------------------------------
# 3. Approval receipt signing, JCS order independence, and OpenSSL cross-check
# ---------------------------------------------------------------------------


def test_sign_and_verify_approval_receipt_and_independent_openssl_verification(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)

    signer = LocalSoftwareTestSigner()
    pub_pem = _resolve_pubkey_pem_path(signer, tmp_path)

    candidate_oid = "0123456789abcdef0123456789abcdef01234567"
    ev_sha = hashlib.sha256(b"canonical-public-evidence").hexdigest()
    re_sha = hashlib.sha256(b"restricted-evidence-blob").hexdigest()

    ap = sign_approval_receipt(
        signer,
        action="candidate.verify",
        project_slug="demo-proj",
        candidate_oid=candidate_oid,
        public_evidence_sha256=ev_sha,
        restricted_evidence_sha256=re_sha,
        extra_fields={"wave_id": "wave-01", "rework_round": 0},
    )

    assert ap["signature_alg"] == "ECDSA_P256_SHA256"
    assert ap["signer_tier"] == "software_test_key"
    assert ap["action"] == "candidate.verify"
    assert ap["project_slug"] == "demo-proj"
    assert ap["candidate_oid"] == candidate_oid
    assert ap["public_evidence_sha256"] == ev_sha
    assert ap["restricted_evidence_sha256"] == re_sha
    assert isinstance(ap["signature_der_base64"], str) and ap["signature_der_base64"]

    # Verify with expected bindings.
    verified = verify_approval_receipt(
        ap,
        pub_pem,
        expected_candidate_oid=candidate_oid,
        expected_public_evidence_sha256=ev_sha,
        expected_action="candidate.verify",
    )
    assert isinstance(verified, dict)

    # Reversed dict key insertion order MUST still verify cleanly (RFC 8785 JCS invariance).
    reordered = {k: ap[k] for k in reversed(list(ap.keys()))}
    verify_approval_receipt(
        reordered,
        pub_pem,
        expected_candidate_oid=candidate_oid,
        expected_public_evidence_sha256=ev_sha,
        expected_action="candidate.verify",
    )

    # Independent OpenSSL verification against RFC 8785 JCS payload (matches ManaKit Rust verifier!).
    unsigned = {k: v for k, v in ap.items() if k != "signature_der_base64"}
    canonical_bytes = canonicalize_jcs(unsigned).encode("utf-8")
    sig_der = base64.b64decode(ap["signature_der_base64"], validate=True)
    sig_file = tmp_path / "sig.der"
    sig_file.write_bytes(sig_der)

    ossl = subprocess.run(
        [_openssl_bin(), "dgst", "-sha256", "-verify", str(pub_pem), "-signature", str(sig_file)],
        input=canonical_bytes,
        capture_output=True,
    )
    assert ossl.returncode == 0, (
        f"Independent OpenSSL verification failed: stdout={ossl.stdout!r}, stderr={ossl.stderr!r}"
    )


# ---------------------------------------------------------------------------
# 4. 1-byte tamper & cross-candidate / cross-action replay rejection
# ---------------------------------------------------------------------------


def test_verify_approval_receipt_rejects_every_1_byte_tamper_and_wrong_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)

    signer = LocalSoftwareTestSigner()
    other_signer = LocalSoftwareTestSigner()
    pub_pem = _resolve_pubkey_pem_path(signer, tmp_path / "s1")
    other_pub_pem = _resolve_pubkey_pem_path(other_signer, tmp_path / "s2")

    ev_sha = hashlib.sha256(b"ev-tamper-test").hexdigest()
    ap = sign_approval_receipt(
        signer,
        action="candidate.verify",
        project_slug="demo-proj",
        candidate_oid="a" * 40,
        public_evidence_sha256=ev_sha,
    )

    # 1. Flip 1 bit in DER signature bytes.
    sig_bytes = bytearray(base64.b64decode(ap["signature_der_base64"]))
    sig_bytes[len(sig_bytes) // 2] ^= 0x01
    tampered_sig = dict(ap, signature_der_base64=base64.b64encode(bytes(sig_bytes)).decode("ascii"))
    with pytest.raises(WorKernelError) as exc:
        verify_approval_receipt(tampered_sig, pub_pem)
    assert exc.value.code == "APPROVAL_SIGNATURE_INVALID"

    # 2. Tamper payload fields one by one (including spoofing signer_tier and adding unsigned fields).
    tamper_mutations: list[dict[str, Any]] = [
        dict(ap, project_slug="demo-prok"),
        dict(ap, candidate_oid="b" + "a" * 39),
        dict(ap, public_evidence_sha256=("0" if ev_sha[0] != "0" else "1") + ev_sha[1:]),
        dict(ap, action="compensate_intent"),
        dict(ap, signer_tier="macos_secure_enclave"),
        dict(ap, signature_alg="NONE"),
        dict(ap, signature_der_base64="not-valid-base64!!!"),
        dict(ap, signature_der_base64=""),
        {**ap, "injected_unsigned_field": True},
    ]
    for mutated in tamper_mutations:
        with pytest.raises(WorKernelError) as exc_mut:
            verify_approval_receipt(mutated, pub_pem)
        assert exc_mut.value.code == "APPROVAL_SIGNATURE_INVALID", (
            f"Expected APPROVAL_SIGNATURE_INVALID for mutation {mutated!r}, got {exc_mut.value.code}"
        )

    # 3. Valid signature verified against a different P-256 public key MUST fail.
    with pytest.raises(WorKernelError) as exc_key:
        verify_approval_receipt(ap, other_pub_pem)
    assert exc_key.value.code == "APPROVAL_SIGNATURE_INVALID"


def test_verify_approval_receipt_rejects_cross_candidate_evidence_and_action_replay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)

    signer = LocalSoftwareTestSigner()
    pub_pem = _resolve_pubkey_pem_path(signer, tmp_path)

    ev1 = hashlib.sha256(b"evidence-1").hexdigest()
    ev2 = hashlib.sha256(b"evidence-2").hexdigest()
    ap = sign_approval_receipt(
        signer,
        action="candidate.verify",
        project_slug="demo-proj",
        candidate_oid="1" * 40,
        public_evidence_sha256=ev1,
    )

    # Replay against a different candidate_oid.
    with pytest.raises(WorKernelError) as exc_cand:
        verify_approval_receipt(ap, pub_pem, expected_candidate_oid="2" * 40)
    assert exc_cand.value.code == "APPROVAL_BINDING_MISMATCH"

    # Replay against a different public_evidence_sha256.
    with pytest.raises(WorKernelError) as exc_ev:
        verify_approval_receipt(ap, pub_pem, expected_public_evidence_sha256=ev2)
    assert exc_ev.value.code == "APPROVAL_BINDING_MISMATCH"

    # Replay against a different action (e.g. using candidate.verify receipt for privacy_downgrade).
    with pytest.raises(WorKernelError) as exc_act:
        verify_approval_receipt(ap, pub_pem, expected_action="privacy_downgrade")
    assert exc_act.value.code == "APPROVAL_BINDING_MISMATCH"


@settings(max_examples=20, deadline=None)
@given(
    note=st.text(
        alphabet=st.characters(min_codepoint=32, max_codepoint=126),
        min_size=1,
        max_size=32,
    ),
    bit_pos=st.integers(min_value=0, max_value=255),
)
def test_property_any_signature_bit_flip_fails_approval_verification(
    note: str,
    bit_pos: int,
) -> None:
    with tempfile.TemporaryDirectory(prefix="wk_hyp_ap_") as td:
        root = Path(td)
        signer = LocalSoftwareTestSigner()
        pub_pem = _resolve_pubkey_pem_path(signer, root)
        ap = sign_approval_receipt(
            signer,
            action="candidate.verify",
            project_slug="prop-proj",
            candidate_oid="f" * 40,
            public_evidence_sha256=hashlib.sha256(note.encode("utf-8")).hexdigest(),
            extra_fields={"note": note},
        )
        raw_sig = bytearray(base64.b64decode(ap["signature_der_base64"]))
        byte_idx = (bit_pos // 8) % len(raw_sig)
        bit_mask = 1 << (bit_pos % 8)
        raw_sig[byte_idx] ^= bit_mask
        corrupted = copy.deepcopy(ap)
        corrupted["signature_der_base64"] = base64.b64encode(bytes(raw_sig)).decode("ascii")

        with pytest.raises(WorKernelError) as exc:
            verify_approval_receipt(corrupted, pub_pem)
        assert exc.value.code == "APPROVAL_SIGNATURE_INVALID"


# ---------------------------------------------------------------------------
# 5. Separation of immutable EV-pub-*.json and AP-*.json on disk
# ---------------------------------------------------------------------------


def test_publishing_approval_receipt_never_mutates_ev_pub_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)

    vault_root = tmp_path / "vault"
    vault_root.mkdir()
    ledger = VaultLedger(vault_root, "sep-proj", privacy_tier="cloud-ok")

    ev_payload = {
        "project_slug": "sep-proj",
        "candidate_oid": "e" * 40,
        "artifact_sha256": "9" * 64,
        "box2a_verdict": "PASS",
        "box2b_verdict": "PASS",
    }
    ev_path = ledger.publish_public_evidence(ev_payload)
    assert ev_path.is_file()
    assert ev_path.parent.name == "evidence"
    assert ev_path.name.startswith("EV-pub-") and ev_path.name.endswith(".json")

    ev_bytes_before = ev_path.read_bytes()
    ev_stat_before = ev_path.stat()
    ev_disk_sha256 = hashlib.sha256(ev_bytes_before).hexdigest()

    signer = LocalSoftwareTestSigner()
    pub_pem = _resolve_pubkey_pem_path(signer, tmp_path)
    ap_obj = sign_approval_receipt(
        signer,
        action="candidate.verify",
        project_slug="sep-proj",
        candidate_oid="e" * 40,
        public_evidence_sha256=ev_disk_sha256,
    )
    ap_path = ledger.publish_approval(ap_obj)
    assert ap_path.is_file()
    assert ap_path.parent.name == "approvals"
    assert ap_path.name.startswith("AP-") and ap_path.name.endswith(".json")
    assert ap_path != ev_path

    # EV-pub-*.json MUST remain byte-for-byte identical with unchanged inode & mtime_ns.
    assert ev_path.read_bytes() == ev_bytes_before
    ev_stat_after = ev_path.stat()
    assert ev_stat_after.st_ino == ev_stat_before.st_ino
    assert ev_stat_after.st_mtime_ns == ev_stat_before.st_mtime_ns

    # Published AP-*.json verifies cleanly offline against the public key.
    disk_ap = json.loads(ap_path.read_text(encoding="utf-8"))
    verify_approval_receipt(
        disk_ap,
        pub_pem,
        expected_candidate_oid="e" * 40,
        expected_public_evidence_sha256=ev_disk_sha256,
        expected_action="candidate.verify",
    )
