"""Immutable project ledger and one-way human/context projections."""

import hashlib
import json
import os
import re
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path

from workernel.errors import WorKernelError
from workernel.vault.atomic_publish import (
    _cleanup, _open_directory, _read_file, _reject_symlink, _temporary,
    atomic_publish_exclusive, check_mount_atomic_support,
)
from workernel.vault.jcs import canonicalize_jcs, jcs_sha256

_PROJECTS = "20 - 🚀 Projects"
_SYNC_NAMES = ("google drive", "googledrive", "cloudstorage", "mobile documents",
               "dropbox", "onedrive", "icloud drive", "icloud", "nextcloud",
               "owncloud", "synologydrive", "pcloud", "box sync", "box drive")
_SYNC_MARKERS = {".dropbox", ".dropbox.attr", ".owncloudsync.log", ".nextcloudsync.log",
                 ".synologydrive", ".gdrive", ".stfolder", ".sync"}


def _privacy(tier, *others):
    if tier not in {"cloud-ok", "LOCAL_ONLY"} or any(t is not None and t != tier for t in others):
        raise WorKernelError("PRIVACY_TIER_CONFLICT", "Project privacy tiers disagree")


def _inside(path, root):
    return path == root or root in path.parents


def _private_path(path, cloud):
    raw = Path(path).expanduser().absolute()
    resolved = raw.resolve()
    legacy = Path.home() / "Vault-Local-Private"
    forbidden = {str(legacy).casefold(), str(legacy.resolve()).casefold()}
    for candidate in (raw, resolved):
        text = str(candidate).casefold()
        if any(text == root or text.startswith(root + os.sep) for root in forbidden):
            raise WorKernelError("PRIVACY_TIER_CONFLICT", "Legacy private Vault path is forbidden")
        if any(any(name in part.casefold() for name in _SYNC_NAMES) for part in candidate.parts):
            raise WorKernelError("PRIVACY_TIER_CONFLICT", "Private Vault cannot use a cloud-sync path")
        for ancestor in (candidate, *candidate.parents):
            try:
                synced = ancestor.is_dir() and any(entry.name.casefold() in _SYNC_MARKERS for entry in ancestor.iterdir())
            except PermissionError:
                if ancestor not in Path.home().parents and ancestor not in Path.home().resolve().parents:
                    raise
                continue
            if synced:
                raise WorKernelError("PRIVACY_TIER_CONFLICT", "Private Vault contains a sync-client marker")
    if cloud is not None:
        # Case folding also protects case-insensitive macOS volumes.
        local = Path(str(resolved).casefold())
        remote = Path(str(Path(cloud).expanduser().resolve()).casefold())
        if _inside(local, remote) or _inside(remote, local):
            raise WorKernelError("PRIVACY_TIER_CONFLICT", "Private and cloud Vault paths overlap")
    return raw


def resolve_project_vault_root(privacy_tier, *, cloud_vault_path, coco_home=None,
                               local_private_vault_path=None, repo_privacy_tier=None,
                               vault_privacy_tier=None) -> Path:
    _privacy(privacy_tier, repo_privacy_tier, vault_privacy_tier)
    if privacy_tier == "cloud-ok":
        return Path(cloud_vault_path)
    private = local_private_vault_path
    if private is None:
        home = Path(coco_home or os.environ.get("COCO_HOME", str(Path.home() / ".agents" / ".coco"))).expanduser()
        config = home / "config.json"
        if config.exists():
            private = json.loads(config.read_text(encoding="utf-8")).get("local_private_vault_path")
    if private is None:
        private = Path.home() / "Documents" / "CoCo" / "Vault"
    path = _private_path(private, cloud_vault_path)
    fd = _open_directory(path, create=True)
    os.close(fd)
    return path


def _component(value):
    if not isinstance(value, str) or not value or value in {".", ".."} or any(c in value for c in ("/", "\\", "\0", "\n", "\r")):
        raise ValueError("Expected a single safe path component")
    return value


def _sha(value):
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise WorKernelError("CORRUPT_HASH_MISMATCH", "Expected a lowercase SHA-256 digest")
    return value


