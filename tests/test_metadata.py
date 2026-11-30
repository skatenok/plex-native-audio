import copy

from app.config import DEFAULTS
from app.metadata import TargetResolver, guid_map


class FakePlex:
    pass


class FakeTmdb:
    def __init__(self, details=None, available=True):
        self._details = details
        self.available_flag = available

    def available(self):
        return self.available_flag

    def details(self, media_type, tmdb_id):
        return self._details

    def find_by_external_id(self, external_id, source):
        return None


def make_resolver(details=None, available=True, overrides=None, country_map=None):
    cfg = copy.deepcopy(DEFAULTS)
    cfg["language"]["overrides"] = overrides or []
    cfg["language"]["country_map"] = country_map or {}
    return TargetResolver(cfg, FakePlex(), FakeTmdb(details, available))


def movie(**extra):
    item = {
        "ratingKey": "1",
        "type": "movie",
        "title": "Squid Game",
        "Guid": [{"id": "tmdb://87108"}, {"id": "imdb://tt10919420"}],
    }
    item.update(extra)
    return item


def test_guid_map():
    assert guid_map(movie()) == {"tmdb": "87108", "imdb": "tt10919420"}


def test_tmdb_original_language_wins():
    resolver = make_resolver({"original_language": "ko", "countries": [{"code": "KR", "name": "South Korea"}], "imdb_id": "tt10919420"})
    target = resolver.resolve(movie())
    assert target.lang == "ko"
    assert target.source == "tmdb:original_language"
    assert target.imdb_id == "tt10919420"


def test_country_fallback_from_tmdb():
    resolver = make_resolver({"original_language": None, "countries": [{"code": "JP", "name": "Japan"}]})
    target = resolver.resolve(movie())
    assert target.lang == "ja"
    assert target.source == "tmdb:country"


def test_plex_country_fallback_when_tmdb_is_missing():
    resolver = make_resolver(None, available=False)
    target = resolver.resolve(movie(Country=[{"tag": "Soviet Union"}]))
    assert target.lang == "ru"
    assert target.source == "plex:country"


def test_override_by_title():
    resolver = make_resolver({"original_language": "ko", "countries": []}, overrides=[{"match": "squid", "lang": "en"}])
    target = resolver.resolve(movie())
    assert target.lang == "en"
    assert target.source == "override"


def test_override_by_guid():
    resolver = make_resolver({"original_language": "ko", "countries": []}, overrides=[{"guid": "tmdb://87108", "lang": "fr"}])
    target = resolver.resolve(movie())
    assert target.lang == "fr"


def test_country_map_override():
    resolver = make_resolver({"original_language": None, "countries": [{"code": "JP", "name": "Japan"}]}, country_map={"JP": "en"})
    assert resolver.resolve(movie()).lang == "en"


def test_unknown_language():
    resolver = make_resolver(None, available=False)
    target = resolver.resolve(movie())
    assert target.lang is None
    assert target.source == "unknown"
