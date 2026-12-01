"""Score subtitle candidates by release/provider name and video filename."""

from __future__ import annotations

import re

GENERIC_TOKENS = {
    "1080p", "720p", "2160p", "480p", "4k", "uhd",
    "web", "webdl", "webrip", "web-dl", "bluray", "bdrip", "brrip", "hdtv",
    "x264", "x265", "h264", "h265", "hevc", "avc", "10bit", "8bit",
    "aac", "ac3", "eac3", "dts", "dtshd", "truehd", "flac", "mp3",
    "proper", "repack", "internal", "multi", "sub", "subs", "subbed", "dubbed",
    "mkv", "mp4", "avi", "mka", "rus", "eng", "jpn", "jap", "unknown",
}

_TOKEN_RE = re.compile(r"[a-zA-Zа-яА-Я0-9]+")


def _tokens(value: str) -> set[str]:
    result: set[str] = set()
    for token in _TOKEN_RE.findall(str(value or "").casefold()):
        if token in GENERIC_TOKENS:
            continue
        if token.isdigit() or re.fullmatch(r"s\d+e\d+", token):
            continue
        result.add(token)
    return result


def release_score(
    video_name: str,
    candidate_name: str,
    priority_terms: list[str] | tuple[str, ...] | None = None,
    match_filename: bool = True,
) -> int:
    """Higher is better.

    Explicit priority terms (Crunchyroll, SubsPlease, ...) dominate. Then
    common meaningful tokens between the video filename and the candidate's
    release/provider string are counted.
    """
    candidate = str(candidate_name or "")
    haystack = candidate.casefold()
    terms = [str(term).strip() for term in (priority_terms or []) if str(term).strip()]

    score = 0
    for index, term in enumerate(terms):
        if term.casefold() in haystack:
            score += (len(terms) - index) * 1000

    if match_filename and video_name:
        common = _tokens(video_name) & _tokens(candidate)
        score += len(common) * 25

    return score