class VaultLedger:
    def __init__(self, vault_root, project_slug, *, privacy_tier="cloud-ok", cloud_vault_path=None):
        _privacy(privacy_tier)
        self.project_slug = _component(project_slug)
        self.privacy_tier = privacy_tier
        self.cloud_vault_path = cloud_vault_path
        self.vault_root = Path(vault_root).expanduser().absolute()
        self.project_root = self.vault_root / _PROJECTS / project_slug
        self.ledger_root = self.project_root / "_workernel"
        self.handoffs = self.project_root / "handoffs"
        self._check_privacy()
        for directory in (self.ledger_root / "evidence", self.ledger_root / "approvals",
                          self.ledger_root / "checkpoints", self.handoffs):
            fd = _open_directory(directory, create=True)
            os.close(fd)
        check_mount_atomic_support(self.ledger_root)

    def _check_privacy(self):
        if self.privacy_tier == "LOCAL_ONLY":
            _private_path(self.vault_root, self.cloud_vault_path)

    def _binding(self, obj):
        _privacy(self.privacy_tier, obj.get("privacy_tier"))
        for key in ("project_slug", "project"):
            if key in obj and obj[key] != self.project_slug:
                raise WorKernelError("PRIVACY_TIER_CONFLICT", "Object belongs to a different project")

    def _publish(self, obj, directory, prefix, identifier=None):
        self._check_privacy()
        self._binding(obj)
        content = canonicalize_jcs(obj).encode("utf-8")
        name = identifier or hashlib.sha256(content).hexdigest()
        path = self.ledger_root / directory / (prefix + _component(name) + ".json")
        atomic_publish_exclusive(path, content)
        return path

    def publish_public_evidence(self, ev_obj) -> Path:
        body = {key: value for key, value in ev_obj.items() if key != "public_evidence_sha256"}
        if "public_evidence_sha256" in ev_obj and ev_obj["public_evidence_sha256"] != jcs_sha256(body):
            raise WorKernelError("CORRUPT_HASH_MISMATCH", "Public evidence self-hash differs")
        return self._publish(body, "evidence", "EV-pub-")

    def publish_approval(self, ap_obj) -> Path:
        digest = _sha(ap_obj["public_evidence_sha256"])
        self.verify_local_integrity({f"EV-pub-{digest}.json": digest})
        return self._publish(ap_obj, "approvals", "AP-")

    def publish_checkpoint(self, cp_obj) -> Path:
        identifier = _component(cp_obj["checkpoint_id"])
        if identifier.startswith("CP-"):
            identifier = identifier[3:]
        return self._publish(cp_obj, "checkpoints", "CP-", identifier)

    def _object_path(self, logical):
        relative = Path(logical)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Ledger object must use a relative path")
        if len(relative.parts) == 1:
            name = relative.name
            if not name.endswith(".json"):
                name += ".json"
            for prefix, directory in (("EV-pub-", "evidence"), ("AP-", "approvals"), ("CP-", "checkpoints")):
                if name.startswith(prefix):
                    return self.ledger_root / directory / name
        if relative.parts and relative.parts[0] == "_workernel":
            relative = Path(*relative.parts[1:])
        if relative == Path("project.json"):
            return self.ledger_root / relative
        if len(relative.parts) != 2 or relative.parts[0] not in {"evidence", "approvals", "checkpoints"}:
            raise ValueError("Expected a machine ledger object")
        return self.ledger_root / relative

    def verify_local_integrity(self, expected_hashes) -> dict:
        for logical, expected in expected_hashes.items():
            _sha(expected)
            path = self._object_path(logical)
            try:
                fd = _open_directory(path.parent)
                try:
                    content = _read_file(fd, path.name)
                finally:
                    os.close(fd)
            except FileNotFoundError as exc:
                code = "MISSING_PUBLIC_EVIDENCE" if path.name.startswith("EV-pub-") else "CORRUPT_HASH_MISMATCH"
                raise WorKernelError(code, "Expected ledger object is missing", {"path": str(path)}) from exc
            # Objects are published in JCS; byte changes, including whitespace, are corruption.
            if hashlib.sha256(content).hexdigest() != expected:
                raise WorKernelError("CORRUPT_HASH_MISMATCH", "Ledger object hash differs", {"path": str(path)})
        return {"status": "verified", "verified": len(expected_hashes)}

    def render_current_md(self, cp_obj, *, archive_previous=True) -> Path:
        self._check_privacy()
        self._binding(cp_obj)
        fields = {
            "project": self.project_slug, "privacy_tier": self.privacy_tier,
            "mode": cp_obj.get("mode", "workernel_managed"),
            "last_device": cp_obj.get("last_device", "unknown"),
            "last_harness": cp_obj.get("last_harness", "workernel"),
            "updated": cp_obj.get("updated", datetime.now(timezone.utc).isoformat()),
            "git_branch": cp_obj.get("git_branch", "main"),
            "git_commit": cp_obj.get("git_commit", ""), "status": cp_obj.get("status", "ready"),
        }
        if fields["mode"] not in {"bare", "workernel_managed"}:
            raise ValueError("Unsupported Vault handoff mode")
        if any(not isinstance(value, str) or any(c in value for c in "\n\r\0") for value in fields.values()):
            raise ValueError("Frontmatter requires single-line strings")
        # JSON quoted scalars are valid YAML and prevent frontmatter injection.
        header = "\n".join(f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in fields.items())
        checkpoint = _component(cp_obj["checkpoint_id"])
        summary = json.dumps(cp_obj.get("summary", ""), ensure_ascii=False)
        content = (f"---\n{header}\n---\n\n# 当前交接单 — {self.project_slug}\n\n"
                   f"- Checkpoint：`{checkpoint}`\n- 摘要：{summary}\n").encode("utf-8")
        fd = _open_directory(self.handoffs)
        temporary = None
        try:
            _reject_symlink(fd, "CURRENT.md")
            if archive_previous:
                try:
                    previous = _read_file(fd, "CURRENT.md")
                except FileNotFoundError:
                    previous = None
                if previous is not None:
                    archive = self.handoffs / "archive"
                    archive_fd = _open_directory(archive, create=True)
                    os.close(archive_fd)
                    atomic_publish_exclusive(archive / (uuid.uuid4().hex + ".md"), previous, is_machine_json=False)
            temporary = _temporary(fd, content)
            os.replace(temporary, "CURRENT.md", src_dir_fd=fd, dst_dir_fd=fd)
            os.fsync(fd)
        finally:
            if temporary is not None:
                _cleanup(fd, temporary)
            os.close(fd)
        return self.handoffs / "CURRENT.md"

    def export_coco_context(self, worktree_dir, *, max_hops=3) -> Path:
        if isinstance(max_hops, bool) or not isinstance(max_hops, int) or max_hops < 1:
            raise ValueError("max_hops must be a positive integer")
        self._check_privacy()
        destination = Path(worktree_dir) / ".coco-context"
        if self.privacy_tier == "LOCAL_ONLY":
            _private_path(destination, self.cloud_vault_path)
        parent_fd = _open_directory(worktree_dir)
        try:
            try:
                os.mkdir(".coco-context", mode=0o700, dir_fd=parent_fd)
            except FileExistsError:
                pass
            context_fd = _open_directory(destination)
        finally:
            os.close(parent_fd)
        try:
            names = os.listdir(context_fd)
            for name in names:
                if not stat.S_ISREG(os.stat(name, dir_fd=context_fd, follow_symlinks=False).st_mode):
                    raise WorKernelError("SYMLINK_NOT_ALLOWED", "Context entries must be regular files")
            os.fchmod(context_fd, 0o700)
            for name in names:
                os.unlink(name, dir_fd=context_fd)
            allowed = (self.project_root / "wiki", self.vault_root / "10 - 🧠 Global")
            seeds = [self.project_root / "AGENTS.md", self.project_root / "wiki" / "README.md",
                     self.handoffs / "CURRENT.md", self.vault_root / "10 - 🧠 Global" / "00-Index.md"]
            queue = [(path, 1) for path in seeds] if max_hops > 1 else []
            seen = set()
            entries = ([f"- pointer: `{path.relative_to(self.vault_root)}`" for path in seeds]
                       if max_hops == 1 else [])
            while queue:
                source, depth = queue.pop(0)
                if source in seen:
                    continue
                seen.add(source)
                try:
                    fd = _open_directory(source.parent)
                    try:
                        content = _read_file(fd, source.name).decode("utf-8")
                    finally:
                        os.close(fd)
                except FileNotFoundError:
                    continue
                name = f"context-{len(entries) + 1}.md"
                # Links become explicit pointers; original relative links cannot escape the bundle.
                links = re.findall(r"\[\[([^\]\n]+)\]\]", content)
                text = re.sub(r"\[\[([^\]\n]+)\]\]", r"`pointer: \1`", content)
                atomic_publish_exclusive(destination / name, text.encode("utf-8"), is_machine_json=False)
                os.chmod(destination / name, 0o444)
                entries.append(f"- [{source.relative_to(self.vault_root)}]({name})")
                if depth + 1 < max_hops:
                    for link in links:
                        target = link.split("|", 1)[0].split("#", 1)[0]
                        if not target or Path(target).is_absolute():
                            continue
                        candidate = Path(os.path.normpath(source.parent / target))
                        if candidate.suffix != ".md":
                            candidate = candidate.with_name(candidate.name + ".md")
                        if any(_inside(candidate, root) for root in allowed):
                            queue.append((candidate, depth + 1))
            index = (f"# {self.project_slug} 上下文\n\n最大读取跳数：{max_hops}（包含本索引）。\n\n" + "\n".join(entries) + "\n")
            atomic_publish_exclusive(destination / "INDEX.md", index.encode("utf-8"), is_machine_json=False)
            os.chmod(destination / "INDEX.md", 0o444)
            return destination
        finally:
            os.fchmod(context_fd, 0o555)
            os.close(context_fd)
