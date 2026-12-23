"""Red-team, concurrency & property tests for M2 JCS, RENAME_EXCL Vault ledger, manakit interop, and lease fencing.

Covers:
- WK-VAULT-002 (RFC 8785 JCS): UTF-16 code-unit key sorting (surrogate pairs vs U+FB33),
  ECMAScript shortest float serialization (-0.0 -> "0", 1e20 vs 1e21, 1e-6 vs 1e-7),
  NaN/Inf rejection, string escaping, and Hypothesis property tests (insertion-order
  invariance, idempotence, UTF-16 key order, jcs_sha256 binding).
- WK-VAULT-002 / WK-M0-003 (Atomic Publish): check_mount_atomic_support APFS pass and
  fail-closed rejection when neither renameatx_np(RENAME_EXCL) nor link()+unlink() is
  supported; atomic_publish_exclusive idempotent JCS match vs VAULT_IMMUTABLE_CONFLICT,
  and 24-thread concurrent collision test (strictly 1 winner, 23 conflicts, 0 clobber).
- WK-VAULT-002 / WK-VAULT-003 (VaultLedger & Lazy LOCAL_ONLY): resolve_project_vault_root
  PRIVACY_TIER_CONFLICT, cloud-ok zero-creation of local_private_vault_path, LOCAL_ONLY
  rejection of cloud-sync and overlapping Vault paths, lazy on-demand creation, 0 bytes
  written to cloud_vault_path; verify_local_integrity CORRUPT_HASH_MISMATCH &
  MISSING_PUBLIC_EVIDENCE & CURRENT.md conflict resilience; render_current_md archiving
  and strict validation via Vault v2 manakit vault check --strict &
  --verify-approvals interoperability; 3-hop .coco-context export isolation.
- WK-VAULT-003 (RemoteLeaseFencer): Dual-machine lease_epoch race (FENCED_LOST_OWNERSHIP
  with zero auto-refetch/overwrite), UNKNOWN logical_action_key lock blocking retries
  even under a brand-new op_id (INTENT_UNKNOWN_LOCKED), reconcile_intent exact error
  classification (ZERO_MATCH_UNKNOWN, MULTI_MATCH_CONFLICT, PAYLOAD_MISMATCH_CONFLICT)
  and completed-intents durability before intents deletion, plus signed approval gates
  for compensate_intent and LOCAL_ONLY -> cloud-ok privacy_downgrade.
"""

from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import os
import random
import stat
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings, strategies as st

from workernel.cleanroom.feedback import mint_public_evidence
from workernel.errors import WorKernelError
from workernel.fence.enclave import LocalSoftwareTestSigner, sign_approval_receipt
from workernel.vault.atomic_publish import atomic_publish_exclusive, check_mount_atomic_support
from workernel.vault.fencing import RemoteLeaseFencer
from workernel.vault.jcs import canonicalize_jcs, jcs_sha256
from workernel.vault.ledger import VaultLedger, resolve_project_vault_root


DIR_INBOX = "00 - 📪 Inbox"
DIR_GLOBAL = "10 - 🧠 Global"
DIR_PROJECTS = "20 - 🚀 Projects"
DIR_ARCHIVE = "90 - 📦 Archive"
DIR_ATTACHMENTS = "99 - 📎 Attachments"

COCO_ROOT = Path(__file__).resolve().parents[2]
if COCO_ROOT.name == ".worktrees":
    COCO_ROOT = COCO_ROOT.parent
MANAKIT_RELEASE_BIN = COCO_ROOT / "ManaKit/target/release/manakit"


# ---------------------------------------------------------------------------
# Hermetic environment, Git, signer, and vault helpers
# ---------------------------------------------------------------------------


def _isolate_env(monkeypatch: pytest.MonkeyPatch, root: Path) -> tuple[Path, Path]:
    fake_home = root / "fake_home"
    fake_home.mkdir(exist_ok=True)
    coco_home = root / "coco_home"
    coco_home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("COCO_HOME", str(coco_home))
    return fake_home, coco_home


def _clean_git_env() -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": "WorKernel M2 Test",
        "GIT_AUTHOR_EMAIL": "m2-test@workernel.local",
        "GIT_COMMITTER_NAME": "WorKernel M2 Test",
        "GIT_COMMITTER_EMAIL": "m2-test@workernel.local",
    }


