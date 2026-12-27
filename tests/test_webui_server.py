import copy
import json
import time
import urllib.error
import urllib.request

from app.config import DEFAULTS
from app.engine import ItemResult
from app.webui import WebUI


class FakeEngine:
    def __init__(self):
        self.scan_calls = []
        self.applied = []
        self.ignored = []
        self.fail_keys = set()

    def scan(self, apply=False):
        self.scan_calls.append(apply)
        return [
            ItemResult(
                kind="episode",
                title="Тестовый сериал S01E01 - Пилот",
                target="ru",
                audio="en -> ru",
                subtitles="- -> ru",
                status="would-apply",
                rating_key="42",
                changes=["аудио: en → ru", "субтитры: - → ru"],
            )
        ]

    def process_rating_key(self, rating_key, apply=True):
        self.applied.append((rating_key, apply))
        if str(rating_key) in self.fail_keys:
            return ItemResult(
                kind="episode",
                title="Тестовый сериал S01E02 - Ошибка",
                target="ru",
                audio="en -> ru",
                subtitles="- -> ru",
                status="subs-missing",
                notes=["no suitable subtitles found on OpenSubtitles"],
                rating_key=str(rating_key),
                changes=["субтитры: нет полного перевода (ru) → скачать"],
            )
        return ItemResult(
            kind="episode",
            title="Тестовый сериал S01E01 - Пилот",
            target="ru",
            audio="en -> ru",
            subtitles="- -> ru",
            status="applied",
            rating_key=str(rating_key),
            changes=[],
        )

    def refresh_settings(self):
        pass

    def mark_ignored(self, rating_keys, titles=None):
        self.ignored.extend(rating_keys)
        return len(rating_keys)


def request(url, method="GET", payload=None, headers=None):
    data = None
    request_headers = dict(headers or {})
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=request_headers, method=method)
    with urllib.request.urlopen(req, timeout=3) as response:
        body = response.read()
        return response.status, json.loads(body) if body else {}


