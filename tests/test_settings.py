import copy

import pytest

from app.config import DEFAULTS, load_config
from app.settings import SettingsError, current_settings, update_settings, validate_settings


class FakeEngine:
    def __init__(self):
        self.refreshed = 0

    def refresh_settings(self):
        self.refreshed += 1


def base_payload():
    return {
        "auto_apply": False,
        "interval_minutes": 60,
        "recent_days": 0,
        "audio_mode": "original",
        "audio_language": "",
        "prefer_adult_tracks": True,
        "subtitle_language": "ru",
        "subtitles_same_language": True,
        "trust_unknown_subtitles": True,
        "keep_selected_forced": True,
        "plex_subtitle_fallback": True,
        "subtitle_provider_priority": ["opensubtitles", "plex"],
        "release_priority": [],
        "match_release": True,
        "subtitle_cooldown_days": 7,
        "priority": ["channels", "default", "bitrate"],
        "codec_priority": ["truehd", "ac3", "aac"],
        "ignore_labels": ["PNA_IGNORE"],
    }


def test_validate_settings_appends_index():
    values = validate_settings(base_payload())
    assert values["priority"] == ["channels", "default", "bitrate", "index"]


def test_validate_settings_deduplicates_priority():
    payload = base_payload()
    payload["priority"] = ["channels", "channels", "index", "bitrate"]
    assert validate_settings(payload)["priority"] == ["channels", "index", "bitrate"]


def test_validate_settings_rejects_unknown_priority():
    payload = base_payload()
    payload["priority"] = ["channels", "magic"]
    with pytest.raises(SettingsError):
        validate_settings(payload)


def test_validate_settings_rejects_bad_interval():
    payload = base_payload()
    payload["interval_minutes"] = 0
    with pytest.raises(SettingsError):
        validate_settings(payload)


def test_fixed_audio_requires_language():
    payload = base_payload()
    payload["audio_mode"] = "fixed"
    payload["audio_language"] = ""
    with pytest.raises(SettingsError):
        validate_settings(payload)

    payload["audio_language"] = "ru"
    values = validate_settings(payload)
    assert values["audio_language"] == "ru"


def test_prefer_adult_tracks_mapping():
    payload = base_payload()
    payload["prefer_adult_tracks"] = False
    assert validate_settings(payload)["prefer_adult_tracks"] is False


def test_subtitles_same_language_maps_to_mode():
    payload = base_payload()
    payload["subtitles_same_language"] = False
    values = validate_settings(payload)
    assert values["subtitles_same_language"] is False


def test_keep_selected_forced_mapping():
    payload = base_payload()
    payload["keep_selected_forced"] = False
    assert validate_settings(payload)["keep_selected_forced"] is False


def test_subtitle_provider_and_release_priority():
    payload = base_payload()
    payload["subtitle_provider_priority"] = ["plex"]
    payload["release_priority"] = "Crunchyroll, SubsPlease, Crunchyroll"
    payload["match_release"] = False

    values = validate_settings(payload)
    assert values["subtitle_provider_priority"] == ["plex", "opensubtitles"]
    assert values["release_priority"] == ["Crunchyroll", "SubsPlease"]
    assert values["match_release"] is False


def test_plex_subtitle_fallback_mapping():
    payload = base_payload()
    payload["plex_subtitle_fallback"] = False
    assert validate_settings(payload)["plex_subtitle_fallback"] is False


def test_subtitle_cooldown_mapping():
    payload = base_payload()
    payload["subtitle_cooldown_days"] = 0
    assert validate_settings(payload)["subtitle_cooldown_days"] == 0

    payload["subtitle_cooldown_days"] = -1
    with pytest.raises(SettingsError):
        validate_settings(payload)


def test_trust_unknown_subtitles_mapping():
    payload = base_payload()
    payload["trust_unknown_subtitles"] = False
    values = validate_settings(payload)
    assert values["trust_unknown_subtitles"] is False


def test_codec_priority_accepts_comma_string():
    payload = base_payload()
    payload["codec_priority"] = "truehd, ac3, , aac"
    assert validate_settings(payload)["codec_priority"] == ["truehd", "ac3", "aac"]


