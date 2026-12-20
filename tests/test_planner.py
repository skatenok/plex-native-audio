import copy

from app.config import DEFAULTS
from app.planner import (
    build_plan,
    choose_audio,
    choose_subtitle,
    describe_stream,
    is_adult_track,
    is_atmos,
    is_forced_subtitle,
)


def cfg(**overrides):
    result = copy.deepcopy(DEFAULTS)
    for dotted, value in overrides.items():
        node = result
        parts = dotted.split("__")
        for part in parts[:-1]:
            node = node[part]
        node[parts[-1]] = value
    return result


def stream(stream_id, stream_type, language, **extra):
    data = {
        "id": str(stream_id),
        "streamType": stream_type,
        "languageCode": language,
        "index": stream_id,
    }
    data.update(extra)
    return data


def make_item(streams, media_type="movie"):
    item = {
        "ratingKey": "100",
        "type": media_type,
        "title": "Squid Game",
        "Media": [{"id": "10", "Part": [{"id": "20", "file": "/media/Squid.Game.mkv", "Stream": streams}]}],
    }
    if media_type == "episode":
        item.update({"grandparentTitle": "Squid Game", "parentIndex": 1, "index": 1})
    return item


ALL_STREAMS = [
    stream(1, 1, "und"),
    stream(2, 2, "eng", channels=6, codec="ac3"),
    stream(3, 2, "kor", channels=2, codec="aac"),
    stream(4, 2, "eng", channels=2, title="Commentary with the director"),
    stream(5, 3, "rus", codec="srt"),
    stream(6, 3, "rus", codec="srt", forced=True),
    stream(7, 3, "eng", codec="srt", hearingImpaired=True),
]


def test_choose_audio_prefers_target_and_ignores_commentary():
    audio = [s for s in ALL_STREAMS if s["streamType"] == 2]
    chosen, note = choose_audio(audio, "ko")
    assert chosen["id"] == "3"
    assert note is None


def test_video_stream_is_never_selected_as_audio():
    streams = [
        stream(1, 1, "eng", codec="h264", channels=2, bitrate=5000, default=True),
        stream(2, 2, "eng", codec="aac", channels=2, bitrate=128),
    ]
    chosen, _ = choose_audio(streams, "en")
    assert chosen["id"] == "2"
    assert chosen["codec"] == "aac"


def test_unknown_subtitle_is_trusted():
    streams = [stream(5, 3, "", codec="srt")]
    chosen, needs_download, note = choose_subtitle(streams, "ru")
    assert chosen["id"] == "5"
    assert needs_download is False
    assert "unknown" in note


def test_known_subtitle_preferred_over_unknown():
    streams = [
        stream(4, 3, "", codec="srt"),
        stream(5, 3, "rus", codec="srt"),
    ]
    chosen, needs_download, note = choose_subtitle(streams, "ru")
    assert chosen["id"] == "5"
    assert needs_download is False
    assert note is None


def test_unknown_subtitle_can_be_disabled():
    streams = [stream(5, 3, "", codec="srt")]
    chosen, needs_download, _ = choose_subtitle(streams, "ru", trust_unknown=False)
    assert chosen is None
    assert needs_download is True


def test_forced_unknown_subtitle_is_not_trusted_as_full():
    streams = [stream(5, 3, "", codec="srt", forced=True)]
    chosen, needs_download, _ = choose_subtitle(streams, "ru")
    assert chosen is None
    assert needs_download is True


def test_prefer_adult_track():
    audio = [
        stream(1, 2, "rus", channels=6, codec="ac3", title="Clean"),
        stream(2, 2, "rus", channels=6, codec="ac3", title="18+"),
    ]
    chosen, _ = choose_audio(audio, "ru", prefer_adult=True)
    assert chosen["id"] == "2"

    chosen, _ = choose_audio(audio, "ru", prefer_adult=False)
    assert chosen["id"] == "1"


def test_priority_atmos():
    audio = [
        stream(1, 2, "eng", channels=8, codec="truehd", title="TrueHD 7.1"),
        stream(2, 2, "eng", channels=6, codec="eac3", title="Dolby Atmos"),
    ]
    chosen, _ = choose_audio(audio, "en", priority=["atmos", "channels"])
    assert chosen["id"] == "2"
    assert is_atmos(chosen) is True

    chosen, _ = choose_audio(audio, "en", priority=["channels"])
    assert chosen["id"] == "1"


def test_uncensored_marker_counts_as_adult():
    audio = [stream(1, 2, "rus", channels=2, codec="aac", title="Uncensored")]
    assert is_adult_track(audio[0]) is True


def test_choose_audio_missing_target():
    audio = [s for s in ALL_STREAMS if s["streamType"] == 2]
    chosen, note = choose_audio(audio, "ja")
    assert chosen is None
    assert "not found" in note


def test_choose_audio_first_fallback():
    audio = [s for s in ALL_STREAMS if s["streamType"] == 2]
    chosen, note = choose_audio(audio, "ja", fallback="first")
    assert chosen["id"] == "2"
    assert "first track" in note


def test_russian_signs_track_is_not_full():
    signs = stream(
        6,
        3,
        "rus",
        codec="ass",
        title="Русский ASS Надписи Crunchyroll",
    )
    full = stream(
        7,
        3,
        "rus",
        codec="ass",
        title="Русский ASS Полные Crunchyroll",
    )
    chosen, needs_download, note = choose_subtitle([signs, full], "ru")
    assert chosen["id"] == "7"
    assert needs_download is False
    assert note is None


