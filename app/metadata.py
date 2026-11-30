"""Resolve the original (native) language of a Plex item.

Priority:
1. explicit override from config (by title substring or GUID);
2. TMDB original_language for the movie/show;
3. TMDB production/origin country -> primary language;
4. Plex <Country> tags (movies usually have them) -> primary language.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from .languages import canonical, country_language
from .plex import PlexClient
from .tmdb import TmdbClient, TmdbError
from .util import as_list

log = logging.getLogger(__name__)


@dataclass
class Target:
    lang: str | None
    source: str
    imdb_id: str | None = None
    tmdb_id: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


def guid_map(item: dict) -> dict[str, str]:
    result: dict[str, str] = {}
    for guid in as_list(item.get("Guid")):
        raw = str(guid.get("id") or "")
        if "://" not in raw:
            continue
        scheme, value = raw.split("://", 1)
        result[scheme] = value
    return result


def plex_title(item: dict) -> str:
    if item.get("type") == "episode":
        show = item.get("grandparentTitle") or ""
        season = item.get("parentIndex")
        episode = item.get("index")
        name = item.get("title") or ""
        code = f"S{int(season):02d}E{int(episode):02d}" if season and episode else ""
        return f"{show} {code} - {name}".strip(" -")
    title = item.get("title") or ""
    year = item.get("year")
    return f"{title} ({year})" if year else title


class TargetResolver:
    def __init__(self, cfg: dict, plex: PlexClient, tmdb: TmdbClient) -> None:
        self.cfg = cfg
        self.plex = plex
        self.tmdb = tmdb
        self._show_cache: dict[str, Target] = {}

    def resolve(self, item: dict, show: dict | None = None) -> Target:
        base = show or item
        item_type = str(item.get("type") or "")
        is_show_like = bool(show) or item_type in {"episode", "show"}

        if show is not None:
            cache_key = str(show.get("ratingKey") or "")
            if cache_key and cache_key in self._show_cache:
                cached = self._show_cache[cache_key]
                return Target(
                    lang=cached.lang,
                    source=cached.source,
                    imdb_id=cached.imdb_id,
                    tmdb_id=cached.tmdb_id,
                    details=cached.details,
                )

        guids = guid_map(base)
        title = str(base.get("title") or "")
        if show is None and item_type == "episode":
            title = str(item.get("grandparentTitle") or title)

        overridden = self._override(title, guids)
        if overridden:
            target = Target(
                lang=overridden,
                source="override",
                imdb_id=guids.get("imdb"),
                tmdb_id=guids.get("tmdb"),
            )
        else:
            target = self._resolve_metadata(base, guids, is_show_like)

        if show is not None:
            cache_key = str(show.get("ratingKey") or "")
            if cache_key:
                self._show_cache[cache_key] = target
        return target

    # -- internals ------------------------------------------------------
    def _override(self, title: str, guids: dict[str, str]) -> str | None:
        guid_strings = {f"{scheme}://{value}" for scheme, value in guids.items()}
        for rule in as_list(self.cfg["language"].get("overrides")):
            if not isinstance(rule, dict):
                continue
            language = canonical(rule.get("lang"))
            if not language:
                continue
            rule_guid = rule.get("guid")
            if rule_guid and str(rule_guid) in guid_strings:
                return language
            match = rule.get("match")
            if match and str(match).casefold() in title.casefold():
                return language
        return None

    def _resolve_metadata(self, base: dict, guids: dict[str, str], is_show: bool) -> Target:
        tmdb_id = guids.get("tmdb")
        imdb_id = guids.get("imdb")
        media_type = "tv" if is_show else "movie"

        details: dict | None = None
        if self.tmdb.available():
            try:
                if not tmdb_id:
                    external = None
                    if imdb_id:
                        external = self.tmdb.find_by_external_id(imdb_id, "imdb_id")
                    elif guids.get("tvdb"):
                        external = self.tmdb.find_by_external_id(guids["tvdb"], "tvdb_id")
                    if external:
                        media_type, tmdb_id = external
                if tmdb_id:
                    details = self.tmdb.details(media_type, tmdb_id)
            except TmdbError as exc:
                log.warning("TMDB lookup failed for %s: %s", plex_title(base), exc)

        if details:
            language = canonical(details.get("original_language"))
            if language:
                return Target(
                    lang=language,
                    source="tmdb:original_language",
                    imdb_id=details.get("imdb_id") or imdb_id,
                    tmdb_id=str(details.get("tmdb_id") or tmdb_id or ""),
                    details=details,
                )
            language = self._language_from_tmdb_countries(details)
            if language:
                return Target(
                    lang=language,
                    source="tmdb:country",
                    imdb_id=details.get("imdb_id") or imdb_id,
                    tmdb_id=str(details.get("tmdb_id") or tmdb_id or ""),
                    details=details,
                )

        # Plex country tags. Reliable for movies, sometimes present for shows.
        overrides = self.cfg["language"].get("country_map") or {}
        for country in as_list(base.get("Country")):
            language = country_language(country.get("tag"), overrides)
            if language:
                return Target(
                    lang=language,
                    source="plex:country",
                    imdb_id=imdb_id,
                    tmdb_id=tmdb_id,
                    details=details or {},
                )

        return Target(lang=None, source="unknown", imdb_id=imdb_id, tmdb_id=tmdb_id)

    def _language_from_tmdb_countries(self, details: dict) -> str | None:
        overrides = self.cfg["language"].get("country_map") or {}
        for country in as_list(details.get("countries")):
            code = country.get("code") if isinstance(country, dict) else None
            name = country.get("name") if isinstance(country, dict) else None
            language = country_language(code, overrides) or country_language(name, overrides)
            if language:
                return language
        return None
