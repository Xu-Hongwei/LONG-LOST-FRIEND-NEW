from __future__ import annotations

from .storage_parts.base import BaseStorageMixin
from .storage_parts.chat_requests import ChatRequestStorageMixin
from .storage_parts.characters import CharacterStorageMixin
from .storage_parts.common import DB_PATH, StoragePayloadError, now_sql
from .storage_parts.memories import MemoryStorageMixin
from .storage_parts.novel_chapters import NovelChapterStorageMixin
from .storage_parts.novel_projects import NovelProjectStorageMixin
from .storage_parts.novel_versions import NovelVersionStorageMixin
from .storage_parts.novel_workspace import NovelWorkspaceStorageMixin
from .storage_parts.novel_workspace_tasks import NovelWorkspaceTaskStorageMixin
from .storage_parts.sessions import SessionStorageMixin
from .storage_parts.stories import StoryStorageMixin


class Storage(
    BaseStorageMixin,
    ChatRequestStorageMixin,
    CharacterStorageMixin,
    SessionStorageMixin,
    StoryStorageMixin,
    NovelProjectStorageMixin,
    NovelChapterStorageMixin,
    NovelVersionStorageMixin,
    NovelWorkspaceStorageMixin,
    NovelWorkspaceTaskStorageMixin,
    MemoryStorageMixin,
):
    pass
