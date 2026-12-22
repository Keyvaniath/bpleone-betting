"""Lower-bar paper test for NBA/NHL (2026-12-22). Run: python -m pytest python/tests -q"""
import datetime as dt
import json

import lower_bar as lb
import near_miss as nm

UTC = dt.timezone.utc
AFTER_NEWS = dt.datetime(2026, 12, 15, 22, 5, tzinfo=UTC)     # 5:05 PM ET


def _row(eid, p_home, ml_home, ml_away, commence="2026-12-16T00:30Z", date="2026-12-15", pick=None):
    return {"event_id": eid, "matchup": f"A{eid} @ B{eid}", "commence": commence, "p_home": p_home,
            "ml_home": ml_home, "ml_away": ml_away, "pick": pick, "game_date": date}


def test_logs_every_game_between_the_lower_bar_and_the_desk_bar():
    board = [_row("1", 0.42, 150, -180),     # home EV +5.0%: at the desk bar, the desk's own business
             _row("2", 0.42, 145, -175),     # home EV +2.9%: logged
             _row("3", 0.40, 150, -180),     # home EV 0.0%: below 2%
             _row("4", 0.42, 145, -175, pick={"side": "home"}),            # a desk pick: never here
             _row("5", 0.42, 145, -175, commence="2026-12-15T22:00Z"),     # already started
             _row("6", 0.42, 145, -175, date="2026-12-16")]                # tomorrow
    got = lb.picks_for_day("nba", board, AFTER_NEWS)
    assert [p["event_id"] for p in got] == ["2"]
    assert got[0]["ev_pct"] == 2.9 and got[0]["side"] == "home" and got[0]["id"] == "nba:2026-12-15:2"


def test_nothing_before_the_5pm_news():
    noon_et = dt.datetime(2026, 12, 15, 17, 0, tzinfo=UTC)
    assert lb.picks_for_day("nhl", [_row("2", 0.42, 145, -175)], noon_et) == []


def test_run_logs_once_grades_and_never_reads_nfl(tmp_path, monkeypatch):
    monkeypatch.setattr(lb, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(lb, "OUT", str(tmp_path / "lower_bar_record.json"))
    monkeypatch.setattr(nm, "DATA_DIR", str(tmp_path))
    (tmp_path / "game_finals_nba.json").write_text(json.dumps({"games": [
        {"id": "2", "date": "2026-12-15", "home": "B2", "away": "A2", "home_score": 110, "away_score": 100}]}))
    desk = {"sports": {"nba": {"board": [_row("2", 0.42, 145, -175)]},
                       "nfl": {"board": [_row("9", 0.42, 145, -175)]}}}
    o = lb.run(AFTER_NEWS, desk)
    assert len(o["picks"]) == 1 and o["picks"][0]["result"] == "W" and o["picks"][0]["units"] == 1.45
    desk["sports"]["nba"]["board"][0]["ml_home"] = 160            # a later price never replaces the logged one
    o2 = lb.run(AFTER_NEWS + dt.timedelta(hours=1), desk)
    assert len(o2["picks"]) == 1 and o2["picks"][0]["book_american"] == 145
    assert o2["summary"]["NBA"]["wins"] == 1 and o2["paper_only"] is True
    assert all(p["sport"] in ("NBA", "NHL") for p in o2["picks"])
