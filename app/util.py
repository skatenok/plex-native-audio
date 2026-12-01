"""Small helpers shared by the modules."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

def file_stem(path: str) -> str:
    return Path(str(path).replace("\\", "/")).stem


_SECRET_PATTERNS = (
    re.compile(r"(api_key=)[^&\s\"']+", re.IGNORECASE),
    re.compile(r"(apikey=)[^&\s\"']+", re.IGNORECASE),
    re.compile(r"(X-Plex-Token=)[^&\s\"']+", re.IGNORECASE),
    re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]{20,}", re.IGNORECASE),
)


def redact(value: Any) -> str:
    """Remove API keys/tokens from error messages before logging or printing."""
    text = str(value)
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(r"\1***", text)
    return text


def as_list(value: Any) -> list:
    """Plex JSON sometimes returns an object for a single child element."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def media_container(data: Any) -> dict:
    if isinstance(data, dict):
        container = data.get("MediaContainer")
        if isinstance(container, dict):
            return container
    return {}


def to_int(value: Any, default: int = 0) -> int:
    try:
        if value is None or value == "":
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def truncate(text: Any, width: int) -> str:
    text = str(text or "").replace("\n", " ")
    if len(text) <= width:
        return text
    return text[: max(0, width - 1)] + "…"
