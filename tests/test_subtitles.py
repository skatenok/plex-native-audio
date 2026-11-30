from pathlib import Path

from app.subtitles import (
    looks_like_subtitle,
    map_plex_path,
    prepare_subtitle_bytes,
    sidecar_path,
)

MAPPINGS = [
    {"from": "M:\\Media", "to": "/media"},
    {"from": "/volume1/media", "to": "/media"},
]


def test_map_windows_path():
    assert map_plex_path("M:\\Media\\Movies\\Dune (2021)\\Dune.mkv", MAPPINGS) == "/media/Movies/Dune (2021)/Dune.mkv"


def test_map_is_case_insensitive():
    assert map_plex_path("m:\\media\\show\\s01e01.mkv", MAPPINGS) == "/media/show/s01e01.mkv"


def test_map_unix_path():
    assert map_plex_path("/volume1/media/tv/a.mkv", MAPPINGS) == "/media/tv/a.mkv"


def test_map_root_and_unknown():
    assert map_plex_path("M:\\Media", MAPPINGS) == "/media"
    assert map_plex_path("D:\\Other\\a.mkv", MAPPINGS) is None


def test_sidecar_path():
    assert sidecar_path("/media/Movies/Dune.mkv", "ru") == Path("/media/Movies/Dune.ru.srt")


def test_prepare_utf8_from_cp1251():
    source = "Привет, мир".encode("cp1251")
    converted = prepare_subtitle_bytes(source)
    assert converted.decode("utf-8") == "Привет, мир"


def test_prepare_utf16():
    source = "Привет, мир".encode("utf-16")
    converted = prepare_subtitle_bytes(source)
    assert converted.decode("utf-8") == "Привет, мир"


def test_prepare_strips_bom():
    converted = prepare_subtitle_bytes(b"\xef\xbb\xbf1\n00:00:01,000 --> 00:00:02,000\nHi\n")
    assert not converted.startswith(b"\xef\xbb\xbf")


def test_looks_like_subtitle():
    valid = b"1\n00:00:01,000 --> 00:00:02,000\nHello\n" * 10
    assert looks_like_subtitle(valid) is True
    assert looks_like_subtitle(b"<html><body>blocked</body></html>" * 10) is False
    assert looks_like_subtitle(b"short") is False


def test_webvtt_is_accepted():
    vtt = b"WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nHello\n" * 10
    assert looks_like_subtitle(vtt) is True
