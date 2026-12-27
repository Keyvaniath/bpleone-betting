"""NBA team pick programs on the team-by-team projections (2026-12-27, branch feature/nba-picks-on-projections).

nba_pace_adjusted / nba_team_alts_props / nba_team_total_props project NEW picks with
nba_team_projections.Projector (full team names, games before the slate's ET date only). The alt
home-team over stays stopped at intake, grading and the ledger are untouched, and nothing here
writes an NFL or NHL file. Run: python -m pytest python/tests -q
"""
import glob
import hashlib
import os

import pytest

import all_picks_tracker as apt
import nba_pace_adjusted as npa
import nba_picks_replay as rep
import nba_team_alts_props as nta
import nba_team_projections as ntp
import nba_team_total_props as ntt

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "data")


def _g(date, home, away, hs, as_, season=2027, stype=2):
    return {"date": date, "season": season, "stype": stype, "home": home, "away": away, "hs": hs, "as": as_}


FINALS = [_g("2025-11-01", "BOS", "NY", 112, 108, season=2026), _g("2025-11-02", "GS", "LAC", 118, 110, season=2026),
          _g("2026-10-21", "BOS", "NY", 125, 100), _g("2026-10-22", "LAC", "GS", 101, 118),
          _g("2026-10-23", "BOS", "LAC", 127, 99), _g("2026-10-24", "NY", "GS", 105, 104)]


def _state(home, away, date="2026-10-26T00:00Z", status="Scheduled"):
    return {"home_team": home, "away_team": away, "date": date, "status": status}


def test_team_code_takes_full_names_espn_and_old_codes():
    assert ntp.team_code("Boston Celtics") == "BOS"
    assert ntp.team_code("BOSTON CELTICS") == "BOS"           # nba_pace_adjusted upper-cases names
    assert ntp.team_code("LA Clippers") == ntp.team_code("Los Angeles Clippers") == "LAC"
    assert ntp.team_code("Golden State Warriors") == ntp.team_code("GSW") == ntp.team_code("GS") == "GS"
    assert ntp.team_code("Utah Jazz") == ntp.team_code("UTA") == "UTAH"
    assert ntp.team_code("Seattle SuperSonics") is None and ntp.team_code("") is None
    assert all(ntp.team_code(ntp.CODE_TO_FULL[c]) == c for c in ntp.NBA_TEAMS)


def test_projector_looks_up_by_full_name_and_never_sees_the_same_day():
    p = ntp.Projector(FINALS)
    hp, ap = p.project("Boston Celtics", "New York Knicks", "2026-10-25")
    r = p.ratings_for("2026-10-25").project("BOS", "NY")
    assert (hp, ap) == pytest.approx(r)
    assert hp != pytest.approx(ntp.FLAT_TEAM) and hp > ap       # BOS scored a lot early
    assert p.project("Boston Celtics", "Nowhere Team", "2026-10-25") is None
    # results ON the projection date cannot move it
    later = FINALS + [_g("2026-10-25", "BOS", "NY", 70, 150)]
    assert ntp.Projector(later).project("BOS", "NY", "2026-10-25") == pytest.approx((hp, ap))


def test_pick_params_are_what_the_training_window_chose():
    finals = ntp.load_finals()
    if not any(g["season"] == ntp.CURRENT_SEASON - 1 for g in finals):
        pytest.skip("no 2025-26 finals in the committed data")
    best = ntp.select_params(finals)["best"]
    assert {k: best[k] for k in ntp.PICK_PARAMS} == ntp.PICK_PARAMS


def test_pace_rows_use_the_projection_not_115_2():
    p = ntp.Projector(FINALS)
    out = npa.build_rows([_state("BOSTON CELTICS", "NEW YORK KNICKS"),
                          _state("BOSTON CELTICS", "ATLANTIS", date="2026-10-26T00:00Z"),
                          _state("LA CLIPPERS", "GOLDEN STATE WARRIORS", status="Final")], p)
    assert out["unmatched"] == ["ATLANTIS @ BOSTON CELTICS"]      # skipped, not defaulted to 115.2
    (row,) = out["rows"]                                          # the final is skipped as before
    hp, ap = p.project("BOS", "NY", "2026-10-25")
    assert row["game_date_et"] == "2026-10-25"                    # 00:00Z is the evening before, ET
    assert row["home_pts_projected"] == round(hp, 1) and row["away_pts_projected"] == round(ap, 1)
    assert row["matchup"] == "NEW YORK KNICKS @ BOSTON CELTICS"   # same matchup string as before
    assert row["projection_source"] == "nba_team_projections"
    # downstream readers look for these keys and fall back to defaults; adding them would change them
    for k in ("pace", "projected_pace", "opp_drtg", "home_ortg", "away_ortg", "home_drtg", "away_drtg"):
        assert k not in row


