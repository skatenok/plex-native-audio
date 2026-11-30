from app.opensubtitles import OpenSubtitlesClient
from app.plex import PlexClient
from app.tmdb import TmdbClient

PROXY = "socks5h://user:pass@proxy:1080"


def test_tmdb_uses_socks5_proxy():
    client = TmdbClient("a" * 32, proxy=PROXY)
    assert client._session.proxies["http"] == PROXY
    assert client._session.proxies["https"] == PROXY


def test_opensubtitles_uses_socks5_proxy():
    client = OpenSubtitlesClient("api-key", proxy=PROXY)
    assert client._session.proxies["http"] == PROXY
    assert client._session.proxies["https"] == PROXY


def test_tmdb_without_proxy_has_no_explicit_proxies():
    client = TmdbClient("a" * 32)
    assert "http" not in client._session.proxies


def test_plex_ignores_environment_proxies():
    client = PlexClient("http://127.0.0.1:32400", "token")
    assert client._session.trust_env is False
