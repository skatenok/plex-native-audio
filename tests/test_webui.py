import copy

from app.config import DEFAULTS
from app.engine import ItemResult
from app.settings import current_settings
from app.webui import _serialize


def test_serialize_pending_item():
    result = ItemResult(
        kind="episode",
        title="Властелин колец: Кольца власти S01E06 - Рок",
        target="ru",
        audio="en (6ch, AC3) -> ru (2ch, AAC)",
        subtitles="- -> ru (SRT)",
        status="would-apply",
        rating_key="1234",
        changes=["аудио: en (6ch, AC3) → ru (2ch, AAC)"],
        show_title="Властелин колец: Кольца власти",
        season=1,
        episode=6,
    )
    row = _serialize(result, applied=False)
    assert row["rating_key"] == "1234"
    assert row["title"].endswith("S01E06 - Рок")
    assert row["changes"] == ["аудио: en (6ch, AC3) → ru (2ch, AAC)"]
    assert row["applied"] is False
    assert row["kind"] == "episode"
    assert row["show_title"] == "Властелин колец: Кольца власти"
    assert row["season"] == 1
    assert row["episode"] == 6


def test_settings_payload_shape():
    cfg = copy.deepcopy(DEFAULTS)
    settings = current_settings(cfg)
    for key in (
        "auto_apply",
        "interval_minutes",
        "recent_days",
        "audio_mode",
        "audio_language",
        "subtitle_language",
        "priority",
        "codec_priority",
    ):
        assert key in settings
