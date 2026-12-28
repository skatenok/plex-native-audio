import copy
import logging

from app.config import DEFAULTS
from app.engine import Engine
from app.metadata import Target
from app.opensubtitles import Candidate


class FakePlex:
    def __init__(self):
        self.calls = []

    def set_streams(self, part_id, audio_stream_id=None, subtitle_stream_id=None, token=None):
        self.calls.append(
            {
                "part_id": str(part_id),
                "audio": None if audio_stream_id is None else str(audio_stream_id),
                "subtitle": None if subtitle_stream_id is None else str(subtitle_stream_id),
                "token": token,
            }
        )

    def search_subtitles(self, rating_key, language):
        return []

    def download_subtitle(self, rating_key, stream_key, **kwargs):
        pass


class FakeState:
    def __init__(self):
        self.decisions = []
        self.processed = {}
        self.excluded = set()
        self.checks = {}

    def record_decision(self, **kwargs):
        self.decisions.append(kwargs)

    def subtitle_allowed(self, rating_key, cooldown_days):
        return True

    def subtitle_cooldown_remaining(self, rating_key, cooldown_days):
        return 0

    def mark_subtitle_attempt(self, rating_key, result):
        pass

    def is_processed(self, rating_key, fingerprint):
        return self.processed.get(str(rating_key)) == fingerprint

    def is_processed_any(self, rating_key, fingerprints):
        return self.processed.get(str(rating_key)) in fingerprints

    def mark_processed(self, rating_key, fingerprint, status):
        self.processed[str(rating_key)] = fingerprint

    def is_excluded(self, rating_key):
        return str(rating_key) in self.excluded

    def mark_excluded(self, rating_key, title=None):
        self.excluded.add(str(rating_key))

    def get_subtitle_check(self, rating_key):
        return self.checks.get(str(rating_key))


class FakeSubtitles:
    available = False
    can_download = False


def make_engine():
    cfg = copy.deepcopy(DEFAULTS)
    cfg["plex"]["user_tokens"] = []
    engine = Engine(cfg, FakePlex(), resolver=None, os_client=FakeSubtitles(), state=FakeState())
    return engine


def stream(stream_id, stream_type, language, **extra):
    data = {
        "id": str(stream_id),
        "streamType": stream_type,
        "languageCode": language,
        "index": stream_id,
    }
    data.update(extra)
    return data


def item(subtitle_selected=False):
    streams = [
        stream(1, 1, "und"),
        stream(2, 2, "eng", channels=6),
        stream(3, 2, "kor", channels=2, selected=True),
        stream(5, 3, "rus", codec="srt", selected=subtitle_selected),
    ]
    return {
        "ratingKey": "100",
        "type": "movie",
        "title": "Squid Game",
        "Media": [{"id": "10", "Part": [{"id": "20", "file": "/media/a.mkv", "Stream": streams}]}],
    }


def test_process_applies_streams():
    engine = make_engine()
    result = engine._process(item(), Target(lang="ko", source="test"), apply=True)
    assert result.status == "applied"
    assert engine.plex.calls == [{"part_id": "20", "audio": "3", "subtitle": "5", "token": None}]
    assert engine.state.decisions[0]["rating_key"] == "100"


def test_process_is_idempotent():
    engine = make_engine()
    result = engine._process(item(subtitle_selected=True), Target(lang="ko", source="test"), apply=True)
    assert result.status == "ok"
    assert engine.plex.calls == []


def test_dry_run_does_not_change_anything():
    engine = make_engine()
    result = engine._process(item(), Target(lang="ko", source="test"), apply=False)
    assert result.status == "would-apply"
    assert engine.plex.calls == []


def test_missing_subtitles_reported_without_download():
    engine = make_engine()
    data = item()
    del data["Media"][0]["Part"][0]["Stream"][3]
    result = engine._process(data, Target(lang="ko", source="test"), apply=True)
    assert result.status == "subs-missing"
    # audio is already correct, so there is nothing to change without subtitles
    assert engine.plex.calls == []


def test_apply_logs_title_and_changes(caplog):
    engine = make_engine()
    with caplog.at_level(logging.INFO, logger="app.engine"):
        engine._process(item(), Target(lang="ko", source="tmdb:original_language"), apply=True)

    messages = [record.getMessage() for record in caplog.records]
    applied = next(message for message in messages if message.startswith("APPLIED"))
    assert "Squid Game" in applied
    assert "ko" in applied
    assert "audio:" in applied
    assert "subs:" in applied


