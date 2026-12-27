"""'Tonight in a minute' page (2026-12-27). Run: python -m pytest python/tests -q"""
import datetime as dt
import json
import os

import tonight_minute as tm

NOW = dt.datetime(2026, 12, 27, 6, 10, tzinfo=dt.timezone.utc)


def _game(sport="NHL", away="PHI", home="CHI", start="2026-12-27T20:00Z", date="2026-12-27",
          p_home=0.39, nv_home=0.417, ml_home=130, ml_away=-155, pick=None, verdict="UNPROVEN", odds=True, **kw):
    g = {"id": "1", "sport": sport, "date": date, "start": start, "away": away, "home": home,
         "matchup": "%s @ %s" % (away, home), "model": {"p_home": p_home, "p_away": round(1 - p_home, 4)},
         "market": {"p_home_no_vig": nv_home, "p_away_no_vig": round(1 - nv_home, 4)},
         "desk_verdict": verdict, "pick": pick, "grade": kw.pop("grade", "C"),
         "odds": {"book": "DraftKings", "ml_home": ml_home, "ml_away": ml_away, "total": 5.5, "over_price": -130,
                  "under_price": 110, "spread_home": 1.5, "spread_home_line": 1.5, "spread_home_price": -205,
                  "spread_away_line": -1.5, "spread_away_price": 170, "observed_at": "2026-12-27T06:06:35"} if odds else {},
         "lineup": {"away": {"text": "G J. Woll (expected)"}, "home": {"text": "G S. Knight (expected)"}, "kind": "goalies"}}
    g.update(kw)
    return g


def _wl():
    def row(rid, verdict, n=90, nb=90, units=-0.2):
        return {"id": rid, "label": "Moneyline", "verdict": verdict, "n": n, "wins": 56, "losses": 34, "units": units,
                "roi_pct": -0.2, "hit_pct_pred_rows": 62.2, "avg_pred_pct": 58.8, "calibration_gap_pts": 3.4,
                "n_book_priced": nb, "sentence": "NHL moneyline picks have lost 0.2 units over 90 picks — could be luck."}
    return {"data_through": "2026-12-26", "desks": [
        {"sport": "NHL", "dimensions": [{"key": "market", "rows": [row("nhl:market:nhl_moneyline", "luck")]}]},
        {"sport": "NBA", "dimensions": [{"key": "market", "rows": [row("nba:market:nba_moneyline", "too_few", n=12, nb=3)]}]},
    ]}


def _board(games, nfl=None):
    return {"date_et": "2026-12-27", "generated_at": "2026-12-27T06:07:09", "odds_observed_at": "2026-12-27T06:06:35",
            "games": games, "results": {"by_sport": {"NFL": nfl or {"wins": 31, "losses": 33, "net_units": -6.923,
                                                                     "roi_pct": -10.8, "n_settled": 65, "n_pending": 18}}}}


# ---------------------------------------------------------------- time
def test_start_times_convert_utc_to_pacific():
    assert tm.pt_time("2026-12-27T20:00Z") == "12:00 PM PT"
    assert tm.pt_time("2026-12-28T02:00Z") == "6:00 PM PT"         # 9 PM ET the same Eastern day
    assert tm.pt_time("2026-12-27T18:00:00Z") == "10:00 AM PT"
    assert tm.pt_time("2027-07-04T23:05Z") == "4:05 PM PT"          # daylight time: UTC-7
    assert tm.pt_time("2026-12-27T08:30:00") == "12:30 AM PT"       # naive stamps are UTC
    assert tm.pt_time(None) is None


def test_today_is_the_eastern_date_and_late_games_stay_on_it():
    late = _game(sport="NBA", away="PHI", home="LAC", start="2026-12-28T02:00Z", date="2026-12-27")
    out = tm.build(_board([late]), _wl(), now=NOW)
    assert out["day_et"] == "2026-12-27" and out["day_label"] == "Sunday, Dec 27"
    assert [c["matchup"] for c in out["cards"]] == ["PHI @ LAC"]
    assert out["cards"][0]["start_pt"] == "6:00 PM PT"


def test_a_sport_with_no_game_today_says_so_and_names_its_next_date():
    tomorrow = _game(sport="NFL", away="LAR", home="ATL", date="2026-12-28", start="2026-12-29T01:15Z")
    out = tm.build(_board([_game(), tomorrow]), _wl(), now=NOW)
    by = {s["sport"]: s for s in out["sports"]}
    assert by["NHL"]["n"] == 1 and by["NHL"]["note"] is None
    assert by["NBA"]["n"] == 0 and by["NBA"]["note"] == "No NBA games on Sunday, Dec 27 (US Eastern date)."
    assert by["NFL"]["note"].endswith("next listed: Monday, Dec 28.")
    assert [c["sport"] for c in out["cards"]] == ["NHL"]


# ---------------------------------------------------------------- the one sentence
def test_diff_sentence_names_the_side_the_model_rates_higher_and_adds_up():
    s = tm.diff_sentence(_game(p_home=0.3892, nv_home=0.417))
    assert s == ("The model gives PHI 61% to win; DraftKings' −155 works out to 58% without the book's margin, "
                 "so the model is 3 points higher on PHI.")
    s = tm.diff_sentence(_game(p_home=0.60, nv_home=0.52, ml_home=-115, ml_away=-105))
    assert "CHI 60%" in s and "−115" in s and "52%" in s and "8 points higher on CHI" in s


