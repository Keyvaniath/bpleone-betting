"""NBA/NHL near-miss paper record (2026-12-15)."""
import datetime as dt
import json

import pytest

import near_miss as nm

UTC = dt.timezone.utc


def _row(eid, matchup, p_home, ml_home, ml_away, commence="2026-12-16T00:30Z", date="2026-12-15", pick=None):
    return {"event_id": eid, "matchup": matchup, "commence": commence, "p_home": p_home,
            "ml_home": ml_home, "ml_away": ml_away, "pick": pick, "game_date": date}


@pytest.fixture
def tmp_data(tmp_path, monkeypatch):
    monkeypatch.setattr(nm, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(nm, "OUT", str(tmp_path / "near_miss_record.json"))
    return tmp_path


def test_best_side_is_the_higher_ev_side():
    b = nm.best_side(_row("1", "A @ B", 0.40, 150, -180))
    assert b["side"] == "home" and b["ev"] == round(0.40 * 2.5 - 1, 4)


def test_nothing_is_logged_before_the_5pm_news():
    board = [_row("1", "A @ B", 0.40, 150, -180)]
    noon_et = dt.datetime(2026, 12, 15, 17, 0, tzinfo=UTC)           # 12 PM ET
    assert nm.pick_for_day("nba", board, noon_et) is None


def test_after_the_news_it_logs_the_game_closest_to_the_bar_and_skips_real_picks():
    board = [
        _row("1", "A @ B", 0.40, 150, -180),                          # home EV 0.00
        _row("2", "C @ D", 0.50, -110, -110),                         # EV -0.045
        _row("3", "E @ F", 0.60, 100, -120, pick={"side": "home"}),   # a real desk pick, never a near miss
        _row("4", "G @ H", 0.45, 130, -150, commence="2026-12-15T22:00Z"),  # already started at 5:05 PM ET
    ]
    now = dt.datetime(2026, 12, 15, 22, 5, tzinfo=UTC)               # 5:05 PM ET
    pk = nm.pick_for_day("nba", board, now)
    assert pk["event_id"] == "1" and pk["team"] == "B" and pk["side"] == "home"
    assert pk["ev_pct"] == 0.0 and pk["short_of_bar_pts"] == pytest.approx(nm._min_edge() * 100)


def test_run_logs_once_a_day_then_grades_from_the_finals(tmp_data):
    desk = {"sports": {"nba": {"board": [_row("401", "A @ B", 0.40, 150, -180)]},
                       "nhl": {"board": [_row("402", "X @ Y", 0.48, 110, -130)]},
                       "nfl": {"board": [_row("403", "N @ M", 0.40, 200, -240, pick=None)]}}}
    t1 = dt.datetime(2026, 12, 15, 22, 5, tzinfo=UTC)
    o = nm.run(now=t1, desk=desk)
    assert [p["sport"] for p in o["picks"]] == ["NBA", "NHL"] and o["paper_only"] is True
    # a later run the same day does not add a second pick, even if the board changed
    desk["sports"]["nba"]["board"].append(_row("404", "P @ Q", 0.55, 120, -140))
    o = nm.run(now=t1 + dt.timedelta(hours=1), desk=desk)
    assert len(o["picks"]) == 2 and o["picks"][0]["event_id"] == "401"
    # finals arrive: B (home) wins the NBA game, Y (home) loses the NHL game
    (tmp_data / "game_finals_nba.json").write_text(json.dumps({"games": [
        {"id": None, "date": "2026-12-15", "home": "B", "away": "A", "home_score": 110, "away_score": 100}]}))
    (tmp_data / "nhl_historical.json").write_text(json.dumps({"games": [
        {"id": "402", "date": "2026-12-15", "home_abbrev": "Y", "away_abbrev": "X", "home_score": 2, "away_score": 3}]}))
    o = nm.run(now=t1 + dt.timedelta(days=1), desk={"sports": {}})
    by = {p["sport"]: p for p in o["picks"]}
    assert by["NBA"]["result"] == "W" and by["NBA"]["units"] == 1.5
    assert by["NHL"]["result"] == "L" and by["NHL"]["units"] == -1.0
    s = o["summary"]
    assert s["all"]["wins"] == 1 and s["all"]["losses"] == 1 and s["all"]["units"] == 0.5
    assert s["NBA"]["n"] == 1 and s["NHL"]["pending"] == 0


def test_nfl_is_never_read(tmp_data):
    desk = {"sports": {"nfl": {"board": [_row("9", "N @ M", 0.40, 200, -240)]}}}
    o = nm.run(now=dt.datetime(2026, 12, 15, 22, 5, tzinfo=UTC), desk=desk)
    assert o["picks"] == []