def test_dry_run_logs_plan_with_title(caplog):
    engine = make_engine()
    with caplog.at_level(logging.INFO, logger="app.engine"):
        engine._process(item(), Target(lang="ko", source="tmdb:original_language"), apply=False)

    messages = [record.getMessage() for record in caplog.records]
    assert any(message.startswith("PLAN") and "Squid Game" in message for message in messages)


def test_no_plan_log_when_nothing_changes(caplog):
    engine = make_engine()
    with caplog.at_level(logging.INFO, logger="app.engine"):
        result = engine._process(item(subtitle_selected=True), Target(lang="ko", source="test"), apply=False)

    assert result.status == "ok"
    messages = [record.getMessage() for record in caplog.records]
    assert not any(message.startswith("PLAN") for message in messages)


def test_fixed_audio_language_overrides_native():
    engine = make_engine()
    engine.cfg["audio"]["mode"] = "fixed"
    engine.cfg["audio"]["language"] = "en"
    result = engine._process(item(), Target(lang="ko", source="tmdb:original_language"), apply=True)
    assert result.target == "en"
    assert engine.plex.calls[0]["audio"] == "2"
    assert any(change.startswith("аудио:") for change in result.changes)


def test_changes_describe_pending_subtitles():
    engine = make_engine()
    result = engine._process(item(), Target(lang="ko", source="test"), apply=False)
    # Korean audio is already selected, only the subtitle track changes.
    assert not any("аудио:" in change for change in result.changes)
    assert any("субтитры:" in change for change in result.changes)


def test_full_subtitle_check_marks_forced_track_as_full():
    data = item(subtitle_selected=True)
    data["Media"][0]["Part"][0]["Stream"][3]["forced"] = True
    engine = make_engine()
    engine.cfg["subtitles"]["keep_selected_forced"] = False
    engine.state.checks["100"] = {
        "result": "full",
        "cues": 300,
        "detail": "300 реплик",
    }

    result = engine._process(data, Target(lang="ko", source="test"), apply=True)

    assert result.status == "ok"
    assert result.forced_check == "full"
    assert result.has_forced is True


def test_mark_ignored_skips_item_without_plex_apply():
    engine = make_engine()
    assert engine._is_processed(item()) is False
    assert engine.mark_ignored(["100"]) == 1
    assert engine._is_processed(item()) is True
    # Exclusions survive settings changes.
    engine.cfg["subtitles"]["language"] = "en"
    engine.refresh_settings()
    assert engine._is_processed(item()) is True


class PlexSubtitleFallback(FakePlex):
    def __init__(self, before, after):
        super().__init__()
        self.before = before
        self.after = after
        self.downloaded = False
        self.downloads = []
        self.searches = []
        self.refreshes = 0

    def item(self, rating_key):
        return self.after if self.downloaded else self.before

    def refresh(self, rating_key, force=True):
        self.refreshes += 1

    def search_subtitles(self, rating_key, language):
        self.searches.append(language)
        return [
            {
                "key": "/library/streams/99",
                "languageCode": "rus",
                "codec": "srt",
                "displayTitle": "Russian (SRT)",
            }
        ]

    def download_subtitle(self, rating_key, stream_key, **kwargs):
        self.downloads.append(stream_key)
        self.downloaded = True


def test_plex_subtitle_fallback_when_opensubtitles_unavailable():
    before = item()
    del before["Media"][0]["Part"][0]["Stream"][3]
    after = copy.deepcopy(before)
    after["Media"][0]["Part"][0]["Stream"].append(stream(9, 3, "rus", codec="srt"))

    cfg = copy.deepcopy(DEFAULTS)
    cfg["plex"]["user_tokens"] = []
    cfg["subtitles"]["plex_fallback"] = True
    plex = PlexSubtitleFallback(before, after)
    engine = Engine(cfg, plex, resolver=None, os_client=FakeSubtitles(), state=FakeState())

    result = engine._process(before, Target(lang="ko", source="test"), apply=True)

    assert plex.downloads == ["/library/streams/99"]
    assert plex.searches == ["ru"]
    # Plex indexed the subtitle immediately, so no forced refresh is needed.
    assert plex.refreshes == 0
    assert result.status == "downloaded+applied"


