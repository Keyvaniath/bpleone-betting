"""NBA team picks stopped (2026-12-27).

all_picks_tracker writes NO new NBA team-total pick: team-total over/under
(nba_team_total_props, source nba_tt_*, TEAM_PTS_*) and alt team totals
(nba_team_alts_props, source nba_alts_*, HOME_/AWAY_TOTAL_*). The home-over stop
stays. Player props, the NBA game desk and every other sport keep logging, and
picks already in the ledger keep their rows and grades.
Undo = NBA_TEAM_PICKS_STOP = (). Run: python -m pytest python/tests -q
"""
import copy
import json

import all_picks_tracker as apt


def _cand(sport, market, matchup="MEMPHIS GRIZZLIES @ LA CLIPPERS", source=None, date="2099-01-02"):
    src = source or f"{sport.lower()}_x_{market.lower()}"
    return {
        "source": src, "sport": sport, "player_or_matchup": matchup, "market": market,
        "prob": 0.66, "fair_american": -194, "p_predicted": 0.66, "matchup": matchup,
        "date": date, "pick_id": apt._pick_id(src, sport, matchup, market, date),
    }


TEAM_PICKS = [
    _cand("NBA", "TEAM_PTS_UNDER_118.5", source="nba_tt_team_pts_under_118.5"),
    _cand("NBA", "TEAM_PTS_OVER_104.5", source="nba_tt_team_pts_over_104.5"),
    _cand("NBA", "HOME_TOTAL_OVER_109.7", source="nba_alts_home_total_over_109.7"),
    _cand("NBA", "HOME_TOTAL_UNDER_120.7", source="nba_alts_home_total_under_120.7"),
    _cand("NBA", "AWAY_TOTAL_OVER_101.5", source="nba_alts_away_total_over_101.5"),
    _cand("NBA", "AWAY_TOTAL_UNDER_119.5", source="nba_alts_away_total_under_119.5"),
    _cand("nba", "team_pts_under_120.5"),                       # case-insensitive
]

KEPT = [
    _cand("NBA", "PRA_UNDER_32.5", matchup="Some Player", source="nba_pra_pra_under_32.5"),
    _cand("NBA", "FTA_UNDER_5.5", matchup="Some Player", source="nba_fta_fta_under_5.5"),
    _cand("NBA", "3PM_OVER_2.5", matchup="Some Player", source="nba_3pm_3pm_over_2.5"),
    _cand("NBA", "TOV_UNDER_3.5", matchup="Some Player", source="nba_tov_tov_under_3.5"),
    _cand("NBA", "DOUBLE_DOUBLE_YES", matchup="Some Player", source="nba_dd_double_double_yes"),
    _cand("NBA", "ML_HOME", source="board_pick"),
    _cand("NBA", "ML_AWAY", source="sport_lean"),
    _cand("NBA", "OVER_224.5", source="board_pick"),             # game total, not a team total
    _cand("NBA", "TEAM_PTS_OVERTIME_X"),                          # prefix must be a whole token
    _cand("NHL", "TEAM_PTS_UNDER_3.5"),                           # same names, other sports
    _cand("NHL", "HOME_TOTAL_UNDER_3.5"),
    _cand("NFL", "AWAY_TOTAL_OVER_24.5"),
    _cand("WNBA", "HOME_TOTAL_UNDER_80.5"),
    _cand("WNBA", "TEAM_PTS_UNDER_82.5"),
    _cand("NHL", "ML_HOME"),
]


def test_every_nba_team_pick_market_is_dropped():
    for p in TEAM_PICKS:
        assert apt._is_dropped_market(p), p["market"]


def test_home_over_stop_is_kept():
    assert "HOME_TOTAL_OVER" in apt.NBA_HOME_OVER_STOP
    assert "HOME_TOTAL_OVER" in apt.DROPPED_MARKETS_BY_SPORT["NBA"]


def test_props_game_desk_and_other_sports_are_kept():
    for p in KEPT:
        assert not apt._is_dropped_market(p), p["sport"] + " " + p["market"]


