import copy
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from app.config import DEFAULTS
from app.engine import Engine
from app.metadata import TargetResolver
from app.plex import PlexClient
from app.state import State


class FakeTmdb:
    def available(self):
        return True

    def details(self, media_type, tmdb_id):
        assert media_type == "movie"
        assert str(tmdb_id) == "87108"
        return {
            "media_type": "movie",
            "tmdb_id": "87108",
            "title": "Squid Game",
            "original_language": "ko",
            "countries": [{"code": "KR", "name": "South Korea"}],
            "spoken_languages": ["ko"],
            "imdb_id": "tt10919420",
        }

    def find_by_external_id(self, external_id, source):
        return None


class FakeSubtitles:
    available = False
    can_download = False


STREAMS = [
    {"id": "1", "streamType": 1, "codec": "h264"},
    {"id": "2", "streamType": 2, "languageCode": "eng", "channels": 6, "selected": True, "index": 1},
    {"id": "3", "streamType": 2, "languageCode": "kor", "channels": 2, "index": 2},
    {"id": "5", "streamType": 3, "languageCode": "rus", "codec": "srt", "index": 3},
]

MOVIE_LIST = {
    "MediaContainer": {
        "size": 1,
        "Metadata": [
            {
                "ratingKey": "100",
                "type": "movie",
                "title": "Squid Game",
                "year": 2021,
                "addedAt": 1700000000,
                "Guid": [{"id": "tmdb://87108"}],
            }
        ],
    }
}

MOVIE_DETAIL = {
    "MediaContainer": {
        "size": 1,
        "Metadata": [
            {
                "ratingKey": "100",
                "type": "movie",
                "title": "Squid Game",
                "year": 2021,
                "addedAt": 1700000000,
                "Guid": [{"id": "tmdb://87108"}],
                "Media": [{"id": "10", "Part": [{"id": "20", "file": "/media/Squid.Game.mkv", "Stream": STREAMS}]}],
            }
        ],
    }
}


class Handler(BaseHTTPRequestHandler):
    puts = []

    def log_message(self, fmt, *args):
        pass

    def _send(self, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/library/sections":
            self._send({"MediaContainer": {"Directory": [{"key": "1", "type": "movie", "title": "Movies"}]}})
        elif parsed.path == "/library/sections/1/all":
            self._send(MOVIE_LIST)
        elif parsed.path == "/library/metadata/100":
            self._send(MOVIE_DETAIL)
        else:
            self.send_error(404)

    def do_PUT(self):
        parsed = urlparse(self.path)
        Handler.puts.append((parsed.path, parse_qs(parsed.query)))
        self.send_response(200)
        self.end_headers()


def test_scan_and_apply_end_to_end(tmp_path):
    Handler.puts = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]

    cfg = copy.deepcopy(DEFAULTS)
    cfg["plex"]["url"] = f"http://127.0.0.1:{port}"
    cfg["plex"]["token"] = "test"
    cfg["plex"]["user_tokens"] = []
    cfg["state_path"] = str(tmp_path / "state.db")
    cfg["scan"]["recent_days"] = 0

    state = State(cfg["state_path"])
    plex = PlexClient(cfg["plex"]["url"], cfg["plex"]["token"])
    engine = Engine(cfg, plex, TargetResolver(cfg, plex, FakeTmdb()), FakeSubtitles(), state)

    try:
        results = engine.scan(apply=True)
        second = engine.scan(apply=True)
        skipped = engine.last_scan_skipped
    finally:
        state.close()
        server.shutdown()
        server.server_close()

    assert len(results) == 1
    assert results[0].target == "ko"
    assert results[0].status == "applied"

    # The applied title is recorded in SQLite and is not scanned again.
    assert second == []
    assert skipped == 1
    assert len(Handler.puts) == 1
    path, query = Handler.puts[0]
    assert path == "/library/parts/20"
    assert query["allParts"] == ["1"]
    assert query["audioStreamID"] == ["3"]
    assert query["subtitleStreamID"] == ["5"]
