"""Library traversal and processed-title filtering for Plex scans."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

from .metadata import Target, TargetResolver, plex_title
from .plex import PlexClient, PlexError
from .settings_hash import fingerprint_item, settings_fingerprint
from .state import State
from .util import to_int

log = logging.getLogger(__name__)

ProcessCallback = Callable[[dict, Target | None, bool], object]


class LibraryScanner:
    def __init__(
        self,
        cfg: dict,
        plex: PlexClient,
        resolver: TargetResolver,
        state: State,
        processor: ProcessCallback,
    ) -> None:
        self.cfg = cfg
        self.plex = plex
        self.resolver = resolver
        self.state = state
        self.processor = processor
        self.page_size = int(cfg["scan"]["page_size"])
        self.fetch_details = cfg["scan"]["fetch_details"]
        self.ignore_labels = {label.casefold() for label in cfg["scan"]["ignore_labels"]}
        self.last_scan_skipped = 0
        self._settings_hash = settings_fingerprint(cfg)

    def scan(
        self,
        apply: bool | None = None,
        recent_days: int | None = None,
        library: str | None = None,
        limit: int | None = None,
    ) -> list[object]:
        apply = bool(self.cfg["scan"]["apply"] if apply is None else apply)
        recent_days = int(self.cfg["scan"]["recent_days"] if recent_days is None else recent_days)
        limit = int(self.cfg["scan"]["limit"] if limit is None else limit)
        cutoff = time.time() - recent_days * 86400 if recent_days > 0 else 0

        self._settings_hash = settings_fingerprint(self.cfg)
        results: list[object] = []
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
                    if self.is_processed(raw_item):
                        skipped += 1
                        continue
                    item = self._hydrate(raw_item)
                    if cutoff and to_int(item.get("addedAt")) and to_int(item.get("addedAt")) < cutoff:
                        continue
                    results.append(self.processor(item, None, apply))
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
                        if self.is_processed(raw_episode):
                            skipped += 1
                            continue
                        episode = self._hydrate(raw_episode)
                        results.append(self.processor(episode, target, apply))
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

    # -- helpers --------------------------------------------------------
    def _hydrate(self, item: dict) -> dict:
        if self.fetch_details == "always" or (
            self.fetch_details == "auto" and not self.plex.has_streams(item)
        ):
            return self.plex.item(item.get("ratingKey"))
        return item

    def _ignored(self, item: dict) -> bool:
        labels = {label.casefold() for label in self.plex.labels(item)}
        return bool(labels & self.ignore_labels)

    def is_processed(self, item: dict) -> bool:
        rating_key = str(item.get("ratingKey") or "")
        if not rating_key:
            return False
        if self.state.is_excluded(rating_key):
            return True
        fingerprints = {fingerprint_item(item, self._settings_hash)}
        return self.state.is_processed_any(rating_key, fingerprints)
