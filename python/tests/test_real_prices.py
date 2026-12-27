"""Real sportsbook prices on NHL/NBA picks (2026-12-26): exact matches only, never guessed,
graded at the real price, NFL untouched. Run: python -m pytest python/tests -q"""
import copy
import datetime as dt

import pytest

import all_picks_tracker as t
import real_prices as R

NOW = dt.datetime(2026, 12, 26, 23, 30, tzinfo=dt.timezone.utc)


def _snap(**over):
    nhl = {"sport": "NHL", "event_id": "401893004", "matchup": "NYI @ BOS", "away": "NYI", "home": "BOS",
           "commence_time": "2026-12-27T00:00Z", "status": "pre", "provider": "DraftKings",
           "market": {"ml_home": -130, "ml_away": 110, "placeholder_ml": False, "total": 6.5,
                      "over_price": -102, "under_price": -118, "spread": -1.5, "spread_home_line": -1.5,
                      "spread_home_price": 185, "spread_away_line": 1.5, "spread_away_price": -225,
                      "book": "draftkings"}}
    nba = {"sport": "NBA", "event_id": "401910190", "matchup": "TOR @ ORL", "away": "TOR", "home": "ORL",
           "commence_time": "2026-12-27T00:00Z", "status": "pre", "provider": "DraftKings",
           "market": {"ml_home": -178, "ml_away": 150, "total": 215.5, "over_price": -113, "under_price": -107,
                      "spread": -4.5, "spread_home_line": -4.5, "spread_home_price": -104,
                      "spread_away_line": 4.5, "spread_away_price": -116, "book": "draftkings"}}
    nfl = {"sport": "NFL", "event_id": "401772900", "matchup": "BUF @ NYJ", "away": "BUF", "home": "NYJ",
           "commence_time": "2026-12-27T18:00Z", "status": "pre", "provider": "DraftKings",
           "market": {"ml_home": 250, "ml_away": -310, "total": 41.5, "over_price": -110, "under_price": -110,
                      "spread": 7.5, "spread_home_line": 7.5, "spread_home_price": -110,
                      "spread_away_line": -7.5, "spread_away_price": -110, "book": "draftkings"}}
    s = {"generated_at": "2026-12-26T23:17:52", "games": [nhl, nba, nfl]}
    s.update(over)
    return s


STATES = {"NHL": {"games": [{"id": "401893004", "date": "2026-12-27T00:00Z", "away_team": "New York Islanders",
                             "home_team": "Boston Bruins"}]},
          "NBA": {"games": [{"id": "401910190", "date": "2026-12-27T00:00Z", "away_team": "Toronto Raptors",
                             "home_team": "Orlando Magic"}]}}


def _pick(market, sport="NHL", mu="New York Islanders @ Boston Bruins", **kw):
    p = {"source": "x", "sport": sport, "player_or_matchup": mu, "matchup": mu, "market": market,
         "prob": 0.724, "p_predicted": 0.724, "fair_american": -262, "game_date": "2026-12-26"}
    p.update(kw)
    return p


def test_parse_market_only_free_feed_markets():
    assert R.parse_market("AWAY_PLUS_1.5") == ("spread", "away", 1.5)
    assert R.parse_market("HOME_MINUS_1.5") == ("spread", "home", -1.5)
    assert R.parse_market("ML_HOME") == ("ml", "home", None)
    assert R.parse_market("OVER_6.5") == ("total", "over", 6.5)
    for m in ("HITS_OVER_1.5", "P3_OVER_1.5", "TEAM_PTS_UNDER_116.5", "HOME_TOTAL_OVER_109.7",
              "PRA_UNDER_31.5", "3PM_UNDER_2.5", "ANYTIME_GOAL_NO", "BLOCKS_OVER_1.5"):
        assert R.parse_market(m) is None, m