def test_diff_sentence_when_they_agree_or_no_line_is_stored():
    assert tm.diff_sentence(_game(p_home=0.39, nv_home=0.392)) == \
        "The model and DraftKings are within a point of each other: about 61% for PHI to win."
    s = tm.diff_sentence(_game(odds=False))
    assert s.startswith("No real line stored for this game") and "PHI at 61%" in s
    c = tm.build(_board([_game(odds=False)]), _wl(), now=NOW)["cards"][0]
    assert c["line"] is None and c["line_note"] == "No real line stored" and c["market"] is None


def test_no_card_wording_calls_a_game_a_bet_or_sizes_a_stake():
    desk_pick = {"kind": "desk", "team": "PIT", "market": "ML_HOME", "book_american": 130, "grade": "B"}
    lean = {"kind": "lean", "team": "PHI", "market": "ML_AWAY", "book_american": -155}
    games = [_game(sport="NFL", away="CAR", home="PIT", pick=desk_pick, grade="B", p_home=0.46, nv_home=0.42),
             _game(pick=lean), _game(sport="NBA", away="OKC", home="HOU", verdict="NO EDGE", p_home=0.77, nv_home=0.87)]
    out = tm.build(_board(games), _wl(), now=NOW)
    text = json.dumps(out).lower()
    for bad in ("good bet", "lock", "value", "bet this", "stake", "kelly", "unit size", "hammer", "best bet"):
        assert bad not in text, bad
    assert "paper test" in out["banner"].lower() and "no proven edge" in out["banner"].lower()
    by = {c["matchup"]: c for c in out["cards"]}
    assert "paper test" in by["CAR @ PIT"]["pick"] and "not proven" in by["CAR @ PIT"]["pick"]
    assert "information only" in by["PHI @ CHI"]["pick"]
    assert by["OKC @ HOU"]["pick"] is None and "no edge" in by["OKC @ HOU"]["desk_note"].lower()


# ---------------------------------------------------------------- labels
def test_labels_come_from_wins_losses_for_nhl_and_nba():
    out = tm.build(_board([_game(), _game(sport="NBA", away="OKC", home="HOU")]), _wl(), now=NOW)
    nhl, nba = (next(c for c in out["cards"] if c["sport"] == s)["label"] for s in ("NHL", "NBA"))
    assert nhl["code"] == "luck" and nhl["tag"] == "Could be luck" and nhl["lead"] == "NHL moneylines so far:"
    assert nhl["record"]["n"] == 90 and nhl["record"]["units"] == -0.2 and nhl["priced"].startswith("All 90 graded at a real")
    assert nba["code"] == "too_few" and nba["tag"] == "Too few picks"
    assert nba["priced"] == "3 of 12 graded at a real DraftKings price; the rest at the model's own price."


def test_nfl_label_is_the_desks_own_paper_record_and_nfl_inputs_are_untouched():
    g = _game(sport="NFL", away="ARI", home="NO", p_home=0.74, nv_home=0.75)
    before = json.dumps(g, sort_keys=True)
    out = tm.build(_board([g]), _wl(), now=NOW)
    L = out["cards"][0]["label"]
    assert L["code"] == "paper" and L["tag"] == "NFL desk: paper test, 31-33" and L["lead"] == "So far:"
    assert L["record"]["units"] == -6.923 and "Track record" in L["source"]
    assert json.dumps(g, sort_keys=True) == before          # read-only
    # no NFL record on the board -> no label rather than an invented one
    b = _board([g]); b["results"] = {}
    assert tm.build(b, _wl(), now=NOW)["cards"][0]["label"] is None


def test_missing_wins_losses_gives_no_label_not_a_guess():
    out = tm.build(_board([_game()]), None, now=NOW)
    assert out["cards"][0]["label"] is None


def test_started_games_are_flagged_and_cards_sort_by_start():
    early = _game(sport="NFL", away="ARI", home="NO", start="2026-12-27T18:00Z")
    hockey = _game(start="2026-12-27T20:00Z")
    out = tm.build(_board([hockey, early]), _wl(), now=dt.datetime(2026, 12, 27, 19, 0, tzinfo=dt.timezone.utc))
    assert [c["matchup"] for c in out["cards"]] == ["ARI @ NO", "PHI @ CHI"]
    assert [c["started"] for c in out["cards"]] == [True, False]


def test_line_text_reads_the_stored_draftkings_line():
    t = tm.line_text(_game())
    assert t["moneyline"] == "PHI −155 · CHI +130"
    assert t["rest"] == "Puck line PHI −1.5 (+170) · Total 5.5 (o −130 / u +110)"


def test_main_writes_the_payload(tmp_path, monkeypatch):
    d = tmp_path
    (d / "board.json").write_text(json.dumps(_board([_game()])))
    (d / "wins_losses.json").write_text(json.dumps(_wl()))
    monkeypatch.setattr(tm, "DATA_DIR", str(d))
    monkeypatch.setattr(tm, "OUT", str(d / "tonight_minute.json"))
    assert tm.main([]) == 0
    out = json.loads((d / "tonight_minute.json").read_text())
    assert out["n_cards"] == 1 and out["cards"][0]["label"]["tag"] == "Could be luck"
