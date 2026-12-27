"""'Where it wins and loses' page (2026-12-27). Run: python -m pytest python/tests -q"""
import json
import os

import pytest

import wins_losses as wl


def _pick(market, result="won", price=-200, sport="NBA", date="2026-12-01", pom="AAA @ BBB",
          p=0.6667, book=None, **kw):
    d = {"sport": sport, "market": market, "player_or_matchup": pom, "date": date, "settled": result != "pending",
         "result": result, "fair_american": price, "p_predicted": p,
         "payout_units": (100 / -price if price < 0 else price / 100) if result == "won" else (-1.0 if result == "lost" else 0.0)}
    if book is not None:
        d["book_american"] = book
    d.update(kw)
    return d


# ---------------------------------------------------------------- field parsing
def test_venue_from_market_and_team_total_only():
    assert wl.venue_of({"market": "ML_HOME"}) == "home"
    assert wl.venue_of({"market": "ML_AWAY"}) == "away"
    assert wl.venue_of({"market": "AWAY_PLUS_1.5"}) == "away"
    assert wl.venue_of({"market": "HOME_MINUS_1.5"}) == "home"
    assert wl.venue_of({"market": "HOME_TOTAL_OVER_109.7"}) == "home"
    assert wl.venue_of({"market": "TEAM_PTS_UNDER_118.5", "player_or_matchup": "IND (IND @ MIL)"}) == "away"
    assert wl.venue_of({"market": "TEAM_PTS_UNDER_118.5", "player_or_matchup": "MIL (IND @ MIL)"}) == "home"
    # no team side in the pick: not guessed
    assert wl.venue_of({"market": "TEAM_PTS_UNDER_118.5", "player_or_matchup": "IND vs MIL"}) is None
    assert wl.venue_of({"market": "PRA_UNDER_32.5", "player_or_matchup": "joel embiid", "matchup": "CLE @ PHI"}) is None
    assert wl.venue_of({"market": "P3_OVER_1.5", "player_or_matchup": "NYI @ NYR"}) is None


def test_favorite_and_price_buckets_by_graded_price():
    assert wl.fav_of(-110) == "fav" and wl.fav_of(-101) == "fav"
    assert wl.fav_of(100) == "dog" and wl.fav_of(-100) == "dog" and wl.fav_of(158) == "dog"
    assert wl.fav_of(None) is None
    assert [wl.bucket_of(a) for a in (-951, -300, -299, -225, -224, -175, -174, -130, -129, -101, 100, 250)] == \
        ["le300", "le300", "p225", "p225", "p175", "p175", "p130", "p130", "p101", "p101", "plus", "plus"]


def test_graded_price_prefers_the_real_book_line():
    c = wl.collect([_pick("ML_HOME", price=-150, book=120, result="won", payout_units=1.2)], "NBA")
    r = c["rows"][0]
    assert r["book"] and r["fav"] == "dog" and r["bucket"] == "plus" and r["units"] == 1.2


def test_counts_match_the_record_line_rules():
    picks = [_pick("PRA_UNDER_30.5"), _pick("PRA_UNDER_30.5", "lost"),
             _pick("PRA_UNDER_30.5", voided=True), _pick("PRA_UNDER_30.5", "pending"),
             _pick("PRA_UNDER_30.5", "push"), _pick("ML_HOME", sport="NHL")]
    arch = [{"sport": "NBA", "market": "REB_UNDER_8.0", "result": "won", "fair_american": -150,
             "payout_units": 0.6667, "date": "2026-06-03", "player_or_matchup": "x"}]
    c = wl.collect(picks, "NBA", arch)
    assert len(c["rows"]) == 3   # 2 working + 1 archived (archive counts as settled)
    assert c["left"]["void"] == 1 and c["left"]["pending"] == 1 and c["left"]["push"] == 1
    assert c["first"] == "2026-06-03" and c["latest"] == "2026-12-01"


# ---------------------------------------------------------------- statistics
def test_holm_matches_hand_example():
    assert wl.holm([0.01, 0.04, 0.03]) == pytest.approx([0.03, 0.06, 0.06])


def test_luck_test_keeps_the_weaker_of_independent_and_by_day():
    # 40 picks on ONE night, all lost at -200: by-day sd is huge, so the weaker z is kept
    rows = wl.collect([_pick("PRA_UNDER_30.5", "lost", date="2026-12-01") for _ in range(40)], "NBA")["rows"]
    s = wl.stats(rows)
    assert abs(s["z"]) <= abs(s["z_independent"]) and abs(s["z"]) <= abs(s["z_by_day"])
    assert s["z"] == s["z_by_day"]


def test_fair_price_record_is_not_flagged():
    # wins exactly at the implied rate (2 of 3 at -200) => ~0 units, could be luck
    picks = []
    for i in range(60):
        picks.append(_pick("PRA_UNDER_30.5", "lost" if i % 3 == 0 else "won", date="2026-11-%02d" % (1 + i % 28)))
    out = wl.build({"picks": picks})
    nba = [d for d in out["desks"] if d["sport"] == "NBA"][0]
    pra = nba["dimensions"][0]["rows"][0]
    assert abs(pra["units"]) < 1e-6 and pra["verdict"] == "luck"
    assert "could be luck" in pra["sentence"]


