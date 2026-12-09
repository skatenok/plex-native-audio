"""Configuration loading: defaults -> YAML -> environment overrides."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

import yaml

from . import __version__

DEFAULTS: dict[str, Any] = {
    "plex": {
        "url": "",
        "token": "",
        "name": "owner",
        "verify_ssl": True,
        "timeout": 30,
        # Optional list of {"name": "...", "token": "..."} for shared users.
        "user_tokens": [],
    },
    "tmdb": {
        # v3 API key (32 hex chars) or v4 read access token.
        "token": "",
        "language": "en-US",
        "cache_days": 30,
        "timeout": 20,
    },
    "opensubtitles": {
        "api_key": "",
        "username": "",
        "password": "",
        "user_agent": f"PlexNativeAudio/{__version__}",
        "timeout": 25,
    },
    "audio": {
        # keep: leave the file alone when the native track is missing
        # first: fall back to the first non-commentary track
        "fallback": "keep",
        # original: use the language detected from TMDB/Plex metadata
        # fixed: always use audio.language (e.g. ru)
        "mode": "original",
        "language": "",
        # Prefer audio tracks marked 18+/uncensored/explicit, and keep an
        # already selected such track instead of replacing it.
        "prefer_adult": True,
        # Criteria are compared left to right; higher is better.
        # index is always appended as the final tie-breaker.
        "priority": ["channels", "default", "bitrate", "index"],
        "codec_priority": [
            "truehd",
            "mlp",
            "dts-hd",
            "dts",
            "dca",
            "eac3",
            "ac3",
            "aac",
            "opus",
            "flac",
            "mp3",
        ],
    },
    "subtitles": {
        "language": "ru",
        # always: set the subtitle track for every item (including native audio)
        # foreign_only: only when the selected audio is not the subtitle language
        "mode": "always",
        "download": True,
        "accept_forced_fallback": False,
        # Plex reports externally loaded subtitles as "Unknown"; trust them
        # instead of downloading a duplicate Russian track.
        "trust_unknown": True,
        # Plex sometimes marks a full external SRT as "forced"; keep an
        # already selected forced track instead of downloading a duplicate.
        "keep_selected_forced": True,
        # Plex also labels full sidecar subtitles as "forced" when the file
        # name contains ".forced." or when the embedded flag is wrong. Fetch
        # such tracks and treat them as full when they have enough content.
        "probe_forced": True,
        # Embedded subtitles cannot be fetched via /library/streams (HTTP 501).
        # Extract them from the media file with ffmpeg when it is available.
        "probe_embedded": True,
        # If the media share is not mounted in the container, ffmpeg can read
        # the original file from Plex over HTTP (range requests required).
        "probe_http_file": True,
        # Plex may hang instead of returning 501 for embedded subtitles, so
        # keep the probe request short and fall back to ffmpeg quickly.
        "stream_probe_timeout": 4,
        "ffmpeg_timeout": 10,
        "forced_min_bytes": 8000,
        "forced_min_cues": 40,
        "forced_cues_per_minute": 4,
        # Order in which subtitle sources are tried.
        "provider_priority": ["opensubtitles", "plex"],
        # Explicit release/provider priority (e.g. Crunchyroll, SubsPlease).
        "release_priority": [],
        # Also compare the candidate release with the video filename.
        "match_release": True,
        # Use Plex's own on-demand subtitle search (same as the manual search
        # in the player) when OpenSubtitles has no result or fails.
        "plex_fallback": True,
        "plex_refresh_timeout": 90,
        # auto: write a sidecar file when the media path is mapped, otherwise upload to Plex
        # sidecar: always write next to the video
        # plex: always upload through the Plex API
        "upload_mode": "auto",
        "cooldown_days": 7,
        "convert_to_utf8": True,
        "refresh_timeout": 25,
        "min_download_bytes": 100,
    },
    "libraries": {
        "include": [],
        "exclude": [],
    },
    "paths": {
        # Host -> container path mapping, e.g. {"from": "M:\\Media", "to": "/media"}
        "mappings": [],
    },
    "language": {
        # [{"match": "Squid Game", "lang": "ko"}] or [{"guid": "tmdb://87108", "lang": "ko"}]
        "overrides": [],
        # Extra ISO-3166 alpha-2 -> ISO-639-1 entries on top of the built-in table.
        "country_map": {},
    },
    "scan": {
        "apply": False,
        "interval_minutes": 60,
        "recent_days": 0,
        "page_size": 200,
        "ignore_labels": ["PNA_IGNORE"],
        "fetch_details": "auto",  # auto | always | never
        "limit": 0,
    },
    "webui": {
        "enabled": True,
        "host": "0.0.0.0",
        "port": 8099,
        # Optional HTTP Basic password (user name is ignored, use any).
        "password": "",
    },
    "network": {
        # Some NAS/Docker setups advertise IPv6 without a working route.
        "force_ipv4": False,
        # SOCKS5 is used only for TMDB and OpenSubtitles, never for Plex.
        "socks5": {
            "address": "",  # host:port or socks5://host:port
            "username": "",
            "password": "",
        },
    },
    "media_root": "/media",
    "state_path": "/config/state.db",
    "ui_settings_path": "/config/ui-settings.yaml",
    "log_level": "INFO",
}

AUDIO_PRIORITY_FIELDS = (
    "channels",
    "default",
    "bitrate",
    "codec",
    "atmos",
    "selected",
    "index",
)


def _deep_merge(base: dict, override: dict) -> dict:
    result = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _expand(value: Any) -> Any:
    if isinstance(value, str):
        return os.path.expandvars(value)
    if isinstance(value, list):
        return [_expand(item) for item in value]
    if isinstance(value, dict):
        return {key: _expand(item) for key, item in value.items()}
    return value


def _set(cfg: dict, dotted: str, value: Any) -> None:
    node = cfg
    parts = dotted.split(".")
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value


def _as_bool(value: str) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _as_csv(value: str) -> list[str]:
    return [item.strip() for item in str(value).split(",") if item.strip()]


ENV_OVERRIDES: dict[str, tuple[str, Any]] = {
    "PLEX_URL": ("plex.url", str),
    "PLEX_TOKEN": ("plex.token", str),
    "PLEX_NAME": ("plex.name", str),
    "PLEX_VERIFY_SSL": ("plex.verify_ssl", _as_bool),
    "PLEX_TIMEOUT": ("plex.timeout", int),
    "PLEX_USER_TOKENS": ("plex.user_tokens", json.loads),
    "TMDB_TOKEN": ("tmdb.token", str),
    "TMDB_LANGUAGE": ("tmdb.language", str),
    "OPENSUBTITLES_API_KEY": ("opensubtitles.api_key", str),
    "OPENSUBTITLES_USERNAME": ("opensubtitles.username", str),
    "OPENSUBTITLES_PASSWORD": ("opensubtitles.password", str),
    "MEDIA_ROOT": ("media_root", str),
    "STATE_PATH": ("state_path", str),
    "APPLY": ("scan.apply", _as_bool),
    "SCAN_INTERVAL_MINUTES": ("scan.interval_minutes", int),
    "SCAN_RECENT_DAYS": ("scan.recent_days", int),
    "SCAN_LIMIT": ("scan.limit", int),
    "IGNORE_LABELS": ("scan.ignore_labels", _as_csv),
    "SUBTITLE_LANG": ("subtitles.language", str),
    "SUBTITLE_MODE": ("subtitles.mode", str),
    "SUBTITLE_DOWNLOAD": ("subtitles.download", _as_bool),
    "SUBTITLE_TRUST_UNKNOWN": ("subtitles.trust_unknown", _as_bool),
    "SUBTITLE_ACCEPT_FORCED_FALLBACK": ("subtitles.accept_forced_fallback", _as_bool),
    "SUBTITLE_KEEP_SELECTED_FORCED": ("subtitles.keep_selected_forced", _as_bool),
    "SUBTITLE_PROBE_FORCED": ("subtitles.probe_forced", _as_bool),
    "SUBTITLE_PROBE_EMBEDDED": ("subtitles.probe_embedded", _as_bool),
    "SUBTITLE_PROBE_HTTP_FILE": ("subtitles.probe_http_file", _as_bool),
    "SUBTITLE_STREAM_PROBE_TIMEOUT": ("subtitles.stream_probe_timeout", int),
    "SUBTITLE_FFMPEG_TIMEOUT": ("subtitles.ffmpeg_timeout", int),
    "SUBTITLE_FORCED_MIN_BYTES": ("subtitles.forced_min_bytes", int),
    "SUBTITLE_FORCED_MIN_CUES": ("subtitles.forced_min_cues", int),
    "SUBTITLE_FORCED_CUES_PER_MINUTE": ("subtitles.forced_cues_per_minute", int),
    "SUBTITLE_PROVIDER_PRIORITY": ("subtitles.provider_priority", _as_csv),
    "SUBTITLE_RELEASE_PRIORITY": ("subtitles.release_priority", _as_csv),
    "SUBTITLE_MATCH_RELEASE": ("subtitles.match_release", _as_bool),
    "SUBTITLE_PLEX_FALLBACK": ("subtitles.plex_fallback", _as_bool),
    "SUBTITLE_PLEX_REFRESH_TIMEOUT": ("subtitles.plex_refresh_timeout", int),
    "SUBTITLE_COOLDOWN_DAYS": ("subtitles.cooldown_days", int),
    "SUBTITLE_UPLOAD_MODE": ("subtitles.upload_mode", str),
    "WEBUI_ENABLED": ("webui.enabled", _as_bool),
    "WEBUI_PORT": ("webui.port", int),
    "WEBUI_PASSWORD": ("webui.password", str),
    "UI_SETTINGS_PATH": ("ui_settings_path", str),
    "AUDIO_MODE": ("audio.mode", str),
    "AUDIO_LANGUAGE": ("audio.language", str),
    "AUDIO_PREFER_ADULT": ("audio.prefer_adult", _as_bool),
    "FORCE_IPV4": ("network.force_ipv4", _as_bool),
    "SOCKS5_PROXY": ("network.socks5.address", str),
    "SOCKS5_USERNAME": ("network.socks5.username", str),
    "SOCKS5_PASSWORD": ("network.socks5.password", str),
    "LOG_LEVEL": ("log_level", str),
}


def load_dotenv(path: str | Path | None = None) -> None:
    """Load simple KEY=VALUE pairs from .env without overriding real env vars."""
    candidates: list[Path] = []
    if path:
        candidates.append(Path(path))
    env_path = os.environ.get("DOTENV_PATH")
    if env_path:
        candidates.append(Path(env_path))
    candidates.append(Path.cwd() / ".env")

    for candidate in candidates:
        if not candidate.is_file():
            continue
        try:
            lines = candidate.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip()
            if not key or key in os.environ:
                continue
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                value = value[1:-1]
            os.environ[key] = value
        return


def find_config_path(explicit: str | None = None) -> Path | None:
    if explicit:
        return Path(explicit).expanduser()
    env_path = os.environ.get("CONFIG_PATH")
    if env_path:
        return Path(env_path).expanduser()
    for candidate in (Path("/config/config.yaml"), Path("config/config.yaml")):
        if candidate.exists():
            return candidate
    return None


def load_config(explicit: str | None = None) -> dict:
    load_dotenv()
    cfg = copy.deepcopy(DEFAULTS)
    path = find_config_path(explicit)

    if path is not None:
        if not path.exists():
            raise FileNotFoundError(f"Config file not found: {path}")
        with path.open("r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle) or {}
        if not isinstance(data, dict):
            raise ValueError(f"Config file must contain a YAML mapping: {path}")
        cfg = _deep_merge(cfg, data)

    for env_name, (dotted, converter) in ENV_OVERRIDES.items():
        raw = os.environ.get(env_name)
        if raw is None or raw == "":
            continue
        try:
            value = converter(raw)
        except (ValueError, json.JSONDecodeError) as exc:
            raise ValueError(f"Invalid value for {env_name}: {raw!r} ({exc})") from exc
        _set(cfg, dotted, value)

    # Single-mapping shortcut for common Docker setups: Plex sees the library
    # at PLEX_MEDIA_PATH, while the container mounts it at MEDIA_ROOT (/media).
    plex_media_path = os.environ.get("PLEX_MEDIA_PATH", "").strip()
    if plex_media_path and not cfg["paths"].get("mappings"):
        cfg["paths"]["mappings"] = [
            {
                "from": plex_media_path,
                "to": str(cfg.get("media_root") or "/media"),
            }
        ]

    cfg = _expand(cfg)

    # Running from source outside a container should use ./config, while the
    # Docker image keeps /config (the directory exists there).
    local_defaults = os.name == "nt" or not Path("/config").exists()
    if local_defaults:
        if cfg["state_path"] == DEFAULTS["state_path"]:
            cfg["state_path"] = str(Path("config") / "state.db")
        if cfg["ui_settings_path"] == DEFAULTS["ui_settings_path"]:
            cfg["ui_settings_path"] = str(Path("config") / "ui-settings.yaml")

    # Settings changed from the web UI have the highest priority: they are
    # written to a separate file so environment variables stay usable as
    # initial defaults.
    ui_path = Path(str(cfg.get("ui_settings_path") or ""))
    if str(cfg.get("ui_settings_path") or "").strip() and ui_path.exists():
        with ui_path.open("r", encoding="utf-8") as handle:
            ui_data = yaml.safe_load(handle) or {}
        if isinstance(ui_data, dict):
            cfg = _deep_merge(cfg, ui_data)

    cfg["_config_path"] = str(path) if path else None
    return cfg


def validate_config(cfg: dict) -> list[str]:
    """Return human-readable warnings/errors. Fatal errors start with 'ERROR:'."""
    problems: list[str] = []

    if not cfg["plex"]["url"]:
        problems.append("ERROR: plex.url / PLEX_URL is not set")
    if not cfg["plex"]["token"]:
        problems.append("ERROR: plex.token / PLEX_TOKEN is not set")

    if not cfg["tmdb"]["token"]:
        problems.append(
            "WARN: tmdb.token / TMDB_TOKEN is not set - falling back to Plex country metadata only"
        )

    subs = cfg["subtitles"]
    if subs["download"] and not cfg["opensubtitles"]["api_key"]:
        problems.append(
            "WARN: opensubtitles.api_key is not set - missing Russian subtitles will not be downloaded"
        )
    if subs["download"] and cfg["opensubtitles"]["api_key"] and not cfg["opensubtitles"]["username"]:
        problems.append(
            "WARN: OpenSubtitles login is not configured - search works, downloads usually require a login"
        )
    if subs["mode"] not in {"always", "foreign_only"}:
        problems.append(f"ERROR: subtitles.mode must be 'always' or 'foreign_only', got {subs['mode']!r}")
    if cfg["audio"]["fallback"] not in {"keep", "first"}:
        problems.append(f"ERROR: audio.fallback must be 'keep' or 'first', got {cfg['audio']['fallback']!r}")
    if cfg["audio"]["mode"] not in {"original", "fixed"}:
        problems.append(f"ERROR: audio.mode must be 'original' or 'fixed', got {cfg['audio']['mode']!r}")
    if cfg["audio"]["mode"] == "fixed" and not cfg["audio"]["language"]:
        problems.append("ERROR: audio.mode is 'fixed' but audio.language is empty")
    priority = cfg["audio"].get("priority") or []
    if not isinstance(priority, list) or not priority:
        problems.append("ERROR: audio.priority must be a non-empty list")
    else:
        unknown = [item for item in priority if item not in AUDIO_PRIORITY_FIELDS]
        if unknown:
            problems.append(f"ERROR: unknown audio.priority fields: {', '.join(map(str, unknown))}")
    if not isinstance(cfg["audio"].get("codec_priority"), list):
        problems.append("ERROR: audio.codec_priority must be a list")
    if subs["upload_mode"] not in {"auto", "sidecar", "plex"}:
        problems.append(f"ERROR: subtitles.upload_mode must be auto/sidecar/plex, got {subs['upload_mode']!r}")
    try:
        if int(subs.get("cooldown_days", 7)) < 0:
            problems.append("ERROR: subtitles.cooldown_days must be 0 or greater")
    except (TypeError, ValueError):
        problems.append("ERROR: subtitles.cooldown_days must be an integer")
    for key in (
        "forced_min_bytes",
        "forced_min_cues",
        "forced_cues_per_minute",
        "stream_probe_timeout",
        "ffmpeg_timeout",
    ):
        try:
            if int(subs.get(key, 0)) < 0:
                problems.append(f"ERROR: subtitles.{key} must be 0 or greater")
        except (TypeError, ValueError):
            problems.append(f"ERROR: subtitles.{key} must be an integer")

    providers = subs.get("provider_priority") or ["opensubtitles", "plex"]
    if not isinstance(providers, list) or any(
        str(provider).lower() not in {"opensubtitles", "plex"} for provider in providers
    ):
        problems.append("ERROR: subtitles.provider_priority must contain opensubtitles/plex")
    if not isinstance(subs.get("release_priority"), list):
        problems.append("ERROR: subtitles.release_priority must be a list")

    webui = cfg.get("webui") or {}
    if not (1 <= int(webui.get("port") or 8099) <= 65535):
        problems.append("ERROR: webui.port must be between 1 and 65535")

    if not cfg["paths"]["mappings"] and subs["upload_mode"] in {"auto", "sidecar"}:
        problems.append(
            "WARN: paths.mappings is empty - sidecar subtitles cannot be written, Plex upload will be used"
        )

    socks = (cfg.get("network") or {}).get("socks5") or {}
    if socks.get("address"):
        try:
            from .network import build_socks5_url

            build_socks5_url(socks.get("address"), socks.get("username"), socks.get("password"))
        except ValueError as exc:
            problems.append(f"ERROR: network.socks5.address: {exc}")

    return problems


def get(cfg: dict, dotted: str, default: Any = None) -> Any:
    node: Any = cfg
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node
