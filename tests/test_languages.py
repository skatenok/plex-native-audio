from app.languages import (
    canonical,
    country_language,
    language_matches,
    language_name,
    stream_language,
    to_iso3,
)


def test_canonical_handles_plex_and_tmdb_codes():
    assert canonical("rus") == "ru"
    assert canonical("ru") == "ru"
    assert canonical("eng") == "en"
    assert canonical("chi") == "zh"
    assert canonical("zho") == "zh"
    assert canonical("ja-JP") == "ja"
    assert canonical("unknown") is None
    assert canonical("") is None


def test_stream_language_prefers_language_code():
    assert stream_language({"languageCode": "jpn", "language": "English"}) == "ja"
    assert stream_language({"languageTag": "ru"}) == "ru"


def test_stream_language_parses_localised_names():
    assert stream_language({"language": "Russian (Русский)"}) == "ru"
    assert stream_language({"language": "Japanese (日本語)"}) == "ja"


def test_stream_language_ignores_unknown():
    assert stream_language({"language": "Unknown"}) is None
    assert stream_language({}) is None


def test_stream_language_falls_back_to_title():
    assert (
        stream_language(
            {"language": "Unknown", "title": "Русский Принудительно (SRT)"}
        )
        == "ru"
    )
    assert stream_language({"title": "English (SDH)"}) == "en"
    assert stream_language({"title": "Español (SRT)"}) == "es"
    assert stream_language({"title": "Signs & Songs"}) is None


def test_country_mapping():
    assert country_language("United States of America") == "en"
    assert country_language("USA") == "en"
    assert country_language("UK") == "en"
    assert country_language("Japan") == "ja"
    assert country_language("KR") == "ko"
    assert country_language("Soviet Union") == "ru"
    assert country_language("Nowhere") is None


def test_country_mapping_overrides():
    assert country_language("Japan", {"JP": "en"}) == "en"
    assert country_language("JP", {"jp": "ru"}) == "ru"


def test_language_matches():
    assert language_matches("rus", "ru")
    assert language_matches("jpn", "ja")
    assert not language_matches("eng", "ru")
    assert not language_matches(None, "ru")


def test_language_name():
    assert language_name("ru") == "Russian"
    assert language_name("zzz") == "ZZZ"


def test_to_iso3_matches_plex_codes():
    assert to_iso3("ru") == "rus"
    assert to_iso3("eng") == "eng"
    assert to_iso3("zh") in {"chi", "zho"}
    assert to_iso3("zz") is None
    assert to_iso3(None) is None