def test_english_signs_track_is_not_full():
    assert is_forced_subtitle(stream(6, 3, "eng", codec="ass", title="Signs & Songs")) is True


def test_choose_subtitle_prefers_full_text_track():
    subs = [s for s in ALL_STREAMS if s["streamType"] == 3]
    chosen, needs_download, note = choose_subtitle(subs, "ru")
    assert chosen["id"] == "5"
    assert needs_download is False
    assert note is None


def test_selected_forced_subtitle_is_kept():
    subs = [stream(6, 3, "rus", codec="srt", forced=True, selected=True)]
    chosen, needs_download, note = choose_subtitle(subs, "ru")
    assert chosen["id"] == "6"
    assert needs_download is False
    assert "selected forced" in note

    chosen, needs_download, _ = choose_subtitle(
        subs, "ru", keep_selected_forced=False
    )
    assert chosen is None
    assert needs_download is True


def test_item_has_forced_subtitle_with_full_track_also_present():
    from app.planner import item_has_forced_subtitle

    item = {
        "Media": [
            {
                "Part": [
                    {
                        "Stream": [
                            stream(6, 3, "rus", forced=True, title="Русский Forced"),
                            stream(7, 3, "rus", codec="srt", title="Русский"),
                        ]
                    }
                ]
            }
        ]
    }
    assert item_has_forced_subtitle(item, "ru") is True


def test_forced_only_triggers_download_by_default():
    subs = [stream(6, 3, "rus", forced=True)]
    chosen, needs_download, note = choose_subtitle(subs, "ru")
    assert chosen is None
    assert needs_download is True
    assert "forced" in note


def test_forced_fallback_can_be_enabled():
    subs = [stream(6, 3, "rus", forced=True)]
    chosen, needs_download, note = choose_subtitle(subs, "ru", accept_forced_fallback=True)
    assert chosen["id"] == "6"
    assert needs_download is False
    assert "forced" in note


def test_priority_default_wins_over_channels():
    audio = [
        stream(1, 2, "eng", channels=6),
        stream(2, 2, "eng", channels=2, default=True),
    ]
    chosen, _ = choose_audio(audio, "en", priority=["default", "channels"])
    assert chosen["id"] == "2"


def test_priority_selected_keeps_manual_choice():
    audio = [
        stream(1, 2, "eng", channels=8, selected=False),
        stream(2, 2, "eng", channels=2, selected=True),
    ]
    chosen, _ = choose_audio(audio, "en", priority=["selected", "channels"])
    assert chosen["id"] == "2"


def test_priority_codec_uses_codec_list():
    audio = [
        stream(1, 2, "eng", channels=8, codec="aac"),
        stream(2, 2, "eng", channels=2, codec="truehd"),
    ]
    chosen, _ = choose_audio(
        audio,
        "en",
        priority=["codec", "channels"],
        codec_priority=["truehd", "aac"],
    )
    assert chosen["id"] == "2"


def test_priority_index_first():
    audio = [
        stream(5, 2, "eng", channels=8, index=5),
        stream(1, 2, "eng", channels=2, index=1),
    ]
    chosen, _ = choose_audio(audio, "en", priority=["index"])
    assert chosen["id"] == "1"


def test_build_plan_selects_native_audio_and_russian_subs():
    plan = build_plan(make_item(ALL_STREAMS), "ko", cfg())
    assert plan.target == "ko"
    assert not plan.needs_subtitle
    part = plan.parts[0]
    assert part.audio["id"] == "3"
    assert part.subtitle["id"] == "5"


def test_build_plan_marks_missing_subtitles():
    streams = [s for s in ALL_STREAMS if s["id"] != "5"]
    plan = build_plan(make_item(streams), "ko", cfg())
    assert plan.needs_subtitle
    assert plan.parts[0].subtitle is None


def test_foreign_only_mode_skips_subtitles_for_russian_audio():
    streams = [stream(1, 1, "und"), stream(2, 2, "rus", channels=2), stream(5, 3, "rus", codec="srt")]
    plan = build_plan(make_item(streams), "ru", cfg(subtitles__mode="foreign_only"))
    assert plan.parts[0].subtitle is None
    assert plan.needs_subtitle is False


def test_unknown_language_skips_item():
    plan = build_plan(make_item(ALL_STREAMS), None, cfg())
    assert plan.parts == []
    assert "unknown" in plan.notes[0]


def test_episode_title_is_human_readable():
    plan = build_plan(make_item(ALL_STREAMS, media_type="episode"), "ko", cfg(), title="Squid Game S01E01 - Pilot")
    assert plan.title == "Squid Game S01E01 - Pilot"


def test_describe_stream():
    audio = stream(2, 2, "eng", channels=6, codec="ac3")
    assert describe_stream(audio) == "en (6ch, AC3)"
    adult = stream(3, 2, "rus", channels=6, codec="ac3", title="18+")
    assert describe_stream(adult) == "ru (6ch, AC3, 18+)"
    atmos = stream(4, 2, "eng", channels=8, codec="truehd", title="Atmos")
    assert describe_stream(atmos) == "en (8ch, TRUEHD, Atmos)"
    forced = stream(6, 3, "rus", codec="srt", forced=True)
    assert "forced" in describe_stream(forced)
    assert describe_stream(None) == "-"
