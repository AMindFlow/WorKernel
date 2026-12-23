"""Read-only, privacy-routed knowledge retrieval from the human Vault."""

import errno
import json
import os
import re
import stat
import tomllib
import unicodedata
from contextlib import contextmanager
from pathlib import Path

from workernel.errors import WorKernelError
from workernel.fence.home_layout import (
    configured_cloud_vault_path, configured_local_private_vault_path,
    paths_overlap, resolve_workspace_paths, validate_private_vault_location,
)
from workernel.vault.atomic_publish import _open_directory
from workernel.vault.knowledge_paths import denied_knowledge_path as _denied

_GLOBAL = "10 - 🧠 Global"
_PROJECTS = "20 - 🚀 Projects"
_LIMIT = 256 * 1024
_LIST_LIMIT = 100
_FIELDS = ("summary", "read_when", "status", "privacy_tier")


def _safe_text(value):
    return isinstance(value, str) and bool(value.strip()) and not any(
        unicodedata.category(char) == "Cc" for char in value)


def _parts(value):
    if not _safe_text(value) or "\\" in value:
        raise WorKernelError("PATH_SCOPE_VIOLATION", "Unsafe Vault relative path")
    parts = tuple(value.split("/"))
    if any(part in ("", ".", "..") for part in parts):
        raise WorKernelError("PATH_SCOPE_VIOLATION", "Unsafe Vault relative path")
    return parts


def _scope(parts, slug, tier):
    if _denied(parts):
        return None
    if parts in (("AGENTS.md",), ("Dashboard.md",)):
        return "global"
    if parts[-1].endswith(".md"):
        if len(parts) >= 2 and parts[0] == _GLOBAL:
            return "global"
        if slug is not None and parts[:2] == (_PROJECTS, slug):
            if parts[2:] == ("README.md",) or (
                    len(parts) >= 4 and parts[2] in ("pitfalls", "adr", "handoffs", "inbox")):
                return "project"
    return None


def _absolute(value):
    if not isinstance(value, (str, Path)) or not _safe_text(str(value)) or ".." in Path(value).parts:
        raise WorKernelError("PATH_SCOPE_VIOLATION", "Unsafe Vault root path")
    try:
        return Path(value).expanduser().absolute()
    except RuntimeError as exc:
        raise WorKernelError("PATH_SCOPE_VIOLATION", "Cannot expand Vault root path") from exc


@contextmanager
def _directory(path):
    try:
        fd = _open_directory(path)
    except WorKernelError as exc:
        raise WorKernelError("PATH_SCOPE_VIOLATION", "Vault path must not contain symlinks") from exc
    except FileNotFoundError as exc:
        raise WorKernelError("VAULT_NOT_FOUND", "Vault directory does not exist") from exc
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _descend(fd, parts):
    current = os.dup(fd)
    try:
        for part in parts:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=current)
            os.close(current)
            current = child
        yield current
    finally:
        os.close(current)