def _leaky_ledger():
    picks = []
    # a clear leak: alt home-total overs at -224 that hit only 45% over 400 picks, spread over 80 nights
    for i in range(400):
        picks.append(_pick("HOME_TOTAL_OVER_109.7", "won" if i % 20 < 9 else "lost", price=-224, p=0.691,
                           date="2026-%02d-%02d" % (10 + (i // 28) % 3, 1 + i % 28), pom="AAA @ BBB"))
    # fair props (no story)
    for i in range(300):
        picks.append(_pick("PRA_UNDER_30.5", "lost" if i % 3 == 0 else "won", date="2026-11-%02d" % (1 + i % 28)))
    # too small to judge
    for i in range(12):
        picks.append(_pick("ML_AWAY", "won", price=-150, p=0.6, date="2026-11-%02d" % (1 + i)))
    return {"picks": picks, "generated_at": "2026-12-27T04:00:00"}


def test_real_leak_survives_holm_and_leads_the_page():
    out = wl.build(_leaky_ledger())
    assert out["n_splits_tested"] > 1
    assert out["n_splits_survive"] >= 1
    top = out["highlights"]["leaks"][0]
    assert top["verdict"] == "real_leak"
    assert top["sentence"].startswith("NBA alt home-team total overs have lost ")
    assert "over 400 picks" in top["sentence"] and "clearest one on the site" in top["sentence"]
    # the home-team split is that same story (all its losses come from it): not listed twice
    ids = [h["id"] for h in out["highlights"]["leaks"]]
    assert "nba:venue:home" not in ids and "nba:side:over" not in ids


def test_small_split_says_too_few_and_is_not_tested():
    out = wl.build(_leaky_ledger())
    nba = [d for d in out["desks"] if d["sport"] == "NBA"][0]
    ml = [r for r in nba["dimensions"][0]["rows"] if r["key"] == "nba_moneyline"][0]
    assert ml["n"] == 12 and ml["verdict"] == "too_few" and not ml["tested"] and "p_holm" not in ml
    assert "too few picks to tell" in ml["sentence"]


def test_player_props_are_left_out_of_home_away():
    out = wl.build(_leaky_ledger())
    nba = [d for d in out["desks"] if d["sport"] == "NBA"][0]
    venue = [d for d in nba["dimensions"] if d["key"] == "venue"][0]
    assert venue["n_na"] == 300   # the PRA props
    assert sum(r["n"] for r in venue["rows"]) == 412


def test_cross_cells_skip_the_whole_bet_type_and_tiny_cells():
    out = wl.build(_leaky_ledger())
    nba = [d for d in out["desks"] if d["sport"] == "NBA"][0]
    for x in nba["crosses"]:
        for g in x["groups"]:
            for r in g["rows"]:
                assert wl.CROSS_MIN_N <= r["n"] < wl.WHOLE_DESK_SHARE * g["n_family"]


def test_output_is_json_and_has_no_internal_sets():
    out = wl.build(_leaky_ledger())
    s = json.dumps(out)
    assert "_ids" not in s
    nba = [d for d in out["desks"] if d["sport"] == "NBA"][0]
    nhl = [d for d in out["desks"] if d["sport"] == "NHL"][0]
    assert nba["scope"]["data_through"] == "2026-12-28" and nhl["scope"]["data_through"] is None


def test_family_keys_agree_with_skill_meter_when_present():
    sm = pytest.importorskip("skill_meter")
    for mk in ("HITS_OVER_1.5", "BLOCKS_OVER_1.5", "P3_OVER_1.5", "AWAY_PLUS_1.5", "HOME_MINUS_1.5", "ML_HOME"):
        assert wl.family_nhl(mk) == sm.family_nhl(mk)
    for mk in ("TEAM_PTS_UNDER_118.5", "HOME_TOTAL_OVER_109.7", "PRA_UNDER_32.5", "DOUBLE_DOUBLE_YES", "ML_AWAY"):
        assert wl.family_nba(mk) == sm.family_nba(mk)


def test_runs_on_the_real_ledger_if_present():
    here = os.path.dirname(os.path.abspath(__file__))
    led = os.path.join(here, "..", "..", "data", "all_picks_ledger.json")
    if not os.path.exists(led):
        pytest.skip("no ledger")
    with open(led, encoding="utf-8") as f:
        ledger = json.load(f)
    arch_p = os.path.join(here, "..", "..", "data", "ledger_archive.json")
    arch = json.load(open(arch_p, encoding="utf-8")) if os.path.exists(arch_p) else None
    out = wl.build(ledger, arch)
    by_sport = ledger.get("by_sport") or {}
    for d in out["desks"]:
        bs = by_sport.get(d["sport"])
        if bs:   # same picks as the site's record line
            assert d["overall"]["wins"] == bs["wins"] and d["overall"]["losses"] == bs["losses"]
            assert d["scope"]["void"] == bs["void"] and d["scope"]["pending"] == bs["pending"]
            assert abs(d["overall"]["units"] - bs["net_units"]) < 0.5
        for h in out["highlights"]["leaks"] + out["highlights"]["best"]:
            assert h["sentence"].count(".") >= 1 and "n" in h