def test_puck_line_exact_side_is_priced_from_full_names():
    p = _pick("AWAY_PLUS_1.5")
    c = R.attach_intake_prices([p], _snap(), STATES, NOW)
    assert c == {"priced": 1}
    assert p["book_american"] == -225 and p["book_line"] == 1.5 and p["book_status"] == "priced"
    assert p["book_source"].startswith("DraftKings")
    assert p["book_captured_at"] == "2026-12-26T23:17:52Z"
    assert p["book_event_id"] == "401893004"
    assert p["quote"]["provenance"] == "book_snapshot"
    # 0.724 at -225 (decimal 1.4444): EV = 0.724*1.4444 - 1
    assert p["book_ev_pct"] == pytest.approx(100 * (0.724 * (1 + 100 / 225) - 1), abs=0.01)


def test_side_dk_did_not_post_is_left_empty():
    p = _pick("HOME_PLUS_1.5")       # BOS is -1.5 at DK: +1.5 on BOS was never offered
    R.attach_intake_prices([p], _snap(), STATES, NOW)
    assert p.get("book_american") is None and p["book_status"] == "line_mismatch"


def test_total_line_mismatch_left_empty_and_exact_total_priced():
    a, b = _pick("OVER_5.5"), _pick("UNDER_6.5")
    R.attach_intake_prices([a, b], _snap(), STATES, NOW)
    assert a.get("book_american") is None and a["book_status"] == "line_mismatch"
    assert b["book_american"] == -118 and b["book_line"] == 6.5


def test_props_and_team_totals_get_model_price_only_status():
    ps = [_pick("HITS_OVER_1.5", mu="Brady Tkachuk"), _pick("P3_OVER_1.5"),
          _pick("TEAM_PTS_UNDER_116.5", sport="NBA", mu="Toronto Raptors @ Orlando Magic")]
    R.attach_intake_prices(ps, _snap(), STATES, NOW)
    for p in ps:
        assert p.get("book_american") is None and p["book_status"] == "no_free_feed"


def test_nba_spread_by_abbreviation_and_wrong_date_not_matched():
    p = _pick("HOME_MINUS_4.5", sport="NBA", mu="TOR @ ORL")
    q = _pick("HOME_MINUS_4.5", sport="NBA", mu="TOR @ ORL", game_date="2026-12-28")
    R.attach_intake_prices([p, q], _snap(), STATES, NOW)
    assert p["book_american"] == -104
    assert q.get("book_american") is None and q["book_status"] == "game_not_found"


def test_stale_or_started_snapshot_is_not_used():
    p = _pick("AWAY_PLUS_1.5")
    R.attach_intake_prices([p], _snap(generated_at="2026-12-26T18:00:00"), STATES, NOW)
    assert p.get("book_american") is None and p["book_status"] == "stale_snapshot"
    s = _snap()
    s["games"][0]["status"] = "in"
    q = _pick("AWAY_PLUS_1.5")
    R.attach_intake_prices([q], s, STATES, NOW)
    assert q.get("book_american") is None and q["book_status"] == "game_started"


def test_existing_book_price_is_never_overwritten():
    p = _pick("ML_AWAY", book_american=150)
    R.attach_intake_prices([p], _snap(), STATES, NOW)
    assert p["book_american"] == 150 and "book_status" not in p


def test_nfl_picks_are_untouched():
    nfl = [_pick("AWAY_MINUS_7.5", sport="NFL", mu="BUF @ NYJ"), _pick("ML_AWAY", sport="NFL", mu="BUF @ NYJ"),
           _pick("OVER_41.5", sport="NFL", mu="BUF @ NYJ")]
    before = copy.deepcopy(nfl)
    R.attach_intake_prices(nfl, _snap(), STATES, NOW)
    assert nfl == before
    hist = copy.deepcopy(nfl)
    for h in hist:
        h.update(book_event_id="401772900", book_kind="ml", book_selection="away", book_american=-310)
    snap_h = copy.deepcopy(hist)
    R.attach_close_prices(hist, {"NFL": {"401772900": {"commence": "2026-12-26T18:00Z",
                                                        "close": {"ml_away": -400, "at": "x"}}}}, NOW)
    assert hist == snap_h


