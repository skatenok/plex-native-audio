import copy

from app.config import DEFAULTS
from app.engine import Engine
from app.metadata import Target
from app.subtitle_probe import probe_forced_subtitles


def stream(stream_id, stream_type, language, **extra):
    data = {
        "id": str(stream_id),
        "streamType": stream_type,
        "languageCode": language,
        "index": stream_id,
    }
    data.update(extra)
    return data


def forced_item():
    return {
        "ratingKey": "42",
        "type": "episode",
        "title": "Мы — его кровь",
        "grandparentTitle": "Легенда о Vox Machina",
        "parentIndex": 4,
        "index": 6,
        "Media": [
            {
                "Part": [
                    {
                        "id": "10",
                        "file": "/media/Vox.Machina.S04E06.mkv",
                        "Stream": [
                            stream(1, 1, None, codec="h264"),
                            stream(2, 2, "eng", channels=2, selected=True),
                            stream(
                                5,
                                3,
                                "rus",
                                codec="srt",
                                title="Русский Принудительно (SRT)",
                                forced=True,
                                key="/library/streams/5",
                            ),
                        ],
                    }
                ]
            }
        ],
    }


def srt(cues=120):
    lines = []
    for index in range(cues):
        lines.extend(
            [
                str(index + 1),
                f"00:00:{index % 60:02d},000 --> 00:00:{index % 60:02d},500",
                "Текст субтитра",
                "",
            ]
        )
    return "\n".join(lines).encode("utf-8")


class ProbePlex:
    def __init__(self, data):
        self.data = data
        self.fetches = []

    def stream_bytes(self, key, extension=None, max_bytes=2_000_000, timeout=None):
        self.fetches.append((key, extension))
        return self.data


def probe_cfg(**overrides):
    cfg = copy.deepcopy(DEFAULTS)
    cfg["subtitles"]["probe_forced"] = True
    cfg["subtitles"].update(overrides)
    return cfg


def test_full_track_marked_forced_is_corrected():
    item = forced_item()
    plex = ProbePlex(srt(cues=200))

    notes = probe_forced_subtitles(item, plex, probe_cfg())

    subtitle = item["Media"][0]["Part"][0]["Stream"][2]
    assert subtitle["forced"] == 0
    assert subtitle["_pna_full_subtitle"] == 1
    assert plex.fetches == [("/library/streams/5", ["srt"])]
    assert notes and "looks like a full track" in notes[0]


def test_probe_uses_stream_id_when_key_is_missing():
    item = forced_item()
    subtitle = item["Media"][0]["Part"][0]["Stream"][2]
    subtitle.pop("key")
    plex = ProbePlex(srt(cues=200))

    notes = probe_forced_subtitles(item, plex, probe_cfg())

    assert plex.fetches == [("/library/streams/5", ["srt"])]
    assert notes
    assert subtitle["_pna_full_subtitle"] == 1


def test_cue_threshold_grows_with_episode_duration():
    item = forced_item()
    item["duration"] = 60 * 60 * 1000
    plex = ProbePlex(srt(cues=120))

    notes = probe_forced_subtitles(item, plex, probe_cfg())

    assert notes and "looks like a real forced track" in notes[0]
    assert item["Media"][0]["Part"][0]["Stream"][2]["forced"] is True


def test_small_forced_track_stays_forced():
    item = forced_item()
    plex = ProbePlex(srt(cues=5))

    notes = probe_forced_subtitles(item, plex, probe_cfg())

    subtitle = item["Media"][0]["Part"][0]["Stream"][2]
    assert subtitle["forced"] is True
    assert "_pna_full_subtitle" not in subtitle
    assert notes and "looks like a real forced track" in notes[0]


def test_html_error_page_is_not_treated_as_subtitle():
    item = forced_item()
    plex = ProbePlex(b"<html><body>" + b"x" * 20000 + b"</body></html>")

    notes = probe_forced_subtitles(item, plex, probe_cfg())

    subtitle = item["Media"][0]["Part"][0]["Stream"][2]
    assert subtitle["forced"] is True
    assert notes and "looks like a real forced track" in notes[0]


def test_embedded_track_is_extracted_with_ffmpeg(tmp_path, monkeypatch):
    media = tmp_path / "TV" / "Show" / "episode.mkv"
    media.parent.mkdir(parents=True)
    media.write_bytes(b"fake media")
    item = forced_item()
    part = item["Media"][0]["Part"][0]
    # Plex sees the host path; the container has the same suffix under /media.
    part["file"] = "/mnt/user/media/TV/Show/episode.mkv"
    subtitle = part["Stream"][2]
    subtitle.pop("key")
    subtitle["location"] = "embedded"
    plex = ProbePlex(None)
    plex.last_stream_status = 501
    cfg = probe_cfg()
    cfg["media_root"] = str(tmp_path)

    monkeypatch.setattr(
        "app.subtitle_probe.shutil.which",
        lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None,
    )
    calls = {}

    class Result:
        returncode = 0
        stdout = srt(cues=200)
        stderr = b""

    def fake_run(command, **kwargs):
        calls["command"] = command
        return Result()

    monkeypatch.setattr("app.subtitle_probe.subprocess.run", fake_run)

    notes = probe_forced_subtitles(item, plex, cfg)

    assert notes and "looks like a full track" in notes[0]
    assert subtitle["_pna_full_subtitle"] == 1
    # Embedded tracks skip the Plex request entirely.
    assert plex.fetches == []
    assert calls["command"][0] == "/usr/bin/ffmpeg"
    assert "-map" in calls["command"]
    assert "0:5" in calls["command"]


