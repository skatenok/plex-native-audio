"""Tiny web UI: settings, dry-run change list and manual apply."""

from __future__ import annotations

import base64
import hmac
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from . import __version__
from .engine import Engine, ItemResult
from .metadata import plex_title
from .settings import SettingsError, current_settings, update_settings
from .state import State
from .subtitle_check import check_item

log = logging.getLogger(__name__)

INDEX_FILE = Path(__file__).with_name("static") / "index.html"
STATIC_FILES = {
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/favicon-16.png": ("favicon-16.png", "image/png"),
    "/favicon-32.png": ("favicon-32.png", "image/png"),
    "/favicon-512.png": ("favicon-512.png", "image/png"),
    "/favicon.ico": ("favicon.ico", "image/x-icon"),
    "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png"),
}


def _unique(values: list) -> list[str]:
    result: list[str] = []
    for value in values:
        key = str(value or "").strip()
        if key and key not in result:
            result.append(key)
    return result


def _serialize(result: ItemResult, applied: bool) -> dict[str, Any]:
    return {
        "rating_key": result.rating_key,
        "kind": result.kind,
        "title": result.title,
        "target": result.target,
        "changes": result.changes,
        "status": result.status,
        "applied": applied,
        "kind": result.kind,
        "show_title": result.show_title,
        "season": result.season,
        "episode": result.episode,
        "has_forced": bool(result.has_forced),
        "forced_check": result.forced_check,
        "forced_check_detail": result.forced_check_detail,
    }


