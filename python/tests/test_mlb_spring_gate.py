"""MLB spring-training gate (2026-12-15).

Spring Training 2027 starts 2/19 and the opener is 3/24. The schedule call
returns spring ("S") and exhibition ("E") games next to regular ones; none may
reach the model or the ledger. Run: python -m pytest python/tests -q
"""
import all_picks_tracker as apt
import data_fetcher as df
import mlb_season as ms


def _g(pk, gt, home="Los Angeles Dodgers", away="San Diego Padres"):
    g = {"gamePk": pk, "gameDate": "2027-03-01T20:05:00Z",
         "teams": {"home": {"team": {"name": home}}, "away": {"team": {"name": away}}},
         "venue": {"name": "Camelback Ranch"}, "status": {"detailedState": "Scheduled"}}
    if gt is not None:
        g["gameType"] = gt
    return g


def test_counted_game_types():
    for gt in ("R", "F", "D", "L", "W", "r"):
        assert ms.is_counted_game({"gameType": gt})
    for gt in ("S", "E", "A"):
        assert not ms.is_counted_game({"gameType": gt})
    assert ms.is_counted_game({})          # legacy payload without the field is kept


def test_parse_schedule_drops_spring_and_exhibition():
    payload = {"dates": [{"games": [_g(1, "S"), _g(2, "E"), _g(3, "R"), _g(4, None)]}]}
    rows = df.parse_schedule(payload)
    assert [r["gamePk"] for r in rows] == [3, 4]
    assert rows[0]["game_type"] == "R"


def test_all_spring_day_is_an_empty_slate():
    payload = {"dates": [{"games": [_g(1, "S"), _g(2, "S")]}]}
    assert df.parse_schedule(payload) == []


def test_spring_window_2027():
    assert ms.in_spring_window("2027-02-19")
    assert ms.in_spring_window("2027-03-23")
    assert not ms.in_spring_window("2027-03-24")     # Opening Night counts
    assert not ms.in_spring_window("2027-01-31")
    assert not ms.in_spring_window("2027-10-01")
    assert not ms.in_spring_window("2028-03-01")     # opener not published: fail open
    assert not ms.in_spring_window("")


def test_void_preseason_mlb_is_the_window_not_the_outcome():
    hist = [
        {"sport": "MLB", "date": "2027-03-05", "settled": True, "result": "win"},
        {"sport": "MLB", "date": "2027-03-10"},
        {"sport": "MLB", "date": "2027-03-24"},                      # opener: kept
        {"sport": "NHL", "date": "2027-03-05"},                      # other sport: kept
        {"sport": "MLB", "date": "2027-03-23T22:00", "game_date": "2027-03-24"},  # game date wins
        {"sport": "MLB", "date": "2027-03-06", "voided": True, "voided_reason": "duplicate wager x"},
    ]
    n = apt._void_preseason_mlb(hist)
    assert n == 2
    assert hist[0]["voided"] and hist[0]["voided_reason"].startswith("preseason")
    assert hist[1]["voided"]
    assert not hist[2].get("voided") and not hist[3].get("voided") and not hist[4].get("voided")
    assert hist[5]["voided_reason"].startswith("duplicate wager")
    assert apt._void_preseason_mlb(hist) == 0                        # idempotent


def test_settled_spring_void_is_not_resurrected():
    hist = [{"sport": "MLB", "date": "2027-03-05", "settled": True, "result": "win"}]
    apt._void_preseason_mlb(hist)
    apt._reconcile_settled_voids(hist)
    assert hist[0]["voided"]
