"""Validation and persistence of the settings exposed by the web UI."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from .config import AUDIO_PRIORITY_FIELDS
from .languages import canonical


class SettingsError(ValueError):
    pass


def current_settings(cfg: dict) -> dict[str, Any]:
    return {
        "auto_apply": bool(cfg["scan"]["apply"]),
        "interval_minutes": int(cfg["scan"]["interval_minutes"]),
        "recent_days": int(cfg["scan"]["recent_days"]),
        "audio_mode": str(cfg["audio"].get("mode") or "original"),
        "audio_language": str(cfg["audio"].get("language") or ""),
        "prefer_adult_tracks": bool(cfg["audio"].get("prefer_adult", True)),
        "subtitle_language": str(cfg["subtitles"].get("language") or "ru"),
        # True = subtitles even when audio is already in the subtitle language
        "subtitles_same_language": str(cfg["subtitles"].get("mode") or "always") == "always",
        "trust_unknown_subtitles": bool(cfg["subtitles"].get("trust_unknown", True)),
        "plex_subtitle_fallback": bool(cfg["subtitles"].get("plex_fallback", True)),
        "keep_selected_forced": bool(cfg["subtitles"].get("keep_selected_forced", True)),
        "subtitle_provider_priority": list(
            cfg["subtitles"].get("provider_priority") or ["opensubtitles", "plex"]
        ),
        "release_priority": list(cfg["subtitles"].get("release_priority") or []),
        "match_release": bool(cfg["subtitles"].get("match_release", True)),
        "subtitle_cooldown_days": int(cfg["subtitles"].get("cooldown_days", 7)),
        "priority": list(cfg["audio"].get("priority") or []),
        "codec_priority": list(cfg["audio"].get("codec_priority") or []),
        "ignore_labels": list(cfg["scan"].get("ignore_labels") or []),
    }


def _as_bool(value: Any, field: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in {"true", "1", "yes", "on"}:
        return True
    if isinstance(value, str) and value.lower() in {"false", "0", "no", "off"}:
        return False
    raise SettingsError(f"{field}: expected a boolean")


def _as_int(value: Any, field: str, minimum: int, maximum: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise SettingsError(f"{field}: expected an integer") from exc
    if not minimum <= number <= maximum:
        raise SettingsError(f"{field}: must be between {minimum} and {maximum}")
    return number


def _priority(value: Any) -> list[str]:
    if not isinstance(value, list) or not value:
        raise SettingsError("priority: expected a non-empty list")
    result: list[str] = []
    for item in value:
        field = str(item).strip().lower()
        if field not in AUDIO_PRIORITY_FIELDS:
            raise SettingsError(f"priority: unknown field {field!r}")
        if field not in result:
            result.append(field)
    if "index" not in result:
        result.append("index")
    return result


def _labels(value: Any) -> list[str]:
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, list):
        raise SettingsError("ignore_labels: expected a list or comma-separated string")
    result: list[str] = []
    for item in value:
        label = str(item).strip()
        if label and label not in result:
            result.append(label)
    return result


def _provider_priority(value: Any) -> list[str]:
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, list):
        raise SettingsError("subtitle_provider_priority: expected a list")
    result: list[str] = []
    for item in value:
        provider = str(item).strip().lower()
        if provider not in {"opensubtitles", "plex"}:
            raise SettingsError(f"subtitle_provider_priority: unknown provider {provider!r}")
        if provider not in result:
            result.append(provider)
    for provider in ("opensubtitles", "plex"):
        if provider not in result:
            result.append(provider)
    return result


def _release_priority(value: Any) -> list[str]:
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, list):
        raise SettingsError("release_priority: expected a list or comma-separated string")
    result: list[str] = []
    for item in value:
        term = str(item).strip()
        if term and term not in result:
            result.append(term)
    return result


def _codecs(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [part for part in value.split(",")]
    if not isinstance(value, list):
        raise SettingsError("codec_priority: expected a list")
    result: list[str] = []
    for item in value:
        codec = str(item).strip().lower()
        if codec and codec not in result:
            result.append(codec)
    return result


def validate_settings(payload: dict) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise SettingsError("payload must be a JSON object")

    subtitle_language = canonical(payload.get("subtitle_language"))
    if not subtitle_language:
        raise SettingsError("subtitle_language: unknown language code")

    audio_mode = str(payload.get("audio_mode") or "original")
    if audio_mode not in {"original", "fixed"}:
        raise SettingsError("audio_mode: expected 'original' or 'fixed'")

    audio_language = canonical(payload.get("audio_language")) or ""
    if audio_mode == "fixed" and not audio_language:
        raise SettingsError("audio_language: required when audio_mode is 'fixed'")

    return {
        "auto_apply": _as_bool(payload.get("auto_apply", False), "auto_apply"),
        "interval_minutes": _as_int(payload.get("interval_minutes"), "interval_minutes", 1, 1440),
        "recent_days": _as_int(payload.get("recent_days"), "recent_days", 0, 3650),
        "audio_mode": audio_mode,
        "audio_language": audio_language,
        "prefer_adult_tracks": _as_bool(
            payload.get("prefer_adult_tracks", True),
            "prefer_adult_tracks",
        ),
        "subtitle_language": subtitle_language,
        "subtitles_same_language": _as_bool(
            payload.get("subtitles_same_language", True),
            "subtitles_same_language",
        ),
        "trust_unknown_subtitles": _as_bool(
            payload.get("trust_unknown_subtitles", True),
            "trust_unknown_subtitles",
        ),
        "plex_subtitle_fallback": _as_bool(
            payload.get("plex_subtitle_fallback", True),
            "plex_subtitle_fallback",
        ),
        "keep_selected_forced": _as_bool(
            payload.get("keep_selected_forced", True),
            "keep_selected_forced",
        ),
        "subtitle_provider_priority": _provider_priority(
            payload.get("subtitle_provider_priority", ["opensubtitles", "plex"])
        ),
        "release_priority": _release_priority(payload.get("release_priority", [])),
        "match_release": _as_bool(
            payload.get("match_release", True),
            "match_release",
        ),
        "subtitle_cooldown_days": _as_int(
            payload.get("subtitle_cooldown_days", 7),
            "subtitle_cooldown_days",
            0,
            3650,
        ),
        "priority": _priority(payload.get("priority")),
        "codec_priority": _codecs(payload.get("codec_priority")),
        "ignore_labels": _labels(payload.get("ignore_labels", [])),
    }


def save_ui_settings(path: str | Path, values: dict[str, Any]) -> None:
    """Persist only the values owned by the web UI."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "scan": {
            "apply": values["auto_apply"],
            "interval_minutes": values["interval_minutes"],
            "recent_days": values["recent_days"],
            "ignore_labels": values["ignore_labels"],
        },
        "audio": {
            "mode": values["audio_mode"],
            "language": values["audio_language"],
            "prefer_adult": values["prefer_adult_tracks"],
            "priority": values["priority"],
            "codec_priority": values["codec_priority"],
        },
        "subtitles": {
            "language": values["subtitle_language"],
            "mode": "always" if values["subtitles_same_language"] else "foreign_only",
            "trust_unknown": values["trust_unknown_subtitles"],
            "keep_selected_forced": values["keep_selected_forced"],
            "plex_fallback": values["plex_subtitle_fallback"],
            "provider_priority": values["subtitle_provider_priority"],
            "release_priority": values["release_priority"],
            "match_release": values["match_release"],
            "cooldown_days": values["subtitle_cooldown_days"],
        },
    }
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    temporary.replace(target)