class WebUI:
    def __init__(
        self,
        cfg: dict,
        engine: Engine,
        state: State,
        host: str | None = None,
        port: int | None = None,
    ) -> None:
        self.cfg = cfg
        self.engine = engine
        self.state = state
        self.host = host or str(cfg["webui"]["host"])
        self.port = int(port or cfg["webui"]["port"])
        self.password = str(cfg["webui"].get("password") or "")

        self.op_lock = threading.Lock()
        self._lock = threading.Lock()
        self._task: dict[str, Any] = {
            "running": False,
            "action": None,
            "started_at": None,
            "finished_at": None,
            "message": "",
            "error": "",
            "progress": 0,
            "total": 0,
        }
        self._pending: list[dict[str, Any]] = []
        self._last_scan_at: float | None = None
        self._last_apply: dict[str, Any] | None = None

        self._httpd = ThreadingHTTPServer((self.host, self.port), _Handler)
        self._httpd.daemon_threads = True
        self._httpd.webui = self  # type: ignore[attr-defined]
        self._thread: threading.Thread | None = None

    # -- lifecycle ------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="webui", daemon=True)
        self._thread.start()
        threading.Thread(
            target=self._backfill_titles,
            name="webui-backfill-titles",
            daemon=True,
        ).start()
        log.info("Web UI started on http://%s:%s", self.host, self.port)

    def _backfill_titles(self) -> None:
        """Fill titles for old excluded/checked rows that only have a ratingKey."""
        state = self.state
        plex = getattr(self.engine, "plex", None)
        if plex is None or not hasattr(state, "excluded_items"):
            return
        if not hasattr(state, "subtitle_checks"):
            return
        try:
            excluded = [
                row for row in state.excluded_items() if not row.get("title")
            ]
            checked = [
                row for row in state.subtitle_checks() if not row.get("title")
            ]
        except Exception:
            return
        for row in excluded:
            title = self._title_for_rating_key(plex, row.get("rating_key"))
            if title:
                state.set_excluded_title(str(row["rating_key"]), title)
        for row in checked:
            title = self._title_for_rating_key(plex, row.get("rating_key"))
            if title:
                state.set_subtitle_check_title(str(row["rating_key"]), title)
        if excluded or checked:
            log.info(
                "Backfilled titles: excluded=%s checked=%s",
                len(excluded),
                len(checked),
            )

    @staticmethod
    def _title_for_rating_key(plex, rating_key) -> str:
        if not rating_key:
            return ""
        try:
            return plex_title(plex.item(str(rating_key)))
        except Exception:
            return ""

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread:
            self._thread.join(timeout=5)

    # -- API ------------------------------------------------------------
    def state_payload(self) -> dict[str, Any]:
        with self._lock:
            task = dict(self._task)
            pending = [dict(item) for item in self._pending]
            last_scan = self._last_scan_at
            last_apply = dict(self._last_apply) if self._last_apply else None
        return {
            "version": __version__,
            "settings": current_settings(self.cfg),
            "task": task,
            "pending": pending,
            "last_scan_at": last_scan,
            "last_apply": last_apply,
            "excluded_count": (
                self.state.excluded_count() if hasattr(self.state, "excluded_count") else 0
            ),
            "subtitle_checks_count": (
                self.state.subtitle_checks_count()
                if hasattr(self.state, "subtitle_checks_count")
                else 0
            ),
            "checked": (
                self.state.subtitle_checks() if hasattr(self.state, "subtitle_checks") else []
            ),
            "excluded": (
                self.state.excluded_items() if hasattr(self.state, "excluded_items") else []
            ),
        }

    def start_scan(self) -> tuple[bool, str]:
        if not self.op_lock.acquire(blocking=False):
            with self._lock:
                action = self._task.get("action")
            label = {"apply": "применение изменений", "scan": "сканирование"}.get(action, "операция")
            return False, f"Уже выполняется {label}. Дождитесь завершения и нажмите «Обновить»."
        auto = bool(self.cfg["scan"]["apply"])
        self._set_task("scan")
        threading.Thread(target=self._scan_worker, args=(auto,), name="webui-scan", daemon=True).start()
        return True, ""

    def begin_external_scan(self) -> None:
        """Reflect a scheduled daemon scan in the UI without taking the lock."""
        with self._lock:
            if self._task.get("running"):
                return
            self._task = {
                "running": True,
                "action": "scan",
                "started_at": time.time(),
                "finished_at": None,
                "message": "Плановое сканирование…",
                "error": "",
                "progress": 0,
                "total": 0,
            }

    def finish_external_scan(
        self,
        results: list[ItemResult],
        applied: bool,
        error: str = "",
        skipped: int = 0,
    ) -> None:
        """Publish results of a scheduled daemon scan to the UI."""
        rows = [_serialize(result, applied=applied) for result in results if result.changes]
        with self._lock:
            if not error:
                self._pending = rows
                self._last_scan_at = time.time()
            self._task.update(
                {
                    "running": False,
                    "finished_at": time.time(),
                    "message": (
                        f"Проверено: {len(results)}, изменений: {len(rows)}, пропущено: {skipped}"
                        if not error
                        else "Сканирование завершилось ошибкой"
                    ),
                    "error": error,
                    "status": "error" if error else "ok",
                }
            )

    def start_apply(self, keys: list[str], skip_keys: list[str] | None = None) -> tuple[bool, str]:
        if self.cfg["scan"]["apply"]:
            return False, "Авто-применение включено: изменения применяются при сканировании"

        keys = _unique(keys)
        skip_keys = [key for key in _unique(skip_keys or []) if key not in set(keys)]
        if not keys and not skip_keys:
            return False, "Нет изменений для применения"
        if not self.op_lock.acquire(blocking=False):
            return False, "Уже выполняется другая операция"

        self._set_task("apply", total=len(keys))
        threading.Thread(
            target=self._apply_worker,
            args=(keys, skip_keys),
            name="webui-apply",
            daemon=True,
        ).start()
        return True, ""

    def start_subtitle_check(self, keys: list[str]) -> tuple[bool, str]:
        keys = _unique(keys)
        if not keys:
            return False, "Не выбраны серии для проверки"
        if not self.op_lock.acquire(blocking=False):
            return False, "Уже выполняется другая операция"
        self._set_task("check", total=len(keys))
        threading.Thread(
            target=self._check_worker,
            args=(keys,),
            name="webui-check",
            daemon=True,
        ).start()
        return True, ""

    # -- workers --------------------------------------------------------
    def _scan_worker(self, auto_apply: bool) -> None:
        try:
            results = self.engine.scan(apply=auto_apply)
            rows = [_serialize(result, applied=auto_apply) for result in results if result.changes]
            skipped = getattr(self.engine, "last_scan_skipped", 0)
            with self._lock:
                self._pending = rows
                self._last_scan_at = time.time()
            self._finish(
                "ok",
                f"Проверено: {len(results)}, изменений: {len(rows)}, пропущено: {skipped}",
            )
        except Exception as exc:
            log.exception("Web UI scan failed")
            self._finish("error", "Сканирование завершилось ошибкой", str(exc))

    def _apply_worker(self, keys: list[str], skip_keys: list[str]) -> None:
        applied = 0
        pending = 0
        failed = 0
        skipped = 0
        remaining: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        try:
            if skip_keys:
                with self._lock:
                    titles = {
                        str(item.get("rating_key")): str(item.get("title") or "")
                        for item in self._pending
                    }
                skipped = self.engine.mark_ignored(skip_keys, titles)

            for index, rating_key in enumerate(keys, start=1):
                with self._lock:
                    self._task["progress"] = index
                result = self.engine.process_rating_key(rating_key, apply=True)
                if result is None:
                    failed += 1
                    errors.append(
                        {
                            "rating_key": str(rating_key),
                            "title": f"ID {rating_key}",
                            "status": "not-found",
                            "notes": ["Тайтл не найден в Plex"],
                        }
                    )
                    continue
                if result.status in {"applied", "downloaded+applied", "ok"}:
                    applied += 1
                    applied_ok = True
                elif result.status == "downloaded":
                    # Subtitle was saved, but Plex has not indexed it yet.
                    pending += 1
                    applied_ok = False
                    remaining.append(_serialize(result, applied=False))
                else:
                    failed += 1
                    applied_ok = False
                    errors.append(
                        {
                            "rating_key": str(rating_key),
                            "title": result.title,
                            "status": result.status,
                            "notes": list(result.notes or []),
                        }
                    )
                if result.changes and not applied_ok and result.status != "downloaded":
                    remaining.append(_serialize(result, applied=False))

            with self._lock:
                handled_keys = set(keys) | set(skip_keys)
                self._pending = [
                    item for item in self._pending if item["rating_key"] not in handled_keys
                ] + remaining
                self._last_apply = {
                    "at": time.time(),
                    "applied": applied,
                    "pending": pending,
                    "failed": failed,
                    "skipped": skipped,
                    "errors": errors,
                }
            suffix = " — подробности ниже" if failed else ""
            self._finish(
                "ok",
                f"Применено: {applied}, ожидают индексации: {pending},"
                f" исключено: {skipped}, с ошибками: {failed}{suffix}",
            )
        except Exception as exc:
            log.exception("Web UI apply failed")
            self._finish("error", "Применение завершилось ошибкой", str(exc))

    def _check_worker(self, keys: list[str]) -> None:
        checked = 0
        full = 0
        forced = 0
        errors = 0
        try:
            for index, rating_key in enumerate(keys, start=1):
                with self._lock:
                    self._task["progress"] = index
                try:
                    item = self.engine.plex.item(rating_key)
                    result = check_item(item, self.engine.plex, self.cfg)
                    self.state.set_subtitle_check(
                        str(rating_key),
                        result["result"],
                        cues=result.get("cues"),
                        size=result.get("size"),
                        source=result.get("source"),
                        detail=str(result.get("detail") or ""),
                        title=plex_title(item),
                    )
                    log.info(
                        "Subtitle check %s: %s (%s)",
                        rating_key,
                        result["result"],
                        result.get("detail") or "",
                    )
                    checked += 1
                    if result["result"] == "full":
                        full += 1
                    elif result["result"] == "forced":
                        forced += 1
                    elif result["result"] == "error":
                        errors += 1
                except Exception as exc:
                    log.exception("Subtitle check failed for %s", rating_key)
                    self.state.set_subtitle_check(
                        str(rating_key),
                        "error",
                        detail=str(exc)[:300],
                    )
                    errors += 1
                    checked += 1

                # Re-evaluate this item so a "full" mark removes it from the
                # pending list and a "forced" mark adds the result badge.
                try:
                    processed = self.engine.process_rating_key(rating_key, apply=False)
                except Exception:
                    log.exception("Cannot refresh checked item %s", rating_key)
                    processed = None
                row = (
                    _serialize(processed, applied=False)
                    if processed is not None and processed.changes
                    else None
                )
                with self._lock:
                    remaining = [
                        entry
                        for entry in self._pending
                        if str(entry.get("rating_key")) != str(rating_key)
                    ]
                    if row is not None:
                        remaining.append(row)
                    self._pending = remaining

            self._finish(
                "ok",
                f"Проверено: {checked}, полных: {full}, forced: {forced}, ошибок: {errors}",
            )
        except Exception as exc:
            log.exception("Web UI subtitle check failed")
            self._finish("error", "Проверка субтитров завершилась ошибкой", str(exc))

    # -- task helpers ---------------------------------------------------
    def _set_task(self, action: str, total: int = 0) -> None:
        with self._lock:
            self._task = {
                "running": True,
                "action": action,
                "started_at": time.time(),
                "finished_at": None,
                "message": "",
                "error": "",
                "progress": 0,
                "total": total,
                "status": "",
            }

    def _finish(self, status: str, message: str, error: str = "") -> None:
        with self._lock:
            self._task.update(
                {
                    "running": False,
                    "finished_at": time.time(),
                    "message": message,
                    "error": error,
                    "status": status,
                }
            )
        self.op_lock.release()


