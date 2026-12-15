"""close-capture's commit rule (tools/close_commit_check.py, 2026-12-15)."""
import datetime as dt
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools"))
import close_commit_check as cc  # noqa: E402

UTC = dt.timezone.utc
NOW = dt.datetime(2026, 12, 15, 23, 25, tzinfo=UTC)


def doc(commence, at, ml_home=-150):
    return {"events": {"1": {"commence": commence, "close": {"ml_home": ml_home, "ml_away": 130, "at": at}}}}


def test_a_price_change_always_commits():
    assert cc.needs_commit(doc("2026-12-16T03:00Z", "2026-12-15T21:00:00"),
                           doc("2026-12-16T03:00Z", "2026-12-15T23:25:00", ml_home=-160), NOW)


def test_a_still_line_far_from_the_start_does_not_commit():
    assert not cc.needs_commit(doc("2026-12-16T03:00Z", "2026-12-15T21:00:00"),
                               doc("2026-12-16T03:00Z", "2026-12-15T23:25:00"), NOW)


def test_a_still_line_within_the_hour_restamps_its_close():
    old, new = doc("2026-12-16T00:00Z", "2026-12-15T21:00:00"), doc("2026-12-16T00:00Z", "2026-12-15T23:25:00")
    assert cc.needs_commit(old, new, NOW)


def test_a_close_restamped_minutes_ago_is_not_committed_again():
    old, new = doc("2026-12-16T00:00Z", "2026-12-15T23:20:00"), doc("2026-12-16T00:00Z", "2026-12-15T23:25:00")
    assert not cc.needs_commit(old, new, NOW)


def test_a_started_game_never_restamps():
    old, new = doc("2026-12-15T23:00Z", "2026-12-15T21:00:00"), doc("2026-12-15T23:00Z", "2026-12-15T23:25:00")
    assert not cc.needs_commit(old, new, NOW)


def test_a_new_game_commits():
    new = doc("2026-12-16T03:00Z", "2026-12-15T23:25:00")
    assert cc.needs_commit({"events": {}}, new, NOW)
