"""NBA dropped-market gate (2026-12-27).

The NBA "alternate home-team total, over" market (HOME_TOTAL_OVER_x, source
nba_alts_home_total_over_*) went 228-162, -60.2 units over 390 settled picks.
all_picks_tracker stops logging NEW picks in it (NBA_DROPPED_MARKETS). Unders,
away-team totals, other markets and every other sport are kept, and picks
already in the ledger keep their grades. Run: python -m pytest python/tests -q
"""
import copy
import json
import os

import pytest

import all_picks_tracker as apt


@pytest.fixture(autouse=True)
def _home_over_stop_only(monkeypatch):
    """These tests cover the home-over stop on its own (as if NBA_TEAM_PICKS_STOP
    were emptied -- its undo). The wider NBA team-pick stop has its own tests in
    test_nba_team_picks_stop.py."""
    monkeypatch.setitem(apt.DROPPED_MARKETS_BY_SPORT, "NBA", apt.NBA_HOME_OVER_STOP)


def _cand(sport, market, matchup="MEMPHIS GRIZZLIES @ LA CLIPPERS", source=None, date="2099-01-02"):
    src = source or f"{sport.lower()}_alts_{market.lower()}"
    return {
        "source": src, "sport": sport, "player_or_matchup": matchup, "market": market,
        "prob": 0.691, "fair_american": -224, "p_predicted": 0.691, "matchup": matchup,
        "date": date, "pick_id": apt._pick_id(src, sport, matchup, market, date),
    }


def test_nba_alt_home_total_over_is_dropped():
    assert apt._is_dropped_market(_cand("NBA", "HOME_TOTAL_OVER_109.7"))
    assert apt._is_dropped_market(_cand("nba", "home_total_over_112.5"))   # case-insensitive
    assert apt._is_dropped_market(_cand("NBA", "HOME_TOTAL_OVER"))


def test_neighbours_are_kept():
    keep = [
        _cand("NBA", "HOME_TOTAL_UNDER_120.7"),      # under in the same market
        _cand("NBA", "AWAY_TOTAL_OVER_109.7"),       # away-team total
        _cand("NBA", "AWAY_TOTAL_UNDER_120.7"),
        _cand("NBA", "TEAM_PTS_OVER_112.5"),         # team totals from the other feed
        _cand("NBA", "ML_HOME"),
        _cand("NBA", "PTS_OVER_24.5", matchup="Some Player"),
        _cand("NBA", "HOME_TOTAL_OVERTIME_X"),       # prefix must be a whole token
        _cand("NHL", "HOME_TOTAL_OVER_3.5"),         # same market name, other sports
        _cand("WNBA", "HOME_TOTAL_OVER_80.5"),
        _cand("NFL", "HOME_TOTAL_OVER_24.5"),
        _cand("NHL", "ML_HOME"),
    ]
    for p in keep:
        assert not apt._is_dropped_market(p), p["sport"] + " " + p["market"]


def test_gate_filters_only_the_dropped_market():
    over = _cand("NBA", "HOME_TOTAL_OVER_109.7")
    others = [_cand("NBA", "HOME_TOTAL_UNDER_120.7"), _cand("NBA", "AWAY_TOTAL_OVER_109.7"),
              _cand("NHL", "HOME_TOTAL_OVER_3.5"), _cand("NFL", "ML_HOME")]
    snap = copy.deepcopy(others)
    out = apt._block_dropped_markets([over] + others)
    assert out == snap                                   # order and contents unchanged
    assert apt.DROPPED_MARKET_BLOCKED == [over["pick_id"]]


def test_undo_is_one_constant(monkeypatch):
    monkeypatch.setitem(apt.DROPPED_MARKETS_BY_SPORT, "NBA", ())
    assert not apt._is_dropped_market(_cand("NBA", "HOME_TOTAL_OVER_109.7"))


def test_run_keeps_history_and_blocks_only_new_home_overs(tmp_path, monkeypatch):
    """End to end on a temp data folder: existing HOME_TOTAL_OVER rows (settled and
    pending) stay exactly as they were; of today's candidates only the NBA alt
    home-total over is not added."""
    old_settled = dict(_cand("NBA", "HOME_TOTAL_OVER_109.7", date="2026-12-20"),
                       settled=True, result="lost", payout_units=-1.0, recorded_at="2026-12-20T10:00:00",
                       settled_at="2026-12-21T05:00:00")
    old_pending = dict(_cand("NBA", "HOME_TOTAL_OVER_109.7", matchup="BOS CELTICS @ NY KNICKS",
                             date="2099-01-01"),
                       settled=False, result="pending", payout_units=None, recorded_at="2026-12-26T10:00:00")
    ledger = {"picks": [old_settled, old_pending]}
    data = tmp_path / "data"
    data.mkdir()
    (data / "all_picks_ledger.json").write_text(json.dumps(ledger))
    monkeypatch.setattr(apt, "DATA_DIR", str(data))
    monkeypatch.setattr(apt, "OUT", str(data / "all_picks_ledger.json"))
    monkeypatch.setattr(apt, "ARCHIVE_PATH", str(data / "ledger_archive.json"))

    new = [
        _cand("NBA", "HOME_TOTAL_OVER_109.7", matchup="CHI BULLS @ MIA HEAT"),
        _cand("NBA", "HOME_TOTAL_UNDER_120.7", matchup="CHI BULLS @ MIA HEAT"),
        _cand("NBA", "AWAY_TOTAL_OVER_109.7", matchup="DEN NUGGETS @ PHX SUNS"),
        _cand("NHL", "HOME_TOTAL_OVER_3.5", matchup="BOS BRUINS @ NY RANGERS"),
    ]
    monkeypatch.setattr(apt, "_collect_picks_from_sources", lambda: copy.deepcopy(new))
    monkeypatch.setattr(apt, "_block_inactive_players", lambda ps: ps)

    apt.run()
    picks = json.loads((data / "all_picks_ledger.json").read_text())["picks"]
    by_id = {p["pick_id"]: p for p in picks}

    for old in (old_settled, old_pending):
        row = by_id[old["pick_id"]]
        for k in ("market", "source", "sport", "player_or_matchup", "date", "settled", "result",
                  "payout_units", "recorded_at"):
            assert row.get(k) == old.get(k), k
    assert new[0]["pick_id"] not in by_id
    for p in new[1:]:
        assert p["pick_id"] in by_id, p["market"]
    assert len(picks) == 2 + 3
