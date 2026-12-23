"""Validated, leak-screened, immutable knowledge proposals."""

import hashlib
import json
import os
import re
from datetime import date, datetime, timezone
from pathlib import Path

from workernel.errors import WorKernelError
from workernel.vault.atomic_publish import _open_directory, atomic_publish_exclusive
from workernel.vault.ledger import resolve_project_vault_root

_SECRET = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|sk-[A-Za-z0-9_-]{8,}|"
    r"ghp_[A-Za-z0-9]{10,}|gho_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|"
    r"AIza[0-9A-Za-z_-]{16,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,}|"
    r"Bearer [A-Za-z0-9._~+/=-]{16,}"
)
_HOLDOUT = re.compile(r"tests/holdout|holdout-store|restricted-evidence|ev-res-|holdout_secret_canary", re.I)


def _line(value, field, limit=None):
    if (not isinstance(value, str) or not value.strip()
            or any(ord(c) < 32 or ord(c) == 127 or c in "\u0085\u2028\u2029" for c in value)
            or (limit is not None and len(value) > limit)):
        raise WorKernelError("INVALID_PAYLOAD", f"Invalid {field}")
    return value


def _component(value, field):
    _line(value, field)
    if value == "." or any(part in value for part in ("/", "\\", "..")):
        raise WorKernelError("INVALID_PAYLOAD", f"Invalid {field}")
    return value


def propose_vault_note(*, project_slug, scope, slug, action, suggested_target,
                       summary, read_when, body, source_harness, source_device,
                       vault_root=None, cloud_vault_path=None, local_private_vault_path=None,
                       coco_home=None, privacy_tier="cloud-ok", created=None, tags=None,
                       forbidden_patterns=None):
    _component(project_slug, "project_slug")
    _component(slug, "slug")
    slug = slug[:-3] if slug.endswith(".md") else slug
    _component(slug, "slug")
    if scope not in ("project", "global") or action not in ("create", "update", "supersede"):
        raise WorKernelError("INVALID_PAYLOAD", "Invalid scope or action")
    if privacy_tier not in ("cloud-ok", "LOCAL_ONLY"):
        raise WorKernelError("INVALID_PAYLOAD", "Invalid privacy_tier")
    for field, value, limit in (("suggested_target", suggested_target, None),
                                ("summary", summary, 160), ("source_harness", source_harness, None),
                                ("source_device", source_device, None)):
        _line(value, field, limit)
    if not isinstance(read_when, list) or not 1 <= len(read_when) <= 5:
        raise WorKernelError("INVALID_PAYLOAD", "read_when requires 1–5 strings")
    for value in read_when:
        _line(value, "read_when", 120)
    if not isinstance(body, str) or not body.strip():
        raise WorKernelError("INVALID_PAYLOAD", "Invalid body")
    if tags is not None:
        if not isinstance(tags, list):
            raise WorKernelError("INVALID_PAYLOAD", "Invalid tags")
        for tag in tags:
            _line(tag, "tags", 120)
    if forbidden_patterns is not None and (not isinstance(forbidden_patterns, list)
                                           or any(not isinstance(p, str) for p in forbidden_patterns)):
        raise WorKernelError("INVALID_PAYLOAD", "Invalid forbidden_patterns")
    created = datetime.now(timezone.utc).date().isoformat() if created is None else created
    try:
        if not isinstance(created, str) or date.fromisoformat(created).isoformat() != created:
            raise ValueError("Invalid date")
    except ValueError as exc:
        raise WorKernelError("INVALID_PAYLOAD", "created must be YYYY-MM-DD") from exc
    texts = [slug, suggested_target, summary, *read_when, body, *(tags or []),
             project_slug, source_harness, source_device]
    for text in texts:
        if (_SECRET.search(text) or _HOLDOUT.search(text)
                or any(pattern and pattern in text for pattern in (forbidden_patterns or []))):
            raise WorKernelError("PROPOSAL_LEAK_BLOCKED", "Proposal contains restricted text")
    fields = {"action": action, "source_harness": source_harness, "source_device": source_device,
              "project": project_slug, "suggested_target": suggested_target,
              "created": created, "summary": summary}
    lines = ["---", *(f"{key}: {json.dumps(value, ensure_ascii=False)}" for key, value in fields.items()),
             "read_when:", *(f"  - {json.dumps(value, ensure_ascii=False)}" for value in read_when)]
    if tags:
        lines.extend(["tags:", *(f"  - {json.dumps(tag, ensure_ascii=False)}" for tag in tags)])
    elif tags is not None:
        lines.append("tags: []")
    lines.append("---")
    if len(lines) > 20:
        raise WorKernelError("INVALID_PAYLOAD", "Proposal frontmatter exceeds 20-line budget")
    content = "\n".join(lines) + "\n\n" + body.rstrip("\n") + "\n"
    if privacy_tier == "LOCAL_ONLY":
        if (vault_root is not None and local_private_vault_path is not None
                and Path(vault_root).expanduser().resolve() != Path(local_private_vault_path).expanduser().resolve()):
            raise WorKernelError("PRIVACY_TIER_CONFLICT", "Requested private Vault roots disagree")
        active = resolve_project_vault_root(
            "LOCAL_ONLY", cloud_vault_path=cloud_vault_path, coco_home=coco_home,
            local_private_vault_path=local_private_vault_path if local_private_vault_path is not None else vault_root)
    else:
        if not (vault_root or cloud_vault_path):
            raise WorKernelError("INVALID_PAYLOAD", "A vault root is required")
        active = Path(vault_root or cloud_vault_path).expanduser().absolute()
    parent = (active / "00 - 📪 Inbox" / "proposals" if scope == "global"
              else active / "20 - 🚀 Projects" / project_slug / "inbox")
    fd = _open_directory(parent, create=True)
    os.close(fd)
    dest = parent / (slug + ".md")
    encoded = content.encode("utf-8")
    atomic_publish_exclusive(dest, encoded, is_machine_json=False)
    return {"proposal_path": str(dest), "vault_root": str(active), "scope": scope,
            "project_slug": project_slug, "slug": slug, "action": action,
            "privacy_tier": privacy_tier, "frontmatter_lines": len(lines),
            "sha256": hashlib.sha256(encoded).hexdigest()}
