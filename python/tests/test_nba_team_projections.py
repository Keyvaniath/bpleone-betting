"""NBA team projections study (python/nba_team_projections.py): no leakage, honest held-out window,
and the 115.2 bug it documents."""
import json

import pytest

import nba_pace_adjusted
import nba_team_projections as m


def _g(date, home, away, hs, as_, season=2027, stype=2):
    return {"date": date, "season": season, "stype": stype, "home": home, "away": away, "hs": hs, "as": as_}


def test_flat_number_is_the_league_default_the_old_lookup_falls_back_to():
    assert m.FLAT_TEAM == 115.2
    # the bug: nba_state.json names teams in full, the table is keyed by 3-letter codes
    assert nba_pace_adjusted._team_lookup("BOSTON CELTICS") == {
        "pace": nba_pace_adjusted.LEAGUE_PACE, "ortg": nba_pace_adjusted.LEAGUE_ORTG,
        "drtg": nba_pace_adjusted.LEAGUE_ORTG}
    assert nba_pace_adjusted._team_lookup("BOS")["ortg"] != nba_pace_adjusted.LEAGUE_ORTG


def test_implied_team_totals_from_total_and_home_spread():
    assert m.implied_team_totals(228.5, -3.5) == (116.0, 112.5)
    assert m.implied_team_totals(220.0, 4.0) == (108.0, 112.0)
    assert m.implied_team_totals(None, -3.5) is None


def test_fit_refuses_a_game_on_the_projection_date():
    with pytest.raises(AssertionError):
        m.fit([_g("2026-11-02", "BOS", "NY", 110, 100)], "2026-11-02", None, 115.0, 1.0, 4.0, None, 0.5)


def test_walk_forward_uses_only_earlier_dates():
    base = [_g("2026-10-21", "BOS", "NY", 120, 100), _g("2026-10-22", "NY", "BOS", 101, 118),
            _g("2026-10-23", "BOS", "MIA", 125, 99), _g("2026-10-24", "MIA", "NY", 105, 104)]
    later = [_g("2026-10-25", "BOS", "NY", 80, 140)]
    a = m.walk_forward(base + later, 2027, None, 112.0, 1.0, 4.0, None, 0.5)
    b = m.walk_forward(base + [{**later[0], "hs": 150, "as": 70}], 2027, None, 112.0, 1.0, 4.0, None, 0.5)
    # the 10/25 projection cannot depend on the 10/25 result
    pa = [r for r in a if r["date"] == "2026-10-25"][0]
    pb = [r for r in b if r["date"] == "2026-10-25"][0]
    assert (pa["new_h"], pa["new_a"]) == (pb["new_h"], pb["new_a"])
    # opening night has no current-season games: league prior +/- home edge only
    first = a[0]
    assert first["new_h"] == pytest.approx(113.0) and first["new_a"] == pytest.approx(111.0)
    # BOS scored a lot early, so by 10/25 it projects above NY at home
    assert pa["new_h"] > pa["new_a"]


def test_prior_carry_and_shrinkage():
    prior = m.Ratings(110.0, {"BOS": 6.0}, {"BOS": -3.0}, 1.0)
    r = m.fit([], "2026-10-20", prior, 112.0, 1.0, 4.0, None, 0.5)
    assert r.off["BOS"] == pytest.approx(3.0) and r.de["BOS"] == pytest.approx(-1.5)
    hp, ap = r.project("BOS", "NY")
    assert hp == pytest.approx(112.0 + 3.0 + 1.0) and ap == pytest.approx(112.0 - 1.5 - 1.0)


def test_real_close_standard():
    ev = {"commence": "2026-12-01T00:00Z", "close": {"at": "2026-11-30T23:30:00"}}
    assert m.real_close(ev)
    assert not m.real_close({**ev, "close": {"at": "2026-11-30T20:00:00"}})
    assert m.real_close({**ev, "close": {"at": "2026-12-01T00:05:00"}})   # tip delayed, still "pre"
    assert not m.real_close({"commence": "2026-12-01T00:00Z", "close": {}})


def test_et_date_and_season():
    assert m._et_date("2026-12-27T01:00Z") == "2026-12-26"
    assert m._et_date("2026-10-21T23:30Z") == "2026-10-21"
    assert m.season_of({"date": "2026-11-04", "season": None}) == 2027
    assert m.season_of({"date": "2026-04-04", "season": None}) == 2026


def test_load_finals_drops_all_star_and_neutral(tmp_path):
    p = tmp_path / "f.json"
    p.write_text(json.dumps({"games": [
        {"date": "2026-02-15", "season": 2026, "season_type": 2, "home": "STARS", "away": "WORLD",
         "home_score": 37, "away_score": 35},
        {"date": "2026-11-04", "season": None, "season_type": 2, "home": "BOS", "away": "NY",
         "home_score": 110, "away_score": 100, "neutral": False},
        {"date": "2026-11-05", "season": None, "season_type": 2, "home": "BOS", "away": "NY",
         "home_score": 110, "away_score": 100, "neutral": True}]}))
    f = m.load_finals(str(p))
    assert len(f) == 1 and f[0]["season"] == 2027 and f[0]["hs"] == 110


def test_knobs_are_chosen_without_held_out_games():
    finals = m.load_finals()
    if not any(g["season"] == m.CURRENT_SEASON and g["date"] > m.TRAIN_END for g in finals):
        pytest.skip("no held-out games in the committed data")
    a = m.select_params(finals)["best"]
    scrambled = [({**g, "hs": g["as"] + 30, "as": g["hs"] - 30}
                  if g["season"] == m.CURRENT_SEASON and g["date"] > m.TRAIN_END else g) for g in finals]
    assert m.select_params(scrambled)["best"] == a


def test_ledger_split_matches_by_the_graders_game_date(tmp_path):
    rows = [{"date": "2026-10-30", "home": "BOS", "new_h": 118.0}]
    led = tmp_path / "l.json"
    led.write_text(json.dumps({"picks": [{
        "source": "nba_alts_home_total_over_109.7", "pick_id": "x", "date": "2026-10-31",
        "market": "HOME_TOTAL_OVER_109.7", "settled": True, "voided": False, "result": "won",
        "payout_units": 0.4464, "outcome": {"final_score": "CHI 111 @ BOS 125",
                                             "verify": "CHI @ BOS: home scored 125 (line 109.7, bet over) on 2026-10-30"}}]}))
    out = m.ledger_109(rows, [str(led)])
    assert out["n_unmatched"] == 0
    band = [b for b in out["bands"] if b["band"] == "115 to 120"][0]
    assert band["won"] == 1 and band["units"] == pytest.approx(0.45, abs=0.01)


def test_paired_gap_sign():
    rows = [{"hs": 110, "as": 100, "a_h": 110, "a_a": 100, "b_h": 120, "b_a": 90}]
    g = m.paired_gap(rows, ("a_h", "a_a"), ("b_h", "b_a"), n_boot=50)
    assert g["gap"] == -10.0 and g["n_games"] == 1
