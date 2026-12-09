"""Language and country helpers.

Everything is compared in one canonical form: the ISO-639-1 (two letter) code
when it exists, otherwise the ISO-639-3 code. Plex stores ISO-639-2/B codes
("rus", "jpn", "chi"), TMDB stores ISO-639-1 codes ("ru", "ja", "zh"), so a
normalisation layer is required.
"""

from __future__ import annotations

import re
from functools import lru_cache

import pycountry

# Odd aliases that are common in real files (and in older Plex agents).
_SYNONYMS: dict[str, str] = {
    "cn": "zh",
    "zho": "zh",
    "chi": "zh",
    "mo": "ro",
    "mol": "ro",
    "in": "id",
    "ind": "id",
    "iw": "he",
    "heb": "he",
    "ji": "yi",
    "jw": "jv",
    "sh": "sr",
    "srp": "sr",
    "scc": "sr",
    "scr": "hr",
    "nb": "no",
    "nob": "no",
    "nn": "no",
    "nno": "no",
    "nor": "no",
    "tl": "fil",
    "tgl": "fil",
    "gr": "el",
    "gre": "el",
    "ell": "el",
    "per": "fa",
    "fas": "fa",
    "may": "ms",
    "msa": "ms",
    "alb": "sq",
    "sqi": "sq",
    "arm": "hy",
    "hye": "hy",
    "baq": "eu",
    "eus": "eu",
    "bur": "my",
    "mya": "my",
    "cze": "cs",
    "ces": "cs",
    "dut": "nl",
    "nld": "nl",
    "fre": "fr",
    "fra": "fr",
    "geo": "ka",
    "kat": "ka",
    "ger": "de",
    "deu": "de",
    "ice": "is",
    "isl": "is",
    "mac": "mk",
    "mkd": "mk",
    "mao": "mi",
    "mri": "mi",
    "rum": "ro",
    "ron": "ro",
    "slo": "sk",
    "slk": "sk",
    "wel": "cy",
    "cym": "cy",
}

# Primary language for a production country. Used only as a fallback when TMDB
# does not expose original_language (or TMDB is not configured).
COUNTRY_TO_LANG: dict[str, str] = {
    "US": "en", "GB": "en", "UK": "en", "AU": "en", "CA": "en", "NZ": "en", "IE": "en",
    "ZA": "en", "NG": "en", "GH": "en", "KE": "sw", "TZ": "sw", "UG": "sw", "ZW": "en",
    "FR": "fr", "BE": "fr", "SN": "fr", "CI": "fr", "CM": "fr", "ML": "fr", "BF": "fr",
    "NE": "fr", "TD": "fr", "GA": "fr", "MU": "fr", "MG": "mg",
    "DE": "de", "AT": "de", "CH": "de", "LU": "lb", "LI": "de",
    "IT": "it", "SM": "it", "VA": "it",
    "ES": "es", "MX": "es", "AR": "es", "CO": "es", "CL": "es", "PE": "es", "VE": "es",
    "UY": "es", "CU": "es", "BO": "es", "EC": "es", "PY": "es", "CR": "es", "PA": "es",
    "DO": "es", "GT": "es", "HN": "es", "SV": "es", "NI": "es", "PR": "es",
    "PT": "pt", "BR": "pt", "AO": "pt", "MZ": "pt", "CV": "pt", "GW": "pt", "TL": "pt",
    "NL": "nl", "SR": "nl", "AW": "nl",
    "SE": "sv", "NO": "no", "DK": "da", "FI": "fi", "IS": "is", "FO": "fo", "GL": "kl",
    "PL": "pl", "CZ": "cs", "SK": "sk", "HU": "hu", "RO": "ro", "BG": "bg", "GR": "el",
    "CY": "el", "TR": "tr", "AL": "sq", "MT": "mt",
    "RU": "ru", "UA": "uk", "BY": "be", "KZ": "kk", "KG": "ky", "UZ": "uz", "TJ": "tg",
    "TM": "tk", "AZ": "az", "AM": "hy", "GE": "ka", "MD": "ro",
    "EE": "et", "LV": "lv", "LT": "lt", "SI": "sl", "HR": "hr", "RS": "sr", "BA": "bs",
    "MK": "mk", "ME": "sr", "XK": "sq",
    "IL": "he", "IR": "fa", "AF": "fa", "PK": "ur", "IN": "hi", "BD": "bn", "LK": "si",
    "NP": "ne", "BT": "dz", "MV": "dv",
    "CN": "zh", "HK": "zh", "TW": "zh", "SG": "zh", "MO": "zh",
    "JP": "ja", "KR": "ko", "KP": "ko", "MN": "mn",
    "TH": "th", "VN": "vi", "ID": "id", "MY": "ms", "PH": "fil", "KH": "km", "LA": "lo",
    "MM": "my", "BN": "ms",
    "EG": "ar", "SA": "ar", "AE": "ar", "QA": "ar", "KW": "ar", "BH": "ar", "OM": "ar",
    "JO": "ar", "LB": "ar", "SY": "ar", "IQ": "ar", "MA": "ar", "DZ": "ar", "TN": "ar",
    "LY": "ar", "SD": "ar", "YE": "ar", "PS": "ar",
    "ET": "am", "SO": "so", "RW": "rw",
    "FJ": "en", "PG": "en", "WS": "sm", "TO": "to",
}

