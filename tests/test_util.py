from app.util import redact


def test_redacts_tmdb_api_key():
    text = "Max retries exceeded with url: /3/movie/1?append_to_response=external_ids&api_key=secret123&language=en-US"
    cleaned = redact(text)
    assert "secret123" not in cleaned
    assert "api_key=***" in cleaned


def test_redacts_bearer_and_plex_token():
    assert "abcdef" not in redact("Authorization: Bearer abcdef1234567890abcdef")
    assert "plexsecret" not in redact("PUT /library/parts/1?X-Plex-Token=plexsecret&allParts=1")


def test_keeps_normal_text():
    assert redact("Network is unreachable") == "Network is unreachable"
