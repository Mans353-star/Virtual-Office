"""Context-local capture of provider-reported token usage for one AI call."""
from __future__ import annotations

from contextvars import ContextVar

_CURRENT_USAGE: ContextVar[dict | None] = ContextVar("mintora_provider_usage", default=None)


def clear_provider_usage() -> None:
    _CURRENT_USAGE.set(None)


def capture_provider_usage(**usage) -> None:
    """Called by provider adapters only when the SDK returns native usage metadata."""
    normalized = {key: value for key, value in usage.items() if value is not None}
    if normalized:
        _CURRENT_USAGE.set(normalized)


def consume_provider_usage() -> dict | None:
    value = _CURRENT_USAGE.get()
    _CURRENT_USAGE.set(None)
    return dict(value) if value else None