def test_gate_filters_only_team_picks():
    snap = copy.deepcopy(KEPT)
    out = apt._block_dropped_markets(copy.deepcopy(TEAM_PICKS) + copy.deepcopy(KEPT))
    assert out == snap
    assert apt.DROPPED_MARKET_BLOCKED == [p["pick_id"] for p in TEAM_PICKS]


def test_undo_is_one_constant(monkeypatch):
    monkeypatch.setitem(apt.DROPPED_MARKETS_BY_SPORT, "NBA", apt.NBA_HOME_OVER_STOP)
    assert apt._is_dropped_market(TEAM_PICKS[2])                 # home over still stopped
    for p in TEAM_PICKS[:2] + TEAM_PICKS[3:]:
        assert not apt._is_dropped_market(p), p["market"]


def test_run_keeps_existing_team_rows_and_grades(tmp_path, monkeypatch):
    """End to end on a temp data folder: settled and pending NBA team picks keep
    their rows and grades; no new team pick is added; props and NHL are added."""
    old = [
        dict(_cand("NBA", "TEAM_PTS_UNDER_118.5", source="nba_tt_team_pts_under_118.5", date="2026-12-20"),
             settled=True, result="won", payout_units=0.91, recorded_at="2026-12-20T10:00:00",
             settled_at="2026-12-21T05:00:00"),
        dict(_cand("NBA", "AWAY_TOTAL_UNDER_119.5", source="nba_alts_away_total_under_119.5", date="2026-12-21"),
             settled=True, result="lost", payout_units=-1.0, recorded_at="2026-12-21T10:00:00",
             settled_at="2026-12-22T05:00:00"),
        dict(_cand("NBA", "TEAM_PTS_UNDER_116.5", matchup="BOS CELTICS @ NY KNICKS",
                   source="nba_tt_team_pts_under_116.5", date="2099-01-01"),
             settled=False, result="pending", payout_units=None, recorded_at="2026-12-26T10:00:00"),
    ]
    data = tmp_path / "data"
    data.mkdir()
    (data / "all_picks_ledger.json").write_text(json.dumps({"picks": old}))
    monkeypatch.setattr(apt, "DATA_DIR", str(data))
    monkeypatch.setattr(apt, "OUT", str(data / "all_picks_ledger.json"))
    monkeypatch.setattr(apt, "ARCHIVE_PATH", str(data / "ledger_archive.json"))

    new_team = [
        _cand("NBA", "TEAM_PTS_UNDER_118.5", matchup="CHI BULLS @ MIA HEAT", source="nba_tt_team_pts_under_118.5"),
        _cand("NBA", "HOME_TOTAL_UNDER_120.7", matchup="CHI BULLS @ MIA HEAT", source="nba_alts_home_total_under_120.7"),
    ]
    new_kept = [
        _cand("NBA", "PRA_UNDER_32.5", matchup="Some Player", source="nba_pra_pra_under_32.5"),
        _cand("NHL", "HOME_TOTAL_UNDER_3.5", matchup="BOS BRUINS @ NY RANGERS"),
    ]
    monkeypatch.setattr(apt, "_collect_picks_from_sources", lambda: copy.deepcopy(new_team + new_kept))
    monkeypatch.setattr(apt, "_block_inactive_players", lambda ps: ps)

    apt.run()
    picks = json.loads((data / "all_picks_ledger.json").read_text())["picks"]
    by_id = {p["pick_id"]: p for p in picks}
    for o in old:
        row = by_id[o["pick_id"]]
        for k in ("market", "source", "sport", "player_or_matchup", "date", "settled", "result",
                  "payout_units", "recorded_at"):
            assert row.get(k) == o.get(k), k
    for p in new_team:
        assert p["pick_id"] not in by_id, p["market"]
    for p in new_kept:
        assert p["pick_id"] in by_id, p["market"]
    assert len(picks) == len(old) + len(new_kept)
