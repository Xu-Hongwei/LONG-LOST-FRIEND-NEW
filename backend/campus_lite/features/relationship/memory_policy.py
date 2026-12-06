"""Memory lifecycle policy shared by extraction, storage and prompt readers."""
from datetime import datetime, timedelta, timezone
from typing import Literal

MemoryStatus = Literal['active', 'retracted', 'completed', 'expired']
MemorySubject = Literal['user', 'roleplay', 'unknown']
PROFILE_TYPES = {'stable_user_info', 'user_preference', 'relationship_progress'}
MEMORY_TYPES = PROFILE_TYPES | {'open_thread', 'recent_emotion', 'manual_note'}
# Older releases also stored unfinished commitments as relationship_progress.
COMPLETABLE_TYPES = {'open_thread', 'relationship_progress'}


class MemoryConflict(ValueError):
    pass


def snapshot_visible(snapshot: dict, owner: str, character: str, session: str) -> bool:
    if snapshot.get('visitor_id') != owner:
        return False
    scope = snapshot.get('memory_scope')
    participants = {item.get('id') if isinstance(item, dict) else item for item in snapshot.get('task_participants', [])}
    return (scope == 'global' or
            scope == 'character' and (snapshot.get('character_id') == character or
                snapshot.get('memory_type') == 'open_thread' and character in participants) or
            scope in ('session', '') and snapshot.get('session_id') == session)


def parse_time(value: str | None) -> datetime | None:
    try:
        parsed = datetime.fromisoformat((value or '').replace('Z', '+00:00'))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except ValueError:
        return None


def expiration(memory_type: str, source_time: str, ttl_hours: int | None = None) -> str | None:
    # Unfinished commitments do not expire merely because time has passed.
    if memory_type == 'recent_emotion':
        ttl_hours = min(24, max(1, ttl_hours if ttl_hours is not None else 24))
    elif memory_type == 'open_thread' and ttl_hours is not None:
        ttl_hours = min(168, max(1, ttl_hours))
    elif memory_type == 'user_preference' and ttl_hours is not None:
        ttl_hours = min(168, max(1, ttl_hours))
    else:
        return None
    started = parse_time(source_time) or datetime.now(timezone.utc)
    return (started + timedelta(hours=ttl_hours)).strftime('%Y-%m-%d %H:%M:%S')


def effective_status(status: str, expires_at: str | None, now: datetime | None = None) -> str:
    expires = parse_time(expires_at)
    if status == 'active' and expires and expires <= (now or datetime.now(timezone.utc)):
        return 'expired'
    return status


def extraction_scope(memory_type: str, subject: str, requested: str | None) -> str:
    if memory_type == 'open_thread' and subject == 'user' and requested == 'character':
        return 'character'
    if subject != 'user' or memory_type not in PROFILE_TYPES:
        return 'session'
    if memory_type == 'relationship_progress':
        return 'character'
    return requested if requested in {'global', 'character', 'session'} else 'session'
