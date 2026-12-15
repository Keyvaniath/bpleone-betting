"""NHL xG parser + features (2026-12-15). Fixtures are two raw NHL API play-by-play files
saved by tools/build_nhl_xg_seed.py."""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import nhl_xg as nx  # noqa: E402

FIX = os.path.join(HERE, "fixtures")


def _games():
    out = []
    for f in sorted(os.listdir(FIX)):
        if f.startswith("nhl_pbp_"):
            with open(os.path.join(FIX, f), encoding="utf-8") as fh:
                out.append(nx.parse_pbp(json.load(fh)))
    return out


def test_parse_counts_goals_and_geometry():
    for g in _games():
        assert g and g["shots"]
        goals = sum(s["goal"] for s in g["shots"] if not s["en"])
        # every non-empty-net, non-shootout goal is an unblocked attempt
        assert goals <= g["home_score"] + g["away_score"]
        assert goals >= g["home_score"] + g["away_score"] - 2
        # most attempts come from inside 60 ft of the net they attack (direction is right)
        near = sum(s["dist"] < 60 for s in g["shots"]) / len(g["shots"])
        assert near > 0.75


def test_situation_and_empty_net():
    pbp = {"id": 1, "gameDate": "2025-01-01", "gameType": 2, "gameState": "OFF",
           "homeTeam": {"id": 10, "abbrev": "TOR", "score": 1}, "awayTeam": {"id": 6, "abbrev": "BOS", "score": 1},
           "plays": [
               {"sortOrder": 1, "periodDescriptor": {"number": 2}, "timeInPeriod": "05:00", "situationCode": "1541",
                "homeTeamDefendingSide": "right", "typeDescKey": "missed-shot",
                "details": {"xCoord": -40, "yCoord": 20, "shotType": "slap", "eventOwnerTeamId": 10}},
               {"sortOrder": 2, "periodDescriptor": {"number": 3}, "timeInPeriod": "19:00", "situationCode": "1560",
                "homeTeamDefendingSide": "left", "typeDescKey": "goal",
                "details": {"xCoord": -80, "yCoord": 0, "shotType": "wrist", "eventOwnerTeamId": 6}},
               {"sortOrder": 3, "periodDescriptor": {"number": 5, "periodType": "SO"}, "timeInPeriod": "00:00",
                "situationCode": "0101", "typeDescKey": "goal",
                "details": {"xCoord": 80, "yCoord": 0, "eventOwnerTeamId": 10}}]}
    sh = nx.parse_pbp(pbp)["shots"]
    assert len(sh) == 2                       # shootout attempt dropped
    assert sh[0]["sh"] == 1 and abs(sh[0]["dist"] - 52.9) < 0.2
    assert sh[1]["en"] == 1 and nx.xg(sh[1], [0.0] * len(nx.FEATURE_NAMES)) == 0.0


def test_summary_and_state_walk_forward():
    coef = [0.0] * len(nx.FEATURE_NAMES)
    coef[0], coef[-1] = -0.4, -1.0
    rows = [nx.summarize(g, coef) for g in _games()]
    for r in rows:
        assert r["home_xg"] > 0 and r["away_xg"] > 0
        assert abs(sum(v["xga"] for v in r["goalies"].values()) - r["home_xg"] - r["away_xg"]) < 0.05
    st = nx.XgState()
    r = rows[0]
    assert st.team_xg(r["home"], r["away"]) == 0.0
    st.observe(r)
    d = st.team_xg(r["home"], r["away"])
    assert abs(d - 2 * nx.XG_ALPHA * (r["home_xg"] - r["away_xg"])) < 1e-9
