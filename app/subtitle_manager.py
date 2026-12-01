"""Subtitle acquisition: OpenSubtitles, Plex fallback, quota and file handling."""

from __future__ import annotations

import logging
import time
from pathlib import Path

from .languages import canonical, language_matches, stream_language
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
        release_terms = self.cfg["subtitles"].get("release_priority") or []
        match_release = bool(self.cfg["subtitles"].get("match_release", True))
        log.info("Trying Plex on-demand subtitles for %s", title)
        try:
            results = self.plex.search_subtitles(rating_key, self.subtitle_language)
        except PlexError as exc:
            log.warning("Plex subtitle search failed for %s: %s", title, exc)
            plan.notes.append(f"Plex subtitle search failed: {exc}")
            return item, plan, False

        usable: list[dict] = []
        for stream in results:
            if not stream.get("key") or is_forced_subtitle(stream):
                continue
            language = stream_language(stream)
            if language and not language_matches(language, self.subtitle_language):
                continue
            usable.append(stream)

        if not usable:
            plan.notes.append("no suitable subtitles found in Plex")
            return item, plan, False

        usable.sort(
            key=lambda stream: (
                int(is_text_subtitle(stream)),
                int(not is_hearing_impaired(stream)),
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
                to_int(stream.get("score")),
            ),
            reverse=True,
        )
        best = usable[0]
        log.info(
            "Downloading Plex subtitle for %s: %s",
            title,
            best.get("displayTitle") or best.get("title") or best.get("language") or best.get("key"),
        )
        try:
            self.plex.download_subtitle(
                rating_key,
                str(best["key"]),
                codec=best.get("codec"),
                language=best.get("languageCode") or best.get("language"),
                hearingImpaired=best.get("hearingImpaired"),
                forced=best.get("forced"),
                providerTitle=best.get("providerTitle"),
            )
        except PlexError as exc:
            log.warning("Plex subtitle download failed for %s: %s", title, exc)
            plan.notes.append(f"Plex subtitle download failed: {exc}")
            return item, plan, False

        plan.notes.append("subtitle download requested via Plex")
        try:
            self.plex.refresh(rating_key)
        except PlexError as exc:
            log.debug("Refresh failed for %s: %s", title, exc)

        timeout = int(self.cfg["subtitles"].get("plex_refresh_timeout", 90))
        item = self._wait_for_subtitles(rating_key, timeout)
        new_plan = build_plan(item, plan.target, self.cfg, title)
        if new_plan.needs_subtitle:
            log.warning(
                "Plex subtitle for %s was requested but not indexed within %ss",
                title,
                timeout,
            )
            new_plan.notes.append("Plex subtitle not indexed yet")
            return item, new_plan, False

        self.state.mark_subtitle_attempt(rating_key, "ok")
        new_plan.notes.append("subtitle downloaded via Plex")
        return item, new_plan, True

    # -- shared helpers -------------------------------------------------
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
