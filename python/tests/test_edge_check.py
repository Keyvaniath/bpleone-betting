"""Edge check (2026-12-22): read-only closing-price test per desk. Run: python -m pytest python/tests -q"""
import datetime as dt

import edge_check as ec

NOW = dt.datetime(2026, 12, 22, 20, tzinfo=dt.timezone.utc)


def _ev(start, close_at, home=-150, away=130):
    return {"commence": start, "close": {"ml_home": home, "ml_away": away, "at": close_at}}


def test_close_value_needs_a_started_game_and_flags_early_closes():
    assert ec.close_value("home", -140, _ev("2026-12-23T01:00Z", "2026-12-23T00:50:00"), NOW) is None   # not started
    cv = ec.close_value("home", -140, _ev("2026-12-22T18:00Z", "2026-12-22T17:55:00"), NOW)
    assert cv and not cv["early"] and cv["pts"] > 0 and cv["close_price"] == -150   # -140 beat a -150 close
    early = ec.close_value("away", 130, _ev("2026-12-22T18:00Z", "2026-12-22T15:00:00"), NOW)
    assert early["early"] and abs(early["pts"]) < 1e-9


def test_boot_range_is_seeded_and_brackets_the_mean():
    xs = [0.05, -0.02, 0.01, 0.03, -0.04, 0.02, 0.00, 0.06]
    a, b = ec.boot_range(xs), ec.boot_range(xs)
    assert a == b and a[0] < sum(xs) / len(xs) < a[1]
    assert ec.boot_range([0.1]) is None


def test_verdicts():
    assert ec.verdict(10, [0.01, 0.05])["code"] == "too_few"
    assert ec.verdict(60, [0.002, 0.05])["code"] == "beats"
    assert ec.verdict(60, [-0.05, -0.001])["code"] == "behind"
    assert ec.verdict(60, [-0.02, 0.03])["code"] == "unproven"
    v = ec.verdict(40, [-0.02, 0.03])
    assert v["code"] == "unproven_early" and "40 of the 50" in v["text"]


def test_summarize_counts_only_real_closes_toward_value():
    cv = lambda ev, early=False: {"ev": ev, "pts": ev * 100, "early": early, "close_price": -110}
    rows = [{"result": "W", "dec": 2.0, "cv": cv(0.04)}, {"result": "L", "dec": 1.8, "cv": cv(-0.02)},
            {"result": "W", "dec": 1.5, "cv": cv(0.50, early=True)}, {"result": None, "dec": 2.1, "cv": None}]
    s = ec.summarize(rows)
    assert (s["n_logged"], s["n_settled"], s["wins"], s["losses"]) == (4, 3, 2, 1)
    assert s["units"] == 0.5 and s["n_real_close"] == 2 and s["n_early_close"] == 1
    assert s["avg_value_pct"] == 1.0                      # the early close's +50% is left out
    assert s["expected_units_at_close"] == 0.02 and s["actual_units_same_bets"] == 0.0
    assert s["verdict"] == "too_few"


def test_desk_rows_read_only_their_source_and_skip_voids():
    lines = {"1": _ev("2026-12-21T18:00Z", "2026-12-21T17:58:00")}
    led = [{"source": "nfl_game_ml", "event_id": "1", "market": "ML_HOME", "book_american": -140, "settled": True, "result": "won"},
           {"source": "nfl_game_ml", "event_id": "1", "market": "ML_AWAY", "book_american": 130, "voided": True},
           {"source": "board_pick", "event_id": "1", "market": "ML_HOME", "book_american": -140}]
    rows = ec.desk_rows("nfl", led, lines, NOW)
    assert len(rows) == 1 and rows[0]["result"] == "W" and rows[0]["cv"]["pts"] > 0