def _git(repo_dir: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo_dir,
        env=_clean_git_env(),
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _git_ref_oid(bare_repo: Path, ref_name: str) -> str | None:
    proc = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", ref_name],
        cwd=bare_repo,
        env=_clean_git_env(),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def _resolve_pubkey_pem_path(signer: Any, target_dir: Path) -> Path:
    target_dir.mkdir(parents=True, exist_ok=True)
    for attr in ("pubkey_pem_path", "public_key_pem_path", "pubkey_path"):
        val = getattr(signer, attr, None)
        if val is not None and Path(val).is_file():
            return Path(val)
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
    raise AssertionError(f"Could not extract pubkey PEM from {signer!r}")


def _resolve_manakit_vault_bin() -> Path | None:
    candidates: list[Path] = []
    env_bin = os.environ.get("MANAKIT_BIN")
    if env_bin:
        candidates.append(Path(env_bin))
    candidates.extend(
        [
            MANAKIT_RELEASE_BIN,
            COCO_ROOT / ".worktrees/manakit-m2-dual-mode-vault/target/release/manakit",
            COCO_ROOT / ".worktrees/manakit-m2-dual-mode-vault/target/debug/manakit",
        ]
    )
    for candidate in candidates:
        if not candidate.is_file():
            continue
        probe = subprocess.run(
            [str(candidate), "vault", "--help"],
            capture_output=True,
            text=True,
        )
        combined = (probe.stdout + probe.stderr).lower()
        if probe.returncode == 0 and "reserved for a future milestone" not in combined:
            return candidate
    return None


def _seed_minimal_dual_mode_vault(
    vault_root: Path,
    project_slug: str,
    *,
    privacy_tier: str = "cloud-ok",
) -> Path:
    """Create a self-contained 00~99 vault layout passing strict checks with 0 errors/0 warnings."""
    files: dict[str, str] = {
        "AGENTS.md": "# Vault Root Protocol\n\n- [[10 - 🧠 Global/README]]\n",
        "Dashboard.md": (
            "# Dashboard\n\n"
            f"- [[{DIR_GLOBAL}/README]]\n"
            f"- [[{DIR_PROJECTS}/{project_slug}/README]]\n"
        ),
        f"{DIR_GLOBAL}/README.md": (
            "---\n"
            "summary: Global knowledge map of content.\n"
            "---\n\n# Global Index\n\n- [[stack/macos]]\n"
        ),
        f"{DIR_GLOBAL}/stack/macos.md": (
            "---\n"
            "summary: macOS engineering notes.\n"
            "read_when:\n"
            "  - Working on macOS\n"
            "---\n\n# macOS Stack\n\nGLOBAL_STACK_CANARY.\n"
        ),
        f"{DIR_PROJECTS}/{project_slug}/README.md": (
            "---\n"
            f"summary: Project hub and knowledge map for {project_slug}.\n"
            f"privacy_tier: {privacy_tier}\n"
            "code_path: ~/Documents/CoCo/Codesktop/sample\nstatus: active\n"
            "---\n\n"
            f"# {project_slug}\n\n"
            "- [[pitfalls/README]]\n"
            "- [[adr/ADR-001]]\n"
            "- [[handoffs/CURRENT]]\n"
        ),
        f"{DIR_PROJECTS}/{project_slug}/pitfalls/README.md": (
            "---\n"
            f"summary: Pitfalls map for {project_slug}.\n"
            "read_when:\n"
            "  - Reading project pitfalls\n"
            "---\n\n# Pitfalls\n\n- [[macos-seatbelt]]\n"
        ),
        f"{DIR_PROJECTS}/{project_slug}/pitfalls/macos-seatbelt.md": (
            "---\nsummary: macOS sandbox pitfalls.\nread_when:\n  - Testing sandbox\n---\nPITFALL_CANARY\n"
        ),
        f"{DIR_PROJECTS}/{project_slug}/adr/ADR-001.md": (
            "---\n"
            f"summary: Core module decision for {project_slug}.\n"
            "read_when:\n"
            "  - Implementing or verifying core contracts\n"
            "status: accepted\n"
            "---\n\n# Core Decision\n\n- Deterministic output.\n"
        ),
    }
    for rel, content in files.items():
        target = vault_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    (vault_root / DIR_INBOX / "quick-captures").mkdir(parents=True, exist_ok=True)
    for folder in (DIR_INBOX + "/proposals", DIR_ARCHIVE, DIR_ATTACHMENTS,
                   f"{DIR_PROJECTS}/{project_slug}/inbox", f"{DIR_PROJECTS}/{project_slug}/pitfalls",
                   f"{DIR_PROJECTS}/{project_slug}/adr"):
        (vault_root / folder).mkdir(parents=True, exist_ok=True)
    (vault_root / DIR_PROJECTS / project_slug / "handoffs" / "archive").mkdir(
        parents=True, exist_ok=True
    )
    return vault_root


def _sample_checkpoint(
    project_slug: str,
    checkpoint_id: str,
    *,
    privacy_tier: str = "cloud-ok",
    git_commit: str = "a" * 40,
    status: str = "complete",
) -> dict[str, Any]:
    return {
        "checkpoint_id": checkpoint_id,
        "project": project_slug,
        "project_slug": project_slug,
        "privacy_tier": privacy_tier,
        "mode": "workernel_managed",
        "last_device": "macbook-test-01",
        "last_harness": "workernel",
        "updated": "2026-12-21T18:30:00Z",
        "git_branch": "feat/m2-cleanroom-approvals-vault",
        "git_commit": git_commit,
        "status": status,
        "summary": f"Checkpoint {checkpoint_id} recorded.",
    }


def _seed_remote_and_two_machines(root: Path) -> tuple[Path, Path, Path]:
    remote_git = root / "remote.git"
    remote_git.mkdir()
    _git(remote_git, "init", "--bare")

    # Empty local remotes suffice for blob refs; no git commit is needed.
    machine_a = root / "machine_a"
    machine_b = root / "machine_b"
    _git(root, "clone", str(remote_git), str(machine_a))
    _git(root, "clone", str(remote_git), str(machine_b))
    return remote_git, machine_a, machine_b


# ---------------------------------------------------------------------------
# 1. WK-VAULT-002: Strict RFC 8785 JCS vectors & Hypothesis property tests
# ---------------------------------------------------------------------------


def test_jcs_rfc8785_utf16_key_order_numbers_and_escaping_vectors() -> None:
    # RFC 8785 §3.2.3 UTF-16 code-unit sort trap:
    # U+1F600 ("😀") encodes to UTF-16 surrogate pair 0xD83D 0xDE00, which MUST sort
    # BEFORE U+FB33 ("\ufb33", 0xFB33), opposite of Python's default UTF-32 codepoint sort!
    rfc_keys = {
        "\ufb33": "hebrew",
        "😀": "emoji",
        "€": "euro",
        "1": "one",
        "\r": "cr",
        "a": "a",
        "\u0080": "u80",
    }
    canon = canonicalize_jcs(rfc_keys)
    expected = (
        r'{"\r":"cr","1":"one","a":"a","'
        + "\u0080"
        + '":"u80","€":"euro","😀":"emoji","\ufb33":"hebrew"}'
    )
    assert canon == expected

    # RFC 8785 §3.2.2.3 ECMAScript number formatting boundary vectors.
    assert canonicalize_jcs(-0.0) == "0"
    assert canonicalize_jcs(0.0) == "0"
    assert canonicalize_jcs(1.0) == "1"
    assert canonicalize_jcs(1e20) == "100000000000000000000"
    assert canonicalize_jcs(1e21) == "1e+21"
    assert canonicalize_jcs(1e-6) == "0.000001"
    assert canonicalize_jcs(1e-7) == "1e-7"
    assert canonicalize_jcs(333333333.33333329) == "333333333.3333333"
    assert canonicalize_jcs(1e-27) == "1e-27"

    # String escaping: control chars escaped, '/' NOT escaped, raw UTF-8 preserved.
    assert canonicalize_jcs("a/b\b\f\n\r\t\x00\x1f\"\\中") == r'"a/b\b\f\n\r\t\u0000\u001f\"\\中"'

    # Non-finite floats MUST be rejected.
    for bad_float in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises((WorKernelError, ValueError)):
            canonicalize_jcs(bad_float)

    # Exact SHA-256 digest matches UTF-8 bytes of canonicalize_jcs.
    assert jcs_sha256(rfc_keys) == hashlib.sha256(canon.encode("utf-8")).hexdigest()


def _shuffle_dict_orders(value: Any, rng: random.Random) -> Any:
    if isinstance(value, dict):
        items = list(value.items())
        rng.shuffle(items)
        return {k: _shuffle_dict_orders(v, rng) for k, v in items}
    if isinstance(value, list):
        return [_shuffle_dict_orders(v, rng) for v in value]
    return value


_JCS_KEY_CHARS = st.sampled_from(
    ["a", "b", "Z", "0", "_", "\r", "\t", "€", "中", "😀", "\ufb33", "\U0001f680"]
)
_JCS_KEYS = st.text(alphabet=_JCS_KEY_CHARS, min_size=0, max_size=5)
_JCS_SCALARS = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-(2**53) + 1, max_value=(2**53) - 1),
    st.floats(allow_nan=False, allow_infinity=False, width=64),
    st.text(
        alphabet=st.characters(blacklist_categories=("Cs",)),
        min_size=0,
        max_size=12,
    ),
)
_JCS_VALUES = st.recursive(
    _JCS_SCALARS,
    lambda children: st.one_of(
        st.lists(children, max_size=4),
        st.dictionaries(_JCS_KEYS, children, max_size=5),
    ),
    max_leaves=15,
)


@settings(max_examples=80, deadline=None)
@given(value=_JCS_VALUES, seed=st.integers(min_value=0, max_value=10_000))
def test_property_jcs_determinism_idempotence_and_utf16_order(value: Any, seed: int) -> None:
    c1 = canonicalize_jcs(value)
    shuffled = _shuffle_dict_orders(value, random.Random(seed))
    c2 = canonicalize_jcs(shuffled)

    # 1. Insertion-order invariance.
    assert c1 == c2
    assert jcs_sha256(value) == jcs_sha256(shuffled)
    assert jcs_sha256(value) == hashlib.sha256(c1.encode("utf-8")).hexdigest()

    # 2. Valid JSON and idempotence under json.loads -> canonicalize_jcs.
    parsed = json.loads(c1)
    assert canonicalize_jcs(parsed) == c1

    # 3. Every object's keys appear strictly in UTF-16BE code-unit order.
    def _check_utf16_order(obj: Any) -> None:
        if isinstance(obj, dict):
            keys = list(obj.keys())
            assert keys == sorted(keys, key=lambda s: s.encode("utf-16-be"))
            for v in obj.values():
                _check_utf16_order(v)
        elif isinstance(obj, list):
            for item in obj:
                _check_utf16_order(item)

    _check_utf16_order(parsed)


# ---------------------------------------------------------------------------
# 2. WK-VAULT-002 / WK-M0-003: Atomic RENAME_EXCL publish & 24-thread race
# ---------------------------------------------------------------------------


