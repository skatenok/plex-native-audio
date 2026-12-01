from app.opensubtitles import (
    OpenSubtitlesClient,
    OpenSubtitlesQuotaError,
    movie_hash,
)


def episode_payload(season=1, episode=1):
    return {
        "data": [
            {
                "attributes": {
                    "language": "ru",
                    "download_count": 50,
                    "hearing_impaired": False,
                    "foreign_parts_only": False,
                    "moviehash_match": False,
                    "format": "srt",
                    "release": "Grand.Blue.Dreaming.S01E01",
                    "feature_details": {
                        "season_number": season,
                        "episode_number": episode,
                    },
                    "files": [{"file_id": 77, "file_name": "grand.blue.ru.srt"}],
                }
            }
        ]
    }


class FakeOpenSubtitles(OpenSubtitlesClient):
    def __init__(self, payload=None):
        super().__init__("api-key")
        self.calls = []
        self.payload = payload or episode_payload()

    def _get(self, path, params=None):
        self.calls.append(dict(params or {}))
        if (params or {}).get("query") == "Grand Blue":
            return self.payload
        return {"data": []}


def test_search_falls_back_to_title_for_episodes():
    client = FakeOpenSubtitles()
    candidates = client.search(
        parent_imdb_id="1234567",
        season=1,
        episode=1,
        query="Grand Blue",
    )

    assert candidates and candidates[0].file_id == 77
    assert client.calls[0]["parent_imdb_id"] == "1234567"
    assert any(call.get("query") == "Grand Blue" for call in client.calls)


def test_search_uses_query_when_no_parent_id():
    client = FakeOpenSubtitles()
    candidates = client.search(season=1, episode=1, query="Grand Blue")

    assert candidates
    assert client.calls[0]["query"] == "Grand Blue"
    assert "parent_imdb_id" not in client.calls[0]


def test_search_rejects_wrong_episode_from_title_fallback():
    client = FakeOpenSubtitles(payload=episode_payload(season=2, episode=5))
    candidates = client.search(
        parent_imdb_id="1234567",
        season=1,
        episode=1,
        query="Grand Blue",
    )
    assert candidates == []


def test_title_fallback_rejects_unrelated_show():
    payload = episode_payload()
    payload["data"][0]["attributes"]["feature_details"].update(
        {
            "feature_type": "episode",
            "title": "The Case of the Missing",
            "movie_name": "Sherlock Holmes in the 22nd Century",
        }
    )
    client = FakeOpenSubtitles(payload=payload)
    candidates = client.search(
        parent_imdb_id="1234567",
        season=1,
        episode=1,
        query="Grand Blue",
        title_hints=["Battle Angel", "Angel of the Battle"],
    )

    assert candidates == []


def test_title_fallback_keeps_related_show():
    payload = episode_payload()
    payload["data"][0]["attributes"]["feature_details"].update(
        {
            "feature_type": "episode",
            "title": "Angel of the Battle",
            "movie_name": "Battle Angel Alita",
        }
    )
    client = FakeOpenSubtitles(payload=payload)
    candidates = client.search(
        parent_imdb_id="1234567",
        season=1,
        episode=1,
        query="Grand Blue",
        title_hints=["Battle Angel", "Angel of the Battle"],
    )

    assert [candidate.file_id for candidate in candidates] == [77]


def test_episode_search_rejects_movie_feature():
    payload = episode_payload()
    payload["data"][0]["attributes"]["feature_details"]["feature_type"] = "movie"
    client = FakeOpenSubtitles(payload=payload)
    candidates = client.search(
        parent_imdb_id="1234567",
        season=1,
        episode=1,
        query="Grand Blue",
    )

    assert candidates == []


def test_movie_search_rejects_conflicting_imdb_id():
    payload = {
        "data": [
            {
                "attributes": {
                    "language": "ru",
                    "download_count": 10,
                    "format": "srt",
                    "release": "wrong",
                    "feature_details": {
                        "feature_type": "movie",
                        "title": "Battle Angel",
                        "movie_name": "Battle Angel",
                        "imdb_id": 999,
                    },
                    "files": [{"file_id": 5, "file_name": "wrong.srt"}],
                }
            }
        ]
    }
    client = FakeOpenSubtitles(payload=payload)
    candidates = client.search(imdb_id="12345", query="Grand Blue")

    assert candidates == []


def test_parse_prefers_hash_match_and_non_forced():
    payload = {
        "data": [
            {
                "attributes": {
                    "language": "ru",
                    "download_count": 10,
                    "hearing_impaired": False,
                    "foreign_parts_only": False,
                    "moviehash_match": False,
                    "format": "srt",
                    "release": "plain",
                    "files": [{"file_id": 1, "file_name": "plain.srt"}],
                }
            },
            {
                "attributes": {
                    "language": "ru",
                    "download_count": 5,
                    "hearing_impaired": False,
                    "foreign_parts_only": False,
                    "moviehash_match": True,
                    "format": "srt",
                    "release": "hash",
                    "files": [{"file_id": 2, "file_name": "hash.srt"}],
                }
            },
            {
                "attributes": {
                    "language": "ru",
                    "download_count": 999,
                    "foreign_parts_only": True,
                    "format": "srt",
                    "release": "forced",
                    "files": [{"file_id": 3, "file_name": "forced.srt"}],
                }
            },
        ]
    }
    candidates = OpenSubtitlesClient._parse(payload)
    candidates.sort(key=lambda candidate: candidate.score, reverse=True)
    assert candidates[0].file_id == 2
    assert candidates[0].hash_match is True
    assert candidates[-1].file_id == 3


def test_quota_error_is_detected():
    class Response:
        status_code = 406
        ok = False
        headers = {}
        text = (
            '{"requests":51,"remaining":-1,"message":'
            '"You have downloaded your allowed 50 subtitles for 24h."}'
        )

    class Session:
        def request(self, *args, **kwargs):
            return Response()

    client = OpenSubtitlesClient("api-key")
    client._session = Session()

    try:
        client._request("POST", "/download", json_body={"file_id": 1}, auth=False)
    except OpenSubtitlesQuotaError as exc:
        assert "quota" in str(exc).lower()
    else:
        raise AssertionError("expected OpenSubtitlesQuotaError")


def test_parse_skips_entries_without_files():
    payload = {"data": [{"attributes": {"language": "ru", "files": []}}]}
    assert OpenSubtitlesClient._parse(payload) == []


def test_movie_hash_is_stable_and_hex(tmp_path):
    first = tmp_path / "a.mkv"
    second = tmp_path / "b.mkv"
    first.write_bytes(b"abcdefgh" * 20000)
    second.write_bytes(b"abcdefgh" * 20001)

    digest = movie_hash(first)
    assert len(digest) == 16
    assert int(digest, 16) >= 0
    assert digest == movie_hash(first)
    assert digest != movie_hash(second)


def test_digits_helper():
    from app.opensubtitles import _digits

    assert _digits("tt0137523") == "0137523"
    assert _digits("137523") == "137523"
    assert _digits("tt-not-a-number") is None
    assert _digits(None) is None
