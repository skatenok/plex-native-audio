import pytest

from app.state import State, StateError


def test_state_creates_database(tmp_path):
    state = State(tmp_path / "state.db")
    try:
        state.record_decision("1", "2", "Title", "ko", "3", "4", "applied")
        assert state.decisions()[0]["title"] == "Title"
    finally:
        state.close()


def test_subtitle_cooldown_can_be_disabled(tmp_path):
    state = State(tmp_path / "state.db")
    try:
        state.mark_subtitle_attempt("1", "not-found")
        assert state.subtitle_allowed("1", 0) is True
        assert state.subtitle_allowed("1", 7) is False
        assert state.subtitle_cooldown_remaining("1", 7) > 0
        assert state.subtitle_cooldown_remaining("1", 0) == 0
    finally:
        state.close()


def test_exclusions_are_persistent(tmp_path):
    state = State(tmp_path / "state.db")
    try:
        state.mark_excluded("100")
        assert state.is_excluded("100") is True
        assert state.excluded_count() == 1
        assert state.clear_excluded() == 1
        assert state.is_excluded("100") is False
        assert state.excluded_count() == 0
    finally:
        state.close()


def test_subtitle_checks_are_stored_and_cleared(tmp_path):
    state = State(tmp_path / "state.db")
    try:
        state.set_subtitle_check("100", "full", cues=200, size=20000, source="api", detail="ok")
        state.mark_processed("100", "fp", "applied")
        check = state.get_subtitle_check("100")
        assert check["result"] == "full"
        assert check["cues"] == 200
        assert state.subtitle_checks_count() == 1
        assert state.clear_subtitle_checks() == 1
        assert state.get_subtitle_check("100") is None
        assert state.is_processed("100", "fp") is False
    finally:
        state.close()


def test_individual_marks_can_be_removed(tmp_path):
    state = State(tmp_path / "state.db")
    try:
        state.mark_excluded("100", "Title")
        assert state.excluded_items()[0]["title"] == "Title"
        assert state.remove_excluded("100") is True
        assert state.is_excluded("100") is False

        state.set_subtitle_check("100", "full", cues=10, title="Title")
        assert state.subtitle_checks()[0]["title"] == "Title"
        state.mark_processed("100", "fp", "applied")
        assert state.remove_subtitle_check("100") is True
        assert state.get_subtitle_check("100") is None
        assert state.is_processed("100", "fp") is False
    finally:
        state.close()


def test_legacy_ignored_items_are_migrated(tmp_path):
    path = tmp_path / "state.db"
    state = State(path)
    state.mark_processed("100", "abc:ignored", "ignored")
    state.close()

    state = State(path)
    try:
        assert state.is_excluded("100") is True
        assert state.is_processed("100", "abc:ignored") is False
    finally:
        state.close()


def test_state_reports_unusable_path(tmp_path):
    # A directory in place of the database file makes sqlite fail.
    target = tmp_path / "state.db"
    target.mkdir()
    with pytest.raises(StateError) as info:
        State(target)
    message = str(info.value)
    assert "state database" in message
    assert "writable" in message