def test_plex_search_retries_with_three_letter_language():
    before = item()
    del before["Media"][0]["Part"][0]["Stream"][3]
    after = copy.deepcopy(before)
    after["Media"][0]["Part"][0]["Stream"].append(stream(9, 3, "rus", codec="srt"))

    class RetryInIso3(PlexSubtitleFallback):
        def search_subtitles(self, rating_key, language):
            results = super().search_subtitles(rating_key, language)
            return results if language == "rus" else []

    cfg = copy.deepcopy(DEFAULTS)
    cfg["plex"]["user_tokens"] = []
    cfg["subtitles"]["plex_fallback"] = True
    plex = RetryInIso3(before, after)
    engine = Engine(cfg, plex, resolver=None, os_client=FakeSubtitles(), state=FakeState())

    result = engine._process(before, Target(lang="ko", source="test"), apply=True)

    assert plex.searches == ["ru", "rus"]
    assert plex.downloads == ["/library/streams/99"]
    assert result.status == "downloaded+applied"


def test_quota_flag_skips_opensubtitles_for_rest_of_scan():
    before = item()
    del before["Media"][0]["Part"][0]["Stream"][3]
    after = copy.deepcopy(before)
    after["Media"][0]["Part"][0]["Stream"].append(stream(9, 3, "rus", codec="srt"))

    class NeverSearch(FakeSubtitles):
        available = True
        can_download = True

        def search(self, **kwargs):
            raise AssertionError("OpenSubtitles must be skipped after quota error")

    cfg = copy.deepcopy(DEFAULTS)
    cfg["plex"]["user_tokens"] = []
    cfg["subtitles"]["plex_fallback"] = True
    plex = PlexSubtitleFallback(before, after)
    engine = Engine(cfg, plex, resolver=None, os_client=NeverSearch(), state=FakeState())
    engine._os_quota_exhausted = True

    result = engine._process(before, Target(lang="ko", source="test"), apply=True)

    assert plex.downloads == ["/library/streams/99"]
    assert result.status == "downloaded+applied"


def test_cooldown_still_allows_plex_subtitles():
    before = item()
    del before["Media"][0]["Part"][0]["Stream"][3]
    after = copy.deepcopy(before)
    after["Media"][0]["Part"][0]["Stream"].append(stream(9, 3, "rus", codec="srt"))

    class CooldownState(FakeState):
        def subtitle_allowed(self, rating_key, cooldown_days):
            return False

        def subtitle_cooldown_remaining(self, rating_key, cooldown_days):
            return 86400

    class NeverSearch(FakeSubtitles):
        available = True
        can_download = True

        def search(self, **kwargs):
            raise AssertionError("OpenSubtitles must be skipped during cooldown")

    cfg = copy.deepcopy(DEFAULTS)
    cfg["plex"]["user_tokens"] = []
    cfg["subtitles"]["plex_fallback"] = True
    plex = PlexSubtitleFallback(before, after)
    engine = Engine(cfg, plex, resolver=None, os_client=NeverSearch(), state=CooldownState())

    result = engine._process(before, Target(lang="ko", source="test"), apply=True)

    assert plex.downloads == ["/library/streams/99"]
    assert result.status == "downloaded+applied"


def test_plex_subtitle_not_indexed_is_not_marked_applied():
    before = item()
    del before["Media"][0]["Part"][0]["Stream"][3]
    after = copy.deepcopy(before)  # Plex has not indexed the subtitle yet
    after["Media"][0]["Part"][0]["Stream"].append(stream(9, 3, "rus", codec="srt"))
    # Return the unindexed item even after the download request.
    after_without_subtitle = copy.deepcopy(before)

    class NotIndexed(PlexSubtitleFallback):
        def item(self, rating_key):
            return after_without_subtitle

    cfg = copy.deepcopy(DEFAULTS)
    cfg["plex"]["user_tokens"] = []
    cfg["subtitles"]["plex_fallback"] = True
    cfg["subtitles"]["plex_refresh_timeout"] = 0
    plex = NotIndexed(before, after)
    engine = Engine(cfg, plex, resolver=None, os_client=FakeSubtitles(), state=FakeState())

    result = engine._process(before, Target(lang="ko", source="test"), apply=True)

    assert plex.downloads == ["/library/streams/99"]
    assert result.status == "subs-missing"


