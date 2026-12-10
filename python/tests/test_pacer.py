"""The wall-clock scheduler (tools/pacer.py): which slots are due, when a slot still needs a run, and
which of two pacer runs yields. Pure functions only: nothing here talks to GitHub."""
import datetime as dt
import os
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools"))
import pacer  # noqa: E402

ET = ZoneInfo("America/New_York")


def at(s):
    return dt.datetime.fromisoformat(s).replace(tzinfo=ET)


def due(s):
    return {(wf, start.strftime("%H:%M")) for wf, start, _ in pacer.slots(at(s))}


def test_the_lock_heartbeat_is_due_at_1105_not_before():
    assert (pacer.HEARTBEAT, "11:05") not in due("2026-12-13T11:04")
    assert (pacer.HEARTBEAT, "11:05") in due("2026-12-13T11:05")
    assert (pacer.HEARTBEAT, "11:05") in due("2026-12-13T11:59")      # still owed if the pacer started late
    assert (pacer.HEARTBEAT, "17:05") in due("2026-12-13T17:06")      # the NBA 5 PM lean gate


def test_heartbeat_hours_cover_the_day_and_the_late_finals_but_not_the_dead_of_night():
    assert not due("2026-12-13T07:30")
    assert (pacer.HEARTBEAT, "08:05") in due("2026-12-13T08:05")
    assert (pacer.HEARTBEAT, "23:05") in due("2026-12-13T23:10")
    assert (pacer.HEARTBEAT, "02:05") in due("2026-12-14T02:30")
    assert not due("2026-12-14T03:30")


def test_close_capture_runs_every_twenty_minutes_from_11_to_1140():
    assert not any(wf == pacer.CLOSE for wf, _ in due("2026-12-13T10:59"))
    assert (pacer.CLOSE, "11:00") in due("2026-12-13T11:00")
    assert (pacer.CLOSE, "12:40") in due("2026-12-13T12:59")          # the snapshot before a 1:00 PM kickoff
    assert (pacer.CLOSE, "19:00") in due("2026-12-13T19:09")
    assert (pacer.CLOSE, "23:40") in due("2026-12-13T23:59")
    assert not any(wf == pacer.CLOSE for wf, _ in due("2026-12-14T00:10"))


def test_slots_are_eastern_time_in_winter_and_summer():
    utc = dt.timezone.utc
    winter = [s for wf, s, _ in pacer.slots(at("2026-12-13T11:05")) if wf == pacer.HEARTBEAT][0]
    summer = [s for wf, s, _ in pacer.slots(at("2026-07-13T11:05")) if wf == pacer.HEARTBEAT][0]
    assert winter.astimezone(utc).strftime("%H:%M") == "16:05"
    assert summer.astimezone(utc).strftime("%H:%M") == "15:05"


def test_a_slot_needs_a_run_only_when_none_was_created_since_it_began():
    slot = at("2026-12-13T11:05")                                     # 16:05 UTC
    assert pacer.needs_run(slot, None)
    assert pacer.needs_run(slot, "2026-12-13T16:04:59Z")              # the 10:05 run does not count
    assert not pacer.needs_run(slot, "2026-12-13T16:05:00Z")
    assert not pacer.needs_run(slot, "2026-12-13T16:09:12Z")          # e.g. the alpha-lock trigger got there first
    assert pacer.needs_run(slot, "not a date")


def test_only_one_pacer_keeps_time():
    assert not pacer.should_yield(200, [200])                         # alone
    assert pacer.should_yield(200, [150, 200])                        # an older pacer is running: the newer yields
    assert not pacer.should_yield(150, [150, 200])                    # ...and the older one keeps going
    assert not pacer.should_yield(200, [150, 200], predecessor=150)   # the run that handed off is on its way out
    assert pacer.should_yield(200, [150, 180, 200], predecessor=150)  # a third, older run still wins
