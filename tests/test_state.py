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


def test_state_reports_unusable_path(tmp_path):
    # A directory in place of the database file makes sqlite fail.
    target = tmp_path / "state.db"
    target.mkdir()
    with pytest.raises(StateError) as info:
        State(target)
    message = str(info.value)
    assert "state database" in message
    assert "writable" in message
