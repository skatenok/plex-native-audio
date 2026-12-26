"""Item processing orchestration: planning, subtitles, applying, reporting."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from .languages import canonical, stream_language
from .metadata import Target, TargetResolver, plex_title
from .planner import (
    ItemPlan,
    build_plan,
    describe_stream,
    item_has_forced_subtitle,
    mark_forced_as_full,
)
from .plex import PlexClient, PlexError
from .scanner import LibraryScanner
from .settings_hash import fingerprint_item, settings_fingerprint
from .state import State
from .subtitle_manager import SubtitleManager
from .track_applier import TrackApplier
from .util import as_list, to_bool, to_int

log = logging.getLogger(__name__)

PROCESSED_STATUSES = {"applied", "downloaded+applied"}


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
    has_forced: bool = False
    forced_check: str = ""
    forced_check_detail: str = ""


class Engine:
    def __init__(
        self,
        cfg: dict,
        plex: PlexClient,
        resolver: TargetResolver,
        os_client,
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

        self.applier = TrackApplier(cfg, plex)
        self.subtitles = SubtitleManager(cfg, plex, os_client, state)
        self.scanner = LibraryScanner(cfg, plex, resolver, state, self._safe_process)

    @property
    def _os_quota_exhausted(self) -> bool:
        return self.subtitles._os_quota_exhausted

    @_os_quota_exhausted.setter
    def _os_quota_exhausted(self, value: bool) -> None:
        self.subtitles._os_quota_exhausted = value

    def refresh_settings(self) -> None:
        """Re-read values that are cached from cfg (called by the web UI)."""
        self.subtitle_language = canonical(self.cfg["subtitles"]["language"]) or "ru"
        self.ignore_labels = {label.casefold() for label in self.cfg["scan"]["ignore_labels"]}
        self.page_size = int(self.cfg["scan"]["page_size"])
        self.fetch_details = self.cfg["scan"]["fetch_details"]
        self._settings_hash = settings_fingerprint(self.cfg)
        self.scanner._settings_hash = self._settings_hash
        self.applier.subtitle_language = self.subtitle_language
        self.subtitles.subtitle_language = self.subtitle_language

    # -- scan -----------------------------------------------------------
    def scan(
        self,
        apply: bool | None = None,
        recent_days: int | None = None,
        library: str | None = None,
        limit: int | None = None,
    ) -> list[ItemResult]:
        self.subtitles.reset_quota()
        results = self.scanner.scan(
            apply=apply,
            recent_days=recent_days,
            library=library,
            limit=limit,
        )
        self.last_scan_skipped = self.scanner.last_scan_skipped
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

        rating_key = str(item.get("ratingKey") or "")
        check = (
            self.state.get_subtitle_check(rating_key)
            if rating_key and hasattr(self.state, "get_subtitle_check")
            else None
        )
        had_forced = item_has_forced_subtitle(item, self.subtitle_language)
        if check and check.get("result") == "full":
            # A previous manual check proved this forced track is a full
            # translation; keep the mark across settings changes and rescans.
            mark_forced_as_full(item, self.subtitle_language)

        plan = build_plan(item, audio_target, self.cfg, title)
        downloaded = False
        if apply and plan.needs_subtitle and self.cfg["subtitles"]["download"]:
            item, plan, downloaded = self.subtitles.ensure_subtitles(item, plan, target)

        changed = False
        applied_users: list[str] = []
        if apply and plan.has_streams:
            changed, applied_users = self.applier.apply(item, plan)
        elif plan.has_streams:
            changed = self.applier.would_change(item, plan)

        audio_label = self._audio_label(item, plan)
        subtitle_label = self._subtitle_label(item, plan)
        status, notes = self._status(plan, apply, changed, downloaded)
        notes = plan.notes + [note for note in notes if note not in plan.notes]
        changes = self.applier.describe_changes(item, plan, downloaded)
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
            has_forced=bool(had_forced),
            forced_check=str(check.get("result") or "") if check else "",
            forced_check_detail=str(check.get("detail") or "") if check else "",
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

    def _audio_target(self, target: Target) -> str | None:
        if self.cfg["audio"].get("mode") == "fixed":
            return canonical(self.cfg["audio"].get("language"))
        return target.lang

    # -- processed bookkeeping -----------------------------------------
    def _fingerprint(self, item: dict) -> str:
        return fingerprint_item(item, self._settings_hash)

    def _is_processed(self, item: dict) -> bool:
        return self.scanner.is_processed(item)

    def mark_ignored(
        self,
        rating_keys: list[str],
        titles: dict[str, str] | None = None,
    ) -> int:
        """Remember titles the user explicitly excluded, across settings."""
        titles = titles or {}
        count = 0
        for rating_key in rating_keys:
            key = str(rating_key or "").strip()
            if not key:
                continue
            self.state.mark_excluded(key, titles.get(key))
            count += 1
        return count

    def _ignored(self, item: dict) -> bool:
        return self.scanner._ignored(item)

    # -- presentation ---------------------------------------------------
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

    def _describe_changes(self, item: dict, plan: ItemPlan, downloaded: bool) -> list[str]:
        return self.applier.describe_changes(item, plan, downloaded)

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
        else:
            log.debug("%s %s", status.upper(), summary)

        if notes:
            log.debug("notes for %s: %s", plex_title(item), "; ".join(notes))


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
