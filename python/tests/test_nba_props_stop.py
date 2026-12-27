"""NBA player props stopped (2026-12-27, Brandon).

all_picks_tracker writes NO new NBA player-prop pick. The NBA game desk (ML_*, spreads,
game totals), the earlier team-total stops and every other sport are unchanged, and picks
already in the ledger keep their rows and grades (intake gate only).
Undo = NBA_PLAYER_PROPS_STOP = (). Run: python -m pytest python/tests -q
"""
import copy

import all_picks_tracker as apt
import tonight_minute as tm


def _cand(sport, market, matchup="Some Player", source=None, date="2099-01-02"):
    src = source or f"{sport.lower()}_x_{market.lower()}"
    return {"source": src, "sport": sport, "player_or_matchup": matchup, "market": market,
            "prob": 0.66, "fair_american": -194, "p_predicted": 0.66, "matchup": matchup,
            "date": date, "pick_id": apt._pick_id(src, sport, matchup, market, date)}


PROPS = [_cand("NBA", m) for m in (
    "PRA_UNDER_32.5", "PR_UNDER_25.5", "PA_UNDER_20.5", "RA_OVER_12.5", "FTA_UNDER_5.5",
    "FTA_OVER_6.5", "TOV_UNDER_3.5", "TOV_OVER_2.5", "3PM_UNDER_2.5", "3PM_OVER_2.5",
    "STEALS_OVER_1.5", "BLOCKS_OVER_0.5", "AST_UNDER_7.5", "REB_OVER_9.5", "PTS_OVER_24.5",
    "DOUBLE_DOUBLE_YES", "DOUBLE_DOUBLE_NO", "TRIPLE_DOUBLE_YES")] + [_cand("nba", "pra_under_30.5")]

KEPT = [
    _cand("NBA", "ML_HOME", matchup="MEMPHIS GRIZZLIES @ LA CLIPPERS", source="board_pick"),
    _cand("NBA", "ML_AWAY", matchup="MEMPHIS GRIZZLIES @ LA CLIPPERS", source="sport_lean"),
    _cand("NBA", "OVER_224.5", matchup="MEMPHIS GRIZZLIES @ LA CLIPPERS", source="board_pick"),
    _cand("NBA", "SPREAD_HOME_-3.5", matchup="MEMPHIS GRIZZLIES @ LA CLIPPERS", source="board_pick"),
    _cand("NBA", "PRAX_UNDER_1"),                     # prefix must be a whole token
    _cand("WNBA", "PRA_UNDER_25.5"), _cand("NHL", "SOG_OVER_2.5"), _cand("NFL", "PASS_YDS_OVER_250.5"),
    _cand("MLB", "TB_OVER_1.5"), _cand("NHL", "PTS_OVER_0.5"), _cand("NHL", "BLOCKS_OVER_1.5"),
]


def test_every_nba_prop_market_is_dropped():
    for p in PROPS:
        assert apt._is_dropped_market(p), p["market"]


def test_game_desk_and_other_sports_are_kept():
    for p in KEPT:
        assert not apt._is_dropped_market(p), p["sport"] + " " + p["market"]


def test_team_stops_still_in_place():
    for m in ("HOME_TOTAL_OVER_109.7", "TEAM_PTS_UNDER_118.5", "AWAY_TOTAL_OVER_101.5"):
        assert apt._is_dropped_market(_cand("NBA", m))


def test_gate_filters_only_props():
    snap = copy.deepcopy(KEPT)
    out = apt._block_dropped_markets(copy.deepcopy(PROPS) + copy.deepcopy(KEPT))
    assert out == snap
    assert apt.DROPPED_MARKET_BLOCKED == [p["pick_id"] for p in PROPS]


def test_undo_is_one_constant(monkeypatch):
    monkeypatch.setitem(apt.DROPPED_MARKETS_BY_SPORT, "NBA", apt.NBA_HOME_OVER_STOP + apt.NBA_TEAM_PICKS_STOP)
    for p in PROPS:
        assert not apt._is_dropped_market(p), p["market"]
    assert apt._is_dropped_market(_cand("NBA", "TEAM_PTS_UNDER_118.5"))


def test_tonight_minute_says_props_stopped():
    ledger = {"picks": [
        {"sport": "NBA", "market": "PRA_UNDER_30.5", "date": "2026-12-26", "source": "nba_pra_x"},
        {"sport": "NBA", "market": "TEAM_PTS_UNDER_110.5", "date": "2026-12-26", "source": "nba_tt_x"},
    ]}
    facts = tm.ledger_facts(ledger, "2026-12-27")
    assert "nba_other" not in facts                    # nothing still logged outside the desk
    out = tm.nba_other_text(facts, {"team_totals_logged": False})
    assert "team totals and player props are no longer logged (last ones on Dec 26)" in out["text"]
    assert "still logged" not in out["text"]
