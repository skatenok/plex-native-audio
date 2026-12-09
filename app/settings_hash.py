"""Fingerprint helpers for processed-title bookkeeping."""

from __future__ import annotations

import hashlib
import json

from .util import to_int

# Bump this when track/subtitle selection rules change, so already processed
# items are evaluated once with the new logic.
SELECTION_RULES_VERSION = 3


def settings_fingerprint(cfg: dict) -> str:
    """Hash of the settings that affect track selection.

    When the user changes language/priority/etc., the fingerprint changes and
    previously processed titles are evaluated again.
    """
    data = {
        "audio": {
            key: cfg["audio"].get(key)
            for key in ("mode", "language", "fallback", "priority", "codec_priority", "prefer_adult")
        },
        "subtitles": {
            key: cfg["subtitles"].get(key)
            for key in (
                "language",
                "mode",
                "download",
                "accept_forced_fallback",
                "trust_unknown",
                "keep_selected_forced",
                "probe_forced",
                "probe_embedded",
                "probe_http_file",
                "stream_probe_timeout",
                "ffmpeg_timeout",
                "forced_min_bytes",
                "forced_min_cues",
                "forced_cues_per_minute",
                "plex_fallback",
                "provider_priority",
                "release_priority",
                "match_release",
            )
        },
        "language": cfg.get("language") or {},
        "users": [
            entry.get("token")
            for entry in cfg["plex"].get("user_tokens") or []
            if isinstance(entry, dict)
        ],
        "rules_version": SELECTION_RULES_VERSION,
    }
    payload = json.dumps(data, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def fingerprint_item(item: dict, settings_hash: str) -> str:
    """Fingerprint of one Plex item, used to detect file/metadata changes."""
    return f"{settings_hash}:{to_int(item.get('updatedAt'))}"