def test_alts_use_each_teams_projection_and_the_home_over_stays_stopped():
    rows = nta.build_rows([
        {"matchup": "A @ B", "home_team": "BOSTON CELTICS", "away_team": "NEW YORK KNICKS",
         "home_pts_projected": 121.0, "away_pts_projected": 104.0, "projection_source": "nba_team_projections"},
        {"matchup": "C @ D", "home_team": "X", "away_team": "Y",           # an old flat file row
         "home_pts_projected": 115.2, "away_pts_projected": 115.2}])
    (r,) = rows
    lines = {(a["team"], a["offset_from_proj"]): a["line"] for a in r["team_alts"]}
    assert lines[("HOME", -5.5)] == 115.5 and lines[("AWAY", -5.5)] == 98.5
    bm = r["best_market"]
    assert bm["market"] == "HOME_TOTAL_OVER_115.5" and bm["p"] == 0.691     # rule unchanged
    cand = {"source": "nba_alts_" + bm["market"].lower(), "sport": "NBA", "market": bm["market"],
            "player_or_matchup": r["matchup"], "prob": bm["p"], "fair_american": bm["fair_odds"]}
    assert apt._is_dropped_market(cand)
    assert apt._block_dropped_markets([cand]) == []
    assert apt.NBA_DROPPED_MARKETS == ("HOME_TOTAL_OVER",)


def test_team_totals_use_the_projection_with_the_unchanged_picker():
    p = ntp.Projector(FINALS)
    out = ntt.build_rows([_state("Boston Celtics", "LA Clippers")], p)
    hp, ap = p.project("Boston Celtics", "LA Clippers", "2026-10-25")
    home = [r for r in out["rows"] if r["side"] == "home"][0]
    away = [r for r in out["rows"] if r["side"] == "away"][0]
    assert home["matchup"] == away["matchup"] == "LAC @ BOS"     # old 3-letter form, so grading matches
    assert home["projected_pts"] == round(hp, 1) and away["projected_pts"] == round(ap, 1)
    # the picker itself: proj 113.0 -> sigma 9.605, lines 110.5..116.5, under 116.5 has the highest p
    pk = ntt.pick_for(113.0)
    assert pk["sigma"] == pytest.approx(9.605)
    assert pk["best_market"]["market"] == "TEAM_PTS_UNDER_116.5"
    assert pk["best_market"]["p"] == round(ntt._norm_cdf((117.0 - 113.0) / 9.605), 3)


def _hashes(patterns):
    out = {}
    for pat in patterns:
        for f in glob.glob(os.path.join(DATA, pat)):
            with open(f, "rb") as fh:
                out[f] = hashlib.sha256(fh.read()).hexdigest()
    return out


def test_replay_reads_only_and_leaves_nfl_nhl_and_the_ledger_alone():
    pats = ["*nfl*", "*nhl*", "all_picks_ledger.json", "ledger_archive.json", "nba_team_total_props.json",
            "nba_team_alts_props.json", "nba_pace_adjusted.json"]
    before = _hashes(pats)
    d = rep.build()
    assert _hashes(pats) == before
    assert d["window"]["first"] > ntp.TRAIN_END
    assert d["stop"]["n"] == 0 and d["stop"]["units_model"] == 0.0
    for src in ("new", "old_replayed", "old_ledger"):
        assert d[src]["logged"]["real_price_n"] == 0
        assert d[src]["by_kind"]["alt_home_over"]["n"] == d[src]["stopped"]["n"]


def test_replay_kinds():
    assert rep.kind_of("HOME_TOTAL_OVER_113.7") == "alt_home_over"
    assert rep.kind_of("AWAY_TOTAL_OVER_99.1") == "alt_away_over"
    assert rep.kind_of("HOME_TOTAL_UNDER_120.7") == "alt_other"
    assert rep.kind_of("TEAM_PTS_UNDER_116.5") == "tt_under"
    assert rep.line_of("TEAM_PTS_UNDER_116.5") == 116.5
    assert rep.payout(True, -224) == pytest.approx(0.4464, abs=1e-4) and rep.payout(False, -224) == -1.0
