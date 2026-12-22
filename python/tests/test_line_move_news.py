"""NBA line moves with the news just before them (2026-12-22). Run: python -m pytest python/tests -q"""
import datetime as dt

import line_move_news as L


def _odds(at, ml_home, ml_away, start="2026-12-23T00:00Z", eid="1"):
    return {"generated_at": at, "games": [{"sport": "NBA", "event_id": eid, "matchup": "TOR @ WSH", "home": "WSH",
            "away": "TOR", "status": "pre", "commence_time": start,
            "market": {"ml_home": ml_home, "ml_away": ml_away, "placeholder_ml": False}}]}


def _inputs(at, wsh, tor=()):
    team = lambda ab, inj: {"abbr": ab, "injuries": [{"name": n, "status": s} for n, s in inj]}
    return {"generated_at": at, "injuries_available": True,
            "games": [{"home": team("WSH", wsh), "away": team("TOR", tor)}]}


def test_no_vig_home():
    assert abs(L.no_vig_home(-110, -110) - 0.5) < 1e-9
    assert 0.58 < L.no_vig_home(-155, 130) < 0.59


def test_key_items_keep_only_out_and_doubtful_changes():
    prev = [["A", "day-to-day"], ["B", "out"], ["C", "questionable"]]
    cur = [["A", "out"], ["B", "day-to-day"], ["C", "day-to-day"]]
    items = L.key_items("WSH", prev, cur)
    assert [x["text"] for x in items] == ["A now out", "B upgraded to day-to-day"]
    assert items[0]["hurts"] == "WSH" and items[1]["helps"] == "WSH"
    assert L.key_items("WSH", [["D", "out"]], [])[0]["text"] == "D off the injury list"


def test_move_lists_news_just_before_and_quiet_hours_are_counted():
    st = {}
    L.step(st, _odds("2026-12-22T15:00:00", -110, -110), _inputs("2026-12-22T15:00:00", [["Kyshawn George", "day-to-day"]]),
           dt.datetime(2026, 12, 22, 15))
    # small wiggle: counted as a quiet window, not a move
    assert L.step(st, _odds("2026-12-22T16:00:00", -112, -108), _inputs("2026-12-22T16:00:00", [["Kyshawn George", "day-to-day"]]),
                  dt.datetime(2026, 12, 22, 16)) == []
    assert st["counts"]["quiet"] == 1
    # WSH player ruled out, WSH win chance drops 5+ points: a move with that news
    new = L.step(st, _odds("2026-12-22T17:00:00", 120, -140), _inputs("2026-12-22T16:50:00", [["Kyshawn George", "out"]]),
                 dt.datetime(2026, 12, 22, 17))
    assert len(new) == 1 and new[0]["home_to"] < new[0]["home_from"]
    assert [x["text"] for x in new[0]["news"]] == ["Kyshawn George now out"] and new[0]["news_agrees"]
    assert st["counts"]["moves"] == 1 and st["counts"]["moves_key_news"] == 1


def test_same_news_is_not_shown_twice_and_started_games_are_ignored():
    st = {}
    L.step(st, _odds("2026-12-22T15:00:00", -110, -110), _inputs("2026-12-22T15:00:00", []), dt.datetime(2026, 12, 22, 15))
    L.step(st, _odds("2026-12-22T16:00:00", 120, -140), _inputs("2026-12-22T15:55:00", [["X", "out"]]), dt.datetime(2026, 12, 22, 16))
    new = L.step(st, _odds("2026-12-22T17:00:00", 160, -190), _inputs("2026-12-22T16:55:00", [["X", "out"]]), dt.datetime(2026, 12, 22, 17))
    assert len(new) == 1 and new[0]["news"] == []
    later = L.step(st, _odds("2026-12-23T00:30:00", -300, 240), _inputs("2026-12-23T00:30:00", [["X", "out"]]),
                   dt.datetime(2026, 12, 23, 0, 30))
    assert later == []   # game already started


def test_page_shape():
    st = {"moves": [{"at": "2026-12-22T17:00:00"}, {"at": "2026-12-22T18:00:00"}], "counts": {"moves": 2}}
    pg = L.page(st, dt.datetime(2026, 12, 22, 18))
    assert pg["moves"][0]["at"] == "2026-12-22T18:00:00" and pg["check"]["sport"] == "NBA" and pg["move_pts"] == 2.5


def test_long_gap_rebaselines_without_logging_old_changes():
    st = {}
    L.step(st, {"games": []}, _inputs("2026-12-22T10:00:00", []), dt.datetime(2026, 12, 22, 10))
    L.step(st, {"games": []}, _inputs("2026-12-22T18:00:00", [["Y", "out"]]), dt.datetime(2026, 12, 22, 18))
    assert st["log"] == [] and st["inj"]["WSH"] == [["Y", "out"]]
