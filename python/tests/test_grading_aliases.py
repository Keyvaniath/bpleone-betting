"""2026-12-26 audit: NBA team-total abbreviations and NHL props graded off an earlier game."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import all_picks_tracker as T  # noqa: E402

GAMES = [
    {"date": "2026-12-22", "away_abbrev": "DAL", "home_abbrev": "GS", "away_score": 128, "home_score": 118},
    {"date": "2026-12-23", "away_abbrev": "UTAH", "home_abbrev": "NY", "away_score": 127, "home_score": 114},
]


def _tt(pom, market, date):
    return {"sport": "NBA", "player_or_matchup": pom, "market": market, "date": date}


def test_home_team_with_espn_alias_reads_its_own_score():
    p = _tt("GSW (DAL @ GSW)", "TEAM_PTS_UNDER_118.5", "2026-12-22")
    assert T._grade_wnba_team_total(p, GAMES) == "won"      # GS scored 118, not DAL's 128
    assert p["outcome"]["team_total"] == 118


def test_away_team_with_espn_alias_now_matches():
    p = _tt("UTA (UTA @ NYK)", "TEAM_PTS_UNDER_115.5", "2026-12-23")
    assert T._grade_wnba_team_total(p, GAMES) == "lost"     # UTAH scored 127
    p = _tt("NYK (UTA @ NYK)", "TEAM_PTS_UNDER_122.5", "2026-12-23")
    assert T._grade_wnba_team_total(p, GAMES) == "won"      # NY scored 114


def test_nhl_prop_waits_for_its_own_game():
    by = {"tanner jeannot": {"games": [{"date": "2026-12-20", "hits": 0}]}}
    pick = {"sport": "NHL", "player_or_matchup": "tanner jeannot", "market": "HITS_OVER_1.5",
            "source": "nhl_skater_hits_over_1.5", "date": "2026-12-22", "recorded_at": "2026-12-22T13:06:42"}
    assert T._grade_nhl_pick(dict(pick), by, []) is None    # the 12/20 game was over before the pick existed
    by["tanner jeannot"]["games"].append({"date": "2026-12-22", "hits": 2})
    q = dict(pick)
    assert T._grade_nhl_pick(q, by, []) == "won"
    assert q["outcome"]["verify"].endswith("on 2026-12-22")


def test_nhl_utc_shear_row_kept_when_recorded_before_it():
    # a row a day before the pick date is still usable when the pick was written before that game
    by = {"x y": {"games": [{"date": "2026-12-21", "hits": 3}]}}
    pick = {"sport": "NHL", "player_or_matchup": "x y", "market": "HITS_OVER_1.5",
            "source": "nhl_skater_hits_over_1.5", "date": "2026-12-22", "recorded_at": "2026-12-21T15:00:00"}
    assert T._grade_nhl_pick(pick, by, []) == "won"
