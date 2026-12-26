"""2026-12-26 audit: calibration / learning families never span sports.

NHL hits pooled into the MLB family mlb_hit_1.5_over (778 of its 844 settled picks were NHL), blocks_over mixed NBA
and NHL, home_total_over / 3pm_under mixed NBA and WNBA. NHL / NBA / WNBA families now carry the sport; MLB keeps its
mlb_* keys (MLB-only); NFL's families are unchanged, and the moneyline pools NFL shares stay as they were."""
import json
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))

import all_picks_tracker as T  # noqa: E402
import market_taxonomy as MT  # noqa: E402
import prob_calibration as pc  # noqa: E402
import recalibration as rc  # noqa: E402

NFL_MARKETS = ["PASS_YDS_OVER_250.5", "rush_yds_over_60.5", "REC_YDS_UNDER_45.5", "ANYTIME_TD_YES", "ML_HOME",
               "ML_AWAY", "over_45.5", "under_41.5", "HOME_MINUS_3.5", "receptions_over_4.5", "pass_td_over_1.5",
               "TEAM_TOTAL_OVER_24.5", "hits_over_1.5", "blocks_over_1.5"]


def test_sport_family_names():
    assert T._canon_family("HITS_OVER_1.5", "NHL") == "nhl_hits_1.5_over"
    assert T._canon_family("HITS_OVER_2.5", "NHL") == "nhl_hits_2.5_over"
    assert T._canon_family("BLOCKS_OVER_1.5", "NHL") == "nhl_blocks_over"
    assert T._canon_family("BLOCKS_OVER_0.5", "NBA") == "nba_blocks_over"
    assert T._canon_family("HOME_TOTAL_OVER_77.7", "WNBA") == "wnba_home_total_over"
    assert T._market_family("HITS_OVER_1.5", "NHL") == "nhl_hits_over"
    assert T._canon_family("1_plus_hr", "MLB") == T._canon_family("to_hit_hr_yes", "MLB") == "mlb_hr_0.5_over"
    assert T._canon_family("pp_batter_hits_over_1.5", "MLB-PP") == "mlb_hit_1.5_over"
    # moneylines stay one pool (NFL shares it)
    for sp in ("NHL", "NBA", "WNBA", "NFL", "MLB", None):
        assert T._canon_family("ML_HOME", sp) == "ml_home" and T._market_family("ML_AWAY", sp) == "ml_away"


def test_nfl_and_sport_blind_keys_unchanged():
    for m in NFL_MARKETS:
        for fn in (T._canon_family, T._market_family, pc.canon_market_family, pc.market_family):
            assert fn(m, "NFL") == fn(m) == fn(m, None), (fn.__name__, m)
    assert MT.sport_family("pass_yds_over", "NFL") == "pass_yds_over"
    assert MT.sport_family("nhl_hits_over", "NHL") == "nhl_hits_over"            # idempotent


def test_tracker_and_prob_calibration_agree():
    for m, sp in (("HITS_OVER_1.5", "NHL"), ("BLOCKS_OVER_1.5", "NBA"), ("3PM_UNDER_2.5", "WNBA"),
                  ("to_record_hit_yes", "MLB"), ("PASS_YDS_OVER_250.5", "NFL"), ("P3_OVER_1.5", "NHL")):
        assert T._canon_family(m, sp) == pc.canon_market_family(m, sp)
        assert T._market_family(m, sp) == pc.market_family(m, sp)


def _pick(sport, market, p, won, n):
    return [{"pick_id": f"{sport}{market}{i}", "sport": sport, "market": market, "p_predicted": p,
             "settled": True, "result": "won" if i < won else "lost", "payout_units": 0.5 if i < won else -1.0}
            for i in range(n)]


def test_recalibration_fits_each_sport_separately(monkeypatch):
    picks = (_pick("NHL", "HITS_OVER_1.5", 0.70, 70, 100) + _pick("MLB", "pp_batter_hits_over_1.5", 0.70, 20, 60)
             + _pick("NFL", "PASS_YDS_OVER_250.5", 0.70, 30, 50))
    doc = {"picks": picks}
    monkeypatch.setattr(rc, "_load_ledger", lambda: doc)
    rc.reset_caches()
    try:
        maps = rc._maps()
        assert maps["nhl_hits_1.5_over"]["n"] == 100 and maps["mlb_hit_1.5_over"]["n"] == 60
        assert rc.recalibrate(0.7, "HITS_OVER_1.5", "NHL") > 0.65 > 0.45 > rc.recalibrate(0.7, "pp_batter_hits_over_1.5", "MLB")
        nfl = rc.recalibrate(0.7, "PASS_YDS_OVER_250.5", "NFL")
        assert nfl == rc.recalibrate(0.7, "PASS_YDS_OVER_250.5")             # NFL lookups need no sport
        # NFL's fit does not depend on the other sports' rows
        monkeypatch.setattr(rc, "_load_ledger", lambda: {"picks": [p for p in picks if p["sport"] == "NFL"]})
        rc.reset_caches()
        assert rc.recalibrate(0.7, "PASS_YDS_OVER_250.5", "NFL") == nfl
    finally:
        rc.reset_caches()