def test_priced_pick_gets_class_a_provenance_and_is_graded_at_book():
    p = _pick("AWAY_PLUS_1.5")
    R.attach_intake_prices([p], _snap(), STATES, NOW)
    prov = t._price_provenance(p, at_intake=True)
    assert prov["class"] == "A" and prov["kind"] == "book_snapshot"
    assert t._price_american(p) == -225          # graded at the book price, not the model's -262
    unpriced = _pick("HITS_OVER_1.5", mu="Someone")
    R.attach_intake_prices([unpriced], _snap(), STATES, NOW)
    assert t._price_provenance(unpriced, at_intake=True)["class"] == "C"
    assert t._price_american(unpriced) == -262


def test_close_price_and_clv():
    p = _pick("AWAY_PLUS_1.5")
    R.attach_intake_prices([p], _snap(), STATES, NOW)
    lines = {"NHL": {"401893004": {"commence": "2026-12-27T00:00Z",
                                   "close": {"spread_away_line": 1.5, "spread_away_price": -250,
                                             "at": "2026-12-26T23:55:00"}}}}
    assert R.attach_close_prices([p], lines, NOW) == 0          # not started yet
    later = NOW + dt.timedelta(hours=2)
    assert R.attach_close_prices([p], lines, later) == 1
    assert p["book_close_american"] == -250 and p["book_close_status"] == "closed"
    assert p["book_clv_pp"] == pytest.approx(100 * (250 / 350 - 225 / 325), abs=0.01)   # beat the close
    assert R.attach_close_prices([p], lines, later) == 0         # written once


def test_close_line_moved_records_no_price():
    p = _pick("OVER_6.5")
    R.attach_intake_prices([p], _snap(), STATES, NOW)
    lines = {"NHL": {"401893004": {"commence": "2026-12-27T00:00Z",
                                   "close": {"total": 5.5, "over_price": -130, "at": "2026-12-26T23:58:00"}}}}
    R.attach_close_prices([p], lines, NOW + dt.timedelta(hours=1))
    assert p["book_close_status"] == "line_moved" and p.get("book_close_american") is None
    assert p["book_close_line"] == 5.5


def test_report_coverage_and_cards():
    a = _pick("AWAY_PLUS_1.5")
    R.attach_intake_prices([a], _snap(), STATES, NOW)
    b = _pick("HITS_OVER_1.5", mu="Someone")
    R.attach_intake_prices([b], _snap(), STATES, NOW)
    for p in (a, b):
        p["date"] = p.pop("game_date")
    led = {"picks": [a, b, _pick("ML_AWAY", sport="NFL", date="2026-12-26")]}
    rep = R.build_report(led, NOW)
    fam = {(c["sport"], c["family"]): c for c in rep["coverage"]}
    assert fam[("NHL", "Puck line")]["n_book"] == 1 and fam[("NHL", "Puck line")]["free_feed"]
    assert fam[("NHL", "Prop: hits")]["n_book"] == 0 and not fam[("NHL", "Prop: hits")]["free_feed"]
    assert all(c["sport"] in ("NHL", "NBA") for c in rep["coverage"])
    assert len(rep["cards"]) == 2 and rep["cards"][0]["book_american"] == -225


def test_card_uses_provenance_for_board_moneylines():
    p = _pick("ML_AWAY", book_american=150, date="2026-12-26",
              price_provenance={"class": "A", "book": "draftkings", "observed_at": "2026-12-26T22:01:32"})
    r = R.card_row(p)
    assert r["book_source"] == R.BOOK_SOURCE and r["book_captured_at"] == "2026-12-26T22:01:32Z"