def test_check_mount_atomic_support_apfs_and_fail_closed_unsupported_mount(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)

    res = check_mount_atomic_support(tmp_path)
    assert isinstance(res, dict)

    # Simulate a mount where BOTH renameatx_np(RENAME_EXCL) / renamex_np AND os.link()
    # return ENOTSUP (like msdos FAT16 per WK-M0-003) -> MUST fail closed!
    real_cdll = ctypes.CDLL

    class _FakeEnotsupCFunc:
        def __init__(self) -> None:
            self.argtypes: Any = None
            self.restype: Any = None

        def __call__(self, *args: Any) -> int:
            ctypes.set_errno(errno.ENOTSUP)
            return -1

    class _NoRenameExclLib:
        def __init__(self, inner: Any) -> None:
            self._inner = inner
            self._fake = _FakeEnotsupCFunc()

        def __getattr__(self, name: str) -> Any:
            if name in ("renamex_np", "renameatx_np"):
                return self._fake
            return getattr(self._inner, name)

    def _enotsup_link(src: Any, dst: Any, **kwargs: Any) -> None:
        raise OSError(errno.ENOTSUP, "Operation not supported")

    monkeypatch.setattr(os, "link", _enotsup_link)
    monkeypatch.setattr(ctypes, "CDLL", lambda name, *a, **kw: _NoRenameExclLib(real_cdll(name, *a, **kw)))

    # Also patch module-level cached libc or ctypes function pointers if present on atomic_publish.
    import workernel.vault.atomic_publish as ap_mod

    for attr_name in dir(ap_mod):
        val = getattr(ap_mod, attr_name, None)
        if "libc" in attr_name.lower() and isinstance(val, ctypes.CDLL):
            monkeypatch.setattr(ap_mod, attr_name, _NoRenameExclLib(val))
        elif attr_name.startswith("_") and isinstance(val, ctypes._CFuncPtr):
            monkeypatch.setattr(ap_mod, attr_name, _FakeEnotsupCFunc())

    probe_dir = tmp_path / "unsupported_mount"
    probe_dir.mkdir()
    with pytest.raises(WorKernelError):
        check_mount_atomic_support(probe_dir)


def test_atomic_publish_exclusive_idempotent_jcs_match_and_conflict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)

    # 1. Machine JSON: identical JCS content returns idempotent_match; different content -> VAULT_IMMUTABLE_CONFLICT.
    target_json = tmp_path / "EV-pub-sample.json"
    b1 = b'{"b": 2, "a": 1}'
    r1 = atomic_publish_exclusive(target_json, b1, is_machine_json=True)
    assert isinstance(r1, dict)
    assert target_json.is_file()
    assert not list(tmp_path.glob(".tmp-*")), "No leftover .tmp-* files allowed"

    # Logically identical JSON with reordered keys and compact spacing -> idempotent_match.
    b1_equiv = b'{"a":1,"b":2}'
    r2 = atomic_publish_exclusive(target_json, b1_equiv, is_machine_json=True)
    assert r2.get("status") == "idempotent_match"

    # Conflicting JSON content -> VAULT_IMMUTABLE_CONFLICT and original bytes preserved.
    before_bytes = target_json.read_bytes()
    with pytest.raises(WorKernelError) as exc_conf:
        atomic_publish_exclusive(target_json, b'{"a":1,"b":999}', is_machine_json=True)
    assert exc_conf.value.code == "VAULT_IMMUTABLE_CONFLICT"
    assert target_json.read_bytes() == before_bytes
    assert not list(tmp_path.glob(".tmp-*"))

    # 2. Non-machine file (e.g. proposal markdown): second publish at same path -> VAULT_IMMUTABLE_CONFLICT.
    proposal = tmp_path / "proposal-001.md"
    atomic_publish_exclusive(proposal, b"# Proposal v1\n", is_machine_json=False)
    with pytest.raises(WorKernelError) as exc_md:
        atomic_publish_exclusive(proposal, b"# Proposal v2\n", is_machine_json=False)
    assert exc_md.value.code == "VAULT_IMMUTABLE_CONFLICT"
    assert proposal.read_bytes() == b"# Proposal v1\n"


def test_atomic_publish_exclusive_24_thread_concurrent_race_zero_clobber(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)

    n_threads = 24
    target = tmp_path / "CP-race.json"
    barrier = threading.Barrier(n_threads)
    results: list[tuple[int, str]] = []
    lock = threading.Lock()

    def worker(idx: int) -> None:
        payload = canonicalize_jcs({"winner": idx, "seq": idx}).encode("utf-8")
        barrier.wait()
        try:
            atomic_publish_exclusive(target, payload, is_machine_json=True)
            outcome = "WIN"
        except WorKernelError as err:
            outcome = err.code
        with lock:
            results.append((idx, outcome))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15.0)

    winners = [idx for idx, code in results if code == "WIN"]
    conflicts = [idx for idx, code in results if code == "VAULT_IMMUTABLE_CONFLICT"]

    assert len(winners) == 1, f"Expected strictly 1 atomic winner, got {results}"
    assert len(conflicts) == n_threads - 1, f"Expected {n_threads - 1} conflicts, got {results}"
    on_disk = json.loads(target.read_text(encoding="utf-8"))
    assert on_disk["winner"] == winners[0]
    assert not list(tmp_path.glob(".tmp-*"))


# ---------------------------------------------------------------------------
# 3. WK-VAULT-002 / WK-VAULT-003: Lazy LOCAL_ONLY routing, VaultLedger & manakit interop
# ---------------------------------------------------------------------------


def test_resolve_project_vault_root_lazy_local_only_and_privacy_conflict_gates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home, coco_home = _isolate_env(monkeypatch, tmp_path)
    cloud_vault = tmp_path / "cloud_vault"
    cloud_vault.mkdir()
    lazy_private = fake_home / "Documents" / "CoCo" / "Vault"

    # 1. cloud-ok MUST return cloud_vault and NEVER pre-create local_private_vault_path!
    resolved_cloud = resolve_project_vault_root(
        "cloud-ok",
        cloud_vault_path=cloud_vault,
        coco_home=coco_home,
        local_private_vault_path=lazy_private,
        repo_privacy_tier="cloud-ok",
        vault_privacy_tier="cloud-ok",
    )
    assert Path(resolved_cloud).resolve() == cloud_vault.resolve()
    assert not lazy_private.exists(), "cloud-ok MUST NOT create local_private_vault_path"

    # 2. PRIVACY_TIER_CONFLICT between repo_privacy_tier and vault_privacy_tier.
    for repo_t, vault_t in (("LOCAL_ONLY", "cloud-ok"), ("cloud-ok", "LOCAL_ONLY")):
        with pytest.raises(WorKernelError) as exc_conf:
            resolve_project_vault_root(
                repo_t,
                cloud_vault_path=cloud_vault,
                coco_home=coco_home,
                local_private_vault_path=lazy_private,
                repo_privacy_tier=repo_t,
                vault_privacy_tier=vault_t,
            )
        assert exc_conf.value.code == "PRIVACY_TIER_CONFLICT"

    # 3. LOCAL_ONLY rejects cloud-sync and overlapping Vault paths.
    forbidden_private_paths = [
        tmp_path / "Google Drive" / "PrivateVault",
        tmp_path / "Library" / "CloudStorage" / "GoogleDrive-me" / "Vault",
        tmp_path / "iCloud Drive" / "Vault",
        tmp_path / "Dropbox" / "Vault",
        cloud_vault,
    ]
    for bad_path in forbidden_private_paths:
        with pytest.raises(WorKernelError):
            resolve_project_vault_root(
                "LOCAL_ONLY",
                cloud_vault_path=cloud_vault,
                coco_home=coco_home,
                local_private_vault_path=bad_path,
            )
        assert not lazy_private.exists()

    # 4. LOCAL_ONLY lazily creates local_private_vault_path on demand and writes 0 bytes to cloud_vault.
    assert not lazy_private.exists()
    resolved_priv = resolve_project_vault_root(
        "LOCAL_ONLY",
        cloud_vault_path=cloud_vault,
        coco_home=coco_home,
        local_private_vault_path=lazy_private,
        repo_privacy_tier="LOCAL_ONLY",
        vault_privacy_tier="LOCAL_ONLY",
    )
    assert Path(resolved_priv).resolve() == lazy_private.resolve()
    assert lazy_private.is_dir()

    # Publishing a LOCAL_ONLY project writes ONLY under lazy_private and 0 bytes under cloud_vault.
    ledger = VaultLedger(
        resolved_priv,
        "secret-proj",
        privacy_tier="LOCAL_ONLY",
        cloud_vault_path=cloud_vault,
    )
    ev_path = ledger.publish_public_evidence(
        {
            "project_slug": "secret-proj",
            "candidate_oid": "1" * 40,
            "artifact_sha256": "2" * 64,
            "box2a_verdict": "PASS",
        }
    )
    cp_path = ledger.publish_checkpoint(
        _sample_checkpoint("secret-proj", "CP-0001-priv", privacy_tier="LOCAL_ONLY")
    )
    cur_path = ledger.render_current_md(
        _sample_checkpoint("secret-proj", "CP-0001-priv", privacy_tier="LOCAL_ONLY")
    )
    assert ev_path.is_file() and cp_path.is_file() and cur_path.is_file()
    assert list(cloud_vault.rglob("*")) == [], "LOCAL_ONLY project MUST write 0 bytes to cloud_vault_path"

    # Attempting to point a LOCAL_ONLY VaultLedger directly at cloud_vault MUST fail closed!
    with pytest.raises(WorKernelError):
        VaultLedger(
            cloud_vault,
            "secret-proj",
            privacy_tier="LOCAL_ONLY",
            cloud_vault_path=cloud_vault,
        )


