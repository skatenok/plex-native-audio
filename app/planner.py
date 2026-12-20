"""Pure planning logic: given a Plex item, decide which streams should be selected."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .languages import canonical, language_matches, stream_language
from .util import as_list, to_bool, to_int

TEXT_SUBTITLE_CODECS = {"srt", "subrip", "ass", "ssa", "mov_text", "webvtt", "vtt", "txt", "microdvd"}

COMMENTARY_MARKERS = (
    "commentary",
    "коммент",
    "audio description",
    "descriptive",
    "description track",
)
HI_MARKERS = ("sdh", "hearing impaired", "hearing-impaired", "(hi)", " cc ")
FORCED_MARKERS = (
    "forced",
    "форс",
    # Crunchyroll/ASS tracks often name signs/songs subtitles this way and
    # leave the forced flag unset.
    "надпис",
    "signs",
)
ADULT_MARKERS = (
    "18+",
    "18 +",
    "18plus",
    "18 plus",
    "adult",
    "uncensored",
    "explicit",
    "xxx",
    "без цензуры",
    "нецензурн",
    "для взрослых",
)


def _stream_title(stream: dict) -> str:
    return f"{stream.get('title') or ''} {stream.get('displayTitle') or ''} {stream.get('extendedDisplayTitle') or ''}"


def is_commentary(stream: dict) -> bool:
    title = _stream_title(stream).casefold()
    return any(marker in title for marker in COMMENTARY_MARKERS)


def is_forced_subtitle(stream: dict) -> bool:
    # Set after a successful content check: Plex mislabels a full track.
    if to_bool(stream.get("_pna_full_subtitle")):
        return False
    if to_bool(stream.get("forced")):
        return True
    title = _stream_title(stream).casefold()
    return any(marker in title for marker in FORCED_MARKERS)


def is_adult_track(stream: dict) -> bool:
    title = _stream_title(stream).casefold()
    return any(marker in title for marker in ADULT_MARKERS)


def is_atmos(stream: dict) -> bool:
    title = _stream_title(stream).casefold()
    if "atmos" in title:
        return True
    for key in ("audioProfile", "profile", "codec"):
        if "atmos" in str(stream.get(key) or "").casefold():
            return True
    return False


def is_hearing_impaired(stream: dict) -> bool:
    if to_bool(stream.get("hearingImpaired")):
        return True
    title = _stream_title(stream).casefold()
    return any(marker in title for marker in HI_MARKERS)


def is_text_subtitle(stream: dict) -> bool:
    return str(stream.get("codec") or "").casefold() in TEXT_SUBTITLE_CODECS


DEFAULT_AUDIO_PRIORITY = ("channels", "default", "bitrate", "index")
DEFAULT_CODEC_PRIORITY = (
    "truehd",
    "mlp",
    "dts-hd",
    "dts",
    "dca",
    "eac3",
    "ac3",
    "aac",
    "opus",
    "flac",
    "mp3",
)


def _codec_rank(stream: dict, codec_priority: list[str] | tuple[str, ...] | None) -> int:
    codec = str(stream.get("codec") or "").strip().lower()
    order = [str(item).strip().lower() for item in (codec_priority or DEFAULT_CODEC_PRIORITY)]
    try:
        position = order.index(codec)
    except ValueError:
        return -1
    return len(order) - position


def audio_score(
    stream: dict,
    priority: list[str] | tuple[str, ...] | None = None,
    codec_priority: list[str] | tuple[str, ...] | None = None,
    prefer_adult: bool = False,
) -> tuple:
    """Score an audio stream using the configured criteria order."""
    criteria = list(priority or DEFAULT_AUDIO_PRIORITY)
    if prefer_adult and "adult" not in criteria:
        # Adult/uncensored tracks win before quality criteria, so an already
        # selected 18+ track is not replaced by an identical clean one.
        criteria.insert(0, "adult")
    if "index" not in criteria:
        # Always deterministic: earlier stream wins the final tie.
        criteria.append("index")

    values: list[int] = []
    for criterion in criteria:
        if criterion == "channels":
            values.append(to_int(stream.get("channels"), 2))
        elif criterion == "default":
            values.append(int(to_bool(stream.get("default"))))
        elif criterion == "bitrate":
            values.append(to_int(stream.get("bitrate")))
        elif criterion == "codec":
            values.append(_codec_rank(stream, codec_priority))
        elif criterion == "selected":
            values.append(int(to_bool(stream.get("selected"))))
        elif criterion == "adult":
            values.append(int(is_adult_track(stream)))
        elif criterion == "atmos":
            values.append(int(is_atmos(stream)))
        elif criterion == "index":
            values.append(-to_int(stream.get("index"), 999))
    return tuple(values)


def _subtitle_score(stream: dict) -> tuple:
    return (
        int(not is_hearing_impaired(stream)),
        int(is_text_subtitle(stream)),
        int(to_bool(stream.get("selected"))),
        -to_int(stream.get("index"), 999),
    )


@dataclass
class PartPlan:
    part_id: str
    file: str
    audio: dict | None = None
    subtitle: dict | None = None
    needs_subtitle: bool = False
    forced_subtitles: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class ItemPlan:
    title: str
    target: str | None
    parts: list[PartPlan] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def needs_subtitle(self) -> bool:
        return any(part.needs_subtitle for part in self.parts)

    @property
    def has_streams(self) -> bool:
        return any(part.audio or part.subtitle or part.needs_subtitle for part in self.parts)

    @property
    def has_forced_subtitle(self) -> bool:
        return any(part.forced_subtitles for part in self.parts)


def audio_streams(part: dict) -> list[dict]:
    return [stream for stream in as_list(part.get("Stream")) if to_int(stream.get("streamType")) == 2]


def subtitle_streams(part: dict) -> list[dict]:
    return [stream for stream in as_list(part.get("Stream")) if to_int(stream.get("streamType")) == 3]


def choose_audio(
    streams: list[dict],
    target: str | None,
    fallback: str = "keep",
    priority: list[str] | tuple[str, ...] | None = None,
    codec_priority: list[str] | tuple[str, ...] | None = None,
    prefer_adult: bool = False,
) -> tuple[dict | None, str | None]:
    # Never consider video/embedded cover streams as audio, even if Plex put
    # a language tag on them.
    audio = [stream for stream in streams if to_int(stream.get("streamType")) == 2]
    usable = [stream for stream in audio if not is_commentary(stream)]
    score = lambda stream: audio_score(stream, priority, codec_priority, prefer_adult)  # noqa: E731
    if target:
        matched = [stream for stream in usable if language_matches(stream_language(stream), target)]
        if matched:
            return max(matched, key=score), None

    if fallback == "first" and usable:
        first = min(usable, key=lambda stream: to_int(stream.get("index"), 999))
        return first, "native audio not found, using first track"

    return None, "native audio track not found"


def choose_subtitle(
    streams: list[dict],
    language: str,
    accept_forced_fallback: bool = False,
    trust_unknown: bool = True,
    keep_selected_forced: bool = True,
) -> tuple[dict | None, bool, str | None]:
    subtitles = [stream for stream in streams if to_int(stream.get("streamType")) == 3]
    matched = [stream for stream in subtitles if language_matches(stream_language(stream), language)]
    full = [stream for stream in matched if not is_forced_subtitle(stream)]

    if full:
        return max(full, key=_subtitle_score), False, None

    # Plex sometimes marks a full external SRT as "forced". If this track is
    # already selected, keep it instead of downloading a replacement.
    if keep_selected_forced:
        selected_forced = [
            stream
            for stream in matched
            if is_forced_subtitle(stream) and to_bool(stream.get("selected"))
        ]
        if selected_forced:
            return (
                max(selected_forced, key=_subtitle_score),
                False,
                "selected forced subtitle is treated as full",
            )

    # Plex often reports externally loaded subtitles as "Unknown". The user
    # explicitly asked to trust such tracks instead of downloading duplicates.
    if trust_unknown:
        unknown = [
            stream
            for stream in subtitles
            if stream_language(stream) is None and not is_forced_subtitle(stream)
        ]
        if unknown:
            return (
                max(unknown, key=_subtitle_score),
                False,
                "subtitle language is unknown, treated as correct",
            )

    if matched and accept_forced_fallback:
        return max(matched, key=_subtitle_score), False, "only forced subtitles available"

    if matched:
        return None, True, "only forced subtitles available, full subtitles missing"
    return None, True, "no subtitles in the requested language"


def part_streams(part: dict) -> list[dict]:
    return as_list(part.get("Stream"))


def mark_forced_as_full(item: dict, language: str) -> None:
    """Trust a forced target-language track as full (after a content check)."""
    for media in as_list(item.get("Media")):
        for part in as_list(media.get("Part")):
            for stream in subtitle_streams(part):
                if not language_matches(stream_language(stream), language):
                    continue
                if is_forced_subtitle(stream):
                    stream["_pna_full_subtitle"] = 1


def item_has_forced_subtitle(item: dict, language: str) -> bool:
    """True when the target language has forced tracks but no full track."""
    found_forced = False
    for media in as_list(item.get("Media")):
        for part in as_list(media.get("Part")):
            for stream in subtitle_streams(part):
                if not language_matches(stream_language(stream), language):
                    continue
                if is_forced_subtitle(stream):
                    found_forced = True
                else:
                    return False
    return found_forced


def build_plan(item: dict, target_lang: str | None, cfg: dict, title: str | None = None) -> ItemPlan:
    target = canonical(target_lang)
    subtitle_language = canonical(cfg["subtitles"]["language"]) or "ru"
    mode = cfg["subtitles"]["mode"]
    fallback = cfg["audio"]["fallback"]
    prefer_adult = bool(cfg["audio"].get("prefer_adult", True))
    accept_forced = bool(cfg["subtitles"]["accept_forced_fallback"])
    trust_unknown = bool(cfg["subtitles"].get("trust_unknown", True))
    keep_selected_forced = bool(cfg["subtitles"].get("keep_selected_forced", True))

    plan = ItemPlan(title=title or str(item.get("title") or ""), target=target)
    if not target:
        plan.notes.append("native language is unknown, skipping")
        return plan

    want_subtitles = not (mode == "foreign_only" and target == subtitle_language)

    for media in as_list(item.get("Media")):
        for part in as_list(media.get("Part")):
            streams = part_streams(part)
            part_plan = PartPlan(part_id=str(part.get("id") or ""), file=str(part.get("file") or ""))
            if not streams:
                part_plan.notes.append("no streams reported by Plex")
                plan.parts.append(part_plan)
                continue

            part_plan.audio, audio_note = choose_audio(
                streams,
                target,
                fallback,
                cfg["audio"].get("priority"),
                cfg["audio"].get("codec_priority"),
                prefer_adult,
            )
            if audio_note:
                part_plan.notes.append(audio_note)

            if want_subtitles:
                part_plan.forced_subtitles = [
                    stream
                    for stream in subtitle_streams(part)
                    if language_matches(stream_language(stream), subtitle_language)
                    and is_forced_subtitle(stream)
                ]
                part_plan.subtitle, part_plan.needs_subtitle, subtitle_note = choose_subtitle(
                    streams,
                    subtitle_language,
                    accept_forced,
                    trust_unknown,
                    keep_selected_forced,
                )
                if subtitle_note:
                    part_plan.notes.append(subtitle_note)

            plan.parts.append(part_plan)

    if not plan.parts:
        plan.notes.append("item has no media parts")
    return plan


def describe_stream(stream: dict | None) -> str:
    if not stream:
        return "-"
    language = stream_language(stream) or "?"
    details = []
    if to_int(stream.get("streamType")) == 2:
        channels = to_int(stream.get("channels"))
        if channels:
            details.append(f"{channels}ch")
        codec = stream.get("codec")
        if codec:
            details.append(str(codec).upper())
    else:
        codec = stream.get("codec")
        if codec:
            details.append(str(codec).upper())
        if is_forced_subtitle(stream):
            details.append("forced")
        if is_hearing_impaired(stream):
            details.append("SDH")
    if is_adult_track(stream):
        details.append("18+")
    if is_atmos(stream):
        details.append("Atmos")
    suffix = f" ({', '.join(details)})" if details else ""
    return f"{language}{suffix}"
