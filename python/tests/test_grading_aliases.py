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


def test_nhl_utc_shear_row_kept_for_a_legacy_utc_dated_pick():
    # before 2026-10-23 NHL picks carried the runner's UTC date: a pick written 10/19 9 PM EDT (10/20 01:00 UTC)
    # is dated 10/20 for the 10/19 game -- the row a day early is its own game
    by = {"x y": {"games": [{"date": "2026-10-19", "hits": 3}]}}
    pick = {"sport": "NHL", "player_or_matchup": "x y", "market": "HITS_OVER_1.5",
            "source": "nhl_skater_hits_over_1.5", "date": "2026-10-20", "recorded_at": "2026-10-20T01:00:00"}
    assert T._grade_nhl_pick(pick, by, []) == "won"


def test_et_dated_nhl_pick_never_reads_the_day_before():
    # an ET-dated pick written the day before its game: the previous night's row is another game
    by = {"x y": {"games": [{"date": "2026-12-21", "hits": 3}]}}
    pick = {"sport": "NHL", "player_or_matchup": "x y", "market": "HITS_OVER_1.5",
            "source": "nhl_skater_hits_over_1.5", "date": "2026-12-22", "recorded_at": "2026-12-21T15:00:00"}
    assert T._grade_nhl_pick(pick, by, []) is None


def test_nhl_prop_never_graded_off_a_later_game():
    # the player sat on the pick date (12/22): his 12/20 row is dropped and the 12/24 row is another game
    by = {"x y": {"games": [{"date": "2026-12-24", "hits": 4}, {"date": "2026-12-20", "hits": 0}]}}
    pick = {"sport": "NHL", "player_or_matchup": "x y", "market": "HITS_OVER_1.5",
            "source": "nhl_skater_hits_over_1.5", "date": "2026-12-22", "recorded_at": "2026-12-22T13:00:00"}
    assert T._grade_nhl_pick(dict(pick), by, []) is None
    ag = dict(pick, market="ANYTIME_GOAL_YES", source="nhl_anytime_goal_yes")
    by["x y"]["games"][0]["goals"] = 1
    assert T._grade_nhl_pick(ag, by, []) is None
    # legacy pick: the day after its date never counts either
    old = dict(pick, date="2026-10-20", recorded_at="2026-10-20T13:00:00")
    by = {"x y": {"games": [{"date": "2026-10-21", "hits": 4}]}}
    assert T._grade_nhl_pick(old, by, []) is None


def test_nhl_game_line_only_off_the_pick_date_game():
    games = [{"date": "2026-12-24", "away_abbrev": "BOS", "home_abbrev": "NYR", "away_name": "Boston Bruins",
              "home_name": "New York Rangers", "away_score": 1, "home_score": 4},
             {"date": "2026-12-21", "away_abbrev": "BOS", "home_abbrev": "NYR", "away_name": "Boston Bruins",
              "home_name": "New York Rangers", "away_score": 3, "home_score": 2}]
    assert T._find_nhl_game("Boston Bruins @ New York Rangers", "2026-12-22", games) is None
    assert T._find_nhl_game("Boston Bruins @ New York Rangers", "2026-12-24", games)["home_score"] == 4
    # legacy UTC-dated pick: the day before is its game, the day after never
    legacy = [dict(games[0], date="2026-10-19"), dict(games[1], date="2026-10-21")]
    assert T._find_nhl_game("Boston Bruins @ New York Rangers", "2026-10-20", legacy)["date"] == "2026-10-19"


def test_recorded_at_et_day_handles_daylight_saving():
    # 03:30 UTC is 11:30 PM EDT the previous day in summer, 10:30 PM EST in winter -- both the previous day
    assert T._utc_stamp_et_day("2026-07-10T03:30:00") == "2026-07-09"
    assert T._utc_stamp_et_day("2026-12-10T03:30:00") == "2026-12-09"
    # 04:30 UTC: 12:30 AM EDT (same day) in summer, 11:30 PM EST (previous day) in winter
    assert T._utc_stamp_et_day("2026-07-10T04:30:00") == "2026-07-10"
    assert T._utc_stamp_et_day("2026-12-10T04:30:00") == "2026-12-09"
    assert T._utc_stamp_et_day("") == ""


