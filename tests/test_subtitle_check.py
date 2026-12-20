import copy

from app.config import DEFAULTS
from app.subtitle_check import check_item, count_cues, find_forced_streams


def stream(stream_id, stream_type, language, **extra):
    data = {
        "id": str(stream_id),
        "streamType": stream_type,
        "languageCode": language,
        "index": stream_id,
    }
    data.update(extra)
    return data


def make_srt(count, step=5):
    lines = []
    for i in range(count):
        t = i * step
        hh, rem = divmod(t, 3600)
        mm, ss = divmod(rem, 60)
        lines.extend(
            [
                str(i + 1),
                f"{hh:02d}:{mm:02d}:{ss:02d},000 --> {hh:02d}:{mm:02d}:{ss:02d},500",
                "Реплика",
                "",
            ]
        )
    return "\n".join(lines).encode("utf-8")


def forced_item(selected=True):
    return {
        "ratingKey": "100",
        "type": "episode",
        "title": "Episode",
        "duration": 26 * 60 * 1000,
        "Media": [
            {
                "Part": [
                    {
                        "id": "20",
                        "file": "T:/Serials/Show/episode.mkv",
                        "key": "/library/parts/20/file.mkv",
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
                                selected=selected,
                                key="/library/streams/5",
                            ),
                        ],
                    }
                ]
            }
        ],
    }


class FakePlex:
    base_url = "http://plex:32400"
    token = "token"
    timeout = 30

    def __init__(self, data=None, status=200):
        self.data = data
        self.status = status
        self.last_stream_status = status
        self.calls = []

    def stream_bytes(self, key, extensions=None, timeout=None):
        self.calls.append((key, extensions, timeout))
        self.last_stream_status = self.status
        return self.data


def test_count_cues_limits_to_window():
    data = make_srt(20, step=100)
    assert count_cues(data, 900) == 9


def test_forced_sidecar_with_many_cues_is_full():
    cfg = copy.deepcopy(DEFAULTS)
    plex = FakePlex(make_srt(100, step=5))

    result = check_item(forced_item(), plex, cfg)

    assert result["result"] == "full"
    assert result["cues"] == 100
    assert result["source"] == "api"
    assert plex.calls[0][0] == "/library/streams/5"


def test_forced_sidecar_with_few_cues_stays_forced():
    cfg = copy.deepcopy(DEFAULTS)
    plex = FakePlex(make_srt(10, step=5))

    result = check_item(forced_item(), plex, cfg)

    assert result["result"] == "forced"
    assert result["cues"] == 10


def test_embedded_track_is_read_from_plex_file(monkeypatch):
    cfg = copy.deepcopy(DEFAULTS)
    item = forced_item()
    item["Media"][0]["Part"][0]["Stream"][2].pop("key")
    plex = FakePlex(data=None, status=501)

    class Result:
        returncode = 0
        stdout = make_srt(100, step=5)
        stderr = b""

    monkeypatch.setattr("app.subtitle_check.shutil.which", lambda name: "/usr/bin/ffmpeg")
    monkeypatch.setattr("app.subtitle_check.subprocess.run", lambda *a, **k: Result())

    result = check_item(item, plex, cfg)

    assert result["result"] == "full"
    assert result["source"] == "file"


def test_find_forced_streams_only_matches_forced_language():
    item = forced_item()
    found = find_forced_streams(item, "ru")
    assert len(found) == 1
    assert found[0][1]["id"] == "5"
    assert find_forced_streams(item, "en") == []