class _Handler(BaseHTTPRequestHandler):
    server_version = f"PlexNativeAudio/{__version__}"

    @property
    def webui(self) -> WebUI:
        return self.server.webui  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003 - stdlib signature
        log.debug("webui: " + fmt, *args)

    # -- auth -----------------------------------------------------------
    def _authorized(self) -> bool:
        if not self.webui.password:
            return True
        expected = "Basic " + base64.b64encode(f"admin:{self.webui.password}".encode()).decode()
        received = self.headers.get("Authorization") or ""
        return hmac.compare_digest(received, expected)

    def _require_auth(self) -> bool:
        if self._authorized():
            return True
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="Plex Native Audio"')
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    # -- responses ------------------------------------------------------
    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise ValueError("expected a JSON object")
        return payload

    # -- routes ---------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802 - stdlib signature
        path = urlparse(self.path).path
        if path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"ok")
            return
        if not self._require_auth():
            return
        if path in STATIC_FILES:
            filename, content_type = STATIC_FILES[path]
            try:
                body = (INDEX_FILE.parent / filename).read_bytes()
            except OSError:
                self._json(404, {"error": "not found"})
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path in {"/", "/index.html"}:
            try:
                body = INDEX_FILE.read_bytes()
            except OSError:
                self._json(500, {"error": "index.html is missing"})
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'",
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/state":
            self._json(200, self.webui.state_payload())
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802 - stdlib signature
        if not self._require_auth():
            return
        path = urlparse(self.path).path
        try:
            payload = self._read_json()
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
            return

        if path == "/api/settings":
            if self.webui.op_lock.locked():
                self._json(409, {"error": "Дождитесь завершения текущей операции"})
                return
            try:
                settings = update_settings(self.webui.cfg, self.webui.engine, payload)
            except SettingsError as exc:
                self._json(400, {"error": str(exc)})
                return
            self._json(200, {"settings": settings})
            return

        if path == "/api/scan":
            ok, error = self.webui.start_scan()
            self._json(202 if ok else 409, {"ok": ok, "error": error})
            return

        if path == "/api/apply":
            keys = payload.get("keys") or []
            skip_keys = payload.get("skip_keys") or []
            if not isinstance(keys, list) or not isinstance(skip_keys, list):
                self._json(400, {"error": "keys and skip_keys must be lists"})
                return
            ok, error = self.webui.start_apply(keys, skip_keys)
            self._json(202 if ok else 409, {"ok": ok, "error": error})
            return

        if path == "/api/check-subtitles":
            keys = payload.get("keys") or []
            if not isinstance(keys, list):
                self._json(400, {"error": "keys must be a list"})
                return
            ok, error = self.webui.start_subtitle_check(keys)
            self._json(202 if ok else 409, {"ok": ok, "error": error})
            return

        if path in {"/api/reset-excluded", "/api/reset-subtitle-checks"}:
            if self.webui.op_lock.locked():
                self._json(409, {"error": "Дождитесь завершения текущей операции"})
                return
            if path == "/api/reset-excluded":
                cleared = self.webui.state.clear_excluded()
            else:
                cleared = self.webui.state.clear_subtitle_checks()
                with self.webui._lock:
                    for entry in self.webui._pending:
                        entry["forced_check"] = ""
                        entry["forced_check_detail"] = ""
            self._json(200, {"cleared": cleared})
            return

        if path in {"/api/restore-excluded", "/api/remove-subtitle-check"}:
            if self.webui.op_lock.locked():
                self._json(409, {"error": "Дождитесь завершения текущей операции"})
                return
            rating_key = str(payload.get("rating_key") or "").strip()
            if not rating_key:
                self._json(400, {"error": "rating_key is required"})
                return
            if path == "/api/restore-excluded":
                removed = self.webui.state.remove_excluded(rating_key)
            else:
                removed = self.webui.state.remove_subtitle_check(rating_key)
                with self.webui._lock:
                    for entry in self.webui._pending:
                        if str(entry.get("rating_key")) == rating_key:
                            entry["forced_check"] = ""
                            entry["forced_check_detail"] = ""
            self._json(200, {"removed": removed})
            return

        self._json(404, {"error": "not found"})