def _fake_load(files):
    def load(path):
        return files.get(os.path.basename(path), {})
    return load


def test_regrade_nba_team_totals_flips_wrong_keeps_right_and_is_idempotent(monkeypatch):
    filler = [{"date": "2026-11-01", "home": f"H{i}", "away": f"A{i}", "home_score": 100, "away_score": 99}
              for i in range(100)]
    finals = filler + [{"date": "2026-12-22", "home": "GS", "away": "DAL", "home_score": 118, "away_score": 128},
                       {"date": "2026-12-23", "home": "NY", "away": "UTAH", "home_score": 114, "away_score": 127}]
    monkeypatch.setattr(T, "_load", _fake_load({"game_finals_nba.json": {"games": finals}}))
    wrong = {"sport": "NBA", "settled": True, "result": "lost", "payout_units": -1.0, "book_american": -110,
             "player_or_matchup": "GSW (DAL @ GSW)", "market": "TEAM_PTS_UNDER_118.5", "date": "2026-12-22",
             "outcome": {"team_total": 128}}
    right = {"sport": "NBA", "settled": True, "result": "won", "payout_units": 0.9091, "book_american": -110,
             "player_or_matchup": "NYK (UTA @ NYK)", "market": "TEAM_PTS_UNDER_122.5", "date": "2026-12-23",
             "outcome": {"team_total": 114}}
    hist = [wrong, right]
    assert T._regrade_nba_team_totals(hist) == 1
    assert wrong["result"] == "won" and wrong["payout_units"] == round(100 / 110, 4)
    assert wrong["outcome"]["team_total"] == 118 and len(wrong["resettle_log"]) == 1
    assert right["result"] == "won" and "resettle_log" not in right
    assert T._regrade_nba_team_totals(hist) == 0             # second pass changes nothing
    assert len(wrong["resettle_log"]) == 1


def test_regrade_nhl_wrong_game_flips_wrong_keeps_right_and_is_idempotent(monkeypatch):
    by = {f"filler {i}": {"games": []} for i in range(150)}
    by["tanner jeannot"] = {"games": [{"date": "2026-12-22", "hits": 2}, {"date": "2026-12-20", "hits": 0}]}
    by["brandt clarke"] = {"games": [{"date": "2026-12-22", "blocks": 2}, {"date": "2026-12-20", "blocks": 0}]}
    monkeypatch.setattr(T, "_load", _fake_load({"nhl_player_gamelogs.json": {"by_name": by},
                                                 "nhl_historical.json": {"games": []}}))
    base = {"sport": "NHL", "settled": True, "date": "2026-12-22", "recorded_at": "2026-12-22T13:06:42",
            "book_american": 120}
    wrong = dict(base, player_or_matchup="tanner jeannot", market="HITS_OVER_1.5", source="nhl_skater_hits_over_1.5",
                 result="lost", payout_units=-1.0,
                 outcome={"stat": "hits", "actual": 0, "verify": "tanner jeannot — hits = 0 (line 1.5, bet over) on 2026-12-20"})
    # graded off 12/20 too, but the right result: keeps its result, its numbers move to the 12/22 game
    same = dict(base, player_or_matchup="brandt clarke", market="BLOCKS_UNDER_2.5", source="nhl_skater_blocks_under_2.5",
                result="won", payout_units=0.833,
                outcome={"stat": "blocks", "actual": 0, "verify": "brandt clarke — blocks = 0 (line 2.5, bet under) on 2026-12-20"})
    right = dict(base, player_or_matchup="brandt clarke", market="BLOCKS_OVER_1.5", source="nhl_skater_blocks_over_1.5",
                 result="won", payout_units=1.2,
                 outcome={"stat": "blocks", "actual": 2, "verify": "brandt clarke — blocks = 2 (line 1.5, bet over) on 2026-12-22"})
    hist = [wrong, same, right]
    assert T._regrade_nhl_wrong_game(hist) == 1
    assert wrong["result"] == "won" and wrong["payout_units"] == 1.2 and len(wrong["resettle_log"]) == 1
    assert wrong["outcome"]["verify"].endswith("on 2026-12-22")
    assert same["result"] == "won" and same["outcome"]["verify"].endswith("on 2026-12-22") and "resettle_log" not in same
    assert right["result"] == "won" and "resettle_log" not in right
    assert T._regrade_nhl_wrong_game(hist) == 0              # second pass changes nothing
    assert len(wrong["resettle_log"]) == 1


