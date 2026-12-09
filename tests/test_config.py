import os

from app.config import DEFAULTS, load_config, load_dotenv, validate_config


def test_defaults_are_independent():
    assert DEFAULTS["subtitles"]["language"] == "ru"
    assert DEFAULTS["scan"]["apply"] is False


def test_yaml_deep_merge(tmp_path):
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        "plex:\n  url: http://plex:32400\n  token: abc\nsubtitles:\n  mode: foreign_only\n",
        encoding="utf-8",
    )
    cfg = load_config(str(config_file))
    assert cfg["plex"]["url"] == "http://plex:32400"
    assert cfg["plex"]["token"] == "abc"
    assert cfg["subtitles"]["mode"] == "foreign_only"
    # untouched defaults survive
    assert cfg["subtitles"]["language"] == "ru"
    assert cfg["scan"]["interval_minutes"] == 60


def test_env_overrides_yaml(tmp_path, monkeypatch):
    config_file = tmp_path / "config.yaml"
    config_file.write_text("plex:\n  url: http://from-yaml\n", encoding="utf-8")
    monkeypatch.setenv("PLEX_URL", "http://from-env")
    monkeypatch.setenv("APPLY", "true")
    monkeypatch.setenv("IGNORE_LABELS", "A,B")
    cfg = load_config(str(config_file))
    assert cfg["plex"]["url"] == "http://from-env"
    assert cfg["scan"]["apply"] is True
    assert cfg["scan"]["ignore_labels"] == ["A", "B"]


def test_plex_media_path_shortcut(tmp_path, monkeypatch):
    config_file = tmp_path / "config.yaml"
    config_file.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("PLEX_MEDIA_PATH", "/mnt/share/Serials")
    cfg = load_config(str(config_file))

    assert cfg["paths"]["mappings"] == [
        {"from": "/mnt/share/Serials", "to": cfg["media_root"]}
    ]


def test_socks5_env_overrides(tmp_path, monkeypatch):
    config_file = tmp_path / "config.yaml"
    config_file.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("SOCKS5_PROXY", "proxy:1080")
    monkeypatch.setenv("SOCKS5_USERNAME", "user")
    monkeypatch.setenv("SOCKS5_PASSWORD", "secret")
    cfg = load_config(str(config_file))
    assert cfg["network"]["socks5"]["address"] == "proxy:1080"
    assert cfg["network"]["socks5"]["username"] == "user"
    assert cfg["network"]["socks5"]["password"] == "secret"


def test_socks5_validation(tmp_path, monkeypatch):
    config_file = tmp_path / "config.yaml"
    config_file.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("SOCKS5_PROXY", "http://proxy:8080")
    cfg = load_config(str(config_file))
    problems = validate_config(cfg)
    assert any("network.socks5" in problem for problem in problems)


def test_load_dotenv(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comment\n"
        "PLEX_URL=http://from-dotenv\n"
        'SUBTITLE_LANG="en"\n'
        "export APPLY=true\n"
        "IGNORE_LABELS=A, B\n",
        encoding="utf-8",
    )
    for name in ("PLEX_URL", "SUBTITLE_LANG", "APPLY", "IGNORE_LABELS"):
        monkeypatch.delenv(name, raising=False)

    load_dotenv(env_file)

    assert os.environ["PLEX_URL"] == "http://from-dotenv"
    assert os.environ["SUBTITLE_LANG"] == "en"
    assert os.environ["APPLY"] == "true"
    assert os.environ["IGNORE_LABELS"] == "A, B"


def test_dotenv_does_not_override_real_env(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("PLEX_URL=http://from-dotenv\n", encoding="utf-8")
    monkeypatch.setenv("PLEX_URL", "http://from-system")

    load_dotenv(env_file)

    assert os.environ["PLEX_URL"] == "http://from-system"


def test_missing_config_file_raises(tmp_path):
    import pytest

    with pytest.raises(FileNotFoundError):
        load_config(str(tmp_path / "missing.yaml"))
