"""Weekly EdgeStat scorecard (2026-12-15). Run: python -m pytest python/tests -q"""
import datetime as dt

import weekly_scorecard as ws


def test_last_full_week_is_previous_monday_to_sunday():
    assert ws.last_full_week(dt.date(2026, 12, 15)) == (dt.date(2026, 12, 7), dt.date(2026, 12, 13))
    assert ws.last_full_week(dt.date(2026, 12, 14)) == (dt.date(2026, 12, 7), dt.date(2026, 12, 13))   # Monday
    assert ws.last_full_week(dt.date(2026, 12, 13)) == (dt.date(2026, 11, 30), dt.date(2026, 12, 6))   # Sunday


def _bet(date, sport, result, price=-110, src="board_pick"):
    return {"source": src, "sport": sport, "date": date, "settled": result != "pending",
            "result": result, "book_american": price, "player_or_matchup": "AAA @ BBB",
            "market": "ML_HOME", "event_id": "x", "board_grade": "B"}


def test_build_week_and_all_time_by_sport():
    hist = [_bet("2026-12-08", "NHL", "won", 100), _bet("2026-12-09", "NHL", "lost"),
            _bet("2026-12-10", "NFL", "won", 150), _bet("2026-12-01", "NFL", "lost"),
            _bet("2026-12-14", "NBA", "won"),                       # this week: not in last full week
            _bet("2026-12-08", "NHL", "won", src="nhl_skater_hits"),  # not a board bet
            dict(_bet("2026-12-08", "NHL", "won"), voided=True)]
    c = ws.build(hist, dt.date(2026, 12, 15))
    assert c["week"] == {"start": "2026-12-07", "end": "2026-12-13", "id": "2026-W50",
                         "label": "Dec 7 to Dec 13, 2026"}
    assert c["n_week_settled"] == 3
    assert c["week_by_sport"]["NHL"]["wins"] == 1 and c["week_by_sport"]["NHL"]["net_units"] == 0.0
    assert c["week_by_sport"]["NFL"]["net_units"] == 1.5
    assert "NBA" not in c["week_by_sport"]
    assert c["all_time_by_sport"]["NFL"]["losses"] == 1
    assert "- NFL: 1-0, +1.50u" in c["text"] and "Week total: 2-1, +1.50u" in c["text"]


def test_empty_week_says_so():
    c = ws.build([_bet("2026-11-02", "NFL", "won")], dt.date(2026, 12, 15))
    assert c["n_week_settled"] == 0
    assert "No board bets settled this week." in c["text"]


def test_pushes_show_as_third_number_and_singular_early_close():
    hist = [_bet("2026-12-08", "NFL", "won", 100), _bet("2026-12-09", "NFL", "lost"),
            _bet("2026-12-10", "NFL", "push")]
    c = ws.build(hist, dt.date(2026, 12, 15))
    assert c["n_week_settled"] == 3
    assert "- NFL: 1-1-1," in c["text"]
    assert ": 1-1-1, " in c["subject"]
    assert "(1 early close left out)" in ws._fmt_clv({"n_clv": 2, "avg_clv_pts": 0.5, "n_clv_better": 1,
                                                       "n_clv_same": 0, "n_clv_worse": 1, "n_clv_early_close": 1})


def test_near_miss_lines_are_paper_only_and_split_by_week():
    nm = [{"sport": "NBA", "game_date": "2026-12-08", "result": "W", "units": 1.45, "ev_pct": -1.0, "short_of_bar_pts": 5.0},
          {"sport": "NHL", "game_date": "2026-12-09", "result": "L", "units": -1.0, "ev_pct": 1.0, "short_of_bar_pts": 3.0},
          {"sport": "NHL", "game_date": "2026-12-01", "result": "W", "units": 1.2, "ev_pct": 2.0, "short_of_bar_pts": 2.0}]
    c = ws.build([_bet("2026-12-08", "NFL", "won")], dt.date(2026, 12, 15), nm)
    assert "Near misses (paper only, not bets)" in c["text"]
    assert "- NBA: this week 1-0, +1.45u; all time 1-0, +1.45u" in c["text"]
    assert "- NHL: this week 0-1, -1.00u; all time 1-1, +0.20u" in c["text"]
    assert c["near_miss"]["week"]["all"]["n"] == 2
    assert c["n_week_settled"] == 1          # paper picks never enter the board totals
    assert "Grade C leans" in c["note"] and "A/B/C" not in c["note"]


def test_no_near_miss_section_without_picks():
    c = ws.build([_bet("2026-12-08", "NFL", "won")], dt.date(2026, 12, 15), [])
    assert "Near misses" not in c["text"]