def test_vault_ledger_integrity_tamper_missing_ev_pub_and_current_md_conflict_resilience(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)

    vault_root = _seed_minimal_dual_mode_vault(tmp_path / "vault", "int-proj")
    ledger = VaultLedger(vault_root, "int-proj", privacy_tier="cloud-ok")

    ev_path = ledger.publish_public_evidence(
        {
            "project_slug": "int-proj",
            "candidate_oid": "a" * 40,
            "artifact_sha256": "b" * 64,
            "box2a_verdict": "PASS",
        }
    )
    ev_sha = hashlib.sha256(ev_path.read_bytes()).hexdigest()

    # Publishing an approval referencing a NON-EXISTENT EV-pub MUST be rejected!
    signer = LocalSoftwareTestSigner()
    bad_ap = sign_approval_receipt(
        signer,
        action="candidate.verify",
        project_slug="int-proj",
        candidate_oid="a" * 40,
        public_evidence_sha256="0" * 64,
    )
    with pytest.raises(WorKernelError):
        ledger.publish_approval(bad_ap)

    # Publishing a valid approval referencing the real EV-pub succeeds.
    good_ap = sign_approval_receipt(
        signer,
        action="candidate.verify",
        project_slug="int-proj",
        candidate_oid="a" * 40,
        public_evidence_sha256=ev_sha,
    )
    ap_path = ledger.publish_approval(good_ap)
    ap_sha = hashlib.sha256(ap_path.read_bytes()).hexdigest()

    cp = _sample_checkpoint("int-proj", "CP-0001-int")
    cp_path = ledger.publish_checkpoint(cp)
    cp_sha = hashlib.sha256(cp_path.read_bytes()).hexdigest()
    cur_path = ledger.render_current_md(cp)

    expected_hashes = {
        str(ev_path.relative_to(vault_root / DIR_PROJECTS / "int-proj")): ev_sha,
        str(ap_path.relative_to(vault_root / DIR_PROJECTS / "int-proj")): ap_sha,
        str(cp_path.relative_to(vault_root / DIR_PROJECTS / "int-proj")): cp_sha,
    }
    ok = ledger.verify_local_integrity(expected_hashes)
    assert isinstance(ok, dict)

    # Corrupting mutable CURRENT.md with cloud/git conflict markers MUST NOT break machine recovery!
    cur_path.write_text("<<<<<<< conflict\nBROKEN\n=======\nOTHER\n>>>>>>>\n", encoding="utf-8")
    ledger.verify_local_integrity(expected_hashes)

    # Tampering 1 byte of CP-*.json (simulating rogue cloud sync overwrite) -> CORRUPT_HASH_MISMATCH!
    cp_orig = cp_path.read_bytes()
    cp_path.write_bytes(cp_orig + b" ")
    with pytest.raises(WorKernelError) as exc_tamper:
        ledger.verify_local_integrity(expected_hashes)
    assert exc_tamper.value.code == "CORRUPT_HASH_MISMATCH"
    cp_path.write_bytes(cp_orig)

    # Missing EV-pub-*.json -> MISSING_PUBLIC_EVIDENCE!
    ev_path.unlink()
    with pytest.raises(WorKernelError) as exc_missing:
        ledger.verify_local_integrity(expected_hashes)
    assert exc_missing.value.code == "MISSING_PUBLIC_EVIDENCE"


def test_render_current_md_archives_previous_and_passes_strict_vault_check(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)

    vault_root = _seed_minimal_dual_mode_vault(tmp_path / "vault_strict", "strict-proj")
    ledger = VaultLedger(vault_root, "strict-proj", privacy_tier="cloud-ok")

    cp1 = _sample_checkpoint("strict-proj", "CP-0001-a1", git_commit="1" * 40, status="in_progress")
    cp2 = _sample_checkpoint("strict-proj", "CP-0002-b2", git_commit="2" * 40, status="complete")

    cur1 = ledger.render_current_md(cp1, archive_previous=True)
    assert cur1.is_file()
    first_content = cur1.read_text(encoding="utf-8")

    cur2 = ledger.render_current_md(cp2, archive_previous=True)
    assert cur2 == cur1
    second_content = cur2.read_text(encoding="utf-8")
    assert second_content != first_content

    archive_dir = vault_root / DIR_PROJECTS / "strict-proj" / "handoffs" / "archive"
    archived_files = list(archive_dir.glob("*.md"))
    assert len(archived_files) == 1, f"Expected 1 archived handoff, found {archived_files}"
    assert archived_files[0].read_text(encoding="utf-8") == first_content

    # Validate frontmatter essentials locally (runs everywhere including CI).
    lines = second_content.splitlines()
    assert lines[0] == "---"
    fm_end = lines.index("---", 1)
    assert fm_end + 1 <= 20, "CURRENT.md frontmatter exceeds 20-line safe preview budget"
    assert len(lines) <= 200, "CURRENT.md exceeds 200-line soft budget"
    fm_text = "\n".join(lines[1:fm_end])
    for req_key in (
        "project:",
        "privacy_tier:",
        "last_device:",
        "last_harness:",
        "updated:",
        "git_branch:",
        "git_commit:",
        "status:",
    ):
        assert req_key in fm_text, f"Missing required frontmatter key {req_key} in CURRENT.md"

    # The current ManaKit validator is the Vault v2 layout authority.
    manakit_bin = _resolve_manakit_vault_bin()
    if manakit_bin is not None:
        proc_mk = subprocess.run(
            [str(manakit_bin), "vault", "check", "--root", str(vault_root), "--strict"],
            capture_output=True,
            text=True,
        )
        assert proc_mk.returncode == 0, (
            f"manakit vault check --strict failed:\n{proc_mk.stdout}\n{proc_mk.stderr}"
        )