def wait_for_task(base_url, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        _, state = request(base_url + "/api/state")
        if not state["task"]["running"]:
            return state
        time.sleep(0.05)
    raise AssertionError("task did not finish")


def test_webui_flow(tmp_path):
    cfg = copy.deepcopy(DEFAULTS)
    cfg["ui_settings_path"] = str(tmp_path / "ui-settings.yaml")
    cfg["plex"]["url"] = "http://plex"
    cfg["plex"]["token"] = "token"

    engine = FakeEngine()
    webui = WebUI(cfg, engine, state=object(), host="127.0.0.1", port=0)
    base_url = f"http://127.0.0.1:{webui._httpd.server_address[1]}"
    webui.start()
    try:
        with urllib.request.urlopen(base_url + "/", timeout=3) as response:
            html = response.read().decode("utf-8")
        assert response.status == 200
        assert "Изменения" in html

        with urllib.request.urlopen(base_url + "/favicon.svg", timeout=3) as response:
            favicon = response.read().decode("utf-8")
            assert response.headers["Content-Type"].startswith("image/svg+xml")
        assert "<svg" in favicon

        status, state = request(base_url + "/api/state")
        assert status == 200
        assert state["settings"]["auto_apply"] is False
        assert state["pending"] == []

        payload = {
            "auto_apply": False,
            "interval_minutes": 15,
            "recent_days": 1,
            "audio_mode": "original",
            "audio_language": "",
            "subtitle_language": "ru",
            "priority": ["default", "channels"],
            "codec_priority": ["ac3", "aac"],
        }
        status, saved = request(base_url + "/api/settings", "POST", payload)
        assert status == 200
        assert saved["settings"]["interval_minutes"] == 15
        assert (tmp_path / "ui-settings.yaml").exists()

        status, scan = request(base_url + "/api/scan", "POST", {})
        assert status == 202
        state = wait_for_task(base_url)
        assert state["pending"][0]["rating_key"] == "42"
        assert engine.scan_calls == [False]

        status, applied = request(
            base_url + "/api/apply",
            "POST",
            {"keys": ["42"], "skip_keys": ["43"]},
        )
        assert status == 202
        state = wait_for_task(base_url)
        assert engine.applied == [("42", True)]
        assert engine.ignored == ["43"]
        assert state["pending"] == []
        assert state["last_apply"]["applied"] == 1
        assert state["last_apply"]["skipped"] == 1
    finally:
        webui.stop()


def test_apply_reports_error_details(tmp_path):
    cfg = copy.deepcopy(DEFAULTS)
    cfg["ui_settings_path"] = str(tmp_path / "ui-settings.yaml")
    cfg["plex"]["url"] = "http://plex"
    cfg["plex"]["token"] = "token"

    engine = FakeEngine()
    engine.fail_keys = {"42"}
    webui = WebUI(cfg, engine, state=object(), host="127.0.0.1", port=0)
    base_url = f"http://127.0.0.1:{webui._httpd.server_address[1]}"
    webui.start()
    try:
        status, _ = request(base_url + "/api/apply", "POST", {"keys": ["42"]})
        assert status == 202
        state = wait_for_task(base_url)

        assert state["last_apply"]["failed"] == 1
        error = state["last_apply"]["errors"][0]
        assert error["title"] == "Тестовый сериал S01E02 - Ошибка"
        assert error["status"] == "subs-missing"
        assert "no suitable subtitles" in error["notes"][0]
    finally:
        webui.stop()


def test_webui_subtitle_check_stores_mark(tmp_path, monkeypatch):
    from app.state import State

    cfg = copy.deepcopy(DEFAULTS)
    cfg["ui_settings_path"] = str(tmp_path / "ui-settings.yaml")
    cfg["plex"]["url"] = "http://plex"
    cfg["plex"]["token"] = "token"
    engine = FakeEngine()
    engine.plex = type("Plex", (), {"item": lambda self, key: {"ratingKey": str(key)}})()
    monkeypatch.setattr(
        "app.webui.check_item",
        lambda item, plex, cfg: {
            "result": "forced",
            "cues": 12,
            "size": 500,
            "source": "file",
            "detail": "12 реплик",
        },
    )
    state = State(tmp_path / "state.db")
    webui = WebUI(cfg, engine, state=state, host="127.0.0.1", port=0)
    base_url = f"http://127.0.0.1:{webui._httpd.server_address[1]}"
    webui.start()
    try:
        status, payload = request(
            base_url + "/api/check-subtitles", method="POST", payload={"keys": ["42"]}
        )
        assert status == 202
        assert payload["ok"] is True
        wait_for_task(base_url, timeout=5)
        check = state.get_subtitle_check("42")
        assert check is not None
        assert check["result"] == "forced"
        assert check["cues"] == 12
    finally:
        webui.stop()
        state.close()


def test_webui_backfills_titles_for_old_marks(tmp_path):
    from app.state import State

    cfg = copy.deepcopy(DEFAULTS)
    cfg["ui_settings_path"] = str(tmp_path / "ui-settings.yaml")
    cfg["plex"]["url"] = "http://plex"
    cfg["plex"]["token"] = "token"

    class Plex:
        def item(self, key):
            return {
                "type": "episode",
                "grandparentTitle": "Сериал",
                "parentIndex": 1,
                "index": 2,
                "title": "Серия",
            }

    engine = FakeEngine()
    engine.plex = Plex()
    state = State(tmp_path / "state.db")
    state.mark_excluded("42")
    state.set_subtitle_check("42", "forced", cues=10)
    webui = WebUI(cfg, engine, state=state, host="127.0.0.1", port=0)
    try:
        webui._backfill_titles()
        assert state.excluded_items()[0]["title"] == "Сериал S01E02 - Серия"
        assert state.subtitle_checks()[0]["title"] == "Сериал S01E02 - Серия"
    finally:
        state.close()
        webui._httpd.server_close()


def test_webui_individual_marks(tmp_path):
    from app.state import State

    cfg = copy.deepcopy(DEFAULTS)
    cfg["ui_settings_path"] = str(tmp_path / "ui-settings.yaml")
    cfg["plex"]["url"] = "http://plex"
    cfg["plex"]["token"] = "token"
    state = State(tmp_path / "state.db")
    state.mark_excluded("42", "Title")
    state.set_subtitle_check("42", "full", cues=200, title="Title")
    webui = WebUI(cfg, FakeEngine(), state=state, host="127.0.0.1", port=0)
    base_url = f"http://127.0.0.1:{webui._httpd.server_address[1]}"
    webui.start()
    try:
        status, result = request(
            base_url + "/api/restore-excluded",
            method="POST",
            payload={"rating_key": "42"},
        )
        assert status == 200
        assert result["removed"] is True
        assert state.is_excluded("42") is False

        status, result = request(
            base_url + "/api/remove-subtitle-check",
            method="POST",
            payload={"rating_key": "42"},
        )
        assert status == 200
        assert result["removed"] is True
        assert state.get_subtitle_check("42") is None
    finally:
        webui.stop()
        state.close()


def test_webui_reset_marks(tmp_path):
    from app.state import State

    cfg = copy.deepcopy(DEFAULTS)
    cfg["ui_settings_path"] = str(tmp_path / "ui-settings.yaml")
    cfg["plex"]["url"] = "http://plex"
    cfg["plex"]["token"] = "token"
    state = State(tmp_path / "state.db")
    state.mark_excluded("42")
    state.set_subtitle_check("42", "full", cues=200, detail="ok")
    webui = WebUI(cfg, FakeEngine(), state=state, host="127.0.0.1", port=0)
    base_url = f"http://127.0.0.1:{webui._httpd.server_address[1]}"
    webui.start()
    try:
        _, payload = request(base_url + "/api/state")
        assert payload["excluded_count"] == 1
        assert payload["subtitle_checks_count"] == 1

        status, result = request(base_url + "/api/reset-excluded", method="POST", payload={})
        assert status == 200
        assert result["cleared"] == 1

        status, result = request(
            base_url + "/api/reset-subtitle-checks", method="POST", payload={}
        )
        assert status == 200
        assert result["cleared"] == 1

        _, payload = request(base_url + "/api/state")
        assert payload["excluded_count"] == 0
        assert payload["subtitle_checks_count"] == 0
    finally:
        webui.stop()
        state.close()


def test_webui_basic_auth(tmp_path):
    cfg = copy.deepcopy(DEFAULTS)
    cfg["ui_settings_path"] = str(tmp_path / "ui-settings.yaml")
    cfg["webui"]["password"] = "secret"
    webui = WebUI(cfg, FakeEngine(), state=object(), host="127.0.0.1", port=0)
    base_url = f"http://127.0.0.1:{webui._httpd.server_address[1]}"
    webui.start()
    try:
        try:
            urllib.request.urlopen(base_url + "/api/state", timeout=3)
            raise AssertionError("expected 401")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401

        import base64

        auth = base64.b64encode(b"admin:secret").decode()
        status, state = request(base_url + "/api/state", headers={"Authorization": f"Basic {auth}"})
        assert status == 200
        assert "settings" in state
    finally:
        webui.stop()
