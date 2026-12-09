"""Thin Plex Media Server API client (JSON, header auth)."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any

import requests

from . import __version__
from .util import as_list, media_container

log = logging.getLogger(__name__)


class PlexError(RuntimeError):
    pass


class PlexClient:
    def __init__(
        self,
        url: str,
        token: str,
        verify_ssl: bool = True,
        timeout: int = 30,
    ) -> None:
        self.base_url = url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self._session = requests.Session()
        self._session.headers.update(
            {
                "Accept": "application/json",
                "X-Plex-Token": token,
                "X-Plex-Product": "Plex Native Audio",
                "X-Plex-Version": __version__,
            }
        )
        self._session.verify = verify_ssl
        # Plex is local: never route it through HTTP_PROXY/HTTPS_PROXY/SOCKS5.
        self._session.trust_env = False
        # Last HTTP status/path from stream_bytes(), used for diagnostics.
        self.last_stream_status: int | None = None
        self.last_stream_path: str | None = None

    # -- raw HTTP -------------------------------------------------------
    def _request(self, method: str, path: str, params: dict | None = None, **kwargs) -> requests.Response:
        url = f"{self.base_url}{path}"
        query = dict(params or {})
        try:
            response = self._session.request(method, url, params=query, timeout=self.timeout, **kwargs)
        except requests.RequestException as exc:
            raise PlexError(f"Plex request failed ({method} {path}): {exc}") from exc

        if response.status_code == 401:
            raise PlexError("Plex rejected the token (401). Check plex.token / PLEX_TOKEN.")
        if not response.ok:
            raise PlexError(f"Plex request failed ({method} {path}): HTTP {response.status_code}")
        return response

    def get(self, path: str, params: dict | None = None) -> dict:
        return self._json(self._request("GET", path, params), path)

    @staticmethod
    def _json(response: requests.Response, path: str) -> dict:
        if not response.content:
            return {}
        try:
            payload = response.json()
        except ValueError as exc:
            raise PlexError(f"Plex returned invalid JSON for {path}") from exc
        return payload if isinstance(payload, dict) else {}

    # -- discovery ------------------------------------------------------
    def server_info(self) -> dict:
        return media_container(self.get("/"))

    def sections(self) -> list[dict]:
        container = media_container(self.get("/library/sections"))
        return as_list(container.get("Directory"))

    def _paginate(self, path: str, params: dict | None = None, page_size: int = 200) -> Iterator[dict]:
        start = 0
        while True:
            query = dict(params or {})
            query["X-Plex-Container-Start"] = start
            query["X-Plex-Container-Size"] = page_size
            container = media_container(self.get(path, query))
            batch = as_list(container.get("Metadata")) or as_list(container.get("Directory"))
            for item in batch:
                yield item
            if len(batch) < page_size:
                break
            start += page_size

    def section_items(self, section_key: str, page_size: int = 200) -> Iterator[dict]:
        yield from self._paginate(
            f"/library/sections/{section_key}/all",
            {"includeGuids": 1},
            page_size=page_size,
        )

    def all_leaves(self, show_key: str, page_size: int = 200) -> Iterator[dict]:
        yield from self._paginate(
            f"/library/metadata/{show_key}/allLeaves",
            {"includeGuids": 1},
            page_size=page_size,
        )

    def item(self, rating_key: str | int) -> dict:
        container = media_container(self.get(f"/library/metadata/{rating_key}"))
        items = as_list(container.get("Metadata"))
        if not items:
            raise PlexError(f"Plex item not found: {rating_key}")
        return items[0]

    # -- playback stream selection --------------------------------------
    def refresh(self, rating_key: str | int, force: bool = True) -> None:
        params = {"force": 1} if force else None
        self._request("GET", f"/library/metadata/{rating_key}/refresh", params)

    def set_streams(
        self,
        part_id: str | int,
        audio_stream_id: str | int | None = None,
        subtitle_stream_id: str | int | None = None,
        token: str | None = None,
    ) -> None:
        """Set the selected streams for a media part.

        This is the same unofficial endpoint used by python-plexapi:
            PUT /library/parts/{id}?allParts=1&audioStreamID=..&subtitleStreamID=..
        """
        params: dict[str, Any] = {"allParts": 1}
        if audio_stream_id is not None:
            params["audioStreamID"] = audio_stream_id
        if subtitle_stream_id is not None:
            params["subtitleStreamID"] = subtitle_stream_id
        # Call-level headers override the session token, so a shared user's
        # selection is stored for that user and not for the server owner.
        headers = {"X-Plex-Token": token} if token else None
        self._request("PUT", f"/library/parts/{part_id}", params, headers=headers)
        log.debug("set streams: part=%s audio=%s subtitle=%s", part_id, audio_stream_id, subtitle_stream_id)

    def upload_subtitle(
        self,
        rating_key: str | int,
        data: bytes,
        language: str,
        filename: str,
    ) -> None:
        """Upload an external subtitle to Plex (stored in Plex metadata storage)."""
        self._request(
            "POST",
            f"/library/metadata/{rating_key}/subtitles",
            {"title": filename, "language": language, "format": "srt"},
            data=data,
            headers={"Content-Type": "text/plain; charset=utf-8"},
        )

    def search_subtitles(
        self,
        rating_key: str | int,
        language: str,
        hearing_impaired: int = 0,
        forced: int = 0,
    ) -> list[dict]:
        """Plex on-demand subtitle search (requires Plex Pass)."""
        container = media_container(
            self.get(
                f"/library/metadata/{rating_key}/subtitles",
                {
                    "language": language,
                    "hearingImpaired": hearing_impaired,
                    "forced": forced,
                },
            )
        )
        return (
            as_list(container.get("Stream"))
            or as_list(container.get("Metadata"))
            or as_list(container.get("Video"))
        )

    def download_subtitle(self, rating_key: str | int, stream_key: str, **extra: Any) -> dict:
        """Ask Plex to download one result of the on-demand subtitle search.

        Plex performs the download asynchronously. The response is usually an
        empty MediaContainer, but it can contain an error, so return it to the
        caller for diagnostics.
        """
        params: dict[str, Any] = {"key": stream_key}
        for key in ("codec", "language", "hearingImpaired", "forced", "providerTitle"):
            value = extra.get(key)
            if value in (None, ""):
                continue
            # requests would encode Python booleans as "True"/"False"; Plex
            # expects the 1/0 form used by its own web client.
            if isinstance(value, bool):
                value = int(value)
            params[key] = value
        path = f"/library/metadata/{rating_key}/subtitles"
        return self._json(self._request("PUT", path, params), path)

    def stream_bytes(
        self,
        stream_key: str,
        extensions: str | list[str] | None = None,
        max_bytes: int = 2_000_000,
        timeout: float | None = None,
    ) -> bytes | None:
        """Fetch a subtitle stream body (sidecar/uploaded/on-demand).

        Plex exposes sidecar and downloaded subtitles at
        ``/library/streams/<id>.<format>``; some builds also accept the key
        without an extension. Embedded streams usually answer 501 here.
        Returns None when the stream is not fetchable.
        """
        key = str(stream_key or "").strip()
        if not key:
            return None
        if isinstance(extensions, str):
            extensions = [extensions]
        exts = [str(ext).lstrip(".").lower() for ext in (extensions or []) if ext]
        paths: list[str] = []
        for ext in exts:
            base, separator, query = key.partition("?")
            if base.lower().endswith("." + ext):
                candidate = key
            else:
                candidate = f"{base}.{ext}{separator}{query}"
            if candidate not in paths:
                paths.append(candidate)
        if key not in paths:
            paths.append(key)

        self.last_stream_status = None
        self.last_stream_path = None
        for path in paths:
            url = path if path.startswith(("http://", "https://")) else f"{self.base_url}{path}"
            try:
                with self._session.get(
                    url,
                    timeout=timeout or self.timeout,
                    stream=True,
                    headers={"Accept": "*/*"},
                ) as response:
                    self.last_stream_status = response.status_code
                    self.last_stream_path = path
                    if not response.ok:
                        log.debug(
                            "Plex stream %s returned HTTP %s", path, response.status_code
                        )
                        # 501 means the stream is embedded, not a sidecar file;
                        # other extensions will not help.
                        if response.status_code in {403, 501}:
                            return None
                        continue
                    chunks: list[bytes] = []
                    total = 0
                    for chunk in response.iter_content(65536):
                        if not chunk:
                            continue
                        chunks.append(chunk)
                        total += len(chunk)
                        if total >= max_bytes:
                            break
                    return b"".join(chunks)
            except requests.Timeout:
                log.debug("Plex stream %s timed out", path)
                return None
            except requests.RequestException as exc:
                log.debug("Cannot fetch Plex stream %s: %s", path, exc)
        return None

    # -- helpers --------------------------------------------------------
    @staticmethod
    def has_streams(item: dict) -> bool:
        for media in as_list(item.get("Media")):
            for part in as_list(media.get("Part")):
                if as_list(part.get("Stream")):
                    return True
        return False

    @staticmethod
    def labels(item: dict) -> set[str]:
        return {str(label.get("tag") or "") for label in as_list(item.get("Label"))}
