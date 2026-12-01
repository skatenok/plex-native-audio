"""OpenSubtitles.com REST API v1 client (search + download)."""

from __future__ import annotations

import gzip
import io
import logging
import re
import struct
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

from . import __version__
from .network import is_dns_error, is_route_error
from .util import redact

log = logging.getLogger(__name__)


class OpenSubtitlesError(RuntimeError):
    pass


class OpenSubtitlesQuotaError(OpenSubtitlesError):
    """The account's 24h download quota is exhausted."""


@dataclass
class Candidate:
    file_id: int
    language: str
    format: str
    downloads: int
    hash_match: bool
    forced: bool
    hearing_impaired: bool
    release: str
    score: float
    season: int | None = None
    episode: int | None = None


def movie_hash(path: str | Path, chunk_size: int = 65536) -> str:
    """OpenSubtitles movie hash: file size + sum of the first/last 64 KiB as uint64."""
    file_path = Path(path)
    size = file_path.stat().st_size
    if size < chunk_size * 2:
        chunk_size = max(1, size // 2)

    def checksum(chunk: bytes) -> int:
        usable = len(chunk) - (len(chunk) % 8)
        if usable <= 0:
            return 0
        return sum(struct.unpack(f"<{usable // 8}Q", chunk[:usable]))

    with file_path.open("rb") as handle:
        head = handle.read(chunk_size)
        handle.seek(max(0, size - chunk_size))
        tail = handle.read(chunk_size)

    total = size + checksum(head) + checksum(tail)
    return f"{total & 0xFFFFFFFFFFFFFFFF:016x}"


class OpenSubtitlesClient:
    BASE_URL = "https://api.opensubtitles.com/api/v1"

    def __init__(
        self,
        api_key: str,
        username: str = "",
        password: str = "",
        user_agent: str = f"PlexNativeAudio/{__version__}",
        timeout: int = 25,
        proxy: str | None = None,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.username = (username or "").strip()
        self.password = password or ""
        self.user_agent = user_agent
        self.timeout = timeout
        self._session = requests.Session()
        if proxy:
            self._session.proxies.update({"http": proxy, "https": proxy})
        self._token: str | None = None
        self._token_time = 0.0

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    @property
    def can_download(self) -> bool:
        return bool(self.api_key and self.username and self.password)

    # -- public ---------------------------------------------------------
    def search(
        self,
        *,
        language: str = "ru",
        imdb_id: str | None = None,
        tmdb_id: str | None = None,
        parent_imdb_id: str | None = None,
        parent_tmdb_id: str | None = None,
        season: int | None = None,
        episode: int | None = None,
        moviehash: str | None = None,
        query: str | None = None,
    ) -> list[Candidate]:
        if not self.available:
            return []

        params: dict[str, Any] = {"languages": language}
        is_episode = season is not None and episode is not None

        if is_episode:
            params["type"] = "episode"
            parent_imdb = _digits(parent_imdb_id)
            parent_tmdb = _digits(parent_tmdb_id)
            if parent_imdb:
                params["parent_imdb_id"] = parent_imdb
            elif parent_tmdb:
                params["parent_tmdb_id"] = parent_tmdb
            elif query:
                params["query"] = query
            params["season_number"] = int(season)
            params["episode_number"] = int(episode)
        else:
            params["type"] = "movie"
            imdb = _digits(imdb_id)
            tmdb = _digits(tmdb_id)
            if imdb:
                params["imdb_id"] = imdb
            elif tmdb:
                params["tmdb_id"] = tmdb
            elif query:
                params["query"] = query
        if moviehash:
            params["moviehash"] = moviehash

        def fetch(query_params: dict) -> list[Candidate]:
            return self._parse(self._get("/subtitles", query_params))

        candidates = fetch(params)
        if not candidates and moviehash:
            params.pop("moviehash", None)
            candidates = fetch(params)

        # Anime and localized titles often have no matching IMDb/TMDB id in
        # Plex. Fall back to the title, like Plex's manual subtitle search.
        if not candidates and query:
            fallback: dict[str, Any] = {
                "languages": language,
                "type": params["type"],
                "query": query,
            }
            if is_episode:
                fallback["season_number"] = int(season)
                fallback["episode_number"] = int(episode)
            if fallback != params:
                log.debug("OpenSubtitles fallback by title: %s", query)
                candidates = fetch(fallback)
            if not candidates and is_episode:
                fallback.pop("season_number", None)
                fallback.pop("episode_number", None)
                if fallback != params:
                    candidates = fetch(fallback)

        if is_episode and candidates:
            # When a title fallback is used, OpenSubtitles may return other
            # seasons/episodes. Prefer exact matches; if feature details are
            # present but none match, do not download a wrong episode.
            exact = [
                candidate
                for candidate in candidates
                if candidate.season is None
                or (
                    candidate.season == int(season)
                    and candidate.episode == int(episode)
                )
            ]
            candidates = exact

        candidates.sort(key=lambda candidate: candidate.score, reverse=True)
        return candidates

    def download(self, file_id: int) -> tuple[bytes, str]:
        if not self.can_download:
            raise OpenSubtitlesError(
                "OpenSubtitles download requires api_key, username and password (free account works)"
            )

        payload = self._request(
            "POST",
            "/download",
            json_body={"file_id": int(file_id), "sub_format": "srt"},
            auth=True,
        )
        link = payload.get("link")
        if not link:
            raise OpenSubtitlesError(f"OpenSubtitles download did not return a link: {payload}")
        filename = str(payload.get("file_name") or "subtitle.srt")

        try:
            response = self._session.get(
                link,
                timeout=self.timeout,
                headers={"User-Agent": self.user_agent},
                allow_redirects=True,
            )
        except requests.RequestException as exc:
            raise OpenSubtitlesError(f"Subtitle download failed: {exc}") from exc
        if not response.ok:
            raise OpenSubtitlesError(f"Subtitle download failed: HTTP {response.status_code}")

        data = response.content
        if data[:2] == b"\x1f\x8b" or link.endswith(".gz"):
            try:
                data = gzip.decompress(data)
            except OSError as exc:
                raise OpenSubtitlesError("Subtitle archive could not be unpacked") from exc
        if data[:2] == b"PK":
            try:
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    names = [
                        name
                        for name in archive.namelist()
                        if name.lower().endswith((".srt", ".ass", ".ssa", ".vtt", ".txt"))
                    ]
                    if not names:
                        raise OpenSubtitlesError("Subtitle archive does not contain subtitle files")
                    names.sort(key=lambda name: (not name.lower().endswith(".srt"), name))
                    data = archive.read(names[0])
            except (OSError, zipfile.BadZipFile) as exc:
                raise OpenSubtitlesError("Subtitle archive could not be unpacked") from exc
        if not data:
            raise OpenSubtitlesError("Subtitle download returned an empty file")

        remaining = payload.get("remaining")
        if remaining is not None:
            log.info("OpenSubtitles downloads remaining: %s", remaining)
        return data, filename

    # -- internals ------------------------------------------------------
    def _headers(self, auth: bool) -> dict[str, str]:
        headers = {
            "Api-Key": self.api_key,
            "User-Agent": self.user_agent,
            "Accept": "application/json",
        }
        if auth:
            headers["Authorization"] = f"Bearer {self._ensure_token()}"
        return headers

    def _ensure_token(self) -> str:
        if self._token and time.time() - self._token_time < 23 * 3600:
            return self._token
        if not (self.username and self.password):
            raise OpenSubtitlesError("OpenSubtitles login is not configured")

        self._token = None
        payload = self._request(
            "POST",
            "/login",
            json_body={"username": self.username, "password": self.password},
            auth=False,
        )
        token = payload.get("token")
        if not token:
            raise OpenSubtitlesError(f"OpenSubtitles login failed: {payload}")
        self._token = str(token)
        self._token_time = time.time()
        return self._token

    def _get(self, path: str, params: dict | None = None) -> dict:
        return self._request("GET", path, params=params, auth=False)

    def _request(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        json_body: dict | None = None,
        auth: bool = False,
    ) -> dict:
        url = f"{self.BASE_URL}{path}"
        last_error: Exception | None = None

        for attempt in range(3):
            try:
                response = self._session.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    headers=self._headers(auth),
                    timeout=self.timeout,
                )
            except requests.RequestException as exc:
                last_error = exc
                time.sleep(1 + attempt)
                continue

            if response.status_code == 429:
                delay = min(float(response.headers.get("Retry-After", "2") or 2), 10)
                log.warning("OpenSubtitles rate limit, waiting %.1fs", delay)
                time.sleep(delay)
                continue
            if response.status_code in {401, 403} and auth and attempt == 0:
                self._token = None
                continue
            if response.status_code == 404:
                return {}
            if response.status_code == 406 and method == "GET" and path == "/subtitles":
                # OpenSubtitles uses 406 for "no results" on search, but for
                # /download it means quota/other error and must be shown.
                return {}
            if response.status_code == 406 and path == "/download":
                body = redact(response.text[:500])
                if re.search(r'"?remaining"?\s*:\s*-1', body) or any(
                    marker in body.lower()
                    for marker in ("quota", "allowed", "24h", "limit")
                ):
                    raise OpenSubtitlesQuotaError(
                        f"OpenSubtitles download quota exceeded: {body}"
                    )
            if not response.ok:
                raise OpenSubtitlesError(
                    f"OpenSubtitles request failed: HTTP {response.status_code} for {path}:"
                    f" {redact(response.text[:200])}"
                )
            try:
                payload = response.json()
            except ValueError:
                return {}
            return payload if isinstance(payload, dict) else {}

        message = f"OpenSubtitles request failed: {redact(last_error or 'unknown error')}"
        if isinstance(last_error, BaseException):
            if is_route_error(last_error):
                message += (
                    " | No route to api.opensubtitles.com from the container."
                    " Check Docker egress/firewall; if IPv6 is broken, set FORCE_IPV4=true."
                )
            elif is_dns_error(last_error):
                message += " | DNS resolution failed inside the container."
        raise OpenSubtitlesError(message)

    @staticmethod
    def _parse(payload: dict) -> list[Candidate]:
        candidates: list[Candidate] = []
        for entry in payload.get("data") or []:
            attributes = entry.get("attributes") or {}
            files = attributes.get("files") or []
            if not files:
                continue
            file_id = files[0].get("file_id")
            if not file_id:
                continue

            release = str(attributes.get("release") or "")
            file_name = str(files[0].get("file_name") or "")
            subtitle_format = str(attributes.get("format") or Path(file_name).suffix.lstrip(".") or "").lower()
            hash_match = bool(attributes.get("moviehash_match"))
            forced = bool(attributes.get("foreign_parts_only"))
            hearing_impaired = bool(attributes.get("hearing_impaired"))
            downloads = int(attributes.get("download_count") or 0)
            ratings = float(attributes.get("ratings") or 0)
            feature = attributes.get("feature_details") or {}
            season = feature.get("season_number")
            episode = feature.get("episode_number")

            score = 0.0
            if hash_match:
                score += 1000
            if forced:
                score -= 300
            if hearing_impaired:
                score -= 100
            if subtitle_format in {"srt", "subrip"}:
                score += 80
            score += min(downloads, 500) / 10.0
            score += ratings * 5

            candidates.append(
                Candidate(
                    file_id=int(file_id),
                    language=str(attributes.get("language") or "").lower(),
                    format=subtitle_format,
                    downloads=downloads,
                    hash_match=hash_match,
                    forced=forced,
                    hearing_impaired=hearing_impaired,
                    release=release or file_name,
                    score=score,
                    season=_optional_int(season),
                    episode=_optional_int(episode),
                )
            )
        return candidates


def _optional_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _digits(value: str | None) -> str | None:
    if not value:
        return None
    text = str(value).strip()
    text = re.sub(r"^tt", "", text, flags=re.IGNORECASE)
    return text if text.isdigit() else None