_COUNTRY_NAME_ALIASES = {
    "USA": "US",
    "UNITED STATES": "US",
    "UNITED STATES OF AMERICA": "US",
    "UK": "GB",
    "UNITED KINGDOM": "GB",
    "GREAT BRITAIN": "GB",
    "ENGLAND": "GB",
    "SCOTLAND": "GB",
    "WALES": "GB",
    "RUSSIA": "RU",
    "RUSSIAN FEDERATION": "RU",
    "SOUTH KOREA": "KR",
    "KOREA, REPUBLIC OF": "KR",
    "REPUBLIC OF KOREA": "KR",
    "NORTH KOREA": "KP",
    "JAPAN": "JP",
    "CHINA": "CN",
    "HONG KONG": "HK",
    "TAIWAN": "TW",
    "SOVIET UNION": "RU",
    "USSR": "RU",
    "CZECHOSLOVAKIA": "CZ",
    "YUGOSLAVIA": "RS",
    "WEST GERMANY": "DE",
    "EAST GERMANY": "DE",
    "IRAN": "IR",
    "VIETNAM": "VN",
    "SYRIA": "SY",
    "BOLIVIA": "BO",
    "VENEZUELA": "VE",
    "TANZANIA": "TZ",
    "MOLDOVA": "MD",
    "BRUNEI": "BN",
    "LAOS": "LA",
    "NORTH MACEDONIA": "MK",
    "BURMA": "MM",
    "MYANMAR": "MM",
}


@lru_cache(maxsize=4096)
def canonical(code: str | None) -> str | None:
    """Return a canonical language code (prefer ISO-639-1)."""
    if not code:
        return None
    raw = str(code).strip().lower().replace("_", "-")
    if not raw or raw in {"unknown", "und", "zxx", "none"}:
        return None
    base = raw.split("-")[0]
    if base in _SYNONYMS:
        return _SYNONYMS[base]

    # Prefer exact code matches: pycountry.lookup("ko") is ambiguous and may
    # resolve a language *named* "Ko" instead of the Korean code.
    language = None
    for field in ("alpha_2", "alpha_3", "bibliographic"):
        try:
            language = pycountry.languages.get(**{field: base})
        except (KeyError, LookupError):
            language = None
        if language is not None:
            break
    if language is None:
        try:
            language = pycountry.languages.lookup(raw)
        except LookupError:
            language = None
    if language is None:
        return base if re.fullmatch(r"[a-z]{2,3}", base) else None

    alpha2 = getattr(language, "alpha_2", None)
    if alpha2:
        return alpha2.lower()
    alpha3 = getattr(language, "alpha_3", None)
    return (alpha3 or base).lower()


def to_iso2(code: str | None) -> str | None:
    canonical_code = canonical(code)
    if canonical_code and len(canonical_code) <= 3:
        return canonical_code
    return None


@lru_cache(maxsize=2048)
def to_iso3(code: str | None) -> str | None:
    """Return an ISO-639-2/B code such as ``rus``.

    Plex's on-demand subtitle API is used by the web client with three-letter
    codes (``eng``, ``rus``), while TMDB/OpenSubtitles use two-letter codes.
    """
    canonical_code = canonical(code)
    if not canonical_code:
        return None
    if len(canonical_code) == 3:
        return canonical_code
    try:
        language = pycountry.languages.get(alpha_2=canonical_code)
    except (KeyError, LookupError):
        language = None
    if language is None:
        try:
            language = pycountry.languages.lookup(canonical_code)
        except LookupError:
            return None
    return (
        getattr(language, "bibliographic", None)
        or getattr(language, "alpha_3", None)
        or canonical_code
    ).lower()


