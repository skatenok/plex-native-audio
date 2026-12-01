"""Apply selected audio/subtitle streams to Plex and describe pending changes."""

from __future__ import annotations

import logging

from .languages import canonical, stream_language
from .planner import ItemPlan, PartPlan, describe_stream
from .plex import PlexClient, PlexError
from .util import as_list, to_bool, to_int

log = logging.getLogger(__name__)


class TrackApplier:
    def __init__(self, cfg: dict, plex: PlexClient) -> None:
        self.cfg = cfg
        self.plex = plex
        self.subtitle_language = canonical(cfg["subtitles"]["language"]) or "ru"

    # -- public ---------------------------------------------------------
    def apply(self, item: dict, plan: ItemPlan) -> tuple[bool, list[str]]:
        """Apply desired streams. Returns (changed, applied user names)."""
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
                if token is None and self.already_selected(item, part, audio_id, subtitle_id):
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

    def would_change(self, item: dict, plan: ItemPlan) -> bool:
        for part in plan.parts:
            audio_id = (part.audio or {}).get("id")
            subtitle_id = (part.subtitle or {}).get("id")
            if audio_id is None and subtitle_id is None:
                continue
            if not self.already_selected(item, part, audio_id, subtitle_id):
                return True
        return False

    def describe_changes(self, item: dict, plan: ItemPlan, downloaded: bool) -> list[str]:
        changes: list[str] = []
        for part in plan.parts:
            raw_part = self._raw_part(item, part.part_id)
            current_audio = self._selected_in_part(raw_part, 2)
            if part.audio and not self._same_stream(current_audio, part.audio):
                changes.append(f"аудио: {describe_stream(current_audio)} → {describe_stream(part.audio)}")

            current_subtitle = self._selected_in_part(raw_part, 3)
            if part.needs_subtitle:
                if downloaded:
                    changes.append(f"субтитры: скачано ({self.subtitle_language}), ожидает индексации")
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

    # -- helpers --------------------------------------------------------
    @staticmethod
    def already_selected(item: dict, part: PartPlan, audio_id, subtitle_id) -> bool:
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
