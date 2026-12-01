"""Scan orchestration: resolve language, plan streams, fetch subtitles, apply."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

from .languages import canonical, language_matches, stream_language
from .metadata import Target, TargetResolver, plex_title
from .opensubtitles import (
    OpenSubtitlesClient,
    OpenSubtitlesError,
    OpenSubtitlesQuotaError,
    movie_hash,
)
from .planner import (
    ItemPlan,
    PartPlan,
    build_plan,
    describe_stream,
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
from .util import as_list, to_bool, to_int

log = logging.getLogger(__name__)

PROCESSED_STATUSES = {"applied", "downloaded+applied"}

# Bump this when track/subtitle selection rules change, so already processed
# items are evaluated once with the new logic.
SELECTION_RULES_VERSION = 2


def settings_fingerprint(cfg: dict) -> str:
    """Hash of the settings that affect track selection.

    When the user changes language/priority/etc., the fingerprint changes and
    previously processed titles are evaluated again.
    """
    data = {
        "audio": {
            key: cfg["audio"].get(key)
            for key in ("mode", "language", "fallback", "priority", "codec_priority", "prefer_adult")
        },
        "subtitles": {
            key: cfg["subtitles"].get(key)
            for key in (
                "language",
                "mode",
                "download",
                "accept_forced_fallback",
                "trust_unknown",
                "keep_selected_forced",
                "plex_fallback",
                "provider_priority",
                "release_priority",
                "match_release",
            )
        },
        "language": cfg.get("language") or {},
        "users": [
            entry.get("token")
            for entry in cfg["plex"].get("user_tokens") or []
            if isinstance(entry, dict)
        ],
        "rules_version": SELECTION_RULES_VERSION,
    }
    payload = json.dumps(data, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


@dataclass
class ItemResult:
    kind: str
    title: str
    target: str | None
    audio: str
    subtitles: str
    status: str
    notes: list[str] = field(default_factory=list)
    rating_key: str = ""
    changes: list[str] = field(default_factory=list)
    show_title: str = ""
    season: int = 0
    episode: int = 0


class Engine:
    def __init__(
        self,
        cfg: dict,
        plex: PlexClient,
        resolver: TargetResolver,
        os_client: OpenSubtitlesClient,
        state: State,
    ) -> None:
        self.cfg = cfg
        self.plex = plex
        self.resolver = resolver
        self.os_client = os_client
        self.state = state
        self.subtitle_language = canonical(cfg["subtitles"]["language"]) or "ru"
        self.ignore_labels = {label.casefold() for label in cfg["scan"]["ignore_labels"]}
        self.page_size = int(cfg["scan"]["page_size"])
        self.fetch_details = cfg["scan"]["fetch_details"]
        self._settings_hash = settings_fingerprint(cfg)
        self.last_scan_skipped = 0
        self._os_quota_exhausted = False

    def refresh_settings(self) -> None:
        """Re-read values that are cached from cfg (called by the web UI)."""
        self.subtitle_language = canonical(self.cfg["subtitles"]["language"]) or "ru"
        self.ignore_labels = {label.casefold() for label in self.cfg["scan"]["ignore_labels"]}
        self.page_size = int(self.cfg["scan"]["page_size"])
        self.fetch_details = self.cfg["scan"]["fetch_details"]
        self._settings_hash = settings_fingerprint(self.cfg)

    # -- scan -----------------------------------------------------------
    def scan(
        self,
        apply: bool | None = None,
        recent_days: int | None = None,
        library: str | None = None,
        limit: int | None = None,
    ) -> list[ItemResult]:
        apply = bool(self.cfg["scan"]["apply"] if apply is None else apply)
        recent_days = int(self.cfg["scan"]["recent_days"] if recent_days is None else recent_days)
        limit = int(self.cfg["scan"]["limit"] if limit is None else limit)
        cutoff = time.time() - recent_days * 86400 if recent_days > 0 else 0

        self._settings_hash = settings_fingerprint(self.cfg)
        self._os_quota_exhausted = False
        results: list[ItemResult] = []
        processed = 0
        skipped = 0
        include = [name.casefold() for name in self.cfg["libraries"]["include"]]
        exclude = [name.casefold() for name in self.cfg["libraries"]["exclude"]]

        for section in self.plex.sections():
            section_type = str(section.get("type") or "")
            tag = str(section.get("title") or "")
            if section_type not in {"movie", "show"}:
                continue
            if library and library.casefold() not in tag.casefold():
                continue
            if include and tag.casefold() not in include:
                continue
            if tag.casefold() in exclude:
                log.info("Skipping library %s (excluded)", tag)
                continue

            log.info("Scanning library %s (%s)", tag, section_type)
            section_key = str(section.get("key") or "")

            if section_type == "movie":
                for raw_item in self.plex.section_items(section_key, self.page_size):
                    if limit and processed >= limit:
                        break
                    if self._ignored(raw_item):
                        continue
                    if self._is_processed(raw_item):
                        skipped += 1
                        continue
                    item = self._hydrate(raw_item)
                    if cutoff and to_int(item.get("addedAt")) and to_int(item.get("addedAt")) < cutoff:
                        continue
                    result = self._safe_process(item, apply=apply)
                    results.append(result)
                    processed += 1
                    if processed % 25 == 0:
                        log.info("Processed %s items...", processed)
                continue

            for raw_show in self.plex.section_items(section_key, self.page_size):
                if limit and processed >= limit:
                    break
                if self._ignored(raw_show):
                    continue
                try:
                    show = self.plex.item(raw_show.get("ratingKey"))
                except PlexError as exc:
                    log.warning("Cannot load show %s: %s", raw_show.get("title"), exc)
                    continue
                if self._ignored(show):
                    continue

                target = self.resolver.resolve(show)
                if target.lang is None:
                    log.debug("No native language for %s, skipping", plex_title(show))
                    continue

                try:
                    episodes = self.plex.all_leaves(str(show.get("ratingKey")), self.page_size)
                    for raw_episode in episodes:
                        if limit and processed >= limit:
                            break
                        if cutoff and to_int(raw_episode.get("addedAt")) and to_int(raw_episode.get("addedAt")) < cutoff:
                            continue
                        if self._is_processed(raw_episode):
                            skipped += 1
                            continue
                        episode = self._hydrate(raw_episode)
                        result = self._safe_process(episode, target=target, apply=apply)
                        results.append(result)
                        processed += 1
                        if processed % 25 == 0:
                            log.info("Processed %s items...", processed)
                except PlexError as exc:
                    log.warning("Cannot load episodes for %s: %s", show.get("title"), exc)

        self.last_scan_skipped = skipped
        log.info(
            "Scan finished: %s item(s), skipped already processed: %s",
            len(results),
            skipped,
        )
        return results

    def process_rating_key(self, rating_key: str | int, apply: bool = True) -> ItemResult | None:
        """Process a single item (used by the web UI manual apply)."""
        try:
            item = self.plex.item(rating_key)
        except PlexError as exc:
            log.warning("Item %s not found: %s", rating_key, exc)
            return None

        target: Target | None = None
        if item.get("type") == "episode" and item.get("grandparentRatingKey"):
            try:
                show = self.plex.item(item["grandparentRatingKey"])
                if self._ignored(show):
                    return None
                target = self.resolver.resolve(show)
            except PlexError as exc:
                log.warning("Cannot load show for episode %s: %s", rating_key, exc)
                return None

        return self._safe_process(item, target=target, apply=apply)

    # -- per item -------------------------------------------------------
    def _safe_process(self, item: dict, target: Target | None = None, apply: bool = True) -> ItemResult:
        title = plex_title(item)
        kind = "episode" if item.get("type") == "episode" else "movie"
        try:
            return self._process(item, target=target, apply=apply)
        except Exception as exc:  # keep scanning even when one item is broken
            log.exception("Failed to process %s", title)
            return ItemResult(
                kind=kind,
                title=title,
                target=None,
                audio="-",
                subtitles="-",
                status="error",
                notes=[str(exc)],
                rating_key=str(item.get("ratingKey") or ""),
            )

    def _process(self, item: dict, target: Target | None, apply: bool) -> ItemResult:
        title = plex_title(item)
        kind = "episode" if item.get("type") == "episode" else "movie"
        target = target or self.resolver.resolve(item)
        audio_target = self._audio_target(target)

        if audio_target is None:
            return ItemResult(
                kind,
                title,
                None,
                "-",
                "-",
                "no-language",
                ["native language not resolved"],
                rating_key=str(item.get("ratingKey") or ""),
            )

        plan = build_plan(item, audio_target, self.cfg, title)
        downloaded = False
        if apply and plan.needs_subtitle and self.cfg["subtitles"]["download"]:
            item, plan, downloaded = self._ensure_subtitles(item, plan, target)

        changed = False
        applied_users: list[str] = []
        if apply and plan.has_streams:
            changed, applied_users = self._apply_streams(item, plan)
        elif plan.has_streams:
            changed = self._would_change(item, plan)

        audio_label = self._audio_label(item, plan)
        subtitle_label = self._subtitle_label(item, plan)
        status, notes = self._status(plan, apply, changed, downloaded)
        notes = plan.notes + [note for note in notes if note not in plan.notes]
        changes = self._describe_changes(item, plan, downloaded)
        self._log_result(item, target, plan, status, audio_label, subtitle_label, applied_users, notes)

        for part in plan.parts:
            self.state.record_decision(
                rating_key=str(item.get("ratingKey")),
                part_id=part.part_id,
                title=title,
                target_lang=target.lang,
                audio_stream_id=(part.audio or {}).get("id"),
                subtitle_stream_id=(part.subtitle or {}).get("id"),
                status=status,
                detail="; ".join(part.notes),
            )

        if apply and status in PROCESSED_STATUSES:
            rating_key = str(item.get("ratingKey") or "")
            if rating_key:
                self.state.mark_processed(rating_key, self._fingerprint(item), status)

        is_episode = item.get("type") == "episode"
        return ItemResult(
            kind,
            title,
            plan.target,
            audio_label,
            subtitle_label,
            status,
            notes,
            rating_key=str(item.get("ratingKey") or ""),
            changes=changes,
            show_title=str(item.get("grandparentTitle") or "") if is_episode else "",
            season=to_int(item.get("parentIndex")) if is_episode else 0,
            episode=to_int(item.get("index")) if is_episode else 0,
        )

    def _status(self, plan: ItemPlan, apply: bool, changed: bool, downloaded: bool) -> tuple[str, list[str]]:
        notes: list[str] = []
        if not plan.parts:
            return "no-media", ["no media parts"]

        missing_audio = [p for p in plan.parts if p.audio is None]
        if missing_audio and not any(p.audio for p in plan.parts):
            notes.append(f"native audio missing ({len(missing_audio)} part(s))")

        if plan.needs_subtitle:
            if downloaded:
                notes.append("subtitle saved, Plex has not indexed it yet")
                return "downloaded", notes
            notes.append("full subtitles missing")
            if not apply:
                can_download = bool(self.cfg["subtitles"]["download"]) and self.os_client.can_download
                return ("would-download" if can_download else "subs-missing"), notes
            return "subs-missing", notes

        if not apply:
            return ("would-apply" if changed else "ok"), notes
        if changed:
            return ("downloaded+applied" if downloaded else "applied"), notes
        return "ok", notes

    # -- subtitle acquisition -------------------------------------------
    def _ensure_subtitles(self, item: dict, plan: ItemPlan, target: Target) -> tuple[dict, ItemPlan, bool]:
        rating_key = str(item.get("ratingKey"))
        title = plan.title
        cooldown = int(self.cfg["subtitles"]["cooldown_days"])
        if not self.state.subtitle_allowed(rating_key, cooldown):
            plan.notes.append("subtitle download skipped (retry cooldown)")
            return item, plan, False

        video_name = _file_stem(plan.parts[0].file) if plan.parts and plan.parts[0].file else ""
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

        if self._os_quota_exhausted:
            return self._subtitle_failure(
                item,
                plan,
                target,
                "OpenSubtitles quota exhausted for this scan; using Plex",
                "quota-exceeded",
                allow_plex=not plex_first,
            )

        if not self.os_client.available:
            return self._subtitle_failure(
                item,
                plan,
                target,
                "subtitles missing; OpenSubtitles API key is not configured",
                "not-configured",
                allow_plex=not plex_first,
            )
        if not self.os_client.can_download:
            return self._subtitle_failure(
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
            # TMDB gives the original/English title, which OpenSubtitles
            # usually indexes better than a localized Plex title.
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
        except OpenSubtitlesError as exc:
            return self._subtitle_failure(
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
            return self._subtitle_failure(
                item,
                plan,
                target,
                "no suitable subtitles found on OpenSubtitles",
                "not-found",
                allow_plex=not plex_first,
            )

        usable.sort(
            key=lambda candidate: (
                release_match_score(
                    video_name,
                    candidate.release,
                    release_terms,
                    match_release,
                ),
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
            return self._subtitle_failure(
                item,
                plan,
                target,
                f"subtitle download quota exceeded: {exc}",
                "quota-exceeded",
                allow_plex=not plex_first,
            )
        except OpenSubtitlesError as exc:
            return self._subtitle_failure(
                item,
                plan,
                target,
                f"subtitle download failed: {exc}",
                f"download-error: {exc}",
                allow_plex=not plex_first,
            )

        data = prepare_subtitle_bytes(data, bool(self.cfg["subtitles"]["convert_to_utf8"]))
        if not looks_like_subtitle(data, int(self.cfg["subtitles"]["min_download_bytes"])):
            return self._subtitle_failure(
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
                    filename=f"{_file_stem(plan.parts[0].file)}.{self.subtitle_language}.srt"
                    if plan.parts and plan.parts[0].file
                    else None,
                )
                uploaded = True
            except PlexError as exc:
                if not saved:
                    self.state.mark_subtitle_attempt(rating_key, f"upload-error: {exc}")
                    plan.notes.append(f"subtitle upload failed: {exc}")
                    return item, plan, False
                plan.notes.append(f"subtitle upload failed: {exc}")

        if not saved and not uploaded:
            return self._subtitle_failure(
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

    def _subtitle_failure(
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
        video_name = _file_stem(plan.parts[0].file) if plan.parts and plan.parts[0].file else ""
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
            self.plex.download_subtitle(rating_key, str(best["key"]))
        except PlexError as exc:
            log.warning("Plex subtitle download failed for %s: %s", title, exc)
            plan.notes.append(f"Plex subtitle download failed: {exc}")
            return item, plan, False

        self.state.mark_subtitle_attempt(rating_key, "ok")
        plan.notes.append("subtitle downloaded via Plex")
        try:
            self.plex.refresh(rating_key)
        except PlexError as exc:
            log.debug("Refresh failed for %s: %s", title, exc)

        item = self._wait_for_subtitles(rating_key, int(self.cfg["subtitles"]["refresh_timeout"]))
        new_plan = build_plan(item, plan.target, self.cfg, title)
        new_plan.notes.append("subtitle downloaded via Plex")
        return item, new_plan, True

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

    # -- apply ----------------------------------------------------------
    def _apply_streams(self, item: dict, plan: ItemPlan) -> tuple[bool, list[str]]:
        changed = False
        applied_users: list[str] = []
        targets: list[tuple[str, str | None]] = [(str(self.cfg["plex"].get("name") or "owner"), None)]
        for entry in as_list(self.cfg["plex"].get("user_tokens")):
            if isinstance(entry, dict) and entry.get("token"):
                targets.append((str(entry.get("name") or "user"), str(entry["token"])))

        for name, token in targets:
            for part in plan.parts:
                if not part.part_id:
                    continue
                audio_id = (part.audio or {}).get("id")
                subtitle_id = (part.subtitle or {}).get("id")
                if audio_id is None and subtitle_id is None:
                    continue
                if token is None and self._already_selected(item, part, audio_id, subtitle_id):
                    continue
                try:
                    self.plex.set_streams(part.part_id, audio_id, subtitle_id, token=token)
                    changed = True
                    if name not in applied_users:
                        applied_users.append(name)
                    log.debug(
                        "part %s for %s [%s]: audio=%s subtitle=%s",
                        part.part_id,
                        plan.title,
                        name,
                        audio_id,
                        subtitle_id,
                    )
                except PlexError as exc:
                    log.warning("Cannot apply streams for %s [%s]: %s", plan.title, name, exc)
        return changed, applied_users

    def _audio_target(self, target: Target) -> str | None:
        if self.cfg["audio"].get("mode") == "fixed":
            return canonical(self.cfg["audio"].get("language"))
        return target.lang

    def _describe_changes(self, item: dict, plan: ItemPlan, downloaded: bool) -> list[str]:
        changes: list[str] = []
        for part in plan.parts:
            raw_part = self._raw_part(item, part.part_id)
            current_audio = self._selected_in_part(raw_part, 2)
            if part.audio and not self._same_stream(current_audio, part.audio):
                changes.append(f"аудио: {describe_stream(current_audio)} → {describe_stream(part.audio)}")

            current_subtitle = self._selected_in_part(raw_part, 3)
            if part.needs_subtitle:
                if downloaded:
                    changes.append(
                        f"субтитры: скачано ({self.subtitle_language}), ожидает индексации"
                    )
                else:
                    changes.append(
                        f"субтитры: нет полного перевода ({self.subtitle_language}) → скачать"
                    )
            elif part.subtitle and not self._same_stream(current_subtitle, part.subtitle):
                changes.append(
                    f"субтитры: {describe_stream(current_subtitle)} → {describe_stream(part.subtitle)}"
                )

        unique: list[str] = []
        for change in changes:
            if change not in unique:
                unique.append(change)
        return unique

    @staticmethod
    def _same_stream(left: dict | None, right: dict | None) -> bool:
        return (
            left is not None
            and right is not None
            and str(left.get("id")) == str(right.get("id"))
        )

    @staticmethod
    def _raw_part(item: dict, part_id: str) -> dict | None:
        for media in as_list(item.get("Media")):
            for part in as_list(media.get("Part")):
                if str(part.get("id")) == str(part_id):
                    return part
        return None

    @staticmethod
    def _selected_in_part(part: dict | None, stream_type: int) -> dict | None:
        if not part:
            return None
        for stream in as_list(part.get("Stream")):
            if to_int(stream.get("streamType")) == stream_type and to_bool(stream.get("selected")):
                return stream
        return None

    def _would_change(self, item: dict, plan: ItemPlan) -> bool:
        for part in plan.parts:
            audio_id = (part.audio or {}).get("id")
            subtitle_id = (part.subtitle or {}).get("id")
            if audio_id is None and subtitle_id is None:
                continue
            if not self._already_selected(item, part, audio_id, subtitle_id):
                return True
        return False

    def _log_result(
        self,
        item: dict,
        target: Target,
        plan: ItemPlan,
        status: str,
        audio_label: str,
        subtitle_label: str,
        applied_users: list[str],
        notes: list[str],
    ) -> None:
        kind = "episode" if item.get("type") == "episode" else "movie"
        source = "audio:fixed" if self.cfg["audio"].get("mode") == "fixed" else target.source
        summary = (
            f"{kind} '{plex_title(item)}'"
            f" | target={plan.target or '-'} ({source})"
            f" | audio: {audio_label}"
            f" | subs: {subtitle_label}"
            f" | parts: {len(plan.parts)}"
        )

        if status in {"applied", "downloaded+applied"}:
            users = f" | users: {', '.join(applied_users)}" if applied_users else ""
            log.info("APPLIED %s%s", summary, users)
        elif status in {"would-apply", "would-download"}:
            log.info("PLAN %s", summary)
        elif status in {"subs-missing", "audio-missing", "downloaded", "no-media"}:
            log.debug("%s %s", status.upper(), summary)
        else:
            log.debug("%s %s", status.upper(), summary)

        if notes:
            log.debug("notes for %s: %s", plex_title(item), "; ".join(notes))

    @staticmethod
    def _already_selected(item: dict, part: PartPlan, audio_id, subtitle_id) -> bool:
        target_part = None
        for media in as_list(item.get("Media")):
            for raw_part in as_list(media.get("Part")):
                if str(raw_part.get("id")) == str(part.part_id):
                    target_part = raw_part
                    break
        if target_part is None:
            return False

        def selected(stream_type: int) -> str | None:
            for stream in as_list(target_part.get("Stream")):
                if to_int(stream.get("streamType")) == stream_type and to_bool(stream.get("selected")):
                    return str(stream.get("id"))
            return None

        if audio_id is not None and selected(2) != str(audio_id):
            return False
        if subtitle_id is not None and selected(3) != str(subtitle_id):
            return False
        return True

    # -- helpers --------------------------------------------------------
    def _hydrate(self, item: dict) -> dict:
        if self.fetch_details == "always" or (self.fetch_details == "auto" and not PlexClient.has_streams(item)):
            return self.plex.item(item.get("ratingKey"))
        return item

    def _ignored(self, item: dict) -> bool:
        labels = {label.casefold() for label in PlexClient.labels(item)}
        return bool(labels & self.ignore_labels)

    def _fingerprint(self, item: dict) -> str:
        return f"{self._settings_hash}:{to_int(item.get('updatedAt'))}"

    def _is_processed(self, item: dict) -> bool:
        rating_key = str(item.get("ratingKey") or "")
        if not rating_key:
            return False
        fingerprints = {
            self._fingerprint(item),
            f"{self._settings_hash}:ignored",
        }
        return self.state.is_processed_any(rating_key, fingerprints)

    def mark_ignored(self, rating_keys: list[str]) -> int:
        """Remember titles the user explicitly unchecked, so they are skipped."""
        ignored_fingerprint = f"{self._settings_hash}:ignored"
        count = 0
        for rating_key in rating_keys:
            key = str(rating_key or "").strip()
            if not key:
                continue
            self.state.mark_processed(key, ignored_fingerprint, "ignored")
            count += 1
        return count

    def _audio_label(self, item: dict, plan: ItemPlan) -> str:
        current = self._selected_stream(item, 2)
        desired = plan.parts[0].audio if plan.parts else None
        return f"{describe_stream(current)} -> {describe_stream(desired)}"

    def _subtitle_label(self, item: dict, plan: ItemPlan) -> str:
        current = self._selected_stream(item, 3)
        desired = plan.parts[0].subtitle if plan.parts else None
        if desired is None and plan.needs_subtitle:
            return f"{describe_stream(current)} -> missing"
        return f"{describe_stream(current)} -> {describe_stream(desired)}"

    @staticmethod
    def _selected_stream(item: dict, stream_type: int) -> dict | None:
        for media in as_list(item.get("Media")):
            for part in as_list(media.get("Part")):
                for stream in as_list(part.get("Stream")):
                    if to_int(stream.get("streamType")) == stream_type and to_bool(stream.get("selected")):
                        return stream
        return None


def _file_stem(path: str) -> str:
    return Path(str(path).replace("\\", "/")).stem


def print_report(results: list[ItemResult]) -> None:
    if not results:
        print("Nothing to report.")
        return

    widths = (6, 52, 6, 24, 24, 20)
    header = ("TYPE", "TITLE", "LANG", "AUDIO", "SUBTITLES", "STATUS")
    print(_row(header, widths))
    print("-" * (sum(widths) + 8))
    for result in results:
        print(
            _row(
                (
                    result.kind,
                    result.title,
                    result.target or "-",
                    result.audio,
                    result.subtitles,
                    result.status,
                ),
                widths,
            )
        )
        for note in result.notes:
            print(f"    note: {note}")


def _row(values: tuple[str, ...], widths: tuple[int, ...]) -> str:
    from .util import truncate

    return "  ".join(truncate(value, width).ljust(width) for value, width in zip(values, widths))
