"""Shared workspace errors; legacy storage imports remain compatible."""
from .storage_parts.common import StoragePayloadError


class NovelWorkspaceConflictError(StoragePayloadError):
    """An outdated edit, dependency or idempotency key must not change content."""


class NovelWorkspaceNotFoundError(StoragePayloadError):
    """Absent and foreign-owned objects deliberately have the same result."""
