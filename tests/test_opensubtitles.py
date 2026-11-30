from app.opensubtitles import OpenSubtitlesClient, movie_hash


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
