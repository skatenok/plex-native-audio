"""Manual verification of forced subtitles: count cues in the first minutes."""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
from typing import Any

from .languages import canonical, language_matches, stream_language
from .planner import is_forced_subtitle, is_text_subtitle, subtitle_streams
from .plex import PlexClient
from .subtitles import prepare_subtitle_bytes
from .util import as_list, to_int

log = logging.getLogger(__name__)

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

_TIME_RE = re.compile(r"(?:(\d{1,2}):)?(\d{1,2}):(\d{2})(?:[,.](\d{1,3}))?")


def find_forced_streams(item: dict, language: str) -> list[tuple[dict, dict]]:
    """Return (part, stream) pairs for forced target-language text subtitles."""
    result: list[tuple[dict, dict]] = []
    for media in as_list(item.get("Media")):
        for part in as_list(media.get("Part")):
            for stream in subtitle_streams(part):
                if not language_matches(stream_language(stream), language):
                    continue
                if not is_forced_subtitle(stream):
                    continue
                result.append((part, stream))
    return result


def check_item(item: dict, plex: PlexClient, cfg: dict) -> dict[str, Any]:
    settings = cfg["subtitles"]
    language = canonical(settings.get("language")) or "ru"
    minutes = max(1, to_int(settings.get("check_minutes"), 15))
    cues_per_minute = max(0, to_int(settings.get("check_cues_per_minute"), 4))
    min_cues_setting = max(0, to_int(settings.get("check_min_cues"), 20))
    timeout = max(1, to_int(settings.get("check_timeout"), 180))

    duration_ms = to_int(item.get("duration"))
    window = float(minutes)
    if duration_ms > 0:
        window = min(window, max(1.0, duration_ms / 60000.0))
    threshold = max(min_cues_setting, int(round(window * cues_per_minute))) if cues_per_minute else min_cues_setting

    candidates = find_forced_streams(item, language)
    if not candidates:
        return {
            "result": "none",
            "cues": 0,
            "size": 0,
            "source": "",
            "detail": "forced-субтитры в нужном языке не найдены",
        }

    best: dict[str, Any] | None = None
    errors: list[str] = []
    for part, stream in candidates:
        cues, size, source, error = _read_stream(plex, part, stream, window, timeout)
        if error:
            errors.append(error)
            continue
        if best is None or cues > best["cues"]:
            best = {"cues": cues, "size": size, "source": source}
        if cues >= threshold:
            break

    if best is None:
        return {
            "result": "error",
            "cues": 0,
            "size": 0,
            "source": "",
            "detail": "; ".join(errors)[:300] or "не удалось прочитать субтитры",
        }

    result = "full" if best["cues"] >= threshold else "forced"
    source_label = "Plex API" if best["source"] == "api" else "файл через ffmpeg"
    detail = (
        f"{best['cues']} реплик за {window:.0f} мин "
        f"(порог {threshold}), источник: {source_label}"
    )
    return {
        "result": result,
        "cues": best["cues"],
        "size": best["size"],
        "source": best["source"],
        "detail": detail,
    }


def _read_stream(
    plex: PlexClient,
    part: dict,
    stream: dict,
    window_minutes: float,
    timeout: int,
) -> tuple[int, int, str, str]:
    max_seconds = window_minutes * 60.0
    codec = str(stream.get("codec") or stream.get("format") or "").lower()
    if not is_text_subtitle(stream):
        return 0, 0, "", f"формат {codec or '?'} не поддерживается"

    key = str(stream.get("key") or "")
    if not key and stream.get("id") is not None:
        key = f"/library/streams/{stream.get('id')}"
    if key:
        extensions = _CODEC_EXTENSIONS.get(codec) or ([codec] if codec else [])
        data = plex.stream_bytes(key, extensions, timeout=min(plex.timeout, 10))
        if data:
            cues = count_cues(data, max_seconds, codec)
            return cues, len(data), "api", ""
        status = getattr(plex, "last_stream_status", None)
        if status not in {None, 501}:
            log.debug("Plex stream %s unavailable (HTTP %s), trying file", key, status)

    data, error = _extract_from_file(plex, part, stream, window_minutes, timeout)
    if error:
        return 0, 0, "", error
    cues = count_cues(data, max_seconds, codec)
    return cues, len(data), "file", ""


def _extract_from_file(
    plex: PlexClient,
    part: dict,
    stream: dict,
    window_minutes: float,
    timeout: int,
) -> tuple[bytes, str]:
    index = to_int(stream.get("index"), -1)
    if index < 0:
        return b"", "у дорожки нет индекса"
    part_key = str(part.get("key") or "").strip()
    if not part_key:
        return b"", "Plex не отдал key медиафайла"
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return b"", "ffmpeg не установлен в контейнере"
    url = part_key if part_key.startswith(("http://", "https://")) else f"{plex.base_url}{part_key}"
    headers = f"X-Plex-Token: {plex.token}\r\n"
    command = [
        ffmpeg,
        "-nostdin",
        "-v",
        "error",
        "-headers",
        headers,
        "-i",
        url,
        "-map",
        f"0:{index}",
        "-c:s",
        "srt",
        "-t",
        str(int(window_minutes * 60)),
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
        return b"", f"ffmpeg не успел за {timeout} с"
    except OSError as exc:
        return b"", f"ffmpeg: {exc}"
    if process.returncode != 0 or not process.stdout:
        stderr = (process.stderr or b"").decode("utf-8", "replace").strip()
        return b"", f"ffmpeg: {stderr[:200] or f'exit code {process.returncode}'}"
    return process.stdout, ""


def count_cues(data: bytes, max_seconds: float | None = None, codec: str = "") -> int:
    text = prepare_subtitle_bytes(data, True)
    lower = text[:8192].lower()
    if codec in {"ass", "ssa"} or b"[script info]" in lower:
        cues = 0
        for line in text.splitlines():
            stripped = line.lstrip()
            if not stripped.lower().startswith(b"dialogue:"):
                continue
            parts = stripped.split(b",", 3)
            if len(parts) < 2:
                continue
            seconds = _parse_timestamp(parts[1].decode("utf-8", "replace").strip())
            if max_seconds is None or seconds is None or seconds < max_seconds:
                cues += 1
        return cues

    if b"-->" not in text:
        # MicroDVD and unknown text formats: count blocks/lines that look like cues.
        return len(re.findall(rb"(?m)^\{\d+\}\{\d+\}", text))

    cues = 0
    for line in text.splitlines():
        if b"-->" not in line:
            continue
        start = line.split(b"-->", 1)[0].decode("utf-8", "replace").strip()
        seconds = _parse_timestamp(start)
        if max_seconds is None or seconds is None or seconds < max_seconds:
            cues += 1
    return cues


def _parse_timestamp(value: str) -> float | None:
    match = _TIME_RE.search(value)
    if not match:
        return None
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2) or 0)
    seconds = int(match.group(3) or 0)
    millis = int((match.group(4) or "0").ljust(3, "0")[:3])
    return hours * 3600 + minutes * 60 + seconds + millis / 1000.0
