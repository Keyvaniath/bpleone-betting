"""NBA lineup value (2026-12-15, docs/NBA-LINEUP-STUDY.md)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import nba_avail as na  # noqa: E402


def _game(d, h, a, home_rows, away_rows):
    return {"d": d, "h": h, "a": a, "p": [[1, *r] for r in home_rows] + [[0, *r] for r in away_rows]}


def test_lineup_value_caps_minutes_and_follows_a_traded_player():
    st = na.AvailState()
    star = ["s", 36, 400]            # 40 Game Score in 36 minutes
    bench = [[f"h{i}", 30, 60] for i in range(8)]
    away = [[f"a{i}", 30, 60] for i in range(9)]
    for i in range(10):
        g = _game(f"2025-11-{10 + i:02d}", "AAA", "BBB", [star] + bench, away)
        st.update(g)
    # star's value is far above a bench player's
    assert st.value("s") > 5 * st.value("h0")
    # expected minutes over 240 are scaled down, never up
    full = {a: 1.0 for a in ["s"] + [b[0] for b in bench]}
    tot = sum(st.exp_min(a) for a in full)
    assert tot > na.TEAM_MINUTES
    raw = sum(st.value(a) for a in full)
    assert abs(st.lineup_value(full) - raw * na.TEAM_MINUTES / tot) < 1e-9
    assert st.lineup_value({}) == 0.0
    # a finished game's feature uses who played: star now plays for BBB (traded), so BBB's lineup gains him
    g = _game("2025-12-01", "AAA", "BBB", bench, [star] + away[:8])
    f = st.features(g)
    assert f["lineup"] < 0          # home - away: the away side has the star
    assert "avail" in f and "rest" in f