def test_embedded_track_can_be_read_from_plex_over_http(monkeypatch):
    item = forced_item()
    part = item["Media"][0]["Part"][0]
    part["file"] = "T:/Serials/Show/episode.mkv"
    part["key"] = "/library/parts/10/file.mkv"
    subtitle = part["Stream"][2]
    subtitle["location"] = "embedded"

    class Plex:
        base_url = "http://plex.local:32400"
        token = "secret-token"
        last_stream_status = 501

        def stream_bytes(self, *args, **kwargs):
            return None

    plex = Plex()
    monkeypatch.setattr(
        "app.subtitle_probe.shutil.which",
        lambda name: "/usr/bin/ffmpeg" if name == "ffmpeg" else None,
    )
    calls = {}

    class Result:
        returncode = 0
        stdout = srt(cues=200)
        stderr = b""

    def fake_run(command, **kwargs):
        calls["command"] = command
        return Result()

    monkeypatch.setattr("app.subtitle_probe.subprocess.run", fake_run)

    notes = probe_forced_subtitles(item, plex, probe_cfg())

    assert notes and "looks like a full track" in notes[0]
    command = calls["command"]
    assert "http://plex.local:32400/library/parts/10/file.mkv" in command
    assert "-headers" in command
    assert any("X-Plex-Token: secret-token" in str(part) for part in command)


def test_unreadable_embedded_stream_reports_http_status():
    item = forced_item()
    plex = ProbePlex(None)
    plex.last_stream_status = 501

    notes = probe_forced_subtitles(item, plex, probe_cfg())

    assert notes
    assert "could not be read from Plex" in notes[0]
    assert "HTTP 501" in notes[0]
    assert "/library/streams/5" in notes[0]


def test_probe_can_be_disabled():
    item = forced_item()
    plex = ProbePlex(srt(cues=500))

    notes = probe_forced_subtitles(item, plex, probe_cfg(probe_forced=False))

    assert notes == []
    assert plex.fetches == []


def test_probe_skips_when_full_track_exists():
    item = forced_item()
    item["Media"][0]["Part"][0]["Stream"].append(
        stream(6, 3, "rus", codec="srt", title="Русский (SRT)", key="/library/streams/6")
    )
    plex = ProbePlex(srt(cues=500))

    notes = probe_forced_subtitles(item, plex, probe_cfg())

    assert notes == []
    assert plex.fetches == []


class EnginePlex:
    def __init__(self, data):
        self.data = data
        self.calls = []
        self.downloads = []

    def stream_bytes(self, key, extension=None, max_bytes=2_000_000, timeout=None):
        return self.data

    def set_streams(self, part_id, audio_stream_id=None, subtitle_stream_id=None, token=None):
        self.calls.append((part_id, audio_stream_id, subtitle_stream_id, token))

    def search_subtitles(self, rating_key, language):
        return []

    def download_subtitle(self, rating_key, stream_key, **kwargs):
        self.downloads.append(stream_key)


class EngineState:
    def __init__(self):
        self.processed = {}
        self.decisions = []

    def record_decision(self, **kwargs):
        self.decisions.append(kwargs)

    def subtitle_cooldown_remaining(self, rating_key, cooldown_days):
        return 0

    def mark_subtitle_attempt(self, rating_key, result):
        pass

    def mark_processed(self, rating_key, fingerprint, status):
        self.processed[str(rating_key)] = (fingerprint, status)


class UnavailableSubtitles:
    available = False
    can_download = False


def test_engine_accepts_mislabelled_full_forced_track():
    item = forced_item()
    plex = EnginePlex(srt(cues=300))
    cfg = copy.deepcopy(DEFAULTS)
    cfg["plex"]["user_tokens"] = []
    engine = Engine(
        cfg,
        plex,
        resolver=None,
        os_client=UnavailableSubtitles(),
        state=EngineState(),
    )

    result = engine._process(
        item, Target(lang="en", source="test"), apply=True
    )

    assert result.status == "applied"
    assert plex.downloads == []
    assert plex.calls and plex.calls[0][2] == "5"
    assert "42" in engine.state.processed


def test_engine_still_downloads_for_small_forced_track():
    item = forced_item()
    plex = EnginePlex(srt(cues=5))
    cfg = copy.deepcopy(DEFAULTS)
    cfg["plex"]["user_tokens"] = []
    engine = Engine(
        cfg,
        plex,
        resolver=None,
        os_client=UnavailableSubtitles(),
        state=EngineState(),
    )

    result = engine._process(
        item, Target(lang="en", source="test"), apply=True
    )

    assert result.status == "subs-missing"
    assert "42" not in engine.state.processed
    assert any("looks like a real forced track" in change for change in result.changes)