def test_double_and_triple_double_yes_no_parse_and_grade():
    assert T._bball_stat("DOUBLE_DOUBLE_YES") == ("_dd", 0.5, "over")
    assert T._bball_stat("DOUBLE_DOUBLE_NO") == ("_dd", 0.5, "under")
    assert T._bball_stat("TRIPLE_DOUBLE_YES") == ("_td", 0.5, "over")
    by = {"victor wembanyama": {"games": [{"date": "2026-12-23", "pts": 25, "reb": 16, "ast": 3, "stl": 1, "blk": 4}]}}
    p = {"sport": "NBA", "player_or_matchup": "victor wembanyama", "market": "DOUBLE_DOUBLE_YES",
         "date": "2026-12-23", "recorded_at": "2026-12-23T12:00:00"}
    assert T._grade_wnba_prop(p, by, []) == "won"
    p = dict(p, market="TRIPLE_DOUBLE_YES")
    assert T._grade_wnba_prop(p, by, []) == "lost"


def test_nba_prop_not_graded_off_the_night_before_when_its_game_was_played():
    by = {"anthony davis": {"games": [{"date": "2026-12-22", "pts": 15, "reb": 16, "ast": 2}]}}
    games = [{"date": "2026-12-22", "away_abbrev": "TOR", "home_abbrev": "WSH"},
             {"date": "2026-12-23", "away_abbrev": "CLE", "home_abbrev": "WSH"}]
    p = {"sport": "NBA", "player_or_matchup": "anthony davis", "market": "DOUBLE_DOUBLE_YES", "matchup": "CLE @ WAS",
         "date": "2026-12-23", "recorded_at": "2026-12-23T12:00:00"}
    assert T._grade_wnba_prop(p, by, games) is None
    # graded the evening of its game, before that game is a final: still no fallback (the usual case -- 64 of 80)
    assert T._grade_wnba_prop(dict(p), by, games[:1]) is None
    # its own row arrives -> grades off it
    by["anthony davis"]["games"].insert(0, {"date": "2026-12-23", "pts": 9, "reb": 7, "ast": 1})
    q = dict(p)
    assert T._grade_wnba_prop(q, by, games) == "lost"
    assert q["outcome"]["verify"].endswith("on 2026-12-23")


def test_old_utc_dated_nba_pick_still_reads_the_day_before():
    # before 2026-11-04 a late game carried the next UTC day: the 11/02 TOR @ WSH pick played on 11/01 ET
    by = {"x y": {"games": [{"date": "2026-11-01", "pts": 15, "reb": 16, "ast": 2}]}}
    games = [{"date": "2026-11-01", "away_abbrev": "TOR", "home_abbrev": "WSH"}]
    p = {"sport": "NBA", "player_or_matchup": "x y", "market": "DOUBLE_DOUBLE_YES", "matchup": "TOR @ WSH",
         "date": "2026-11-02", "recorded_at": "2026-11-01T15:00:00"}
    assert T._grade_wnba_prop(p, by, games) == "won"
