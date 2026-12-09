"""Detect Plex sidecar subtitles that are marked forced but are actually full."""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .languages import canonical, language_matches, stream_language
from .plex import PlexClient
from .planner import is_forced_subtitle, is_text_subtitle
from .subtitles import looks_like_subtitle, map_plex_path, prepare_subtitle_bytes
from .util import as_list, to_bool, to_int

log = logging.getLogger(__name__)


@dataclass
class ProbeResult:
    full: bool
    size: int = 0
    cues: int = 0
    fetched: bool = False
    key: str = ""
    status: int | None = None
    source: str = ""


_CODEC_EXTENSIONS = {
    "subrip": ["srt"],
    "srt": ["srt"],
    "ass": ["ass"],
    "ssa": ["ssa", "ass"],
    "webvtt": ["vtt"],
    "vtt": ["vtt"],
    "mov_text": ["srt"],
    "microdvd": ["sub"],
    "sub": ["sub"],
    "txt": ["txt"],
}


def probe_forced_subtitles(
    item: dict,
    plex: PlexClient,
    cfg: dict,
    cache: dict[str, ProbeResult] | None = None,
) -> list[str]:
    """Mark forced target-language tracks as full when their content is full.

    Plex labels sidecar files as forced when their name contains ``.forced.``
    even if the file contains a complete translation. A forced-only track is
    then downloaded again on every scan. Fetch the track and use its size and
    cue count to tell a real forced track from a mislabelled full one.
    """
    settings = cfg["subtitles"]
    if not to_bool(settings.get("probe_forced", True)):
        return []
    language = canonical(settings["language"]) or "ru"
    min_bytes = max(0, to_int(settings.get("forced_min_bytes"), 8000))
    min_cues = max(0, to_int(settings.get("forced_min_cues"), 40))
    cues_per_minute = max(0, to_int(settings.get("forced_cues_per_minute"), 4))
    duration_minutes = to_int(item.get("duration")) / 60000
    if duration_minutes > 0 and cues_per_minute > 0:
        # A real translation has several cues per minute; signs/forced tracks
        # are much sparser even across a long episode.
        min_cues = max(min_cues, int(duration_minutes * cues_per_minute))

    notes: list[str] = []
    for media in as_list(item.get("Media")):
        for part in as_list(media.get("Part")):
            streams = [
                stream
                for stream in as_list(part.get("Stream"))
                if to_int(stream.get("streamType")) == 3
            ]
            target = [
                stream
                for stream in streams
                if language_matches(stream_language(stream), language)
            ]
            if not target:
                continue
            # There is already a real full track; nothing to correct.
            if any(not is_forced_subtitle(stream) for stream in target):
                continue
            for stream in target:
                if not is_forced_subtitle(stream):
                    continue
                if not is_text_subtitle(stream):
                    continue
                label = (
                    stream.get("displayTitle")
                    or stream.get("title")
                    or stream.get("language")
                    or stream.get("key")
                    or "-"
                )
                started = time.monotonic()
                result = _probe_stream(
                    plex, stream, part, cfg, min_bytes, min_cues, cache
                )
                elapsed = time.monotonic() - started
                if not result.full:
                    if not result.fetched:
                        log.info(
                            "Cannot inspect forced subtitle for %s: stream %s is not readable"
                            " (HTTP %s, %.1fs)",
                            item.get("title") or item.get("ratingKey"),
                            result.key or "-",
                            result.status if result.status else "?",
                            elapsed,
                        )
                        detail = f"HTTP {result.status}" if result.status else "no response"
                        hint = ""
                        if result.status == 501:
                            hint = (
                                "; embedded track could not be extracted"
                                " (check MEDIA_PATH/paths.mappings)"
                            )
                        notes.append(
                            f"forced subtitle '{label}' could not be read from Plex "
                            f"({detail}, {result.key or 'no stream key'}){hint}"
                        )
                    else:
                        log.info(
                            "Forced subtitle for %s stays forced: %s bytes, %s cues"
                            " (need %s cues or %s bytes)",
                            item.get("title") or item.get("ratingKey"),
                            result.size,
                            result.cues,
                            min_cues,
                            min_bytes,
                        )
                        notes.append(
                            f"forced subtitle '{label}' looks like a real forced "
                            f"track ({result.cues} cues, {result.size} bytes)"
                        )
                    continue

                stream["forced"] = 0
                stream["_pna_full_subtitle"] = 1
                note = (
                    f"Plex marks '{label}' as forced, but it looks like a full "
                    f"track ({result.size} bytes, {result.cues} cues)"
                )
                notes.append(note)
                log.info(
                    "Treating Plex subtitle for %s as full: %s (%s bytes, %s cues)",
                    item.get("title") or item.get("ratingKey"),
                    label,
                    result.size,
                    result.cues,
                )
    return notes


