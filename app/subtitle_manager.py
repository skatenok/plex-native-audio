"""Subtitle acquisition: OpenSubtitles, Plex fallback, quota and file handling."""

from __future__ import annotations

import logging
import time
from pathlib import Path

from .languages import canonical, language_matches, stream_language, to_iso3
from .metadata import Target
from .opensubtitles import OpenSubtitlesClient, OpenSubtitlesError, OpenSubtitlesQuotaError, movie_hash
from .planner import (
    ItemPlan,
    build_plan,
    is_forced_subtitle,
    is_hearing_impaired,
    is_text_subtitle,
)
from .plex import PlexClient, PlexError
from .release_match import release_score as release_match_score
from .state import State
from .subtitles import (
    looks_like_subtitle,
    map_plex_path,
    prepare_subtitle_bytes,
    save_sidecar,
    sidecar_path,
    upload_to_plex,
)
from .util import as_list, file_stem, to_bool, to_int

log = logging.getLogger(__name__)


class SubtitleManager:
    def __init__(self, cfg: dict, plex: PlexClient, os_client: OpenSubtitlesClient, state: State) -> None:
        self.cfg = cfg
        self.plex = plex
        self.os_client = os_client
        self.state = state
        self.subtitle_language = canonical(cfg["subtitles"]["language"]) or "ru"
        self._os_quota_exhausted = False

    def reset_quota(self) -> None:
        self._os_quota_exhausted = False

    # -- OpenSubtitles --------------------------------------------------
    def ensure_subtitles(self, item: dict, plan: ItemPlan, target: Target) -> tuple[dict, ItemPlan, bool]:
        rating_key = str(item.get("ratingKey"))
        title = plan.title
        cooldown = int(self.cfg["subtitles"]["cooldown_days"])
        remaining = self.state.subtitle_cooldown_remaining(rating_key, cooldown)
        cooldown_blocked = remaining > 0
        if cooldown_blocked:
            days_left = max(1, (remaining + 86399) // 86400)
            log.info(
                "OpenSubtitles cooldown for %s: ~%s day(s) left; trying Plex",
                title,
                days_left,
            )
            plan.notes.append("OpenSubtitles retry cooldown; trying Plex")

        video_name = file_stem(plan.parts[0].file) if plan.parts and plan.parts[0].file else ""
        release_terms = self.cfg["subtitles"].get("release_priority") or []
        match_release = bool(self.cfg["subtitles"].get("match_release", True))
        providers = [
            str(provider).lower()
            for provider in (self.cfg["subtitles"].get("provider_priority") or ["opensubtitles", "plex"])
        ]
        plex_first = providers[:1] == ["plex"]

        if plex_first:
            item, plan, ok = self._ensure_subtitles_via_plex(item, plan, target)
            if ok:
                return item, plan, True
            if cooldown_blocked:
                return item, plan, False

        if cooldown_blocked:
            if bool(self.cfg["subtitles"].get("plex_fallback", True)):
                item, plan, ok = self._ensure_subtitles_via_plex(item, plan, target)
                if ok:
                    return item, plan, True
            return item, plan, False

        if self._os_quota_exhausted:
            return self._failure(
                item,
                plan,
                target,
                "OpenSubtitles quota exhausted for this scan; using Plex",
                "quota-exceeded",
                allow_plex=not plex_first,
            )

        if not self.os_client.available:
            return self._failure(
                item,
                plan,
                target,
                "subtitles missing; OpenSubtitles API key is not configured",
                "not-configured",
                allow_plex=not plex_first,
            )
        if not self.os_client.can_download:
            return self._failure(
                item,
                plan,
                target,
                "subtitles missing; OpenSubtitles login is not configured",
                "not-configured",
                allow_plex=not plex_first,
            )

        mappings = self.cfg["paths"]["mappings"]
        season = to_int(item.get("parentIndex")) or None
        episode = to_int(item.get("index")) or None
        is_episode = bool(season and episode)

        digest = None
        for part in plan.parts:
            container_path = map_plex_path(part.file, mappings)
            if container_path and Path(container_path).exists():
                try:
                    digest = movie_hash(container_path)
                except OSError:
                    digest = None
                break

        details = target.details or {}
        if is_episode:
            query = str(
                details.get("title")
                or item.get("grandparentTitle")
                or item.get("originalTitle")
                or ""
            ).strip() or None
        else:
            query = str(
                details.get("title")
                or item.get("title")
                or item.get("originalTitle")
                or ""
            ).strip() or None

        title_hints = [query] if query else []
        if is_episode:
            episode_title = str(item.get("title") or "").strip()
            if episode_title and episode_title not in title_hints:
                title_hints.append(episode_title)

        try:
            log.info("Searching OpenSubtitles for %s", title)
            candidates = self.os_client.search(
                language=self.subtitle_language,
                imdb_id=None if is_episode else target.imdb_id,
                tmdb_id=None if is_episode else target.tmdb_id,
                parent_imdb_id=target.imdb_id if is_episode else None,
                parent_tmdb_id=target.tmdb_id if is_episode else None,
                season=season,
                episode=episode,
                moviehash=digest,
                query=query,
                title_hints=title_hints,
            )
            log.info("OpenSubtitles returned %s candidate(s) for %s", len(candidates), title)
        except OpenSubtitlesError as exc:
            return self._failure(
                item,
                plan,
                target,
                f"subtitle search failed: {exc}",
                f"search-error: {exc}",
                allow_plex=not plex_first,
            )

        usable = [candidate for candidate in candidates if not candidate.forced]
        if not usable and self.cfg["subtitles"]["accept_forced_fallback"]:
            usable = candidates
        if not usable:
            return self._failure(
                item,
                plan,
                target,
                "no suitable subtitles found on OpenSubtitles",
                "not-found",
                allow_plex=not plex_first,
            )

        usable.sort(
            key=lambda candidate: (
                release_match_score(video_name, candidate.release, release_terms, match_release),
                candidate.score,
            ),
            reverse=True,
        )
        best = usable[0]
        log.info("Downloading subtitles for %s: %s (score %.0f)", title, best.release, best.score)
        try:
            data, _filename = self.os_client.download(best.file_id)
        except OpenSubtitlesQuotaError as exc:
            self._os_quota_exhausted = True
            log.warning(
                "OpenSubtitles quota exhausted; using Plex subtitles for the rest of this scan: %s",
                exc,
            )
            return self._failure(
                item,
                plan,
                target,
                f"subtitle download quota exceeded: {exc}",
                "quota-exceeded",
                allow_plex=not plex_first,
            )
        except OpenSubtitlesError as exc:
            return self._failure(
                item,
                plan,
                target,
                f"subtitle download failed: {exc}",
                f"download-error: {exc}",
                allow_plex=not plex_first,
            )

        data = prepare_subtitle_bytes(data, bool(self.cfg["subtitles"]["convert_to_utf8"]))
        if not looks_like_subtitle(data, int(self.cfg["subtitles"]["min_download_bytes"])):
            return self._failure(
                item,
                plan,
                target,
                "downloaded subtitle looks invalid, skipped",
                "invalid-payload",
                allow_plex=not plex_first,
            )

        upload_mode = self.cfg["subtitles"]["upload_mode"]
        saved = 0
        need_upload = upload_mode == "plex"
        for part in plan.parts:
            if not part.needs_subtitle:
                continue
            if upload_mode == "plex":
                continue
            container_path = map_plex_path(part.file, mappings)
            if not container_path:
                if upload_mode == "sidecar":
                    plan.notes.append(f"no path mapping for {part.file}")
                else:
                    need_upload = True
                continue
            if not Path(container_path).exists():
                # MEDIA_PATH or paths.mappings does not match the real library.
                # Do not create a parallel directory tree in the wrong place.
                log.warning(
                    "Mapped media file not found: %s (check MEDIA_PATH and paths.mappings)",
                    container_path,
                )
                if upload_mode == "sidecar":
                    plan.notes.append(f"media file not found in container: {container_path}")
                else:
                    need_upload = True
                continue
            try:
                save_sidecar(sidecar_path(container_path, self.subtitle_language), data)
                saved += 1
            except OSError as exc:
                log.warning("Cannot write sidecar subtitle for %s: %s", part.file, exc)
                need_upload = True

        uploaded = False
        if need_upload:
            try:
                upload_to_plex(
                    self.plex,
                    rating_key=rating_key,
                    data=data,
                    language=self.subtitle_language,
                    filename=f"{file_stem(plan.parts[0].file)}.{self.subtitle_language}.srt"
                    if plan.parts and plan.parts[0].file
                    else None,
                )
                uploaded = True
            except PlexError as exc:
                if not saved:
                    return self._failure(
                        item,
                        plan,
                        target,
                        f"subtitle upload failed: {exc}",
                        f"upload-error: {exc}",
                        allow_plex=not plex_first,
                    )
                plan.notes.append(f"subtitle upload failed: {exc}")

        if not saved and not uploaded:
            return self._failure(
                item,
                plan,
                target,
                "subtitle could not be saved (no writable mapping)",
                "not-saved",
                allow_plex=not plex_first,
            )

        self.state.mark_subtitle_attempt(rating_key, "ok")
        plan.notes.append(f"subtitle downloaded ({'sidecar' if saved else 'plex upload'})")

        try:
            self.plex.refresh(rating_key)
        except PlexError as exc:
            log.debug("Refresh failed for %s: %s", title, exc)
        item = self._wait_for_subtitles(rating_key, int(self.cfg["subtitles"]["refresh_timeout"]))
        new_plan = build_plan(item, plan.target, self.cfg, title)
        new_plan.notes.append(f"subtitle downloaded ({'sidecar' if saved else 'plex upload'})")
        return item, new_plan, True

    # -- Plex fallback --------------------------------------------------
    def _failure(
        self,
        item: dict,
        plan: ItemPlan,
        target: Target,
        reason: str,
        attempt: str,
        allow_plex: bool = True,
    ) -> tuple[dict, ItemPlan, bool]:
        log.warning("Subtitles for %s: %s", plan.title, reason)
        plan.notes.append(reason)

        if allow_plex and bool(self.cfg["subtitles"].get("plex_fallback", True)):
            item, plan, ok = self._ensure_subtitles_via_plex(item, plan, target)
            if ok:
                return item, plan, True

        self.state.mark_subtitle_attempt(str(item.get("ratingKey")), attempt)
        return item, plan, False

    def _ensure_subtitles_via_plex(
        self,
        item: dict,
        plan: ItemPlan,
        target: Target,
    ) -> tuple[dict, ItemPlan, bool]:
        """Use Plex's own on-demand subtitle search (the manual UI search)."""
        rating_key = str(item.get("ratingKey"))
        title = plan.title
        video_name = file_stem(plan.parts[0].file) if plan.parts and plan.parts[0].file else ""
        log.info("Trying Plex on-demand subtitles for %s", title)
        usable: list[dict] = []
        errors: list[str] = []
        # Plex's own web client asks for ISO-639-2/B (rus) while the rest of
        # the app uses ISO-639-1 (ru). Try both: some PMS builds only match one.
        languages = self._plex_search_languages()
        for language in languages:
            try:
                results = self.plex.search_subtitles(rating_key, language)
            except PlexError as exc:
                errors.append(str(exc))
                log.warning("Plex subtitle search (%s) failed for %s: %s", language, title, exc)
                continue
            log.debug(
                "Plex subtitle search for %s returned %s result(s) (language=%s)",
                title,
                len(results),
                language,
            )
            usable = self._plex_usable_candidates(results, title, video_name)
            if usable:
                break

        if not usable:
            if errors and len(errors) == len(languages):
                plan.notes.append(f"Plex subtitle search failed: {errors[-1]}")
            else:
                plan.notes.append("no suitable subtitles found in Plex")
            return item, plan, False

        best = usable[0]
        log.info(
            "Downloading Plex subtitle for %s: %s (provider=%s)",
            title,
            best.get("displayTitle") or best.get("title") or best.get("language") or best.get("key"),
            best.get("providerTitle") or "-",
        )
        subtitle_ids_before = self._subtitle_ids(item)
        try:
            response = self.plex.download_subtitle(
                rating_key,
                str(best["key"]),
                codec=best.get("codec"),
                language=best.get("languageCode") or best.get("language"),
                hearingImpaired=best.get("hearingImpaired"),
                forced=best.get("forced"),
                providerTitle=best.get("providerTitle"),
            )
            if response:
                log.debug("Plex subtitle download response for %s: %s", title, response)
        except PlexError as exc:
            log.warning("Plex subtitle download failed for %s: %s", title, exc)
            plan.notes.append(f"Plex subtitle download failed: {exc}")
            return item, plan, False

        plan.notes.append("subtitle download requested via Plex")
        timeout = int(self.cfg["subtitles"].get("plex_refresh_timeout", 90))
        # Plex downloads on-demand subtitles asynchronously and updates the
        # item by itself. Do not force a library refresh here: it can race
        # with the download and leave the item without the new stream.
        item, new_stream = self._wait_for_new_subtitle(
            rating_key, subtitle_ids_before, timeout
        )
        if new_stream is None:
            # Last resort after the full wait: refresh once and re-read.
            try:
                self.plex.refresh(rating_key)
            except PlexError as exc:
                log.debug("Refresh failed for %s: %s", title, exc)
            item, new_stream = self._wait_for_new_subtitle(
                rating_key, subtitle_ids_before, 0
            )
        if new_stream is None:
            log.warning(
                "Plex subtitle for %s was requested but not indexed within %ss; streams now: %s",
                title,
                timeout,
                self._subtitle_stream_summary(item),
            )
            plan.notes.append("Plex subtitle not indexed yet")
            return item, build_plan(item, plan.target, self.cfg, title), False

        if to_bool(new_stream.get("forced")):
            # The on-demand search result was non-forced; Plex sometimes
            # mislabels the downloaded track. Trust the selected result.
            new_stream["forced"] = 0

        new_plan = build_plan(item, plan.target, self.cfg, title)
        if new_plan.needs_subtitle:
            log.warning(
                "Plex subtitle for %s was downloaded but is not recognized as full",
                title,
            )
            new_plan.notes.append("Plex subtitle not recognized as full")
            return item, new_plan, False

        self.state.mark_subtitle_attempt(rating_key, "ok")
        new_plan.notes.append("subtitle downloaded via Plex")
        return item, new_plan, True

    # -- shared helpers -------------------------------------------------
    def _plex_search_languages(self) -> list[str]:
        candidates = [self.subtitle_language, to_iso3(self.subtitle_language)]
        return [code for index, code in enumerate(candidates) if code and code not in candidates[:index]]

    def _plex_usable_candidates(
        self,
        results: list[dict],
        title: str,
        video_name: str,
    ) -> list[dict]:
        release_terms = self.cfg["subtitles"].get("release_priority") or []
        match_release = bool(self.cfg["subtitles"].get("match_release", True))
        usable: list[dict] = []
        for stream in results:
            if not stream.get("key"):
                log.debug("Skipping Plex subtitle candidate for %s: no key", title)
                continue
            if is_forced_subtitle(stream):
                log.debug(
                    "Skipping Plex subtitle candidate for %s: forced (%r)",
                    title,
                    stream.get("displayTitle") or stream.get("title"),
                )
                continue
            language = stream_language(stream)
            if language and not language_matches(language, self.subtitle_language):
                log.debug(
                    "Skipping Plex subtitle candidate for %s: language %r",
                    title,
                    language,
                )
                continue
            usable.append(stream)

        # Keep Plex's own relevance order for ties. Explicit release terms and
        # text/non-SDH preferences only reorder when they actually differ.
        def plex_sort_key(stream: dict) -> tuple:
            return (
                release_match_score(
                    video_name,
                    " ".join(
                        str(stream.get(field) or "")
                        for field in (
                            "release",
                            "title",
                            "displayTitle",
                            "extendedDisplayTitle",
                            "providerTitle",
                        )
                    ),
                    release_terms,
                    match_release,
                ),
                int(is_text_subtitle(stream)),
                int(not is_hearing_impaired(stream)),
                to_int(stream.get("score")),
            )

        usable.sort(key=plex_sort_key, reverse=True)
        for stream in usable[:20]:
            log.debug(
                "Plex subtitle candidate for %s: key=%r title=%r displayTitle=%r "
                "provider=%r release=%r language=%r codec=%r forced=%r hi=%r score=%r",
                title,
                stream.get("key"),
                stream.get("title"),
                stream.get("displayTitle"),
                stream.get("providerTitle"),
                stream.get("release"),
                stream.get("languageCode") or stream.get("language"),
                stream.get("codec"),
                stream.get("forced"),
                stream.get("hearingImpaired"),
                stream.get("score"),
            )
        return usable

    @staticmethod
    def _subtitle_stream_summary(item: dict) -> list[dict]:
        summary: list[dict] = []
        for media in as_list(item.get("Media")):
            for part in as_list(media.get("Part")):
                for stream in as_list(part.get("Stream")):
                    if to_int(stream.get("streamType")) != 3:
                        continue
                    summary.append(
                        {
                            "id": stream.get("id"),
                            "language": stream.get("languageCode") or stream.get("language"),
                            "title": stream.get("title") or stream.get("displayTitle"),
                            "forced": stream.get("forced"),
                        }
                    )
        return summary

    @staticmethod
    def _subtitle_ids(item: dict) -> set[str]:
        ids: set[str] = set()
        for media in as_list(item.get("Media")):
            for part in as_list(media.get("Part")):
                for stream in as_list(part.get("Stream")):
                    if to_int(stream.get("streamType")) == 3:
                        ids.add(str(stream.get("id")))
        return ids

    def _wait_for_new_subtitle(
        self,
        rating_key: str,
        before_ids: set[str],
        timeout: int,
    ) -> tuple[dict, dict | None]:
        deadline = time.monotonic() + max(0, timeout)
        item = self.plex.item(rating_key)
        while True:
            for media in as_list(item.get("Media")):
                for part in as_list(media.get("Part")):
                    for stream in as_list(part.get("Stream")):
                        if (
                            to_int(stream.get("streamType")) != 3
                            or str(stream.get("id")) in before_ids
                        ):
                            continue
                        language = stream_language(stream)
                        if language and not language_matches(language, self.subtitle_language):
                            continue
                        return item, stream
            if time.monotonic() >= deadline:
                return item, None
            time.sleep(2)
            try:
                item = self.plex.item(rating_key)
            except PlexError:
                return item, None

    def _wait_for_subtitles(self, rating_key: str, timeout: int) -> dict:
        deadline = time.monotonic() + max(0, timeout)
        item = self.plex.item(rating_key)
        while True:
            if self._has_subtitle(item):
                return item
            if time.monotonic() >= deadline:
                log.debug("Timed out waiting for Plex to index subtitles for %s", rating_key)
                return item
            time.sleep(2)
            try:
                item = self.plex.item(rating_key)
            except PlexError:
                return item

    def _has_subtitle(self, item: dict) -> bool:
        for media in as_list(item.get("Media")):
            for part in as_list(media.get("Part")):
                for stream in as_list(part.get("Stream")):
                    if to_int(stream.get("streamType")) != 3:
                        continue
                    if not to_bool(stream.get("forced")) and canonical(stream_language(stream)) == self.subtitle_language:
                        return True
        return False