def test_plex_subtitle_forced_mislabel_is_trusted():
    before = item()
    del before["Media"][0]["Part"][0]["Stream"][3]
    after = copy.deepcopy(before)
    after["Media"][0]["Part"][0]["Stream"].append(
        stream(9, 3, "rus", codec="srt", forced=True)
    )

    cfg = copy.deepcopy(DEFAULTS)
    cfg["plex"]["user_tokens"] = []
    cfg["subtitles"]["plex_fallback"] = True
    plex = PlexSubtitleFallback(before, after)
    engine = Engine(cfg, plex, resolver=None, os_client=FakeSubtitles(), state=FakeState())

    result = engine._process(before, Target(lang="ko", source="test"), apply=True)

    assert result.status == "downloaded+applied"
    assert engine.plex.calls[-1]["subtitle"] == "9"


def test_plex_candidates_keep_plex_order_over_popularity_score():
    engine = make_engine()
    results = [
        {
            "key": "/library/streams/1",
            "title": "Ghosts_(S03E04)_FOCS_RUS_SUB-orig",
            "languageCode": "rus",
            "codec": "srt",
            "score": "414",
            "sourceKey": "/library/streams/7069128",
        },
        {
            "key": "/library/streams/2",
            "title": "Dark.S03E04.GERMAN.1080p.NF.WEBRip.DDP5.1.x264-GHOSTS",
            "languageCode": "rus",
            "codec": "srt",
            "score": "1159",
        },
    ]

    usable = engine.subtitles._plex_usable_candidates(
        results,
        "Призраки S03E04",
        "Ghosts.S03E04.1080p.WEB-DL.RGzsRutracker",
    )

    assert [stream["key"] for stream in usable] == [
        "/library/streams/1",
        "/library/streams/2",
    ]


class PlexProviderSubtitleFallback(PlexSubtitleFallback):
    def __init__(self, before, after, data):
        super().__init__(before, after)
        self.data = data
        self.uploads = []

    def search_subtitles(self, rating_key, language):
        self.searches.append(language)
        return [
            {
                "key": "/library/streams/99",
                "sourceKey": "/library/streams/7069128",
                "languageCode": "rus",
                "codec": "srt",
                "title": "Ghosts_(S03E04)_FOCS_RUS_SUB-orig",
                "score": "414",
            }
        ]

    def upload_subtitle(self, rating_key, data, language, filename):
        self.uploads.append(
            {
                "rating_key": rating_key,
                "language": language,
                "filename": filename,
                "size": len(data),
            }
        )
        self.downloaded = True


def test_plex_provider_subtitle_is_uploaded_without_server_download():
    before = item()
    del before["Media"][0]["Part"][0]["Stream"][3]
    after = copy.deepcopy(before)
    after["Media"][0]["Part"][0]["Stream"].append(stream(9, 3, "rus", codec="srt"))
    data = b"1\n00:00:01,000 --> 00:00:02,000\nHello\n" * 10

    cfg = copy.deepcopy(DEFAULTS)
    cfg["plex"]["user_tokens"] = []
    cfg["subtitles"]["plex_fallback"] = True
    cfg["subtitles"]["upload_mode"] = "plex"
    plex = PlexProviderSubtitleFallback(before, after, data)
    engine = Engine(cfg, plex, resolver=None, os_client=FakeSubtitles(), state=FakeState())
    engine.subtitles._download_plex_provider_subtitle = lambda stream: data

    result = engine._process(before, Target(lang="ko", source="test"), apply=True)

    assert plex.uploads == [
        {
            "rating_key": "100",
            "language": "ru",
            "filename": "a.ru.srt",
            "size": len(data),
        }
    ]
    assert plex.downloads == []
    assert result.status == "downloaded+applied"


class FakeHttpResponse:
    def __init__(self, status_code, headers=None, content=b""):
        self.status_code = status_code
        self.headers = headers or {}
        self.content = content
        self.ok = 200 <= status_code < 400


class FakeHttpSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        return self.responses.pop(0)