@lru_cache(maxsize=2048)
def language_name(code: str | None) -> str:
    if not code:
        return "unknown"
    try:
        language = pycountry.languages.lookup(code)
        return getattr(language, "name", None) or str(code).upper()
    except LookupError:
        return str(code).upper()


# Plex often leaves languageCode/language empty ("Unknown") for sidecar
# subtitles but keeps a human-readable title such as
# "Русский Принудительно (SRT)" or "English (SDH)".
_LANGUAGE_TITLE_HINTS = (
    ("русск", "ru"),
    ("russian", "ru"),
    ("англ", "en"),
    ("english", "en"),
    ("украин", "uk"),
    ("ukrainian", "uk"),
    ("япон", "ja"),
    ("japanese", "ja"),
    ("日本語", "ja"),
    ("корей", "ko"),
    ("korean", "ko"),
    ("한국어", "ko"),
    ("китай", "zh"),
    ("chinese", "zh"),
    ("中文", "zh"),
    ("немец", "de"),
    ("german", "de"),
    ("deutsch", "de"),
    ("француз", "fr"),
    ("french", "fr"),
    ("français", "fr"),
    ("испан", "es"),
    ("spanish", "es"),
    ("español", "es"),
    ("итальян", "it"),
    ("italian", "it"),
    ("italiano", "it"),
    ("польск", "pl"),
    ("polish", "pl"),
    ("турец", "tr"),
    ("turkish", "tr"),
    ("португал", "pt"),
    ("portuguese", "pt"),
    ("араб", "ar"),
    ("arabic", "ar"),
    ("хинди", "hi"),
    ("hindi", "hi"),
    ("тайск", "th"),
    ("thai", "th"),
    ("вьетнам", "vi"),
    ("vietnamese", "vi"),
    ("индонезий", "id"),
    ("indonesian", "id"),
)


@lru_cache(maxsize=2048)
def _language_from_title(value: str) -> str | None:
    text = str(value).casefold()
    for marker, code in _LANGUAGE_TITLE_HINTS:
        if marker in text:
            return code
    for word in re.findall(r"[^\W\d_]{4,}", text, flags=re.UNICODE):
        try:
            language = pycountry.languages.lookup(word)
        except LookupError:
            continue
        alpha2 = getattr(language, "alpha_2", None)
        if alpha2:
            return alpha2.lower()
        alpha3 = getattr(language, "alpha_3", None)
        if alpha3:
            return alpha3.lower()
    return None


def stream_language(stream: dict) -> str | None:
    """Detect the language of a Plex stream, returning a canonical code."""
    for key in ("languageCode", "languageTag", "language"):
        raw = stream.get(key)
        if not raw:
            continue
        value = str(raw)
        # Plex sometimes writes "Russian (Русский)" or "日本語 (にほんご／にっぽんご)".
        value = re.split(r"[\(\[/]", value, maxsplit=1)[0].strip()
        found = canonical(value)
        if found:
            return found
    for key in ("title", "displayTitle", "extendedDisplayTitle"):
        raw = stream.get(key)
        if raw:
            found = _language_from_title(str(raw))
            if found:
                return found
    return None


def country_language(name: str | None, overrides: dict | None = None) -> str | None:
    """Map a country name or ISO-3166 alpha-2 code to a language code."""
    if not name:
        return None
    key = re.sub(r"\s+", " ", str(name)).strip()
    if not key:
        return None
    upper = key.upper()
    if upper in _COUNTRY_NAME_ALIASES:
        upper = _COUNTRY_NAME_ALIASES[upper]

    iso2: str | None = upper if len(upper) == 2 else None
    if iso2 is None:
        try:
            iso2 = pycountry.countries.lookup(key).alpha_2
        except LookupError:
            try:
                found = pycountry.countries.get(name=key.title())
                iso2 = found.alpha_2 if found else None
            except AttributeError:
                iso2 = None

    if iso2:
        iso2 = iso2.upper()
        if overrides:
            for map_key, map_value in overrides.items():
                if str(map_key).upper() == iso2:
                    return canonical(str(map_value))
        return COUNTRY_TO_LANG.get(iso2)
    return None


def language_matches(left: str | None, right: str | None) -> bool:
    left_code = canonical(left)
    right_code = canonical(right)
    return bool(left_code and right_code and left_code == right_code)
