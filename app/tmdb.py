"""Minimal TMDB client with an SQLite-backed cache."""

from __future__ import annotations

import re
import time
from typing import Any

import requests

from .network import is_dns_error, is_route_error
from .state import State
from .util import as_list, redact


class TmdbError(RuntimeError):
    pass


class TmdbClient:
    BASE_URL = "https://api.themoviedb.org/3"

    def __init__(
        self,
        token: str,
        language: str = "en-US",
        timeout: int = 20,
        cache: State | None = None,
        cache_days: int = 30,
        proxy: str | None = None,
    ) -> None:
        self.token = (token or "").strip()
        self.language = language or "en-US"
        self.timeout = timeout
        self.cache = cache
        self.cache_days = cache_days
        self.proxy = proxy
        self._session = requests.Session()
        self._session.headers["Accept"] = "application/json"
        if proxy:
            self._session.proxies.update({"http": proxy, "https": proxy})
        # A v3 API key is 32 hex characters, anything else is treated as a v4 bearer token.
        self._use_api_key = bool(re.fullmatch(r"[0-9a-fA-F]{32}", self.token))

    # -- public ---------------------------------------------------------
    def available(self) -> bool:
        return bool(self.token)

    def details(self, media_type: str, tmdb_id: str) -> dict | None:
        """Return normalised details for a movie or show (cached)."""
        media_type = "tv" if media_type in {"show", "tv", "episode"} else "movie"
        if not tmdb_id:
            return None

        if self.cache:
            cached = self.cache.get_tmdb(media_type, tmdb_id, self.cache_days)
            if cached:
                return cached

        path = f"/{'movie' if media_type == 'movie' else 'tv'}/{tmdb_id}"
        data = self._get(path, {"append_to_response": "external_ids"})
        if not data:
            return None

        normalised = self._normalise(media_type, tmdb_id, data)
        if self.cache:
            self.cache.put_tmdb(media_type, tmdb_id, normalised)
        return normalised

    def find_by_external_id(self, external_id: str, source: str) -> tuple[str, str] | None:
        """Resolve an IMDb/TVDB id to (media_type, tmdb_id)."""
        if not external_id or not self.available():
            return None
        data = self._get(f"/find/{external_id}", {"external_source": source})
        if not data:
            return None
        for key, media_type in (("movie_results", "movie"), ("tv_results", "tv")):
            for result in as_list(data.get(key)):
                if result.get("id"):
                    return media_type, str(result["id"])
        return None

    # -- internals ------------------------------------------------------
    def _normalise(self, media_type: str, tmdb_id: str, data: dict) -> dict:
        countries: list[dict[str, str]] = []
        for entry in as_list(data.get("origin_country")):
            if isinstance(entry, str):
                countries.append({"code": entry.upper(), "name": entry})
        for entry in as_list(data.get("production_countries")):
            if isinstance(entry, dict):
                countries.append(
                    {
                        "code": str(entry.get("iso_3166_1") or "").upper(),
                        "name": str(entry.get("name") or ""),
                    }
                )

        spoken: list[str] = []
        for entry in as_list(data.get("spoken_languages")):
            if isinstance(entry, dict) and entry.get("iso_639_1"):
                spoken.append(str(entry["iso_639_1"]).lower())

        external = data.get("external_ids") or {}
        imdb_id = data.get("imdb_id") or external.get("imdb_id")

        return {
            "media_type": media_type,
            "tmdb_id": str(tmdb_id),
            "title": data.get("title") or data.get("name") or "",
            "original_language": (data.get("original_language") or "").lower() or None,
            "countries": [c for c in countries if c["code"] or c["name"]],
            "spoken_languages": spoken,
            "imdb_id": imdb_id,
            "year": (data.get("release_date") or data.get("first_air_date") or "")[:4] or None,
        }

    def _get(self, path: str, params: dict | None = None) -> dict | None:
        if not self.available():
            return None
        query = dict(params or {})
        headers: dict[str, str] = {}
        if self._use_api_key:
            query["api_key"] = self.token
        else:
            headers["Authorization"] = f"Bearer {self.token}"
        query.setdefault("language", self.language)

        url = f"{self.BASE_URL}{path}"
        for attempt in range(3):
            try:
                response = self._session.get(url, params=query, headers=headers, timeout=self.timeout)
            except requests.RequestException as exc:
                if attempt == 2:
                    message = f"TMDB request failed: {redact(exc)}"
                    if is_route_error(exc):
                        message += (
                            " | No route to api.themoviedb.org from the container."
                            " Check Docker egress/firewall; if IPv6 is broken, set FORCE_IPV4=true."
                        )
                    elif is_dns_error(exc):
                        message += (
                            " | DNS resolution failed inside the container."
                            " Check Docker DNS settings (daemon.json or --dns)."
                        )
                    if self.proxy and ("socks" in str(exc).lower() or "timed out" in str(exc).lower()):
                        message += " | SOCKS5 is configured; run 'python -m app proxy-test' for details."
                    raise TmdbError(message) from exc
                time.sleep(1 + attempt)
                continue

            if response.status_code == 404:
                return None
            if response.status_code == 401:
                raise TmdbError("TMDB rejected the token (401). Check tmdb.token / TMDB_TOKEN.")
            if response.status_code == 429:
                delay = min(float(response.headers.get("Retry-After", "2") or 2), 10)
                time.sleep(delay)
                continue
            if response.status_code >= 500 and attempt < 2:
                time.sleep(1 + attempt)
                continue
            if not response.ok:
                raise TmdbError(f"TMDB request failed: HTTP {response.status_code} for {path}")

            try:
                payload: Any = response.json()
            except ValueError as exc:
                raise TmdbError(f"TMDB returned invalid JSON for {path}") from exc
            return payload if isinstance(payload, dict) else None
        raise TmdbError(f"TMDB request failed after retries: {path}")