def test_plex_provider_fetch_does_not_leak_plex_token_to_opensubtitles():
    engine = make_engine()
    engine.cfg["plex"]["token"] = "secret-plex-token"
    srt = b"1\n00:00:01,000 --> 00:00:02,000\nHello\n" * 10
    session = FakeHttpSession(
        [
            FakeHttpResponse(
                302,
                {"Location": "https://www.opensubtitles.com/download/abc/test.srt"},
            ),
            FakeHttpResponse(200, content=srt),
        ]
    )
    engine.subtitles._subtitle_download_session = lambda: session

    data = engine.subtitles._download_plex_provider_subtitle(
        {"sourceKey": "/library/streams/7069128", "title": "test"}
    )

    assert data == srt
    assert session.calls[0]["url"] == "https://metadata.provider.plex.tv/library/streams/7069128"
    assert session.calls[0]["headers"]["X-Plex-Token"] == "secret-plex-token"
    assert session.calls[0]["allow_redirects"] is False
    assert session.calls[1]["url"] == "https://www.opensubtitles.com/download/abc/test.srt"
    assert "X-Plex-Token" not in session.calls[1]["headers"]


def test_unknown_language_is_skipped():
    engine = make_engine()
    result = engine._process(item(), Target(lang=None, source="unknown"), apply=True)
    assert result.status == "no-language"
    assert engine.plex.calls == []


class FakeDownloader:
    available = True
    can_download = True

    def __init__(self):
        self.searches = []

    def search(self, **kwargs):
        self.searches.append(kwargs)
        return [
            Candidate(
                file_id=42,
                language="ru",
                format="srt",
                downloads=100,
                hash_match=False,
                forced=False,
                hearing_impaired=False,
                release="test",
                score=10,
            )
        ]

    def download(self, file_id):
        assert file_id == 42
        return (b"1\n00:00:01,000 --> 00:00:02,000\nHello\n" * 10, "test.srt")


class RefreshingPlex(FakePlex):
    def __init__(self, before, after):
        super().__init__()
        self.before = before
        self.after = after
        self.refreshed = False
        self.uploads = []

    def item(self, rating_key):
        return self.after if self.refreshed else self.before

    def refresh(self, rating_key, force=True):
        self.refreshed = True

    def upload_subtitle(self, rating_key, data, language, filename):
        self.uploads.append(
            {"rating_key": rating_key, "language": language, "filename": filename, "size": len(data)}
        )


def test_downloads_subtitle_and_writes_sidecar(tmp_path):
    before = item()
    del before["Media"][0]["Part"][0]["Stream"][3]

    after = copy.deepcopy(before)
    after["Media"][0]["Part"][0]["Stream"].append(
        stream(9, 3, "rus", codec="srt", selected=False)
    )
    video = tmp_path / "a.mkv"
    video.write_bytes(b"video" * 100)

    cfg = copy.deepcopy(DEFAULTS)
    cfg["plex"]["user_tokens"] = []
    cfg["paths"]["mappings"] = [{"from": "/media", "to": str(tmp_path)}]
    downloader = FakeDownloader()
    plex = RefreshingPlex(before, after)
    engine = Engine(cfg, plex, resolver=None, os_client=downloader, state=FakeState())

    result = engine._process(before, Target(lang="ko", source="test"), apply=True)

    sidecar = tmp_path / "a.ru.srt"
    assert sidecar.exists()
    assert sidecar.read_text(encoding="utf-8").startswith("1\n")
    assert downloader.searches[0]["imdb_id"] is None
    assert downloader.searches[0]["language"] == "ru"
    assert result.status == "downloaded+applied"
    assert plex.calls[-1]["subtitle"] == "9"


def test_missing_mapped_video_falls_back_to_plex_upload(tmp_path):
    before = item()
    del before["Media"][0]["Part"][0]["Stream"][3]
    after = copy.deepcopy(before)
    after["Media"][0]["Part"][0]["Stream"].append(stream(9, 3, "rus", codec="srt"))

    cfg = copy.deepcopy(DEFAULTS)
    cfg["plex"]["user_tokens"] = []
    # The mapping points at the right folder, but the video file is not there:
    # for example MEDIA_PATH points to the wrong host folder.
    cfg["paths"]["mappings"] = [{"from": "/media", "to": str(tmp_path)}]
    plex = RefreshingPlex(before, after)
    engine = Engine(cfg, plex, resolver=None, os_client=FakeDownloader(), state=FakeState())

    result = engine._process(before, Target(lang="ko", source="test"), apply=True)

    assert not (tmp_path / "a.ru.srt").exists()
    assert len(plex.uploads) == 1
    assert plex.uploads[0]["language"] == "ru"
    assert result.status == "downloaded+applied"
