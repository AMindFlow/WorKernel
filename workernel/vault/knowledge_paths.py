"""Sensitive path exclusions shared by Vault knowledge readers and exports."""

_DENIED = {"_workernel", ".git", "99 - 📎 attachments", "90 - 📦 archive", "quick-captures"}


def denied_knowledge_path(parts):
    folded = tuple(part.casefold() for part in parts)
    return (any(part in _DENIED for part in folded)
            or ("handoffs", "archive") in zip(folded, folded[1:]))
