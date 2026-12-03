"""Per-call results; compatibility adapters never read mutable client diagnostics."""
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

T = TypeVar('T')


@dataclass(frozen=True)
class ModelResult(Generic[T]):
    value: T
    error: str | None = None
    diagnostics: dict[str, Any] = field(default_factory=dict)


def value_adapter(method):
    """Mark a legacy value-only entry point backed by its corresponding result method."""
    method.__llm_value_adapter__ = True
    return method


async def model_result(client, operation: str, *args, **kwargs) -> ModelResult:
    method = getattr(client, operation)
    if getattr(method, '__llm_value_adapter__', False):
        return await getattr(client, operation + '_result')(*args, **kwargs)
    # Injected implementations may still implement only the old value API.
    # They must raise on failure or supply ModelResult; last_* fields are ignored.
    value = await method(*args, **kwargs)
    return value if isinstance(value, ModelResult) else ModelResult(value)
