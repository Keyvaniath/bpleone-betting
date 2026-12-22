import datetime as dt
import injury_pricing as IP

T0 = dt.datetime(2026, 12, 20, 12, 0, 0)


def _odds(t, ml_home, ml_away, start):
    return {"generated_at": t.isoformat(), "games": [{"sport": "NBA", "status": "pre", "event_id": "g1",
            "home": "AAA", "away": "BBB", "matchup": "BBB @ AAA", "commence_time": start.isoformat() + "Z",
            "market": {"ml_home": ml_home, "ml_away": ml_away}}]}


def _inputs(t, aaa_inj):
    return {"generated_at": t.isoformat(), "injuries_available": True, "games": [{
        "home": {"abbr": "AAA", "injuries": aaa_inj}, "away": {"abbr": "BBB", "injuries": []}}]}


def _run(prices, news_hour, players=("Star One", "Star Two"), start_h=10):
    start = T0 + dt.timedelta(hours=start_h)
    st = {}
    for h, (mh, ma) in enumerate(prices):
        t = T0 + dt.timedelta(hours=h)
        inj = [{"name": p, "status": "Out"} for p in players] if h >= news_hour else []
        IP.step(st, {"games": []}, _inputs(t, inj), t)
        IP.step(st, _odds(t, mh, ma, start), {"games": []}, t)
    IP.step(st, {"games": []}, {"games": []}, start + dt.timedelta(minutes=1))
    return st


def test_news_moment_groups_players_and_scores_once():
    flat = [(-150, 130)] * 5
    drop = [(-110, -110)] * 5
    st = _run(flat + drop, news_hour=5)
    assert len(st["scored"]) == 1
    r = st["scored"][0]
    assert r["team"] == "AAA" and r["players"] == ["Star One", "Star Two"]
    assert r["same"] > 0.05            # AAA's chance fell in the listing look: positive = toward the news
    assert r["before"] == 0 and r["after"] == 0
    assert r["control"] == 0           # quiet looks didn't move


def test_quiet_looks_exclude_hours_near_the_news():
    prices = [(-150, 130)] * 4 + [(-140, 120)] + [(-110, -110)] * 5
    st = _run(prices, news_hour=5)
    r = st["scored"][0]
    # the move one look before the news is inside the 3 h quiet buffer, so control stays 0
    assert r["control"] == 0 and r["n_control"] >= 1


def test_news_too_close_to_tipoff_is_not_scored():
    st = _run([(-150, 130)] * 10, news_hour=9)
    assert st["scored"] == []


def test_summary_needs_five_games():
    out = IP.summary([], T0)
    assert out["verdict"] == "too_few" and out["n_games"] == 0


def test_summary_verdict_and_range():
    rows = [{"event_id": str(i), "date": "2026-12-20", "team": "A", "players": ["x"], "at": "2026-12-20T12:00:00",
             "matchup": "m", "before": 0.0, "same": 0.03 + 0.001 * i, "next": 0.0, "after": 0.0,
             "control": 0.0, "n_control": 5} for i in range(20)]
    out = IP.summary(rows, T0)
    assert out["verdict"] == "holds"
    assert out["same_look"]["diff_range_95"][0] > 0
    noisy = [dict(r, same=(0.02 if i % 2 else -0.02)) for i, r in enumerate(rows)]
    assert IP.summary(noisy, T0)["verdict"] == "not_yet"
