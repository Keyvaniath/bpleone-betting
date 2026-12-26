"""Skill-or-luck meter (2026-12-26). Run: python -m pytest python/tests -q"""
import json
import math

import skill_meter as sm


def _pick(sport, market, result, fair=-110, book=None, date="2026-12-01", prob=0.55, **kw):
    p = {"sport": sport, "market": market, "result": result, "settled": result in ("won", "lost", "push"),
         "fair_american": fair, "book_american": book, "date": date, "p_predicted": prob}
    p.update(kw)
    return p


def test_decimal_odds_and_bad_prices():
    assert sm.decimal_odds(-110) == 1 + 100 / 110
    assert sm.decimal_odds(150) == 2.5
    assert sm.decimal_odds(100) == 2.0
    for bad in (None, 0, 50, -50, "x"):
        assert sm.decimal_odds(bad) is None


def test_p_two_sided_and_inverse():
    assert abs(sm.p_two_sided(1.96) - 0.05) < 1e-3
    assert abs(sm.z_for_p(0.05) - 1.96) < 1e-2
    assert abs(sm.p_two_sided(sm.z_for_p(0.05 / 22)) - 0.05 / 22) < 1e-9


def test_holm_matches_textbook():
    adj = sm.holm([0.01, 0.04, 0.03, 0.5])
    assert [round(a, 4) for a in adj] == [0.04, 0.09, 0.09, 0.5]


def test_families():
    assert sm.family_nhl("HITS_OVER_1.5")[0] == "nhl_hits_over_1.5"
    assert sm.family_nhl("HOME_PLUS_1.5")[0] == "nhl_puck_plus"
    assert sm.family_nhl("AWAY_MINUS_1.5")[0] == "nhl_puck_minus"
    assert sm.family_nhl("P3_OVER_1.5")[0] == "nhl_p3_total"
    assert sm.family_nhl("ML_HOME")[0] == "nhl_moneyline"
    assert sm.family_nba("HOME_TOTAL_OVER_112.5")[0] == "nba_alt_home_total"
    assert sm.family_nba("TEAM_PTS_UNDER_110.5")[0] == "nba_team_total"
    assert sm.family_nba("PRA_UNDER_30.5")[0] == "nba_prop_pra"
    assert sm.family_nba("3PM_OVER_2.5")[0] == "nba_prop_3pm"
    assert sm.family_nba("TRIPLE_DOUBLE_YES")[0] == "nba_double_triple"


def test_units_use_book_price_when_known_and_voids_are_separate():
    picks = [_pick("NHL", "ML_HOME", "won", fair=-150, book=120),     # paid at +120 -> +1.2u
             _pick("NHL", "ML_HOME", "lost", fair=-150),               # model price -> -1u
             _pick("NHL", "ML_HOME", "won", fair=-150, voided=True),   # void: not in the record
             _pick("NHL", "ML_HOME", "pending", fair=-150),            # pending: not in the record
             _pick("NFL", "ML_HOME", "won", fair=-150)]                # other sport: ignored
    out = sm.build({"picks": picks, "generated_at": "2026-12-26T00:00:00"})
    nhl = out["desks"][0]
    assert nhl["sport"] == "NHL"
    o = nhl["overall"]
    assert (o["wins"], o["losses"], o["voids"], o["pending"]) == (1, 1, 1, 1)
    assert o["units"] == 0.2
    assert nhl["price_check"]["n_book"] == 1 and nhl["price_check"]["n_model"] == 1
    assert out["desks"][1]["overall"]["n"] == 0          # no NBA picks: empty, not an error