def _probe_stream(
    plex: PlexClient,
    stream: dict,
    part: dict,
    cfg: dict,
    min_bytes: int,
    min_cues: int,
    cache: dict[str, ProbeResult] | None,
) -> ProbeResult:
    key = str(stream.get("key") or "")
    if not key and stream.get("id") is not None:
        # Embedded streams often have no key, but Plex can still try by id.
        key = f"/library/streams/{stream.get('id')}"
    if not key:
        return ProbeResult(False, key="")

    declared_size = to_int(stream.get("size"))
    codec = str(stream.get("codec") or stream.get("format") or "").lower()
    part_file = str(part.get("file") or "")
    cache_key = (
        f"{key}|{part_file}|{stream.get('index')}|{codec}|{min_bytes}|{min_cues}"
    )
    if cache is not None and cache_key in cache:
        return cache[cache_key]

    location = str(stream.get("location") or "").lower()
    is_external = location in {"external", "sidecar"}
    is_embedded = location in {"embedded", "internal"}

    extensions = _CODEC_EXTENSIONS.get(codec) or ([codec] if codec else [])
    data = None
    status: int | None = 501 if is_embedded else None
    source = ""
    if not is_embedded:
        timeout = max(1, to_int(cfg["subtitles"].get("stream_probe_timeout"), 4))
        data = plex.stream_bytes(key, extensions, timeout=timeout)
        status = getattr(plex, "last_stream_status", status)
        source = "plex" if data else ""
    if not data and not is_external:
        data = _extract_embedded(part, stream, cfg, plex)
        source = "ffmpeg" if data else ""

    if not data:
        log.debug("Cannot read forced subtitle stream %s; leaving it as forced", key)
        result = ProbeResult(
            False,
            declared_size,
            0,
            fetched=False,
            key=key,
            status=status,
            source="",
        )
    else:
        text = prepare_subtitle_bytes(data, True)
        cues = _count_cues(text, codec)
        # Do not trust the size of an HTML/XML error page returned by Plex.
        looks_valid = looks_like_subtitle(data, min_bytes=1) or cues > 0
        if cues > 0:
            # Cue count is much more reliable than file size for text tracks.
            full = min_cues > 0 and cues >= min_cues
        else:
            full = min_bytes > 0 and looks_valid and len(data) >= min_bytes
        result = ProbeResult(
            full,
            len(data),
            cues,
            fetched=True,
            key=key,
            status=status,
            source=source,
        )

    if cache is not None:
        cache[cache_key] = result
    return result


def _extract_embedded(
    part: dict,
    stream: dict,
    cfg: dict,
    plex: PlexClient,
) -> bytes | None:
    """Extract an embedded subtitle via ffmpeg (Plex answers 501 for these)."""
    if not to_bool(cfg["subtitles"].get("probe_embedded", True)):
        return None
    index = to_int(stream.get("index"), -1)
    if index < 0:
        return None
    file_path = _media_path(part, cfg)
    headers: str | None = None
    source = file_path
    if not source:
        if not to_bool(cfg["subtitles"].get("probe_http_file", True)):
            return None
        source = _plex_file_url(part, plex)
        if not source:
            return None
        headers = f"X-Plex-Token: {plex.token}\r\n"
        log.debug("Extracting embedded subtitle via Plex HTTP: %s", source)
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        log.info("ffmpeg is not installed; cannot extract embedded subtitles")
        return None
    timeout = max(1, to_int(cfg["subtitles"].get("ffmpeg_timeout"), 10))
    command = [ffmpeg, "-nostdin", "-v", "error"]
    if headers:
        command += ["-headers", headers]
    command += [
        "-i",
        source,
        "-map",
        f"0:{index}",
        "-c:s",
        "srt",
        "-f",
        "srt",
        "pipe:1",
    ]
    try:
        process = subprocess.run(
            command,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        log.info(
            "ffmpeg timed out after %ss extracting %s stream %s",
            timeout,
            file_path,
            index,
        )
        return None
    except OSError as exc:
        log.info("ffmpeg failed for %s stream %s: %s", file_path, index, exc)
        return None
    if process.returncode != 0 or not process.stdout:
        stderr = (process.stderr or b"").decode("utf-8", "replace").strip()
        log.info(
            "ffmpeg could not extract %s stream %s: %s",
            file_path,
            index,
            stderr[:300] or f"exit code {process.returncode}",
        )
        return None
    return process.stdout


def _plex_file_url(part: dict, plex: PlexClient) -> str | None:
    key = str(part.get("key") or "").strip()
    if not key:
        return None
    if key.startswith(("http://", "https://")):
        return key
    return f"{plex.base_url}{key}"


def _media_path(part: dict, cfg: dict) -> str | None:
    raw = str(part.get("file") or "")
    if not raw:
        return None
    mapped = map_plex_path(raw, cfg["paths"].get("mappings") or [])
    for candidate in (mapped, raw):
        if candidate and Path(candidate).is_file():
            return candidate

    # No explicit mapping: try the path suffix under the mounted media root.
    # This covers /mnt/user/media/TV/... -> /media/TV/... and similar layouts.
    media_root = Path(str(cfg.get("media_root") or "/media"))
    if media_root.is_dir():
        parts = [part for part in raw.replace("\\", "/").split("/") if part]
        for start in range(len(parts)):
            candidate = media_root.joinpath(*parts[start:])
            if candidate.is_file():
                log.debug("Resolved media path by suffix: %s -> %s", raw, candidate)
                return str(candidate)

    log.info(
        "Media file for subtitle probe is not accessible: %s"
        " (check MEDIA_PATH/paths.mappings)",
        mapped or raw,
    )
    return None


def _count_cues(data: bytes, codec: str) -> int:
    """Count subtitle events for the common text formats."""
    lower = data[:8192].lower()
    if codec in {"ass", "ssa"} or b"[script info]" in lower:
        return sum(
            1
            for line in data.splitlines()
            if line.lstrip().lower().startswith(b"dialogue:")
        )
    if codec in {"sub", "microdvd"}:
        return len(re.findall(rb"(?m)^\{\d+\}\{\d+\}", data))
    if b"-->" in data:
        return data.count(b"-->")
    return 0