def _read_at(fd, name):
    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > _LIMIT:
        raise WorKernelError("PATH_SCOPE_VIOLATION", "Expected a single-link regular file up to 256 KiB")
    opened = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(opened, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > _LIMIT:
            raise WorKernelError("PATH_SCOPE_VIOLATION", "Expected a single-link regular file up to 256 KiB")
        content = stream.read(_LIMIT + 1)
    if len(content) > _LIMIT:
        raise WorKernelError("PATH_SCOPE_VIOLATION", "Vault document exceeds 256 KiB")
    try:
        return content.decode("utf-8")
    except UnicodeError as exc:
        raise WorKernelError("INVALID_PAYLOAD", "Vault document must be UTF-8") from exc


def _read_relative(fd, parts):
    try:
        with _descend(fd, parts[:-1]) as parent:
            return _read_at(parent, parts[-1])
    except FileNotFoundError as exc:
        raise WorKernelError("VAULT_NOT_FOUND", "Vault document does not exist") from exc
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise WorKernelError("PATH_SCOPE_VIOLATION", "Vault path must not contain symlinks") from exc
        raise


def _repo_config(repo_root):
    if repo_root is None:
        return {}
    repo = _absolute(repo_root)
    with _directory(repo) as fd:
        try:
            config = tomllib.loads(_read_at(fd, "manakit.toml"))
        except FileNotFoundError:
            return {}
        except ValueError as exc:
            raise WorKernelError("INVALID_PAYLOAD", "Invalid manakit.toml") from exc
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise WorKernelError("PATH_SCOPE_VIOLATION", "manakit.toml must not be a symlink") from exc
            raise
    keys = ("project_slug", "vault_path", "privacy_tier", "specs_authority", "local_private_vault_path")
    result = {key: config[key] for key in keys if key in config}
    if any(not _safe_text(value) for value in result.values()):
        raise WorKernelError("INVALID_PAYLOAD", "Expected top-level single-line manakit.toml strings")
    # ManaKit interprets project-bound relative paths from the repository.
    for key in ("vault_path", "local_private_vault_path"):
        if key in result:
            try:
                result[key] = repo / Path(result[key]).expanduser()
            except RuntimeError as exc:
                raise WorKernelError("PATH_SCOPE_VIOLATION", "Cannot expand repository Vault path") from exc
    return result


def _validate_root_not_rebased(root, authoritative_roots):
    if _denied(root.parts):
        raise WorKernelError("PATH_SCOPE_VIOLATION", "Vault root cannot target a forbidden directory")
    resolved_root = Path(str(root.resolve()).casefold())
    for base in authoritative_roots:
        resolved_base = Path(str(base.resolve()).casefold())
        if resolved_root != resolved_base and resolved_root.is_relative_to(resolved_base):
            raise WorKernelError("PATH_SCOPE_VIOLATION", "Vault root cannot rebase inside an existing Vault")


def _active_root(tier, config, paths, vault_root, cloud_vault_path, local_private_vault_path, coco_home):
    cloud_paths = [paths["vault_path"], configured_cloud_vault_path(coco_home), *(
        _absolute(path) for path in (cloud_vault_path, config.get("vault_path")) if path is not None)]
    private_paths = [paths["local_private_vault_path"], configured_local_private_vault_path(coco_home), *(
        _absolute(path) for path in (local_private_vault_path, config.get("local_private_vault_path"))
        if path is not None)]
    if tier == "LOCAL_ONLY":
        if (vault_root is not None and local_private_vault_path is not None
                and _absolute(vault_root).resolve() != _absolute(local_private_vault_path).resolve()):
            raise WorKernelError("PRIVACY_TIER_CONFLICT", "Requested private Vault roots disagree")
        root = _absolute(next(path for path in (
            local_private_vault_path, vault_root, config.get("local_private_vault_path"),
            paths["local_private_vault_path"]) if path is not None))
        if any(paths_overlap(root, cloud) for cloud in cloud_paths):
            raise WorKernelError("PRIVACY_TIER_CONFLICT", "Private and cloud Vault paths overlap")
        _validate_root_not_rebased(root, (*cloud_paths, *private_paths))
        return validate_private_vault_location(root, error_code="PRIVACY_TIER_CONFLICT")
    root = _absolute(next(path for path in (
        vault_root, cloud_vault_path, config.get("vault_path"), paths["vault_path"]) if path is not None))
    if any(paths_overlap(root, private) for private in private_paths):
        raise WorKernelError("PRIVACY_TIER_CONFLICT", "Cloud Vault overlaps a private Vault path")
    _validate_root_not_rebased(root, (*cloud_paths, *private_paths))
    return root


def _scalar(value):
    value = value.strip()
    if value.startswith('"'):
        try:
            decoded, _ = json.JSONDecoder().raw_decode(value)
            if isinstance(decoded, str):
                return decoded
        except ValueError:
            pass
    if value.startswith("'"):
        match = re.match(r"'((?:[^']|'')*)'", value)
        if match:
            return match[1].replace("''", "'")
    return re.split(r"\s+#", value, maxsplit=1)[0].strip()


def _read_when(value):
    cleaned = re.split(r"\s+#", value.strip(), maxsplit=1)[0].strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        # Match each scalar before its delimiter, including commas inside quotes.
        items = re.finditer(r"""\s*("(?:\\.|[^"\\])*"|'(?:''|[^'])*'|[^,]+?)\s*(?:,|$)""",
                            cleaned[1:-1])
        return [_scalar(item[1]) for item in items if item[1].strip()]
    return [_scalar(cleaned)] if cleaned else []


def _frontmatter(lines, *, expected_privacy_tier=None):
    normalized = [line.rstrip("\r\n") for line in lines]
    if not normalized or normalized[0].strip() != "---":
        return {}, 0
    # The preview budget must not hide a conflicting privacy declaration.
    limit = len(normalized) if expected_privacy_tier is not None else min(20, len(normalized))
    end = next((i for i in range(1, limit) if
                (normalized[i].rstrip() if expected_privacy_tier is not None else normalized[i].strip()) == "---"), None)
    if end is None:
        return {}, 0
    fields = {}
    in_read_when = False
    block_indent = None
    for line in normalized[1:end]:
        indent = len(line) - len(line.lstrip(" "))
        if block_indent is not None:
            if not line.strip() or indent > block_indent:
                continue
            block_indent = None
        if expected_privacy_tier is not None and line.lstrip().startswith(("{", "?", "&", "*", "!", "%")):
            raise WorKernelError("PRIVACY_TIER_CONFLICT", "Project privacy declarations require block frontmatter")
        match = re.match(r"""^(?:([a-z_]+)|("(?:\\.|[^"\\])*")|('(?:''|[^'])*'))\s*:\s*(.*)$""",
                         line.lstrip() if expected_privacy_tier is not None else line)
        if match:
            bare, double_quoted, single_quoted, value = match.groups()
            key = bare or _scalar(double_quoted or single_quoted)
            if expected_privacy_tier is not None and double_quoted and key == double_quoted:
                raise WorKernelError("PRIVACY_TIER_CONFLICT", "Unsupported quoted privacy declaration key")
            value_no_comment = re.split(r"\s+#", value.strip(), maxsplit=1)[0].strip()
            if re.fullmatch(r"[|>][+-]?[1-9]?|[|>][1-9]?[+-]?", value_no_comment):
                in_read_when = False
                block_indent = indent
                if key == "privacy_tier" and expected_privacy_tier is not None:
                    raise WorKernelError("PRIVACY_TIER_CONFLICT", "Project privacy tier cannot use a block scalar")
                continue
            in_read_when = key == "read_when"
            if key in _FIELDS:
                fields[key] = _read_when(value) if in_read_when else _scalar(value)
                if (key == "privacy_tier" and expected_privacy_tier is not None
                        and fields[key] != expected_privacy_tier):
                    raise WorKernelError("PRIVACY_TIER_CONFLICT", "Project document privacy tier disagrees")
        elif in_read_when and (match := re.match(r"^\s*-\s+(.*)$", line)):
            fields["read_when"].append(_scalar(match[1]))
        elif line.strip() and not line.lstrip().startswith("#"):
            in_read_when = False
    return fields, end + 1


def _entry(fd, parts, *, missing=False):
    try:
        content = _read_relative(fd, parts)
    except WorKernelError as exc:
        if exc.code == "VAULT_NOT_FOUND" and missing:
            content = None
        elif exc.code in ("VAULT_NOT_FOUND", "PATH_SCOPE_VIOLATION", "INVALID_PAYLOAD"):
            return None
        else:
            raise
    fields, lines = _frontmatter(content.splitlines()) if content is not None else ({}, 0)
    return {"rel_path": "/".join(parts), "exists": content is not None,
            "summary": fields.get("summary"), "read_when": fields.get("read_when", []),
            "status": fields.get("status"), "frontmatter_lines": lines}


def _markdown(fd, prefix, slug, tier):
    try:
        with _descend(fd, prefix) as directory:
            for name in sorted(os.listdir(directory)):
                parts = (*prefix, name)
                if not _safe_text(name) or "\\" in name or _denied(parts):
                    continue
                try:
                    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    yield from _markdown(fd, parts, slug, tier)
                elif stat.S_ISREG(info.st_mode) and _scope(parts, slug, tier):
                    entry = _entry(fd, parts)
                    if entry is not None:
                        yield entry
    except FileNotFoundError:
        return
    except OSError as exc:
        if exc.errno not in (errno.ENOTDIR, errno.ELOOP):
            raise


def _bounded(entries):
    docs = []
    for entry in entries:
        if len(docs) == _LIST_LIMIT:
            return docs, True
        docs.append(entry)
    return docs, False


def read_vault_knowledge(*, action="index", repo_root=None, vault_root=None,
                         project_slug=None, privacy_tier=None, cloud_vault_path=None,
                         local_private_vault_path=None, coco_home=None, scope="all",
                         rel_path=None, max_lines=200, frontmatter_only=False) -> dict:
    if action not in ("index", "list", "read") or scope not in ("all", "project", "global"):
        raise WorKernelError("INVALID_PAYLOAD", "Invalid Vault action or scope")
    if type(max_lines) is not int or not 1 <= max_lines <= 500 or type(frontmatter_only) is not bool:
        raise WorKernelError("INVALID_PAYLOAD", "Expected max_lines in 1..500 and boolean frontmatter_only")
    config = _repo_config(repo_root)
    configured_tier = config.get("privacy_tier")
    if privacy_tier is not None and configured_tier is not None and privacy_tier != configured_tier:
        raise WorKernelError("PRIVACY_TIER_CONFLICT", "Repository and requested privacy tiers disagree")
    tier = privacy_tier if privacy_tier is not None else config.get("privacy_tier", "cloud-ok")
    if tier not in ("cloud-ok", "LOCAL_ONLY"):
        raise WorKernelError("INVALID_PAYLOAD", "Invalid privacy_tier")
    configured_slug = config.get("project_slug")
    if project_slug is not None and configured_slug is not None and project_slug != configured_slug:
        raise WorKernelError("PATH_SCOPE_VIOLATION", "Repository and requested project slugs disagree")
    slug = project_slug if project_slug is not None else configured_slug
    if slug is not None:
        parts = _parts(slug)
        if len(parts) != 1 or _denied(parts):
            raise WorKernelError("PATH_SCOPE_VIOLATION", "Invalid project slug")
    try:
        paths = resolve_workspace_paths(coco_home=coco_home)
        root = _active_root(tier, config, paths, vault_root, cloud_vault_path, local_private_vault_path, coco_home)
    except WorKernelError as exc:
        if tier == "LOCAL_ONLY" and exc.code == "FORBIDDEN_VAULT_PATH":
            raise WorKernelError("PRIVACY_TIER_CONFLICT", exc.message) from exc
        raise
    except RuntimeError as exc:
        raise WorKernelError("PATH_SCOPE_VIOLATION", "Cannot resolve Vault paths") from exc
    result = {"action": action, "active_vault_root": str(root),
              "vault_source": "local_private" if tier == "LOCAL_ONLY" else "cloud",
              "project_slug": slug, "privacy_tier": tier}
    with _directory(root) as fd:
        if slug is not None:
            for parts in ((_PROJECTS, slug, "README.md"), (_PROJECTS, slug, "handoffs", "CURRENT.md")):
                try:
                    project_doc = _read_relative(fd, parts)
                except WorKernelError as exc:
                    if exc.code != "VAULT_NOT_FOUND":
                        raise
                else:
                    _frontmatter(project_doc.splitlines(), expected_privacy_tier=tier)
        if action == "read":
            parts = _parts(rel_path)
            if _scope(parts, slug, tier) is None:
                raise WorKernelError("PATH_SCOPE_VIOLATION", "Document is outside the allowed knowledge scope")
            content = _read_relative(fd, parts)
            lines = content.splitlines(keepends=True)
            fields, header_size = _frontmatter(lines)
            selected = lines[:header_size] if frontmatter_only else lines
            return {**result, "rel_path": rel_path, "frontmatter": fields,
                    "content": "".join(selected[:max_lines]), "line_count": min(len(selected), max_lines),
                    "truncated": len(selected) > max_lines}

        entry_paths = [("AGENTS.md",), ("Dashboard.md",), (_GLOBAL, "README.md")]
        if slug is not None:
            entry_paths.extend(((_PROJECTS, slug, "README.md"),
                                (_PROJECTS, slug, "pitfalls", "README.md"),
                                (_PROJECTS, slug, "handoffs", "CURRENT.md")))
        entries = [entry for parts in entry_paths if (entry := _entry(fd, parts, missing=True)) is not None]

        def docs(kind, include_entry_points=False):
            if kind == "global":
                if include_entry_points:
                    yield from (entry for entry in entries if entry["exists"]
                                and entry["rel_path"] in ("AGENTS.md", "Dashboard.md"))
                yield from _markdown(fd, (_GLOBAL,), slug, tier)
            elif slug is not None:
                project_readme = _entry(fd, (_PROJECTS, slug, "README.md"))
                if project_readme is not None:
                    yield project_readme
                for folder in ("pitfalls", "adr", "handoffs", "inbox"):
                    yield from _markdown(fd, (_PROJECTS, slug, folder), slug, tier)

        if action == "index":
            if config.get("specs_authority", "repo") != "repo":
                raise WorKernelError("SPEC_AUTHORITY_INVALID", "Coding projects store authoritative specifications in repo docs/specs")
            global_docs, global_truncated = _bounded(docs("global"))
            project_docs, project_truncated = _bounded(docs("project"))
            return {**result, "specs_authority": "repo",
                    "entry_points": entries, "global_docs": global_docs, "project_docs": project_docs,
                    "truncated": global_truncated or project_truncated}
        kinds = ("global", "project") if scope == "all" else (scope,)
        listed, truncated = _bounded(entry for kind in kinds for entry in docs(kind, True))
        return {**result, "scope": scope, "docs": listed, "truncated": truncated}