def test_z_is_zero_mean_under_a_fair_price():
    # even money, 10 won 10 lost: units 0, z 0
    picks = [_pick("NBA", "PRA_UNDER_30.5", "won" if i % 2 else "lost", fair=100, date="2026-12-%02d" % (1 + i % 9))
             for i in range(20)]
    out = sm.build({"picks": picks})
    row = out["desks"][1]["markets"][0]
    assert row["units"] == 0.0 and row["z"] == 0.0 and row["p"] == 1.0
    # variance of an even-money pick is 1, so sd = sqrt(20)
    assert row["sd_units"] == round(math.sqrt(20), 2)
    assert row["tested"] and row["verdict"]["code"] == "cant_tell"


def test_strong_leak_survives_holm_and_small_rows_are_not_tested():
    picks = [_pick("NBA", "HOME_TOTAL_OVER_112.5", "lost", fair=100, date="2026-11-%02d" % (1 + i % 28))
             for i in range(60)]
    picks += [_pick("NBA", "HOME_TOTAL_OVER_112.5", "won", fair=100, date="2026-11-03") for _ in range(20)]
    picks += [_pick("NBA", "TRIPLE_DOUBLE_YES", "won", fair=300) for _ in range(3)]
    out = sm.build({"picks": picks})
    rows = {r["key"]: r for r in out["desks"][1]["markets"]}
    assert out["n_market_rows_tested"] == 1
    assert rows["nba_alt_home_total"]["verdict"]["code"] == "leak"
    assert rows["nba_double_triple"]["verdict"]["code"] == "too_few"
    assert "p_holm" not in rows["nba_double_triple"]


def test_strong_winner_reads_as_skill():
    picks = [_pick("NHL", "HITS_OVER_1.5", "won", fair=100, date="2026-10-%02d" % (1 + i % 30)) for i in range(70)]
    picks += [_pick("NHL", "HITS_OVER_1.5", "lost", fair=100, date="2026-10-05") for _ in range(30)]
    out = sm.build({"picks": picks})
    row = out["desks"][0]["markets"][0]
    assert row["z"] == 4.0 and row["verdict"]["code"] == "skill"


def test_more_picks_needed_scales_with_square_of_z():
    # z = 1 on 100 picks -> z = 2 needs 400 picks, 300 more
    assert sm.more_picks_needed(100, 1.0, 2.0) == {"more": 300, "capped": False}
    assert sm.more_picks_needed(100, 2.5, 2.0)["more"] == 0
    assert sm.more_picks_needed(100, 0.0, 2.0)["capped"] is True
    assert sm.more_picks_needed(100, 0.1, 2.0)["capped"] is True      # 39,900 more > 20x
    assert sm.more_picks_needed(2000, -0.5, 2.0)["more"] == 30000     # rounded up to the hundred


def test_calibration_and_data_date():
    picks = [_pick("NHL", "BLOCKS_OVER_1.5", "won", prob=0.8, date="2026-12-20"),
             _pick("NHL", "BLOCKS_OVER_1.5", "lost", prob=0.6, date="2026-12-24")]
    out = sm.build({"picks": picks, "generated_at": "2026-12-26T01:02:03"})
    row = out["desks"][0]["markets"][0]
    assert row["avg_pred_pct"] == 70.0 and row["hit_pct"] == 50.0 and row["calibration_gap_pts"] == 20.0
    assert out["data_through"] == "2026-12-24"
    assert out["ledger_generated_at"] == "2026-12-26T01:02:03"


def test_deterministic(tmp_path):
    picks = [_pick("NBA", "STEALS_OVER_0.5", "won" if i % 3 else "lost", fair=-130,
                   date="2026-12-%02d" % (1 + i % 20)) for i in range(90)]
    a = json.dumps(sm.build({"picks": picks}), sort_keys=True)
    b = json.dumps(sm.build({"picks": picks}), sort_keys=True)
    assert a == b
    led = tmp_path / "l.json"
    led.write_text(json.dumps({"picks": picks}))
    out = tmp_path / "o.json"
    sm.main(["--ledger", str(led), "--out", str(out)])
    assert json.loads(out.read_text())["desks"][1]["overall"]["n"] == 90
