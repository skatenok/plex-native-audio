"""Subtitle file handling: path mapping, sidecar files, Plex upload."""

from __future__ import annotations

import codecs
import logging
from pathlib import Path

from .plex import PlexClient

log = logging.getLogger(__name__)


def _normalise(path: str) -> str:
    return str(path).replace("\\", "/").rstrip("/")


def map_plex_path(plex_path: str, mappings: list[dict]) -> str | None:
    """Translate a Plex (host) path into the path visible inside the container."""
    candidate = _normalise(plex_path)
    if not candidate:
        return None
    folded = candidate.casefold()

    for mapping in mappings or []:
        source = _normalise(mapping.get("from") or "")
        target = _normalise(mapping.get("to") or "")
        if not source or not target:
            continue
        source_folded = source.casefold()
        if folded == source_folded:
            return target
        if folded.startswith(source_folded + "/"):
            rest = candidate[len(source):].lstrip("/")
            return f"{target}/{rest}" if rest else target
    return None


def sidecar_path(video_path: str | Path, language: str) -> Path:
    path = Path(video_path)
    return path.with_name(f"{path.stem}.{language}.srt")


def prepare_subtitle_bytes(data: bytes, convert_to_utf8: bool = True) -> bytes:
    if data[:3] == codecs.BOM_UTF8:
        data = data[3:]
    if not convert_to_utf8:
        return data
    try:
        data.decode("utf-8")
        return data
    except UnicodeDecodeError:
        pass
    if data[:2] in {codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE}:
        try:
            return data.decode("utf-16").encode("utf-8")
        except UnicodeDecodeError:
            pass
    for encoding in ("cp1251", "cp1252", "iso-8859-1"):
        try:
            return data.decode(encoding).encode("utf-8")
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace").encode("utf-8")


def looks_like_subtitle(data: bytes, min_bytes: int = 100) -> bool:
    if len(data) < min_bytes:
        return False
    head = data[:512].lstrip().lower()
    if head.startswith(b"<html") or head.startswith(b"<!doctype"):
        return False
    if head.startswith(b"<?xml") and b"<tt" not in head:
        return False
    return b"-->" in data[:20000] or head.startswith(b"webvtt") or head.startswith(b"[script info]")


def save_sidecar(destination: str | Path, data: bytes) -> Path:
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def upload_to_plex(
    plex: PlexClient,
    rating_key: str | int,
    data: bytes,
    language: str,
    filename: str | None = None,
) -> None:
    plex.upload_subtitle(
        rating_key=rating_key,
        data=data,
        language=language,
        filename=filename or f"subtitle.{language}.srt",
    )