LEDGER = os.path.join(HERE, "..", "..", "data", "all_picks_ledger.json")


@pytest.mark.skipif(not os.path.exists(LEDGER), reason="no ledger")
def test_real_ledger_nfl_identical_and_mlb_families_mlb_only():
    with open(LEDGER) as f:
        picks = json.load(f).get("picks") or []
    seen_mlb = {}
    for p in picks:
        sp, m = str(p.get("sport") or "").upper(), p.get("market")
        if sp == "NFL":
            assert T._canon_family(m, sp) == T._canon_family(m) and T._market_family(m, sp) == T._market_family(m)
        fam = T._canon_family(m, p.get("sport"))
        if fam and fam.startswith("mlb_"):
            seen_mlb.setdefault(fam, set()).add(sp)
        if sp in ("NHL", "NBA", "WNBA") and fam not in ("ml_home", "ml_away"):
            assert fam.startswith(sp.lower() + "_"), (sp, m, fam)
    assert all(s <= {"MLB", "MLB-PP"} for s in seen_mlb.values()), seen_mlb


# --- Rollout: saved state still on the pre-split names ------------------------------------------------------------
# The boards run before the tracker / self_learn_weights rebuild their files, so right after the merge the saved
# ledger stats and learned weights still use the old sport-blind names. Until they are rebuilt, lookups fall back to
# the old name, so the proven-negative / overconfident filters never switch off for a run.

def test_legacy_family_keys():
    assert MT.legacy_family_keys("nhl_hits_1.5_over")[0] == "mlb_hit_1.5_over"
    assert "hits_over" in MT.legacy_family_keys("nhl_hits_over")
    assert "reb_over" in MT.legacy_family_keys("nba_reb_over")
    assert "blocks_over" in MT.legacy_family_keys("nhl_blocks_over")
    assert MT.legacy_family_keys("pass_yds_over") == [] and MT.legacy_family_keys("mlb_hit_1.5_over") == []


def test_resolve_family_only_while_stale():
    old = {"reb_over", "mlb_hit_1.5_over", "pass_yds_over"}
    assert MT.resolve_family("nba_reb_over", old) == "reb_over"
    assert MT.resolve_family("nhl_hits_1.5_over", old) == "mlb_hit_1.5_over"
    assert MT.resolve_family("pass_yds_over", old) == "pass_yds_over"
    # rebuilt table: per-sport keys present -> never fall back (mlb_hit_1.5_over is MLB's own family by then)
    new = {"nba_reb_over", "nhl_hits_1.5_over", "mlb_hit_1.5_over"}
    assert MT.resolve_family("nhl_hits_1.5_over", new) == "nhl_hits_1.5_over"
    assert MT.resolve_family("nhl_blocks_over", new) == "nhl_blocks_over"        # missing, but no fallback
    assert MT.resolve_family("nhl_hits_2.5_over", new | {"mlb_hit_2.5_over"}) == "nhl_hits_2.5_over"


def _ledger_with(block):
    return {"by_market_family": block, "by_canonical": {}, "picks": []}


def test_filters_survive_stale_ledger(monkeypatch):
    stale = _ledger_with({"reb_over": {"wins": 300, "losses": 500, "net_units": -150.0},
                          "pass_yds_over": {"wins": 50, "losses": 50, "net_units": 1.0}})
    monkeypatch.setattr(pc, "_load_ledger", lambda: stale)
    pc.reset_caches()
    try:
        assert pc.is_proven_negative("REB_OVER_8.5", "NBA")          # old name still catches it
        assert not pc.is_proven_negative("PASS_YDS_OVER_250.5", "NFL")
        rebuilt = _ledger_with({"nba_reb_over": {"wins": 300, "losses": 500, "net_units": -150.0},
                                "reb_over": {"wins": 500, "losses": 300, "net_units": 150.0}})
        monkeypatch.setattr(pc, "_load_ledger", lambda: rebuilt)
        pc.reset_caches()
        assert pc.is_proven_negative("REB_OVER_8.5", "NBA")          # per-sport key used once rebuilt
    finally:
        pc.reset_caches()
