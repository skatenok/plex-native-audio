from app.release_match import release_score


def test_priority_term_wins():
    video = "Goblin.Slayer.S02E01.1080p.WEB-DL.mkv"
    crunchy = "Goblin Slayer S02E01 Crunchyroll"
    other = "Goblin Slayer S02E01 SubsPlease"

    assert release_score(video, crunchy, ["Crunchyroll"]) > release_score(
        video, other, ["Crunchyroll"]
    )


def test_filename_tokens_are_compared():
    video = "Goblin.Slayer.S02E01.1080p.WEB-DL.x264.mkv"
    matching = "Goblin.Slayer.S02E01.WEB-DL"
    unrelated = "Some.Other.Show.S01E05"

    assert release_score(video, matching) > release_score(video, unrelated)


def test_generic_tokens_do_not_add_score():
    video = "Show.S01E01.1080p.WEB-DL.x264.mkv"
    generic_only = "Show.S01E01.2160p.BluRay.x265"

    # Only "show" is meaningful; quality/codec tokens are ignored.
    assert release_score(video, generic_only) == 25


def test_filename_match_can_be_disabled():
    video = "Show.S01E01.1080p.WEB-DL.mkv"
    candidate = "Show.S01E01.1080p.WEB-DL"

    assert release_score(video, candidate, match_filename=False) == 0