def test_manakit_vault_check_strict_and_verify_approvals_interop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cross-repo interop: WorKernel EV-pub + ECDSA P-256 AP verified by ManaKit Rust CLI."""
    manakit_bin = _resolve_manakit_vault_bin()
    if manakit_bin is None:
        pytest.skip("Vault-capable manakit binary not yet built on this host")

    _isolate_env(monkeypatch, tmp_path)

    vault_root = _seed_minimal_dual_mode_vault(tmp_path / "vault_interop", "interop-proj")
    ledger = VaultLedger(vault_root, "interop-proj", privacy_tier="cloud-ok")

    box2a = {
        "verdict": "PASS",
        "evidence_type": "OUT_OF_PROCESS_ORACLE_EVIDENCE",
        "artifact_sha256": "5" * 64,
        "violations": [],
        "restricted_evidence": {"raw_stdout": "HOLDOUT_INTERNAL_NEVER_IN_EV_PUB"},
    }
    box2b = {
        "verdict": "PASS",
        "evidence_type": "EXECUTABLE_TEST_SUITE_EVIDENCE",
        "artifact_sha256": "5" * 64,
        "returncode": 0,
    }
    ev_obj = mint_public_evidence("interop-proj", "6" * 40, "5" * 64, box2a, box2b)
    ev_path = ledger.publish_public_evidence(ev_obj)
    ev_disk_sha = ev_obj["public_evidence_sha256"]
    assert hashlib.sha256(ev_path.read_bytes()).hexdigest() == ev_disk_sha

    signer = LocalSoftwareTestSigner()
    pub_pem = _resolve_pubkey_pem_path(signer, tmp_path / "keys")
    ap_obj = sign_approval_receipt(
        signer,
        action="candidate.verify",
        project_slug="interop-proj",
        candidate_oid="6" * 40,
        public_evidence_sha256=ev_disk_sha,
    )
    ap_path = ledger.publish_approval(ap_obj)
    cp = _sample_checkpoint("interop-proj", "CP-0001-interop", git_commit="6" * 40)
    ledger.publish_checkpoint(cp)
    ledger.render_current_md(cp)

    # 1. Valid vault + valid ECDSA P-256 approval MUST pass manakit vault check --strict --verify-approvals.
    proc_ok = subprocess.run(
        [
            str(manakit_bin),
            "vault",
            "check",
            "--root",
            str(vault_root),
            "--strict",
            "--verify-approvals",
            "--pubkey",
            str(pub_pem),
        ],
        capture_output=True,
        text=True,
    )
    assert proc_ok.returncode == 0, (
        f"manakit --verify-approvals failed on valid receipt:\n{proc_ok.stdout}\n{proc_ok.stderr}"
    )

    # 2. Tampering 1 byte of AP-*.json MUST cause manakit --verify-approvals to FAIL!
    ap_orig = ap_path.read_bytes()
    tampered_ap = json.loads(ap_orig.decode("utf-8"))
    tampered_ap["project_slug"] = "interop-prok"
    ap_path.write_text(canonicalize_jcs(tampered_ap), encoding="utf-8")
    proc_bad_ap = subprocess.run(
        [
            str(manakit_bin),
            "vault",
            "check",
            "--root",
            str(vault_root),
            "--strict",
            "--verify-approvals",
            "--pubkey",
            str(pub_pem),
        ],
        capture_output=True,
        text=True,
    )
    assert proc_bad_ap.returncode != 0, "manakit MUST fail on 1-byte tampered AP-*.json"
    ap_path.write_bytes(ap_orig)

    # 3. Tampering 1 byte of EV-pub-*.json MUST cause manakit --verify-approvals to FAIL!
    ev_orig = ev_path.read_bytes()
    ev_path.write_bytes(ev_orig + b" ")
    proc_bad_ev = subprocess.run(
        [
            str(manakit_bin),
            "vault",
            "check",
            "--root",
            str(vault_root),
            "--strict",
            "--verify-approvals",
            "--pubkey",
            str(pub_pem),
        ],
        capture_output=True,
        text=True,
    )
    assert proc_bad_ev.returncode != 0, "manakit MUST fail on tampered EV-pub-*.json"


@pytest.mark.parametrize("tier", ["cloud-ok", "LOCAL_ONLY"])
def test_export_coco_context_projects_readonly_3hop_bundle_without_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tier,
) -> None:
    _isolate_env(monkeypatch, tmp_path)

    vault_root = _seed_minimal_dual_mode_vault(tmp_path / "vault_ctx", "ctx-proj", privacy_tier=tier)
    # Plant forbidden areas that MUST NEVER enter .coco-context/.
    (vault_root / DIR_INBOX / "quick-captures" / "diary.md").write_text(
        "QUICK_CAPTURE_SECRET_CANARY\n", encoding="utf-8"
    )
    obsidian_dir = vault_root / ".obsidian"
    obsidian_dir.mkdir()
    (obsidian_dir / "workspace.json").write_text('{"secret":"OBSIDIAN_PRIVATE_CANARY"}', encoding="utf-8")
    project = vault_root / DIR_PROJECTS / "ctx-proj"
    other_pitfalls = vault_root / DIR_PROJECTS / "other-proj" / "pitfalls"
    other_pitfalls.mkdir(parents=True)
    (other_pitfalls / "secret.md").write_text("OTHER_PROJECT_SECRET_CANARY", encoding="utf-8")
    forbidden_paths = (
        "../other-proj/pitfalls/secret.md",
        "handoffs/archive/old.md", "inbox/private.md", "wiki/README.md",
        "_workernel/private.md", f"../../{DIR_ARCHIVE}/old.md",
        f"../../{DIR_ATTACHMENTS}/private.md", "pitfalls/handoffs/archive/old.md",
        "pitfalls/inbox/private.md", "adr/_workernel/private.md",
        f"pitfalls/{DIR_INBOX}/proposals/private.md",
    )
    for index, relative in enumerate(forbidden_paths[1:]):
        path = project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"FORBIDDEN_CANARY_{index}", encoding="utf-8")
    (project / "pitfalls" / "unlinked.md").write_text("UNLINKED_CANARY", encoding="utf-8")
    with (project / "README.md").open("a", encoding="utf-8") as hub:
        hub.writelines(f"- [[{relative}]]\n" for relative in forbidden_paths)
    ledger = VaultLedger(vault_root, "ctx-proj", privacy_tier=tier)
    ledger.render_current_md(_sample_checkpoint("ctx-proj", "CP-ctx", privacy_tier=tier))
    worktree = tmp_path / "worktree"
    worktree.mkdir()

    ctx_dir = ledger.export_coco_context(worktree, max_hops=3)
    assert ctx_dir.is_dir()
    assert ctx_dir.name == ".coco-context"

    exported_files = [p for p in ctx_dir.rglob("*") if p.is_file()]
    assert exported_files, "Expected exported read-only context files in .coco-context/"

    combined_text = ""
    for f in exported_files:
        assert not f.is_symlink(), f"Exported context must not contain symlinks: {f}"
        mode = stat.S_IMODE(f.stat().st_mode)
        assert (mode & 0o222) == 0, f"Exported context file must be read-only: {f} ({oct(mode)})"
        combined_text += f.read_text(encoding="utf-8", errors="replace")

    for expected in ("# Vault Root Protocol", "# Global Index", "# ctx-proj",
                     "# Pitfalls", "PITFALL_CANARY", "GLOBAL_STACK_CANARY", "# Core Decision",
                     "# 当前交接单"):
        assert expected in combined_text, f"Missing context seed or linked note: {expected}"

    for forbidden in (
        "FORBIDDEN_CANARY_", "UNLINKED_CANARY",
        "QUICK_CAPTURE_SECRET_CANARY",
        "OBSIDIAN_PRIVATE_CANARY",
        "OTHER_PROJECT_SECRET_CANARY",
    ):
        assert forbidden not in combined_text, f".coco-context leaked forbidden data: {forbidden}"


    short_worktree = tmp_path / "short-worktree"
    short_worktree.mkdir()
    short_context = ledger.export_coco_context(short_worktree, max_hops=2)
    short_text = "".join(path.read_text() for path in short_context.glob("*.md"))
    assert "# Pitfalls" in short_text and "# Global Index" in short_text
    assert "PITFALL_CANARY" not in short_text and "GLOBAL_STACK_CANARY" not in short_text


def test_export_coco_context_rejects_hardlinked_cross_project_content(tmp_path, monkeypatch):
    _isolate_env(monkeypatch, tmp_path)
    vault = _seed_minimal_dual_mode_vault(tmp_path / "vault", "ctx-proj")
    other = vault / DIR_PROJECTS / "other" / "pitfalls" / "secret.md"
    other.parent.mkdir(parents=True)
    other.write_text("CROSS_PROJECT_HARDLINK_CANARY", encoding="utf-8")
    hub = vault / DIR_PROJECTS / "ctx-proj" / "pitfalls" / "README.md"
    with hub.open("a", encoding="utf-8") as stream:
        stream.write("[[cross-project]]\n")
    os.link(other, hub.parent / "cross-project.md")
    ledger = VaultLedger(vault, "ctx-proj")
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    with pytest.raises(WorKernelError) as exc:
        ledger.export_coco_context(worktree)
    assert exc.value.code == "SYMLINK_NOT_ALLOWED"
    assert all("CROSS_PROJECT_HARDLINK_CANARY" not in path.read_text()
               for path in (worktree / ".coco-context").glob("*.md"))


# ---------------------------------------------------------------------------
# 4. WK-VAULT-003: RemoteLeaseFencer (dual-machine race, UNKNOWN lock, reconcile, approvals)
# ---------------------------------------------------------------------------


def test_dual_machine_lease_epoch_race_fences_stale_owner_without_overwrite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)
    remote_git, repo_a, repo_b = _seed_remote_and_two_machines(tmp_path)

    fencer_a = RemoteLeaseFencer(repo_a, str(remote_git), "race-proj", "machine-A")
    fencer_b = RemoteLeaseFencer(repo_b, str(remote_git), "race-proj", "machine-B")

    # Machine A acquires epoch 1.
    lease_a1 = fencer_a.acquire_or_renew_lease(
        None,
        lease_epoch=1,
        checkpoint_ref="CP-0001",
        checkpoint_sha256="1" * 64,
    )
    oid_a1 = _git_ref_oid(remote_git, "refs/coco/lease/race-proj")
    assert oid_a1 is not None and len(oid_a1) == 40
    assert isinstance(lease_a1, dict)

    # Machine B takes over at epoch 2 using expected_lease_oid=oid_a1.
    lease_b2 = fencer_b.acquire_or_renew_lease(
        oid_a1,
        lease_epoch=2,
        checkpoint_ref="CP-0002",
        checkpoint_sha256="2" * 64,
    )
    oid_b2 = _git_ref_oid(remote_git, "refs/coco/lease/race-proj")
    assert oid_b2 is not None and oid_b2 != oid_a1
    assert isinstance(lease_b2, dict)

    # Stale Machine A wakes up and attempts to renew with stale expected_lease_oid=oid_a1.
    with pytest.raises(WorKernelError) as exc_fence:
        fencer_a.acquire_or_renew_lease(
            oid_a1,
            lease_epoch=1,
            checkpoint_ref="CP-0003-stale",
            checkpoint_sha256="3" * 64,
        )
    assert exc_fence.value.code == "FENCED_LOST_OWNERSHIP"

    # Machine A local state MUST be FENCED_LOST_OWNERSHIP and remote MUST remain at Machine B's oid_b2!
    local_state = getattr(fencer_a, "state", None) or getattr(fencer_a, "status", None)
    assert local_state == "FENCED_LOST_OWNERSHIP"
    assert _git_ref_oid(remote_git, "refs/coco/lease/race-proj") == oid_b2, (
        "Stale machine MUST NEVER auto-refetch and overwrite the new owner's remote lease"
    )

    # Subsequent attempt from fenced Machine A remains locked out.
    with pytest.raises(WorKernelError) as exc_again:
        fencer_a.acquire_or_renew_lease(
            oid_b2,
            lease_epoch=3,
            checkpoint_ref="CP-0004-rogue",
            checkpoint_sha256="4" * 64,
        )
    assert exc_again.value.code == "FENCED_LOST_OWNERSHIP"
    assert _git_ref_oid(remote_git, "refs/coco/lease/race-proj") == oid_b2


def test_unknown_logical_action_key_locks_across_epochs_even_with_brand_new_op_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)
    remote_git, repo_a, repo_b = _seed_remote_and_two_machines(tmp_path)

    fencer_a = RemoteLeaseFencer(repo_a, str(remote_git), "intent-proj", "machine-A")
    fencer_b = RemoteLeaseFencer(repo_b, str(remote_git), "intent-proj", "machine-B")

    fencer_a.acquire_or_renew_lease(None, lease_epoch=1, checkpoint_ref="CP-1", checkpoint_sha256="1" * 64)
    oid_a1 = _git_ref_oid(remote_git, "refs/coco/lease/intent-proj")

    # Machine A registers an external intent then goes offline before completing it.
    payload_sha = hashlib.sha256(b'{"title":"M2 PR"}').hexdigest()
    fencer_a.register_intent("op-epoch1-001", "create_pr:feat/m2->main", payload_sha, lease_epoch=1)
    assert _git_ref_oid(remote_git, "refs/coco/intents/op-epoch1-001") is not None

    # Machine B takes over at epoch 2.
    fencer_b.acquire_or_renew_lease(oid_a1, lease_epoch=2, checkpoint_ref="CP-2", checkpoint_sha256="2" * 64)

    # Machine B retries the SAME logical_action_key with a BRAND-NEW op_id -> MUST be blocked!
    with pytest.raises(WorKernelError) as exc_lock:
        fencer_b.register_intent("op-epoch2-brand-new-999", "create_pr:feat/m2->main", payload_sha, lease_epoch=2)
    assert exc_lock.value.code == "INTENT_UNKNOWN_LOCKED"
    assert _git_ref_oid(remote_git, "refs/coco/intents/op-epoch2-brand-new-999") is None

    # An unrelated logical_action_key is NOT blocked by create_pr's UNKNOWN lock.
    other_sha = hashlib.sha256(b'{"comment":"unrelated"}').hexdigest()
    fencer_b.register_intent("op-epoch2-other", "create_comment:issue-42", other_sha, lease_epoch=2)
    assert _git_ref_oid(remote_git, "refs/coco/intents/op-epoch2-other") is not None


def test_reconcile_intent_error_states_and_persists_completed_before_deleting_intent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)
    remote_git, repo_a, repo_b = _seed_remote_and_two_machines(tmp_path)

    # Install a remote-side pre-receive hook on the test bare remote to record exact ref update order.
    hook_log = tmp_path / "remote_ref_events.log"
    hook_path = remote_git / "hooks" / "pre-receive"
    hook_path.write_text(
        f"#!/bin/sh\n"
        f"echo '---PUSH---' >> {str(hook_log)!r}\n"
        f"while read oldrev newrev refname; do\n"
        f"  echo \"$oldrev $newrev $refname\" >> {str(hook_log)!r}\n"
        f"done\n",
        encoding="utf-8",
    )
    os.chmod(hook_path, 0o755)

    fencer_a = RemoteLeaseFencer(repo_a, str(remote_git), "rec-proj", "machine-A")
    fencer_b = RemoteLeaseFencer(repo_b, str(remote_git), "rec-proj", "machine-B")

    fencer_a.acquire_or_renew_lease(None, lease_epoch=1)
    oid_a1 = _git_ref_oid(remote_git, "refs/coco/lease/rec-proj")
    good_sha = hashlib.sha256(b"pr-payload-exact").hexdigest()
    wrong_sha = hashlib.sha256(b"pr-payload-TAMPERED").hexdigest()

    fencer_a.register_intent("op-rec-100", "create_pr:feat/rec->main", good_sha, lease_epoch=1)
    fencer_b.acquire_or_renew_lease(oid_a1, lease_epoch=2)

    # 1. 0 matches -> ZERO_MATCH_UNKNOWN (intent stays locked!).
    with pytest.raises(WorKernelError) as exc_zero:
        fencer_b.reconcile_intent("op-rec-100", remote_matches=[])
    assert exc_zero.value.code == "ZERO_MATCH_UNKNOWN"
    assert _git_ref_oid(remote_git, "refs/coco/intents/op-rec-100") is not None

    # 2. >1 matches -> MULTI_MATCH_CONFLICT (intent stays locked!).
    with pytest.raises(WorKernelError) as exc_multi:
        fencer_b.reconcile_intent(
            "op-rec-100",
            remote_matches=[
                {"id": "pr-1", "payload_sha256": good_sha},
                {"id": "pr-2", "payload_sha256": good_sha},
            ],
        )
    assert exc_multi.value.code == "MULTI_MATCH_CONFLICT"
    assert _git_ref_oid(remote_git, "refs/coco/intents/op-rec-100") is not None

    # 3. Payload hash mismatch -> PAYLOAD_MISMATCH_CONFLICT (intent stays locked!).
    with pytest.raises(WorKernelError) as exc_mis:
        fencer_b.reconcile_intent(
            "op-rec-100",
            remote_matches=[{"id": "pr-1", "payload_sha256": wrong_sha}],
        )
    assert exc_mis.value.code == "PAYLOAD_MISMATCH_CONFLICT"
    assert _git_ref_oid(remote_git, "refs/coco/intents/op-rec-100") is not None

    # 4. Unique exact match -> persists refs/coco/completed-intents/op-rec-100 BEFORE deleting intents/op-rec-100!
    hook_log.write_text("", encoding="utf-8")
    rec_res = fencer_b.reconcile_intent(
        "op-rec-100",
        remote_matches=[{"id": "pr-1", "payload_sha256": good_sha}],
    )
    assert isinstance(rec_res, dict)
    assert _git_ref_oid(remote_git, "refs/coco/completed-intents/op-rec-100") is not None
    assert _git_ref_oid(remote_git, "refs/coco/intents/op-rec-100") is None

    # Verify ref-update order from remote pre-receive log:
    # completed-intents creation MUST appear in an earlier push than (or the same atomic push as)
    # intents deletion — NEVER deleted in an earlier push!
    pushes = [chunk.strip().splitlines() for chunk in hook_log.read_text().split("---PUSH---") if chunk.strip()]
    completed_push_idx = None
    deleted_push_idx = None
    zero_oid = "0" * 40
    for idx, lines in enumerate(pushes):
        for line in lines:
            old_oid, new_oid, refname = line.split()
            if refname == "refs/coco/completed-intents/op-rec-100" and new_oid != zero_oid:
                completed_push_idx = idx
            if refname == "refs/coco/intents/op-rec-100" and new_oid == zero_oid:
                deleted_push_idx = idx
    assert completed_push_idx is not None, f"Missing completed-intents push in {pushes}"
    assert deleted_push_idx is not None, f"Missing intents deletion push in {pushes}"
    assert completed_push_idx <= deleted_push_idx, (
        f"intents/op-rec-100 was deleted (push {deleted_push_idx}) BEFORE "
        f"completed-intents was persisted (push {completed_push_idx})!"
    )

    # Once reconciled, logical_action_key is unlocked for a fresh epoch-2 intent.
    fencer_b.register_intent("op-rec-101", "create_pr:feat/rec->main", good_sha, lease_epoch=2)
    assert _git_ref_oid(remote_git, "refs/coco/intents/op-rec-101") is not None


def test_compensate_intent_and_privacy_downgrade_require_valid_signed_approvals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _isolate_env(monkeypatch, tmp_path)
    remote_git, repo_a, repo_b = _seed_remote_and_two_machines(tmp_path)

    signer = LocalSoftwareTestSigner()
    pub_pem = _resolve_pubkey_pem_path(signer, tmp_path / "keys")

    fencer_a = RemoteLeaseFencer(repo_a, str(remote_git), "ap-proj", "machine-A")
    fencer_b = RemoteLeaseFencer(repo_b, str(remote_git), "ap-proj", "machine-B")

    fencer_a.acquire_or_renew_lease(None, lease_epoch=1)
    oid_a1 = _git_ref_oid(remote_git, "refs/coco/lease/ap-proj")
    payload_sha = hashlib.sha256(b"release-v1").hexdigest()
    fencer_a.register_intent("op-comp-200", "create_release:v1.0.0", payload_sha, lease_epoch=1)
    fencer_b.acquire_or_renew_lease(oid_a1, lease_epoch=2)

    ev_sha = hashlib.sha256(b"compensation-evidence").hexdigest()

    # --- A. compensate_intent ---
    # 1. Wrong action ("candidate.verify" instead of "compensate_intent") -> APPROVAL_BINDING_MISMATCH.
    wrong_action_ap = sign_approval_receipt(
        signer,
        action="candidate.verify",
        project_slug="ap-proj",
        candidate_oid="a" * 40,
        public_evidence_sha256=ev_sha,
    )
    with pytest.raises(WorKernelError) as exc_act:
        fencer_b.compensate_intent("op-comp-200", wrong_action_ap, pub_pem)
    assert exc_act.value.code == "APPROVAL_BINDING_MISMATCH"
    assert _git_ref_oid(remote_git, "refs/coco/intents/op-comp-200") is not None

    # 2. Tampered signature on compensate_intent approval -> APPROVAL_SIGNATURE_INVALID.
    valid_comp_ap = sign_approval_receipt(
        signer,
        action="compensate_intent",
        project_slug="ap-proj",
        candidate_oid="a" * 40,
        public_evidence_sha256=ev_sha,
        extra_fields={"op_id": "op-comp-200"},
    )
    tampered_comp_ap = dict(valid_comp_ap, project_slug="ap-prok")
    with pytest.raises(WorKernelError) as exc_sig:
        fencer_b.compensate_intent("op-comp-200", tampered_comp_ap, pub_pem)
    assert exc_sig.value.code == "APPROVAL_SIGNATURE_INVALID"
    assert _git_ref_oid(remote_git, "refs/coco/intents/op-comp-200") is not None

    # 3. Valid signed compensate_intent approval clears the UNKNOWN lock!
    comp_res = fencer_b.compensate_intent("op-comp-200", valid_comp_ap, pub_pem)
    assert isinstance(comp_res, dict)
    assert _git_ref_oid(remote_git, "refs/coco/intents/op-comp-200") is None
    fencer_b.register_intent("op-comp-201", "create_release:v1.0.0", payload_sha, lease_epoch=2)
    assert _git_ref_oid(remote_git, "refs/coco/intents/op-comp-201") is not None

    # --- B. authorize_privacy_downgrade (LOCAL_ONLY -> cloud-ok) ---
    # 1. Wrong action -> APPROVAL_BINDING_MISMATCH.
    with pytest.raises(WorKernelError) as exc_dg_act:
        fencer_b.authorize_privacy_downgrade("LOCAL_ONLY", "cloud-ok", wrong_action_ap, pub_pem)
    assert exc_dg_act.value.code == "APPROVAL_BINDING_MISMATCH"

    # 2. Unsigned / tampered approval -> APPROVAL_SIGNATURE_INVALID.
    valid_dg_ap = sign_approval_receipt(
        signer,
        action="privacy_downgrade",
        project_slug="ap-proj",
        candidate_oid="a" * 40,
        public_evidence_sha256=ev_sha,
        extra_fields={"from_tier": "LOCAL_ONLY", "to_tier": "cloud-ok"},
    )
    tampered_dg_ap = dict(valid_dg_ap, signature_der_base64="AAAA")
    with pytest.raises(WorKernelError) as exc_dg_sig:
        fencer_b.authorize_privacy_downgrade("LOCAL_ONLY", "cloud-ok", tampered_dg_ap, pub_pem)
    assert exc_dg_sig.value.code == "APPROVAL_SIGNATURE_INVALID"

    # 3. Valid signed privacy_downgrade approval succeeds!
    dg_res = fencer_b.authorize_privacy_downgrade("LOCAL_ONLY", "cloud-ok", valid_dg_ap, pub_pem)
    assert isinstance(dg_res, dict)


def test_minted_evidence_hash_is_ledger_and_approval_identity(tmp_path, monkeypatch):
    from workernel.fence.enclave import verify_approval_receipt
    _isolate_env(monkeypatch, tmp_path)
    ledger = VaultLedger(tmp_path / "vault", "roundtrip")
    artifact = "5" * 64
    ev = mint_public_evidence("roundtrip", "6" * 40, artifact,
        {"artifact_sha256": artifact, "verdict": "PASS", "evidence_type": "OUT_OF_PROCESS_ORACLE_EVIDENCE"},
        {"artifact_sha256": artifact, "verdict": "PASS", "evidence_type": "EXECUTABLE_TEST_SUITE_EVIDENCE"})
    digest = ev["public_evidence_sha256"]
    path = ledger.publish_public_evidence(ev)
    before = path.read_bytes()
    assert path.name == f"EV-pub-{digest}.json"
    assert "public_evidence_sha256" not in json.loads(before)
    assert hashlib.sha256(before).hexdigest() == digest
    signer = LocalSoftwareTestSigner()
    pubkey = _resolve_pubkey_pem_path(signer, tmp_path / "keys")
    approval = sign_approval_receipt(signer, action="candidate.verify", project_slug="roundtrip",
                                   candidate_oid="6" * 40, public_evidence_sha256=digest)
    assert ledger.publish_approval(approval).is_file()
    verify_approval_receipt(approval, pubkey, expected_public_evidence_sha256=digest)
    assert path.read_bytes() == before
    with pytest.raises(WorKernelError) as exc:
        ledger.publish_public_evidence(dict(ev, public_evidence_sha256="0" * 64))
    assert exc.value.code == "CORRUPT_HASH_MISMATCH"


@pytest.mark.parametrize("action,fields", [
    ("compensate_intent", {}),
    ("privacy_downgrade", {"to_tier": "cloud-ok"}),
    ("privacy_downgrade", {"from_tier": "LOCAL_ONLY"}),
])
def test_signed_approval_requires_all_action_bindings(tmp_path, monkeypatch, action, fields):
    _isolate_env(monkeypatch, tmp_path)
    remote, repo, _ = _seed_remote_and_two_machines(tmp_path)
    fencer = RemoteLeaseFencer(repo, remote, "binding", "machine-A")
    signer = LocalSoftwareTestSigner()
    pubkey = _resolve_pubkey_pem_path(signer, tmp_path / "keys")
    receipt = sign_approval_receipt(signer, action=action, project_slug="binding",
        candidate_oid="a" * 40, public_evidence_sha256="b" * 64, extra_fields=fields)
    with pytest.raises(WorKernelError) as exc:
        if action == "compensate_intent":
            fencer.compensate_intent("op-missing", receipt, pubkey)
        else:
            fencer.authorize_privacy_downgrade("LOCAL_ONLY", "cloud-ok", receipt, pubkey)
    assert exc.value.code == "APPROVAL_BINDING_MISMATCH"


@pytest.mark.parametrize("operation", ["register", "reconcile", "compensate"])
def test_takeover_fences_intent_mutations_before_renewal(tmp_path, monkeypatch, operation):
    _isolate_env(monkeypatch, tmp_path)
    remote, repo_a, repo_b = _seed_remote_and_two_machines(tmp_path)
    a = RemoteLeaseFencer(repo_a, remote, "stale", "machine-A")
    b = RemoteLeaseFencer(repo_b, remote, "stale", "machine-B")
    a.acquire_or_renew_lease(lease_epoch=1)
    a.register_intent("op-old", "create:old", "a" * 64, 1)
    b.acquire_or_renew_lease(_git_ref_oid(remote, a.lease_ref), lease_epoch=2)
    before = _git(remote, "show-ref")
    with pytest.raises(WorKernelError) as exc:
        if operation == "register":
            a.register_intent("op-new", "create:new", "a" * 64, 1)
        elif operation == "reconcile":
            a.reconcile_intent("op-old", remote_matches=[{"payload_sha256": "a" * 64}])
        else:
            a.compensate_intent("op-old", {}, tmp_path / "unused-key")
    assert exc.value.code == "FENCED_LOST_OWNERSHIP"
    assert a.fenced
    assert _git(remote, "show-ref") == before


def test_concurrent_logical_key_has_one_winner(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    _isolate_env(monkeypatch, tmp_path)
    remote, repo_a, repo_b = _seed_remote_and_two_machines(tmp_path)
    instances = [RemoteLeaseFencer(repo, remote, "concurrent", "machine-A") for repo in (repo_a, repo_b)]
    barrier = threading.Barrier(2)
    lease = instances[0].acquire_or_renew_lease(lease_epoch=0)
    instances[1].acquire_or_renew_lease(lease["oid"], lease_epoch=0)
    # Synchronize after enumeration so the logical-lock CAS must resolve the race.
    for instance in instances:
        original = instance._refs
        def refs(*patterns, original=original):
            result = original(*patterns)
            if "refs/coco/intents/*" in patterns:
                barrier.wait(timeout=10)
            return result
        monkeypatch.setattr(instance, "_refs", refs)
    def register(index):
        try:
            return instances[index].register_intent(f"op-{index}", "one:action", "b" * 64, 0)
        except WorKernelError as exc:
            return exc.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(register, range(2)))
    assert sum(isinstance(result, dict) for result in results) == 1, results
    assert "INTENT_UNKNOWN_LOCKED" in results
    refs = _git(remote, "for-each-ref", "--format=%(refname)", "refs/coco/intents/").splitlines()
    assert len(refs) == 1
    lock = "refs/coco/logical-locks/" + hashlib.sha256(b"one:action").hexdigest()
    assert _git_ref_oid(remote, lock) == _git_ref_oid(remote, refs[0])
    winner = next(result for result in results if isinstance(result, dict))
    instance = instances[int(winner["op_id"].split("-")[1])]
    instance.reconcile_intent(winner["op_id"], remote_matches=[{"payload_sha256": "b" * 64}])
    assert _git_ref_oid(remote, lock) is None


@pytest.mark.parametrize("unsupported", sorted({errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS}))
def test_atomic_publish_unsupported_errno_variants(tmp_path, monkeypatch, unsupported):
    import workernel.vault.atomic_publish as module
    def unsupported_call(*args, **kwargs):
        raise OSError(unsupported, "unsupported")
    monkeypatch.setattr(module, "_rename_exclusive", unsupported_call)
    assert check_mount_atomic_support(tmp_path)["method"] == "link_unlink"
    monkeypatch.setattr(module.os, "link", unsupported_call)
    with pytest.raises(WorKernelError) as exc:
        check_mount_atomic_support(tmp_path)
    assert exc.value.code == "VAULT_MOUNT_ATOMIC_UNSUPPORTED"


def test_signed_approval_missing_project_is_binding_mismatch(tmp_path, monkeypatch):
    _isolate_env(monkeypatch, tmp_path)
    remote, repo, _ = _seed_remote_and_two_machines(tmp_path)
    fencer = RemoteLeaseFencer(repo, remote, "binding", "machine-A")
    signer = LocalSoftwareTestSigner()
    pubkey = _resolve_pubkey_pem_path(signer, tmp_path / "keys")
    receipt = sign_approval_receipt(signer, action="privacy_downgrade", project_slug="binding",
        candidate_oid="a" * 40, public_evidence_sha256="b" * 64,
        extra_fields={"from_tier": "LOCAL_ONLY", "to_tier": "cloud-ok"})
    del receipt["project_slug"]
    del receipt["signature_der_base64"]
    receipt["signature_der_base64"] = signer.sign(canonicalize_jcs(receipt).encode())
    with pytest.raises(WorKernelError) as exc:
        fencer.authorize_privacy_downgrade("LOCAL_ONLY", "cloud-ok", receipt, pubkey)
    assert exc.value.code == "APPROVAL_BINDING_MISMATCH"