def update_settings(cfg: dict, engine: Any, payload: dict) -> dict[str, Any]:
    values = validate_settings(payload)
    save_ui_settings(cfg["ui_settings_path"], values)

    cfg["scan"]["apply"] = values["auto_apply"]
    cfg["scan"]["interval_minutes"] = values["interval_minutes"]
    cfg["scan"]["recent_days"] = values["recent_days"]
    cfg["scan"]["ignore_labels"] = values["ignore_labels"]
    cfg["audio"]["mode"] = values["audio_mode"]
    cfg["audio"]["language"] = values["audio_language"]
    cfg["audio"]["prefer_adult"] = values["prefer_adult_tracks"]
    cfg["audio"]["priority"] = values["priority"]
    cfg["audio"]["codec_priority"] = values["codec_priority"]
    cfg["subtitles"]["language"] = values["subtitle_language"]
    cfg["subtitles"]["mode"] = (
        "always" if values["subtitles_same_language"] else "foreign_only"
    )
    cfg["subtitles"]["trust_unknown"] = values["trust_unknown_subtitles"]
    cfg["subtitles"]["keep_selected_forced"] = values["keep_selected_forced"]
    cfg["subtitles"]["plex_fallback"] = values["plex_subtitle_fallback"]
    cfg["subtitles"]["provider_priority"] = values["subtitle_provider_priority"]
    cfg["subtitles"]["release_priority"] = values["release_priority"]
    cfg["subtitles"]["match_release"] = values["match_release"]
    cfg["subtitles"]["cooldown_days"] = values["subtitle_cooldown_days"]

    engine.refresh_settings()
    return current_settings(cfg)
