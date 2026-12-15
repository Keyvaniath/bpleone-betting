"""MLB spring gate on the live pages, the board and props (2026-12-15, later).

The live alert modules, the props pipeline and the ESPN board read MLB
schedules on their own; spring training and exhibitions must not reach them.
Also covers the Opening Day dry run's offline pieces.
Run: python -m pytest python/tests -q
"""
import espn_odds
import mlb_opening_dry_run as dr
import mlb_season as ms
import props_pipeline


def _sched(*types):
    return {"dates": [{"date": "2027-03-01",
                       "games": [{"gamePk": i, "gameType": t} if t else {"gamePk": i}
                                 for i, t in enumerate(types)]}]}


def test_drop_uncounted_filters_in_place_and_handles_none():
    p = _sched("S", "E", "R", None, "W")
    out = ms.drop_uncounted(p)
    assert out is p
    assert [g["gamePk"] for g in p["dates"][0]["games"]] == [2, 3, 4]
    assert ms.drop_uncounted(None) == {}
    assert ms.drop_uncounted({}) == {}


def _ev(date, stype=None):
    e = {"id": date, "date": date}
    if stype is not None:
        e["season"] = {"type": stype}
    return e


def test_espn_event_counts():
    assert not ms.espn_event_counts(_ev("2027-03-25T20:05Z", 1))      # preseason type
    assert not ms.espn_event_counts(_ev("2027-03-01T20:05Z", 2))      # spring window by date
    # 2027-03-24 01:05Z is 9:05 PM ET on Mar 23 -> still spring
    assert not ms.espn_event_counts(_ev("2027-03-24T01:05Z"))
    assert ms.espn_event_counts(_ev("2027-03-25T00:10Z", 2))          # Opening Night, ET Mar 24
    assert ms.espn_event_counts(_ev("2027-04-02T23:10Z"))
    assert ms.espn_event_counts({"id": "x"})                          # missing fields: kept


def _espn_event(eid, date, stype):
    return {"id": eid, "date": date, "season": {"type": stype},
            "competitions": [{"competitors": [
                {"homeAway": "home", "team": {"abbreviation": "LAD"}},
                {"homeAway": "away", "team": {"abbreviation": "SD"}}], "odds": []}]}


def test_espn_board_drops_spring_mlb(monkeypatch):
    board = {"events": [_espn_event("1", "2027-03-01T20:05Z", 1),
                        _espn_event("2", "2027-03-25T02:10Z", 2)]}
    monkeypatch.setattr(espn_odds, "_get", lambda url: board)
    rows = espn_odds.fetch_sport("mlb", only_date="20270301")
    assert len(rows) == 1


def test_props_pipeline_off_in_spring(monkeypatch):
    import mlb_season
    monkeypatch.setattr(mlb_season, "today_et_iso", lambda: "2027-03-10")
    called = []
    monkeypatch.setattr(props_pipeline, "fetch_events", lambda: called.append(1) or [])
    monkeypatch.setattr(props_pipeline, "_api_key", lambda: "x")
    out = props_pipeline.build_props()
    assert out["games"] == [] and out["season_state"] == "spring_training"
    assert not called                       # no paid Odds API call in spring


def test_dry_run_offline_checks():
    run = dr.DryRun("2027-03-24", "2027-03-19")
    assert run.window_edges()[0] == "ok"
    st, detail = run.opener_known()
    assert st == "ok" and "5 days out" in detail
    assert dr.DryRun("2027-03-25", "2027-03-19").opener_known()[0] == "warn"
    assert dr.DryRun("2031-03-27", "2031-03-19").opener_known()[0] == "fail"
    assert dr.DryRun("2027-03-24", "2027-03-19").opener_probables()[0] == "warn"   # nothing fetched


def test_dry_run_reports_failures_without_crashing(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("network blocked")
    monkeypatch.setattr(dr, "_json", boom)
    monkeypatch.setattr(dr.requests, "get", boom)
    import bovada
    monkeypatch.setattr(bovada, "fetch_raw", lambda: [])
    import statcast
    monkeypatch.setattr(statcast, "pitcher_leaderboard", lambda season=None: {})
    rows = dr.DryRun("2027-03-24", "2027-03-19").run()
    by = {r["check"]: r["status"] for r in rows}
    assert by["opener_schedule"] == "fail" and by["window_edges"] == "ok"
    assert len(rows) == 11
