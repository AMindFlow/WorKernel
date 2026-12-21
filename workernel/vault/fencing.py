"""Remote Git lease fencing and durable, approval-gated intent settlement."""

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

from workernel.errors import WorKernelError
from workernel.fence.enclave import verify_approval_receipt
from workernel.vault.jcs import canonicalize_jcs, jcs_sha256


class RemoteLeaseFencer:
    def __init__(self, bare_or_local_repo, remote_url, project_slug, machine_id):
        self.repo = Path(bare_or_local_repo).absolute()
        self.remote_url = str(remote_url)
        if not self.remote_url or self.remote_url.startswith("-"):
            raise ValueError("Expected a remote URL or repository path")
        self.project_slug = project_slug
        self.machine_id = machine_id
        self._lease_oid = None
        self._lease_epoch = None
        self.fenced = False
        self.state = "ACTIVE"
        self.lease_ref = self._ref("lease", project_slug)
        if not isinstance(machine_id, str) or not machine_id:
            raise ValueError("Expected a machine identifier")

    def _git(self, *args, data=None, check=True):
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1", LC_ALL="C")
        result = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "maintenance.auto=false",
             "-c", "gc.auto=0", *args], cwd=self.repo, env=env, input=data,
            capture_output=True, text=True, timeout=60,
        )
        if check and result.returncode:
            raise WorKernelError("REMOTE_GIT_FAILED", "Git operation failed",
                                 {"command": args[0], "returncode": result.returncode})
        return result

    def _ref(self, namespace, identifier):
        if not isinstance(identifier, str) or not identifier or "/" in identifier:
            raise ValueError("Expected a single Git ref component")
        ref = f"refs/coco/{namespace}/{identifier}"
        if self._git("check-ref-format", ref, check=False).returncode:
            raise ValueError("Invalid Git ref component")
        return ref

    def _active(self):
        if self.fenced:
            raise WorKernelError("FENCED_LOST_OWNERSHIP", "This instance has lost ownership")

    def _lose_ownership(self):
        self.fenced = True
        self.state = "FENCED_LOST_OWNERSHIP"
        self._active()

    def _check_lease(self):
        self._active()
        remote_oid = self._refs(self.lease_ref).get(self.lease_ref)
        if self._lease_oid is not None and remote_oid != self._lease_oid:
            self._lose_ownership()
        if remote_oid is not None:
            lease = self._read(remote_oid)
            if (lease.get("owner_machine_id") != self.machine_id
                    or self._epoch(lease.get("lease_epoch")) > (self._lease_epoch or 0)):
                self._lose_ownership()

    def _lock_ref(self, key):
        return self._ref("logical-locks", hashlib.sha256(key.encode("utf-8")).hexdigest())

    def _blob(self, obj):
        return self._git("hash-object", "-w", "--stdin", "--no-filters",
                         data=canonicalize_jcs(obj)).stdout.strip()

    def _push(self, ref, oid, expected="", *, failure="REMOTE_GIT_FAILED"):
        result = self._git("push", "--porcelain", "--atomic",
                           f"--force-with-lease={ref}:{expected}", self.remote_url,
                           f"{oid}:{ref}", check=False)
        if result.returncode:
            if failure == "FENCED_LOST_OWNERSHIP":
                # Never fetch/retry a rejected lease. Ambiguous failures also fail closed.
                self._lose_ownership()
            raise WorKernelError(failure, "Remote reference update failed",
                                 {"ref": ref, "returncode": result.returncode})

    def _push_intent_refs(self, updates, *, failure="REMOTE_GIT_FAILED"):
        self._check_lease()
        updates = list(updates)
        if self._lease_oid is not None:
            # Preserve the caller's lease OID as requested. Git can omit an
            # up-to-date ref, so this pin does not close a post-advertisement race.
            updates.append((self.lease_ref, self._lease_oid, self._lease_oid))
        result = self._git("push", "--porcelain", "--atomic",
                           *(f"--force-with-lease={ref}:{expected}" for ref, _, expected in updates),
                           self.remote_url, *(f"{oid}:{ref}" for ref, oid, _ in updates), check=False)
        if result.returncode:
            self._check_lease()
            raise WorKernelError(failure, "Remote intent transaction failed",
                                 {"returncode": result.returncode})

    def _refs(self, *patterns):
        result = self._git("ls-remote", "--refs", self.remote_url, *patterns)
        refs = {}
        for line in result.stdout.splitlines():
            oid, ref = line.split("\t", 1)
            refs[ref] = oid
        return refs

    def _read(self, oid):
        # Fetch exactly the observed object, without updating local tracking refs.
        self._git("fetch", "--no-tags", "--no-write-fetch-head", self.remote_url, oid)
        try:
            obj = json.loads(self._git("cat-file", "blob", oid).stdout)
        except (ValueError, TypeError) as exc:
            raise WorKernelError("CORRUPT_HASH_MISMATCH", "Invalid remote intent JSON") from exc
        if not isinstance(obj, dict):
            raise WorKernelError("CORRUPT_HASH_MISMATCH", "Expected a remote JSON object")
        return obj

    @staticmethod
    def _epoch(value):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("lease_epoch must be a nonnegative integer")
        return value

    def acquire_or_renew_lease(self, expected_lease_oid=None, *, lease_epoch,
                               checkpoint_ref=None, checkpoint_sha256=None) -> dict:
        self._active()
        if expected_lease_oid is not None and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", expected_lease_oid) is None:
            raise ValueError("Expected a full Git object ID")
        lease = {"project_slug": self.project_slug, "machine_id": self.machine_id,
                 "owner_machine_id": self.machine_id, "lease_epoch": self._epoch(lease_epoch),
                 "checkpoint_ref": checkpoint_ref, "checkpoint_sha256": checkpoint_sha256}
        oid = self._blob(lease)
        self._push(self.lease_ref, oid, expected_lease_oid or "",
                   failure="FENCED_LOST_OWNERSHIP")
        self._lease_oid = oid
        self._lease_epoch = lease_epoch
        self._git("update-ref", self.lease_ref, oid)
        return {**lease, "oid": oid}

    def register_intent(self, op_id, logical_action_key, full_payload_sha256, lease_epoch) -> dict:
        self._check_lease()
        ref = self._ref("intents", op_id)
        completed_ref = self._ref("completed-intents", op_id)
        if not isinstance(logical_action_key, str) or not logical_action_key:
            raise ValueError("Expected a logical action key")
        if not isinstance(full_payload_sha256, str) or re.fullmatch(r"[0-9a-f]{64}", full_payload_sha256) is None:
            raise ValueError("Expected a lowercase SHA-256 digest")
        refs = self._refs("refs/coco/intents/*", "refs/coco/completed-intents/*")
        for existing_ref, oid in refs.items():
            existing = self._read(oid)
            # A remaining intent stays locked even after a crash following completion.
            if existing_ref.startswith("refs/coco/intents/") and existing.get("logical_action_key") == logical_action_key:
                raise WorKernelError("INTENT_UNKNOWN_LOCKED", "Logical action has an unsettled intent")
        if ref in refs or completed_ref in refs:
            raise WorKernelError("INTENT_UNKNOWN_LOCKED", "Operation identifier has already been used")
        intent = {"op_id": op_id, "logical_action_key": logical_action_key,
                  "full_payload_sha256": full_payload_sha256, "lease_epoch": self._epoch(lease_epoch),
                  "owner_machine_id": self.machine_id, "project_slug": self.project_slug}
        oid = self._blob(intent)
        self._push_intent_refs([(ref, oid, ""), (self._lock_ref(logical_action_key), oid, "")],
                               failure="INTENT_UNKNOWN_LOCKED")
        return {**intent, "oid": oid}

    def _intent(self, op_id):
        ref = self._ref("intents", op_id)
        oid = self._refs(ref).get(ref)
        if oid is None:
            raise WorKernelError("INTENT_UNKNOWN_LOCKED", "Unsettled intent is missing")
        intent = self._read(oid)
        if intent.get("op_id") != op_id or intent.get("project_slug") != self.project_slug:
            raise WorKernelError("APPROVAL_BINDING_MISMATCH", "Intent belongs to another operation or project")
        return ref, oid, intent

    def _complete(self, ref, intent_oid, completed):
        completed_ref = self._ref("completed-intents", completed["op_id"])
        oid = self._blob(completed)
        previous = self._refs(completed_ref).get(completed_ref)
        if previous is not None and previous != oid:
            raise WorKernelError("VAULT_IMMUTABLE_CONFLICT", "Intent completion already differs")
        if previous is None:
            self._push_intent_refs([(completed_ref, oid, "")], failure="VAULT_IMMUTABLE_CONFLICT")
        # Separate pushes are intentional: pre-receive must see completion as durable.
        # CAS deletion cannot erase an intent changed since the read-only probe.
        lock_ref = self._lock_ref(completed["logical_action_key"])
        lock_oid = self._refs(lock_ref).get(lock_ref)
        if lock_oid is not None and lock_oid != intent_oid:
            raise WorKernelError("INTENT_UNKNOWN_LOCKED", "Logical lock belongs to another intent")
        self._push_intent_refs([(ref, "", intent_oid), (lock_ref, "", lock_oid or "")])
        return {**completed, "oid": oid}

    def reconcile_intent(self, op_id, *, remote_matches) -> dict:
        self._check_lease()
        ref, oid, intent = self._intent(op_id)
        matches = list(remote_matches)
        if not matches:
            raise WorKernelError("ZERO_MATCH_UNKNOWN", "No remote match; intent remains locked")
        if len(matches) > 1:
            raise WorKernelError("MULTI_MATCH_CONFLICT", "Multiple remote matches; intent remains locked")
        match = matches[0]
        digest = match.get("full_payload_sha256", match.get("payload_sha256"))
        if digest != intent["full_payload_sha256"]:
            raise WorKernelError("PAYLOAD_MISMATCH_CONFLICT", "Remote payload differs; intent remains locked")
        return self._complete(ref, oid, {**intent, "status": "reconciled", "remote_match": match})

    def _approval(self, approval_obj, pubkey_pem_path, action, **bindings):
        # Freeze the caller's receipt so verified fields and its recorded hash agree.
        try:
            receipt = json.loads(canonicalize_jcs(approval_obj))
        except (ValueError, TypeError, OverflowError) as exc:
            raise WorKernelError("APPROVAL_SIGNATURE_INVALID", "Invalid approval receipt") from exc
        required = {"project_slug": self.project_slug, **bindings}
        if isinstance(receipt, dict):
            for field in required:
                if field not in receipt:
                    raise WorKernelError("APPROVAL_BINDING_MISMATCH", "Approval binding is missing", {"field": field})
        verified = verify_approval_receipt(receipt, pubkey_pem_path, expected_action=action)
        for field, expected in required.items():
            if verified.get(field) != expected:
                raise WorKernelError("APPROVAL_BINDING_MISMATCH", "Approval binding differs", {"field": field})
        return jcs_sha256(receipt)

    def compensate_intent(self, op_id, approval_obj, pubkey_pem_path) -> dict:
        self._check_lease()
        approval_hash = self._approval(approval_obj, pubkey_pem_path, "compensate_intent", op_id=op_id)
        ref, oid, intent = self._intent(op_id)
        return self._complete(ref, oid, {**intent, "status": "compensated", "approval_sha256": approval_hash})

    def authorize_privacy_downgrade(self, from_tier, to_tier, approval_obj, pubkey_pem_path) -> dict:
        self._active()
        if from_tier not in {"LOCAL_ONLY", "cloud-ok"} or to_tier not in {"LOCAL_ONLY", "cloud-ok"}:
            raise WorKernelError("PRIVACY_TIER_CONFLICT", "Unknown privacy tier")
        result = {"project_slug": self.project_slug, "from_tier": from_tier, "to_tier": to_tier}
        if from_tier == "LOCAL_ONLY" and to_tier == "cloud-ok":
            result["approval_sha256"] = self._approval(
                approval_obj, pubkey_pem_path, "privacy_downgrade", from_tier=from_tier, to_tier=to_tier)
        return result
