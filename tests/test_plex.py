from app.plex import PlexClient


class FakeResponse:
    ok = True
    status_code = 200
    content = b'{"MediaContainer": {"size": 0}}'

    def json(self):
        return {"MediaContainer": {"size": 0}}


class FakeSession:
    def __init__(self):
        self.calls = []

    def request(self, method, url, params=None, **kwargs):
        self.calls.append({"method": method, "url": url, "params": dict(params or {})})
        return FakeResponse()


def test_download_subtitle_uses_plex_zero_one_flags():
    client = PlexClient("http://plex.local:32400", "token")
    client._session = FakeSession()

    response = client.download_subtitle(
        123,
        "/library/streams/9",
        codec="srt",
        language="rus",
        hearingImpaired=False,
        forced=False,
        providerTitle="OpenSubtitles",
    )

    params = client._session.calls[0]["params"]
    assert params["key"] == "/library/streams/9"
    assert params["language"] == "rus"
    # requests would otherwise send "False", which Plex may treat as true.
    assert params["hearingImpaired"] == 0
    assert params["forced"] == 0
    assert response == {"MediaContainer": {"size": 0}}