def test_update_settings_mutates_cfg_and_persists(tmp_path):
    cfg = copy.deepcopy(DEFAULTS)
    cfg["ui_settings_path"] = str(tmp_path / "ui-settings.yaml")
    engine = FakeEngine()
    payload = base_payload()
    payload["auto_apply"] = True
    payload["interval_minutes"] = 15
    payload["recent_days"] = 3
    payload["audio_mode"] = "fixed"
    payload["audio_language"] = "ja"
    payload["subtitle_language"] = "ru"
    payload["priority"] = ["default", "channels"]
    payload["ignore_labels"] = ["SKIP_ME", "PNA_IGNORE"]
    payload["subtitles_same_language"] = False
    payload["trust_unknown_subtitles"] = False
    payload["prefer_adult_tracks"] = False
    payload["subtitle_cooldown_days"] = 0
    payload["plex_subtitle_fallback"] = False
    payload["keep_selected_forced"] = False
    payload["subtitle_provider_priority"] = ["plex"]
    payload["release_priority"] = ["Crunchyroll"]
    payload["match_release"] = False

    result = update_settings(cfg, engine, payload)

    assert result["auto_apply"] is True
    assert cfg["scan"]["apply"] is True
    assert cfg["scan"]["interval_minutes"] == 15
    assert cfg["scan"]["recent_days"] == 3
    assert cfg["audio"]["mode"] == "fixed"
    assert cfg["audio"]["language"] == "ja"
    assert cfg["audio"]["priority"] == ["default", "channels", "index"]
    assert cfg["audio"]["prefer_adult"] is False
    assert cfg["scan"]["ignore_labels"] == ["SKIP_ME", "PNA_IGNORE"]
    assert cfg["subtitles"]["mode"] == "foreign_only"
    assert cfg["subtitles"]["trust_unknown"] is False
    assert cfg["subtitles"]["cooldown_days"] == 0
    assert cfg["subtitles"]["plex_fallback"] is False
    assert cfg["subtitles"]["keep_selected_forced"] is False
    assert cfg["subtitles"]["provider_priority"] == ["plex", "opensubtitles"]
    assert cfg["subtitles"]["release_priority"] == ["Crunchyroll"]
    assert cfg["subtitles"]["match_release"] is False
    assert engine.refreshed == 1
    assert (tmp_path / "ui-settings.yaml").exists()


def test_ui_settings_override_environment(tmp_path, monkeypatch):
    ui_file = tmp_path / "ui-settings.yaml"
    ui_file.write_text(
        "scan:\n  apply: true\n  interval_minutes: 5\nsubtitles:\n  language: en\n",
        encoding="utf-8",
    )
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        f"ui_settings_path: {ui_file.as_posix()}\nplex:\n  url: http://plex\n  token: x\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("APPLY", "false")
    monkeypatch.setenv("SCAN_INTERVAL_MINUTES", "60")

    cfg = load_config(str(config_file))
    assert cfg["scan"]["apply"] is True
    assert cfg["scan"]["interval_minutes"] == 5
    assert cfg["subtitles"]["language"] == "en"


def test_current_settings_roundtrip():
    cfg = copy.deepcopy(DEFAULTS)
    settings = current_settings(cfg)
    assert settings["subtitle_language"] == "ru"
    assert settings["priority"] == ["channels", "default", "bitrate", "index"]
    assert settings["auto_apply"] is False
    assert settings["ignore_labels"] == ["PNA_IGNORE"]
    assert settings["subtitles_same_language"] is True
    assert settings["trust_unknown_subtitles"] is True
    assert settings["prefer_adult_tracks"] is True
    assert settings["subtitle_cooldown_days"] == 7
    assert settings["plex_subtitle_fallback"] is True
    assert settings["keep_selected_forced"] is True
    assert settings["subtitle_provider_priority"] == ["opensubtitles", "plex"]
    assert settings["release_priority"] == []
    assert settings["match_release"] is True
